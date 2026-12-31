"""Select billboard planes with the greedy projected-area score of Décoret et al. 2003."""

from functools import lru_cache

import numpy as np
from scipy.cluster.vq import kmeans2
from scipy.sparse import csr_matrix
from scipy.spatial import cKDTree

from r3d.cards import (CARD_AREA_COST, CARD_COVERED_MIN, CARD_EPSILON, CARD_FLOOR_EPS2, CARD_LIMIT,
                      CARD_RADIUS, CANDIDATE_MIN_SAMPLES, CANDIDATE_PATCHES,
                      SAMPLES_PER_TRIANGLE, W_PENALTY)
from r3d.cards import CARD_MASK_TEXELS, CARD_MAX_SIDE
from r3d.cards.pages import PAGE_MASK_SIDE
from r3d.geometry import face_normals
from r3d.poses import WORLD_UP, camera_basis
from r3d.light import AlphaTest
from r3d.mesh_source import with_triangles
from r3d.ray_query import LAUNCH, chunks
from r3d.surface_samples import uniform_barycentric

NORMAL_MIN = 1e-9
REFIT_ALIGNMENT = 0.8
REFIT_MIN_SAMPLES = 10
CANDIDATE_SEED_LIMIT = 1 << 30
VISIBILITY_MARGIN = 1.0
AXIS_ALIGNMENT_MIN = 0.1


def alpha_samples(sub, rng, keep_alpha, *, per_triangle=SAMPLES_PER_TRIANGLE):
    """Uniform samples on each triangle of `sub` with an area: points, normals, area, and
    whether the alpha test keeps each, and its source triangle."""
    corners = sub.p[sub.tri_v]
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    lengths = np.linalg.norm(cross, axis=1)
    keep = lengths > NORMAL_MIN
    corners, cross, lengths = corners[keep], cross[keep], lengths[keep]
    bary = uniform_barycentric(rng, (len(corners), per_triangle))
    points = (corners[:, None] * bary[..., None]).sum(axis=2).reshape(-1, 3)
    normals = np.repeat(cross / lengths[:, None], per_triangle, axis=0)
    area = np.repeat(lengths / (2 * per_triangle), per_triangle)
    hits = np.repeat(np.flatnonzero(keep), per_triangle)
    return points, normals, area, AlphaTest(sub, keep_alpha)(hits, points), hits


def material_samples(src, ids, keep_alpha, seed, *, per_triangle=SAMPLES_PER_TRIANGLE):
    """The triangles `ids` of `src` as a sub-source, a generator seeded by `seed`, and their `alpha_samples`
    drawn from it: the one surface both card candidacy and the card fit read, the fit drawing on from `rng`."""
    materials = src.tri_m[ids]
    used = set(np.unique(materials))
    # The hit filter uploads every nonempty texture slot to the device.
    textures = [texture if index in used else None for index, texture in enumerate(src.textures)]
    sub = with_triangles(src, src.tri_v[ids], src.tri_t[ids], materials, textures=textures)
    rng = np.random.default_rng(seed)
    return sub, rng, alpha_samples(sub, rng, keep_alpha, per_triangle=per_triangle)


def samples(sub, rng, keep_alpha):
    """The opaque `alpha_samples`: points, normals, area."""
    points, normals, area, opaque, _ = alpha_samples(sub, rng, keep_alpha)
    return points[opaque], normals[opaque], area[opaque]


def candidates(points, normals, rng):
    patches = min(CANDIDATE_PATCHES, len(points) // CANDIDATE_MIN_SAMPLES)
    if not patches:
        return []
    _, labels = kmeans2(points, patches, seed=int(rng.integers(CANDIDATE_SEED_LIMIT)), minit='++')
    out = []
    for patch in range(patches):
        member = labels == patch
        if member.sum() < CANDIDATE_MIN_SAMPLES:
            continue
        p = points[member]
        centre = p.mean(axis=0)
        _, _, axes = np.linalg.svd(p - centre, full_matrices=False)
        mean_normal = normals[member].mean(axis=0)
        for normal in (axes[-1], mean_normal, *np.eye(3)):
            length = np.linalg.norm(normal)
            if length > NORMAL_MIN:
                normal = normal / length
                out.extend([(centre, normal), (centre, -normal)])
    return out


@lru_cache(maxsize=4096)
def _basis(*forward):
    """camera_basis, once a direction: the same faces are probed for every candidate."""
    return camera_basis(forward)


def probe_rays(points, faces, face_lens):
    """In-frustum sample indices, depths, rays and face indices in face order, batched for tracing."""
    for start, count in chunks(len(faces), max(1, LAUNCH // max(1, len(points)))):
        rows = []
        for face, pose in enumerate(faces[start:start + count], start):
            eye = np.asarray(pose[:3])
            right, up, forward = _basis(*pose[3:])
            v = points - eye
            z = v @ forward
            inside = (z > 0) & (np.abs(v @ right) < face_lens * z) & (np.abs(v @ up) < face_lens * z)
            ids = np.flatnonzero(inside)
            if len(ids):
                rows.append((ids, z[ids], np.broadcast_to(eye, (len(ids), 3)), v[ids], np.full(len(ids), face)))
        if rows:
            yield tuple(np.concatenate(column) for column in zip(*rows))


def traced_probes(points, faces, face_lens, query):
    """Trace probe batches, including unoccluded samples whose rays miss the mesh."""
    for ids, z, eyes, v, face in probe_rays(points, faces, face_lens):
        distance = np.linalg.norm(v, axis=1)
        directions = v / distance[:, None]
        hit, t, tri = query.first_hits(eyes, directions)
        seen = ~hit | (t >= distance - VISIBILITY_MARGIN)
        yield ids, z, eyes, directions, face, hit, t, tri, seen


def probe_weights(points, faces, query, face_lens, *, near_floor, targets=None):
    """Projected pixel area per sample over training cube faces, through the source's alpha-tested query. A sample
    nearer a face than `near_floor` weighs as one at that depth. With a target triangle mask, return raw weights
    and their spill contribution. The first target hit backs the texel, while foreground elsewhere occludes it."""
    weight = np.zeros(len(points))
    spill = np.zeros(len(points)) if targets is not None else None
    for ids, z, _, _, _, hit, t, tri, seen in traced_probes(points, faces, face_lens, query):
        projected = 1 / np.maximum(z, near_floor) ** 2
        if targets is not None:
            backed = hit & targets[np.where(hit, tri, 0)]
            missing = seen & ~backed
            np.add.at(spill, ids[missing], projected[missing])
            seen |= backed
        np.add.at(weight, ids[seen], projected[seen])
    if spill is not None:
        return weight, spill
    seen = weight > 0
    if seen.any():
        weight /= weight[seen].mean()
    return weight


def plane_axes(normal):
    a = np.cross(normal, WORLD_UP)
    if np.linalg.norm(a) <= AXIS_ALIGNMENT_MIN:
        a = np.cross(normal, [1.0, 0.0, 0.0])
    a /= np.linalg.norm(a)
    return a, np.cross(normal, a)


def pieces_seen(card, at, query):
    """What the points `at` of a card show from the front, then from behind: per side the points hit, their normals
    turned to the viewer, the hit rays' indices and the triangles hit."""
    for depth, side in ((card['depth'][1], -1), (card['depth'][0], 1)):
        points, ray, tri = query.first_hit(at + depth * card['n'], np.tile(side * card['n'], (len(at), 1)))
        normals = face_normals(query.positions, query.tris[tri])[0]
        normals *= np.where(normals @ card['n'] * side > 0, -1, 1)[:, None]
        yield points, normals, ray, tri


def score_of(points, normals, area, centre, normal, ids, epsilon, area_cost):
    distance = (points[ids] - centre) @ normal
    sample_area = area[ids]
    projected = sample_area * np.abs(normals[ids] @ normal)
    valid = np.abs(distance) < epsilon
    miss = (distance >= epsilon) & (distance < 2 * epsilon)
    if not valid.any():
        return -np.inf, False
    a, b = plane_axes(normal)
    p = points[ids[valid]]
    card_area = np.ptp(p @ a) * np.ptp(p @ b)
    score = (projected[valid].sum() - W_PENALTY * projected[miss].sum() -
             area_cost * card_area - CARD_FLOOR_EPS2 * epsilon ** 2)
    return score, bool(sample_area[valid].any())


def card_from(centre, normal, points, epsilon, *, axis=None):
    projected = points - np.outer((points - centre) @ normal, normal)
    c = projected.mean(axis=0)
    if axis is None:
        _, _, axes = np.linalg.svd(projected - c, full_matrices=False)
        axis = axes[0] - (axes[0] @ normal) * normal
        if np.linalg.norm(axis) <= AXIS_ALIGNMENT_MIN:
            axis = plane_axes(normal)[0]
        axis /= np.linalg.norm(axis)
    a = axis
    b = np.cross(normal, a)
    xy = np.column_stack([(projected - c) @ a, (projected - c) @ b])
    return dict(c=c, a=a, b=b, n=normal, lo=xy.min(axis=0), hi=xy.max(axis=0), depth=(-epsilon, epsilon))


def residual_batches(sampled, rng, weights, owners, *, epsilon, extra_planes, limit):
    """Spend one plane at a time on the owners furthest below their baked coverage target."""
    points, normals, area = sampled
    owner = np.unique(owners, return_inverse=True)[1]
    mass = area * weights
    total = np.bincount(owner, weights=mass)
    if not len(total) or not total.all() or limit <= 0:
        yield []
        return
    remaining = mass / total[owner]
    # Opposite normals cover the same samples. Cache projected area factors for just one sign.
    planes = [*candidates(points, normals, rng)[::2], *extra_planes]
    tree = cKDTree(points)
    indices, factors, offsets = [], [], [0]
    for centre, normal in planes:
        ids = np.asarray(tree.query_ball_point(centre, CARD_RADIUS), dtype=int)
        ids = ids[np.abs((points[ids] - centre) @ normal) < epsilon]
        if len(ids) < 3:
            ids = ids[:0]
        if offsets[-1] + len(ids) > LAUNCH:
            # Keep the optional fit's sparse matrix within one ray batch.
            yield []
            return
        indices.append(ids)
        factors.append(np.abs(normals[ids] @ normal))
        offsets.append(offsets[-1] + len(ids))
    if not planes:
        yield []
        return
    projection = csr_matrix((np.concatenate(factors), np.concatenate(indices), offsets),
                            shape=(len(planes), len(points)))
    used = np.zeros(len(planes), bool)
    for _ in range(limit):
        gap = np.maximum(0., np.bincount(owner, weights=remaining) - (1 - CARD_COVERED_MIN))
        score = projection @ (remaining * gap[owner])
        score[used] = 0
        best = np.argmax(score)
        if score[best] <= 0:
            if not used.any():
                yield []
            return
        used[best] = True
        centre, normal = planes[best]
        represented = yield [card_from(centre, normal, points[indices[best]], epsilon)]
        remaining[represented] = 0


def card_batches(sampled, rng, *, weights, epsilon=CARD_EPSILON, radius=CARD_RADIUS, area_cost=CARD_AREA_COST,
                 extra_planes=(), unit=None, bounds=None, full=None):
    """Yield greedy plane batches by probe-weighted area. Use `send` to raise the coverage target.
    A refit plane is centred on the raw area. `full(card)` is asked after each choice; true ends the choosing."""
    points, normals, area = sampled
    if not len(points):
        yield []
        return
    weighted_area = area * weights
    if unit is not None and unit.extents[2] < epsilon:
        # A single slab holds every vertex. Fitting to samples instead can crop the ends of a bar.
        yield [card_from(unit.centre, unit.axes[:, 2], bounds, epsilon, axis=unit.axes[:, 0])] if weights.any() else []
        return
    tree = cKDTree(points)
    base = dict(enumerate([*candidates(points, normals, rng), *extra_planes]))
    near = {c: np.asarray(tree.query_ball_point(c, radius), dtype=np.int64)
            for c in dict.fromkeys(tuple(centre) for centre, _ in base.values())}
    covered = np.zeros(len(points), bool)
    total_area = weighted_area.sum()
    target_area = CARD_COVERED_MIN * total_area
    covered_area = 0.0
    scores = {}
    chosen = []
    for _ in range(CARD_LIMIT):
        best_score = -np.inf
        best = None
        remaining = {c: ids[~covered[ids]] for c, ids in near.items()}
        for ci, (centre, normal) in base.items():
            c = tuple(centre)
            ids = remaining[c]
            if len(ids) < 3:
                continue
            if ci not in scores or len(ids) != len(near[c]):
                scores[ci] = score_of(points, normals, weighted_area, centre, normal, ids, epsilon, area_cost)
            score, has_weight = scores[ci]
            if score > best_score and has_weight:
                best, best_score = ci, score
        if best is None:
            break
        if covered_area >= target_area and best_score <= 0:
            target = yield chosen
            target_area = target * total_area
            chosen = []
        # Resuming always takes the best plane, even if the raised target is already met.
        c0, n0 = base.pop(best)
        near = remaining
        ids = near[tuple(c0)]
        selected = ids[np.abs((points[ids] - c0) @ n0) < epsilon]
        p = points[selected]
        weight = area[selected] / area[selected].sum()
        centre = (p * weight[:, None]).sum(axis=0)
        _, _, axes = np.linalg.svd((p - centre) * np.sqrt(weight)[:, None], full_matrices=False)
        normal = axes[-1] if abs(axes[-1] @ n0) > REFIT_ALIGNMENT else n0
        normal = normal if normal @ n0 > 0 else -normal
        ids = np.asarray(tree.query_ball_point(centre, radius), dtype=np.int64)
        ids = ids[~covered[ids]]
        valid = ids[np.abs((points[ids] - centre) @ normal) < epsilon]
        if len(valid) < REFIT_MIN_SAMPLES:
            centre, normal, valid = c0, n0, selected
        covered[valid] = True
        covered_area += weighted_area[valid].sum()
        chosen.append(card_from(centre, normal, points[valid], epsilon))
        if full is not None and full(chosen[-1]):
            break
    yield chosen


def side_splits(length, max_side=CARD_MAX_SIDE):
    return max(1, int(np.ceil(length / max_side)))


def split_cards(cards, max_side=None, *, texel_size=None, min_side=None):
    """Pad to the requested minimum side and cut cards longer than a page can hold."""
    max_side = CARD_MAX_SIDE if max_side is None else max_side
    sized = [max(card["hi"] - card["lo"]) for card in cards if np.any(card["hi"] > card["lo"])]
    if texel_size is None and sized:
        texel_size = float(np.median(sized)) / CARD_MASK_TEXELS
    if texel_size:
        max_side = min(max_side, PAGE_MASK_SIDE * texel_size)
    pending = [dict(card, texel_size=texel_size) for card in cards]
    if min_side is not None:
        for card in pending:
            padding = np.maximum(0., min_side - (card['hi'] - card['lo'])) / 2
            card['lo'] = card['lo'] - padding
            card['hi'] = card['hi'] + padding
    result = []
    while pending:
        card = pending.pop()
        size = card['hi'] - card['lo']
        axis = int(np.argmax(size))
        count = side_splits(size[axis], max_side)
        if count <= 1:
            result.append(card)
            continue
        edges = np.linspace(card['lo'][axis], card['hi'][axis], count + 1)
        for low, high in zip(edges[:-1], edges[1:]):
            lo, hi = card['lo'].copy(), card['hi'].copy()
            lo[axis], hi[axis] = low, high
            pending.append(dict(card, lo=lo, hi=hi))
    return result, len(result) - len(cards)
