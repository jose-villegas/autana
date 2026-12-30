"""Bake and measure the final geometry level of a carved prototype."""

from dataclasses import dataclass, replace
from itertools import product
from types import SimpleNamespace

import numpy as np
from scipy.ndimage import binary_erosion

from r3d.cards.bake import bake_card
from r3d.cards.choose import material_samples, plane_axes
from r3d.cards.emit import card_corners, local_shape, masked_shape
from r3d.cards.pages import PAIR_MASK_SIDES
from r3d.cards.volume import crossed_cards, replace_with_cards, ring_directions
from r3d.geometry import compact, face_normals
from r3d.light import AlphaTest
from r3d.lit_mesh import cut_count, object_cuts
from r3d.mesh_source import with_triangles
from r3d.objects.instances import place
from r3d.poses import camera_basis, camera_rays, focal_px
from r3d.ray_query import RayQuery

SILHOUETTE_SAMPLES_PER_TEXEL = 2
# The sweep's smallest height in pixels; each octave above it adds its 1.5x half-step.
IMPOSTOR_SWEEP_MIN_PIXELS = 4
IMPOSTOR_SWEEP_EYES = 8
IMPOSTOR_SWEEP_REGION_SAMPLES = 3
IMPOSTOR_SWEEP_DIRECTION_DECIMALS = 12
BACKGROUND_ID = -1
MASK_CUT = 0.5
# Opaque texels of a card whose light is measured.
LIT_TEXELS = 512


@dataclass(frozen=True)
class Impostor:
    shape: dict
    silhouette: float
    depth: float
    openness: float
    error: float
    # The largest distance from the prototype's geometry to its nearest card (a billboard cloud's epsilon).
    deviation: float = 0.0
    # A view-dependent impostor: one shape a view, and view_of(direction) the view a unit copy-local direction toward
    # the eye draws.
    views: tuple = ()
    view_of: object = None

    def shapes(self):
        return self.views or (self.shape,)

    def view(self, direction):
        """The view toward `direction`, any copy-local vector toward the eye: its length (a copy's scale) is dropped."""
        if self.view_of is None:
            return 0
        direction = np.asarray(direction, dtype=float)
        return self.view_of(direction / np.linalg.norm(direction))


@dataclass(frozen=True)
class SwitchRow:
    pixels: int
    iou: float
    level_iou: float
    wrong_order: int
    level_wrong_order: int
    summed_iou: float
    summed_level_iou: float
    summed_wrong_order: int
    summed_level_wrong_order: int
    # The largest card deviation as on-screen parallax in panel pixels at this height.
    deviation_px: float
    source_pixels: int = 0
    summed_source_pixels: int = 0
    # Whether the views at this height hold up (views_hold).
    holds: bool = True

    def measured(self):
        """Some summed view saw the source; an empty union is no evidence of agreement."""
        return self.summed_source_pixels > 0

    def passes(self):
        return self.iou >= self.level_iou

    def summed_passes(self):
        return self.summed_iou >= self.summed_level_iou

    def switches(self):
        """The impostor may stand in at this height: the summed picture saw the source and is no worse than the
        level's. The level drawn there has its own error, so the impostor is held to that and to no limit of its own.
        A pixel in the wrong order is already lost from the overlap; counted again, a level that draws nothing wins."""
        return self.measured() and self.summed_passes() and self.holds


@dataclass
class SwitchDetail:
    distances: list[float]
    crop: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]
    rank: tuple[int, ...]


def sweep_pixels(height):
    """Sweep heights from the smallest up to the picture's full height, largest first: each octave of the smallest
    and its 1.5x half-step, then the full height itself."""
    steps, octave = {int(height)}, IMPOSTOR_SWEEP_MIN_PIXELS
    while octave < height:
        steps.update(step for step in (octave, octave * 3 // 2) if step < height)
        octave *= 2
    return tuple(sorted(steps, reverse=True))


def always_card(rows):
    """A copy whose impostor may stand in at every measured height needs no level, so its impostor stands in for
    its geometry everywhere."""
    return any(row.measured() for row in rows) and all(row.switches() for row in rows if row.measured())


def shape_sphere(carved):
    positions = carved['positions']
    centre = (positions.min(axis=0) + positions.max(axis=0)) / 2
    return centre, float(np.linalg.norm(positions - centre, axis=1).max())


@dataclass(frozen=True)
class SwitchView:
    """Where the switch is measured: the camera region's query (None without a region), the sweep's picture size,
    its scale to the panel, the tolerance and hysteresis in its pixels, and the asset's world placement."""
    query: object
    size: tuple
    panel_scale: float
    tolerance: float
    hysteresis: float
    placement: object = None

    @property
    def limit(self):
        """The projected error a copy turns far under: the LOD tolerance less its hysteresis."""
        return self.tolerance - self.hysteresis

    @property
    def held(self):
        """The projected error up to which a copy coming nearer still holds a coarse level or its far card."""
        return self.tolerance + self.hysteresis


def replaced_level(meshes, carved, switch_px, rows, view):
    """(height, error) of the first coarse level the impostor takes the place of: the one a copy still holds at the
    largest height it switches at. A level that is better at a larger height stays, with every finer one; an impostor
    that beats none further down follows it, with the error a copy just lets go of at that height. (height, None) where
    only the finest level is drawn."""
    errors = [np.asarray(mesh.groups)[:, 4] / mesh.position_scale for mesh in meshes if mesh.lod is not None]
    better, after = 0.0, (None, None)
    for row in rows:
        limit = view.held * 2 * shape_sphere(carved)[1] / row.pixels
        held = [float(error[error <= limit].max()) for error in errors if (error <= limit).any()]
        if not held or not row.measured():
            continue
        if not row.switches():
            better, after = max(held), (None, None)
        elif min(held) > better:
            return row.pixels, min(held)
        elif after[0] is None:
            after = row.pixels, limit
    return after if better else (switch_px, None)


def with_switch_error(impostor, carved, switch_px, limit_px, replaced=None):
    """The impostor with the far error that turns a copy far at `switch_px`: its projected error is then `limit_px`,
    the LOD tolerance less its hysteresis. It stays far a little closer than that, so that it never flickers. One that
    takes the place of a level has the error `replaced` of that level, so it is drawn just where the level would be."""
    if switch_px is None:
        return impostor
    if replaced is not None:
        return replace(impostor, error=replaced)
    _, radius = shape_sphere(carved)
    return replace(impostor, error=max(impostor.error, limit_px * 2 * radius / switch_px))


def region_shell_points(centre, distance, samples, region):
    lo, hi = np.asarray(region)
    vectors = samples - centre
    length = np.linalg.norm(vectors, axis=1)
    eyes = centre + distance * vectors[length > 0] / length[length > 0, None]
    # A thin box can straddle the shell even when none of its sampled bearings hits it.
    closest = np.clip(centre, lo, hi) - centre
    delta = vectors[length >= distance] - closest
    if np.linalg.norm(closest) < distance and len(delta):
        sq = np.einsum('ij,ij->i', delta, delta)
        dot = delta @ closest
        t = (np.sqrt(dot ** 2 + sq * (distance ** 2 - closest @ closest)) - dot) / sq
        eyes = np.concatenate([eyes, centre + closest + np.minimum(t, 1)[:, None] * delta])
    return eyes


def sweep_eyes(centre, distances, region):
    """Choose one set of bearings per copy, retaining only region-valid eyes at each distance."""
    lo, hi = np.asarray(region)
    if not len(distances):
        return []
    samples = np.asarray(list(product(*np.linspace(lo, hi, IMPOSTOR_SWEEP_REGION_SAMPLES).T)))
    vectors = np.concatenate([region_shell_points(centre, distance, samples, region) for distance in distances]) - centre
    bearings = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    _, unique = np.unique(np.round(bearings, IMPOSTOR_SWEEP_DIRECTION_DECIMALS), axis=0, return_index=True)
    bearings = bearings[np.sort(unique)]
    eyes = centre + distances[:, None, None] * bearings
    slack = np.finfo(float).eps * np.maximum(np.maximum(np.abs(lo), np.abs(hi)), distances[:, None])
    inside = ((eyes >= lo - slack[:, None]) & (eyes <= hi + slack[:, None])).all(axis=-1)
    available = inside.any(axis=0)
    coverage = inside.copy()
    azimuth = np.arctan2(bearings[:, 2], bearings[:, 0])
    separation = np.full(len(bearings), np.inf)
    selected = []
    for _ in range(min(IMPOSTOR_SWEEP_EYES, np.count_nonzero(available))):
        ranks = np.lexsort((inside.sum(axis=0), separation, coverage.sum(axis=0), available))
        pick = ranks[-1]
        selected.append(pick)
        coverage[inside[:, pick]] = False
        separation = np.minimum(separation, 1 - np.cos(azimuth - azimuth[pick]))
        available[pick] = False
    return [np.clip(positions[selected][seen[selected]], lo, hi) for positions, seen in zip(eyes, inside)]


def first_ids(query, owners, origins, directions):
    hit, _, tri = query.first_hits(origins, directions)
    return np.where(hit, owners[np.where(hit, tri, 0)], BACKGROUND_ID)


def single_card(impostor):
    """Whether the impostor holds one card: crossed cards bounded by a flat shape keep only its own plane. Such a card
    draws the shape's own surface again, so switching to it costs the baked vertex light the geometry carries."""
    return len(impostor.shape['page_of_card']) == 1


def coarsest_triangles(mesh):
    """The triangles of the cut a copy draws with every group coarsened: the fewest its geometry ever draws."""
    return cut_count(mesh, object_cuts(mesh)[-1])


def drawn_levels(mesh, reflect):
    """The stored cut a copy draws at an error tolerance in model units, in the prototype frame shared by the
    impostor: every group whose error is within the tolerance is coarsened, as the cut ranks them."""
    cuts = object_cuts(mesh)
    errors = np.sort(np.asarray(mesh.groups)[:, 4]) / mesh.position_scale if mesh.lod is not None else np.zeros(0)
    shapes = {}

    def at(tolerance):
        cut = int(np.searchsorted(errors, tolerance, side='right'))
        if cut not in shapes:
            tris = np.concatenate([mesh.tris[base:base + count]
                                   for (_, _, base, count, *_), shown in zip(mesh.clusters, cuts[cut]) if shown])
            shapes[cut] = compact((mesh.pos / mesh.position_scale) * np.diag(reflect), tris)
        return shapes[cut]
    return at


def switch_counts(source, actual, object_id):
    before, after = source == object_id, actual == object_id
    wrong = (before ^ after) & (source != BACKGROUND_ID) & (actual != BACKGROUND_ID)
    counts = tuple(int(np.count_nonzero(mask)) for mask in (before & after, before | after, wrong, before))
    return counts, wrong


def switch_metrics(counts):
    (common, union, wrong, _), (level_common, level_union, level_wrong, _) = counts.tolist()
    return common / union if union else 1.0, level_common / level_union if level_union else 1.0, wrong, level_wrong


def views_hold(views):
    """Whether the impostor covers no less of the source than the level over the views at one height, and overlaps it
    no less from its worst side than the level from its own. The summed overlap takes a card with holes for no worse
    than a level that is a little too large. `views` holds each view's (impostor, level) counts."""
    views = np.asarray(views)
    common, union = views[views[:, 0, -1] > 0][..., :2].transpose(2, 0, 1)
    if not len(common):
        return True
    (covered, level_covered), (worst, level_worst) = common.sum(axis=0), (common / union.clip(1)).min(axis=0)
    return bool(covered >= level_covered and worst >= level_worst)


def projected_mask_levels(corners, texels, eye, centre, focal, near, levels):
    """The per-triangle affine footprint used by r3d_span_textured.c's pick_level."""
    right, up, forward = camera_basis(centre - eye)
    relative = corners - eye
    depth = np.maximum(relative @ forward, near)
    screen = relative @ np.stack([right, up]).T * (focal / depth)[..., None]
    screen_edges = screen[:, 1:] - screen[:, :1]
    uv_edges = texels[:, 1:] - texels[:, :1]
    nondegenerate = np.linalg.det(screen_edges) != 0
    gradient = np.linalg.solve(screen_edges[nondegenerate], uv_edges[nondegenerate])
    rho2 = np.zeros(len(corners))
    rho2[nondegenerate] = np.square(gradient).sum(axis=-1).max(axis=-1)
    steps = 1 << np.arange(1, levels)
    return np.count_nonzero(rho2[:, None] >= np.square(steps), axis=1)


def sweep_view(versions, object_id, eye, centre, extent, camera, size, to_source):
    """First-hit IDs in a pixel-aligned crop shared by all three versions of the copy."""
    width, height = size
    distance = np.linalg.norm(centre - eye)
    if extent < distance:
        half = focal_px(*size, camera.half_fov_short_tan) * extent / np.sqrt(distance ** 2 - extent ** 2)
        left, top = np.maximum(0, np.floor(np.asarray(size) / 2 - half).astype(int))
        right, bottom = np.minimum(size, np.ceil(np.asarray(size) / 2 + half).astype(int))
    else:
        left, top, right, bottom = 0, 0, width, height
    pixels = np.arange(top, bottom)[:, None] * width + np.arange(left, right)
    forward = (centre - eye) / distance
    origins, directions = camera_rays(*size, camera.half_fov_short_tan, eye, forward, 1, pixels=pixels)
    origins += directions * (camera.near_z / (directions @ forward))[:, None]
    if to_source is not None:
        matrix, offset = to_source
        origins, directions = place(origins, matrix, offset), place(directions, matrix, 0)
    source, level, actual = [first_ids(query, owners, origins, directions).reshape(pixels.shape)
                             for query, owners in versions]
    impostor_counts, wrong = switch_counts(source, actual, object_id)
    level_counts, _ = switch_counts(source, level, object_id)
    return (impostor_counts, level_counts), (source, level, actual, wrong, object_id)


def measured_switch(src, carved, impostor, scene, levels, view, *,
                    details=None, apart=None) -> tuple[int | None, list[SwitchRow]]:
    """Judge the impostor at each height against the level the copy draws there: `levels[object_id](tolerance)`
    is the cut at a model-space tolerance, and a height projects the copy's sphere so that `view.held` pixels of
    the measured picture span that tolerance: the coarsest cut a copy coming nearer still holds there.
    `view.panel_scale` is the panel's pixels per measured pixel, in which each row states the impostor's card deviation
    as parallax at the copy's nearest point. The source rows in the mask
    `apart` have a stand-in of their own, so they stay in every picture as a neighbour."""
    if scene is None or scene.region is None:
        return None, []
    camera = scene.camera.components["camera"]
    centre, radius = shape_sphere(carved)
    if not radius:
        return None, []
    focal = focal_px(*view.size, camera.half_fov_short_tan)
    alpha = getattr(view.query.hit_filter, 'keep_alpha', None)
    hidden = getattr(view.query.hit_filter, 'hidden', None)
    to_source, scale = None, 1.0
    if view.placement is not None:
        inverse = np.linalg.inv(view.placement.matrix)
        to_source = inverse, -inverse @ view.placement.position
        scale = np.linalg.norm(view.placement.matrix, ord=2)
    # Runtime projects errors at the sphere's nearest distance.
    ladder = sweep_pixels(view.size[1])
    steps = np.asarray(ladder)
    nearest = 2 * radius * scale * focal / steps
    usable = nearest >= camera.near_z
    steps, distances = steps[usable], nearest[usable] + radius * scale
    counts, every = {}, {}
    for copy, _ in carved['copies']:
        object_id = int(copy.object_name)
        source_centre = place(centre[None], copy.linear, copy.position)[0]
        world_centre = (source_centre if view.placement is None else
                        place(source_centre[None], view.placement.matrix, view.placement.position)[0])
        eyes = sweep_eyes(world_centre, distances, scene.region)
        if not any(len(view) for view in eyes):
            continue
        source_owners = src.tri_o if apart is None else np.where(
            apart & (src.tri_o == object_id), src.tri_o.max() + 1, src.tri_o)
        keep = source_owners != object_id

        def version(model, added, cutoff):
            masked = None if hidden is None else np.concatenate([hidden[keep], np.zeros(added, dtype=bool)])
            owners = np.concatenate([source_owners[keep], np.full(added, object_id)])
            return RayQuery(model.p, model.tri_v, variant=view.query.variant,
                            hit_filter=AlphaTest(model, cutoff, masked)), owners

        def level_mesh(pixels):
            """The cut drawn at `pixels`, placed, and its triangles: one array object per cut."""
            level_points, level_tris = levels[object_id](view.held * 2 * radius / pixels)
            return place(level_points, copy.linear, copy.position), level_tris

        def level_version(level_points, level_tris):
            level = with_triangles(src, np.concatenate([src.tri_v[keep], level_tris + len(src.p)]),
                                   np.concatenate([src.tri_t[keep], np.zeros_like(level_tris)]),
                                   np.concatenate([src.tri_m[keep], np.full(len(level_tris), len(src.textures))]),
                                   p=np.concatenate([src.p, level_points]), textures=[*src.textures, None])
            return version(level, len(level_tris), alpha)

        cards = {}

        def card_version(index):
            """The source with this copy drawn as view `index`'s cards, and what its mask levels are picked from."""
            if index not in cards:
                shape = impostor.shapes()[index]
                replacement = replace_with_cards(src, shape, [copy], keep, nearest=True, source_alpha=bool(alpha),
                                                 mask_mips=True)
                card_faces = slice(-len(shape['tris']), None)
                card_tris = replacement.tri_v[card_faces]
                corners = replacement.p[card_tris.ravel()]
                if view.placement is not None:
                    corners = place(corners, view.placement.matrix, view.placement.position)
                materials = replacement.tri_m[card_faces]
                page_sides = np.asarray([replacement.textures[material].size[0] for material in materials])
                texels = replacement.uv[replacement.tri_t[card_faces]] * page_sides[:, None, None]
                cards[index] = SimpleNamespace(
                    replacement=replacement, faces=card_faces, query=version(replacement, len(shape['tris']),
                                                                             alpha or MASK_CUT),
                    corners=corners.reshape(*card_tris.shape, -1), texels=texels,
                    levels=len(shape['pages'][0].levels), mips=np.zeros(len(materials), dtype=int))
            return cards[index]

        versions = [(view.query, source_owners), None, None]
        level_points = np.concatenate([level_mesh(pixels)[0] for pixels in steps])
        card_points = [place(shape['positions'], copy.linear, copy.position) for shape in impostor.shapes()]
        points = np.concatenate([src.p[src.tri_v[~keep]].reshape(-1, 3), *card_points, level_points])
        extent = np.linalg.norm(points - source_centre, axis=1).max() * scale
        shown_level = None
        for pixels, views in zip(steps, eyes):
            # Each version holds the whole source and its textures. A lower height never draws a finer cut again, so
            # one version is kept at a time.
            mesh = level_mesh(pixels) if len(views) else None
            if mesh is not None and mesh[1] is not shown_level:
                shown_level, versions[1] = mesh[1], None
                versions[1] = level_version(*mesh)
            for eye in views:
                toward = eye if to_source is None else place(eye[None], *to_source)[0]
                shown = card_version(impostor.view(np.linalg.solve(copy.linear, toward - source_centre)))
                versions[2] = shown.query
                mips = projected_mask_levels(shown.corners, shown.texels, eye, world_centre, focal, camera.near_z,
                                             shown.levels)
                if not np.array_equal(mips, shown.mips):
                    tri_m = shown.replacement.tri_m.copy()
                    tri_m[shown.faces] += mips
                    model = with_triangles(shown.replacement, shown.replacement.tri_v, shown.replacement.tri_t, tri_m)
                    mask_filter = shown.query[0].hit_filter
                    shown.query[0].hit_filter = AlphaTest(model, mask_filter.keep_alpha, mask_filter.hidden)
                    shown.mips = mips
                values, crop = sweep_view(versions, object_id, eye, world_centre, extent, camera, view.size, to_source)
                total = counts.setdefault(pixels, np.zeros_like(values))
                total += values
                every.setdefault(pixels, []).append(values)
                if details is not None:
                    common, union, wrong, _ = values[0]
                    rank = wrong, union - common - wrong
                    detail = details.setdefault(pixels, SwitchDetail([], crop, rank))
                    where = eye if to_source is None else place(eye[None], *to_source)[0]
                    detail.distances.append(float(np.linalg.norm(where - source_centre)))
                    if rank > detail.rank:
                        detail.crop, detail.rank = crop, rank
    if not counts:
        return None, []
    switch, rows = None, []
    summed = np.zeros_like(next(iter(counts.values())))
    for pixels in reversed(ladder):
        if pixels in counts:
            summed += counts[pixels]
            deviation_px = impostor.deviation * pixels * view.panel_scale / (2 * radius)
            # Both comparisons use the same source picture.
            row = SwitchRow(pixels, *switch_metrics(counts[pixels]), *switch_metrics(summed), deviation_px,
                            source_pixels=int(counts[pixels][0, -1]), summed_source_pixels=int(summed[0, -1]),
                            holds=views_hold(every[pixels]))
            rows.append(row)
            if row.switches():
                switch = pixels
    return switch, rows[::-1]


def card_depths(origins, direction, cards, masks):
    """First covered card texel along each parallel ray."""
    nearest = np.full(len(origins), np.inf)
    for card, mask in zip(cards, masks):
        divisor = direction @ card['n']
        if abs(divisor) <= np.finfo(float).eps:
            continue
        relative = origins - card['c']
        distance = -(relative @ card['n']) / divisor
        points = relative + distance[:, None] * direction
        uv = (np.column_stack([points @ card['a'], points @ card['b']]) - card['lo']) / (card['hi'] - card['lo'])
        inside = (distance >= 0) & (distance < nearest) & (uv >= 0).all(axis=1) & (uv < 1).all(axis=1)
        size = np.asarray(mask.shape[::-1])
        x, y = np.minimum((uv[inside] * size).astype(int), size - 1).T
        indices = np.flatnonzero(inside)[mask[y, x]]
        nearest[indices] = distance[indices]
    return nearest


def view_errors(query, bounds, quads, cards, masks, texel_size):
    """Measure silhouette error and the projected-area mean depth error."""
    pixel = texel_size / SILHOUETTE_SAMPLES_PER_TEXEL
    axes = np.eye(bounds.shape[1])
    vertices = np.concatenate([bounds, *quads])
    xor = perimeter = 0
    depth_sum = shared_samples = 0
    for direction in (*axes, *-axes, *ring_directions()):
        right, up = plane_axes(direction)
        xy = np.column_stack([bounds @ right, bounds @ up])
        lo, hi = xy.min(axis=0), xy.max(axis=0)
        width, height = np.maximum(1, np.ceil((hi - lo) / pixel).astype(int))
        x, y = np.meshgrid(*(mid + (np.arange(count) - (count - 1) / 2) * pixel
                             for mid, count in zip((lo + hi) / 2, (width, height))))
        near = (vertices @ direction).min() - pixel
        origins = x.ravel()[:, None] * right + y.ravel()[:, None] * up + near * direction
        source, source_depth, _ = query.first_hits(origins, np.broadcast_to(direction, origins.shape))
        nearest_card = card_depths(origins, direction, cards, masks)
        predicted = np.isfinite(nearest_card)
        shared = source & predicted
        depth_sum += np.abs(source_depth[shared] - nearest_card[shared]).sum()
        shared_samples += np.count_nonzero(shared)
        xor += np.count_nonzero(source ^ predicted)
        outline = source.reshape(height, width)
        perimeter += np.count_nonzero(outline & ~binary_erosion(outline))
    silhouette = xor * pixel / perimeter if perimeter else 0.0
    depth = float(depth_sum / shared_samples) if shared_samples else 0.0
    return silhouette, depth


def card_deviation(vertices, triangles, cards):
    """The largest distance from the geometry to its cards: each triangle stands on the card nearest its farthest
    vertex. A plane's distance peaks at a vertex across a triangle, while the nearest of several planes may peak
    inside it."""
    distances = np.abs(np.stack([(vertices - card['c']) @ card['n'] for card in cards]))
    return float(distances[:, triangles].max(axis=2).min(axis=0).max())


def row_span_count(mask):
    occupied = mask[mask.any(axis=1)]
    return (mask.shape[1] - occupied.argmax(axis=1) - occupied[:, ::-1].argmax(axis=1)).sum()


def stored_texels(pixels):
    """The mask side a card switching in at `pixels` on the panel needs: a texel a pixel, on the smallest page whose
    two masks have it, or the finest there is."""
    return next((side for side in PAIR_MASK_SIDES if side >= pixels), PAIR_MASK_SIDES[-1])


def lit_spots(card, mask, query):
    """Where on the card opaque texels lie, and the point and normal of the source each shows from the front and from
    behind (shade.shade_cards): the light inside a solid is not the light on its skin."""
    y, x = np.nonzero(mask)
    pick = np.linspace(0, len(y) - 1, min(len(y), LIT_TEXELS)).astype(int)
    at = np.column_stack([x[pick] + .5, y[pick] + .5]) / mask.shape[::-1]
    flat = card['lo'] + at * (card['hi'] - card['lo'])
    on_card = card['c'] + flat[:, :1] * card['a'] + flat[:, 1:] * card['b']
    spots, found = np.zeros((2, len(at), 2, 3)), np.zeros((2, len(at)), bool)
    for view, (depth, side) in enumerate(((card['depth'][1], -1), (card['depth'][0], 1))):
        points, ray, tri = query.first_hit(on_card + depth * card['n'], np.tile(side * card['n'], (len(at), 1)))
        normals = face_normals(query.positions, query.tris[tri])[0]
        normals *= np.where(normals @ card['n'] * side > 0, -1, 1)[:, None]
        spots[view, ray] = np.stack([points, normals], axis=1)
        found[view, ray] = True
    hit = found.any(axis=0)
    # A side whose ray slips past a thin edge takes the other side's piece.
    return at[hit], np.stack([np.where(found[view, hit, None, None], spots[view, hit], spots[1 - view, hit])
                              for view in range(2)])


def make_impostor(src, carved, keep_alpha, seed, *, texels=PAIR_MASK_SIDES[-1], apart=None) -> Impostor | None:
    """The cards of a prototype's first copy, without the source rows in the mask `apart`, which are drawn on their
    own. `texels` is the mask's long side."""
    first, _ = carved['copies'][0]
    own = src.tri_o == int(first.object_name)
    ids = np.flatnonzero(own if apart is None else own & ~apart)
    if not len(ids):
        return None
    sub, _, (points, _, area, opaque, hits) = material_samples(src, ids, keep_alpha, seed)
    if not opaque.any():
        return None
    material = int(np.bincount(sub.tri_m[hits[opaque]], weights=area[opaque]).argmax())
    bounds, triangles = compact(sub.p, sub.tri_v)
    candidates = crossed_cards(points[opaque], area[opaque], bounds, bounded=True)
    if not candidates:
        return None
    texel_size = max(max(card['hi'] - card['lo']) for card in candidates) / texels
    query = RayQuery(bounds, triangles, hit_filter=AlphaTest(sub, keep_alpha))
    name = src.names[material]
    kd = src.materials.get(name, {}).get('Kd', (1.0, 1.0, 1.0))
    quads, colours, masks, cards = [], [], [], []
    openness_sum = card_area = 0.0
    for card in candidates:
        baked = bake_card(dict(card, texel_size=texel_size), query)
        if baked is None:
            continue
        card, mask, albedo, coverage = baked
        quad, rgb = card_corners(card, mask, albedo, coverage, kd, src.textures[material])
        quads.append(quad)
        colours.append(rgb)
        masks.append(mask)
        at, spots = lit_spots(card, mask, query)
        cards.append(dict(card, lit_at=(at, spots)) if len(at) else card)
        extent = (card['hi'] - card['lo']).prod()
        covered = np.count_nonzero(mask)
        openness_sum += (1 - covered / row_span_count(mask)) * extent
        card_area += extent
    if not cards:
        return None
    silhouette, depth = view_errors(query, bounds, quads, cards, masks, texel_size)
    openness = float(openness_sum / card_area)
    shape = masked_shape(name, material, quads, colours, masks, cards, side=None, whole=True)
    local_shape(shape, {}, first)
    return Impostor(shape, silhouette, depth, openness, max(silhouette, depth), card_deviation(bounds, triangles, cards))
