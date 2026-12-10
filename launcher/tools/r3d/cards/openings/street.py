"""Find outdoor probe eyes and count the visible part rays through each hole."""

from collections import Counter
from dataclasses import dataclass

import numpy as np

from r3d import log
from r3d.cards.openings.holes import DEPTH, Hole
from r3d.geometry import grouped_indices, triangle_areas
from r3d.objects.object_error import part_labels
from r3d.ray_query import RayQuery
from r3d.surface_samples import area_samples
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
    through: list[Counter[int]]
    nearest: dict[int, np.ndarray]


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
        depth = plane.d0 - eyes @ plane.n
        within = np.flatnonzero((depth > 0) & (depth < DEPTH * plane.unit))
        points = eyes[within]
        outside = np.ones(len(eyes), dtype=bool)
        outside[within] = ~hole.contains(np.column_stack([points @ plane.u, points @ plane.v]))
        eyes = eyes[outside]
    up = np.column_stack([np.sin(SKY_TILT) * np.cos(SKY_AZIMUTHS),
                          np.full(len(SKY_AZIMUTHS), np.cos(SKY_TILT)),
                          np.sin(SKY_TILT) * np.sin(SKY_AZIMUTHS)])
    directions = np.vstack([[0., 1., 0.], up])
    blocked = query.blocked(np.repeat(eyes, len(directions), axis=0), np.tile(directions, (len(eyes), 1)))
    return eyes[~blocked.reshape(len(eyes), len(directions)).all(axis=1)]


def street_views(src, holes: list[Hole], eyes: np.ndarray, query: RayQuery) -> StreetViews:
    """Count visible sample rays per part and per opening, and retain each opening's nearest eye."""
    labels, _ = part_labels(src.p, src.tri_v, src.tri_o)
    views = StreetViews(labels, Counter(), [Counter() for _ in holes], {})
    if not holes or not len(eyes):
        log(f"openings street: {len(eyes)} eyes, 0 visible parts")
        return views
    unit = holes[0].plane.unit
    depth_limit = DEPTH * unit
    centres = src.p[src.tri_v].mean(axis=1)
    groups = grouped_indices(labels)
    candidates = set()
    for hole in holes:
        plane = hole.plane
        depth = plane.d0 - centres @ plane.n
        rows = np.flatnonzero((depth > 0) & (depth < depth_limit))
        points = centres[rows]
        inside = hole.contains(np.column_stack([points @ plane.u, points @ plane.v]))
        candidates.update(labels[rows[inside]])
    hole_centres = []
    for hole in holes:
        lo_u, lo_v, hi_u, hi_v = hole.box
        plane = hole.plane
        hole_centres.append((lo_u + hi_u) / 2 * plane.u + (lo_v + hi_v) / 2 * plane.v + plane.d0 * plane.n)
    distances = np.full(len(holes), np.inf)
    rng = np.random.default_rng(SEED)
    for part in sorted(candidates):
        tris = groups[part]
        if triangle_areas(src.p, src.tri_v[tris]).any():
            samples, _ = area_samples(src, tris, SAMPLES, rng)
        else:
            samples = centres[rng.choice(tris, SAMPLES)]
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
        views.seen[part] = int(visible.sum())
        ends = np.tile(chosen, (len(samples), 1))[valid][visible]
        origins, directions, reach = origins[visible], directions[visible], reach[visible]
        centre = centres[tris].mean(axis=0)
        for index, (hole, target) in enumerate(zip(holes, hole_centres)):
            plane = hole.plane
            depth = plane.d0 - centre @ plane.n
            if not (0 < depth < depth_limit and np.linalg.norm(centre - target + depth * plane.n) < depth_limit):
                continue
            cosine = directions @ plane.n
            t = (plane.d0 - origins @ plane.n) / np.where(np.abs(cosine) > PARALLEL_LIMIT, cosine, np.nan)
            crossing = np.flatnonzero((t > 0) & (t < reach))
            points = origins[crossing] + directions[crossing] * t[crossing, None]
            inside = hole.contains(np.column_stack([points @ plane.u, points @ plane.v]), RIM_SLACK * unit)
            through = ends[crossing[inside]]
            if len(through):
                views.through[index][part] = len(through)
                distance = np.linalg.norm(through - target, axis=1)
                nearest = np.argmin(distance)
                if distance[nearest] < distances[index]:
                    distances[index] = distance[nearest]
                    views.nearest[index] = through[nearest]
    log(f"openings street: {len(eyes)} eyes, {len(views.seen)} visible parts")
    return views
