"""Find the orthographic boundary of a wall's coverage and its supporting source vertices."""

from collections import defaultdict
from typing import NamedTuple

from matplotlib.path import Path
import numpy as np

from r3d.geometry import (WELD_TOLERANCE, compact, corner_edges, grouped_indices, triangle_search,
                          triangles_within, weld_map)
from r3d.mesh_bundle import OPENING_RIM, opening_records


class Rim(NamedTuple):
    """Frontal polygons, their edge depths, and the source vertices supporting the same edges."""
    polygons: tuple[np.ndarray, ...]
    depths: np.ndarray
    points: np.ndarray


def _cross(a, b):
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def _exposed_intervals(a, b, nearby):
    """Parts of a clockwise edge with no projected triangle on its exterior side."""
    edge = b - a
    length = np.linalg.norm(edge)
    outside = np.array([-edge[1], edge[0]]) / length
    sides = np.roll(nearby, -1, axis=1) - nearby
    side_length = np.linalg.norm(sides, axis=2)
    tolerance = side_length * WELD_TOLERANCE
    start = _cross(sides, a - nearby)
    slope = _cross(sides, edge)
    parallel = np.abs(slope) <= tolerance
    exterior = (start > tolerance) | ((np.abs(start) <= tolerance) & (_cross(sides, outside) >= 0.))
    hits = ~(parallel & exterior).any(axis=1)
    breaks = np.divide(-start, slope, out=np.zeros_like(start), where=~parallel)
    low = np.maximum(0., np.max(np.where((slope < 0.) & ~parallel, breaks, -np.inf), axis=1))
    high = np.minimum(1., np.min(np.where((slope > 0.) & ~parallel, breaks, np.inf), axis=1))
    resolution = WELD_TOLERANCE / length
    covered = sorted(zip(low[hits & (high > low)], high[hits & (high > low)], strict=True))
    end = 0.
    for left, right in covered:
        if left > end + resolution:
            yield end, left
        end = max(end, right)
    if end < 1. - resolution:
        yield end, 1.


def wall_rims(src, plane):
    """The projected boundary loops of the wall, with the source edges that produce them."""
    p, t = compact(src.p, src.tri_v[plane.tris])
    uv = plane.uv(p)
    _, ids = weld_map(uv)
    t = t[(ids[t] != ids[np.roll(t, 1, axis=1)]).all(axis=1)]
    if not len(t):
        return []
    triangles = uv[t]
    search = triangle_search(np.pad(triangles, ((0, 0), (0, 0), (0, 1))))
    edges = corner_edges(t)
    keys = ids[edges]
    _, groups = np.unique(np.sort(keys, axis=1), axis=0, return_inverse=True)
    segments, depths, supports = [], [], []
    for rows in grouped_indices(groups.reshape(-1)).values():
        forward = keys[rows, 0] < keys[rows, 1]
        if forward.any() and not forward.all():
            continue
        a, b = uv[edges[rows[0]]]
        near = triangles_within(search, np.append((a + b) / 2, 0.),
                                np.linalg.norm(a - b) / 2 + WELD_TOLERANCE)
        edge_depth = plane.depth(p[edges[rows[0]]])
        for start, end in _exposed_intervals(a, b, triangles[near]):
            t = np.array([start, end])
            segments.append(a + t[:, None] * (b - a))
            depths.append(edge_depth[0] + t * (edge_depth[1] - edge_depth[0]))
            supports.append(np.unique(edges[rows]))
    if not segments:
        return []
    return _boundary_loops(np.concatenate(segments), depths, supports, p)


def _boundary_loops(points, depths, supports, source):
    first, ids = weld_map(points)
    edges = ids.reshape(-1, 2)
    outgoing = defaultdict(list)
    for index, (a, b) in enumerate(edges):
        if a != b:
            outgoing[a].append(index)
    visited = set()
    loops = []
    for first_edge in range(len(edges)):
        chain = {}
        edge = first_edge
        while edge not in visited and edge not in chain:
            chain[edge] = len(chain)
            end = edges[edge, 1]
            following = outgoing.get(end, ())
            if len(following) != 1:
                break
            edge, = following
        else:
            if edge in chain:
                loop = list(chain)[chain[edge]:]
                if len(loop) >= edges.shape[1] + 1:
                    uv = points[first[edges[loop, 0]]]
                    xyz = source[np.unique(np.concatenate([supports[index] for index in loop]))]
                    depth = np.array([depths[index][0] for index in loop])
                    loops.append((uv, xyz, depth))
        visited.update(chain)
    return loops


def hole_rim(hole, loops):
    """Match the wall's enclosed rim and any islands to a detected hole."""
    y, x = np.nonzero(hole.mask)
    centre = hole.box[:2] + (np.column_stack((x, y)) + 0.5) * hole.res
    candidates = []
    for index, (uv, _, _) in enumerate(loops):
        signed_area = _cross(uv, np.roll(uv, -1, axis=0)).sum()
        if signed_area > 0 and polygon(uv).contains_points(centre).mean() > 0.5:
            candidates.append((signed_area, index))
    if not candidates:
        return None
    _, index = min(candidates)
    outer = polygon(loops[index][0])
    rings = [loops[index], *(row for i, row in enumerate(loops)
                             if i != index and outer.contains_points(row[0]).all())]
    uv, source, depth = zip(*rings, strict=True)
    return Rim(uv, np.concatenate(depth), np.unique(np.concatenate(source), axis=0))


def polygon(uv):
    """A closed path in wall coordinates."""
    return Path(np.vstack((uv, uv[:1])), closed=True)


def quad_axes(loop):
    edges = loop[[1, -1]] - loop[0]
    return edges / np.linalg.norm(edges, axis=1, keepdims=True)


class RimTicks(np.ndarray):
    """Output vertices with the rim segments that may be split after cutting."""
    segments: np.ndarray


def rim_segments(record):
    """Lift aperture edges to their cut supports using the quad's two wall axes."""
    quad = record.get("choice", {}).get("quad")
    if quad is None or "corners" not in record:
        return []
    corners, quad = np.asarray(record["corners"]), np.asarray(quad)
    rim = record[OPENING_RIM]
    points = np.asarray(rim["points"])
    uv = points @ quad_axes(corners).T @ quad_axes(quad)
    segments = []
    for loop in rim["polygons"]:
        for a, b in zip(loop, np.roll(loop, -1, axis=0)):
            edge = b - a
            length = np.linalg.norm(edge)
            if length <= WELD_TOLERANCE:
                continue
            along = (uv - a) @ (edge / length)
            gap = np.linalg.norm(uv - a - along[:, None] * (edge / length), axis=1)
            ids = np.flatnonzero((gap <= WELD_TOLERANCE) & (along >= -WELD_TOLERANCE)
                                 & (along <= length + WELD_TOLERANCE))
            ordered = points[ids[np.argsort(along[ids])]]
            segments.extend(zip(ordered[:-1], ordered[1:]))
    return segments


def rim_ticks(rows, position_scale):
    """The bundle's source rim positions in mesh output ticks, or None without openings."""
    records = [record for row in rows for record in opening_records(row)]
    records.extend(getattr(rows, "rims", ()))
    points = [record[OPENING_RIM]["points"] for record in records if "source_triangles" in record]
    if not points:
        return None
    ticks = np.unique(np.rint(np.concatenate(points) * position_scale).astype(np.int64), axis=0).view(RimTicks)
    edges = [edge for record in records if "source_triangles" in record for edge in rim_segments(record)]
    ticks.segments = np.rint(np.asarray(edges) * position_scale)
    return ticks


def rim_locks(ticks, rim_ticks):
    """Keep rim points and vertices introduced by conforming edge splits in output ticks."""
    _, ids = weld_map(np.concatenate((ticks, rim_ticks)), tolerance=None)
    locked = np.isin(ids[:len(ticks)], ids[len(ticks):])
    segments = getattr(rim_ticks, "segments", ())
    if len(segments) and len(ticks):
        from scipy.spatial import cKDTree

        tree = cKDTree(ticks)
        # Rounding a split point to the output grid moves it by at most half a cell diagonal.
        tolerance = np.sqrt(ticks.shape[1]) / 2
        for a, b in segments:
            edge = b - a
            length = np.linalg.norm(edge)
            if not length:
                continue
            nearby = tree.query_ball_point((a + b) / 2, length / 2 + tolerance)
            delta = ticks[nearby] - a
            t = np.clip(delta @ edge / (edge @ edge), 0., 1.)
            locked[nearby] |= np.linalg.norm(delta - t[:, None] * edge, axis=1) <= tolerance
    return locked
