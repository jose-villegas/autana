"""Subtract the parts of a source surface that a nearer, depth-tied layer draws."""

from dataclasses import dataclass
from itertools import product

import numpy as np
import shapely

from r3d.depth_code import inverse_depth_step
from r3d.geometry import closest_point_on_triangles, face_normals, grouped_indices, hit_barycentrics
from r3d.objects.contact import PAIR_BATCH
from r3d.objects.stacked_copies import COINCIDENT_PARALLEL

# Fixed-gap candidates allow one part in a hundred of the camera distance, with a model-unit floor.
FIXED_GAP_SHARE = 0.01
FIXED_GAP_FLOOR = 0.25
# Ignore cuts smaller than this share of the parent face.
MIN_COVERED_SHARE = 0.01
# An independently drawn piece must have at least this area in squared model units.
MIN_PIECE_AREA = 1e-4
# Signed distances within this many float64 rounding units of the source coordinates count as coplanar.
COPLANAR_ULPS = 32


@dataclass(frozen=True)
class LayerCoverage:
    """Covered area, share of the object, and object covering the largest area."""
    area: float
    share: float
    cover: int
    coincident: bool


@dataclass(frozen=True)
class LayerSplit:
    """Source rows replaced by triangles grouped by parent face, with one weight per parent corner."""
    replaced: np.ndarray
    parents: np.ndarray
    barycentrics: np.ndarray
    coverage: dict[int, LayerCoverage]
    kept_whole: dict[int, LayerCoverage]


def layer_gap(corners, region, near, *, far=None, fixed=False):
    """One depth step at the farthest camera corner, capped at the far plane when present.

    The fixed alternative uses the nearest distance between the face bounds and camera region.
    """
    if fixed:
        lo, hi = region
        delta = np.maximum(np.maximum(lo - corners.max(axis=1), corners.min(axis=1) - hi), 0)
        distance = np.linalg.norm(delta, axis=1)
        return np.maximum(FIXED_GAP_SHARE * distance, FIXED_GAP_FLOOR)
    a, b, c = np.asarray(corners, dtype=np.float64).transpose(1, 0, 2)
    distance = np.zeros(len(corners))
    for corner in product(*zip(*region)):
        eye = np.broadcast_to(corner, a.shape)
        _, depth = closest_point_on_triangles(eye, a, b, c)
        np.maximum(distance, depth, out=distance)
    if far is not None:
        np.minimum(distance, far, out=distance)
    return inverse_depth_step(distance, near)


def layer_pairs(p, tris, objects, gap, *, inner_ok=True, outer_ok=True):
    """Yield candidate (inner, outer) rows after projected and exact box and plane tests."""
    p = np.asarray(p, dtype=np.float64)
    objects = np.asarray(objects)
    corners = p[tris]
    normals, areas = face_normals(p, tris)
    inner_rows = np.flatnonzero((areas > 0) & inner_ok)
    outer_rows = np.flatnonzero((areas > 0) & outer_ok)
    if not len(inner_rows) or not len(outer_rows):
        return
    low, high = corners.min(axis=1), corners.max(axis=1)
    scale = max(1, np.abs(corners).max())
    epsilon = COPLANAR_ULPS * np.finfo(corners.dtype).eps * scale
    reach = np.broadcast_to(gap, len(tris)) + epsilon
    # A two-axis index bounds the search even when the mesh has a few very large triangles.
    axes = np.argsort(high.max(axis=0) - low.min(axis=0))[-2:]
    x, y = axes
    tree = shapely.STRtree(shapely.box(low[outer_rows, x], low[outer_rows, y], high[outer_rows, x], high[outer_rows, y]))
    batch = max(1, PAIR_BATCH // len(outer_rows))
    for start in range(0, len(inner_rows), batch):
        rows = inner_rows[start:start + batch]
        margin = reach[rows]
        owner, candidate = tree.query(shapely.box(low[rows, x] - margin, low[rows, y] - margin,
                                                  high[rows, x] + margin, high[rows, y] + margin))
        inner, outer = rows[owner], outer_rows[candidate]
        foreign = objects[inner] != objects[outer]
        inner, outer = inner[foreign], outer[foreign]
        margin = reach[inner, None]
        boxes = ((low[inner] - margin <= high[outer]) & (low[outer] <= high[inner] + margin)).all(axis=1)
        inner, outer = inner[boxes], outer[boxes]
        parallel = (normals[inner] * normals[outer]).sum(axis=1) >= COINCIDENT_PARALLEL
        inner, outer = inner[parallel], outer[parallel]
        height = np.einsum("ijk,ik->ij", corners[outer] - corners[inner, :1], normals[inner])
        lo, hi = height.min(axis=1), height.max(axis=1)
        coincident = np.maximum(abs(lo), abs(hi)) <= epsilon
        front = (hi > epsilon) & (lo <= reach[inner])
        keep = front | (coincident & (objects[outer] < objects[inner]))
        if keep.any():
            yield np.column_stack((inner[keep], outer[keep]))


def _plane(inner):
    edge = inner[1] - inner[0]
    axis = edge / np.linalg.norm(edge)
    normal = np.cross(axis, inner[2] - inner[0])
    normal /= np.linalg.norm(normal)
    return np.array([axis, np.cross(normal, axis), normal])


def covered_pieces(inner, outers, gap=np.inf):
    """Covered and remaining polygons in the inner triangle's plane, plus coverage by outer triangle."""
    inner = np.asarray(inner, dtype=np.float64)
    axes = _plane(inner)
    base = shapely.Polygon((inner - inner[0]) @ axes[:2].T)
    if not len(outers):
        return shapely.Polygon(), base, []
    outer = (outers - inner[0]) @ axes.T
    overlaps = shapely.intersection(base, shapely.polygons(outer[..., :2]))
    epsilon = COPLANAR_ULPS * np.finfo(inner.dtype).eps * max(1, np.abs(inner).max(), np.abs(outers).max())
    accepted = []
    for row in np.flatnonzero(shapely.area(overlaps) > 0):
        polygon = overlaps[row]
        # Check separation on the actual overlap, where both planes draw.
        xy = shapely.get_coordinates(polygon)
        xyz = outer[row]
        edges = xyz[1:] - xyz[0]
        slope = np.linalg.solve(edges[:, :2], edges[:, 2])
        heights = (xy - xyz[0, :2]) @ slope + xyz[0, 2]
        if heights.min() >= -epsilon and heights.max() <= gap + epsilon:
            accepted.append((row, polygon, np.abs(xyz[:, 2]).max() <= epsilon))
    covered = shapely.union_all([part for _, part, _ in accepted])
    return covered, base.difference(covered), accepted


def _object_coverage(edits, rows, area):
    by_cover = {}
    exact = {}
    for row in rows:
        _, covered, covers, coincident = edits[row]
        for obj, amount in covers.items():
            by_cover[obj] = by_cover.get(obj, 0) + amount
        for obj in coincident:
            exact[obj] = exact.get(obj, 0) + 1
    cover = min(by_cover, key=lambda obj: (-by_cover[obj], obj))
    total = sum(edits[row][1] for row in rows)
    return LayerCoverage(total, min(1.0, total / area), cover, exact.get(cover, 0) == len(rows))


def split_layers(p, tris, objects, gap, *, inner_ok=True, outer_ok=True):
    """Cut covered faces while retaining every face of any object the cut would empty."""
    p = np.asarray(p, dtype=np.float64)
    objects = np.asarray(objects)
    gap = np.broadcast_to(gap, len(tris))
    area = face_normals(p, tris)[1]
    matches = list(layer_pairs(p, tris, objects, gap, inner_ok=inner_ok, outer_ok=outer_ok))
    pairs = np.concatenate(matches) if matches else np.empty((0, 2), dtype=int)
    edits = {}
    for row, indices in grouped_indices(pairs[:, 0]).items():
        by = np.sort(pairs[indices, 1])
        inner = p[tris[row]]
        covered, keep, parts = covered_pieces(inner, p[tris[by]], gap[row])
        removed = covered.area
        if removed < max(MIN_PIECE_AREA, MIN_COVERED_SHARE * area[row]):
            continue
        roundoff_area = COPLANAR_ULPS * np.finfo(float).eps * area[row]
        if keep.area <= roundoff_area:
            pieces = np.empty((0, 3, 3))
        else:
            triangles = shapely.get_parts(shapely.constrained_delaunay_triangles(keep))
            triangles = triangles[shapely.area(triangles) > roundoff_area]
            if not len(triangles) or (shapely.area(triangles) < MIN_PIECE_AREA).any():
                # Keep the parent if its exact boundary would force a sliver.
                continue
            triangles = shapely.orient_polygons(triangles)
            xy = shapely.get_coordinates(triangles).reshape(-1, 4, 2)[:, :3]
            pieces = xy @ _plane(inner)[:2] + inner[0]
        by_owner = grouped_indices(objects[by[[index for index, _, _ in parts]]])
        covers, exact = {}, set()
        for obj, slots in by_owner.items():
            covers[obj] = shapely.union_all([parts[slot][1] for slot in slots]).area
            exact_area = shapely.union_all([parts[slot][1] for slot in slots if parts[slot][2]]).area
            if exact_area >= area[row] * (1 - COPLANAR_ULPS * np.finfo(float).eps):
                exact.add(obj)
        edits[row] = (pieces, removed, covers, exact)

    kept_whole, coverage = {}, {}
    edited = np.array(sorted(edits), dtype=int)
    counts = np.bincount(objects)
    object_area = np.bincount(objects, weights=area)
    for obj, slots in grouped_indices(objects[edited]).items():
        rows = edited[slots]
        summary = _object_coverage(edits, rows, object_area[obj])
        if len(rows) == counts[obj] and all(not len(edits[row][0]) for row in rows):
            kept_whole[obj] = summary
            for row in rows:
                del edits[row]
        else:
            coverage[obj] = summary

    replaced = np.array(sorted(edits), dtype=int)
    parents = np.repeat(replaced, [len(edits[row][0]) for row in replaced])
    if len(parents):
        xyz = np.concatenate([edits[row][0] for row in replaced]).reshape(-1, 3)
        weights = hit_barycentrics(p, tris, np.repeat(parents, 3), xyz).reshape(-1, 3, 3)
    else:
        weights = np.empty((0, 3, 3))
    return LayerSplit(replaced, parents, weights, coverage, kept_whole)
