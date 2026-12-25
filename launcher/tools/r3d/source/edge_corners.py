"""The corners of a surface's open edges, which a simplifier must keep.

An open edge is where a surface stops: a moulding without a back, resting on the wall behind it. Moving a closed
surface bends its outline, but moving an open edge off what it rests on opens a gap to the sky. So a vertex may
leave an open edge only while the edge moves no more than a tolerance (Douglas and Peucker 1973)."""
import numpy as np

from r3d.geometry import open_edges, weld_map


def _lines(edges):
    """The polylines `edges` (undirected vertex pairs) form: each ends where other than two edges meet, or is a ring
    that ends where it starts."""
    beside = {}
    for a, b in edges.tolist():
        beside.setdefault(a, []).append(b)
        beside.setdefault(b, []).append(a)
    walked = set()
    for start in sorted(beside, key=lambda v: len(beside[v]) == 2):
        for step in beside[start]:
            line = [start]
            while (line[-1], step) not in walked:
                walked.update(((line[-1], step), (step, line[-1])))
                line.append(step)
                if step == start or len(beside[step]) != 2:
                    break
                step = beside[step][beside[step][0] == line[-2]]
            if len(line) > 1:
                yield line


def _corners(line, tolerance):
    """The indices into the polyline `line` (points) that keep it within `tolerance`, its ends among them."""
    kept, spans = {0, len(line) - 1}, [(0, len(line) - 1)]
    while spans:
        first, last = spans.pop()
        if last - first < 2:
            continue
        side, inner = line[last] - line[first], line[first + 1:last] - line[first]
        along = np.clip(inner @ side / max(side @ side, np.finfo(float).tiny), 0, 1)
        away = np.linalg.norm(inner - along[:, None] * side, axis=1)
        middle = first + 1 + int(away.argmax())
        if away[middle - first - 1] > tolerance:
            kept.add(middle)
            spans += [(first, middle), (middle, last)]
    return kept


def edge_corners(points, triangles, tolerance):
    """Which of `points` are corners of the open edges of `triangles`: without them an edge moves more than
    `tolerance`. Points at one place are one, so a texture seam is no open edge."""
    first, welded = weld_map(points)
    place, held = np.asarray(points, dtype=np.float64)[first], np.zeros(len(first), dtype=bool)
    for line in _lines(open_edges(welded[triangles])[0]):
        held[[line[k] for k in _corners(place[line], tolerance)]] = True
    return held[welded]
