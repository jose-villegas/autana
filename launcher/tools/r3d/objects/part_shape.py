"""Compare each source part's front silhouette and relative Hausdorff distance.

Front IoU compares orthographic silhouettes along the source part’s thinnest
principal axis. Relative Hausdorff is the greater
of the p99 distances from source part samples to the whole drawn mesh and from
assigned drawn triangle samples to the whole source mesh, over the part's bounds
diagonal.
"""
from collections import deque
from concurrent.futures import ProcessPoolExecutor
import hashlib
from itertools import batched, chain
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw

from r3d.closest_point import ClosestPointQuery
from r3d.geometry import bounds_diagonal, directed_distance, grouped_indices, triangle_areas
from r3d.objects.object_error import main_materials, nearest_source, part_labels, part_names
from r3d.surface_samples import area_samples

SAMPLE_COUNT = 256
SAMPLE_SEED = 42
HAUSDORFF_PERCENTILE = 99
MASK_SIDE = 64
MASK_MARGIN = 1.05
DEPTH_BATCH = 128
DEPTH_EDGE_TOLERANCE = 1e-6
MIN_EXTENT = 1e-9
PARTS_PER_QUERY = 32
BATCHES_PER_WORKER = 4


def polygon_mask(pixels, side):
    """Rasterise projected triangles into a square coverage mask."""
    image = Image.new("1", (side, side))
    draw = ImageDraw.Draw(image)
    for triangle in pixels.reshape(-1, 6).tolist():
        draw.polygon(triangle, fill=1)
    return np.asarray(image)


def polygon_depth(pixels, depths, side):
    """Rasterise nearest depth from both directions, with inf and -inf for empty pixels."""
    front = np.full(side * side, np.inf)
    back = np.full(side * side, -np.inf)
    a, b, c = np.moveaxis(pixels, 1, 0)
    ab, ac = b - a, c - a
    area = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
    low = np.maximum(np.ceil(pixels.min(axis=1) - 0.5), 0).astype(int)
    high = np.minimum(np.floor(pixels.max(axis=1) - 0.5), side - 1).astype(int)
    widths, heights = np.maximum(high - low + 1, 0).T
    visible = np.flatnonzero((area != 0) & (widths > 0) & (heights > 0))
    for batch in batched(visible, DEPTH_BATCH):
        indices = np.asarray(batch)
        sizes = widths[indices] * heights[indices]
        starts = np.cumsum(sizes) - sizes
        tri = np.repeat(indices, sizes)
        offset = np.arange(len(tri)) - np.repeat(starts, sizes)
        y, x = np.divmod(offset, widths[tri])
        x += low[tri, 0]
        y += low[tri, 1]

        dx, dy = x + 0.5 - a[tri, 0], y + 0.5 - a[tri, 1]
        u = (dx * ac[tri, 1] - dy * ac[tri, 0]) / area[tri]
        v = (ab[tri, 0] * dy - ab[tri, 1] * dx) / area[tri]
        w = 1 - u - v
        inside = (u >= -DEPTH_EDGE_TOLERANCE) & (v >= -DEPTH_EDGE_TOLERANCE) & (w >= -DEPTH_EDGE_TOLERANCE)
        dst = y[inside] * side + x[inside]
        za, zb, zc = depths[tri[inside]].T
        depth = w[inside] * za + u[inside] * zb + v[inside] * zc
        np.minimum.at(front, dst, depth)
        np.maximum.at(back, dst, depth)
    return front.reshape(side, side), back.reshape(side, side)


def mask_iou(source, drawn):
    union = np.count_nonzero(source | drawn)
    return float(np.count_nonzero(source & drawn) / union) if union else 1.0


def front_iou(source, drawn):
    """Mask IoU of the part and its drawn triangles in the part's front view."""
    from r3d.objects.objects_report import principal_view

    if not len(drawn):
        return 0.0
    vertices = np.unique(source.reshape(-1, 3), axis=0)
    centre = vertices.mean(axis=0)
    plane = principal_view(vertices, np.eye(3))[:, :2]
    span = max(np.abs((vertices - centre) @ plane).max(), MIN_EXTENT) * MASK_MARGIN
    masks = []
    for corners in (source, drawn):
        pixels = ((corners - centre) @ plane / (2 * span) + 0.5) * (MASK_SIDE - 1)
        masks.append(polygon_mask(pixels, MASK_SIDE))
    return mask_iou(*masks)


def part_samples(corners, rng):
    """Area samples of a part, or its first point when it has no area."""
    points = corners.reshape(-1, 3)
    triangles = np.arange(len(points)).reshape(-1, 3)
    samples = points[:1]
    if triangle_areas(points, triangles).any():
        samples, _ = area_samples(SimpleNamespace(p=points, tri_v=triangles), np.arange(len(triangles)),
                                  SAMPLE_COUNT, rng)
    return samples


def relative_distance(source, there, back):
    return max(there, back) / max(bounds_diagonal(source.reshape(-1, 3)), MIN_EXTENT)


def part_surfaces(source_p, source_tris, drawn_p, drawn_tris):
    return ClosestPointQuery(source_p, source_tris), ClosestPointQuery(drawn_p, drawn_tris)


def write_arrays(path, arrays):
    """Write contiguous arrays to one file and return their shapes, types and offsets."""
    layout = []
    with path.open("wb") as file:
        for array in arrays:
            array = np.ascontiguousarray(array)
            offset = 0
            if array.nbytes:
                offset = file.tell()
                offset += -offset % array.dtype.alignment
                file.seek(offset)
                file.write(memoryview(array).cast("B"))
            layout.append((array.shape, array.dtype, offset))
    return layout


def mapped_arrays(path, layout):
    """Map arrays privately so native code can accept writable buffers."""
    data = np.memmap(path, dtype=np.uint8, mode="c")
    return [np.ndarray(shape, dtype=dtype, buffer=data, offset=offset) for shape, dtype, offset in layout]


def init_part_worker(path, layout):
    global _worker_surfaces
    _worker_surfaces = part_surfaces(*mapped_arrays(path, layout))


def part_batch(batch, surfaces=None):
    source_search, drawn_search = _worker_surfaces if surfaces is None else surfaces
    part_ids, corners, fitted, forward, reverse = zip(*batch)
    there = directed_distance(drawn_search.distances(np.concatenate(forward)), HAUSDORFF_PERCENTILE,
                              groups=list(map(len, forward)))
    back = directed_distance(source_search.distances(np.concatenate(reverse)), HAUSDORFF_PERCENTILE,
                             groups=list(map(len, reverse)))
    return [(part, front_iou(model, kept), relative_distance(model, a, b))
            for part, model, kept, a, b in zip(part_ids, corners, fitted, there, back, strict=True)]


def mapped_part_batch(part_ids, path, layout):
    columns = batched(mapped_arrays(path, layout), len(part_ids))
    return part_batch(zip(part_ids, *columns, strict=True))


def measure_parts(source, drawn_p, drawn_tris, sample=None, workers=1):
    """Measure all named source parts, including parts with no assigned drawn triangles."""
    p, tri_v, tri_o = source.p, source.tri_v, source.tri_o
    drawn_tris = np.asarray(drawn_tris, dtype=int).reshape(-1, 3)
    labels, _ = part_labels(p, tri_v, tri_o)
    names, owners, _ = part_names(labels, tri_o, source.object_names)
    materials = main_materials(labels, source.tri_m, source.names, len(names))
    drawn_labels = labels[nearest_source(p, tri_v, drawn_p, drawn_tris)]
    drawn_parts = grouped_indices(drawn_labels)
    source_corners, drawn_corners = p[tri_v], drawn_p[drawn_tris]
    rng = np.random.default_rng(SAMPLE_SEED)
    def parts():
        for part, indices in grouped_indices(labels).items():
            corners = source_corners[indices]
            fitted = drawn_corners[drawn_parts[part]] if part in drawn_parts else drawn_corners[:0]
            yield part, corners, fitted

    def samples():
        for part, corners, fitted in parts():
            if sample:
                part_digest = hashlib.sha256(corners.tobytes()).digest()
                points = sample(part_digest, rng, lambda: part_samples(corners, rng))
            else:
                points = part_samples(corners, rng)
            reverse = part_samples(fitted, rng) if len(fitted) else fitted.reshape(-1, 3)
            yield part, corners, fitted, points, reverse

    def row(part, iou, distance):
        return dict(part=names[part], source_object=source.object_names[owners[part]],
                    material=materials[part], iou=iou, hausdorff=distance)

    if not len(drawn_corners):
        return [row(part, 0.0, None) for part, _, _ in parts()]
    meshes = (p, tri_v, drawn_p, drawn_tris)
    batches = batched(samples(), PARTS_PER_QUERY)
    if workers == 1:
        surfaces = part_surfaces(*meshes)
        return [row(*result) for batch in batches for result in part_batch(batch, surfaces)]

    rows = []
    context = multiprocessing.get_context("spawn")
    with TemporaryDirectory(prefix="scorecard-parts-") as directory:
        work = Path(directory)
        mesh_path = work / "meshes.bin"
        mesh_layout = write_arrays(mesh_path, meshes)
        with ProcessPoolExecutor(max_workers=workers, mp_context=context, initializer=init_part_worker,
                                 initargs=(mesh_path, mesh_layout)) as pool:
            pending = deque()
            capacity = workers * BATCHES_PER_WORKER
            for index, batch in enumerate(batches):
                if len(pending) == capacity:
                    rows.extend(row(*result) for result in pending.popleft().result())
                path = work / f"batch-{index % capacity}.bin"
                part_ids, *columns = zip(*batch)
                layout = write_arrays(path, chain.from_iterable(columns))
                pending.append(pool.submit(mapped_part_batch, part_ids, path, layout))
            for future in pending:
                rows.extend(row(*result) for result in future.result())
    return rows
