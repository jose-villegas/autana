"""Least squares for a drawn scene's stored colours, its geometry and textures fixed (Kavan et al. 2011).

A pixel shows one triangle: its three colour rows blended by the pixel's barycentrics, times the texel where it draws
textured: the textured span's own sum but for its 32 light levels and shared hues (render/texture/). Those are display
values, so a training pixel is one linear equation in three rows per channel. Every pixel of a triangle shares its
rows, so a view only adds to that triangle's sums and no equation is kept."""
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

import numpy as np

from r3d.geometry import barycentric, face_normals
from r3d.objects.instances import place
from r3d.poses import camera_rays
from r3d.ray_query import RayQuery
from r3d.reference_set import BOARD_SCALE
from r3d.texture import uv_transfer
from r3d.texture.pattern import decode_pattern, palette_factors

# Rounds of reweighting by 1 / (error + ERROR_FLOOR): the sum of errors, not of squares, so a pixel the reference
# shows another surface in (an outline the mesh does not keep) does not pull its triangle's colours.
ROUNDS = 3
ERROR_FLOOR = 4.0
# Each row's fitted colour counts as this many pixels showing the row alone: it holds the rows few pixels see.
PRIOR_PIXELS = 1.0
CHUNK = 1 << 20  # pixels summed at a time
CG_TOLERANCE = 1e-5
CG_ROUNDS = 400
PAIRS = ((0, 0), (1, 1), (2, 2), (0, 1), (0, 2), (1, 2))


class Cut(NamedTuple):
    """One whole drawing of the scene: placed triangles with their colour rows and textures."""
    points: np.ndarray
    tris: np.ndarray
    normal: np.ndarray
    double: np.ndarray
    rows: np.ndarray       # (2, triangles, 3): from the front, from behind
    uv: np.ndarray         # (triangles, 3, 2) level 0 texels
    texture: np.ndarray    # index into `textures`, -1 plain
    counted: np.ndarray    # (triangles,) whether this cut's pixels count: an earlier cut draws the others


class Pixels(NamedTuple):
    """The pixels of every view that show a counted triangle of one cut."""
    corner: np.ndarray     # triangle, plus the triangle count when seen from behind
    bary: np.ndarray       # (pixels, 2) float32, the first two corners'
    pattern: np.ndarray    # (pixels, 3) float32 factors of the colours, 1 where plain
    shown: np.ndarray      # (pixels, 3) uint8, the reference
    facing: np.ndarray     # (pixels,) float32 cosine between the triangle and the reference's surface, 0 at its sky
    ray: np.ndarray        # (pixels,) int32 place in its view's picture


def scene_cuts(stored, texture_entries):
    """(cuts, textures): enough Cuts that every stored cluster is drawn in one, and the textures they draw.
    `texture_entries` is a texture pack's {name: (kind, bytes)}, empty for a scene without textures."""
    textures, drawn = [], []
    for shape in stored.shapes:
        tris = len(shape.mesh.tris)
        uv, texture = np.zeros((tris, 3, 2), dtype=np.float32), np.full(tris, -1, dtype=np.int32)
        entry = texture_entries.get(uv_transfer.name_for_mesh(shape.name))
        if entry is not None:
            luvs = uv_transfer.decode(entry[1])
            on = np.flatnonzero(luvs.codes != uv_transfer.PLAIN)
            chart, cluster = luvs.codes[on] - 1, shape.cluster[on]
            shift = np.where(chart > 0, luvs.shifts[cluster], 0)
            uv[on] = luvs.uvs[np.asarray(shape.mesh.tris)[on] + shift[:, None]] / (1 << uv_transfer.UV_SHIFT)
            texture[on] = len(textures) + luvs.materials[cluster, chart]
            textures += [_levels(texture_entries[uv_transfer.texture_name(shape.name, k)][1])
                         for k in range(luvs.material_count)]
        drawn.append((uv, texture))
    count = max(len(shape.cuts) for shape in stored.shapes)
    return [_cut(stored, drawn, number) for number in range(count)], textures


def _levels(entry):
    """Each level's texels as (side, side, 3) float32 factors of the pattern's mean."""
    pattern = decode_pattern(entry)
    palette = palette_factors(pattern).astype(np.float32)
    return [palette[np.asarray(level)] for level in pattern.indexed.levels]


def _cut(stored, drawn, number):
    points, tris, double, rows, uv, texture, counted = [], [], [], [], [], [], []
    base = 0
    for item in stored.placements:
        shape = stored.shapes[item.shape]
        mesh = shape.mesh
        # A shape with fewer levels stays at its coarsest, which then counts in no later cut.
        last = len(shape.cuts) - 1
        clusters, first = shape.cuts[min(number, last)]
        shown = np.flatnonzero(clusters[shape.cluster])
        local = mesh.pos / float(mesh.position_scale)
        points.append(local if item.matrix is None else place(local, item.matrix, item.position))
        tris.append(np.asarray(mesh.tris)[shown] + base)
        base += len(local)
        double.append(shape.double[shown])
        rows.append(np.stack([shape.front[shown], shape.back[shown]]) + item.first_row)
        uv.append(drawn[item.shape][0][shown])
        texture.append(drawn[item.shape][1][shown])
        counted.append(first[shape.cluster[shown]] & (number <= last))
    if stored.curves is not None:
        # The board draws the curves too, so they hide what is behind them.
        tubes = len(stored.curves.tris)
        points.append(stored.curves.points)
        tris.append(np.asarray(stored.curves.tris) + base)
        double.append(np.ones(tubes, dtype=bool))
        rows.append(np.zeros((2, tubes, 3), dtype=np.int64))
        uv.append(np.zeros((tubes, 3, 2), dtype=np.float32))
        texture.append(np.full(tubes, -1, dtype=np.int32))
        counted.append(np.zeros(tubes, dtype=bool))
    points, tris = np.concatenate(points), np.concatenate(tris)
    return Cut(points, tris, face_normals(points, tris)[0], np.concatenate(double), np.concatenate(rows, axis=1),
               np.concatenate(uv), np.concatenate(texture), np.concatenate(counted))


def cut_pixels(cut, textures, views):
    """The Pixels of `cut` over `views`, an iterable of (width, height, lens, pose, picture, normal): the reference's
    pixels and its normals turned to the eye, both (height, width, 3)."""
    query = RayQuery(cut.points, cut.tris)
    found = []
    for width, height, lens, pose, picture, normal in views:
        origin, direction = camera_rays(width, height, lens, pose[:3], pose[3:6], 1)
        active = np.ones(len(origin), dtype=bool)
        for tri, ray, _where in query.hit_rounds(origin, direction, active):
            front = np.einsum("ij,ij->i", cut.normal[tri], direction[ray]) < 0
            drawn = front | cut.double[tri]
            tri, ray, front = tri[drawn], ray[drawn], front[drawn]
            active[ray] = False
            counts = cut.counted[tri]
            tri, ray, front = tri[counts], ray[counts], front[counts]
            bary = _barycentrics(cut, tri, origin[ray], direction[ray])
            facing = np.einsum("ij,ij->i", cut.normal[tri], normal.reshape(-1, 3)[ray]) * np.where(front, 1, -1)
            pattern = np.ones((len(tri), 3), dtype=np.float32)
            on = np.flatnonzero(cut.texture[tri] >= 0)
            if len(on):
                steps = [_neighbour(width, height, lens, pose, ray[on], axis) for axis in (0, 1)]
                pattern[on] = _texels(cut, textures, tri[on], bary[on], origin[ray[on]], steps)
            found.append(Pixels((tri + np.where(front, 0, len(cut.tris))).astype(np.int32),
                                bary[:, :2].astype(np.float32), pattern, picture.reshape(-1, 3)[ray],
                                np.maximum(facing, 0).astype(np.float32), ray.astype(np.int32)))
    if not found:
        none = np.zeros(0, dtype=np.int32)
        return Pixels(none, np.zeros((0, 2)), np.zeros((0, 3)), np.zeros((0, 3), dtype=np.uint8), np.zeros(0), none)
    return Pixels(*(np.concatenate(column) for column in zip(*found)))


def _barycentrics(cut, tri, origin, direction):
    """Where rays cross the planes of their triangles, outside them too."""
    corners, normal = cut.points[cut.tris[tri]], cut.normal[tri]
    distance = np.einsum("ij,ij->i", corners[:, 0] - origin, normal) / np.einsum("ij,ij->i", direction, normal)
    return barycentric(corners, origin + distance[:, None] * direction)


def _neighbour(width, height, lens, pose, pixels, axis):
    """The directions of the rays one pixel right of (axis 0) or below (axis 1) `pixels`."""
    step = (1, width + 2)[axis]
    y, x = np.divmod(pixels, width)
    return camera_rays(width, height, lens, pose[:3], pose[3:6], 1, margin=1,
                       pixels=(y + 1) * (width + 2) + x + 1 + step)[1]


def _texels(cut, textures, tri, bary, origin, steps):
    """The texel each pixel draws, at the mip level r3d_span_textured.c's pick_level takes."""
    uv = np.einsum("ij,ijk->ik", bary, cut.uv[tri])
    moved = [np.einsum("ij,ijk->ik", _barycentrics(cut, tri, origin, direction), cut.uv[tri]) - uv for direction in steps]
    longest = np.maximum(*((step ** 2).sum(axis=1) for step in moved)) / BOARD_SCALE ** 2
    wanted = np.floor(0.5 * np.log2(np.maximum(longest, 1.0))).astype(np.int64)
    out = np.empty((len(tri), 3), dtype=np.float32)
    for index in np.unique(cut.texture[tri]):
        levels = textures[index]
        own = cut.texture[tri] == index
        level = np.minimum(wanted, len(levels) - 1)
        for number in np.unique(level[own]):
            take = np.flatnonzero(own & (level == number))
            side = len(levels[number])
            x, y = (np.floor(uv[take] / (1 << number)).astype(np.int64) % side).T
            out[take] = levels[number][y, x]
    return out


def solve(rgb, cuts, pixels):
    """`rgb` (rows, 3) re-solved on each cut's Pixels, from the colours it holds."""
    colours = np.array(rgb, dtype=np.float64)
    for _ in range(ROUNDS):
        sums = [_triangle_sums(cut, seen, colours) for cut, seen in zip(cuts, pixels)]
        rows = np.concatenate([_rows(cut) for cut in cuts])
        colours = np.stack([_solve_channel(rows, np.concatenate([both[0][:, channel] for both in sums]),
                                           np.concatenate([both[1][:, channel] for both in sums]),
                                           rgb[:, channel], colours[:, channel])
                            for channel in range(3)], axis=1)
        colours = np.clip(colours, 0, 255)
    return colours


def _rows(cut):
    return cut.rows.reshape(-1, 3)


def blended(cut, seen, colours, part=slice(None)):
    """What `seen`'s pixels show with `colours`, 0..255, not clipped."""
    weight = _weights(seen, part)
    return np.einsum("ij,ijk->ik", weight, colours[_rows(cut)[seen.corner[part]]]) * _factor(seen, part)


def _weights(seen, part):
    first, second = seen.bary[part].astype(np.float64).T
    return np.stack([first, second, 1 - first - second], axis=1)


def _factor(seen, part):
    return seen.pattern[part].astype(np.float64)


def _triangle_sums(cut, seen, colours):
    """Each triangle side's sums over its pixels: (sides, channels, PAIRS) of weight products, and (sides, channels, 3)
    of weight times reference. Chunks add up in pixel order, so the bytes do not depend on the thread count."""
    sides = 2 * len(cut.tris)
    products, targets = np.zeros((sides, 3, len(PAIRS))), np.zeros((sides, 3, 3))
    parts = [slice(start, start + CHUNK) for start in range(0, len(seen.corner), CHUNK)]
    with ThreadPoolExecutor() as threads:
        for product, target in threads.map(lambda part: _chunk_sums(cut, seen, colours, part, sides), parts):
            products += product
            targets += target
    return products, targets


def _chunk_sums(cut, seen, colours, part, sides):
    products, targets = np.empty((sides, 3, len(PAIRS))), np.empty((sides, 3, 3))
    shown, corner = seen.shown[part].astype(np.float64), seen.corner[part]
    error = np.linalg.norm(np.clip(blended(cut, seen, colours, part), 0, 255) - shown, axis=1)
    trust, weight, factor = seen.facing[part] / (error + ERROR_FLOOR), _weights(seen, part), _factor(seen, part)
    for channel in range(3):
        squared = trust * factor[:, channel] ** 2
        for k, (i, j) in enumerate(PAIRS):
            products[:, channel, k] = np.bincount(corner, squared * weight[:, i] * weight[:, j], sides)
        target = trust * factor[:, channel] * shown[:, channel]
        for i in range(3):
            targets[:, channel, i] = np.bincount(corner, target * weight[:, i], sides)
    return products, targets


def _solve_channel(rows, products, targets, fitted, start):
    from scipy.sparse import coo_matrix, diags
    from scipy.sparse.linalg import cg

    count = len(fitted)
    first = [rows[:, i] for i, j in PAIRS] + [rows[:, j] for i, j in PAIRS if i != j]
    second = [rows[:, j] for i, j in PAIRS] + [rows[:, i] for i, j in PAIRS if i != j]
    values = [products[:, k] for k in range(len(PAIRS))] + [products[:, k] for k, (i, j) in enumerate(PAIRS) if i != j]
    normal = coo_matrix((np.concatenate(values), (np.concatenate(first), np.concatenate(second))),
                        shape=(count, count)).tocsr()
    diagonal = normal.diagonal()
    pull = PRIOR_PIXELS / ERROR_FLOOR
    right = np.bincount(rows.ravel(), targets.ravel(), count) + pull * fitted
    solved, stopped = cg(normal + diags(np.full(count, pull)), right, x0=start, rtol=CG_TOLERANCE, maxiter=CG_ROUNDS,
                         M=diags(1.0 / (diagonal + pull)))
    if stopped:
        raise RuntimeError(f"the colour solve did not converge in {CG_ROUNDS} rounds")
    return solved
