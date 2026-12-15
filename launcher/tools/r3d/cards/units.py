"""Find rows of bars and thin panels, and connected parts removed by the alpha mask."""

from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial.distance import cdist

from r3d import log
from r3d.cards.pages import PAGE_MASK_SIDE
from r3d.objects.view_raster import polygon_mask
from r3d.geometry import WELD_TOLERANCE, grouped_indices, object_groups, principal_frame, weld_map

# A bar must be at least this many times as long as it is wide.
UNIT_SLENDERNESS = 6.
# A quarter-width depth admits broad pickets while leaving round stock to the bar test.
UNIT_DEPTH_RATIO_MAX = 0.25
# Minimum absolute cosine between bar or row directions.
UNIT_PARALLEL_COS = 0.95
# Fewest parallel parts that make up a row.
UNIT_BARS_MIN = 4
# Maximum centre separation as a multiple of the longer bar.
UNIT_BAR_REACH = 2.
# Fewest triangles in a connected bar.
UNIT_BAR_TRIANGLES_MIN = 2
# Largest normal spread as a share of the smaller in-plane PCA spread.
UNIT_PLANARITY_MAX = 0.25
# Measure through the middle to miss the end rails. Repeated narrow members with
# regular gaps distinguish a lattice from window trim and perforated solid panels.
LATTICE_SCAN_SHARE = 0.60
LATTICE_MEMBERS_MIN = 5
LATTICE_ASPECT_MIN = 8.
# Maximum coefficient of variation for lattice gaps and the widths of repeated bars.
UNIT_REPEAT_CV_MAX = 0.35
LATTICE_FILL_MAX = 0.80


@dataclass(frozen=True)
class ThinUnit:
    triangles: np.ndarray
    centre: np.ndarray
    axes: np.ndarray
    extents: np.ndarray
    bars: int
    bar_width: float | None = None
    planar: int = 0
    lattice: bool = False
    members: tuple = ()

    @property
    def is_row(self):
        return self.lattice or self.bars + self.planar > 0


def box_unit(rows, points, axes, bars, width=None, planar=0, lattice=False, members=()):
    origin = points.mean(axis=0)
    local = (points - origin) @ axes
    lo, hi = local.min(axis=0), local.max(axis=0)
    return ThinUnit(np.sort(rows), origin + ((hi + lo) / 2) @ axes.T, axes, (hi - lo) / 2, bars, width, planar,
                    lattice, members)


def bar_rows(centres, directions, lengths, normals, slender, *, depths=None):
    """Connected parallel bars with compatible nearest-neighbour row directions."""
    distances = cdist(centres, centres)
    parallel = np.abs(directions @ directions.T) > UNIT_PARALLEL_COS
    # A corner picket can be closer to the next side than to its own neighbour.
    parallel &= slender[:, None] | slender | (np.abs(normals @ normals.T) > UNIT_PARALLEL_COS)
    if depths is not None:
        offsets = normals @ centres.T - np.sum(normals * centres, axis=1, keepdims=True)
        coplanar = slender[:, None] | (np.abs(offsets) <= depths[:, None] / 2 + WELD_TOLERANCE)
        parallel &= coplanar & coplanar.T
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
    """Reserve rows of parallel bars and thin panels before attaching rails."""
    candidates, frames = [], []
    for index, (rows, vertices) in enumerate(zip(part_rows, points)):
        if len(rows) < UNIT_BAR_TRIANGLES_MIN:
            continue
        centre, axes, local = principal_frame(vertices)
        depth, width, length = np.ptp(local, axis=0)
        slender = length > 0 and length >= UNIT_SLENDERNESS * width
        if slender or (width > 0 and depth <= UNIT_DEPTH_RATIO_MAX * width):
            candidates.append(index)
            frames.append((centre, axes[:, -1], axes[:, 0], depth, width, length, slender))
    if len(candidates) < UNIT_BARS_MIN:
        return []
    centres, along, normals, depths, widths, lengths, slender = map(np.asarray, zip(*frames))
    groups, across, spacings = bar_rows(centres, along, lengths, normals, slender)
    cores = []

    def add_row(members):
        bar = along[members[0]]
        row = across[members[0]]
        normal = np.cross(row, bar)
        planar = members[~slender[members]]
        if len(planar):
            # Tangents to a dome can have coplanar centres without sharing a plane through the row.
            offsets = centres[planar] - centres[members].mean(axis=0)
            distance = np.abs(np.sum(offsets * normals[planar], axis=1))
            if (np.any(distance > depths[planar] / 2 + WELD_TOLERANCE)
                    or np.any(np.abs(normals[planar] @ normal) <= UNIT_PARALLEL_COS)):
                return False
        parts = [candidates[i] for i in members]
        vertices = np.concatenate([points[i] for i in parts])
        _, _, principal = principal_frame(vertices)
        normal_spread, in_plane_spread, _ = np.sort(principal.std(axis=0))
        if normal_spread > UNIT_PLANARITY_MAX * in_plane_spread:
            return False
        axes = np.column_stack((row, bar, normal))
        width = float(np.median(widths[members]))
        spacing = float(np.median(spacings[members]))
        bars = len(parts) - len(planar)
        narrow = members[slender[members]]
        stock = ()
        if bars >= UNIT_BARS_MIN and widths[narrow].std() <= UNIT_REPEAT_CV_MAX * widths[narrow].mean():
            stock = tuple(part_rows[candidates[i]] for i in narrow)
        core = box_unit(np.concatenate([part_rows[i] for i in parts]), vertices, axes, bars, width, len(planar),
                        members=stock)
        cores.append((parts, core, spacing))
        return True

    for members in groups:
        if len(members) < UNIT_BARS_MIN or add_row(members) or slender[members].all():
            continue
        runs, directions, gaps = bar_rows(centres[members], along[members], lengths[members],
                                          normals[members], slender[members], depths=depths[members])
        across[members], spacings[members] = directions, gaps
        for run in runs:
            if len(run) >= UNIT_BARS_MIN:
                add_row(members[run])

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
                            core.axes, core.bars, core.bar_width, core.planar, members=core.members))
    return out


def lattice_members(mask, across, along):
    margin = round(len(mask) * (1 - LATTICE_SCAN_SHARE) / 2)
    scans = mask[margin:len(mask) - margin]
    edges = np.diff(scans.astype(np.int8), axis=1, prepend=0, append=0)
    counts = np.count_nonzero(edges > 0, axis=1)
    members = int(np.partition(counts, len(counts) // 2)[len(counts) // 2])
    if members < LATTICE_MEMBERS_MIN:
        return None
    # A cross rail can leave only the two end posts on a scanline.
    edges = edges[counts == members]
    lines, starts = np.nonzero(edges > 0)
    ends = np.nonzero(edges < 0)[1]
    width = np.median(ends - starts) * across / mask.shape[1]
    gaps = (starts[1:] - ends[:-1])[np.diff(lines) == 0]
    if along < LATTICE_ASPECT_MIN * width or gaps.std() > UNIT_REPEAT_CV_MAX * gaps.mean():
        return None
    return members, float(width)


def welded_lattice(rows, vertices, faces, axes, local):
    depth, width, length = np.ptp(local, axis=0)
    if not width or depth > UNIT_DEPTH_RATIO_MAX * width:
        return None
    plane = local[:, 1:]
    pixels = (plane - plane.min(axis=0)) * (PAGE_MASK_SIDE - 1) / [width, length]
    mask = polygon_mask(pixels[faces], PAGE_MASK_SIDE)
    if mask.mean() > LATTICE_FILL_MAX:
        return None
    members = lattice_members(mask.T, length, width) or lattice_members(mask, width, length)
    return box_unit(rows, vertices, axes, *members, lattice=True) if members else None


def find_units(positions, triangles, owners, dropped, *, tested=None, owned=None, names=None) -> list[ThinUnit]:
    """Find units in source object and triangle order at the camera reference's position precision."""
    positions = np.asarray(positions, dtype=np.float32).astype(np.float64)
    triangles = np.asarray(triangles)
    dropped = np.asarray(dropped, dtype=bool)
    _, welded = weld_map(positions)
    units = []
    for owner, rows in grouped_indices(owners).items():
        if len(rows) < LATTICE_MEMBERS_MIN and not dropped[rows].any():
            continue
        labels = object_groups(positions, triangles[rows], rows, welded=welded)
        parts, points, found = [], [], []
        for number, indices in enumerate(grouped_indices(labels).values()):
            part = rows[indices]
            indices, faces = np.unique(triangles[part], return_inverse=True)
            vertices = positions[indices]
            masked = dropped[part].all()
            if masked or (len(part) >= LATTICE_MEMBERS_MIN and (tested is None or not tested[part].any())):
                _, axes, local = principal_frame(vertices)
                frame = axes[:, ::-1].copy()
                frame[:, 2] = np.cross(frame[:, 0], frame[:, 1])
                unit = (box_unit(part, vertices, frame, 0) if masked else
                        welded_lattice(part, vertices, faces.reshape(-1, 3), frame, local))
                if unit is not None:
                    if unit.lattice and owned is not None and owned[part].any():
                        name = names[owner] if names is not None else owner
                        log(f"lattice: {name} part {number} left to opening capture, {owned[part].sum()} rows")
                        continue
                    found.append(unit)
                    continue
            parts.append(part)
            points.append(vertices)
        if len(parts) >= UNIT_BARS_MIN:
            found.extend(planar_rows(parts, points))
        units.extend(sorted(found, key=lambda unit: unit.triangles[0]))
    return units
