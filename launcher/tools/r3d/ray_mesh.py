"""Construction-time removal of coincident triangle coverage from a ray mesh."""

from itertools import product

import numpy as np
from scipy.sparse import csr_array
from scipy.sparse.csgraph import connected_components

from r3d.geometry import compact, grouped_indices

# Mesh vertices arrive at the tracer as float32. The plane test checks every corner.
PLANE_SPACINGS = 4
# Unit normals within this chord distance are eligible for the corner-distance test.
NORMAL_REACH = 2 ** -10
PARALLEL_COS = 1 - NORMAL_REACH**2 / 2
# A cell wider than the search radius limits the number of neighbours probed.
CELL_WIDTH = 4
OVERLAP_EPSILON = np.finfo(np.float32).eps
# Clipping uses double precision relative to the projected triangle group.
CLIP_EPSILON = 32 * np.finfo(np.float64).eps
SWEEP_BITS = np.iinfo(np.uint32).bits
# Fibonacci hashing bounds the directory size while spreading neighbouring plane keys.
HASH_MULTIPLIER = np.uint64(0x9E3779B97F4A7C15)
MAX_HASH_BITS = 20


def _positive_overlap(a, b, normal, margin):
    """Positive overlap of paired triangles projected off the dominant normal axis."""
    axis = np.abs(normal).argmax(axis=1)
    axes = (axis[:, None] + [1, 2]) % 3
    origin = a[:, :1]
    a = np.take_along_axis(a - origin, axes[:, None], axis=2)
    b = np.take_along_axis(b - origin, axes[:, None], axis=2)
    edges = np.concatenate((np.roll(a, -1, axis=1) - a, np.roll(b, -1, axis=1) - b), axis=1)
    perpendicular = edges[:, :, ::-1] * [-1, 1]
    pa = a @ perpendicular.transpose(0, 2, 1)
    pb = b @ perpendicular.transpose(0, 2, 1)
    depth = np.minimum(pa.max(axis=1), pb.max(axis=1)) - np.maximum(pa.min(axis=1), pb.min(axis=1))
    return np.all(depth > margin[:, None] * np.linalg.norm(edges, axis=2), axis=1)


def _sweep_key(bucket, position):
    """Sort by plane cell, then by position within that cell."""
    bits = position.view(np.uint32)
    sign = np.uint32(1 << (SWEEP_BITS - 1))
    ordered = bits ^ np.where(bits & sign, np.iinfo(np.uint32).max, sign)
    return (bucket << SWEEP_BITS) | ordered


def _plane_candidates(corners, normals, lows, highs, padding):
    """Yield AABB pairs in neighbouring plane hash cells."""
    count = len(corners)
    index = np.arange(count)
    axis = np.abs(normals).argmax(axis=1)
    canonical = normals * np.where(normals[index, axis] < 0, -1, 1)[:, None]
    origin = (lows.min(axis=0) + highs.max(axis=0)) * 0.5
    local = corners[:, 0] - origin
    radius = np.linalg.norm(np.maximum(highs.max(axis=0) - origin, origin - lows.min(axis=0)))
    # Rotating a plane's normal moves its offset by at most radius times the normal change.
    spacing = np.spacing(np.float32(np.abs(corners).max())).astype(np.float64)
    reach = np.array([NORMAL_REACH] * 3 + [radius * NORMAL_REACH + np.sqrt(3) * PLANE_SPACINGS * spacing])
    plane = np.column_stack((canonical, (canonical * local).sum(axis=1))) / (CELL_WIDTH * reach)
    # Plane offsets are bounded by radius. Leave room for both neighbouring cells on every axis.
    cell_limit = int(np.ceil(1 / (CELL_WIDTH * NORMAL_REACH))) + 1
    stride = (2 * cell_limit + 3) ** np.arange(4)
    cell = np.floor(plane + 0.5).astype(np.int64)
    key = (cell + cell_limit) @ stride
    hash_bits = min(count.bit_length(), MAX_HASH_BITS)
    hash_shift = np.iinfo(np.uint64).bits - hash_bits
    bucket = (key.astype(np.uint64) * HASH_MULTIPLIER) >> hash_shift
    smallest = np.full(1 << hash_bits, np.iinfo(key.dtype).max, dtype=key.dtype)
    largest = np.full_like(smallest, np.iinfo(key.dtype).min)
    np.minimum.at(smallest, bucket, key)
    np.maximum.at(largest, bucket, key)
    sweep = corners.sum(axis=2)
    sweep_pad = padding.sum(axis=1)
    start = (sweep.min(axis=1) - sweep_pad).astype(np.float32) + np.float32(0)
    stop = (sweep.max(axis=1) + sweep_pad).astype(np.float32) + np.float32(0)
    keys = _sweep_key(bucket, start)
    order = np.argsort(keys, kind="stable")
    sorted_keys = keys[order]
    ranks = np.empty_like(order)
    ranks[order] = index

    # A change in dominant axis can reverse the canonical sign.
    ambiguous = (np.max(np.where(canonical < 0, np.abs(canonical), 0), axis=1)
                 >= np.max(canonical, axis=1) - 2 * NORMAL_REACH)
    for ids, planes in ((index, plane), (index[ambiguous], -plane[ambiguous])):
        first = np.floor(planes + (0.5 - 1 / CELL_WIDTH)).astype(np.int64)
        last = np.floor(planes + (0.5 + 1 / CELL_WIDTH)).astype(np.int64)
        bits = 1 << np.arange(plane.shape[1])
        spans = (last != first) @ bits
        first_key = (first + cell_limit) @ stride
        for neighbour in product((0, 1), repeat=plane.shape[1]):
            mask = neighbour @ bits
            use = (spans & mask) == mask
            a = ids[use]
            if not len(a):
                continue
            cell_key = first_key[use] + neighbour @ stride
            bucket = (cell_key.astype(np.uint64) * HASH_MULTIPLIER) >> hash_shift
            present = (smallest[bucket] <= cell_key) & (cell_key <= largest[bucket])
            a, bucket, cell_key = a[present], bucket[present], cell_key[present]
            if not len(a):
                continue
            same = cell_key == key[a]
            begin = ranks[a] + 1
            begin[~same] = np.searchsorted(sorted_keys, _sweep_key(bucket[~same], start[a[~same]]))
            end = np.searchsorted(sorted_keys, _sweep_key(bucket, stop[a]), side="right")
            lengths = end - begin
            offsets = np.cumsum(lengths)
            pair = np.repeat(np.arange(len(a)), lengths)
            b = order[np.arange(len(pair)) + (end - offsets)[pair]]
            a = a[pair]
            keep = (key[b] == cell_key[pair]) & ((start[a] < start[b]) | (a < b))
            projected_axis = axis[a]
            for dim in range(3):
                keep &= (projected_axis == dim) | ((lows[a, dim] < highs[b, dim]) & (lows[b, dim] < highs[a, dim]))
            yield a[keep], b[keep]


def _coincident_pairs(tris, corners, normals):
    """Pairs with positive overlap and matching planes."""
    v0, v1, v2 = corners.transpose(1, 0, 2)
    lows = np.minimum(v0, np.minimum(v1, v2))
    highs = np.maximum(v0, np.maximum(v1, v2))
    padding = PLANE_SPACINGS * np.spacing(np.maximum(np.abs(lows), np.abs(highs)).astype(np.float32))
    pairs = set()
    for a, b in _plane_candidates(corners, normals, lows, highs, padding):
        dot = (normals[a] * normals[b]).sum(axis=1)
        # With parallel normals, opposing interiors at a shared edge can only touch.
        left, right = tris[a], tris[b]
        right = np.where(dot[:, None] > 0, right[:, ::-1], right)
        next_left = np.roll(left, -1, axis=1)
        next_right = np.roll(right, -1, axis=1)
        adjacent = np.any((left[:, :, None] == right[:, None, :])
                          & (next_left[:, :, None] == next_right[:, None, :]), axis=(1, 2))
        keep = (np.abs(dot) >= PARALLEL_COS) & ~adjacent
        a, b = a[keep], b[keep]
        spacing = np.maximum(padding[a], padding[b])
        na, nb = normals[a], normals[b]
        delta_ab = corners[b] - corners[a, :1]
        delta_ba = corners[a] - corners[b, :1]
        planar = ((np.abs(delta_ab @ na[:, :, None]).max(axis=1)[:, 0] <= (spacing * np.abs(na)).sum(axis=1))
                  & (np.abs(delta_ba @ nb[:, :, None]).max(axis=1)[:, 0] <= (spacing * np.abs(nb)).sum(axis=1)))
        a, b = a[planar], b[planar]
        paired = corners[[a, b]]
        radii = np.linalg.norm(paired - paired.mean(axis=2, keepdims=True), axis=3).max(axis=2)
        margin = OVERLAP_EPSILON * radii.min(axis=0)
        overlap = _positive_overlap(corners[a], corners[b], normals[a], margin)
        pairs.update(zip(np.minimum(a[overlap], b[overlap]), np.maximum(a[overlap], b[overlap])))
    return sorted(pairs)


def _subtract(polygon, triangle, tolerance):
    """Convex pieces outside a triangle, with edge points shared by both halves of each cut."""
    edges = np.roll(triangle, -1, axis=0) - triangle
    inward = edges[:, ::-1] * [-1, 1]
    inward *= np.sign(inward[0] @ edges[1])
    pieces = []
    for start, direction in zip(triangle, inward):
        distance = (polygon - start) @ direction
        distance[np.abs(distance) <= tolerance * np.linalg.norm(direction)] = 0
        if not np.any(distance < 0):
            continue
        if not np.any(distance > 0):
            return pieces + [polygon]
        inside, outside = [], []
        for point, signed, last, previous in zip(polygon, distance, np.roll(polygon, 1, axis=0),
                                                 np.roll(distance, 1)):
            if (signed < 0 < previous) or (previous < 0 < signed):
                seam = point + signed / (signed - previous) * (last - point)
                inside.append(seam)
                outside.append(seam)
            if signed >= 0:
                inside.append(point)
            if signed <= 0:
                outside.append(point)
        pieces.append(np.asarray(outside))
        polygon = np.asarray(inside)
    return pieces


def _conform(polygons, origins, normals, axis, tolerance):
    """Split both sides at every seam vertex, and lift each shared vertex on its lowest owner's plane."""
    axes = (axis + np.array([1, 2])) % 3
    points = []
    boundaries = []
    for source, polygon in polygons:
        ids = []
        for point in polygon:
            match = np.flatnonzero(np.max(np.abs(np.asarray(points).reshape(-1, 2) - point), axis=1) <= tolerance)
            if not len(match):
                ids.append(len(points))
                points.append(point)
            else:
                ids.append(match[0])
        boundaries.append((source, list(dict.fromkeys(ids))))

    points = np.asarray(points)
    vertices = np.full((len(points), 3), np.nan)
    vertices[:, axes] = points
    centres = []
    faces = []
    source_ids = []
    for source, ids in boundaries:
        boundary = []
        for a, b in zip(ids, ids[1:] + ids[:1]):
            edge = points[b] - points[a]
            delta = points - points[a]
            along = (delta @ edge) / (edge @ edge)
            across = delta @ (edge[::-1] * [-1, 1])
            between = np.flatnonzero((along > 0) & (along < 1)
                                     & (np.abs(across) <= tolerance * np.linalg.norm(edge)))
            boundary.extend([a, *between[np.argsort(along[between])]])
        if len(boundary) < 3:
            continue
        normal, origin = normals[source], origins[source]
        new = [i for i in boundary if np.isnan(vertices[i, axis])]
        vertices[new, axis] = origin[axis] - (points[new] - origin[axes]) @ normal[axes] / normal[axis]
        if len(boundary) == 3:
            faces.append(boundary)
            source_ids.append(source)
        else:
            centre = len(vertices) + len(centres)
            centres.append(vertices[boundary].mean(axis=0))
            faces.extend((centre, a, b) for a, b in zip(boundary, boundary[1:] + boundary[:1]))
            source_ids.extend([source] * len(boundary))
    vertices = np.concatenate((vertices, np.asarray(centres).reshape(-1, 3)))
    vertices, faces = compact(vertices, np.asarray(faces, dtype=np.int64).reshape(-1, 3))
    return vertices, faces, np.asarray(source_ids, dtype=np.int64)


def ray_mesh(positions, tris, normals):
    """Float32 ray geometry, its source ids, and the coincident source groups."""
    if len(tris) < 2:
        return positions, tris, None, ()
    corners = positions[tris].astype(np.float64)
    pairs = _coincident_pairs(tris, corners, normals)
    if not pairs:
        return positions, tris, None, ()

    affected, edges = np.unique(pairs, return_inverse=True)
    graph = csr_array((np.ones(len(pairs), bool), tuple(edges.reshape(-1, 2).T)),
                      shape=(len(affected), len(affected)))
    _, labels = connected_components(graph, directed=False)
    lower = {}
    for a, b in pairs:
        lower.setdefault(b, []).append(a)

    keep = np.ones(len(tris), bool)
    keep[affected] = False
    source_ids = [np.flatnonzero(keep)]
    vertex_parts = [positions]
    face_parts = [tris[keep]]
    vertex_count = len(positions)
    groups = []
    for group in grouped_indices(labels).values():
        sources = affected[group]
        groups.append(sources)
        axis = np.abs(normals[sources[0]]).argmax()
        axes = (axis + np.array([1, 2])) % 3
        tolerance = CLIP_EPSILON * np.ptp(corners[sources][:, :, axes], axis=(0, 1)).max()
        polygons = []
        for source in sources:
            remaining = [corners[source][:, axes]]
            for clipper in lower.get(source, ()):
                triangle = corners[clipper][:, axes]
                remaining = [part for polygon in remaining for part in _subtract(polygon, triangle, tolerance)]
            polygons.extend((source, polygon) for polygon in remaining)
        vertices, faces, owners = _conform(polygons, corners[:, 0], normals, axis, tolerance)
        vertex_parts.append(vertices.astype(np.float32))
        face_parts.append(faces + vertex_count)
        source_ids.append(owners)
        vertex_count += len(vertices)

    source_ids = np.concatenate(source_ids)
    order = np.argsort(source_ids, kind="stable")
    return np.concatenate(vertex_parts), np.concatenate(face_parts)[order], source_ids[order], groups
