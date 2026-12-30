"""Fit and score both sides of a surface on the same visible, area-weighted source rays."""
from dataclasses import dataclass

import numpy as np

from r3d import face_fit
from r3d.cards import PROBE_WEIGHT_FLOOR
from r3d.cards.choose import traced_probes
from r3d.geometry import barycentric, face_normals, triangle_areas
from r3d.light import LIGHT_GAMMA, face_sample_points
from r3d.source import pictures

SAMPLES = 1024


def rms(target, weight, hit, drawn):
    """A missing surface loses the full display range, even in shadow."""
    square = np.full(len(hit), 255. ** 2)
    square[hit] = np.mean((target[hit].astype(float) - drawn) ** 2, axis=1)
    return round(float(np.sqrt(np.average(square, weights=weight))), 10)


def _interpolate(rgb, faces, face, bary, front):
    colours = rgb[faces[face]]
    if rgb.shape[1] == 6:
        colours = np.where(front[:, None, None], colours[:, :, :3], colours[:, :, 3:])
    return np.einsum("ij,ijk->ik", bary, colours)


@dataclass
class Samples:
    face: np.ndarray
    bary: np.ndarray
    points: np.ndarray
    normals: np.ndarray
    area: np.ndarray
    index: np.ndarray
    eye: np.ndarray
    direction: np.ndarray
    weight: np.ndarray
    front: np.ndarray
    depth: float

    def colours(self, src, rows, light):
        rgb, _ = pictures._seen(src, rows, self.face[None], self.bary[None], np.median(self.area))
        if light is None:
            return 255 * np.clip(rgb[self.index], 0, 1) ** (1 / LIGHT_GAMMA)
        # Light each sample once per side, however many eyes see it.
        pair, inverse = np.unique(2 * self.index + ~self.front, return_inverse=True)
        i = pair // 2
        lit = light(self.points[i], self.normals[i] * (1 - 2 * (pair % 2))[:, None], rgb[i])
        return lit[inverse.ravel()]

    def hits(self, points, faces, double):
        """Nearest hit per ray on a small candidate, without building a ray scene for every rectangle."""
        z = np.full(len(self.eye), np.inf)
        face = np.full(len(z), -1)
        weights = np.zeros_like(self.direction)
        front = np.zeros(len(z), bool)
        for i, t in enumerate(points[faces]):
            n = np.cross(t[1] - t[0], t[2] - t[0])
            den = self.direction @ n
            at = ((t[0] - self.eye) @ n) / np.where(den == 0, 1, den)
            rows = np.flatnonzero(((den < 0) | (double & (den > 0))) & (at > 0) & (at < z))
            if not len(rows):
                continue
            p = self.eye[rows] + self.direction[rows] * at[rows, None]
            bary = barycentric(np.broadcast_to(t, (len(p), 3, 3)), p)
            inside = bary.min(axis=1) >= -1e-7
            j = rows[inside]
            face[j], z[j], weights[j], front[j] = i, at[j], bary[inside], den[j] < 0
        return face, weights, front

    def loss(self, target, points, rgb, faces, double):
        face, bary, front = self.hits(points, faces, double)
        hit = face >= 0
        drawn = _interpolate(rgb, faces, face[hit], bary[hit], front[hit])
        return rms(target, self.weight, hit, drawn)

    def fit(self, target, points, faces, double):
        face, bary, front = self.hits(points, faces, double)
        hit = face >= 0
        colours = []
        for side in (True, False) if double else (True,):
            use = hit & (front == side)
            if use.any():
                colours.append(face_fit.vertex_colours(len(points), faces, face[use], bary[use], self.weight[use],
                                                       target[use]))
            else:
                colours.append(None)
        fallback = next((c for c in colours if c is not None), np.zeros((len(points), 3), int))
        rgb = np.hstack([fallback if c is None else c for c in colours])
        drawn = _interpolate(rgb, faces, face[hit], bary[hit], front[hit])
        return rgb, rms(target, self.weight, hit, drawn)


def visible(p, tris, double, views, query, *, limit=False):
    """The card fitter's visibility and weight, with both probe sets; each seeing eye votes once on typical depth."""
    area = triangle_areas(p, tris)
    if not area.any():
        return
    share = SAMPLES * area / area.sum()
    counts = (np.diff(np.rint(np.r_[0, np.cumsum(share)])) if limit else np.where(area > 0, np.maximum(2, np.ceil(share)), 0))
    face, bary, area, points, _ = face_sample_points(p, tris, area, counts.astype(int))
    normals = face_normals(p, tris)[0][face]
    both = np.broadcast_to(double, len(tris))[face]
    near = PROBE_WEIGHT_FLOOR * views.record['spacing']
    batches = []
    for i, z, eye, direction, _, _, _, _, seen in traced_probes(
            points, [*views.training, *views.held_out], views.face_lens, query):
        front = (direction * normals[i]).sum(axis=1) < 0
        use = seen & (front | both[i])
        if use.any():
            j = i[use]
            weight = area[j] / np.maximum(z[use], near) ** 2
            batches.append((j, eye[use], direction[use], weight, front[use]))
    if not batches:
        return
    index, eye, direction, weight, front = map(np.concatenate, zip(*batches))
    depth = np.median(np.linalg.norm(np.unique(eye, axis=0) - points.mean(axis=0), axis=1))
    return Samples(face, bary, points, normals, area, index, eye, direction, weight, front, depth)


def repair_price(repair, doubles, views, query):
    """RMS removed per drawn triangle on the last paid pass, using its colours before the final relight."""
    from r3d.leaks import FrontQuery
    from r3d.simplify import join_passes

    if repair is None:
        return 0.
    (p, rgb, t, mat), before, after, cost = repair
    samples = visible(p, t, np.isin(mat, doubles), views, query, limit=True)
    if samples is None:
        return 0.
    i = samples.index
    target = _interpolate(rgb, t, samples.face[i], samples.bary[i], samples.front)

    def loss(meshes):
        points, colours, faces, materials = join_passes(meshes)
        hit, distance, face = FrontQuery(points, faces, np.isin(materials, doubles)).first_hits(
            samples.eye, samples.direction)
        direction = samples.direction[hit]
        where = samples.eye[hit] + direction * distance[hit, None]
        bary = barycentric(points[faces[face[hit]]], where)
        front = (face_normals(points, faces)[0][face[hit]] * direction).sum(axis=1) < 0
        drawn = _interpolate(colours, faces, face[hit], bary, front)
        return rms(target, samples.weight, hit, drawn)

    return max(0., (loss(before) - loss(after)) / cost)
