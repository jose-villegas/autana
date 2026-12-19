"""Find the orthographic boundary of a wall's coverage and match fitted border ticks."""

from collections import defaultdict

from matplotlib.path import Path
import numpy as np

from r3d.geometry import (WELD_TOLERANCE, compact, corner_edges, grouped_indices, part_labels, triangle_search,
                          triangles_within, weld_map)
from r3d.mesh_bundle import OPENING_RIM, opening_records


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
    """Projected boundary loops of the wall."""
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
    segments = []
    for rows in grouped_indices(groups.reshape(-1)).values():
        forward = keys[rows, 0] < keys[rows, 1]
        if forward.any() and not forward.all():
            continue
        a, b = uv[edges[rows[0]]]
        near = triangles_within(search, np.append((a + b) / 2, 0.),
                                np.linalg.norm(a - b) / 2 + WELD_TOLERANCE)
        for start, end in _exposed_intervals(a, b, triangles[near]):
            t = np.array([start, end])
            segments.append(a + t[:, None] * (b - a))
    if not segments:
        return []
    return _boundary_loops(np.concatenate(segments))


def _boundary_loops(points):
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
                    loops.append(uv)
        visited.update(chain)
    return loops


def hole_rim(hole, loops):
    """Match the smallest enclosing wall loop to the raster hole."""
    y, x = np.nonzero(hole.mask)
    centre = hole.box[:2] + (np.column_stack((x, y)) + 0.5) * hole.res
    candidates = []
    for index, uv in enumerate(loops):
        signed_area = _cross(uv, np.roll(uv, -1, axis=0)).sum()
        if signed_area > 0 and polygon(uv).contains_points(centre).mean() > 0.5:
            candidates.append((signed_area, index))
    if not candidates:
        return None
    _, index = min(candidates)
    return loops[index]


def polygon(uv):
    """A closed path in wall coordinates."""
    return Path(np.vstack((uv, uv[:1])), closed=True)


def card_rectangles(rows, scale):
    """Card corners in level-bake coordinates, before rounding to ticks."""
    return [np.asarray(record["corners"]) * scale for row in rows for record in opening_records(row)
            if record.get("corners") and "stitches" in record.get("choice", {})]


def rim_ticks(rows, position_scale, *, fit=False):
    """The bundle's fitted cut positions in mesh output ticks, or None without openings."""
    records = [record for row in rows for record in opening_records(row)]
    records.extend(getattr(rows, "rims", ()))
    points = [record[OPENING_RIM]["points"] for record in records
              if "source_triangles" in record and len(record[OPENING_RIM]["points"])]
    if fit:
        points.extend(record["choice"]["supports"] for record in records if record.get("choice", {}).get("supports"))
    if not points:
        return None
    return np.unique(np.rint(np.concatenate(points) * position_scale).astype(np.int64), axis=0)


def rim_parts(points, triangles, owners, faces):
    """Components that must stay with their stitched edge when repeats leave the rest."""
    parts, _ = part_labels(points, triangles, owners)
    return np.isin(parts, parts[faces])


def rim_locks(ticks, rim_ticks):
    """Match every welded copy of a held tick."""
    _, ids = weld_map(np.concatenate((ticks, rim_ticks)), tolerance=None)
    return np.isin(ids[:len(ticks)], ids[len(ticks):])
