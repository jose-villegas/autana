"""Unroll a row onto one opaque mask and bend its quads at alternative stations for lit pricing."""

from types import SimpleNamespace

import numpy as np

from r3d import log
from r3d.cards import CARD_MATCH_ORNAMENTS
from r3d.cards.bake import bake_pixels, corner_colours, silhouette_rule
from r3d.cards.pages import PAGE_MASK_SIDE
from r3d.cards.units import UP, along_outline
from r3d.geometry import compact, triangle_areas, weld_keeping
from r3d.light import AlphaTest, albedo_from_uv
from r3d.mesh_source import with_triangles
from r3d.objects.instances import place
from r3d.ray_query import RayQuery
from r3d.texture.texture_asset import pack_ltex

# Maximum panel shift to report as meeting the outline target. Segment count is priced independently.
SHIFT_LIMIT_PX = 2.


def outline_at(path, stations):
    length = np.r_[0., np.linalg.norm(np.diff(path, axis=0), axis=1).cumsum()]
    return np.column_stack([np.interp(stations, length, axis) for axis in path.T])


def strip_picture(src, rows, path, keep_alpha):
    """Trace the same MASK1 subsamples as a flat card in distance-along-row and height."""
    p, t = compact(src.p, src.tri_v[rows])
    distance, _ = along_outline(p, path)
    centre = outline_at(path, distance)
    tangent = np.gradient(path, axis=0)
    tangent /= np.linalg.norm(tangent, axis=1, keepdims=True)
    station = np.r_[0., np.linalg.norm(np.diff(path, axis=0), axis=1).cumsum()]
    direction = np.column_stack([np.interp(distance, station, axis) for axis in tangent.T])
    depth = ((p - centre) * np.cross(direction, UP)).sum(axis=1)
    flat = np.column_stack([distance, p[:, 1], depth])
    source = with_triangles(src, t, src.tri_t[rows], src.tri_m[rows], p=flat)
    query = RayQuery(flat, t, hit_filter=AlphaTest(source, keep_alpha))
    lo, hi = flat.min(axis=0), flat.max(axis=0)
    a, b, normal = np.eye(3)
    texel = (hi - lo)[:2].max() / PAGE_MASK_SIDE
    card = dict(c=np.zeros(3), a=a, b=b, n=normal, lo=lo[:2], hi=hi[:2],
                depth=(lo[2] - texel, hi[2] + texel), texel_size=texel)
    mask, rgb, alpha = bake_pixels(card, query, keep=silhouette_rule(True)[1],
                                   tints=material_tints(src)[source.tri_m])
    return mask, rgb, alpha, lo, hi, p


def material_tints(src):
    tints = []
    for label, texture in zip(src.names, src.textures):
        tint = src.materials.get(label, {}).get('Kd', (1., 1., 1.))
        tints.append(tint if texture is not None else albedo_from_uv(None, tint, [None], None)[0])
    return np.asarray(tints)


def breaks(path, lo, hi, width):
    """Split at the largest outline residual, retaining a uniform split when it fits closer."""
    stations = np.linspace(lo, hi, width + 1)
    samples = outline_at(path, stations)
    cuts = [0, width]
    for count in range(1, min(len(path), width + 1)):
        _, away = along_outline(samples, samples[cuts])
        uniform = np.rint(np.linspace(0, width, count + 1)).astype(int)
        if along_outline(samples, samples[uniform])[1].max() < away.max():
            yield uniform, samples[uniform]
        else:
            yield np.asarray(cuts), samples[cuts]
        if away.max() <= np.finfo(np.float32).eps:
            break
        cuts.append(int(away.argmax()))
        cuts.sort()


def strips(src, group, keep_alpha, pixel, match, *, ornaments=False):
    from r3d.cards.emit import QUAD_CORNERS, masked_shape

    unit = group.unit
    rows = np.setdiff1d(unit.triangles, unit.rail) if ornaments else unit.triangles
    mask, rgb, alpha, lo, hi, vertices = strip_picture(src, rows, unit.outline, keep_alpha)
    first = group.copies[0]
    if ornaments:
        match = dict(match, **{CARD_MATCH_ORNAMENTS: True})
    for cuts, knots in breaks(unit.outline, lo[0], hi[0], mask.shape[1]):
        masks = np.split(mask, cuts[1:-1], axis=1)
        if hi[1] == lo[1] or not all(m.any() for m in masks):
            continue
        quads, colours, planes = [], [], []
        for i, (left, right) in enumerate(zip(cuts, cuts[1:])):
            quad = knots[i + QUAD_CORNERS[:, 0]] + np.where(QUAD_CORNERS[:, 1:], hi[1], lo[1]) * UP
            local = place(quad - first.position, first.linear.T, 0.)
            quads.append(local)
            n = np.cross(local[1] - local[0], local[2] - local[0])
            planes.append(dict(n=n / np.linalg.norm(n)))
            colours.append(corner_colours(masks[i], rgb[:, left:right], alpha[:, left:right]))
        shape = masked_shape(src.names[group.material], group.material, quads, colours, masks, planes,
                             directional=True, continuous=True)
        shape['rule'] = dict(match=match)
        shape['shift_px'] = float(along_outline(vertices, knots)[1].max() / pixel)
        yield shape


def make_strip(src, group, keep_alpha, views, query, budget):
    from r3d.cards.decide import unit_triangle_cap
    from r3d.cards.emit import fit_match, unit_pixel
    from r3d.cards.volume import score_views

    match, targets = fit_match(src, group, list(group.units))
    pixel = unit_pixel(group.unit, group.copies, views)
    cap = unit_triangle_cap(group.unit, budget, len(src.tri_v))
    options = [s for s in strips(src, group, keep_alpha, pixel, match) if len(s['tris']) <= cap]
    first = next(iter(group.units.values()))
    label = f"{src.object_names[first.owner]}[{first.ordinal}]"
    area = triangle_areas(src.p, src.tri_v[group.triangles]).sum()
    report = dict(group=label, objects_kept=list(group.units), opaque_area=area, seen_area=0.,
                  silhouette=None, covered=0., covered_area=0., spill=1., epsilon=None, triangles=0)
    if not options:
        return None, report
    shape = options[-1]
    training = score_views(src, group, shape, query, views.training, keep_alpha, views.face_lens, targets=targets)
    if training:
        report.update(silhouette=training['iou'], covered=training['recall'] or 0.,
                      covered_area=training['recall'] or 0., spill=1 - (training['precision'] or 0.),
                      seen_area=training['expected'])
    report.update(triangles=len(shape['tris']), cards=len(shape['masks']), pages=len(shape['pages']),
                  texture_bytes=sum(len(pack_ltex(page)) for page in shape['pages']))
    shape['strips'] = options[:-1]
    shape['pixel'] = pixel
    return shape, report


def rail_curves(src, group, job, scene, query, bounce):
    from r3d.curves.curve_fit import simplify_knots
    from r3d.mesh_import import shade_curve

    curves = []
    for copy in group.units.values():
        unit = copy.unit
        rows = np.asarray(unit.rail)
        vertices = src.p[np.unique(src.tri_v[rows])]
        height = vertices[:, 1]
        width = np.ptp(height)
        distance, _ = along_outline(vertices, unit.outline)
        stations = np.r_[0., np.linalg.norm(np.diff(unit.outline, axis=0), axis=1).cumsum()]
        stations = np.unique(stations.clip(distance.min(), distance.max()))
        if width <= 0 or len(stations) < 2:
            return []
        centres = outline_at(unit.outline, stations)
        centres[:, 1] = (height.max() + height.min()) / 2
        knots = np.column_stack([centres, np.full(len(centres), width / 2)])
        curves.append(shade_curve(simplify_knots(knots, width), src, SimpleNamespace(triangles=rows),
                                  job, scene, query, bounce))
    return curves


def reduced_arm(src, rows, limit, job, scene, query, bounce):
    """The triangle-budget control. Only the per-member floor can win as rest geometry."""
    from r3d.mesh_import import shade_placed
    from r3d.objects import stand_ins

    p, t = weld_keeping(*compact(src.p, src.tri_v[rows]))
    reduced = stand_ins.shape_at_floor(p, np.zeros_like(p), t, src.tri_m[rows], 0, floor=limit)
    if len(reduced.tris) != limit:
        return None
    if job is None:
        from r3d.light import encode_srgb8
        from r3d.mesh_import import albedo_at, vertex_spacing

        for material in np.unique(reduced.materials):
            ids = np.unique(reduced.tris[reduced.materials == material])
            reduced.rgb[ids] = encode_srgb8(albedo_at(src, reduced.positions[ids], vertex_spacing(p, t), material))
        return reduced
    mesh, _ = shade_placed(src, job, scene, reduced.positions, reduced.rgb, reduced.tris,
                           reduced.materials, query, bounce, preserve_corners=True, lit=bool(job.bake))
    return stand_ins.StandIn('geometry', *mesh, None)


def price_strips(src, group, shape, report, rows, geometry, settings, job, scene, query, bounce,
                 score, budget, measured):
    """Compare every split at D + lambda N, charging the engine budget for the rail."""
    from r3d.cards.decide import unit_triangle_cap
    from r3d.cards.fidelity import card_arm
    from r3d.curves import curve_asset, curve_format
    from r3d.curves.curve_fit import tube_mesh
    from r3d.lit_mesh import POSITION_SCALE
    from r3d.mesh_import import shade_cards

    cap = unit_triangle_cap(group.unit, budget, len(src.tri_v)) * len(group.copies)
    full = [*shape.pop('strips'), shape.copy()]
    variants = [(s, None, 0) for s in full]
    if settings.curves and all(c.unit.rail for c in group.units.values()):
        rails = rail_curves(src, group, job, scene, query, bounce)
        bill = sum(len(c.knots) - 1 for c in rails) * curve_format.SEGMENT_TRIANGLES
        if rails and bill < cap:
            scale = settings.position_scale or POSITION_SCALE
            white = scene.tonemap_white if job and job.bake else 0.
            packed = curve_asset.write_curves(rails, scale, white)
            points, rgb, tris = tube_mesh(curve_asset.read_curves(packed, scale))
            model = SimpleNamespace(positions=points, tris=tris, rgb=rgb,
                                    tri_mat=np.zeros(len(tris), int), shapes=None)
            for s in strips(src, group, settings.alpha_keep, shape['pixel'], report['match'], ornaments=True):
                s['rails'] = rails
                variants.append((s, model, bill))

    costs = {}
    for candidate, tube, bill in variants:
        drawn = len(candidate['tris']) * len(group.copies) + bill
        if drawn > cap:
            continue
        if job and job.bake and 'copies' not in candidate:
            shade_cards(src, job, scene, group.placed(), candidate, query, bounce)
        error = score(card_arm(src, [(group, candidate, None)], tube))
        shift = candidate['shift_px']
        verdict = 'miss' if shift > SHIFT_LIMIT_PX else 'within'
        log(f"cards: {report['group']} strip N {drawn} rail {bill} D {error:.3f} "
            f"shift {shift:.2f} px {verdict} {SHIFT_LIMIT_PX:g} px")
        measured.append((drawn, error, candidate))
        costs.setdefault(drawn, {})['mixed' if bill else 'strip'] = error
    report['equal_cost'] = {}
    for drawn, errors in costs.items():
        if len(errors) != 2:
            continue
        control = reduced_arm(src, rows, drawn, job, scene, query, bounce)
        if control is not None:
            loss = score((control, RayQuery(control.positions, control.tris)))
            log(f"cards: {report['group']} geometry N {drawn} D {loss:.3f}")
            report['equal_cost'][drawn] = dict(errors, geometry=loss)
    return min(d for _, d, _ in measured), score((geometry, RayQuery(geometry.positions, geometry.tris)))


def select_strip(group, shape, report, measured, rate):
    drawn, error, winner = min(measured, key=lambda row: (row[1] + rate * row[0], row[0]))
    shape.clear()
    shape.update(winner)
    report.update(drawn=drawn, triangles=len(shape['tris']) * len(group.prototypes()),
                  match=shape['rule']['match'], cards=len(shape['masks']), shift_px=shape['shift_px'],
                  texture_bytes=sum(len(pack_ltex(page)) for page in shape['pages']) * len(group.prototypes()))
    return drawn, error
