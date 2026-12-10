"""Find outdoor probe eyes and count the visible part rays through each hole."""

from collections import Counter
from dataclasses import dataclass

import numpy as np

from r3d import log
from r3d.cards.openings.holes import DEPTH, Hole
from r3d.geometry import grouped_indices, part_labels, triangle_areas
from r3d.ray_query import RayQuery
from r3d.surface_samples import area_samples, uniform_barycentric
from r3d.views import probes

# Independent probe jitters and spacing relative to the reference probe spacing.
PROBE_PASSES = 3
PROBE_SPACING_SHARE = 0.5
# Sky rays include straight up and these four tilted azimuths.
SKY_TILT = np.radians(30)
SKY_AZIMUTHS = np.radians([0, 90, 180, 270])
# Part surface samples and maximum nearby eyes to trace per part.
SAMPLES = 12
EYES = 300
# Maximum street ray length, in metres.
REACH = 40.0
# Ray endpoint inset in metres, to avoid self-intersections.
RAY_INSET = 0.005
# Tolerance in metres for a visible ray that grazes a hole's raster boundary.
RIM_SLACK = 0.05
# Smallest absolute ray/plane cosine for division.
PARALLEL_LIMIT = 1e-9
# Reproducible sample and eye selection.
SEED = 1


@dataclass(frozen=True)
class StreetViews:
    labels: np.ndarray
    seen: Counter[int]
    through: Counter[int]
    nearest: dict[int, np.ndarray]
    part_eyes: dict[int, np.ndarray]


def street_eyes(query: RayQuery, normals: np.ndarray, holes: list[Hole], camera) -> np.ndarray:
    """Jittered camera-region probes outside opening prisms that can see the sky."""
    lo, hi = camera.region
    spacing = probes.spacing_for(lo, hi, None, camera.near_z) * PROBE_SPACING_SHARE
    kept = []
    for seed in range(PROBE_PASSES):
        points, cell = probes.probe_points(lo, hi, spacing, seed)
        moved, state = probes.classify(query, normals, points, cell, camera.near_z)
        kept.append(moved[state == 'kept'])
    eyes = np.concatenate(kept)
    for hole in holes:
        plane = hole.plane
        depth = plane.depth(eyes)
        within = np.flatnonzero((depth > 0) & (depth < DEPTH * plane.unit))
        points = eyes[within]
        outside = np.ones(len(eyes), dtype=bool)
        outside[within] = ~hole.contains(plane.uv(points))
        eyes = eyes[outside]
    up = np.column_stack([np.sin(SKY_TILT) * np.cos(SKY_AZIMUTHS),
                          np.full(len(SKY_AZIMUTHS), np.cos(SKY_TILT)),
                          np.sin(SKY_TILT) * np.sin(SKY_AZIMUTHS)])
    directions = np.vstack([[0., 1., 0.], up])
    blocked = query.blocked(np.repeat(eyes, len(directions), axis=0), np.tile(directions, (len(eyes), 1)))
    return eyes[~blocked.reshape(len(eyes), len(directions)).all(axis=1)]


def street_views(src, holes: list[Hole], eyes: np.ndarray, query: RayQuery) -> StreetViews:
    """Count visible plane-crossing rays and their passage through the union of openings."""
    labels, _ = part_labels(src.p, src.tri_v, src.tri_o)
    views = StreetViews(labels, Counter(), Counter(), {}, {})
    if not holes or not len(eyes):
        log(f"openings street: {len(eyes)} eyes, 0 parts with visible plane crossings")
        return views
    unit = holes[0].plane.unit
    depth_limit = DEPTH * unit
    centres = src.p[src.tri_v].mean(axis=1)
    groups = grouped_indices(labels)
    candidates = set()
    for hole in holes:
        plane = hole.plane
        depth = plane.depth(centres)
        rows = np.flatnonzero((depth > 0) & (depth < depth_limit))
        points = centres[rows]
        inside = hole.contains(plane.uv(points))
        candidates.update(labels[rows[inside]])
    hole_centres, hole_uv = [], []
    for hole in holes:
        lo_u, lo_v, hi_u, hi_v = hole.box
        plane = hole.plane
        u, v = (lo_u + hi_u) / 2, (lo_v + hi_v) / 2
        hole_centres.append(u * plane.u + v * plane.v + plane.d0 * plane.n)
        hole_uv.append((u, v))
    plane_normals = np.array([hole.plane.n for hole in holes])
    plane_offsets = np.array([hole.plane.d0 for hole in holes])
    plane_uv = np.array([(hole.plane.u, hole.plane.v) for hole in holes])
    distances = np.full(len(holes), np.inf)
    rng = np.random.default_rng(SEED)
    for part in sorted(candidates):
        tris = groups[part]
        if triangle_areas(src.p, src.tri_v[tris]).any():
            samples, _ = area_samples(src, tris, SAMPLES, rng)
        else:
            picks = rng.choice(len(tris), SAMPLES)
            vertices = src.p[src.tri_v[tris[picks]]]
            samples = (uniform_barycentric(rng, SAMPLES)[..., None] * vertices).sum(axis=1)
        nearby = np.flatnonzero(np.linalg.norm(eyes - samples.mean(axis=0), axis=1) < REACH * unit)
        if not len(nearby):
            continue
        chosen = eyes[rng.choice(nearby, min(EYES, len(nearby)), replace=False)]
        inset = RAY_INSET * unit
        towards = (chosen[None] - samples[:, None]).reshape(-1, 3)
        lengths = np.linalg.norm(towards, axis=1)
        valid = lengths > 2 * inset
        directions = towards[valid] / lengths[valid, None]
        origins = np.repeat(samples, len(chosen), axis=0)[valid] + directions * inset
        reach = lengths[valid] - 2 * inset
        visible = ~query.blocked(origins, directions, reach)
        if not visible.any():
            continue
        ends = np.tile(chosen, (len(samples), 1))[valid][visible]
        origins, directions, reach = origins[visible], directions[visible], reach[visible]
        crossed = np.zeros(len(origins), dtype=bool)
        through = np.zeros_like(crossed)
        centre = centres[tris].mean(axis=0)
        depths = plane_offsets - np.einsum("ij,j->i", plane_normals, centre)
        relative_uv = np.einsum("hji,i->hj", plane_uv, centre) - hole_uv
        nearby_holes = np.flatnonzero((depths > 0) & (depths < depth_limit) &
                                      (np.hypot(*relative_uv.T) < depth_limit))
        for index in nearby_holes:
            hole, target = holes[index], hole_centres[index]
            plane = hole.plane
            cosine = np.einsum("ij,j->i", directions, plane.n)
            t = plane.depth(origins) / np.where(np.abs(cosine) > PARALLEL_LIMIT, cosine, np.nan)
            crossing = np.flatnonzero((t > 0) & (t < reach))
            crossed[crossing] = True
            points = origins[crossing] + directions[crossing] * t[crossing, None]
            inside = hole.contains(plane.uv(points), RIM_SLACK * unit)
            passing = crossing[inside]
            through[passing] = True
            if len(passing):
                distance = np.linalg.norm(ends[passing] - target, axis=1)
                nearest = np.argmin(distance)
                if distance[nearest] < distances[index]:
                    distances[index] = distance[nearest]
                    views.nearest[index] = ends[passing[nearest]]
        if crossed.any():
            views.seen[part] = int(crossed.sum())
        if through.any():
            views.through[part] = int(through.sum())
            passing_eyes = ends[through]
            views.part_eyes[part] = passing_eyes[np.argmin(np.linalg.norm(passing_eyes - centre, axis=1))]
    log(f"openings street: {len(eyes)} eyes, {len(views.seen)} parts with visible plane crossings")
    return views
