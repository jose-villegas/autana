"""Compare a placed card group with its geometry floor on visible held-out probe pixels."""

from dataclasses import dataclass, replace
from math import inf, nextafter

import numpy as np
from PIL import Image
from scipy.ndimage import label

from r3d import log
from r3d.cards.bake import KEEP_COVERAGE
from r3d.cards.decide import card_wins
from r3d.cards.floor_saving import group_savings
from r3d.cards.pages import PAGE_MASK_SIDE
from r3d.cards.units import lattice_members
from r3d.cards.volume import replace_with_cards
from r3d.geometry import compact, corner_normals, grouped_indices, hit_barycentrics, object_groups, trial_key, weld_keeping
from r3d.leaks import view_batches
from r3d.light import AlphaTest, encode_srgb8, hit_albedo
from r3d.lit_mesh import RGB_CHANNELS
from r3d.mesh_source import with_triangles
from r3d.objects import stand_ins
from r3d.objects.allocate import FLOOR_REFINE_STEPS, FLOOR_SHARE, BudgetError, Piece, cap, sample_error
from r3d.objects.detail import MAX_ERROR_SHRINK, level
from r3d.objects.view_raster import polygon_mask
from r3d.stage_progress import progressed
from r3d.ray_query import RayQuery
from r3d.shade import albedo_at, lit_colour, shade_cards, shade_placed, vertex_spacing
from r3d.reference_set import probe_face, probe_views
from r3d.simplify import join_passes
from render.colour_maths import blurred_delta_e

# Separate the ends by enough budget to distinguish a trend from allocation noise.
RATE_STEP_SHARE = .10
RATE_STEPS = 3


@dataclass(frozen=True)
class CardPricing:
    """Inputs shared by every candidate in one source allocation."""
    src: object
    settings: object
    scene: object
    query: RayQuery
    job: object = None
    bounce: object = None
    probes: object = None
    budget: int | None = None
    reuse: dict | None = None


def group_keys(src, accepted, rows):
    """Within one source bake the backdrop is fixed. Floor savings also depend on each owner's free faces."""
    free = np.ones(len(src.tri_v), bool)
    for ids in rows:
        free[ids] = False
    owners = grouped_indices(src.tri_o)
    rest = {obj: trial_key(ids[free[ids]]) for obj, ids in owners.items()}
    return [trial_key(group, shape, report, ids, [rest[obj] for obj in np.unique(src.tri_o[ids])]).hex()
            for (group, shape, report), ids in zip(accepted, rows, strict=True)]


def member_floor(p, rgb, t, material, lattice, share):
    """Price a connected member independently so larger neighbours cannot absorb its minimum."""
    materials = np.full(len(t), material)
    piece = Piece(str(material), p, t, 1)
    if len(t) <= len(stand_ins.RECTANGLE_TRIS) or piece.minimum == len(t):
        return p, rgb, t, materials
    error = sample_error(piece, cap(piece, share))
    faces = level(p - p[0], t, error)
    if lattice:
        # Distinct openings must stay separated by a bar at the mask's resolution.
        plane = (p - lattice.centre) @ lattice.axes[:, :2]
        pixels = (plane / lattice.extents[:2] + 1) * ((PAGE_MASK_SIDE - 1) / 2)
        mask = polygon_mask(pixels[t], PAGE_MASK_SIDE)
        gaps, count = label(~mask)
        across, along = 2 * lattice.extents[:2]
        transpose = not lattice_members(mask, across, along)
        if transpose:
            across, along = along, across
        for _ in range(FLOOR_REFINE_STEPS):
            drawn = polygon_mask(pixels[faces], PAGE_MASK_SIDE)
            members = lattice_members(drawn.T if transpose else drawn, across, along)
            trial, _ = label(~drawn)
            common = (gaps > 0) & (trial > 0)
            pairs = np.unique(gaps[common] * (trial.max() + 1) + trial[common])
            if (members and members[0] == lattice.bars and len(pairs) == count and len(np.unique(gaps[common])) == count
                    and len(np.unique(trial[common])) == count and len(faces) >= piece.minimum):
                break
            error *= MAX_ERROR_SHRINK
            faces = level(p - p[0], t, error)
        else:
            return p, rgb, t, materials
    elif len(faces) < piece.minimum:
        floor = stand_ins.shape_at_floor(p, rgb, t, materials, 0)
        return floor.positions, floor.rgb, floor.tris, floor.materials
    return p, rgb, faces, materials[:len(faces)]


def geometry_arm(src, group, rows, share):
    """The drawn geometry at the settled floor share, including every member of every copy."""
    lattices = {}
    if group.unit is not None and group.unit.lattice:
        lattices = {copy.owner: copy.unit for copy in group.units.values()}
    parts, drawn_owners = [], []
    for material, selected in grouped_indices(src.tri_m[rows]).items():
        ids = rows[selected]
        sub = with_triangles(src, src.tri_v[ids], src.tri_t[ids], src.tri_m[ids])
        p, t = weld_keeping(*compact(src.p, sub.tri_v))
        rgb = encode_srgb8(albedo_at(sub, p, vertex_spacing(p, t), material))
        owners = src.tri_o[ids]
        welded = np.arange(len(p))
        for owner, member in grouped_indices(owners).items():
            labels = object_groups(p, t[member], member, welded=welded)
            for connected in grouped_indices(labels).values():
                vertices, faces = np.unique(t[member[connected]], return_inverse=True)
                parts.append(member_floor(p[vertices], rgb[vertices], faces.reshape(-1, 3), material,
                                          lattices.get(owner), share))
                drawn_owners.append(np.full(len(parts[-1][2]), owner))
    return stand_ins.StandIn('geometry', *join_passes(parts), None), np.concatenate(drawn_owners)


def marginal_rate(base, extra):
    """Fall in summed blurred dE per additional triangle actually drawn. A flat count buys no improvement."""
    drawn = extra[0] - base[0]
    fall = base[1] - extra[1]
    if drawn <= 0 or fall <= 0:
        log(f"cards: drawn change {drawn}, D fall {fall:g}, no measured gain per extra triangle, lambda 0")
        return 0.
    return fall / drawn


def sweep_rate(samples, drawn):
    """Negative slope of the lower convex envelope at the base allocation's actual drawn count."""
    hull = []
    for point in sorted(samples):
        if hull and point[0] == hull[-1][0]:
            continue
        while len(hull) >= 2:
            a, b = hull[-2:]
            if (b[1] - a[1]) * (point[0] - b[0]) < (point[1] - b[1]) * (b[0] - a[0]):
                break
            hull.pop()
        hull.append(point)
    slopes = [marginal_rate(a, b) for a, b in zip(hull, hull[1:]) if a[0] <= drawn <= b[0]]
    rate = float(np.mean(slopes)) if slopes else 0.
    x, y = np.asarray(samples).T
    residual = y - np.interp(x, *zip(*hull))
    scatter = np.sqrt(np.mean(residual ** 2))
    log(f"cards: hull {hull}, D fall {hull[0][1] - hull[-1][1]:g}, residual RMS {scatter:g}, "
        f"drawn {drawn}, slope {-rate:.6g}, lambda {rate:.6g}")
    return rate


def probe_source(src, query, views, side, shade):
    """Trace source hits under bake light for every allocation and group comparison. Device-light shading
    in shade_rays measures a different image."""
    for batch, _, origins, directions in view_batches(views):
        points, rays, hits = query.first_hit(origins, directions)
        depth = np.full(len(origins), np.inf)
        depth[rays] = np.linalg.norm(points - origins[rays], axis=1)
        rgb = np.zeros((len(origins), stand_ins.RGB_CHANNELS), np.uint8)
        rgb[rays] = shade(hits, points, directions[rays])
        rows = np.full(len(origins), -1, int)
        rows[rays] = hits
        for view, pixels, faces, distances in zip(batch, *(np.split(a, len(batch)) for a in (rgb, rows, depth))):
            yield view, Image.fromarray(pixels.reshape(side, side, -1)), faces, distances


def card_arm(src, accepted, scene=None):
    """Place the same packed MASK1 prototypes alone or alongside an allocated rest mesh."""
    if scene is None:
        p, rgb, t = src.p[:0], np.empty((0, stand_ins.RGB_CHANNELS)), src.tri_v[:0]
    else:
        meshes = [(scene.positions, scene.rgb, scene.tris, scene.tri_mat)]
        meshes.extend(lit for shape in scene.shapes or () for _, lit in shape['copies'])
        width = max(c.shape[1] for _, c, _, _ in meshes)
        p, rgb, t, _ = join_passes([(p, np.tile(c, (1, width // c.shape[1])), t, m) for p, c, t, m in meshes])
    model = with_triangles(src, t, np.zeros_like(t), np.zeros(len(t), int), p=p, uv=src.uv[:0],
                           textures=[None], colors=None, names=[], materials={})
    colours = [rgb]
    for group, shape, _ in accepted:
        model = replace_with_cards(model, shape, group.copies, slice(None), nearest=True)
        if 'copies' in shape:
            colours.extend(mesh[1] for _, mesh in shape['copies'])
        else:
            colours.append(np.tile(encode_srgb8(shape['albedo']), (len(group.copies), 1)))
    width = max(c.shape[1] for c in colours)
    colours = [np.tile(c, (1, width // c.shape[1])) for c in colours]
    model.nearest_textures = range(1, len(model.textures))
    mesh = stand_ins.StandIn('cards', model.p, np.concatenate(colours), model.tri_v, model.tri_m, None)
    return mesh, RayQuery(model.p, model.tri_v, hit_filter=AlphaTest(model, KEEP_COVERAGE))


def distortion(references, arms, *, context=None):
    """Sum over whole images so the blur around a missing or extra member counts on both sides of its edge."""
    totals = np.zeros(len(arms))
    offset = 0
    for batch, _, origins, directions in view_batches([ref[0] for ref in references]):
        depth, background = None, 0
        if context is not None:
            depth, background = context(origins, directions, references[offset:offset + len(batch)])
        for i, (mesh, query) in enumerate(arms):
            rgb, hit = stand_ins.draw(mesh, query, origins, directions, depth=depth)
            pixels = np.where(hit[:, None], np.rint(rgb * stand_ins.RGB_MAX), background).astype(np.uint8)
            for j, picture in enumerate(np.split(pixels, len(batch))):
                reference = references[offset + j][1]
                image = Image.fromarray(picture.reshape(*reference.size, -1))
                totals[i] += blurred_delta_e(image, reference).sum()
        offset += len(batch)
    return totals


def compare_group(src, group, shape, rows, references, query, geometry, masked, shade, *, variants=None):
    """Compare the two arms only on faces with a visible source hit on the group."""
    targets = np.zeros(len(src.tri_v) + 1, bool)
    targets[rows] = True
    visible = [face for face in references if targets[face[2]].any()]

    def context(origins, directions, batch):
        active = targets[np.concatenate([ref[2] for ref in batch])]
        depth = np.concatenate([ref[3] for ref in batch])
        background = np.concatenate([np.asarray(ref[1]).reshape(-1, stand_ins.RGB_CHANNELS) for ref in batch])
        depth[active], background[active] = np.inf, 0
        for hits, rays, points in query.hit_rounds(origins, directions, active):
            outside = ~targets[hits]
            rest = rays[outside]
            active[rest] = False
            if len(rest):
                background[rest] = shade(hits[outside], points[outside], directions[rest])
            depth[rest] = np.linalg.norm(points[outside] - origins[rest], axis=1)
        return depth, background

    if variants is not None:
        return variants(lambda arm: float(distortion(visible, [arm], context=context)[0]) if visible else 0.)
    if not visible:
        return 0., 0.
    alternative = (card_arm(src, [masked]) if masked is not None else
                   (geometry, RayQuery(geometry.positions, geometry.tris)))
    arms = [card_arm(src, [(group, shape, None)]), alternative]
    return tuple(map(float, distortion(visible, arms, context=context)))


def score_groups(pricing, accepted, rows, keep, allocations=None):
    """Return the rate, group scores and the chosen geometry and masked floors. Each sweep allocation and priced
    group is progress for a bake stage's guard, which would otherwise take an hours-long sweep for hung."""
    from r3d.cards.emit import masked_floor

    src, settings, scene = pricing.src, pricing.settings, pricing.scene
    query, budget, probes = pricing.query, pricing.budget, pricing.probes
    job, bounce = pricing.job, pricing.bounce
    if probes is None:
        probes = probe_views(settings, scene, source=src, query=query)
    side = probe_face(settings)
    views = [(side, side, probes.face_lens, pose) for pose in probes.held_out]
    lit = job and job.bake
    if lit:
        normals = corner_normals(src.p, src.tri_v)
        double = np.array([name in settings.double_sided for name in src.names])

    def shade(hits, points, directions):
        bary = hit_barycentrics(src.p, src.tri_v, hits, points)
        albedo = hit_albedo(src, hits, bary, query=query)
        if not lit:
            return encode_srgb8(albedo)
        n = np.einsum("ij,ijk->ik", bary, normals[hits])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), np.finfo(float).eps)
        two = double[src.tri_m[hits]]
        reverse = (n * directions).sum(axis=1) > 0
        back = reverse & two & src.two_sided
        n[reverse & ~back] *= -1
        colours = lit_colour(src, job, scene, points, n, albedo, np.zeros(len(n)), two & src.two_sided, query, bounce)
        front = colours[:, :RGB_CHANNELS]
        if back.any():
            front[back] = colours[back, RGB_CHANNELS:]
        return front

    reuse = pricing.reuse
    terms = reuse.get('terms') if reuse is not None else None
    keys = group_keys(src, accepted, rows) if reuse is not None else []
    references = reuse.get('references') if reuse is not None else None
    if references is None:
        references = list(probe_source(src, query, views, side, shade))
        if reuse is not None:
            reuse['references'] = references
    costs = [report.get('drawn', len(shape['tris']) * len(group.copies)) for group, shape, report in accepted]
    masks = {}
    if job is not None:
        for i, (group, shape, _) in enumerate(accepted):
            masked = masked_floor(src, group, shape['rule'], settings.alpha_keep)
            if masked is not None:
                masks[i] = masked

    if lit:
        for group, shape, _ in [*accepted, *masks.values()]:
            shade_cards(src, job, scene, group.placed(), shape, query, bounce)

    share, rate = FLOOR_SHARE, 0.
    forced = set()
    if terms is not None:
        share, rate, bounded = terms
        forced = {i for i, key in enumerate(keys) if key in bounded}
        # Strip selection replaces the candidate and changes its report. A retry needs both originals.
        originals = [(shape.copy(), report.copy()) for _, shape, report in accepted]
    elif allocations is not None and budget and references:
        step = int(np.ceil(budget * RATE_STEP_SHARE))
        offsets = [0] + [sign * k * step for k in range(1, RATE_STEPS + 1) for sign in (1, -1)
                         if budget + sign * k * step > 0]
        samples = []
        for allocated in allocations(accepted, np.zeros(len(src.tri_v), bool), offsets, []):
            share = allocated.mesh_report.get('floor_share', share)
            arm = card_arm(src, accepted, allocated)
            error, = distortion(references, [arm])
            samples.append((allocated.mesh_report.get('scene_total', len(arm[0].tris)), float(error)))
            del allocated, arm
            progressed()
        log(f"cards: budget {budget}, step {step}, floor {share:g}, held-out faces {len(views)}, (drawn, D) {samples}")
        rate = sweep_rate(samples, samples[0][0])

    strips = {}
    baseline = costs.copy()

    def prices():
        cached = reuse.get('groups', {}) if terms is not None else {}
        missing = {i for i, key in enumerate(keys) if key not in cached} if cached else None
        if missing is None or missing:
            savings, _ = group_savings(src, rows, shares=(share,), targets=missing)
        scores, meshes = {}, {}
        for i, (group, shape, report) in enumerate(accepted):
            if cached and keys[i] in cached:
                scores[i], mesh, strip = cached[keys[i]]
                if mesh is not None:
                    meshes[i] = mesh
                if strip is not None:
                    shape.clear()
                    shape.update(strip[0])
                    report.update(strip[1])
                    costs[i] = report['drawn']
                continue
            geometry = None
            if i not in masks:
                geometry, owners = geometry_arm(src, group, rows[i], share)
                meshes[i] = rows[i], geometry, owners
                if lit:
                    mesh, _ = shade_placed(src, job, scene, geometry.positions, geometry.rgb, geometry.tris,
                                           geometry.materials, query, bounce, preserve_corners=True)
                    geometry = stand_ins.StandIn('geometry', *mesh, None)
            args = src, group, shape, rows[i], references, query, geometry, masks.get(i), shade
            if 'strips' in shape:
                from r3d.cards.strip import price_strips

                strips[i] = []
                errors = compare_group(*args, variants=lambda score: price_strips(
                    pricing, group, shape, report, rows[i], geometry, score, strips[i]))
            else:
                errors = compare_group(*args)
            scores[i] = int(savings[i, 0]), *errors
            progressed()
        return scores, meshes

    scores, meshes = prices()

    def choose(*, bounded=False):
        from r3d.cards.strip import select_strip

        for i, options in strips.items():
            if bounded or i in forced:
                options = [s for s in options if s[0] <= baseline[i]]
            costs[i], error = select_strip(*accepted[i], options, rate)
            saving, _, geometry = scores[i]
            scores[i] = saving, error, geometry
        return tuple(i in forced or card_wins(cost, scores[i], rate) for i, cost in enumerate(costs))

    def selection(choice):
        held = [mesh for i, mesh in meshes.items() if not choice[i]]
        textured = [mask for i, mask in masks.items() if not choice[i]]
        return held, textured

    def feasible(choice):
        if allocations is None or not budget or not references:
            return True
        if terms is None and all(choice) and all(costs[i] <= baseline[i] for i in strips):
            return True
        held, textured = selection(choice)
        selected = [accepted[i] for i in np.flatnonzero(choice)] + textured
        returned = np.zeros(len(src.tri_v), bool)
        for ids, _, _ in held:
            returned[ids] = True
        try:
            next(allocations(selected, returned, [0], held))
            return True
        except BudgetError as error:
            log(f"cards: infeasible at lambda {rate:.6g}: {error}")
            return False

    choice = choose()
    fallback = not feasible(choice)
    if fallback and terms is not None:
        log("cards: window selection infeasible at the uncut rate; repeating the full sweep")
        for (_, shape, report), (candidate, initial) in zip(accepted, originals, strict=True):
            shape.clear()
            shape.update(candidate)
            report.clear()
            report.update(initial)
        return score_groups(replace(pricing, reuse=None), accepted, rows, keep, allocations)
    if fallback:
        switches = sorted((card - geometry) / (saving - costs[i])
                          for i, (saving, card, geometry) in scores.items()
                          if saving > costs[i] and not choice[i])
        if switches:
            rate = nextafter(max(rate, switches[(len(switches) - 1) // 2]), inf)
            log(f"cards: retry at lambda {rate:.6g}")
            choice = choose()
            fallback = not feasible(choice)
        if fallback:
            log("cards: using the feasible all-card allocation")
            choose(bounded=True)
            choice = tuple(keep)
    for i, (_, _, report) in enumerate(accepted):
        report['floor_share'] = share
        if fallback or i in forced:
            report['budget_fallback'] = True
        report['held_triangles'] = masks[i][2]['drawn'] if i in masks else len(meshes[i][1].tris)
    if reuse is not None and terms is None:
        reuse['terms'] = share, rate, keys if fallback else []
        reuse['groups'] = {
            key: (scores[i], meshes.get(i), (shape.copy(), report.copy()) if i in strips else None)
            for i, (key, (_, shape, report)) in enumerate(zip(keys, accepted, strict=True))}
    elif terms is not None:
        reuse['applied'] = True
    return rate, scores, *selection(choice)
