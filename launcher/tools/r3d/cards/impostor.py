"""Bake and measure the final geometry level of a carved prototype."""

from dataclasses import dataclass
from functools import lru_cache, partial
from itertools import product
from types import SimpleNamespace
from typing import NamedTuple

import numpy as np
from scipy.ndimage import binary_erosion

from render.colour_maths import GAMMA, SRGB_BYTE_MAX
from render.render_compare import delta_e76
from r3d.cards import IMPOSTOR_TEXELS
from r3d.cards.bake import bake_card, lit_texels, prototype_samples
from r3d.cards.choose import plane_axes
from r3d.cards.emit import cut_shape, quad_positions
from r3d.batch.copy_batches import FAR_AXIAL, FAR_CARDS
from r3d.cards.far_chain import FarLevel, fixed_plane, shape_sphere
from r3d.cards.volume import card_yaw, crossed_cards, placed_cards, ring_directions
from r3d.geometry import compact, hit_barycentrics
from r3d.light import AlphaTest
from r3d.lit_mesh import RGB_CHANNELS, cut_count, object_cuts, panel_colour, rgb888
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
SWEEP_CARD_QUERIES = 2
SWEEP_MESH_CUTS = 2
BACKGROUND_ID = -1
MASK_CUT = 0.5
# Schaufler's validity bound for a planar impostor: its error stays under one output pixel.
IMPOSTOR_MAX_DEVIATION_PX = 1.0
# A turning billboard has no fixed plane, so its picture is judged instead: a mean CIE76 difference up to a
# just-noticeable one, about 2.3 (Sharma 2003).
AXIAL_MAX_MEAN_DE76 = 2.3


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
    kind: int = FAR_CARDS
    mean_de76: float | None = None

    def passes(self):
        return self.iou >= self.level_iou and self.wrong_order <= self.level_wrong_order

    def summed_passes(self):
        return self.summed_iou >= self.summed_level_iou and self.summed_wrong_order <= self.summed_level_wrong_order

    def switches(self):
        if fixed_plane(self.kind):
            return self.summed_passes() and self.deviation_px <= IMPOSTOR_MAX_DEVIATION_PX
        return self.summed_passes() and self.mean_de76 is not None and self.mean_de76 <= AXIAL_MAX_MEAN_DE76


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
    return bool(rows) and all(row.switches() for row in rows)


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
        """The projected error a far copy stays far under: the LOD tolerance plus its hysteresis."""
        return self.tolerance + self.hysteresis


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
    hit, depth, tri = query.first_hits(origins, directions)
    ids = np.full(len(hit), BACKGROUND_ID)
    ids[hit] = owners[tri[hit]]
    return ids, np.where(hit, depth, np.inf)


def single_card(impostor):
    """Whether the impostor holds one card: crossed cards bounded by a flat shape keep only its own plane. Such a card
    draws the shape's own surface again, so switching to it costs the baked vertex light the geometry carries."""
    return len(impostor.shape['page_of_card']) == 1


def coarsest_triangles(mesh):
    """The triangles of the cut a copy draws with every group coarsened: the fewest its geometry ever draws."""
    return cut_count(mesh, object_cuts(mesh)[-1])


class DrawnCut(NamedTuple):
    positions: np.ndarray
    triangles: np.ndarray
    faces: np.ndarray
    vertices: np.ndarray
    double_sided: np.ndarray


def drawn_levels(mesh, reflect):
    """The stored cut a copy draws at an error tolerance in model units, in the prototype frame shared by the
    impostor: every group whose error is within the tolerance is coarsened, as the cut ranks them."""
    cuts = object_cuts(mesh)
    errors = np.sort(np.asarray(mesh.groups)[:, 4]) / mesh.position_scale if mesh.lod is not None else np.zeros(0)
    positions = (mesh.pos / mesh.position_scale) * np.diag(reflect)

    @lru_cache(maxsize=SWEEP_MESH_CUTS)
    def geometry_at(cut):
        clusters = [cluster for cluster, shown in zip(mesh.clusters, cuts[cut]) if shown]
        faces = np.concatenate([np.arange(base, base + count) for _, _, base, count, *_ in clusters])
        points, triangles, vertices = compact(positions, mesh.tris[faces], return_used=True)
        double_sided = np.repeat([bool(cluster[-1]) for cluster in clusters], [cluster[3] for cluster in clusters])
        return DrawnCut(points, triangles, faces, vertices, double_sided)

    def at(tolerance):
        return geometry_at(int(np.searchsorted(errors, tolerance, side='right')))

    return at


def switch_counts(source, actual, object_id):
    before, after = source == object_id, actual == object_id
    wrong = (before ^ after) & (source != BACKGROUND_ID) & (actual != BACKGROUND_ID)
    counts = tuple(int(np.count_nonzero(mask)) for mask in (before & after, before | after, wrong))
    return counts, wrong


def switch_metrics(counts):
    (common, union, wrong), (level_common, level_union, level_wrong) = counts.tolist()
    return common / union if union else 1.0, level_common / level_union if level_union else 1.0, wrong, level_wrong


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


def cut_pixel_colours(query, cut, keys, flat, triangles, points, directions):
    """Read the copy's baked scene light and tone mapping at the drawn cut's visible hits."""
    if flat:
        rgb = keys[cut.faces[triangles]]
    else:
        bary = hit_barycentrics(query.positions, query.tris, triangles, points)
        rgb = np.einsum('ij,ijk->ik', bary, keys[cut.vertices[query.tris[triangles]]])
    front = rgb[:, :RGB_CHANNELS]
    if rgb.shape[1] > RGB_CHANNELS:
        corners = query.positions[query.tris[triangles]]
        normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        back = cut.double_sided[triangles] & (np.einsum('ij,ij->i', normal, directions) > 0)
        front = np.where(back[:, None], rgb[:, RGB_CHANNELS:], front)
    if flat:
        front = rgb888(panel_colour(np.rint(front)))
    return np.clip(front, 0, SRGB_BYTE_MAX) / SRGB_BYTE_MAX


def sweep_view(versions, object_id, eye, centre, extent, camera, size, to_source, *, card_to_base=None,
               shade_cut=None, colour_total=None):
    """Compare the source, mesh cut and card on one crop, sharing the background query."""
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
    source_query, owners, background_query, background_owners, level_query, card_query = versions
    source, _ = first_ids(source_query, owners, origins, directions)
    background, depth = first_ids(background_query, background_owners, origins, directions)
    level_hit, level_depth, level_tri = level_query.first_hits(origins, directions)
    # At equal depth the existing background owns the pixel.
    level_visible = level_hit & (level_depth < depth)
    if shade_cut is not None:
        points = origins[level_visible] + level_depth[level_visible, None] * directions[level_visible]
        truth = shade_cut(level_tri[level_visible], points, directions[level_visible])
    if card_to_base is not None:
        matrix, pivot = card_to_base
        origins = place(origins - pivot, matrix, pivot)
        directions = place(directions, matrix, 0)
    card_hit, card_depth, card_tri = card_query.first_hits(origins, directions)
    card_visible = card_hit & (card_depth < depth)
    if shade_cut is not None:
        shared = level_visible & card_visible
        points = origins[shared] + card_depth[shared, None] * directions[shared]
        linear = card_query.hit_filter.rgba(card_tri[shared], points)[:, :RGB_CHANNELS]
        picture = np.zeros_like(truth)
        picture[card_visible[level_visible]] = np.clip(linear, 0, 1) ** (1 / GAMMA)
        colour_total += delta_e76(truth, picture).sum(), len(truth)
    level = np.where(level_visible, object_id, background).reshape(pixels.shape)
    actual = np.where(card_visible, object_id, background).reshape(pixels.shape)
    source = source.reshape(pixels.shape)
    impostor_counts, wrong = switch_counts(source, actual, object_id)
    level_counts, _ = switch_counts(source, level, object_id)
    return (impostor_counts, level_counts), (source, level, actual, wrong, object_id)


def measured_switch(src, carved, impostor, scene, levels, view, *,
                    details=None, copy_colours=None) -> tuple[int | None, list[SwitchRow]]:
    """Judge the impostor at each height against the level the copy draws there: `levels[object_id](tolerance)`
    is the cut at a model-space tolerance, and a height projects the copy's sphere so that `view.tolerance` pixels of
    the measured picture span that tolerance. `view.panel_scale` is the panel's pixels per measured pixel, in which
    each row states the impostor's card deviation as parallax at the copy's nearest point."""
    camera = getattr(getattr(scene, 'camera', None), 'component', None)
    if camera is None or camera.region is None:
        return None, []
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
    counts, colours = {}, {}
    measure_colour = not fixed_plane(impostor.kind)
    for copy, _ in carved['copies']:
        object_id = int(copy.object_name)
        source_centre = place(centre[None], copy.linear, copy.position)[0]
        world_centre = (source_centre if view.placement is None else
                        place(source_centre[None], view.placement.matrix, view.placement.position)[0])
        eyes = sweep_eyes(world_centre, distances, camera.region)
        if not any(len(view) for view in eyes):
            continue
        keep = src.tri_o != object_id
        background = with_triangles(src, src.tri_v[keep], src.tri_t[keep], src.tri_m[keep])
        background_query = RayQuery(background.p, background.tri_v, variant=view.query.variant,
                                    hit_filter=AlphaTest(background, alpha, None if hidden is None else hidden[keep]))
        background_owners = src.tri_o[keep]
        shapes = impostor.shapes()

        inverse_linear = np.linalg.inv(copy.linear)

        @lru_cache(maxsize=SWEEP_CARD_QUERIES)
        def card_model(index):
            shape = shapes[index]
            model = placed_cards(shape, [copy], nearest=True, mask_mips=True)
            sizes = np.asarray([model.textures[material].size[0] for material in model.tri_m])
            query = RayQuery(model.p, model.tri_v, variant=view.query.variant,
                             hit_filter=AlphaTest(model, alpha or MASK_CUT))
            return SimpleNamespace(model=model, query=query, texels=model.uv[model.tri_t] * sizes[:, None, None],
                                   mips=np.zeros_like(model.tri_m), levels=len(shape['pages'][0].levels))

        def cut(pixels):
            return levels[object_id](view.tolerance * 2 * radius / pixels)

        points = src.p[src.tri_v[~keep]].reshape(-1, 3)
        extent = np.linalg.norm(points - source_centre, axis=1).max()
        previous = None
        for pixels in steps:
            positions, tris = cut(pixels)[:2]
            if tris is not previous:
                extent = max(extent, np.linalg.norm(place(positions, copy.linear, copy.position) -
                                                    source_centre, axis=1).max())
                previous = tris
        extent *= scale

        previous = None
        for pixels, bearings in zip(steps, eyes):
            if not len(bearings):
                continue
            drawn = cut(pixels)
            positions, tris = drawn[:2]
            if tris is not previous:
                level_query = RayQuery(place(positions, copy.linear, copy.position), tris, variant=view.query.variant)
                shade_cut = (partial(cut_pixel_colours, level_query, drawn, *copy_colours[object_id])
                             if measure_colour else None)
                previous = tris
            colour_total = colours.setdefault(pixels, np.zeros(2)) if measure_colour else None
            for eye in bearings:
                toward = eye if to_source is None else place(eye[None], *to_source)[0]
                direction = inverse_linear @ (toward - copy.position)
                index = impostor.view(direction)
                shown = card_model(index)
                model = shown.model
                positions = model.p
                card_to_base = None
                # Mips use the turned corners. Tracing turns the rays back into the query's base frame.
                if impostor.symmetric or impostor.kind == FAR_AXIAL:
                    turn = card_yaw(direction)
                    positions = place(shapes[index]['positions'], copy.linear @ turn, copy.position)
                    card_to_base = copy.linear @ turn.T @ inverse_linear, copy.position
                corners = positions[model.tri_v]
                if view.placement is not None:
                    corners = place(corners.reshape(-1, 3), view.placement.matrix,
                                    view.placement.position).reshape(corners.shape)
                mips = projected_mask_levels(corners, shown.texels, eye, world_centre, focal, camera.near_z,
                                             shown.levels)
                if not np.array_equal(mips, shown.mips):
                    masked = with_triangles(model, model.tri_v, model.tri_t, model.tri_m + mips)
                    shown.query.hit_filter = AlphaTest(masked, alpha or MASK_CUT)
                    shown.mips = mips
                versions = (view.query, src.tri_o, background_query, background_owners, level_query, shown.query)
                card_extent = np.linalg.norm(corners - world_centre, axis=2).max()
                values, crop = sweep_view(versions, object_id, eye, world_centre, max(extent, card_extent),
                                          camera, view.size, to_source, card_to_base=card_to_base,
                                          shade_cut=shade_cut, colour_total=colour_total)
                total = counts.setdefault(pixels, np.zeros_like(values))
                total += values
                if details is not None:
                    common, union, wrong = values[0]
                    rank = wrong, union - common - wrong
                    detail = details.setdefault(pixels, SwitchDetail([], crop, rank))
                    where = eye if to_source is None else place(eye[None], *to_source)[0]
                    detail.distances.append(float(np.linalg.norm(where - source_centre)))
                    if rank > detail.rank:
                        detail.crop, detail.rank = crop, rank
        card_model.cache_clear()
        del versions, background_query, level_query, shade_cut, shown
    if not counts:
        return None, []
    switch, rows = None, []
    summed = np.zeros_like(next(iter(counts.values())))
    for pixels in reversed(ladder):
        if pixels in counts:
            summed += counts[pixels]
            deviation_px = impostor.deviation * pixels * view.panel_scale / (2 * radius)
            total_de76, samples = colours.get(pixels, (0, 0))
            mean_de76 = float(total_de76 / samples) if samples else None
            row = SwitchRow(pixels, *switch_metrics(counts[pixels]), *switch_metrics(summed), deviation_px,
                            impostor.kind, mean_de76)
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


def make_impostor(src, carved, keep_alpha, seed, radiance=lambda points, normal: 1.0,
                  tonemap_white=0.0) -> FarLevel | None:
    sampled = prototype_samples(src, carved, keep_alpha, seed)
    if sampled is None:
        return None
    first, material, bounds, triangles, query, points, area = sampled
    candidates = crossed_cards(points, area, bounds, bounded=True)
    if not candidates:
        return None
    texel_size = max(max(card['hi'] - card['lo']) for card in candidates) / IMPOSTOR_TEXELS
    quads, colours, masks, cards = [], [], [], []
    openness_sum = card_area = 0.0
    for card in candidates:
        baked = bake_card(dict(card, texel_size=texel_size), query, linear_albedo=True)
        if baked is None:
            continue
        card, mask, albedo, _, points = baked
        quads.append(quad_positions(card))
        colours.append(lit_texels(mask, albedo, points, card['n'], radiance, tonemap_white))
        masks.append(mask)
        cards.append(card)
        extent = (card['hi'] - card['lo']).prod()
        covered = np.count_nonzero(mask)
        openness_sum += (1 - covered / row_span_count(mask)) * extent
        card_area += extent
    if not cards:
        return None
    silhouette, depth = view_errors(query, bounds, quads, cards, masks, texel_size)
    openness = float(openness_sum / card_area)
    shape = cut_shape(src.names[material], material, masks, colours, cards, first)
    return FarLevel(FAR_CARDS, shape, max(silhouette, depth), 0, False,
                    card_deviation(bounds, triangles, cards), silhouette, depth, openness)
