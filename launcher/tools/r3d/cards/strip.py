"""Unroll a row onto one opaque mask and bend its quads at the stations its outline needs."""

import numpy as np

from r3d.cards.bake import bake_pixels, corner_colours, silhouette_rule
from r3d.cards.pages import PAGE_MASK_SIDE
from r3d.cards.units import UP, along_outline, arc_stations
from r3d.geometry import compact, triangle_areas
from r3d.light import AlphaTest, albedo_from_uv
from r3d.mesh_source import with_triangles
from r3d.objects.instances import place
from r3d.ray_query import RayQuery
from r3d.texture.texture_asset import pack_ltex

# The first split whose panels shift the outline by at most this is drawn.
SHIFT_LIMIT_PX = 2.


def outline_at(path, stations):
    length = arc_stations(path)
    return np.column_stack([np.interp(stations, length, axis) for axis in path.T])


def strip_picture(src, rows, path, keep_alpha):
    """Trace the same MASK1 subsamples as a flat card in distance-along-row and height."""
    p, t = compact(src.p, src.tri_v[rows])
    distance, _ = along_outline(p, path)
    centre = outline_at(path, distance)
    tangent = np.gradient(path, axis=0)
    tangent /= np.linalg.norm(tangent, axis=1, keepdims=True)
    station = arc_stations(path)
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


def strips(src, group, keep_alpha, pixel, match):
    from r3d.cards.emit import QUAD_CORNERS, masked_shape

    unit = group.unit
    rows = unit.triangles
    mask, rgb, alpha, lo, hi, vertices = strip_picture(src, rows, unit.outline, keep_alpha)
    first = group.copies[0]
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
    from r3d.cards.emit import fit_match, panel_pixel
    from r3d.cards.volume import score_views

    match, targets = fit_match(src, group, list(group.units))
    pixel = panel_pixel(group.unit.centre, group.copies, views, views.face_lens)
    cap = unit_triangle_cap(group.unit, budget, len(src.tri_v))
    options = [s for s in strips(src, group, keep_alpha, pixel, match) if len(s['tris']) <= cap]
    first = next(iter(group.units.values()))
    label = f"{src.object_names[first.owner]}[{first.ordinal}]"
    area = triangle_areas(src.p, src.tri_v[group.triangles]).sum()
    report = dict(group=label, objects_kept=list(group.units), opaque_area=area, seen_area=0.,
                  silhouette=None, covered=0., covered_area=0., spill=1., epsilon=None, triangles=0)
    if not options:
        return None, report
    shape = next((s for s in options if s['shift_px'] <= SHIFT_LIMIT_PX), None)
    if shape is None:
        shape = min(options, key=lambda s: s['shift_px'])
    training = score_views(src, group, shape, query, views.training, keep_alpha, views.face_lens, targets=targets)
    if training:
        report.update(silhouette=training['iou'], covered=training['recall'] or 0.,
                      covered_area=training['recall'] or 0., spill=1 - (training['precision'] or 0.),
                      seen_area=training['expected'])
    report.update(shift_px=shape['shift_px'], triangles=len(shape['tris']), cards=len(shape['masks']), pages=len(shape['pages']),
                  texture_bytes=sum(len(pack_ltex(page)) for page in shape['pages']))
    return shape, report
