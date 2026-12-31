"""Vertex colours fitted to what a simplified mesh's faces show, not to the light at its vertices alone.

A coarse mesh keeps the vertices in its source's creases, where little light falls; a face between three of them
would be black however bright the wall it stands for. Least-squares vertex baking (Kavan et al. 2011) lights
points spread over each face and solves for the vertex colours whose interpolation comes closest to them."""
import numpy as np

from r3d.geometry import face_normals, triangle_areas
from r3d.light import adaptive_sample_counts, face_sample_points

# Samples per face: one per 1 / SAMPLES_PER_MEAN_FACE of the mean face area, in these bounds.
SAMPLES_PER_MEAN_FACE = 16
MIN_SAMPLES, MAX_SAMPLES = 4, 256
# Share of a vertex's own weight that pulls it to the mean colour around it, so the solve cannot swing far past it.
PULL = 0.05


def face_points(p, normals, tris, query=None, ray_offset=0):
    """Face ids, weights, areas, points, normals and texture spacing for the fit.

    With a ray query, buried samples move to the surface along their normal, up to the face's longest edge away.
    A nearer surface behind the sample keeps it in place."""
    areas = triangle_areas(p, tris)
    positive = areas > 0
    drawn = areas[positive]
    counts = np.zeros(len(tris), dtype=int)
    counts[positive] = adaptive_sample_counts(drawn, drawn.sum() / max(drawn.size * SAMPLES_PER_MEAN_FACE, 1),
                                              MAX_SAMPLES, MIN_SAMPLES)
    face, weights, area, points, spacing = face_sample_points(p, tris, areas, counts)
    turned = np.einsum("ij,ijk->ik", weights, normals[tris[face]])
    turned /= np.maximum(np.linalg.norm(turned, axis=1, keepdims=True), 1e-30)
    if query is None:
        return face, weights, area, points, turned, spacing
    origin = points + turned * ray_offset  # where the light's rays start: clear of a surface the sample lies on

    def surface(side):
        """(distance from the sample, normal) of the first surface on that side, if it faces along the normal."""
        hit, distance, tri = query.first_hits(origin, turned * side)
        hits, facing = np.flatnonzero(hit), np.zeros_like(turned)
        facing[hits] = face_normals(query.positions, query.tris[tri[hits]])[0]
        faces_along = np.einsum("ij,ij->i", facing, turned) > 0
        return np.where(faces_along, distance + side * ray_offset, np.inf), facing

    ahead, facing = surface(1)
    reach = np.linalg.norm(p[tris] - p[np.roll(tris, 1, axis=1)], axis=2).max(axis=1)[face]
    buried = (ahead <= reach) & (ahead < surface(-1)[0])
    points[buried] += turned[buried] * ahead[buried, None]
    turned[buried] = facing[buried]
    return face, weights, area, points, turned, spacing


def vertex_colours(vertices, tris, face, weights, area, colours):
    """vertex_values() of 8-bit `colours`, as such."""
    return np.clip(np.round(vertex_values(vertices, tris, face, weights, area, colours)), 0, 255).astype(np.int64)


def vertex_values(vertices, tris, face, weights, area, values):
    """The value per vertex whose interpolation over `tris` is nearest the sample `values`, by area."""
    from scipy.sparse import csr_matrix, diags
    from scipy.sparse.linalg import splu

    sample = np.repeat(np.arange(len(face)), 3)
    spread = csr_matrix((weights.ravel(), (sample, tris[face].ravel())), shape=(len(face), vertices))
    seen = spread.T @ area
    target = spread.T @ (area[:, None] * values)
    mean = target / np.maximum(seen, 1e-30)[:, None]
    # A vertex no sample reaches belongs only to faces without area: it keeps value 0 and nothing shows it.
    pull = np.where(seen > 0, PULL * seen, 1.0)
    system = spread.T @ diags(area) @ spread + diags(pull)
    return splu(system.tocsc()).solve(target + pull[:, None] * mean)
