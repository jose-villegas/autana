"""Find rows of bars and thin panels, and connected parts removed by the alpha mask."""

from dataclasses import dataclass, replace

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from r3d import log
from r3d.cards.bake import QUAD_TRIANGLES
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
# Repeated stock may differ by one facet at a trimmed edge. Reject a branch or a right-angle corner.
REPEAT_SIZE_CHANGE = .15
REPEAT_GAP_CV = .05
TURN_COS_MIN = 2 / 3
ROW_HEIGHT_SHARE = .1
UP = np.array([0., 1., 0.])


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
    outline: np.ndarray | None = None
    rail: tuple = ()
    repeats: int = 0
    # Flush on the surface behind it (cards.flush): kept in the list so unit ordinals stay, but never carded.
    flush: bool = False

    @property
    def is_row(self):
        return self.lattice or self.bars + self.planar > 0


def box_unit(rows, points, axes, bars, width=None, planar=0, lattice=False, members=()):
    origin = points.mean(axis=0)
    local = (points - origin) @ axes
    lo, hi = local.min(axis=0), local.max(axis=0)
    return ThinUnit(np.sort(rows), origin + ((hi + lo) / 2) @ axes.T, axes, (hi - lo) / 2, bars, width, planar,
                    lattice, members)


def wider_pairs(tree, row, reach):
    """Expand a local search until the caller has the complete nearest neighbourhood, including ties."""
    radius = max(reach, WELD_TOLERANCE)
    while True:
        radius *= 2
        others = np.asarray(tree.query_ball_point(tree.data[row], radius, return_sorted=True))
        yield np.full(len(others), row), others, radius
        if len(others) == tree.n:
            return


def bar_rows(centres, directions, lengths, normals, slender, *, depths=None):
    """Connected parallel bars with compatible nearest-neighbour row directions."""

    def projections(axes, i, j):
        # Both endpoints need their own signed offset. Matrix products preserve the rounding at axial ties.
        pairs = np.column_stack([i, j])
        cross = axes[pairs] @ centres[pairs].transpose(0, 2, 1)
        return cross[:, 0, 1] - (axes[i] * centres[i]).sum(axis=1), cross[:, 1, 0] - (axes[j] * centres[j]).sum(axis=1)

    def candidates(i, j):
        parallel = np.abs((directions[i] * directions[j]).sum(axis=1)) > UNIT_PARALLEL_COS
        parallel &= slender[i] | slender[j] | (np.abs((normals[i] * normals[j]).sum(axis=1)) > UNIT_PARALLEL_COS)
        if depths is not None:
            for a, offset in zip((i, j), projections(normals, i, j)):
                parallel &= slender[a] | (np.abs(offset) <= depths[a] / 2 + WELD_TOLERANCE)
        i, j = i[parallel], j[parallel]
        distance = np.linalg.norm(centres[i] - centres[j], axis=1)
        offsets = [np.sqrt(np.maximum(distance ** 2 - along ** 2, 0.)) for along in projections(directions, i, j)]
        return i, j, distance, offsets

    reach = UNIT_BAR_REACH * lengths.max()
    tree = cKDTree(centres)
    pairs = tree.query_pairs(reach, output_type='ndarray')
    i, j, distance, offsets = candidates(*pairs.T)
    nearest = np.full(len(centres), np.inf)
    for a, off in zip((i, j), offsets):
        valid = off > np.finfo(float).eps
        np.minimum.at(nearest, a[valid], distance[valid])
    neighbour = np.full(len(centres), len(centres))
    for (a, b), off in zip(((i, j), (j, i)), offsets):
        tied = (distance == nearest[a]) & (off > np.finfo(float).eps)
        np.minimum.at(neighbour, a[tied], b[tied])
    # Linking has a reach limit, but the row direction and spacing use the nearest parallel bar at any distance.
    for row in np.flatnonzero(~np.isfinite(nearest)):
        neighbour[row] = 0
        for a, b, _ in wider_pairs(tree, row, reach):
            _, other, d, (off, _) = candidates(a, b)
            valid = off > np.finfo(float).eps
            if valid.any():
                neighbour[row] = other[valid][d[valid].argmin()]
                break
    rows = centres[neighbour] - centres
    rows -= np.sum(rows * directions, axis=1, keepdims=True) * directions
    spacing = np.linalg.norm(rows, axis=1, keepdims=True)
    rows = np.divide(rows, spacing, out=np.zeros_like(rows), where=spacing > np.finfo(float).eps)
    links = np.abs((rows[i] * rows[j]).sum(axis=1)) > UNIT_PARALLEL_COS
    for along, off in zip(projections(rows, i, j), offsets):
        links &= np.abs(along) > UNIT_PARALLEL_COS * off
    links &= distance <= UNIT_BAR_REACH * np.maximum(lengths[i], lengths[j])
    graph = csr_matrix((np.ones(links.sum(), bool), (i[links], j[links])), shape=(len(centres),) * 2)
    _, groups = connected_components(graph, directed=False)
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
        if bars and widths[narrow].std() <= UNIT_REPEAT_CV_MAX * widths[narrow].mean():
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


def ordered_repeats(points):
    """Open chains of similar solids at regular pitch, walking local neighbours around the bend."""
    centres, sizes = [], []
    for vertices in points:
        centre, _, local = principal_frame(vertices)
        centres.append(centre)
        sizes.append(np.ptp(local, axis=0))
    centres, sizes = np.asarray(centres), np.asarray(sizes)
    if len(centres) < LATTICE_MEMBERS_MIN:
        return
    height = centres @ UP

    def similar_pairs(i, j):
        distance = np.linalg.norm(centres[i] - centres[j], axis=1)
        similar = (distance > WELD_TOLERANCE) & (abs(height[i] - height[j]) <= ROW_HEIGHT_SHARE * distance)
        for length in sizes.T:
            short = np.minimum(length[i], length[j])
            similar &= np.abs(length[i] - length[j]) <= REPEAT_SIZE_CHANGE * short + WELD_TOLERANCE
        return i[similar], j[similar], distance[similar]

    tree = cKDTree(centres)
    factor = 1 + REPEAT_SIZE_CHANGE
    pitch = tree.query(centres, k=[2])[0]
    reach = factor * max(np.median(pitch), WELD_TOLERANCE)
    i, j, distance = similar_pairs(*tree.query_pairs(reach, output_type='ndarray').T)
    nearest = np.full(len(centres), np.inf)
    np.minimum.at(nearest, i, distance)
    np.minimum.at(nearest, j, distance)
    edges = [(i, j, distance)]
    # Pitch has no absolute limit. Widen only searches whose tolerance extends past the local pairs.
    for row in np.flatnonzero(factor * nearest > reach):
        for a, b, radius in wider_pairs(tree, row, reach):
            a, b, d = similar_pairs(a, b)
            if len(d) and factor * d.min() <= radius:
                break
        if len(d):
            nearest[row] = d.min()
            extra = (d > reach) & (d <= factor * nearest[row]) & (a < b)
            edges.append((a[extra], b[extra], d[extra]))
    i, j, distance = map(np.concatenate, zip(*edges))
    keep = distance <= factor * np.minimum(nearest[i], nearest[j])
    links = csr_matrix((np.ones(keep.sum(), bool), (i[keep], j[keep])), shape=(len(centres),) * 2)
    links = links + links.T
    _, labels = connected_components(links, directed=False)
    degree = np.diff(links.indptr)
    for ids in grouped_indices(labels).values():
        ends = ids[degree[ids] == 1]
        if len(ids) < LATTICE_MEMBERS_MIN or len(ends) != 2 or degree[ids].max() > 2:
            continue
        chain = [ends[0]]
        for _ in range(len(ids) - 1):
            chain.append(next(i for i in links[chain[-1]].indices if i not in chain))
        path = centres[chain].copy()
        path[:, 1] = 0
        steps = np.diff(path, axis=0)
        pitch = np.linalg.norm(steps, axis=1)
        directions = steps / pitch[:, None]
        turns = (directions[1:] * directions[:-1]).sum(axis=1)
        if (pitch.std() > REPEAT_GAP_CV * pitch.mean() or turns.min() < TURN_COS_MIN
                or (directions @ directions[0]).min() >= UNIT_PARALLEL_COS):
            continue
        yield chain, path, pitch.mean()


def arc_stations(path):
    """Distance along the polyline at each knot."""
    return np.r_[0., np.linalg.norm(np.diff(path, axis=0), axis=1).cumsum()]


def along_outline(points, path):
    """Nearest station and distance on an open horizontal polyline."""
    delta = np.diff(path, axis=0)
    lengths = np.linalg.norm(delta, axis=1)
    offset = points[:, None] - path[:-1]
    offset[:, :, 1] = 0
    fraction = np.clip((offset * delta).sum(axis=2) / lengths ** 2, 0., 1.)
    distance = np.linalg.norm(offset - fraction[:, :, None] * delta, axis=2)
    rows = np.arange(len(points)), distance.argmin(axis=1)
    stations = arc_stations(path)
    return stations[rows[1]] + fraction[rows] * lengths[rows[1]], distance[rows]


def bent_rows(parts, points):
    """Combine parallel runs and a continuous rail spanning the same outline."""
    runs = sorted(ordered_repeats(points), key=lambda run: -len(run[0]))
    used = {i for chain, _, _ in runs for i in chain}
    result = []
    while runs:
        members, path, pitch = runs.pop(0)
        members = members.copy()
        repeats = 1
        length = pitch * (len(path) - 1)
        for other in runs[:]:
            chain, line, spacing = other
            heights = [np.concatenate([points[i][:, 1] for i in row]) for row in (members, chain)]
            if (max(h.min() for h in heights) <= min(h.max() for h in heights) + length
                    and abs(spacing - pitch) <= REPEAT_SIZE_CHANGE * pitch
                    and max(along_outline(line, path)[1].max(), along_outline(path, line)[1].max()) <= pitch):
                members.extend(chain)
                repeats += 1
                runs.remove(other)
        vertices = np.concatenate([points[i] for i in members])
        start, end = path[0] - path[1], path[-1] - path[-2]
        path = np.vstack([path[0] + start, path, path[-1] + end])
        span = arc_stations(path)[-1]
        rail = []
        for i, v in enumerate(points):
            if i in used or np.ptp(v[:, 1]) > pitch:
                continue
            if v[:, 1].min() > vertices[:, 1].max() + pitch or v[:, 1].max() < vertices[:, 1].min() - pitch:
                continue
            station, away = along_outline(v, path)
            if np.ptp(station) >= span - 2 * pitch - WELD_TOLERANCE and away.max() <= pitch / 2:
                rail.append(i)
                used.add(i)
                break
        all_parts = members + rail
        vertices = np.concatenate([points[i] for i in all_parts])
        across = path[-1] - path[0]
        across /= np.linalg.norm(across)
        axes = np.column_stack([across, UP, np.cross(across, UP)])
        unit = box_unit(np.concatenate([parts[i] for i in all_parts]), vertices, axes, 0, planar=len(members))
        result.append(replace(unit, outline=path, repeats=repeats,
                              rail=tuple(np.concatenate([parts[i] for i in rail])) if rail else ()))
    return result, used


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
            # A cut-out quad is one picture: judged a triangle at a time, half of it would draw as a solid wedge.
            masked = dropped[part].any() if len(part) == len(QUAD_TRIANGLES) else dropped[part].all()
            if masked or (len(part) >= LATTICE_MEMBERS_MIN and (tested is None or not tested[part].any())):
                _, axes, local = principal_frame(vertices)
                frame = axes[:, ::-1].copy()
                frame[:, 2] = np.cross(frame[:, 0], frame[:, 1])
                unit = (box_unit(part, vertices, frame, 0) if masked else
                        welded_lattice(part, vertices, faces.reshape(-1, 3), frame, local))
                if unit is not None:
                    if owned is not None and owned[part].any():
                        name = names[owner] if names is not None else owner
                        log(f"lattice: {name} part {number} left to opening capture, {owned[part].sum()} rows")
                        continue
                    found.append(unit)
                    continue
            if owned is not None and owned[part].any():
                continue
            parts.append(part)
            points.append(vertices)
        if len(parts) >= UNIT_BARS_MIN:
            stock = [i for i, part in enumerate(parts) if len(part) >= UNIT_BAR_TRIANGLES_MIN]
            taken = set()
            if len(stock) >= LATTICE_MEMBERS_MIN:
                bent, used = bent_rows([parts[i] for i in stock], [points[i] for i in stock])
                taken = {stock[i] for i in used}
                found.extend(bent)
            found.extend(planar_rows([v for i, v in enumerate(parts) if i not in taken],
                                     [v for i, v in enumerate(points) if i not in taken]))
        units.extend(sorted(found, key=lambda unit: unit.triangles[0]))
    return units
