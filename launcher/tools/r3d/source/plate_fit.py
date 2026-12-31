"""Fit and score both sides of a surface on the same visible, area-weighted source rays."""
from dataclasses import dataclass, replace

import numpy as np

from r3d import face_fit
from r3d.cards import PROBE_WEIGHT_FLOOR
from r3d.cards.choose import traced_probes
from r3d.geometry import barycentric, face_normals, nearest_triangles, triangle_areas, triangle_search
from r3d.light import LIGHT_GAMMA, face_sample_points
from r3d.source import pictures

# Every sample is traced to thousands of eyes. This many resolve a 32nd of a panel's width and height.
SAMPLES = 1024
# Above this many faces, trace the repaired surface once in a BVH.
DIRECT_FACES = 128


def _squares(target, hit, drawn):
    """A missing surface loses the full display range, even in shadow."""
    square = np.full(len(hit), 255. ** 2)
    square[hit] = np.mean((target[hit].astype(float) - drawn) ** 2, axis=1)
    return square


def rms(target, weight, hit, drawn):
    return _root(np.average(_squares(target, hit, drawn), weights=weight))


def _root(square):
    return round(float(np.sqrt(square)), 10)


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
        double = np.array([name in src.double_sided for name in src.names])[src.tri_m[rows[self.face[i]]]]
        lit = light(self.points[i], self.normals[i] * (1 - 2 * (pair % 2))[:, None], rgb[i], double)
        return lit[inverse.ravel()]

    def hits(self, points, faces, double, mask=None):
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
            if mask is not None:
                from r3d.cards.emit import QUAD_CORNERS, UV_SCALE

                size = np.array(mask.shape[::-1])
                uv = bary @ QUAD_CORNERS[faces[i]] * (size - 1 / UV_SCALE)
                u, v = np.clip(uv.astype(int), 0, size - 1).T
                inside &= mask[v, u]
            j = rows[inside]
            face[j], z[j], weights[j], front[j] = i, at[j], bary[inside], den[j] < 0
        return face, weights, front

    def drawn(self, points, rgb, faces, double, mask=None):
        """Which rays hit, with the distance and the colour of each hit."""
        if len(faces) > DIRECT_FACES or np.ndim(double):
            from r3d.leaks import FrontQuery

            solid = np.broadcast_to(double, len(faces)).copy()
            hit, distance, face = FrontQuery(points, faces, solid).first_hits(self.eye, self.direction)
            direction = self.direction[hit]
            where = self.eye[hit] + direction * distance[hit, None]
            face = face[hit]
            bary = barycentric(points[faces[face]], where)
            front = (face_normals(points, faces)[0][face] * direction).sum(axis=1) < 0
            return hit, distance[hit], _interpolate(rgb, faces, face, bary, front)
        face, bary, front = self.hits(points, faces, double, mask)
        hit = face >= 0
        where = np.einsum("ij,ijk->ik", bary[hit], points[faces[face[hit]]])
        distance = np.linalg.norm(where - self.eye[hit], axis=1)
        return hit, distance, _interpolate(rgb, faces, face[hit], bary[hit], front[hit])

    def loss(self, target, points, rgb, faces, double, mask=None):
        hit, _, colours = self.drawn(points, rgb, faces, double, mask)
        return rms(target, self.weight, hit, colours)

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


class Beside:
    """The rays to neighbouring source rows that a removed face draws today. They join the score of the rows it was
    removed for, so losing a neighbour costs as much as any other miss."""

    def __init__(self, samples, src, rows, light, mesh, remove, rest, double, focal):
        p, c, t, _ = mesh
        self.focal = focal
        near, was = self._drawn(samples, p, c, t[remove], double)
        behind, then = self._drawn(samples, p, c, t[rest], double)
        use = np.isfinite(near) & (near <= behind)
        rays = ("index", "eye", "direction", "weight", "front")
        self.samples = samples = replace(samples, **{name: getattr(samples, name)[use] for name in rays})
        self.near, self.behind, self.then = near[use], behind[use], then[use]
        self.target = samples.colours(src, rows, light) if use.any() else np.empty((0, 3))
        self.before = _squares(self.target, np.ones(len(self.target), bool), was[use])

    @staticmethod
    def _drawn(samples, *mesh):
        distance, colours = np.full(len(samples.eye), np.inf), np.zeros((len(samples.eye), 3))
        hit, distance[hit], colours[hit] = samples.drawn(*mesh)
        return distance, colours

    def join(self, own, before, after, points, colours, faces, double):
        """The weight and both errors of the `own` samples and these rays together."""
        if not len(self.near):
            return own.sum(), before, after
        at, colour = self._drawn(self.samples, points, colours, faces, double)
        colour = np.where((at <= self.behind)[:, None], colour, self.then)
        hit = np.isfinite(np.minimum(at, self.behind))
        rays = _squares(self.target, hit, colour[hit])
        # The outline may end within a pixel of the old edge. A ray lost there keeps its old error.
        where = self.samples.eye + self.samples.direction * self.near[:, None]
        past = nearest_triangles(where, triangle_search(points[faces]))[2]
        rays = np.where(hit | (past > self.near / self.focal), rays, self.before)
        weight, beside = own.sum(), self.samples.weight
        total = weight + beside.sum()
        return (total, _root((weight * before ** 2 + beside @ self.before) / total),
                _root((weight * after ** 2 + beside @ rays) / total))


def visible(p, tris, double, views, query):
    """The card fitter's visibility and weight, with both probe sets; each seeing eye votes once on typical depth."""
    area = triangle_areas(p, tris)
    if not area.any():
        return
    # Equal-area strata across the group also bound the cost of meshes with many tiny faces.
    counts = np.diff(np.rint(np.r_[0., area.cumsum()] * (SAMPLES / area.sum()))).astype(int)
    face, bary, _, points, _ = face_sample_points(p, tris, area, counts)
    area = np.full(len(face), area.sum() / SAMPLES)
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


def repair_price(repair, doubles, views, query, src, light, shade):
    """Projected squared error removed per drawn triangle, using the same source light as the offers."""
    from r3d.simplify import join_passes

    if repair is None:
        return 0.
    parts, before, after, cost = repair
    owners, materials = parts.T
    rows = np.flatnonzero(np.isin(src.tri_o * len(src.names) + src.tri_m, owners * len(src.names) + materials))
    samples = visible(src.p, src.tri_v[rows], np.isin(src.tri_m[rows], doubles), views, query)
    if samples is None:
        return 0.
    target = samples.colours(src, rows, light)

    def loss(meshes):
        points, colours, faces, materials = join_passes(meshes)
        if not len(faces):
            return 255. ** 2
        if shade:
            (points, colours, faces, materials), _ = shade(points, colours, faces, materials)
        both = np.isin(materials, doubles)
        return samples.loss(target, points, colours, faces, both if both.any() else False) ** 2

    return max(0., (loss(before) - loss(after)) * samples.weight.sum() / cost)
