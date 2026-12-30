"""Side-by-side pieces whose gaps, relief and outline fit one plain surface at the nearest eye."""
from typing import NamedTuple

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from r3d import face_fit
from r3d.cards.flush import FLAT_FRONT_SHIFT_PX
from r3d.cards.units import LATTICE_FILL_MAX, UNIT_BAR_REACH, UNIT_PARALLEL_COS, UNIT_PLANARITY_MAX
from r3d.geometry import corner_edges, face_normals, grouped_indices, object_groups, principal_frame, weld_map
from r3d.light import LIGHT_GAMMA
from r3d.obj import alpha_tested
from r3d.objects import allocate
from r3d.shade import COVERED_WEIGHT
from r3d.source import pictures
from r3d.source.walls import outline_triangles


class Plate(NamedTuple):
    points: np.ndarray
    faces: np.ndarray
    rows: np.ndarray
    double: bool
    colours: np.ndarray


def _groups(src, free):
    """Whole welded parts with similar spans and parallel faces, grouped within each object."""
    _, welded = weld_map(src.p)
    for whole in grouped_indices(src.tri_o).values():
        if not free[whole].any():
            continue
        parts, frames = [], []
        labels = object_groups(src.p, src.tri_v[whole], whole, welded=welded)
        for indices in grouped_indices(labels).values():
            rows = whole[indices]
            mat = src.tri_m[rows[0]]
            if len(rows) < 2 or not free[rows].all() or (src.tri_m[rows] != mat).any():
                continue
            centre, axes, local = principal_frame(src.p[np.unique(src.tri_v[rows])])
            depth, width, length = np.ptp(local, axis=0)
            if width > 0 and depth <= pictures.BOARD_DEPTH * width:
                parts.append(rows)
                frames.append((centre, axes[:, 0], width, length, mat))
        if len(parts) < 2:
            continue
        centre, normal, width, length, material = map(np.asarray, zip(*frames))
        neighbours = cKDTree(centre).query_ball_point(centre, UNIT_BAR_REACH * length)
        a = np.repeat(np.arange(len(parts)), list(map(len, neighbours)))
        b = np.concatenate(neighbours)
        same = (a != b) & (material[a] == material[b])
        same &= np.minimum(length[a], length[b]) >= np.maximum(length[a], length[b]) / UNIT_BAR_REACH
        same &= np.abs((normal[a] * normal[b]).sum(axis=1)) >= UNIT_PARALLEL_COS
        offset = np.abs(((centre[a] - centre[b]) * normal[a]).sum(axis=1))
        same &= offset <= pictures.BOARD_DEPTH * np.maximum(width[a], width[b])
        graph = coo_matrix((np.ones(same.sum(), bool), (a[same], b[same])), shape=(len(parts),) * 2)
        for group in grouped_indices(connected_components(graph, directed=False)[1]).values():
            if len(group) > 1:
                yield [parts[k] for k in group]


def _fit(points, faces, shape, sides, *, double=False, seen=None):
    """Best vertex colours on the same source pixels for each candidate. A miss contributes black."""
    colours, loss = [], []
    for sign, on, target in sides:
        front = np.linalg.det(np.diff(points[faces, :2], axis=1)) * sign > 0
        drawn = faces if double else faces[front]
        owner, weights = pictures._rasterised(points[drawn] * [1, 1, sign], shape)
        hit = owner[on] >= 0
        delta = target.astype(float)
        if hit.any():
            face, bary = owner[on][hit], weights[on][hit]
            rgb = face_fit.vertex_colours(len(points), drawn, face, bary, np.ones(len(face)), target[hit])
            delta[hit] -= np.einsum("ij,ijk->ik", bary, rgb[drawn[face]])
        else:
            rgb = np.zeros((len(points), 3), dtype=int)
        weight = 1 if seen is None or sign in seen else COVERED_WEIGHT
        loss.append(np.sqrt(weight * np.mean(delta ** 2)))
        colours.append(rgb)
    return np.hstack(colours), max(loss)


def _split(points, faces):
    """Bisect a quadrilateral across its longer span."""
    edge, counts = np.unique(np.sort(corner_edges(faces), axis=1), axis=0, return_counts=True)
    a, b = edge[counts == 2][0]
    c, d = (f[~np.isin(f, [a, b])][0] for f in faces)
    if np.linalg.norm(points[a] - points[c]) < np.linalg.norm(points[a] - points[d]):
        c, d = d, c
    p = np.vstack([points, (points[[a, b]] + points[[c, d]]) / 2])
    t = np.array([[a, 4, d], [d, 4, 5], [4, c, 5], [5, c, b]])
    if np.linalg.det(np.diff(p[t[0], :2], axis=0)) < 0:
        t = t[:, ::-1]
    return p, t


def _paint(src, rows, flat, points, faces, double, pixel, light, shown, source_double, seen):
    """Light original surfaces, including tilted slats, before fitting colours on the plane."""
    origin = flat[..., :2].min(axis=(0, 1))
    flat[..., :2] -= origin
    pixel = max(pixel, flat[..., :2].max() / pictures.BOARD_CELLS)
    flat /= pixel
    extent = np.ceil(flat[..., 1::-1].max(axis=(0, 1)))
    shape = tuple(np.maximum(1, extent.astype(int)))
    target = []
    normals = face_normals(src.p, src.tri_v[rows])[0]
    for sign in ((1, -1) if double else (1,)):
        owner, weights = pictures._rasterised(flat * [1, 1, sign], shape)
        on = owner >= 0
        if not on.any():
            return
        rgb, _ = pictures._seen(src, rows, owner, weights, pixel ** 2)
        if light is None:
            display = 255 * np.clip(rgb, 0, 1) ** (1 / LIGHT_GAMMA)
        else:
            pick = owner[on]
            pos = np.einsum("ij,ijk->ik", weights[on], src.p[src.tri_v[rows[pick]]])
            towards = np.sign(np.linalg.det(np.diff(flat[pick, :, :2], axis=1))) * sign
            display = light(pos, normals[pick] * towards[:, None], rgb)
        target.append((sign, on, display))

    p = np.column_stack([(points - origin) / pixel, np.zeros(len(points))])
    colours, loss = _fit(p, faces, shape, target, double=double, seen=seen)
    if loss > pictures.PLAIN_LOSS and len(faces) == 2 and shown >= 4 and len(points) == 4:
        cut, split = _split(p, faces)
        tint, error = _fit(cut, split, shape, target, double=double, seen=seen)
        if error < loss:
            p, faces, colours, loss = cut, split, tint, error
    if loss > pictures.PLAIN_LOSS:
        # Compare with the simplifier at the pieces' own outline floor, before the shared error is known.
        corners = src.p[src.tri_v[rows]].reshape(-1, 3)
        first, indices = weld_map(corners)
        piece = allocate.Piece("plate", corners[first], indices.reshape(-1, 3), 1)
        floor = allocate.piece_error(piece, np.inf)
        _, reduced, _ = piece._candidate(allocate.sample_error(piece, floor))
        original = flat.reshape(-1, 3)[first]
        if loss > _fit(original, reduced, shape, target, double=source_double, seen=seen)[1]:
            return
    return p[:, :2] * pixel + origin, faces, colours


def _overlap(shapes, pixel, flat, starts):
    """Tilted edges can overlap by a pixel. A second layer reaches past the edge or covers a part's centre."""
    import shapely

    tree = shapely.STRtree(shapes)
    a, b = tree.query(shapes, predicate="intersects")
    a, b = a[a < b], b[a < b]
    area = shapely.area(shapely.intersection(shapes[a], shapes[b]))
    if not area.any():
        return False
    # The broad face of a louvre leans away from the fitted plane.
    normals = np.cross(flat[:, 1] - flat[:, 0], flat[:, 2] - flat[:, 0])
    broad = np.array([group[np.abs(group[:, 2]).argmax()] for group in np.split(normals, starts[1:])])
    level = np.abs(broad[:, 2]) >= pictures.FLAT_COS * np.linalg.norm(broad, axis=1)
    if area[level[a] | level[b]].sum() > pixel ** 2:
        return True
    centres = shapely.point_on_surface(shapes)
    cores = shapely.buffer(shapes, -pixel / 2)
    return (shapely.contains(shapes[a], centres[b]).any() or shapely.contains(shapes[b], centres[a]).any()
            or shapely.intersects(cores[a], cores[b]).any())


def _plate(src, parts, rows, pixel, double, shown, light, other, visible):
    import shapely

    centre, axes, local = principal_frame(src.p[np.unique(src.tri_v[rows])])
    depth, width, _ = np.ptp(local, axis=0)
    if depth > UNIT_PLANARITY_MAX * width or depth / 2 > FLAT_FRONT_SHIFT_PX * pixel:
        return
    centre += (local[:, 0].min() + depth / 2) * axes[:, 0]
    axes = axes[:, [1, 2, 0]]
    axes[:, 2] = np.cross(axes[:, 0], axes[:, 1])
    flat = (src.p[src.tri_v[rows]] - centre) @ axes
    edges = np.diff(flat[..., :2], axis=1)
    area = np.linalg.det(edges)
    starts = np.r_[0, np.cumsum(list(map(len, parts)))[:-1]]
    sides = [np.add.reduceat(np.maximum(sign * area, 0), starts) for sign in (1, -1)]
    front, back = (side > pictures.OUTLINE * np.maximum(*sides) for side in sides)
    if not (front.all() or back.all()) or front.any() != front.all() or back.any() != back.all():
        return
    if not front.all():
        axes[:, [0, 2]] *= -1
        flat[..., [0, 2]] *= -1
        area = -area
    source_double = double
    double = double or (front.all() and back.all())
    seen = set(np.sign(area[visible[:, 0]])) | set(np.sign(-area[visible[:, 1]]))
    if not seen.intersection({1, -1}):
        return

    triangles = shapely.polygons(flat[..., :2])
    triangles[area == 0] = None
    shapes = np.array([shapely.union_all(group) for group in np.split(triangles, starts[1:])])
    surface = shapely.union_all(shapes)
    if not surface.area or _overlap(shapes, pixel, flat, starts):
        return
    box = surface.minimum_rotated_rectangle
    if surface.area < LATTICE_FILL_MAX * box.area:
        return
    # Growing both edges by one pixel bridges a two-pixel gap. A hole still inside must stay open.
    closed = surface.buffer(pixel, join_style="mitre").buffer(-pixel, join_style="mitre")
    if closed.is_empty or closed.geom_type != "Polygon" or closed.interiors:
        return
    loop = pictures._simplified(np.asarray(closed.exterior.coords[:-1]) / pixel, allocate.OUTLINE_SPILL_PIXELS)
    outline = shapely.Polygon(loop * pixel) if len(loop) >= 3 else box
    if not outline.is_valid or shapely.hausdorff_distance(closed.exterior, outline.exterior) > pixel:
        return
    if len(other):
        # A strip occupying the gap is different from a support passing underneath it.
        x, y, z = ((src.p[src.tri_v[other]].mean(axis=1) - centre) @ axes).T
        near = np.abs(z) <= depth / 2
        if near.any() and shapely.contains_xy(outline.difference(surface), x[near], y[near]).any():
            return
    points, faces = outline_triangles(outline)
    if not len(faces) or len(faces) > shown:
        return
    painted = _paint(src, rows, flat, points, faces, double, pixel, light, shown, source_double, seen)
    if painted is None:
        return
    points, faces, colours = painted
    return Plate(centre + points @ axes[:, :2].T, faces, rows, double, colours)


def joined(src, free, nearest, focal, double_sided=(), *, shown=None, light=None):
    """Plates among the unclaimed source triangles, measured in panel pixels from every probe."""
    groups = list(_groups(src, free & ~alpha_tested(src.textures)[src.tri_m]))
    if not groups:
        return
    members = [np.concatenate(parts) for parts in groups]
    all_rows = np.concatenate(members)
    tris = src.tri_v[all_rows]
    centres, normals = src.p[tris].mean(axis=1), face_normals(src.p, tris)[0]
    depth = np.full((len(tris), 2), np.inf)
    depth[:, 0] = nearest(centres, normals)
    both = np.array([name in double_sided for name in src.names])[src.tri_m[all_rows]]
    if both.any():
        depth[both, 1] = nearest(centres[both], -normals[both])
    depths = np.split(depth, np.cumsum(list(map(len, members)))[:-1])
    objects = grouped_indices(src.tri_o)
    for parts, rows, distances in zip(groups, members, depths):
        pixel = distances.min() / focal
        count = len(rows) if shown is None else np.count_nonzero(shown[rows])
        if count and 0 < pixel < np.inf:
            other = np.setdiff1d(objects[src.tri_o[rows[0]]], rows)
            double = src.names[src.tri_m[rows[0]]] in double_sided
            plate = _plate(src, parts, rows, pixel, double, count, light, other, np.isfinite(distances))
            if plate is not None:
                yield plate
