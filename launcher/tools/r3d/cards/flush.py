"""Bar units that sit flush on the surface behind them: flattened onto it, they move under the flat-front limit in
most probe faces that see them. A window card draws such a grille with its window; bar cards leave it as it is."""

import numpy as np

from r3d.cards.choose import traced_probes
from r3d.geometry import face_normals
from r3d.poses import focal_px

# The flat-front cards' limit: a part flattened onto the surface behind it may move this many face pixels.
FLAT_FRONT_SHIFT_PX = 2.0
# The percentile of a face's visible bar samples held to that limit.
SHIFT_PERCENTILE = 95
# Faces seeing a unit that must hold it within the limit: more than half.
FLUSH_FACE_SHARE = 0.5


def behind(query, normals, owner, own, origins, directions):
    """Distance from `origins` to, and normal of, the first surface each ray meets that is not part of its own
    unit `own` (an `owner` index); infinity for sky."""
    distance = np.full(len(origins), np.inf)
    normal = np.zeros((len(origins), 3))
    active = np.ones(len(origins), bool)
    for tri, rays, locations in query.hit_rounds(origins, directions, active):
        other = owner[tri] != own[rays]
        done = rays[other]
        distance[done] = np.linalg.norm(locations[other] - origins[done], axis=1)
        normal[done] = normals[tri[other]]
        active[done] = False
    return distance, normal


def flush_units(src, units, faces, face_lens, side, query):
    """Which `units` sit flush on what is behind them: in more than half the probe `faces` (pose rows, `side`
    pixels square at `face_lens`) that see a unit, flattening the triangle centres it shows onto the surface behind
    moves their 95th percentile by at most FLAT_FRONT_SHIFT_PX. A window can carry a grille across a real
    gap if the shift stays small. Curve extraction checks physical attachment by width in thin_parts.resting."""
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
    for ids, _, eyes, directions, face, hit, t, _, seen in traced_probes(points, faces, face_lens, query):
        visible = hit & seen
        if not visible.any():
            continue
        ids, directions, t = ids[visible], directions[visible], t[visible]
        origins = eyes[visible] + directions * t[:, None]
        back, normal = behind(query, normals, owner, sample_unit[ids], origins, directions)
        cos = np.abs(np.einsum("ij,ij->i", normal, directions))
        with np.errstate(invalid="ignore"):
            shift = focal * back * cos * np.sqrt(np.clip(1 - cos ** 2, 0, 1)) / (t + back)
        shift[~np.isfinite(back)] = np.inf
        votes = face[visible] * len(units) + sample_unit[ids]
        for vote in np.unique(votes):
            unit = vote % len(units)
            mine = shift[votes == vote]
            seeing[unit] += 1
            held[unit] += np.percentile(mine, SHIFT_PERCENTILE, method="higher") <= FLAT_FRONT_SHIFT_PX
    return (seeing > 0) & (held > FLUSH_FACE_SHARE * seeing)
