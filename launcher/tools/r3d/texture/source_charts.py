"""A baked mesh's texture charts, cut from its source's own UV layout, so a surface of any shape keeps its mapping.

A chart is one material and one UV per vertex of its cluster. A triangle takes the piece of the source's UV layout
nearest its centre, and each corner the UV of that piece's surface nearest it, or of the triangle's own source plane
where a UV seam lies between. Triangles whose shared corners agree share a chart; at a UV seam, a repeat's jump or
another material they need the cluster's next one. Those left over, and those whose texels lie past ERROR_LIMIT from
the source's, draw plain. Reading attributes back off the source after simplification is Cignoni et al. 1998's. The
LUVS entry they go in belongs to uv_transfer.py."""
from typing import NamedTuple

import numpy as np

from r3d.geometry import TriangleSearch, corner_edges, face_normals, nearest_triangles, triangle_search, weld_map
from r3d.texture import texture_asset
from r3d.texture.uv_transfer import (CHARTS, INT16, MATERIALS_MAX, NONE, PLAIN, TYPE, UV_SHIFT, Luvs, drawn_tint,
                                     matched, name_for_mesh, pack_luvs, texel_uvs, texture_name)

# Texels a triangle's drawn UVs may lie from its source's, the median over SAMPLES.
ERROR_LIMIT = 4.0
# Barycentric points inside a triangle; uneven, so a corner whole sides off shows at most of them.
SAMPLES = np.array([[0.61, 0.23, 0.16], [0.16, 0.61, 0.23], [0.23, 0.16, 0.61], [0.43, 0.38, 0.19], [0.19, 0.43, 0.38],
                    [0.38, 0.19, 0.43], [0.35, 0.33, 0.32]])
# A corner_uvs() triangle that draws plain.
UNMAPPED = -1
# Stored units (1/16 texel) two pieces' UVs at one vertex may differ by and still share a chart: one texel.
JOIN = 1 << UV_SHIFT


class SourceLayout(NamedTuple):
    """A source's triangles that span an area: its rows are not the source's own."""

    search: TriangleSearch
    texels: np.ndarray    # (triangles, 3, 2) corner UVs in texels
    piece: np.ndarray     # (triangles,) the connected piece of the UV layout each lies in
    material: np.ndarray  # (triangles,) source material
    size: int             # texels a texture side


class CornerUvs(NamedTuple):
    uv: np.ndarray        # (triangles, 3, 2) texels
    material: np.ndarray  # (triangles,) source material, or UNMAPPED


def source_layout(source, size):
    """The layout of `source` (mesh_source.load_source's): triangles sharing an edge, its UVs and a material are in
    one piece. Triangles without area are left out: they hold no point and no UV."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    material, count = np.asarray(source.tri_m), len(source.tri_v)
    point = weld_map(np.asarray(source.p), None)[1][np.asarray(source.tri_v)]
    uv = weld_map(np.asarray(source.uv), None)[1][np.asarray(source.tri_t)]
    _, corner = np.unique(np.stack([point, uv], axis=-1).reshape(-1, 2), axis=0, return_inverse=True)
    edges = np.sort(corner_edges(corner.reshape(-1, 3)), axis=1)
    keys = np.column_stack([edges, np.tile(material, 3)])
    owner = np.tile(np.arange(count), 3)
    order = np.lexsort(keys.T)
    same = (keys[order][1:] == keys[order][:-1]).all(axis=1)
    pairs = owner[order][1:][same], owner[order][:-1][same]
    graph = coo_matrix((np.ones(len(pairs[0]), dtype=bool), pairs), shape=(count, count))
    corners = np.asarray(source.p, dtype=np.float64)[np.asarray(source.tri_v)]
    _, piece = connected_components(graph, directed=False)
    texels = texel_uvs(source, size)
    spans = np.isfinite(_gradients(corners, texels)).all(axis=(1, 2))
    return SourceLayout(triangle_search(corners[spans]), texels[spans], piece[spans], material[spans], size)


# The least sine squared between two edges that still span an area, in float64.
SLIVER = 1e-12


def _gradients(corners, uv):
    """Each triangle's texels per unit along space's axes, (n, 2, 3); NaN for one without area."""
    edges = np.stack([corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]], axis=1)
    steps = np.stack([uv[:, 1] - uv[:, 0], uv[:, 2] - uv[:, 0]], axis=1)
    gram = np.einsum("nik,njk->nij", edges, edges)
    a, b, c = gram[:, 0, 0], gram[:, 0, 1], gram[:, 1, 1]
    det = a * c - b * b
    det = np.where(det > SLIVER * a * c, det, np.nan)
    inverse = np.stack([np.stack([c, -b], axis=1), np.stack([-b, a], axis=1)], axis=1) / det[:, None, None]
    return np.einsum("nic,nij,njk->nck", steps, inverse, edges)


def _plane_uvs(points, corners, uv):
    """Each point's UV on its own triangle's plane, past the triangle's edges too."""
    return uv[:, 0] + np.einsum("nck,nk->nc", _gradients(corners, uv), points - corners[:, 0])


def _texels_off(corners, uv, layout):
    """Each triangle's median distance in texels, over SAMPLES, from its UVs to those of the source surface nearest."""
    at = np.einsum("sk,nkc->nsc", SAMPLES, corners)
    under = nearest_triangles(at.reshape(-1, 3), layout.search)[0]
    wanted = _plane_uvs(at.reshape(-1, 3), layout.search.corners[under], layout.texels[under]).reshape(*at.shape[:2], 2)
    off = np.einsum("sk,nkd->nsd", SAMPLES, uv) - wanted
    return np.median(np.linalg.norm(off - np.rint(off / layout.size) * layout.size, axis=2), axis=1)


def corner_uvs(points, tris, layout, limit=ERROR_LIMIT):
    """The CornerUvs of the triangles `tris` over `points`, in the source's frame."""
    corners = points[tris]
    near = nearest_triangles(corners.mean(axis=1), layout.search)[0]
    wanted = np.column_stack([np.repeat(layout.piece[near], 3), tris.ravel()])
    asked, back = np.unique(wanted, axis=0, return_inverse=True)
    found = np.zeros((len(asked), 2))
    members = np.argsort(layout.piece, kind="stable")
    first = np.searchsorted(layout.piece[members], np.arange(layout.piece.max() + 2))
    for rows in np.split(np.arange(len(asked)), np.flatnonzero(np.diff(asked[:, 0])) + 1):
        piece = asked[rows[0], 0]
        own = members[first[piece]:first[piece + 1]]
        at = points[asked[rows, 1]]
        under = own[nearest_triangles(at, triangle_search(layout.search.corners[own]))[0]]
        found[rows] = _plane_uvs(at, layout.search.corners[under], layout.texels[under])
    uv = found[back.ravel()].reshape(-1, 3, 2)
    under, texels = layout.search.corners[near], layout.texels[near]
    beside = np.stack([_plane_uvs(corners[:, k], under, texels) for k in range(3)], axis=1)
    moved = uv - np.rint((uv - beside) / layout.size) * layout.size
    # A corner across a seam leaves the triangle's middle on the wrong texels until it comes whole sides back. A seam
    # may jump a fraction of one, so that corner reads its triangle's own source plane instead.
    straight, across = (np.linalg.norm((each - beside).mean(axis=1), axis=1) for each in (uv, moved))
    crossed = (across < straight)[:, None] & (moved != uv).any(axis=2)
    uv = np.where(crossed[:, :, None], beside, uv)
    return CornerUvs(uv, np.where(_texels_off(corners, uv, layout) <= limit, layout.material[near], UNMAPPED))


class _Chart:
    """One material's UV per vertex of a cluster, grown a triangle at a time."""

    def __init__(self, vertices, side):
        self.uv = np.zeros((vertices, 2), dtype=np.int64)
        self.held = np.zeros(vertices, dtype=bool)
        self.side = side

    def takes(self, tri, uv):
        """Whether the triangle `tri` joins with corner UVs `uv`, moved by whole sides: they agree at every corner the
        chart holds and the whole still fits int16."""
        held = self.held[tri]
        if held.any():
            k = int(held.argmax())
            uv = uv + np.rint((self.uv[tri[k]] - uv[k]) / self.side).astype(np.int64) * self.side
            if np.abs(self.uv[tri] - uv)[held].max() > JOIN:
                return False
        every = np.concatenate([self.uv[self.held], uv])
        if (np.ptp(every, axis=0) > INT16.max - INT16.min - self.side).any():
            return False
        new = tri[~held]
        self.uv[new] = uv[~held]
        self.held[new] = True
        return True

    def stored(self):
        """The UVs, whole sides dropped so they centre on 0: the texture repeats, so they draw the same."""
        own = self.uv[self.held]
        middle = (own.min(axis=0) + own.max(axis=0)) / 2
        return np.where(self.held[:, None], self.uv - np.rint(middle / self.side).astype(np.int64) * self.side, 0)


def cluster_charts(tris, uv, material, area, vertices, side):
    """(code per triangle, [(material, stored UVs)]) of one cluster: `tris` index its `vertices` vertices, `uv` are
    stored units and `side` a texture side in them. Each chart takes the material with the most area left, its largest
    triangles first, and grows over the vertices it holds before it starts elsewhere."""
    codes, charts = np.full(len(tris), PLAIN, dtype=np.uint8), []
    while len(charts) < CHARTS:
        left = (codes == PLAIN) & (material != NONE) & (area > 0)
        if not left.any():
            break
        chosen = int(np.bincount(material[left], area[left]).argmax())
        chart = _Chart(vertices, side)
        waiting = sorted(np.flatnonzero(left & (material == chosen)), key=lambda t: -area[t])
        while waiting:
            t = waiting.pop(next((i for i, t in enumerate(waiting) if chart.held[tris[t]].any()), 0))
            if chart.takes(tris[t], uv[t]):
                codes[t] = len(charts) + 1
        if chart.held.any():
            charts.append((chosen, chart.stored()))
        else:
            material = np.where(material == chosen, NONE, material)
    return codes, charts


def source_luvs(mesh, layout, material_ids, limit=ERROR_LIMIT):
    """The Luvs of `mesh` (lit_mesh.read_lit_mesh's) over its source's `layout`, in the bake's frame, for source
    materials `material_ids`."""
    if len(material_ids) > MATERIALS_MAX:
        raise ValueError(f"{len(material_ids)} textured materials; LUVS holds {MATERIALS_MAX}")
    points, tris = np.asarray(mesh.pos, dtype=np.float64) / float(mesh.position_scale), np.asarray(mesh.tris)
    corners = corner_uvs(points, tris, layout, limit)
    slot = np.full(max(layout.material.max(), *material_ids) + 1, NONE)
    slot[list(material_ids)] = np.arange(len(material_ids))
    material = np.where(corners.material == UNMAPPED, NONE, slot[corners.material])
    uv = np.rint(np.where((material != NONE)[:, None, None], corners.uv, 0.0) * (1 << UV_SHIFT)).astype(np.int64)
    area = face_normals(points, tris)[1]
    uvs, uv_count = [np.zeros((len(points), 2), dtype=np.int16)], len(points)
    shifts = np.zeros(len(mesh.clusters), dtype=np.int32)
    materials = np.full((len(mesh.clusters), CHARTS), NONE, dtype=np.uint8)
    codes = np.full(len(tris), PLAIN, dtype=np.uint8)
    for c, (vb, vc, tb, tc, *_box) in enumerate(mesh.clusters):
        own = slice(tb, tb + tc)
        codes[own], charts = cluster_charts(tris[own] - vb, uv[own], material[own], area[own], vc,
                                            layout.size << UV_SHIFT)
        for number, (chosen, stored) in enumerate(charts):
            materials[c, number] = chosen
            if number == 0:
                uvs[0][vb:vb + vc] = stored
            else:
                shifts[c] = uv_count - vb
                uvs.append(stored.astype(np.int16))
                uv_count += vc
    return Luvs(np.concatenate(uvs), shifts, materials, codes, len(points), len(material_ids))


def source_entries(mesh, mesh_id, source, layout, patterns):
    """The pack rows (name, type, bytes) texturing `mesh_id` over `source` and its `layout`: one LTEX per source
    material matching `patterns` that has a texture, and the mesh's LUVS."""
    textured = [i for i, texture in enumerate(source.textures) if texture is not None]
    names = [source.names[i] for i in textured]
    for pattern in patterns:
        if not matched(names, [pattern]):
            raise ValueError(f"no textured source material matches {pattern!r}")
    chosen = [textured[k] for k in matched(names, patterns)]
    luvs = source_luvs(mesh, layout, chosen)
    rows = [(texture_name(mesh_id, k), texture_asset.TYPE,
             texture_asset.pack_ltex(texture_asset.material_texture(source.textures[i].levels[0], layout.size,
                                                                    drawn_tint(mesh, luvs, k))))
            for k, i in enumerate(chosen)]
    return rows + [(name_for_mesh(mesh_id), TYPE, pack_luvs(luvs))]
