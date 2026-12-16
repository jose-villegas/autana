"""Choose a carved shape's budgeted geometry by its unlit appearance from every side."""

from dataclasses import dataclass
from itertools import product

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from render.colour_maths import lab
from r3d import log
from r3d.geometry import (BOX_FACES, bounds_diagonal, closest_point_on_triangles, face_normals, flap_groups,
                          nearest_triangles, object_groups, principal_frame, triangle_areas, triangle_search)
from r3d.lit_mesh import RGB_CHANNELS
from r3d.meshopt import PRUNE, merge_vertex_locks, simplify_sloppy, simplify_with_update, vertex_locks
from r3d.objects.contact import surface_border
from r3d.ray_query import RayQuery
from r3d.simplify import _label_after

# Every side a copy can be seen from, without a scene camera.
VIEW_DIRECTIONS = np.array([v for v in product((-1., 0., 1.), repeat=3) if any(v)])
VIEW_DIRECTIONS /= np.linalg.norm(VIEW_DIRECTIONS, axis=1, keepdims=True)
# About the on-screen diameter of a copy at its p95.
VIEW_PIXELS = 96
# A board: thickness at most a quarter of its width, so planks and slats join while legs and posts do not.
PLATE_RATIO = 0.25
# Slightly misaligned plates may still describe one surface.
PARALLEL_COS = 0.97
# Plane displacement is relative to the whole shape, independent of source units.
PLANE_SHARE = 0.02
# Small gaps between separate plates may be filled by one surface.
TOUCH_SHARE = 0.03
# Numerically equal scores keep the earlier candidate.
ERROR_TIE = 1e-9
# Vertex colours and the two backgrounds use the source's byte channel scale.
RGB_MAX = 255.
# Both windings let a rectangle be seen from either side.
RECTANGLE_TRIS = np.array([[0, 1, 2], [0, 2, 3], [2, 1, 0], [3, 2, 0]])


@dataclass(frozen=True)
class StandIn:
    """One way to bake a carved shape at its budget, in the shape's local frame."""
    kind: str
    positions: np.ndarray
    rgb: np.ndarray
    tris: np.ndarray
    materials: np.ndarray
    kept: np.ndarray | None


# The fit sets the stand-in and copy colours, so collapses price shape alone while simplify_with_update carries colours.
COLOUR_WEIGHT = 0.0


def regular(positions, rgb, tris, materials, budget, options, lock):
    p, c, t, kept = simplify_with_update(positions, rgb, tris, budget, COLOUR_WEIGHT, options, vertex_lock=lock)
    return StandIn('regular', p, c, t, _label_after(tris, materials, kept, t), kept)


def _frame(points):
    centre, axes, local = principal_frame(points)
    return centre, axes, local.min(axis=0), local.max(axis=0)


# Two triangles on each of the six faces, wound outwards in a right-handed frame.
BOX_TRIANGLES = len(BOX_FACES)


def rectangle(centre, axes, low, high):
    """Two-sided plate through the middle of a box in its local frame."""
    middle = (low[0] + high[0]) / 2
    corners = np.array([[middle, low[1], low[2]], [middle, high[1], low[2]],
                        [middle, high[1], high[2]], [middle, low[1], high[2]]])
    return corners @ axes.T + centre, RECTANGLE_TRIS


def oriented_box(points):
    """Fit a box in the plate frame, with a two-sided rectangle for coplanar points."""
    centre, axes, low, high = _frame(points)
    extent = high - low
    if extent[0] <= extent[-1] * np.finfo(axes.dtype).eps:
        return rectangle(centre, axes, low, high)
    corners = np.array(list(product(*zip(low, high))))
    faces = BOX_FACES if np.linalg.det(axes) > 0 else BOX_FACES[:, ::-1]
    return corners @ axes.T + centre, faces


def box_minimum(positions, tris):
    if len(tris) <= len(RECTANGLE_TRIS):
        return len(tris)
    _, faces = oriented_box(positions[np.unique(tris)])
    return min(len(tris), len(faces))


def box_stand_in(positions, rgb, tris, materials):
    """The source itself is the minimum when it has fewer faces than its box."""
    used = np.unique(tris)
    if len(tris) >= len(RECTANGLE_TRIS):
        corners, faces = oriented_box(positions[used])
        if len(faces) <= len(tris):
            values, counts = np.unique(materials, return_counts=True)
            return StandIn('box', corners, np.tile(rgb[used].mean(axis=0), (len(corners), 1)), faces,
                           np.full(len(faces), values[np.argmax(counts)]), None)
    return StandIn('source', positions, rgb, tris, materials, np.arange(len(positions)))


def shape_at_floor(positions, rgb, tris, materials, options, lock=None, *, floor=None):
    """Use the object's surface at its floor count, preserving locked vertices."""
    if floor is None:
        floor = box_minimum(positions, tris)
    source = StandIn('source', positions, rgb, tris, materials, np.arange(len(positions)))
    if floor == len(tris) or (lock is not None and np.any(lock)):
        return source
    groups = flap_groups(positions, tris)
    locks = vertex_locks(positions, tris, flap_groups=groups)
    stand = source
    # Leave room for the sheet if flap faces alone would fill the floor.
    if locks is None or np.count_nonzero(groups >= 0) < floor:
        regular_floor = regular(positions, rgb, tris, materials, floor, options & ~PRUNE, locks)
        if len(regular_floor.tris) == floor:
            return regular_floor
        if len(regular_floor.tris) > floor:
            stand = regular_floor
            faces = simplify_sloppy(positions, tris, floor, locks)
            if len(faces):
                faces, labels = _fill_sloppy_floor(positions, tris, materials, faces, floor)
                if len(faces) == floor:
                    used, local = np.unique(faces, return_inverse=True)
                    return StandIn('regular', positions[used], rgb[used], local.reshape(-1, 3), labels, used)
    if locks is None:
        area = triangle_areas(stand.positions, stand.tris)
        rows = np.argsort(-area, kind='stable')[:floor]
    else:
        stand = source
        sheet = np.flatnonzero(groups < 0)
        area = triangle_areas(positions, tris[sheet])
        rows = sheet[np.argsort(-area, kind='stable')[:floor]]
        flaps = np.flatnonzero(groups >= 0)
        _, slots, counts = np.unique(groups[flaps], return_inverse=True, return_counts=True)
        rows = np.concatenate((rows, flaps[counts.cumsum()[slots] <= floor - len(rows)]))
    rows.sort()
    used, faces = np.unique(stand.tris[rows], return_inverse=True)
    return StandIn('regular', stand.positions[used], stand.rgb[used], faces.reshape(-1, 3), stand.materials[rows],
                   stand.kept[used])


def _fill_sloppy_floor(positions, tris, materials, faces, floor):
    labels = _label_after(tris, materials, np.arange(len(positions)), faces)
    if len(faces) == floor:
        return faces, labels
    already_kept = (np.sort(tris)[:, None] == np.sort(faces)[None, :]).all(axis=2).any(axis=1)
    rows = np.flatnonzero(~already_kept)
    corners = positions[tris[rows]]
    distances = nearest_triangles(corners.mean(axis=1), triangle_search(positions[faces]))[2]
    rows = rows[np.argsort(-distances, kind='stable')[:floor - len(faces)]]
    return np.concatenate([faces, tris[rows]]), np.concatenate([labels, materials[rows]])


def plane(positions, rgb, tris, materials, budget, options, lock, *, flaps=None):
    if lock is not None and np.any(lock):
        return None
    parts = object_groups(positions.astype(np.float32), tris, np.arange(len(tris)))
    plates = []
    for part in np.unique(parts):
        faces = np.flatnonzero(parts == part)
        vertices = np.unique(tris[faces])
        centre, axes, low, high = _frame(positions[vertices])
        extents = high - low
        if extents[1] > 0 and extents[0] <= PLATE_RATIO * extents[1]:
            plates.append((faces, vertices, centre, axes[:, 0]))
    links = []
    diagonal = bounds_diagonal(positions)
    tolerance = TOUCH_SHARE * diagonal
    for a, (fa, va, ca, na) in enumerate(plates):
        for b in range(a):
            fb, vb, cb, nb = plates[b]
            if abs(na @ nb) < PARALLEL_COS:
                continue
            if max(abs((ca - cb) @ na), abs((ca - cb) @ nb)) > PLANE_SHARE * diagonal:
                continue
            # Contact last: only plate pairs already parallel and coplanar pay for the surface test.
            if (surface_border(positions, va, tris[fb], tolerance)[0] or
                    surface_border(positions, vb, tris[fa], tolerance)[0]):
                links.append((a, b))
    a, b = np.asarray(links, dtype=int).reshape(-1, 2).T
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(plates), len(plates)))
    count, labels = connected_components(graph, directed=False)
    groups = [np.flatnonzero(labels == group) for group in range(count)]
    groups = [group for group in groups if len(group) >= 2]
    if not groups or len(groups) * len(RECTANGLE_TRIS) > budget:
        return None
    out_p, out_c, out_t, out_m = [], [], [], []
    remaining = np.ones(len(tris), dtype=bool)
    for group in groups:
        faces = np.concatenate([plates[i][0] for i in group])
        vertices = np.unique(tris[faces])
        remaining[faces] = False
        centre, axes, low, high = _frame(positions[vertices])
        corners = np.array([[0., low[1], low[2]], [0., high[1], low[2]],
                            [0., high[1], high[2]], [0., low[1], high[2]]])
        out_p.append(corners @ axes.T + centre)
        out_c.append(np.tile(rgb[vertices].mean(axis=0), (len(corners), 1)))
        out_t.append(RECTANGLE_TRIS + sum(len(p) for p in out_p[:-1]))
        values, counts = np.unique(materials[faces], return_counts=True)
        out_m.append(np.full(len(RECTANGLE_TRIS), values[np.argmax(counts)]))
    if np.any(remaining):
        used, local = np.unique(tris[remaining], return_inverse=True)
        # Removing whole welded parts cannot expose a new flap.
        rest = regular(positions[used], rgb[used], local.reshape(-1, 3), materials[remaining],
                       max(1, budget - len(groups) * len(RECTANGLE_TRIS)), options,
                       None if flaps is None else flaps[used])
        out_t.append(rest.tris + sum(len(p) for p in out_p))
        out_p.append(rest.positions)
        out_c.append(rest.rgb)
        out_m.append(rest.materials)
    if sum(len(t) for t in out_t) > budget:
        return None
    return StandIn('plane', np.concatenate(out_p), np.concatenate(out_c), np.concatenate(out_t),
                   np.concatenate(out_m), None)


def draw(mesh, query, origins, directions, *, depth=None):
    """What each ray sees of `mesh`: with back colours beside the front ones (lit_mesh.both_sides()), the side
    of the triangle it meets."""
    colours = np.zeros((len(origins), RGB_CHANNELS))
    locations, rays, hits = query.first_hit(origins, directions)
    if depth is not None:
        visible = np.linalg.norm(locations - origins[rays], axis=1) < depth[rays]
        locations, rays, hits = locations[visible], rays[visible], hits[visible]
    faces = mesh.positions[mesh.tris[hits]]
    bary, _ = closest_point_on_triangles(locations, faces[:, 0], faces[:, 1], faces[:, 2])
    seen = (mesh.rgb[mesh.tris[hits]] * bary[:, :, None]).sum(axis=1) / RGB_MAX
    if seen.shape[1] > RGB_CHANNELS:
        behind = np.einsum("ij,ij->i", face_normals(mesh.positions, mesh.tris[hits])[0], directions[rays]) > 0
        seen = np.where(behind[:, None], seen[:, RGB_CHANNELS:], seen[:, :RGB_CHANNELS])
    colours[rays] = seen
    covered = np.zeros(len(origins), dtype=bool)
    covered[rays] = True
    return colours, covered


def view_error(source, candidate):
    centre = (source.positions.min(axis=0) + source.positions.max(axis=0)) / 2
    radius = np.linalg.norm(source.positions - centre, axis=1).max()
    if radius == 0:
        return 0.
    coordinates = ((np.arange(VIEW_PIXELS) + 0.5) / VIEW_PIXELS * 2 - 1) * radius
    x, y = np.meshgrid(coordinates, coordinates)
    queries = [RayQuery(mesh.positions, mesh.tris) for mesh in (source, candidate)]
    errors = []
    for direction in VIEW_DIRECTIONS:
        right = np.cross(direction, np.eye(3)[np.argmin(abs(direction))])
        right /= np.linalg.norm(right)
        up = np.cross(right, direction)
        origins = centre + direction * radius * 2 + x.ravel()[:, None] * right + y.ravel()[:, None] * up
        directions = np.broadcast_to(-direction, origins.shape)
        images = [draw(mesh, query, origins, directions) for mesh, query in zip((source, candidate), queries)]
        for background in (0., 1.):
            a, b = [lab(np, np.where(mask[:, None], colours, background)) for colours, mask in images]
            errors.append(np.linalg.norm(a - b, axis=1).mean())
    return float(np.mean(errors))


def best_stand_in(positions, rgb, tris, materials, budget, options, lock, *, accept=None, surface=None):
    source = StandIn('source', positions, rgb, tris, materials, np.arange(len(positions)))
    flaps = vertex_locks(positions, tris) if surface is None else surface.flap_locks
    locks = merge_vertex_locks(positions, lock, flaps)
    candidates = [regular(positions, rgb, tris, materials, budget, options, locks),
                  plane(positions, rgb, tris, materials, budget, options, lock, flaps=flaps)]
    candidates = [candidate for candidate in candidates
                  if candidate is not None and (accept is None or accept(candidate))]
    if not candidates:
        return None, []
    errors = [view_error(source, candidate) for candidate in candidates] if len(candidates) > 1 else [None]
    chosen = 0
    for i in range(1, len(candidates)):
        if errors[i] < errors[chosen] - ERROR_TIE:
            chosen = i
    rows = [dict(kind=candidate.kind, triangles=len(candidate.tris), error=error, chosen=i == chosen)
            for i, (candidate, error) in enumerate(zip(candidates, errors))]
    result = candidates[chosen]
    error_text = 'unscored' if errors[chosen] is None else f'error {errors[chosen]:.6g}'
    log(f'  simplified {len(tris)} -> {len(result.tris)} triangles '
        f'(budget {budget}, {result.kind}, {error_text})')
    return result, rows
