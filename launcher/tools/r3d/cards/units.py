"""Find card-sized rows of slender parts and connected parts removed by the alpha mask."""

from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial.distance import cdist

from r3d.geometry import grouped_indices, object_groups, principal_frame, weld_map

# A bar must be at least this many times as long as it is wide.
UNIT_SLENDERNESS = 6.
# Minimum absolute cosine between bar or row directions.
UNIT_PARALLEL_COS = 0.95
# Fewest parallel bars that make up a row.
UNIT_BARS_MIN = 4
# Maximum centre separation as a multiple of the longer bar.
UNIT_BAR_REACH = 2.
# Fewest triangles in a connected bar.
UNIT_BAR_TRIANGLES_MIN = 2
# Largest normal spread as a share of the smaller in-plane PCA spread.
UNIT_PLANARITY_MAX = 0.25


@dataclass(frozen=True)
class ThinUnit:
    triangles: np.ndarray
    centre: np.ndarray
    axes: np.ndarray
    extents: np.ndarray
    bars: int
    bar_width: float | None = None


def box_unit(rows, points, axes, bars, width=None):
    origin = points.mean(axis=0)
    local = (points - origin) @ axes
    lo, hi = local.min(axis=0), local.max(axis=0)
    return ThinUnit(np.sort(rows), origin + ((hi + lo) / 2) @ axes.T, axes, (hi - lo) / 2, bars, width)


def bar_rows(centres, directions, lengths):
    """Connected parallel bars with compatible nearest-neighbour row directions."""
    distances = cdist(centres, centres)
    parallel = np.abs(directions @ directions.T) > UNIT_PARALLEL_COS
    along = directions @ centres.T - np.sum(directions * centres, axis=1, keepdims=True)
    off_bar = np.sqrt(np.maximum(distances ** 2 - along ** 2, 0.))
    neighbour = np.where(parallel & (off_bar > np.finfo(float).eps), distances, np.inf).argmin(axis=1)
    rows = centres[neighbour] - centres
    rows -= np.sum(rows * directions, axis=1, keepdims=True) * directions
    spacing = np.linalg.norm(rows, axis=1, keepdims=True)
    rows = np.divide(rows, spacing, out=np.zeros_like(rows), where=spacing > np.finfo(float).eps)
    same_row = np.abs(rows @ rows.T) > UNIT_PARALLEL_COS
    along_row = rows @ centres.T - np.sum(rows * centres, axis=1, keepdims=True)
    aligned = np.abs(along_row) > UNIT_PARALLEL_COS * off_bar
    reach = UNIT_BAR_REACH * np.maximum(lengths[:, None], lengths)
    links = parallel & same_row & aligned & aligned.T & (distances <= reach)
    _, groups = connected_components(csr_matrix(links), directed=False)
    return grouped_indices(groups).values(), rows, spacing[:, 0]


def planar_rows(part_rows, points):
    """Group slender parts into rows and reserve their bars before attaching rails."""
    bars, frames = [], []
    for index, (rows, vertices) in enumerate(zip(part_rows, points)):
        if len(rows) < UNIT_BAR_TRIANGLES_MIN:
            continue
        centre, axes, local = principal_frame(vertices)
        width, length = np.ptp(local, axis=0)[-2:]
        if length > 0 and length >= UNIT_SLENDERNESS * width:
            bars.append(index)
            frames.append((centre, axes[:, -1], width, length))
    if len(bars) < UNIT_BARS_MIN:
        return []
    centres, along, widths, lengths = map(np.asarray, zip(*frames))
    groups, across, spacings = bar_rows(centres, along, lengths)
    cores = []
    for members in groups:
        if len(members) < UNIT_BARS_MIN:
            continue
        parts = [bars[i] for i in members]
        vertices = np.concatenate([points[i] for i in parts])
        _, _, principal = principal_frame(vertices)
        normal_spread, in_plane_spread, _ = np.sort(principal.std(axis=0))
        if normal_spread > UNIT_PLANARITY_MAX * in_plane_spread:
            continue
        bar = along[members[0]]
        row = across[members[0]]
        axes = np.column_stack((row, bar, np.cross(row, bar)))
        width = float(np.median(widths[members]))
        spacing = float(np.median(spacings[members]))
        core = box_unit(np.concatenate([part_rows[i] for i in parts]), vertices, axes, len(parts), width)
        cores.append((parts, core, spacing))

    used = {i for parts, _, _ in cores for i in parts}
    free = dict.fromkeys(i for i in range(len(points)) if i not in used)
    out = []
    for parts, core, spacing in cores:
        limits = core.extents + [spacing, spacing, core.bar_width]
        rails = [i for i in free if (np.abs((points[i] - core.centre) @ core.axes) <= limits).all()]
        for i in rails:
            del free[i]
        joined = parts + rails
        out.append(box_unit(np.concatenate([part_rows[i] for i in joined]), np.concatenate([points[i] for i in joined]),
                            core.axes, core.bars, core.bar_width))
    return out


def find_units(positions, triangles, owners, dropped) -> list[ThinUnit]:
    """Find units in source object and triangle order at the camera reference's position precision."""
    positions = np.asarray(positions, dtype=np.float32).astype(np.float64)
    triangles = np.asarray(triangles)
    dropped = np.asarray(dropped, dtype=bool)
    _, welded = weld_map(positions)
    units = []
    for rows in grouped_indices(owners).values():
        if len(rows) < UNIT_BARS_MIN * UNIT_BAR_TRIANGLES_MIN and not dropped[rows].any():
            continue
        labels = object_groups(positions, triangles[rows], rows, welded=welded)
        parts, points, found = [], [], []
        for indices in grouped_indices(labels).values():
            part = rows[indices]
            vertices = positions[np.unique(triangles[part])]
            if not dropped[part].all():
                parts.append(part)
                points.append(vertices)
                continue
            _, axes, _ = principal_frame(vertices)
            frame = axes[:, ::-1]
            frame[:, 2] = np.cross(frame[:, 0], frame[:, 1])
            found.append(box_unit(part, vertices, frame, 0))
        if len(parts) >= UNIT_BARS_MIN:
            found.extend(planar_rows(parts, points))
        units.extend(sorted(found, key=lambda unit: unit.triangles[0]))
    return units
