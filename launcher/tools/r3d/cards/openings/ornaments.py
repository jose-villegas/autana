"""Assign proud geometry by its projected contact with opening rims."""

from dataclasses import replace

import numpy as np
from shapely import Polygon, STRtree, convex_hull, intersects_xy, multipoints

from r3d.cards.openings.walls import LAYER
from r3d.geometry import WELD_TOLERANCE, grouped_indices, part_labels, weld_map

# A wall face within its plane bin cannot also be an ornament.
WALL_LAYER = LAYER
# Limit facade ownership to this many metres in front of the wall.
REACH = 1.0


def off_wall_parts(src, plane):
    """Proud geometry including relief that returns to the wall."""
    proud = -plane.depth(src.p)[src.tri_v]
    rows = np.flatnonzero((proud.min(axis=1) >= -WELD_TOLERANCE) & (proud.max(axis=1) > WALL_LAYER * plane.unit)
                          & (proud.max(axis=1) <= REACH * plane.unit))
    if not len(rows):
        return []
    labels, _ = part_labels(src.p, src.tri_v[rows], np.zeros(len(rows), dtype=int))
    return [rows[group] for group in grouped_indices(labels).values()]


def owned_parts(parts, pockets, plane, points, units):
    """Only an entire part meeting one opening and no reserved unit can move to a card."""
    rims = STRtree([Polygon(p.outline) for p in pockets])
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


def flattened(pocket, front, uv):
    """Fill the outer boundary of a frame or relief joined to the current opening."""
    from shapely import area, polygons, union_all

    if not len(front):
        return pocket
    faces = polygons(uv[front])
    footprint = union_all([Polygon(pocket.outline), *faces[area(faces) > 0]])
    if footprint.geom_type != "Polygon":
        return pocket
    outline = np.asarray(footprint.simplify(WELD_TOLERANCE).exterior.coords)[:-1]
    owned = np.union1d(front, pocket.front)
    return replace(pocket, footprint=outline, front=owned, tris=np.setdiff1d(pocket.tris, owned))


def grow_assemblies(src, pockets, reserved, planes):
    """Follow welded rim supports to the frame, leaving the surrounding wall in place."""
    from r3d.cards.openings.pockets import prism_rows

    labels, _ = part_labels(src.p, src.tri_v, np.zeros(len(src.tri_v), dtype=int))
    parts = grouped_indices(labels)
    supports = [p.supports for p in pockets]
    _, welded = weld_map(np.vstack([src.p, *supports]))
    by_vertex = np.full(welded.max() + 1, -1, dtype=int)
    by_vertex[welded[src.tri_v]] = labels[:, None]
    blocked = set(labels[np.concatenate(reserved)]) if reserved else set()
    points = src.p[src.tri_v]
    for plane in planes:
        wall = plane.uv(points[plane.tris])
        lo, hi = wall.min(axis=(0, 1)), wall.max(axis=(0, 1))
        border = ((wall == lo) | (wall == hi)).any(axis=(1, 2))
        blocked.update(labels[plane.tris[border]])

    start = len(src.p)
    previous = None
    grown = []
    for pocket in pockets:
        plane = pocket.hole.plane
        end = start + len(pocket.supports)
        seeds = set(by_vertex[welded[start:end]]) - blocked
        start = end
        rows = [parts[i] for i in seeds if i in parts and np.abs(plane.depth(points[parts[i]])).max() <= pocket.reach]
        if rows:
            if plane is not previous:
                previous = plane
                depth, uv = plane.depth(points), plane.uv(points)
            pocket = flattened(pocket, np.concatenate(rows), uv)
            behind = np.union1d(pocket.tris, prism_rows(pocket, depth, uv))
            pocket = replace(pocket, tris=np.setdiff1d(behind, pocket.front))
        grown.append(pocket)
    return grown


def cut_wall(src, cards, replaced):
    """Clip each wall face once against the union of its captures, retaining its winding and UVs."""
    from shapely import constrained_delaunay_triangles, dwithin, points as xy, union_all
    from r3d.mesh_source import with_triangles

    cuts = {}
    remap = np.cumsum(~replaced) - 1
    for pocket, rim in cards:
        plane = pocket.hole.plane
        polygon = Polygon(pocket.outline)
        wall = remap[plane.tris[~replaced[plane.tris]]]
        uv = plane.uv(src.p[src.tri_v[wall]])
        lo, hi = pocket.box.reshape(2, 2)
        vertices = np.unique(src.tri_v[wall])
        border = dwithin(polygon.boundary, xy(plane.uv(src.p[vertices])), WELD_TOLERANCE)
        rim["points"].extend(src.p[vertices[border]].tolist())
        near = ((uv.max(axis=1) > lo) & (uv.min(axis=1) < hi)).all(axis=1)
        for row, face in zip(wall[near], uv[near], strict=True):
            if Polygon(face).intersection(polygon).area:
                cuts.setdefault(row, (face, []))[1].append((polygon, rim))
    if not cuts:
        return src, np.empty(0, dtype=int)
    rows, weights = [], []
    for row, (face, polygons) in cuts.items():
        triangle = Polygon(face)
        outside = triangle.difference(union_all([polygon for polygon, _ in polygons]))
        for piece in constrained_delaunay_triangles(outside).geoms:
            points = np.array(piece.exterior.coords)[:-1]
            if piece.exterior.is_ccw != triangle.exterior.is_ccw:
                points = points[::-1]
            pairs = np.linalg.solve((face[1:] - face[0]).T, (points - face[0]).T).T
            basis = np.column_stack((1 - pairs.sum(axis=1), pairs))
            for polygon, rim in polygons:
                on_edge = dwithin(polygon.boundary, xy(points), WELD_TOLERANCE)
                rim["points"].extend((basis[on_edge] @ src.p[src.tri_v[row]]).tolist())
            weights.append(basis)
            rows.append(row)
    for _, rim in cards:
        border = np.asarray(rim["points"])
        first, _ = weld_map(border)
        rim["points"] = border[first].tolist()
    removed = np.array(list(cuts))
    keep = np.setdiff1d(np.arange(len(src.tri_v)), removed)
    owners = np.concatenate((keep, np.asarray(rows, dtype=int)))
    weights = np.asarray(weights).reshape(-1, src.tri_v.shape[1], src.tri_v.shape[1])

    # Original indices also address the light-only faces. Append only new positions.
    def interpolate(values, indices):
        return (weights @ values[indices[rows]]).reshape(-1, values.shape[1])

    used = np.unique(src.tri_v[removed])
    added = interpolate(src.p, src.tri_v)
    first, inverse = weld_map(np.vstack((src.p[used], added)))
    fresh = first >= len(used)
    new = first[fresh] - len(used)
    ids = np.empty(len(first), dtype=int)
    ids[~fresh] = used[first[~fresh]]
    ids[fresh] = len(src.p) + np.arange(len(new))
    points = np.vstack((src.p, added[new]))
    faces = np.vstack((src.tri_v[keep], ids[inverse[len(used):]].reshape(-1, 3)))
    colours = src.colors
    if colours is not None:
        colours = np.vstack((colours, interpolate(colours, src.tri_v)[new]))

    uv, textures = src.uv, faces.copy()
    if len(uv):
        added = interpolate(uv, src.tri_t)
        textures = np.vstack((src.tri_t[keep], len(uv) + np.arange(len(added)).reshape(-1, 3)))
        uv = np.vstack((uv, added))
    return with_triangles(src, faces, textures, src.tri_m[owners], p=points, uv=uv, colors=colours,
                          tri_o=src.tri_o[owners]), removed
