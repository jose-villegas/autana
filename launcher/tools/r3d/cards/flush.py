"""Bar units that sit flush on the surface behind them: flattened onto it, they move under the flat-front limit in
most probe faces that see them. A window card draws such a grille with its window; bar cards leave it as it is."""

import numpy as np

from r3d.cards.choose import VISIBILITY_MARGIN
from r3d.geometry import face_normals
from r3d.poses import camera_basis, focal_px
from r3d.ray_query import MAX_HITS

# The flat-front cards' limit: a part flattened onto the surface behind it may move this many face pixels.
FLAT_FRONT_SHIFT_PX = 2.0
# The percentile of a face's visible bar samples held to that limit.
SHIFT_PERCENTILE = 95
# Faces seeing a unit that must hold it within the limit: more than half.
FLUSH_FACE_SHARE = 0.5
# How far past a surface a continued ray starts, in source units.
STEP_PAST = 0.02


def behind(query, normals, owner, own, origins, directions):
    """Distance from `origins` to, and normal of, the first surface each ray meets that is not part of its own
    unit `own` (an `owner` index); infinity for sky."""
    distance = np.full(len(origins), np.inf)
    normal = np.zeros((len(origins), 3))
    live, passed = np.arange(len(origins)), np.zeros(len(origins))
    for _ in range(MAX_HITS):
        hit, step, tri = query.first_hits(origins[live] + directions[live] * passed[live, None], directions[live])
        live, step, tri = live[hit], step[hit], tri[hit]
        if not len(live):
            break
        other = owner[tri] != own[live]
        done = live[other]
        distance[done], normal[done] = passed[done] + step[other], normals[tri[other]]
        passed[live] += step * (1 + 1e-6) + STEP_PAST
        live = live[~other]
    return distance, normal


def flush_units(src, units, faces, face_lens, side, query):
    """Which `units` sit flush on what is behind them: in more than half the probe `faces` (pose rows, `side`
    pixels square at `face_lens`) that see a unit, flattening the triangle centres it shows onto the surface behind
    moves their 95th percentile by at most the flat-front limit. Traced through `query`."""
    flush = np.zeros(len(units), bool)
    if not units:
        return flush
    normals, _ = face_normals(src.p, src.tri_v)
    owner = np.full(len(src.tri_v), -1)
    for index, unit in enumerate(units):
        owner[unit.triangles] = index
    rows = np.concatenate([unit.triangles for unit in units])
    points = src.p[src.tri_v[rows]].mean(axis=1)
    sample_unit = owner[rows]
    focal = focal_px(side, side, face_lens)
    seeing = np.zeros(len(units), int)
    held = np.zeros(len(units), int)
    for pose in faces:
        eye = np.asarray(pose[:3], float)
        right, up, forward = camera_basis(pose[3:6])
        v = points - eye
        z = v @ forward
        inside = np.flatnonzero((z > 0) & (np.abs(v @ right) < face_lens * z) & (np.abs(v @ up) < face_lens * z))
        if not len(inside):
            continue
        distance = np.linalg.norm(v[inside], axis=1)
        directions = v[inside] / distance[:, None]
        eyes = np.broadcast_to(eye, directions.shape)
        hit, t, tri = query.first_hits(eyes, directions)
        visible = hit & (t >= distance - VISIBILITY_MARGIN)
        if not visible.any():
            continue
        ids, directions, t = inside[visible], directions[visible], t[visible]
        back, normal = behind(query, normals, owner, sample_unit[ids], eye + directions * t[:, None], directions)
        cos = np.abs(np.einsum("ij,ij->i", normal, directions))
        with np.errstate(invalid="ignore"):
            shift = focal * back * cos * np.sqrt(np.clip(1 - cos ** 2, 0, 1)) / (t + back)
        shift[~np.isfinite(back)] = np.inf
        for unit in np.unique(sample_unit[ids]):
            mine = shift[sample_unit[ids] == unit]
            seeing[unit] += 1
            held[unit] += np.percentile(mine, SHIFT_PERCENTILE, method="higher") <= FLAT_FRONT_SHIFT_PX
    return (seeing > 0) & (held > FLUSH_FACE_SHARE * seeing)
