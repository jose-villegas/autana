"""Vertex colours fitted to what a simplified mesh's faces show, not to the light at its vertices alone.

A coarse mesh keeps the vertices in its source's creases, where little light falls; a face between three of them
would be black however bright the wall it stands for. Least-squares vertex baking (Kavan et al. 2011) lights
points spread over each face and solves for the vertex colours whose interpolation comes closest to them."""
import numpy as np

from r3d.geometry import face_normals
from r3d.light import adaptive_sample_counts, face_samples

# Samples per face: one per 1 / SAMPLES_PER_MEAN_FACE of the mean face area, in these bounds.
SAMPLES_PER_MEAN_FACE = 16
MIN_SAMPLES, MAX_SAMPLES = 4, 256
# Share of a vertex's own weight that pulls it to the mean colour around it, so the solve cannot swing far past it.
PULL = 0.05


def face_points(p, normals, tris, query):
    """(face, barycentric weights, area, points, normals) of samples spread over every face that has an area, to be
    lit as the surface they stand for. A simplified face can run inside the solid it stands for, where no light
    reaches: its sample moves out along its normal to the surface `query` finds from behind, up to the face's longest
    edge away."""
    area = face_normals(p, tris)[1]
    faces = np.flatnonzero(area > 0)
    counts = adaptive_sample_counts(area[faces], area[faces].sum() / max(len(faces) * SAMPLES_PER_MEAN_FACE, 1),
                                    MAX_SAMPLES, MIN_SAMPLES)
    face, area = np.repeat(faces, counts), np.repeat(area[faces] / counts, counts)
    weights = np.concatenate([np.empty((0, 3)), *map(face_samples, counts)])
    points, turned = (np.einsum("ij,ijk->ik", weights, rows[tris[face]]) for rows in (p, normals))
    turned /= np.maximum(np.linalg.norm(turned, axis=1, keepdims=True), 1e-30)
    hit, distance, tri = query.first_hits(points, turned)
    reach = np.linalg.norm(p[tris] - p[np.roll(tris, 1, axis=1)], axis=2).max(axis=1)[face]
    inside = np.flatnonzero(hit & (distance <= reach))
    facing = face_normals(query.positions, query.tris[tri[inside]])[0]
    behind = np.einsum("ij,ij->i", facing, turned[inside]) > 0
    inside, facing = inside[behind], facing[behind]
    points[inside] += turned[inside] * distance[inside, None]
    turned[inside] = facing
    return face, weights, area, points, turned


def vertex_colours(vertices, tris, face, weights, area, colours):
    """The colour per vertex whose interpolation over `tris` is nearest the sample `colours`, by area."""
    from scipy.sparse import csr_matrix, diags
    from scipy.sparse.linalg import splu

    sample = np.repeat(np.arange(len(face)), 3)
    spread = csr_matrix((weights.ravel(), (sample, tris[face].ravel())), shape=(len(face), vertices))
    seen = spread.T @ area
    target = spread.T @ (area[:, None] * colours)
    mean = target / np.maximum(seen, 1e-30)[:, None]
    # A vertex no sample reaches belongs only to faces without area: it keeps colour 0 and nothing shows it.
    pull = np.where(seen > 0, PULL * seen, 1.0)
    system = spread.T @ diags(area) @ spread + diags(pull)
    solved = splu(system.tocsc()).solve(target + pull[:, None] * mean)
    return np.clip(np.round(solved), 0, 255).astype(np.int64)
