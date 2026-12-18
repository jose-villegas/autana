#!/usr/bin/env python3
"""Fit a baked mesh's vertex positions and colours to probe reference renders,
then seal the mesh and split edges at T-junctions.
A smooth mesh fits a colour per vertex, a flat one a colour per triangle.

    python launcher/tools/r3d/appearance_simplify.py --scene SCENE.scene.toml --start NAME.bundle \\
        --poses POSES.txt --reference DIR [--poses ... --reference ...] --out DIR [--per-shot] \\
        [--object NAME --surface-weight W --surface-margin E --seam-margin E]

--start is a baked smooth or flat rest mesh. The importer allocates its triangles
under shared shape error. Each --poses file (tools/anim/track_host.py) pairs with
the --reference directory reference_render.py wrote for it; --scene is the
scene they were rendered from, whose camera background shows where nothing
is drawn. All pairs train one mesh; with --per-shot each pair trains its
own. A mesh is written as NAME.bundle by the same writer as mesh_import.py,
under DIR, or DIR/shot<k>. The surface term and seal use the scene renderer's
alpha-masked source. --object names the renderer.

The optimiser needs PyTorch with CUDA and nvdiffrast; see the README.
"""

import argparse
import json
from contextlib import ExitStack, contextmanager
import os
import pathlib
import sys
import tempfile
import time
from typing import NamedTuple

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import lcol_asset, log, mesh_bundle  # noqa: E402
from r3d.lcol_asset import STORED_CHANNEL_MAX  # noqa: E402
from r3d.geometry import closest_point_on_triangles, corner_edges, open_edges, triangle_areas  # noqa: E402
from r3d.fit.copies import (FAILED, NO_BACK_ROW, CopyCut, CutPage, check_hidden_copies, cut_atlas, hidden_cards,  # noqa: E402
                            RejectedFit, hidden_copy_pixels, joined, matched, placed_copy_cuts, same_sides,
                            write_colours, write_hidden_report)
from r3d.fit import gbuffer, seal  # noqa: E402
from r3d.import_settings import load_scene, match_meshes, seal_camera, thinned_triangles  # noqa: E402
from r3d.lit_mesh import RGB_CHANNELS, finest_triangles, read_rest_mesh, turned  # noqa: E402
from r3d.cost_model import load as load_cost  # noqa: E402
from r3d.poses import camera_basis, read_poses  # noqa: E402

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "render"))

from colour_maths import lab  # noqa: E402

FAR = 1.0e5
# The fit refines a shape in place: no free point leaves its start by more than this many of its shortest start
# edges (shortest_edge), however rarely the colour views see it, so a corner cannot slide across its own face and
# widen the outline; a seam-held point follows its target (hold_seams).
MOVE_REACH = 1.0
SURFACE_QUERY_EVERY = 25
SURFACE_SAMPLES_PER_TRIANGLE = 6
SURFACE_REFERENCE_SAMPLES = 4_000_000
SURFACE_TANGENTIAL_WEIGHT = 0.05
# A start border point within this many capped local start edge scales of another part's triangle is held on it during the fit.
SEAM_MARGIN = 0.25
# Rays per swept start edge, spaced along the edge from its stationary end to its snapping point.
SEAM_SWEEP_SAMPLES = 16
# Capped local start edge scales trimmed from each sweep ray end. A 4% trim removes most endpoint hits
# on the locked starts while retaining a measured oblique crossing with less than 5% clearance.
SEAM_SWEEP_CLEARANCE = 0.04
# CIE76 distance from the clear colour past which a reference pixel is surface, so a fit showing nothing there
# shows a hole: well past the eye's just-noticeable difference, so dark surface near a dark clear is not counted.
HOLE_DE = 10.0
CUBLAS_WORKSPACE_ENV = "CUBLAS_WORKSPACE_CONFIG"
CUBLAS_WORKSPACE = ":4096:8"
RASTER_EPSILON = 1.0 / 16.0
# A normal shorter than this fraction of its scale has no direction, and is divided by the floor instead of its
# length, which bounds its gradient: a vertex normal's scale is the mesh's mean triangle cross product (twice its
# mean area), a pixel normal's is 1, an interpolation of unit normals.
NORMAL_FLOOR = 1.0e-3
# A triangle counts as stretched when its longest fitted edge exceeds this many times its longest start edge.
STRETCH_RATIO = 2.0
# A triangle counts as grown when its fitted area exceeds this many times its start area.
AREA_GROWTH_RATIO = 4.0
# A triangle counts as moved when its largest corner displacement exceeds this many mean start edges.
MOVED_EDGES = 1.0
# How many worst parts the log lists.
STRETCH_WORST = 5


@contextmanager
def deterministic_fit():
    """Keep CUDA reductions deterministic without changing subsequent in-process bakes."""
    try:
        import torch
    except ModuleNotFoundError as missing:
        if missing.name != "torch":
            raise
        # Argument validation also runs without the optional GPU dependencies.
        torch = None

    previous = None if torch is None else torch.are_deterministic_algorithms_enabled()
    warn_only = None if torch is None else torch.is_deterministic_algorithms_warn_only_enabled()
    fill_memory = None if torch is None else torch.utils.deterministic.fill_uninitialized_memory
    workspace = os.environ.get(CUBLAS_WORKSPACE_ENV)
    os.environ[CUBLAS_WORKSPACE_ENV] = CUBLAS_WORKSPACE
    try:
        if torch is not None:
            torch.use_deterministic_algorithms(True)
            torch.utils.deterministic.fill_uninitialized_memory = False
        yield
    finally:
        if torch is not None:
            torch.use_deterministic_algorithms(previous, warn_only=warn_only)
            torch.utils.deterministic.fill_uninitialized_memory = fill_memory
        if workspace is None:
            os.environ.pop(CUBLAS_WORKSPACE_ENV, None)
        else:
            os.environ[CUBLAS_WORKSPACE_ENV] = workspace


def edge_neighbours(tris):
    """Neighbours by vertex index; edges shared by 3+ triangles have no neighbour."""
    edges = np.stack([tris, np.roll(tris, -1, axis=1)], axis=-1).reshape(-1, 2)
    edges.sort(axis=1)
    order = np.lexsort((edges[:, 1], edges[:, 0]))
    boundaries = np.r_[0, np.flatnonzero(np.any(np.diff(edges[order], axis=0), axis=1)) + 1, len(edges)]
    pairs = boundaries[:-1][np.diff(boundaries) == 2]
    neighbours = np.full(len(edges), -1, dtype=np.int64)
    a, b = order[pairs], order[pairs + 1]
    neighbours[a], neighbours[b] = b // 3, a // 3
    return neighbours.reshape(-1, 3)


class FitMesh(NamedTuple):
    """What the fit moves and colours. points are the welded positions in
    model units; vertex_point maps each vertex to its position, so a colour
    seam cannot open into a crack when positions move. rgb (0..1) is one
    colour per vertex, or per triangle when the mesh is flat. hidden_cards carries
    the bundle's card matches excluded from camera references."""
    points: np.ndarray
    rgb: np.ndarray
    tris: np.ndarray
    double: np.ndarray
    scale: int
    vertex_point: np.ndarray
    flat: bool = False
    hidden_cards: tuple[dict, ...] = ()
    cut_pages: tuple[CutPage, ...] = ()


def start_mesh(path):
    """The FitMesh of a generated mesh: a smooth one welded back to one
    vertex per position and colour, a flat one to one per position."""
    entries, rows = mesh_bundle.decode(pathlib.Path(path).read_bytes())
    mesh = read_rest_mesh(entries, rows)
    q, rgb, tris, double, face = finest_triangles(mesh)
    flat = rgb is None
    points, vertex_point = np.unique(q, axis=0, return_inverse=True)
    return FitMesh(points / float(mesh.position_scale), (face if flat else rgb) / STORED_CHANNEL_MAX, tris, double, mesh.position_scale,
                   vertex_point.reshape(-1), flat, hidden_cards(entries, rows))


def point_edges(tris, vertex_point):
    """The unique undirected edges between welded positions."""
    edges = corner_edges(vertex_point[tris])
    edges = np.sort(edges[edges[:, 0] != edges[:, 1]], axis=1)
    return np.unique(edges, axis=0)


def start_parts(mesh) -> np.ndarray:
    """Connected-part labels for welded start points, including colour seams."""
    edges = point_edges(mesh.tris, mesh.vertex_point)
    graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])),
                       shape=(len(mesh.points), len(mesh.points)))
    _, labels = connected_components(graph, directed=False)
    return labels


class SeamHolds(NamedTuple):
    """Border points tied to another start part's triangle at fixed barycentrics, and those pinned at their start
    position: within tolerance of another part, but refused a tie so that no hold depends on another."""
    points: np.ndarray
    corners: np.ndarray
    barycentric: np.ndarray
    pinned: np.ndarray = np.zeros(0, dtype=np.int64)
    refused: int = 0

    def line(self):
        """The fit log's account of the border points within tolerance."""
        within = len(self.points) + len(self.pinned) + self.refused
        return (f"seam holds: {within} border points within tolerance, {len(self.points)} held, "
                f"{len(self.pinned)} pinned, {self.refused} refused by source")


def _crossing_seam_snaps(mesh, candidates, source, point_scale):
    """Flag candidates whose snap sweeps an incident start edge through the source."""
    from r3d.mesh_source import camera_filter
    from r3d.ray_query import RayQuery

    points = np.array([point for _, point, _, _ in candidates])
    corners = mesh.vertex_point[mesh.tris]
    targets = np.array([weight @ mesh.points[corners[row]] for _, _, row, weight in candidates])
    snaps = targets - mesh.points[points]
    travel = np.linalg.norm(snaps, axis=1)

    candidate_at = np.full(len(mesh.points), -1)
    candidate_at[points] = np.arange(len(points))
    edges = point_edges(mesh.tris, mesh.vertex_point)
    if point_scale is None:
        import torch

        start = torch.as_tensor(mesh.points, dtype=torch.float32)
        point_scale = vertex_scale(start, torch.as_tensor(edges)).numpy()[:, 0]
    a, b = np.concatenate((edges, edges[:, ::-1])).T
    candidate = candidate_at[a]
    clearance = SEAM_SWEEP_CLEARANCE * point_scale[a]
    active = (candidate >= 0) & (travel[candidate] > 2 * clearance)
    candidate, a, b, clearance = candidate[active], a[active], b[active], clearance[active]
    crosses = np.zeros(len(points), dtype=bool)
    if not len(candidate):
        return crosses

    query = RayQuery(source.p, source.tri_v, hit_filter=camera_filter(source))
    moving, fixed = mesh.points[a], mesh.points[b]
    lengths = travel[candidate]
    directions = snaps[candidate] / lengths[:, None]
    for sample in range(1, SEAM_SWEEP_SAMPLES + 1):
        fraction = sample / SEAM_SWEEP_SAMPLES
        reach = fraction * lengths - 2 * clearance
        cast = (reach > 0) & ~crosses[candidate]
        origins = fixed[cast] + fraction * (moving[cast] - fixed[cast]) + clearance[cast, None] * directions[cast]
        blocked = query.blocked(origins, directions[cast], reach[cast])
        crosses[candidate[cast][blocked]] = True
    return crosses


def seam_holds(mesh: FitMesh, tolerance: np.ndarray, source=None, *, point_scale=None, fixed=()) -> SeamHolds:
    """Hold each border point that starts within `tolerance` (a per-point distance) of
    another part's triangle on that triangle's closest point. Nearest contacts win,
    and a point already held, or a corner of a held point's target, is never used
    again, so no hold depends on another; a point refused that way is pinned at its
    start instead. A snap that sweeps a start edge through the source leaves
    the point free. Pass the fit's capped local start edge scales as `point_scale`
    to reuse them for sweep clearance."""
    from scipy.spatial import cKDTree

    corners = mesh.vertex_point[mesh.tris]
    border = np.unique(open_edges(corners)[0])
    candidates = []
    if len(corners):
        labels = start_parts(mesh)
        triangles = mesh.points[corners]
        centroids = triangles.mean(axis=1)
        triangle_radius = np.linalg.norm(triangles - centroids[:, None], axis=2).max(axis=1)
        radius = triangle_radius.max()
        tree = cKDTree(centroids)
        for point in np.setdiff1d(border, fixed) if len(fixed) else border:
            nearby = np.array(sorted(tree.query_ball_point(mesh.points[point], radius + tolerance[point])), dtype=np.int64)
            nearby = nearby[labels[corners[nearby, 0]] != labels[point]]
            nearby = nearby[np.linalg.norm(mesh.points[point] - centroids[nearby], axis=1)
                            <= triangle_radius[nearby] + tolerance[point]]
            if not len(nearby):
                continue
            a, b, c = triangles[nearby].transpose(1, 0, 2)
            barycentric, distance = closest_point_on_triangles(np.broadcast_to(mesh.points[point], a.shape), a, b, c)
            nearest = np.argmin(distance)
            if distance[nearest] <= tolerance[point]:
                ratio = distance[nearest] / tolerance[point] if tolerance[point] > 0 else 0.0
                candidates.append((ratio, int(point), int(nearby[nearest]), barycentric[nearest]))
    crosses = (_crossing_seam_snaps(mesh, candidates, source, point_scale) if source is not None and candidates
               else np.zeros(len(candidates), dtype=bool))
    safe = [candidate for candidate, crossing in zip(candidates, crosses) if not crossing]
    held, targets, weights, pinned = [], [], [], list(fixed)
    held_points, target_points = set(), set()
    for _ratio, point, triangle, barycentric in sorted(safe, key=lambda item: item[:2]):
        target = corners[triangle]
        if point in target_points or any(int(corner) in held_points for corner in target):
            pinned.append(point)
            continue
        held.append(point)
        targets.append(target)
        weights.append(barycentric)
        held_points.add(point)
        target_points.update(map(int, target))
    return SeamHolds(np.asarray(held, dtype=np.int64), np.asarray(targets, dtype=np.int64).reshape(-1, 3),
                     np.asarray(weights, dtype=float).reshape(-1, 3), np.asarray(sorted(pinned), dtype=np.int64),
                     int(crosses.sum()))


def hold_seams(points: "torch.Tensor", holds: SeamHolds, start: "torch.Tensor") -> "torch.Tensor":
    """Apply independent seam holds out of place, with gradients into target corners; pinned points take their
    `start` positions, so a held point whose target has a pinned corner follows it there."""
    import torch

    pinned = torch.as_tensor(holds.pinned, device=points.device)
    points = points.index_put((pinned,), start[pinned])
    held = torch.as_tensor(holds.points, device=points.device)
    corners = torch.as_tensor(holds.corners, device=points.device)
    barycentric = torch.as_tensor(holds.barycentric, dtype=points.dtype, device=points.device)
    return points.index_put((held,), (points[corners] * barycentric[..., None]).sum(dim=1))


def triangle_edges(points, tris, vertex_point):
    """Each triangle's edge lengths in corner order, shaped (n, 3)."""
    corners = vertex_point[tris]
    return np.stack([np.linalg.norm(points[corners[:, k]] - points[corners[:, (k + 1) % 3]], axis=1) for k in range(3)], axis=1)


def ratio_with_inf(value, start):
    """Ratios with infinity for positive values over zero and unity for zero over zero."""
    ratio = np.where(value > 0, np.inf, 1.0)
    return np.divide(value, start, out=ratio, where=start > 0)


def triangle_stretch(start_points, fitted_points, mesh) -> np.ndarray:
    """Each triangle's longest fitted edge relative to its longest start edge."""
    start_edge = triangle_edges(start_points, mesh.tris, mesh.vertex_point).max(axis=1)
    fitted_edge = triangle_edges(fitted_points, mesh.tris, mesh.vertex_point).max(axis=1)
    return ratio_with_inf(fitted_edge, start_edge)


def triangle_area_growth(start_points, fitted_points, mesh) -> np.ndarray:
    """Each triangle's fitted area relative to its start area."""
    corners = mesh.vertex_point[mesh.tris]
    return ratio_with_inf(triangle_areas(fitted_points, corners), triangle_areas(start_points, corners))


def triangle_moved(start_points, fitted_points, mesh) -> np.ndarray:
    """Each triangle's largest corner move relative to its mean start edge."""
    corners = mesh.vertex_point[mesh.tris]
    moved = np.linalg.norm(fitted_points[corners] - start_points[corners], axis=2).max(axis=1)
    mean_edge = triangle_edges(start_points, mesh.tris, mesh.vertex_point).mean(axis=1)
    return ratio_with_inf(moved, mean_edge)


def stretch_report(start, fitted) -> dict:
    """Edge stretch, area growth and displacement by start part, with small-part totals and worst parts."""
    labels = start_parts(start)
    parts = labels[start.vertex_point[start.tris[:, 0]]]
    flags = {
        "stretch": triangle_stretch(start.points, fitted.points, fitted) > STRETCH_RATIO,
        "area_growth": triangle_area_growth(start.points, fitted.points, fitted) > AREA_GROWTH_RATIO,
        "moved": triangle_moved(start.points, fitted.points, fitted) > MOVED_EDGES,
    }
    edges = point_edges(start.tris, start.vertex_point)
    length = np.linalg.norm(start.points[edges[:, 0]] - start.points[edges[:, 1]], axis=1)
    global_edge = length.mean()
    edge_parts = labels[edges[:, 0]]
    part_count = int(labels.max()) + 1
    edge_count = np.bincount(edge_parts, minlength=part_count)
    edge_total = np.bincount(edge_parts, weights=length, minlength=part_count)
    mean_edge = np.divide(edge_total, edge_count, out=np.zeros(part_count), where=edge_count > 0)
    count = np.bincount(parts, minlength=part_count)
    rows = [dict(part=int(part), triangles=int(count[part]), mean_start_edge=float(mean_edge[part]))
            for part in np.flatnonzero(count)]
    groups = {"small": mean_edge < global_edge, "rest": mean_edge >= global_edge}
    report = dict(parts=rows, worst={})
    for name, mask in groups.items():
        report[name] = dict(triangles=int(count[mask].sum()))
    for measure, flagged in flags.items():
        measured = np.bincount(parts, weights=flagged, minlength=part_count)
        for row in rows:
            row[measure] = float(100 * measured[row["part"]] / row["triangles"])
        for name, mask in groups.items():
            triangles = report[name]["triangles"]
            report[name][measure] = float(100 * measured[mask].sum() / triangles) if triangles else 0.0
        report["worst"][measure] = sorted(rows, key=lambda row: (-row[measure], -row["triangles"], row["part"]))[:STRETCH_WORST]
    return report


def projection(eye, forward, width, height, lens, near):
    """A 4x4 world-to-clip matrix whose pixel centres cast the same rays as
    reference_render.py's pinhole, clip y up."""
    right, up, forward = camera_basis(forward)
    short = min(width, height)
    horizontal, vertical = lens * width / short, lens * height / short
    a, b = (FAR + near) / (FAR - near), -2.0 * FAR * near / (FAR - near)
    rows = np.array([right / horizontal, up / vertical, forward * a, forward])
    offsets = -rows @ np.asarray(eye, dtype=float) + np.array([0.0, 0.0, b, 0.0])
    return np.concatenate([rows, offsets[:, None]], axis=1)


def pose_views(poses_path, scale):
    """Target-free views and scaled render size for counting shown pixels."""
    width, height, lens, near, poses = read_poses(poses_path)
    return [(projection(pose[:3], pose[3:], width, height, lens, near), None, None, pose[:3]) for pose in poses], (width * scale, height * scale)


def load_views(pairs, scale):
    """[(clip matrix, target sRGB image 0..1, target normals or None, eye)],
    images at render size, for every pose of every (poses file, reference
    directory) pair, and the render size. The normals are the reference's
    NNNN.normal.npy, when it wrote them."""
    from PIL import Image

    views = []
    size = None
    for poses_path, reference in pairs:
        width, height, lens, near, poses = read_poses(poses_path)
        images = sorted(pathlib.Path(reference).glob("*.png"))
        if len(images) != len(poses):
            raise ValueError(f"{reference} has {len(images)} images for {len(poses)} poses")
        size = (width * scale, height * scale)
        for pose, image in zip(poses, images):
            target = np.asarray(Image.open(image).convert("RGB"), dtype=np.float32) / STORED_CHANNEL_MAX
            target = target.repeat(scale, axis=0).repeat(scale, axis=1)
            normal_path = image.with_name(image.stem + ".normal.npy")
            normal = None
            if normal_path.exists():
                normal = np.load(normal_path).astype(np.float32).repeat(scale, axis=0).repeat(scale, axis=1)
            views.append((projection(pose[:3], pose[3:], width, height, lens, near), target, normal, pose[:3]))
    return views, size


def delta_e76(a, b):
    """Per-pixel CIE76 dE in torch; the floor and the epsilon keep the
    gradient finite at black and at zero."""
    import torch

    return ((lab(torch, a, 1e-6) - lab(torch, b, 1e-6)) ** 2).sum(dim=-1).add(1e-6).sqrt()


class NormalSigns(NamedTuple):
    """How each triangle's normal counts in its vertices' normals (normal_signs)."""
    sign: np.ndarray  # per triangle +1, -1 or 0
    pairs: int  # two-sided sheet pairs, each counted once
    unsettled: int  # kept pair members whose winding disagrees with a neighbour already settled


def normal_signs(tris, vertex_point):
    """Per triangle, how its normal counts in its vertices' normals. A two-sided
    sheet built from pairs of triangles on the same welded corners in opposite
    winding would sum to zero there: one member of each pair counts, turned so
    its winding agrees with its neighbours across edge_neighbours' shared edges,
    the one-sided triangles first (the consistent winding of a surface). A sheet
    with no one-sided neighbour takes its first pair's winding. A pair that
    cannot agree with every neighbour (a non-orientable sheet) keeps the first
    and counts as unsettled. Triangles with a repeated corner count 0."""
    from collections import deque

    welded = np.asarray(vertex_point)[np.asarray(tris)]
    key = turned(welded)
    whole = (key[:, 0] != key[:, 1]) & (key[:, 1] != key[:, 2]) & (key[:, 0] != key[:, 2])
    winding = key[:, 1] < key[:, 2]
    corner_sets, pair = np.unique(np.sort(welded, axis=1), axis=0, return_inverse=True)
    pair = pair.reshape(-1)
    both = np.zeros((len(corner_sets), 2), dtype=bool)
    both[pair[whole], winding[whole].astype(int)] = True
    sheet = whole & both[pair].all(axis=1)
    first = np.full(len(corner_sets), len(tris))
    np.minimum.at(first, pair[sheet], np.flatnonzero(sheet))
    kept = sheet & (first[pair] == np.arange(len(tris)))
    counted = np.flatnonzero((whole & ~sheet) | kept)
    local = welded[counted]
    neighbours = edge_neighbours(local)
    # Each edge's direction against its sorted corners, and which edge of the neighbour it is.
    start_corner, end_corner = local, np.roll(local, -1, axis=1)
    direction = np.where(start_corner < end_corner, 1, -1)
    lo, hi = np.minimum(start_corner, end_corner), np.maximum(start_corner, end_corner)
    other = neighbours.clip(min=0)
    same = (lo[other] == lo[:, :, None]) & (hi[other] == hi[:, :, None])
    across = np.where(neighbours >= 0, -direction * (direction[other] * same).sum(-1), 0)
    free = kept[counted]
    sign = np.where(free, 0, 1).astype(np.int64)
    unsettled = np.zeros(len(counted), dtype=bool)
    queue = deque(np.flatnonzero(~free).tolist())
    seeds = iter(np.flatnonzero(free).tolist())
    while True:
        while queue:
            face = queue.popleft()
            for k in range(3):
                neighbour = neighbours[face, k]
                if neighbour < 0 or not free[neighbour]:
                    continue
                agrees = sign[face] * across[face, k]
                if sign[neighbour] == 0:
                    sign[neighbour] = agrees
                    queue.append(neighbour)
                elif sign[neighbour] != agrees:
                    unsettled[neighbour] = True
        seed = next((face for face in seeds if sign[face] == 0), None)
        if seed is None:
            break
        sign[seed] = 1
        queue.append(seed)
    signs = np.zeros(len(tris), dtype=np.int64)
    signs[counted] = sign
    return NormalSigns(signs, int(kept.sum()), int(unsettled.sum()))


def normal_sums(points, tris, vertex_point, sign=None):
    """(per welded position its signed area-weighted face normal sum, the floor
    under which that sum has no direction: NORMAL_FLOOR of the mean triangle
    cross product), in torch, differentiable in `points`. `sign` is
    normal_signs' per triangle, all +1 when None."""
    import torch

    welded = vertex_point[tris]
    corners = points[welded]
    face = torch.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0], dim=1)
    if sign is not None:
        face = face * sign[:, None]
    around = torch.zeros_like(points).index_add_(0, welded.reshape(-1), face.repeat_interleave(3, dim=0))
    counted = face.norm(dim=1)
    count = len(tris) if sign is None else sign.abs().sum()
    return around, NORMAL_FLOOR * counted.detach().sum() / count


def vertex_normals(points, tris, vertex_point, sign=None):
    """Per vertex, the unit normal of normal_sums at its welded position; a sum
    under the floor is divided by the floor, so its gradient stays bounded."""
    import torch

    around, floor = normal_sums(points, tris, vertex_point, sign)
    return (around / torch.maximum(around.norm(dim=1, keepdim=True), floor))[vertex_point]


class Renderer:
    """Draws the mesh as the device does: Gouraud vertex colours, or with
    `flat` one colour per triangle, single-sided triangles culled when they
    face away, `clear` (0..1 RGB) where nothing is drawn. A flat mesh is drawn
    with three vertices of its own per triangle, so every edge between two
    colours is antialiased and moves its positions. Six-channel colours hold
    back colours beside the front ones: a pixel of a triangle seen from behind
    shows the back ones, as the device picks the side by winding."""

    def __init__(self, tris, double, vertex_point, size, device, clear=(0.0, 0.0, 0.0), flat=False, cut_pages=()):
        import nvdiffrast.torch as dr
        import torch

        if flat:
            vertex_point = np.asarray(vertex_point)[tris].reshape(-1)
            tris = np.arange(len(vertex_point)).reshape(-1, 3)
        self.neighbours = torch.as_tensor(edge_neighbours(np.asarray(tris)), device=device)
        self.flat = flat
        self.dr = dr
        self.context = dr.RasterizeCudaContext(device=device)
        self.tris = torch.as_tensor(tris, dtype=torch.int32, device=device)
        self.double = torch.as_tensor(np.asarray(double, dtype=bool), device=device)
        self.vertex_point = torch.as_tensor(vertex_point, dtype=torch.int64, device=device)
        self.size = size
        self.clear = torch.as_tensor(clear, dtype=torch.float32, device=device)
        self._normal_signs = None
        self.cut = None
        if cut_pages:
            atlas = cut_atlas(len(tris), cut_pages)
            self.cut = type(atlas)(*(torch.as_tensor(a, device=device) for a in atlas))
            self.cut = self.cut._replace(uv=self.cut.uv.float())
            self.cut_layers = 1 + sum(len(page.faces) for page in cut_pages)

    @property
    def normal_signs(self):
        """normal_signs of the drawn triangles, found on first use: topology alone, fixed for the renderer."""
        import torch

        if self._normal_signs is None:
            found = normal_signs(self.tris.cpu().numpy(), self.vertex_point.cpu().numpy())
            self._normal_signs = found._replace(sign=torch.as_tensor(found.sign, dtype=torch.float32,
                                                                     device=self.tris.device))
        return self._normal_signs

    def clip(self, points, clip_matrix):
        """Clip-space positions of every vertex, y up."""
        import torch

        positions = points[self.vertex_point]
        return torch.cat([positions, torch.ones_like(positions[:, :1])], dim=1) @ clip_matrix.T

    def facing(self, clip):
        """Which triangles the device would draw: double-sided, front-facing,
        or crossing the eye plane, where facing is not yet known."""
        import torch

        with torch.no_grad():
            return self.double | (self.winding(clip) > 0) | (clip[self.tris.long()][..., 3] <= 0).any(dim=1)

    def winding(self, clip):
        """Each triangle's winding on screen, positive where its corners turn counter-clockwise: the determinant
        of its corners' (x, y, w). With every w positive it is their product times the signed screen area; for a
        triangle crossing the eye plane it keeps the sign of the part in front, as the device's clipped polygon
        does."""
        import torch

        corners = clip[self.tris.long()][..., [0, 1, 3]]
        return torch.linalg.det(corners)

    @staticmethod
    def pixel_triangles(rast, keep):
        """The triangle each pixel of a raster() shows, -1 where none."""
        import torch

        local = rast[0, ..., 3].long() - 1
        return torch.cat([keep, keep.new_full((1,), -1)])[torch.where(local >= 0, local, len(keep))]

    def visible_ids(self, points, clip_matrix):
        """The triangle each pixel shows, -1 where none."""
        _clip, rast, keep = self.raster(points, clip_matrix)
        return self.pixel_triangles(rast, keep)


    def raster(self, points, clip_matrix, clip=None):
        """Detached visibility from the library; positions retain only torch gradients."""
        import torch

        clip = self.clip(points, clip_matrix) if clip is None else clip
        keep = torch.nonzero(self.facing(clip))[:, 0]
        width, height = self.size
        with torch.no_grad():
            positions, triangles = clip[None].detach().contiguous(), self.tris[keep].contiguous()
            if self.cut is None:
                rast, _ = self.dr.rasterize(self.context, positions, triangles, resolution=[height, width])
            else:
                rast = self.cut_raster(positions, triangles, keep, (height, width))
        return clip, rast, keep

    def cut_texels(self, rast, keep):
        """The wrapped level-zero texel, or the solid white fallback for ordinary faces."""
        import torch

        shown = self.pixel_triangles(rast, keep)
        rows = self.cut.face_rows[shown.clamp_min(0)]
        bary = rast[0, ..., :2]
        weights = torch.cat([bary, 1 - bary.sum(dim=-1, keepdim=True)], dim=-1)
        uv = (weights[..., None] * self.cut.uv[rows]).sum(dim=-2)
        side = self.cut.side[rows]
        x, y = torch.remainder(uv.floor().long(), side[..., None]).unbind(-1)
        return self.cut.offset[rows] + y * side + x

    def cut_raster(self, positions, triangles, keep, size):
        """Fill each pixel with its first hit that survives cut-page alpha testing."""
        import torch

        result = positions.new_zeros((1, *size, 4))
        pending = torch.ones(size, dtype=torch.bool, device=positions.device)
        with self.dr.DepthPeeler(self.context, positions, triangles, size) as peeler:
            for _ in range(self.cut_layers):
                layer, _ = peeler.rasterize_next_layer()
                cut = (layer[0, ..., 3] > 0) & ~self.cut.solid[self.cut_texels(layer, keep)]
                result = torch.where((pending & ~cut)[None, ..., None], layer, result)
                pending = pending & cut
                if not pending.any():
                    break
        return result

    def barycentrics(self, clip, rast, keep, locations=None):
        """Perspective weights via 2D homogeneous coordinates (Olano and Greer 1997)."""
        import torch

        from r3d.appearance_gather import gather

        height, width = rast.shape[1:3]
        local = rast[0, ..., 3].long() - 1
        compact = locations is not None
        locations = torch.nonzero(local >= 0) if locations is None else locations
        y, x = locations.unbind(-1)
        pixel = torch.stack([(2 * x + 1) / width - 1, (2 * y + 1) / height - 1], dim=-1)
        corners = gather(clip, self.tris[keep[local[y, x]]].long())
        relative = corners[..., :2] - pixel[..., None, :] * corners[..., 3:]
        following = relative.roll(-1, dims=-2)
        weights = relative[..., 0] * following[..., 1] - relative[..., 1] * following[..., 0]
        weights = weights.roll(-1, dims=-1)
        denominator = weights.sum(-1, keepdim=True)
        valid = denominator != 0
        weights = torch.where(valid, weights / torch.where(valid, denominator, 1), 0)
        # Subpixel coverage can include centres just outside the exact triangle.
        uv = weights[..., :2].clamp(0, 1)
        weights = torch.cat([uv, torch.where(valid, 1 - uv.sum(-1, keepdim=True), 0)], dim=-1)
        if compact:
            return weights
        return clip.new_zeros((height, width, 3)).index_put((y, x), weights)

    def interpolate(self, attributes, clip, rast, keep):
        """Interpolate covered pixels, leaving background zero."""
        import torch

        from r3d.appearance_gather import gather

        local = rast[0, ..., 3].long() - 1
        locations = torch.nonzero(local >= 0)
        y, x = locations.unbind(-1)
        indices = self.tris[keep[local[y, x]]].long()
        weights = self.barycentrics(clip, rast, keep, locations)
        values = (weights[..., None] * gather(attributes, indices)).sum(-2)
        pixels = attributes.new_zeros((local.numel(), attributes.shape[-1]))
        return pixels.index_copy(0, y * local.shape[1] + x, values).reshape(*local.shape, attributes.shape[-1])

    def antialias(self, image, clip, rast, keep):
        """Analytic visibility coverage, Laine et al. 2020 section 3.6."""
        import torch

        from r3d.appearance_gather import gather

        height, width = image.shape[:2]
        local = rast[0, ..., 3].long() - 1
        ids = torch.cat([keep, keep.new_full((1,), -1)])[torch.where(local >= 0, local, len(keep))]
        depth = rast[0, ..., 2]
        xy = (clip[:, :2] / torch.where(clip[:, 3:] != 0, clip[:, 3:], 1) + 1) * clip.new_tensor([width, height]) / 2
        with torch.no_grad():
            corners = xy[self.tris.long()]
            ab, ac = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
            area = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
            facing = torch.zeros(len(self.tris), dtype=torch.bool, device=clip.device)
            facing[keep] = True
            adjacent = self.neighbours.clamp_min(0)
            silhouette = (self.neighbours < 0) | ~facing[adjacent] | (area[:, None] * area[adjacent] <= 0)
        with torch.no_grad():
            horizontal = torch.nn.functional.pad(ids[:, :-1] != ids[:, 1:], (0, 1))
            vertical = torch.nn.functional.pad(ids[:-1] != ids[1:], (0, 0, 0, 1))
            axis, y, x = torch.nonzero(torch.stack([horizontal, vertical])).unbind(-1)
            other_y, other_x = y + axis, x + 1 - axis
            left, right = ids[y, x], ids[other_y, other_x]
            near = torch.where((left >= 0) & ((right < 0) | (depth[y, x] <= depth[other_y, other_x])), left, right)
            edges = self.tris[near].long()
        start = gather(xy, edges)
        finish = start.roll(-1, dims=1)
        direction = finish - start
        horizontal = (axis == 0)[:, None]
        along = torch.where(horizontal, direction[..., 0], direction[..., 1])
        denominator = torch.where(horizontal, direction[..., 1], direction[..., 0])
        centre_along = torch.where(axis == 0, x, y).to(clip.dtype) + 0.5
        centre_across = torch.where(axis == 0, y, x).to(clip.dtype) + 0.5
        start_along = torch.where(horizontal, start[..., 0], start[..., 1])
        start_across = torch.where(horizontal, start[..., 1], start[..., 0])
        safe = torch.where(denominator != 0, denominator, 1)
        fraction = (centre_across[:, None] - start_across) / safe
        crossing = start_along + fraction * along - centre_along[:, None]
        with torch.no_grad():
            valid = silhouette[near] & (denominator.abs() > along.abs())
            valid &= (fraction >= 0) & (fraction <= 1)
            valid &= (crossing >= -RASTER_EPSILON) & (crossing <= 1 + RASTER_EPSILON)
            selected = valid.to(torch.int64).argmax(-1)
            active = valid.any(-1)
            if self.cut is not None:
                active &= self.cut.face_rows[near] == 0
        selected = torch.arange(crossing.shape[1], device=selected.device) == selected[:, None]
        crossing = torch.where(selected, crossing, 0).sum(-1).clamp(0, 1)
        weight = torch.where(active, 0.5 - crossing, 0)
        pixels = image.reshape(-1, image.shape[-1])
        pair = gather(pixels, torch.stack([y * width + x, other_y * width + other_x], dim=-1))
        difference = pair[:, 1] - pair[:, 0]
        delta = torch.zeros_like(pixels)
        delta = delta.index_add(0, y * width + x, difference * weight.clamp_min(0)[:, None])
        delta = delta.index_add(0, other_y * width + other_x, difference * weight.clamp_max(0)[:, None])
        return image + delta.reshape_as(image) + clip.sum() * 0

    def normals(self, points, clip_matrix, eye, clip=None, raster=None, values=None):
        """World normals facing the eye and the covered mask, in image row order."""
        import torch

        clip, rast, keep = self.raster(points, clip_matrix, clip) if raster is None else raster
        if values is None:
            vertex = vertex_normals(points, self.tris.long(), self.vertex_point, self.normal_signs.sign)
            values = self.interpolate(torch.cat([vertex, points[self.vertex_point]], dim=1), clip, rast, keep)
        normal = torch.nn.functional.normalize(values[..., :3], dim=-1, eps=NORMAL_FLOOR)
        towards = torch.as_tensor(eye, dtype=normal.dtype, device=normal.device) - values[..., 3:]
        normal = torch.where((normal * towards).sum(-1, keepdim=True) < 0, -normal, normal)
        return normal.flip(0), (rast[0, ..., 3] > 0).flip(0)

    def front_pixels(self, clip, rast, keep):
        """Which pixels show the front of their triangle: its corners wind counter-clockwise on screen."""
        import torch

        with torch.no_grad():
            shown = self.pixel_triangles(rast, keep)
            return (self.winding(clip)[shown.clamp_min(0)] > 0) | (shown < 0)

    def __call__(self, points, colours, clip_matrix, clip=None, raster=None, values=None):
        import torch

        clip, rast, keep = self.raster(points, clip_matrix, clip) if raster is None else raster
        if values is None:
            attributes = colours.repeat_interleave(3, dim=0) if self.flat else colours
            values = self.interpolate(attributes, clip, rast, keep)
        colour = values
        if colour.shape[-1] > RGB_CHANNELS:
            colour = torch.where(self.front_pixels(clip, rast, keep)[..., None], colour[..., :RGB_CHANNELS],
                                 colour[..., RGB_CHANNELS:])
        if self.cut is not None:
            colour = (colour * self.cut.rgb[self.cut_texels(rast, keep)]).clamp(0, 1)
        colour = torch.where(rast[0, ..., 3:] > 0, colour, self.clear.expand_as(colour))
        return self.antialias(colour, clip, rast, keep).flip(0)


def uniform_laplacian(points, edges):
    """Each position minus the mean of its neighbours."""
    import torch

    total = torch.zeros_like(points)
    count = torch.zeros(len(points), 1, device=points.device)
    for a, b in ((0, 1), (1, 0)):
        total.index_add_(0, edges[:, a], points[edges[:, b]])
        count.index_add_(0, edges[:, a], torch.ones(len(edges), 1, device=points.device))
    return points - total / count.clamp_min(1.0)


def shortest_edge(start, edges):
    """Each point's shortest start edge; a point without edges takes the start's mean edge length."""
    import torch

    length = (start[edges[:, 0]] - start[edges[:, 1]]).norm(dim=1)
    shortest = torch.full((len(start),), torch.inf, dtype=start.dtype, device=start.device)
    for endpoint in (0, 1):
        shortest.scatter_reduce_(0, edges[:, endpoint], length, reduce="amin")
    return torch.where(torch.isfinite(shortest), shortest, length.mean())[:, None]


def vertex_scale(start, edges):
    """Each point's mean start edge length, capped at the start's mean edge length
    so large parts keep the global hold; points without edges take the global
    mean (the scale-dependent Laplacian of Desbrun, Meyer, Schröder and Barr,
    Implicit Fairing of Irregular Meshes, SIGGRAPH 1999)."""
    import torch

    length = (start[edges[:, 0]] - start[edges[:, 1]]).norm(dim=1)
    edge_length = float(length.mean())
    total = start.new_zeros(len(start))
    count = torch.zeros_like(total)
    for endpoint in (0, 1):
        total.index_add_(0, edges[:, endpoint], length)
        count.index_add_(0, edges[:, endpoint], torch.ones_like(length))
    local = total / count.clamp_min(1)
    return torch.where(count > 0, local.clamp_max(edge_length), edge_length)[:, None]


def predicted_ms(xp, cost, clip, tris, double, size, scale):
    """cost_model's milliseconds for one view, less the constant and the
    cluster terms, which moving vertices cannot change."""
    from r3d.cost_model import triangle_terms, variable_ms

    drawn, rows, pixels = triangle_terms(xp, clip, tris, double, size[0] // scale, size[1] // scale)
    return variable_ms(cost, drawn, rows, pixels)


def normal_pairs(render, points, view, clip, **samples):
    """(the mesh's normals, the reference's, the pixels both cover) in `view`."""
    matrix, _target, reference, eye = view
    normal, covered = render.normals(points, matrix, eye, clip, **samples)
    return normal, reference, covered & (reference.abs().sum(-1) > 0)


def normal_l1(render, points, view, clip, angles=True, **samples):
    """Mean L1 distance between the mesh's and the reference's normals over
    the pixels both cover. Optional angles in degrees need pixel compaction."""
    import torch

    normal, reference, both = normal_pairs(render, points, view, clip, **samples)
    distance = torch.where(both, (normal - reference).abs().sum(-1), 0).sum() / both.sum().clamp_min(1)
    if not angles:
        return distance, None
    cosine = (normal * reference).sum(-1)[both].clamp(-1.0, 1.0)
    return distance, torch.rad2deg(torch.acos(cosine.detach()))


def normal_error(mesh, views, size, device="cuda", angle_dir=None):
    """Mean angular error in degrees between the mesh's normals and the
    reference's, over the pixels both cover in every view. With `angle_dir`,
    each view's per-pixel angle is also written there as NNNN.angle.npy, NaN
    where the mesh or the reference shows nothing."""
    import torch

    render = Renderer(mesh.tris, mesh.double, mesh.vertex_point, size, device, flat=mesh.flat)
    points = torch.as_tensor(mesh.points, dtype=torch.float32, device=device)
    angles = []
    with torch.no_grad():
        for index, (matrix, target, reference, eye) in enumerate(views):
            view = (torch.as_tensor(matrix, dtype=torch.float32, device=device), None,
                    torch.as_tensor(reference, device=device), eye)
            angles.append(normal_l1(render, points, view, None)[1])
            if angle_dir is not None:
                normal, reference, both = normal_pairs(render, points, view, None)
                cosine = (normal * reference).sum(-1).clamp(-1.0, 1.0)
                degrees = torch.where(both, torch.rad2deg(torch.acos(cosine)), torch.full_like(cosine, float("nan")))
                pathlib.Path(angle_dir).mkdir(parents=True, exist_ok=True)
                np.save(pathlib.Path(angle_dir) / f"{index:04d}.angle.npy", degrees.cpu().numpy())
    return float(torch.cat(angles).mean())


def hole_pixels(mesh, views, size, clear, device="cuda"):
    """Pixels, over every view, where the mesh shows nothing but the reference is more than HOLE_DE from the
    clear colour: surface the mesh lost."""
    import torch

    render = Renderer(mesh.tris, mesh.double, mesh.vertex_point, size, device, clear, mesh.flat, cut_pages=mesh.cut_pages)
    points = torch.as_tensor(mesh.points, dtype=torch.float32, device=device)
    holes = 0
    with torch.no_grad():
        for matrix, target, *_rest in views:
            ids = render.visible_ids(points, torch.as_tensor(matrix, dtype=torch.float32, device=device)).flip(0)
            target = torch.as_tensor(target, device=device)
            surface = delta_e76(target, render.clear.expand_as(target)) > HOLE_DE
            holes += int(((ids < 0) & surface).sum())
    return holes


# The share of held-out pixels a fit may lose to holes beyond its start's.
CLOSURE_GROWTH = 0.0005


def delta_e_total(mesh, views, size, clear, device="cuda"):
    """(dE76 summed over every pixel of every view, pixels): the mesh as the fit's rasteriser draws it against the
    views' references."""
    import torch

    render = Renderer(mesh.tris, mesh.double, mesh.vertex_point, size, device, clear, mesh.flat, cut_pages=mesh.cut_pages)
    points = torch.as_tensor(mesh.points, dtype=torch.float32, device=device)
    colours = torch.as_tensor(mesh.rgb, dtype=torch.float32, device=device)
    total, pixels = 0.0, 0
    with torch.no_grad():
        for matrix, target, *_rest in views:
            matrix = torch.as_tensor(matrix, dtype=torch.float32, device=device)
            error = delta_e76(render(points, colours, matrix), torch.as_tensor(target, device=device))
            total, pixels = total + float(error.sum()), pixels + error.numel()
    return total, pixels


def held_out_line(mesh, held_out, clear):
    """The log line of the fitted mesh's mean dE76 over its held-out views, [(views, size)], as the fit's rasteriser
    draws them: not the host viewer's score."""
    totals = [delta_e_total(mesh, views, size, clear) for views, size in held_out]
    mean = sum(total for total, _ in totals) / sum(pixels for _, pixels in totals)
    return f"held-out dE76 (fit rasteriser): {mean:.3f} over {sum(len(views) for views, _ in held_out)} views"


def check_closure(start_holes, fitted_holes, pixels):
    """Check held-out hole growth against the start and return the log line."""
    line = f"hole pixels: start {start_holes / pixels:.2%}; fitted {fitted_holes / pixels:.2%} over {pixels} pixels"
    if (fitted_holes - start_holes) / pixels > CLOSURE_GROWTH:
        raise ValueError(f"closure: {line} (growth allowed {CLOSURE_GROWTH:.2%})")
    return line


def triangle_error(mesh, views, size, clear, device="cuda"):
    """Per triangle, the dE76 summed over the pixels it shows in every view."""
    import torch

    render = Renderer(mesh.tris, mesh.double, mesh.vertex_point, size, device, clear, mesh.flat, cut_pages=mesh.cut_pages)
    points = torch.as_tensor(mesh.points, dtype=torch.float32, device=device)
    colours = torch.as_tensor(mesh.rgb, dtype=torch.float32, device=device)
    total = torch.zeros(len(mesh.tris), device=device)
    with torch.no_grad():
        for matrix, target, *_rest in views:
            matrix = torch.as_tensor(matrix, dtype=torch.float32, device=device)
            error = delta_e76(render(points, colours, matrix), torch.as_tensor(target, device=device))
            ids = render.visible_ids(points, matrix).flip(0)
            shown = ids >= 0
            total.index_add_(0, ids[shown], error[shown])
    return total.cpu().numpy()


def refine(mesh, error, budget):
    """The mesh with the longest edge of its worst triangles split, both
    sides of the edge at once, until it holds about `budget` triangles: a
    fitted coarse mesh warm-starts a finer one where its error is. A flat
    mesh's halves keep their triangle's colour."""
    from r3d.tessellate import split_marked_edges

    points, rgb, tris, double, _scale, vertex_point, flat, _hidden, _cut = mesh
    positions = points[vertex_point]
    while len(tris) < budget:
        corners = vertex_point[tris]
        lengths = triangle_edges(points, tris, vertex_point)
        longest = lengths.argmax(axis=1)
        marked_points = set()
        for index in np.argsort(-error)[: max(1, (budget - len(tris)) // 2)]:
            a, b = corners[index, longest[index]], corners[index, (longest[index] + 1) % 3]
            marked_points.add((min(a, b), max(a, b)))
        marked = set()
        for t in tris:
            for k in range(3):
                a, b = t[k], t[(k + 1) % 3]
                pa, pb = vertex_point[a], vertex_point[b]
                if (min(pa, pb), max(pa, pb)) in marked_points:
                    marked.add((min(a, b), max(a, b)))
        positions, tris, midpoint, parent = split_marked_edges(positions, tris, marked)
        if flat:
            colours = rgb[parent]
        else:
            colours = np.concatenate([rgb, np.zeros((len(positions) - len(rgb), rgb.shape[1]))])
            for (a, b), m in midpoint.items():
                colours[m] = (rgb[a] + rgb[b]) / 2
        rgb, double, error = colours, np.asarray(double)[parent], error[parent] / 2
        points, vertex_point = np.unique(positions, axis=0, return_inverse=True)
        vertex_point = vertex_point.reshape(-1)
    return mesh._replace(points=points, rgb=rgb, tris=tris, double=double, vertex_point=vertex_point)


def surface_loss(samples, centres, normals, scale, margin):
    """From the fit to the source: a point-to-plane band of half-width `margin`
    and a small pull, normalised by scalar or per-sample start geometry scales."""
    offset = (samples - centres) / scale
    envelope = ((offset * normals).sum(-1).abs() - margin).clamp_min(0).square()
    return (envelope + SURFACE_TANGENTIAL_WEIGHT * offset.square().sum(-1)).mean()


@deterministic_fit()
def optimise(mesh, views, size, steps, batch, lr_position, lr_colour, laplacian, seed=1, device="cuda", report=100,
             clear=(0.0, 0.0, 0.0), cost=None, cost_weight=0.0, scale=1, normal_weight=0.0, surface_weight=0.0,
             surface_margin=0.0, source=None, seam_margin=SEAM_MARGIN, copies=None, carved=None, front_weight=0.0,
             depth_weight=0.0, geometry_views=None, source_exclude=None, pinned=()):
    """Return fitted rest positions and colours, colour error history, and trained copy colours or None.
    Position steps use bounding diagonals and each vertex's capped local start scale.
    Laplacian drift and the source envelope use capped local start edge scales,
    averaged per triangle for the envelope; normals and predicted cost add their
    weighted penalties.
    Both learning rates decay tenfold over the run.
    Seam holds pin border points that start near another part to its moving
    triangles by default; `seam_margin=0` skips those contacts. Rim pins always keep their start positions.
    Each step draws one cut from `copies`. Geometry stays fixed, and the cut maps displayed colours to
    the shared parameters. Each cut also draws the curves with their baked colours.
    `source_exclude` flags source triangles absent from the surface envelope.
    The front and depth terms (fit/gbuffer.py) need the source and `carved`, one flag per source triangle drawn
    as a copy. `geometry_views` supplies independent probe buffers for these two terms alone."""
    import torch

    from r3d.appearance_gather import gather

    cuts = () if copies is None else copies.cuts
    if copies is not None and copies.occluders is not None:
        cuts = (tuple(cut._replace(mesh=joined(cut.mesh, copies.occluders)) for cut in cuts)
                if cuts else (CopyCut(copies.occluders),))
    if cuts:
        widest = max((cut.mesh for cut in cuts), key=lambda cut: cut.rgb.shape[1])
        mesh, _ = matched(mesh, widest)
    points0, rgb0, tris, double, _scale, vertex_point, flat, _hidden, _cut = mesh
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    diagonal = float(np.linalg.norm(points0.max(axis=0) - points0.min(axis=0)))
    renderers = {}
    drawn = [joined(mesh, cut.mesh) for cut in cuts] or [mesh]

    def renderer_for(cut, size):
        key = (cut, size)
        if key not in renderers:
            joined_mesh = drawn[cut]
            renderers[key] = Renderer(joined_mesh.tris, joined_mesh.double, joined_mesh.vertex_point,
                                      size, device, clear, flat, cut_pages=joined_mesh.cut_pages)
        return renderers[key]

    edges = torch.as_tensor(point_edges(tris, vertex_point), device=device)
    start = torch.as_tensor(points0, dtype=torch.float32, device=device)
    delta = torch.zeros_like(start).requires_grad_(True)
    colours = torch.as_tensor(rgb0, dtype=torch.float32, device=device).requires_grad_(True)
    rest = uniform_laplacian(start, edges)
    point_scale = vertex_scale(start, edges)
    holds = None
    if seam_margin > 0:
        local_scale = point_scale.detach().cpu().numpy()[:, 0]
        holds = seam_holds(mesh, seam_margin * local_scale, source, point_scale=local_scale, fixed=pinned)
        log(holds.line())
    elif len(pinned):
        holds = SeamHolds(np.empty(0, dtype=np.int64), np.empty((0, 3), dtype=np.int64),
                          np.empty((0, 3)), np.asarray(pinned))
    step_scale = point_scale / point_scale.max()
    reach = MOVE_REACH * shortest_edge(start, edges) / step_scale

    def held_positions():
        points = start + step_scale * delta
        return hold_seams(points, holds, start) if holds is not None else points

    fixed = [(torch.as_tensor(cut.mesh.points, dtype=torch.float32, device=device),
              torch.as_tensor(joined_mesh.rgb[len(rgb0):], dtype=torch.float32, device=device))
             for cut, joined_mesh in zip(cuts, drawn)] or [(None, None)]

    trained = None
    colour_params = [colours]
    if copies is not None and copies.rgb is not None:
        trained = torch.tensor(copies.rgb, dtype=torch.float32, device=device, requires_grad=True)
        colour_params.append(trained)
        cut_rows = [(torch.as_tensor(cut.front, device=device), torch.as_tensor(cut.back, device=device))
                    for cut in cuts]

    def with_copies(points, colours, cut):
        """Draw front colours for unstored backs, following same_sides."""
        copy_points, fixed_rgb = fixed[cut]
        if copy_points is None:
            return points, colours
        drawn_rgb = fixed_rgb
        if trained is not None:
            front_rows, back_rows = cut_rows[cut]
            front = gather(trained[:, :RGB_CHANNELS].contiguous(), front_rows)
            rgb = front
            if fixed_rgb.shape[1] > RGB_CHANNELS:
                back = front
                if trained.shape[1] > RGB_CHANNELS:
                    stored = gather(trained[:, RGB_CHANNELS:].contiguous(), back_rows.clamp_min(0))
                    back = torch.where(back_rows[:, None] == NO_BACK_ROW, front, stored)
                rgb = torch.cat([front, back], dim=1)
            drawn_rgb = torch.cat([rgb, fixed_rgb[len(front_rows):]])
        return torch.cat([points, copy_points]), torch.cat([colours, drawn_rgb])

    matrices = [torch.as_tensor(view[0], dtype=torch.float32, device=device) for view in views]
    targets = [torch.as_tensor(view[1], device=device) for view in views]
    sizes = [target.shape[1::-1] for target in targets]
    normals = [None if len(view) < 3 or view[2] is None else torch.as_tensor(view[2], device=device) for view in views]
    buffers = None
    if front_weight or depth_weight:
        if source is None or carved is None:
            raise ValueError("front and depth terms need the source and its carved triangles")
        buffers = gbuffer.reference_buffers(source, carved, matrices, sizes, device)
    geometry_rng = None
    if geometry_views is not None and geometry_views.matrices and (front_weight or depth_weight):
        from r3d.fit.geometry_views import BATCH_SEED_OFFSET

        geometry_rng = np.random.default_rng(seed + BATCH_SEED_OFFSET)
    front_buffers = buffers
    front_geometry = geometry_views.buffers if geometry_rng is not None else None
    if front_weight and copies is not None and copies.cards is not None:
        front_buffers = gbuffer.with_openings(buffers, copies.cards, matrices, sizes, device)
        if geometry_rng is not None:
            sizes_geo = [geometry_views.size] * len(geometry_views.matrices)
            front_geometry = gbuffer.with_openings(front_geometry, copies.cards, geometry_views.matrices,
                                                    sizes_geo, device)
    if normal_weight and any(normal is None for normal in normals):
        raise ValueError("a normal term needs the reference's normal buffers: reference_render.py --normals")
    if surface_weight:
        from scipy.spatial import cKDTree
        from r3d.surface_samples import area_samples, uniform_barycentric

        if source is None:
            raise ValueError("a surface term needs the alpha-masked source")
        surface_rng = np.random.default_rng(seed)
        reference_triangles = np.arange(len(source.tri_v)) if source_exclude is None else np.flatnonzero(~source_exclude)
        reference, face_normals = area_samples(source, reference_triangles, SURFACE_REFERENCE_SAMPLES, surface_rng)
        tree = cKDTree(reference)
        reference = torch.as_tensor(reference, dtype=start.dtype, device=device)
        face_normals = torch.as_tensor(face_normals, dtype=start.dtype, device=device)
        corners = torch.as_tensor(vertex_point[tris], device=device)
        sample_scale = point_scale[:, 0][corners].mean(1).repeat_interleave(SURFACE_SAMPLES_PER_TRIANGLE)[:, None]
        barycentric = torch.as_tensor(uniform_barycentric(surface_rng, (len(tris), SURFACE_SAMPLES_PER_TRIANGLE)),
                                      dtype=start.dtype, device=device)
    def normals_floored():
        """Drawn positions whose vertex normal sits under the floor: no direction, so the term ignores them."""
        render = renderer_for(0, sizes[0])
        with torch.no_grad():
            around, floor = normal_sums(with_copies(held_positions(), colours, 0)[0], render.tris.long(),
                                        render.vertex_point, render.normal_signs.sign)
            drawn = torch.zeros(len(around), dtype=torch.bool, device=device)
            drawn[render.vertex_point[render.tris.long()].reshape(-1)] = True
            return int(((around.norm(dim=1) < floor) & drawn).sum())

    if normal_weight:
        signs = renderer_for(0, sizes[0]).normal_signs
        log(f"normals: {signs.pairs} two-sided pairs counted once, {signs.unsettled} unsettled, "
            f"{normals_floored()} positions under the floor")
    adam = torch.optim.Adam([{"params": [delta], "lr": lr_position * diagonal}, {"params": colour_params, "lr": lr_colour}])
    schedule = torch.optim.lr_scheduler.LambdaLR(adam, lambda step: 0.1 ** (step / max(steps, 1)))
    history = torch.empty(steps, device=device)
    finite = torch.ones((), dtype=torch.bool, device=device)
    started = time.time()
    for step in range(steps):
        chosen = rng.choice(len(views), size=min(batch, len(views)), replace=False)
        adam.zero_grad()
        points = held_positions()
        cut = step % len(drawn)
        draw, draw_colours = with_copies(points, colours, cut)
        error, predicted, colour_error, surface, front, depth = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        channels = draw_colours.shape[1]
        if normal_weight:
            render = renderer_for(cut, sizes[chosen[0]])
            vertex = vertex_normals(draw, render.tris.long(), render.vertex_point, render.normal_signs.sign)
            attributes = draw_colours.repeat_interleave(3, dim=0) if flat else draw_colours
            attributes = torch.cat([attributes, vertex, draw[render.vertex_point]], dim=1)
        for i in chosen:
            render = renderer_for(cut, sizes[i])
            clip = render.clip(draw, matrices[i])
            samples = {}
            if normal_weight:
                raster = render.raster(draw, matrices[i], clip)
                values = render.interpolate(attributes, *raster)
                samples = dict(raster=raster, values=values[..., :channels])
            if buffers is not None:
                if "raster" not in samples:
                    samples["raster"] = render.raster(draw, matrices[i], clip)
                fitted, shown = gbuffer.distance(render, draw, matrices[i], samples["raster"])
                rest_shown = (shown >= 0) & (shown < len(tris))
                front = front + gbuffer.front_loss(fitted, rest_shown, front_buffers.depth[i],
                                                  front_buffers.copy[i]) / len(chosen)
                depth = depth + gbuffer.depth_loss(fitted, rest_shown, buffers.depth[i], buffers.copy[i]) / len(chosen)
            colour = delta_e76(render(draw, draw_colours, matrices[i], clip, **samples), targets[i]).mean() / len(chosen)
            colour_error = colour_error + colour
            error = error + colour
            if cost is not None:
                predicted = predicted + predicted_ms(torch, cost, clip, render.tris.long(), render.double, render.size,
                                                     scale) / len(chosen)
            if normal_weight:
                distance, _angles = normal_l1(render, draw, (matrices[i], None, normals[i], views[i][3]), clip,
                                              angles=False, raster=raster, values=values[..., channels:])
                error = error + normal_weight * distance / len(chosen)
        if geometry_rng is not None:
            count = len(geometry_views.matrices)
            geometry_chosen = geometry_rng.choice(count, size=min(batch, count), replace=False)
            render = renderer_for(cut, geometry_views.size)
            for i in geometry_chosen:
                fitted, shown = gbuffer.distance(render, draw, geometry_views.matrices[i])
                rest_shown = (shown >= 0) & (shown < len(tris))
                held = geometry_views.buffers
                front = front + gbuffer.front_loss(fitted, rest_shown, front_geometry.depth[i],
                                                  front_geometry.copy[i]) / len(geometry_chosen)
                depth = depth + gbuffer.depth_loss(fitted, rest_shown, held.depth[i], held.copy[i]) / len(geometry_chosen)
        drift = ((uniform_laplacian(points, edges) - rest) / point_scale).pow(2).sum(dim=1).mean()
        if surface_weight:
            samples = (gather(points, corners)[:, None, :, :] * barycentric[..., None]).sum(-2).reshape(-1, 3)
            if step % SURFACE_QUERY_EVERY == 0:
                nearest = torch.as_tensor(tree.query(samples.detach().cpu().numpy())[1], device=device)
            surface = surface_weight * surface_loss(samples, reference[nearest], face_normals[nearest],
                                                     sample_scale, surface_margin)
        loss = error + laplacian * drift + cost_weight * predicted + surface + front_weight * front + depth_weight * depth
        loss.backward()
        adam.step()
        schedule.step()
        with torch.no_grad():
            for param in colour_params:
                param.clamp_(0.0, 1.0)
            # A point moves step_scale * delta, so a cap of MOVE_REACH shortest edges bounds its row of delta.
            length = delta.norm(dim=1, keepdim=True)
            delta.mul_(torch.where(length > reach, reach / length.clamp_min(torch.finfo(length.dtype).tiny), 1.0))
        history[step] = colour_error.detach()
        finite &= torch.isfinite(loss.detach())
        if (report and step % report == 0) or step == steps - 1:
            parameters_finite = torch.stack([torch.isfinite(param).all() for param in [delta, *colour_params]]).all()
            if not (finite & parameters_finite).item():
                raise ValueError("fit requires finite loss and parameters")
        if report and (step % report == 0 or step == steps - 1):
            log(f"step {step}: mean dE76 {float(history[step]):.3f}, predicted {float(predicted):.2f} ms, drift {float(drift):.3e}, "
                f"surface {float(surface):.6f}, front {float(front):.3e}, depth {float(depth):.3e}, "
                f"{time.time() - started:.1f} s")
    if normal_weight:
        log(f"normals: {normals_floored()} positions under the floor after the fit")
    points = held_positions().detach().cpu().numpy().astype(np.float64)
    rgb = colours.detach().cpu().numpy().astype(np.float64)
    copy_rgb = None if trained is None else trained.detach().cpu().numpy().astype(np.float64)
    if copy_rgb is not None and copy_rgb.shape[1] > RGB_CHANNELS:
        front_only = ~copies.has_back
        copy_rgb[front_only, RGB_CHANNELS:] = copy_rgb[front_only, :RGB_CHANNELS]
    return points, rgb, history.cpu().tolist(), copy_rgb


def write_mesh(out_dir, name, mesh):
    """The fitted mesh as <name>.bundle and <name>.obj, a flat one's OBJ with
    three vertices of each triangle's colour; returns the baked mesh's
    triangle count."""
    from r3d.lit_mesh import write_lit_mesh

    positions = mesh.points[mesh.vertex_point]
    rgb = mesh.rgb
    colours = np.clip(np.rint(rgb * STORED_CHANNEL_MAX), 0, STORED_CHANNEL_MAX)
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tris = mesh.tris
    if mesh.flat:
        baked = write_lit_mesh(out_dir, name, positions, None, tris, mesh.double, position_scale=mesh.scale,
                               face_rgb=colours)
        positions, rgb, tris = positions[tris].reshape(-1, 3), rgb.repeat(3, axis=0), np.arange(3 * len(tris)).reshape(-1, 3)
    else:
        baked = write_lit_mesh(out_dir, name, positions, colours, tris, mesh.double, position_scale=mesh.scale)
    with open(out_dir / f"{name}.obj", "w", newline="\n") as obj:
        for p, c in zip(positions, rgb):
            obj.write("v %.4f %.4f %.4f %.4f %.4f %.4f\n" % (*p, *c[:RGB_CHANNELS]))
        for t in tris:
            obj.write("f %d %d %d\n" % tuple(t + 1))
    return len(baked.tris)


@deterministic_fit()
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scene", required=True, help="the scene file the references were rendered from")
    parser.add_argument("--start", required=True, help="a smooth or flat NAME.bundle to start from")
    parser.add_argument("--poses", action="append", required=True, help="a track_host.py poses file")
    parser.add_argument("--reference", action="append", required=True, help="reference_render.py output for the poses")
    parser.add_argument("--out", required=True)
    parser.add_argument("--per-shot", action="store_true", help="one mesh per --poses file")
    parser.add_argument("--scale", type=int, default=2, help="render pixels per reference pixel")
    parser.add_argument("--steps", type=int, default=1500)
    parser.add_argument("--batch", type=int, default=4)
    parser.add_argument("--lr-position", type=float, default=2e-4, help="per step, in bounding diagonals")
    parser.add_argument("--lr-colour", type=float, default=0.01)
    parser.add_argument("--laplacian", type=float, default=10.0)
    parser.add_argument("--held-out-poses", action="append", default=[],
                        help="held-out poses: the fit logs its dE76 over them, and with --closure gates hole growth")
    parser.add_argument("--held-out-reference", action="append", default=[], help="references for --held-out-poses")
    parser.add_argument("--closure", action="store_true", help="fail when the fit loses held-out surface (check_closure)")
    parser.add_argument("--cost-model", help="a cost_model.py weights file, such as board_cost_weights.txt")
    parser.add_argument("--cost-weight", type=float, default=0.0, help="dE76 per predicted millisecond")
    parser.add_argument("--object", help="the scene object whose source the fit and seal use (default: first mesh renderer)")
    parser.add_argument("--surface-weight", type=float, default=0.0, help="weight of the source-surface envelope")
    parser.add_argument("--surface-margin", type=float, default=0.0, help="source envelope margin in local start edge scales")
    parser.add_argument("--seam-margin", type=float, default=SEAM_MARGIN, help="seam hold margin in local start edge scales (0 skips seam contacts)")
    parser.add_argument("--exclude-source-triangles", type=json.loads, default=(),
                        help="source triangle IDs replaced by shapes and excluded from the fit surface envelope")
    parser.add_argument("--hidden-cards", type=json.loads,
                        help="JSON card matches from the full bundle; defaults to the start's cards")
    parser.add_argument("--copies", help="a carved start bundle: fit its copies' colours alongside the rest")
    parser.add_argument("--copy-poses", help="with --copies, the poses the copy-coverage gate checks the fit over")
    parser.add_argument("--front-weight", type=float, default=0.0,
                        help="with --copies, weight of the term pushing the rest behind the copies the source shows")
    parser.add_argument("--depth-weight", type=float, default=0.0,
                        help="with --copies, weight of the term holding the rest to the source's depth")
    parser.add_argument("--normal-weight", type=float, default=0.0, help="weight of the L1 normal term")
    parser.add_argument("--refine-to", type=int, help="first split the start's worst triangles up to this many")
    parser.add_argument("--score", action="store_true", help="fit nothing: print the start's mean normal error on the poses")
    parser.add_argument("--angle-dir", help="with --score, also write each pose's per-pixel normal angle there, for render_compare.py --angle-sheet")
    args = parser.parse_args(argv)
    if len(args.poses) != len(args.reference):
        parser.error("give one --reference per --poses")
    if len(args.held_out_poses) != len(args.held_out_reference):
        parser.error("give one --held-out-reference per --held-out-poses")
    held_pairs = list(zip(args.held_out_poses, args.held_out_reference))
    if any(not np.isfinite(value) or value < 0 for value in (args.surface_weight, args.surface_margin, args.seam_margin)):
        parser.error("surface weight, surface margin and seam margin must be finite and nonnegative")
    if args.surface_weight and not args.score and not args.object:
        parser.error("a surface term needs --object, the scene object whose source anchors the fit")
    if bool(args.copies) != bool(args.copy_poses) or (args.copies and not args.object):
        parser.error("--copies needs --copy-poses and --object, the scene object whose source shows the copies")
    if any(not np.isfinite(value) or value < 0 for value in (args.front_weight, args.depth_weight)):
        parser.error("front and depth weights must be finite and nonnegative")
    if (args.front_weight or args.depth_weight) and not args.copies:
        parser.error("front and depth terms need --copies, whose source shows where the copies are")
    scene = load_scene(args.scene)
    if scene.camera is None:
        parser.error("--scene needs a camera")
    background = scene.camera.components["camera"].background
    clear = tuple(((background >> shift) & STORED_CHANNEL_MAX) / STORED_CHANNEL_MAX for shift in (16, 8, 0))
    start = pathlib.Path(args.start)
    if start.suffix != ".bundle":
        parser.error("--start must be a NAME.bundle")
    name = start.stem
    mesh = start_mesh(start)
    log(f"start: {len(mesh.tris)} {'flat' if mesh.flat else 'smooth'} triangles, {len(mesh.points)} positions")
    placed = None if args.copies is None else placed_copy_cuts(args.copies, mesh.flat)
    copies = None if placed is None or placed.fine is None else placed.fine.mesh
    mesh, copies = matched(mesh, copies)
    if copies is not None:
        log(f"copies: {len(copies.tris)} triangles drawn with the start")
    if not args.score:
        from r3d.reference_render import source_for

        hidden = mesh.hidden_cards if args.hidden_cards is None else args.hidden_cards
        source, job = source_for(scene, args.object, lit=False, hide_cards=True, hidden_cards=hidden)
    pairs = list(zip(args.poses, args.reference))
    shots = [[pair] for pair in pairs] if args.per_shot else [pairs]
    locked_ticks = None
    if placed is not None and placed.openings:
        from r3d.cards.openings.rims import rim_ticks

        locked_ticks = rim_ticks(placed.openings, mesh.scale, fit=True)
    for index, shot in enumerate(shots):
        views, size = load_views(shot, args.scale)
        out = pathlib.Path(args.out) / (f"shot{index}" if args.per_shot else "")
        log(f"{out}: {len(views)} views at {size[0]}x{size[1]}")
        if args.score:
            print(f"normal error: {normal_error(mesh, views, size, angle_dir=args.angle_dir):.3f} degrees")
            continue
        fitted = mesh
        if args.refine_to is not None:
            fitted = refine(mesh, triangle_error(mesh, views, size, clear), args.refine_to)
            log(f"refined {len(mesh.tris)} -> {len(fitted.tris)} triangles")
        source_exclude = None
        if source is not None and job is not None and job.settings.curves:
            from r3d.curves.thin_parts import thin_triangles

            source_exclude = thin_triangles(source.p, source.tri_v, job.renderer.variant.triangles,
                                            thinned_triangles(job.settings.thin, source.tri_m, source.names))
        if args.exclude_source_triangles:
            indices = np.asarray(args.exclude_source_triangles)
            if (indices.ndim != 1 or indices.dtype.kind not in "iu" or np.any(indices < 0)
                    or np.any(indices >= len(source.tri_v))):
                raise ValueError("excluded source triangle IDs are outside the source")
            if source_exclude is None:
                source_exclude = np.zeros(len(source.tri_v), dtype=bool)
            source_exclude[indices] = True
        occluders = None if placed is None else placed.occluders
        carved = None
        if copies is not None or occluders is not None:
            carved = np.zeros(len(source.object_names), dtype=bool)
            carved[list(match_meshes(source.tri_o, source.tri_m, source.object_names, source.names,
                                     job.settings.meshes))] = True
            carved = carved[source.tri_o]
            if source_exclude is not None:
                carved |= source_exclude
        geometry = {}
        if carved is not None and job.settings.fit.probes is not None:
            from r3d.fit.geometry_views import select

            camera = scene.camera.components["camera"]
            geometry["geometry_views"] = select(source, carved, scene.region, camera.near_z,
                                                 job.settings.fit.probes.spacing)
        pinned = ()
        if locked_ticks is not None:
            from r3d.cards.openings.rims import rim_locks

            pinned = np.flatnonzero(rim_locks(np.rint(fitted.points * fitted.scale), locked_ticks))
        fit_start = fitted
        cost = None if args.cost_model is None else load_cost(args.cost_model)[0]
        points, rgb, history, trained = optimise(fitted, views, size, args.steps, args.batch, args.lr_position, args.lr_colour,
                                        args.laplacian, clear=clear, cost=cost, cost_weight=args.cost_weight,
                                        scale=args.scale, normal_weight=args.normal_weight, source=source,
                                        surface_weight=args.surface_weight, surface_margin=args.surface_margin,
                                        seam_margin=args.seam_margin, copies=placed, carved=carved,
                                        front_weight=args.front_weight, depth_weight=args.depth_weight,
                                        source_exclude=source_exclude, pinned=pinned, **geometry)
        fitted = fitted._replace(points=points, rgb=rgb)
        fitted_copies = copies
        if trained is not None:
            # copies.py rejects sources whose encoding disagrees with flat.
            encoding = placed.sources[0].encoding
            packed = lcol_asset.pack_rows(encoding, trained.reshape(-1, RGB_CHANNELS) * STORED_CHANNEL_MAX)
            trained = lcol_asset.unpack_rows(encoding, packed).reshape(trained.shape)
            visible = trained[placed.fine.front] / STORED_CHANNEL_MAX
            visible, frozen = same_sides(visible, copies.rgb[len(visible):])
            fitted_copies = copies._replace(rgb=np.concatenate([visible, frozen]))
            change = float(np.abs(trained - placed.rgb * STORED_CHANNEL_MAX).mean())
            set_count = sum(len(source.spans) for source in placed.sources)
            log(f"copy colours trained: {set_count} (mesh, set) pairs, "
                f"mean absolute change {change:.2f} in 0-{STORED_CHANNEL_MAX} RGB units")
        held_out = [load_views([pair], args.scale) for pair in held_pairs]
        probes = seal.start_probes(fit_start, copies, seal_camera(scene), source)
        try:
            split, splits = seal.seal_fit(fit_start, fitted, copies, probes)
        except ValueError as error:
            # A split limit can reject the mesh before a sealed candidate exists.
            split, seal_error = fitted, error
        else:
            seal_error = None
        with ExitStack() as staging:
            bundle_dir = out
            if held_out or carved is not None or seal_error:
                # A failed gate must leave any previously accepted output in place.
                out.mkdir(parents=True, exist_ok=True)
                bundle_dir = pathlib.Path(staging.enter_context(tempfile.TemporaryDirectory(dir=out)))
            count = write_mesh(bundle_dir, name, split)
            if bundle_dir != out:
                stored = start_mesh(bundle_dir / start.name)
                product = bundle_dir / start.name
                if trained is not None:
                    entries, rows = mesh_bundle.decode(product.read_bytes())
                    replacements = write_colours(placed, trained)
                    product.write_bytes(mesh_bundle.encode([*entries, *replacements], rows))
                evidence = {}
                try:
                    if seal_error:
                        raise seal_error
                    if held_out:
                        scored = joined(joined(stored, fitted_copies), occluders)
                        if args.closure:
                            pixels = sum(len(held_views) * held_size[0] * held_size[1] for held_views, held_size in held_out)
                            start_holes, fitted_holes = (sum(hole_pixels(candidate, held_views, held_size, clear)
                                                             for held_views, held_size in held_out)
                                                         for candidate in (joined(joined(fit_start, copies), occluders), scored))
                            log(check_closure(start_holes, fitted_holes, pixels))
                        log(held_out_line(scored, held_out, clear))
                    if carved is not None:
                        hidden = hidden_copy_pixels(source, carved, (fit_start, stored), args.copy_poses,
                                                    occluders=occluders, evidence=evidence)
                        log(check_hidden_copies(*hidden))
                except ValueError as error:
                    failed = out / FAILED
                    failed.mkdir(exist_ok=True)
                    product.replace(failed / product.name)
                    log(f"rejected fit: {failed / product.name}")
                    if evidence:
                        try:
                            write_hidden_report(failed, source, carved, stored, placed.openings, evidence)
                            log(f"hidden copy evidence: {failed / 'hidden.json'}, {failed / 'hidden.png'}")
                        except Exception as diagnostic:
                            log(f"hidden copy report failed: {diagnostic}")
                    raise RejectedFit(str(error)) from error
                for path in bundle_dir.iterdir():
                    path.replace(out / path.name)
        report = stretch_report(fit_start, fitted._replace(points=split.points))
        report["split_triangles"] = splits
        for measure, threshold in (("stretch", STRETCH_RATIO), ("area_growth", AREA_GROWTH_RATIO), ("moved", MOVED_EDGES)):
            log(f"{measure} > {threshold:g}x: small parts {report['small'][measure]:.2f}%, rest {report['rest'][measure]:.2f}%")
            log(f"worst {measure} parts: " + ", ".join(f"{row['part']}: {row[measure]:.2f}% ({row['triangles']} triangles)"
                                                    for row in report["worst"][measure]))
        (out / "stretch.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        np.savetxt(out / "loss.txt", np.array(history), fmt="%.4f", header="mean dE76 before seam splits")
        print(f"{out}: {count} triangles, mean dE76 before seam splits {np.mean(history[:20]):.3f} -> {np.mean(history[-20:]):.3f}")
    # The fit's cached device memory goes back for a reference set traced next in this process.
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_available():
        torch.cuda.empty_cache()
    return 0


if __name__ == "__main__":
    sys.exit(main())
