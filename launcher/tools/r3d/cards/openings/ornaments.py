"""Assign proud geometry by its projected contact with opening rims."""

from dataclasses import replace

import numpy as np
from shapely import Polygon, STRtree, convex_hull, intersects_xy, multipoints

from r3d.cards.openings.walls import LAYER
from r3d.geometry import face_normals, grouped_indices, part_labels

# A wall face within its plane bin cannot also be an ornament.
WALL_LAYER = LAYER
# Limit facade ownership to this many metres in front of the wall.
REACH = 1.0


def off_wall_parts(src, plane):
    """Connected triangles wholly in the layer in front of the wall."""
    proud = -plane.depth(src.p)
    rows = np.flatnonzero(((proud > WALL_LAYER * plane.unit) & (proud <= REACH * plane.unit))[src.tri_v].all(axis=1))
    if not len(rows):
        return []
    labels, _ = part_labels(src.p, src.tri_v[rows], np.zeros(len(rows), dtype=int))
    return [rows[group] for group in grouped_indices(labels).values()]


def owned_parts(parts, pockets, plane, points, units):
    """Only an entire part meeting one opening and no reserved unit can move to a card."""
    rims = STRtree([Polygon(p.rim.polygons[0], p.rim.polygons[1:]) for p in pockets])
    reserved = np.zeros(len(points), dtype=bool)
    for unit in units:
        reserved[unit] = True
    owned = [[] for _ in pockets]
    for part in parts:
        if reserved[part].any():
            continue
        footprint = convex_hull(multipoints(plane.uv(points[part])))
        hits = np.unique(rims.query(footprint, predicate="intersects")[1])
        if len(hits) == 1:
            owned[hits[0]].append(part)
    return {i: np.concatenate(rows) if rows else np.empty(0, dtype=int) for i, rows in enumerate(owned)}


def flattened(pocket, front, src):
    """Enclose the ornament footprint and put its picture at the area median."""
    outer = pocket.rim.polygons[0]
    if not len(front):
        return replace(pocket, front=front, outline=outer)
    plane = pocket.hole.plane
    faces = src.tri_v[front]
    points = src.p[faces]
    uv = np.vstack((outer, plane.uv(points).reshape(-1, 2)))
    lo, hi = uv.min(axis=0), uv.max(axis=0)
    outline = np.array([lo, [hi[0], lo[1]], hi, [lo[0], hi[1]]])
    _, area = face_normals(src.p, faces)
    depth = plane.depth(points).mean(axis=1)
    order = np.argsort(depth)
    median = order[np.searchsorted(np.cumsum(area[order]), area.sum() / 2)]
    return replace(pocket, front=front, outline=outline, card_depth=float(depth[median]))


def cut_wall(src, cards, replaced):
    """Clip each wall face once against the union of its captures, retaining its winding and UVs."""
    from shapely import constrained_delaunay_triangles, union_all
    from r3d.mesh_source import with_triangles

    cuts = {}
    remap = np.cumsum(~replaced) - 1
    for pocket in cards:
        plane = pocket.hole.plane
        polygon = Polygon(pocket.outline, pocket.loops[1:])
        wall = remap[plane.tris[~replaced[plane.tris]]]
        uv = plane.uv(src.p[src.tri_v[wall]])
        lo, hi = pocket.box.reshape(2, 2)
        near = ((uv.max(axis=1) > lo) & (uv.min(axis=1) < hi)).all(axis=1)
        for row, face in zip(wall[near], uv[near], strict=True):
            if Polygon(face).intersection(polygon).area:
                cuts.setdefault(row, (face, []))[1].append(polygon)
    if not cuts:
        return src, np.empty(0, dtype=int)
    rows, weights = [], []
    for row, (face, polygons) in cuts.items():
        triangle = Polygon(face)
        outside = triangle.difference(union_all(polygons))
        for piece in constrained_delaunay_triangles(outside).geoms:
            points = np.array(piece.exterior.coords)[:-1]
            if piece.exterior.is_ccw != triangle.exterior.is_ccw:
                points = points[::-1]
            pairs = np.linalg.solve((face[1:] - face[0]).T, (points - face[0]).T).T
            weights.append(np.column_stack((1 - pairs.sum(axis=1), pairs)))
            rows.append(row)
    removed = np.array(list(cuts))
    keep = np.setdiff1d(np.arange(len(src.tri_v)), removed)
    owners = np.concatenate((keep, np.asarray(rows, dtype=int)))
    weights = np.asarray(weights).reshape(-1, src.tri_v.shape[1], src.tri_v.shape[1])

    def split(values, indices):
        added = weights @ values[indices[rows]]
        new = np.arange(added.shape[0] * added.shape[1]).reshape(indices[rows].shape) + len(values)
        return np.vstack((values, added.reshape(-1, values.shape[1]))), np.vstack((indices[keep], new))

    points, faces = split(src.p, src.tri_v)
    uv, textures = split(src.uv, src.tri_t) if len(src.uv) else (src.uv, faces.copy())
    colours = None if src.colors is None else split(src.colors, src.tri_v)[0]
    return with_triangles(src, faces, textures, src.tri_m[owners], p=points, uv=uv, colors=colours,
                          tri_o=src.tri_o[owners]), removed


def surround_corners(pocket, src, crease=None):
    """Keep crease vertices on the proud frame and the reveal returning from the rim."""
    from r3d.geometry import corner_normals, weld_keeping

    plane = pocket.hole.plane
    # A reveal shares a rim vertex and returns behind the wall.
    xyz = src.p[src.tri_v]
    depth = plane.depth(xyz)
    near = (depth.max(axis=1) > WALL_LAYER * plane.unit) & (depth.min(axis=1) <= WALL_LAYER * plane.unit)
    rows = np.flatnonzero(near)
    rim = Polygon(pocket.rim.polygons[0], pocket.rim.polygons[1:]).boundary
    uv = plane.uv(xyz[rows])
    reveal = rows[intersects_xy(rim, *uv.transpose(2, 0, 1)).any(axis=1)]
    faces = src.tri_v[np.union1d(reveal, pocket.front)]
    if not len(faces):
        return src.p[:0]
    points, faces = weld_keeping(src.p, faces)
    used, local = np.unique(faces, return_inverse=True)
    faces = local.reshape(faces.shape)
    points = points[used]
    options = {} if crease is None else {"crease_deg": crease}
    normals = corner_normals(points, faces, **options).reshape(-1, points.shape[1])
    groups = grouped_indices(faces.ravel())
    return points[[i for i, group in groups.items() if not np.allclose(normals[group], normals[group[0]])]]
