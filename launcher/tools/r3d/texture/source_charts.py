"""A baked mesh's texture charts, cut from its source's own UV layout, so a surface of any shape keeps its mapping.

A chart is one material and one UV per vertex of its cluster. A triangle takes the piece of the source's UV layout
nearest its centre, and each corner the UV of that piece's surface nearest it, or of the triangle's own source plane
where a UV seam lies between. Triangles whose shared corners agree share a chart; at a UV seam, a repeat's jump or
another material they need the cluster's next one. Those left over, and those whose texels lie past the textures'
`fill` (texture_settings.py) from the source's, draw plain; the levels cut clusters until none is left over
(filling()). Reading attributes back off the source after simplification is
Cignoni et al. 1998's. The LUVS entry they go in belongs to uv_transfer.py."""
from typing import NamedTuple

import numpy as np

from r3d import log
from r3d.geometry import (TriangleSearch, barycentric, corner_edges, face_normals, nearest_triangles, triangle_search,
                          weld_map)
from r3d.mesh_asset import LOD_NONE
from r3d.texture import held_pages, texture_asset
from r3d.texture.texture_settings import FILL_SHARE
from r3d.texture.uv_transfer import (CHARTS, INT16, MATERIALS_MAX, NONE, PLAIN, TYPE, UV_SHIFT, Luvs,
                                     drawn_tint, matched, name_for_mesh, pack_luvs, texel_uvs, texture_name)

# Barycentric points inside a triangle; uneven, so a corner off by whole sides is seen at most of the points.
SAMPLES = np.array([[0.61, 0.23, 0.16], [0.16, 0.61, 0.23], [0.23, 0.16, 0.61], [0.43, 0.38, 0.19], [0.19, 0.43, 0.38],
                    [0.38, 0.19, 0.43], [0.35, 0.33, 0.32]])
# Texels off a triangle's source's below which its samples alone show its UVs are right.
SURE_TEXELS = 2.0
# A corner_uvs() triangle that draws plain.
UNMAPPED = -1
# Stored units (1/16 texel) two pieces' UVs at one vertex may differ by and still share a chart: one texel.
JOIN = 1 << UV_SHIFT
# The least sine between two edges of a source triangle that spans an area, in float64.
SLIVER = 1e-6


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
    points, tris = np.asarray(source.p, dtype=np.float64), np.asarray(source.tri_v)
    corners = points[tris]
    _, piece = connected_components(graph, directed=False)
    texels = texel_uvs(source, size)
    sides = np.linalg.norm(corners[:, 1:] - corners[:, :1], axis=2)
    spans = 2 * face_normals(points, tris)[1] > SLIVER * sides.prod(axis=1)
    return SourceLayout(triangle_search(corners[spans]), texels[spans], piece[spans], material[spans], size)


def _plane_uvs(points, corners, uv):
    """Each point's UV on its own triangle's plane, past the triangle's edges too."""
    return np.einsum("nk,nkc->nc", barycentric(corners, points), uv)


def _texels_off(corners, uv, layout):
    """Each triangle's median distance in texels, over SAMPLES, from its UVs to those of the source surface nearest."""
    at = np.einsum("sk,nkc->nsc", SAMPLES, corners)
    under = nearest_triangles(at.reshape(-1, 3), layout.search)[0]
    wanted = _plane_uvs(at.reshape(-1, 3), layout.search.corners[under], layout.texels[under]).reshape(*at.shape[:2], 2)
    off = np.einsum("sk,nkd->nsd", SAMPLES, uv) - wanted
    return np.median(np.linalg.norm(off - np.rint(off / layout.size) * layout.size, axis=2), axis=1)


def _holds(corners, uv, beside, layout, limit):
    """Whether each triangle's UVs lie within `limit` texels of its source's. Past SURE_TEXELS they must also keep every
    corner within half a side of `beside`, its UV on the source plane under the middle: a corner off by whole sides
    wraps the texture round so often that its samples can look near."""
    off = _texels_off(corners, uv, layout)
    whole = (np.abs(uv - beside) < layout.size / 2).all(axis=(1, 2))
    return (off <= limit) & (whole | (off <= SURE_TEXELS))


def corner_uvs(points, tris, layout, limit=None):
    """The CornerUvs of the triangles `tris` over `points`, in the source's frame, unmapped past `limit` texels off,
    FILL_SHARE of a texture without one."""
    limit = layout.size * FILL_SHARE if limit is None else limit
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
    return CornerUvs(uv, np.where(_holds(corners, uv, beside, layout, limit), layout.material[near], UNMAPPED))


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


def cluster_charts(tris, uv, material, area, vertices, side, page_sides=(), first_page=NONE):
    """(code per triangle, [(material, stored UVs)]) of one cluster: `tris` index its `vertices` vertices, `uv` are
    stored units and `side` a texture side in them. Each chart takes the material with the most area left, its largest
    triangles first, and grows over the vertices it holds before it starts elsewhere. Materials from `first_page` on are
    picture pages (held_pages.py), each `page_sides` long in stored units, which take their charts first."""
    codes, charts = np.full(len(tris), PLAIN, dtype=np.uint8), []
    while len(charts) < CHARTS:
        left = (codes == PLAIN) & (material != NONE) & (area > 0)
        if not left.any():
            break
        paged = left & (material >= first_page)
        left = paged if paged.any() else left
        chosen = int(np.bincount(material[left], area[left]).argmax())
        chart = _Chart(vertices, side if chosen < first_page else page_sides[chosen - first_page])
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


def local_codes(tris, material, uv, area, side, page_sides=(), first_page=NONE):
    """cluster_charts()'s code per triangle of one cluster, `tris` any vertex numbers."""
    vertices, local = np.unique(tris, return_inverse=True)
    return cluster_charts(local.reshape(-1, 3), uv, np.asarray(material), area, len(vertices), side,
                          page_sides=page_sides, first_page=first_page)[0]


def chart_parts(tris, material, uv, area, side, page_sides=(), first_page=NONE):
    """The rows of one cluster in the parts whose charts draw every triangle that has a material and spans an area, but
    for those no chart can store."""
    def parts(rows):
        codes = local_codes(tris[rows], material[rows], uv[rows], area[rows], side, page_sides=page_sides,
                            first_page=first_page)
        drawn = (codes != PLAIN) | (material[rows] == NONE) | (area[rows] == 0)
        if drawn.all() or not (codes != PLAIN).any():
            return [rows]
        return parts(rows[drawn]) + parts(rows[~drawn])

    return parts(np.arange(len(tris)))


def textured_materials(source, patterns):
    """The source materials with a texture that match `patterns`."""
    textured = [i for i, texture in enumerate(source.textures) if texture is not None] if patterns else []
    names = [source.names[i] for i in textured]
    for pattern in patterns:
        if not matched(names, [pattern]):
            raise ValueError(f"no textured source material matches {pattern!r}")
    return [textured[k] for k in matched(names, patterns)]


def _mapped(points, tris, layout, material_ids, limit):
    """(index into `material_ids` or NONE, corner UVs in stored units) of each triangle."""
    corners = corner_uvs(points, tris, layout, limit)
    slot = np.full(max(0, layout.material.max(), *material_ids) + 1, NONE)
    slot[list(material_ids)] = np.arange(len(material_ids))
    material = np.where(corners.material == UNMAPPED, NONE, slot[corners.material])
    uv = np.where((material != NONE)[:, None, None], corners.uv, 0.0)
    return material, np.rint(uv * (1 << UV_SHIFT)).astype(np.int64)


def filling(source, textures):
    """What cuts clusters for `textures` (texture_settings): called with points in the source's frame and the clusters'
    triangles over them, it returns each one's chart_parts()."""
    layout, chosen = source_layout(source, textures.size), textured_materials(source, textures.materials)

    def parts_of(points, clusters):
        if not clusters:
            return []
        tris, ends = np.concatenate(clusters), np.cumsum([len(cluster) for cluster in clusters])[:-1]
        material, uv = _mapped(points, tris, layout, chosen, textures.fill)
        rows = (np.split(each, ends) for each in (tris, material, uv, face_normals(points, tris)[1]))
        return [chart_parts(*cluster, textures.size << UV_SHIFT) for cluster in zip(*rows, strict=True)]

    return parts_of


def source_luvs(mesh, layout, material_ids, pages=None, limit=None):
    """The Luvs of `mesh` (lit_mesh.read_lit_mesh's) over its source's `layout`, in the bake's frame, for source
    materials `material_ids`, plain past `limit` (corner_uvs()). `pages` is held_pages.match()'s (page, UVs) per
    triangle, its pages numbered as the materials after those, and each
    page's side in stored units."""
    material_count = len(material_ids) + (0 if pages is None else pages[0].max(initial=-1) + 1)
    if material_count > MATERIALS_MAX:
        raise ValueError(f"{material_count} textured materials; LUVS holds {MATERIALS_MAX}")
    points, tris = np.asarray(mesh.pos, dtype=np.float64) / float(mesh.position_scale), np.asarray(mesh.tris)
    material, uv = np.full(len(tris), NONE), np.zeros((len(tris), 3, 2), dtype=np.int64)
    if material_ids:
        material, uv = _mapped(points, tris, layout, material_ids, limit)
    if pages is not None:
        paged = pages[0] >= 0
        material = np.where(paged, len(material_ids) + pages[0], material)
        uv = np.where(paged[:, None, None], pages[1], uv)
    side = 0 if layout is None else layout.size << UV_SHIFT
    area = face_normals(points, tris)[1]
    uvs, uv_count = [np.zeros((len(points), 2), dtype=np.int16)], len(points)
    shifts = np.zeros(len(mesh.clusters), dtype=np.int32)
    materials = np.full((len(mesh.clusters), CHARTS), NONE, dtype=np.uint8)
    codes = np.full(len(tris), PLAIN, dtype=np.uint8)
    for c, (vb, vc, tb, tc, *_box) in enumerate(mesh.clusters):
        own = slice(tb, tb + tc)
        codes[own], charts = cluster_charts(tris[own] - vb, uv[own], material[own], area[own], vc, side,
                                            *(((), NONE) if pages is None else (pages[2], len(material_ids))))
        for number, (chosen, stored) in enumerate(charts):
            materials[c, number] = chosen
            if number == 0:
                uvs[0][vb:vb + vc] = stored
            else:
                shifts[c] = uv_count - vb
                uvs.append(stored.astype(np.int16))
                uv_count += vc
    left = (codes == PLAIN) & (material != NONE) & (area > 0)
    if left.any():
        log(f"textures: {left.sum()} triangles, {area[left].sum() / area.sum():.2%} of the mesh, draw plain: their "
            f"clusters hold {CHARTS} other charts")
    return Luvs(np.concatenate(uvs), shifts, materials, codes, len(points), int(material_count))


def _used_pages(mesh, held):
    """(the LTEX entries of `held` (held_pages.Hold) that `mesh` draws, held_pages.match()'s numbered over them and their
    sides in stored units)."""
    page, uv = held_pages.match(held, mesh.pos, mesh.tris)
    used = np.unique(page[page >= 0])
    number = np.full(len(held.pages) + 1, -1)
    number[used] = np.arange(len(used))
    drawn = [held.pages[k] for k in used]
    return drawn, (number[page], uv, held_pages.page_sides(drawn))


def _check_pictures(mesh, mesh_id, codes, page):
    """Raise where a triangle on a picture `page` draws plain, or a coarser level takes its place."""
    counts = [cluster[3] for cluster in mesh.clusters]
    paged = (page >= 0) & (face_normals(np.asarray(mesh.pos), np.asarray(mesh.tris))[1] > 0)
    left = [parent != LOD_NONE for _, parent in mesh.lod or [(LOD_NONE, LOD_NONE)] * len(counts)]
    for wrong, what in ((paged & (codes == PLAIN), "draw plain"),
                        (paged & np.repeat(left, counts), "give way to a coarser level")):
        if wrong.any():
            clusters = np.unique(np.repeat(np.arange(len(counts)), counts)[wrong])
            raise ValueError(f"{mesh_id}: {np.count_nonzero(wrong)} picture triangles {what}, on pages "
                             f"{np.unique(page[wrong]).tolist()}, in clusters {clusters.tolist()}")


def source_entries(mesh, mesh_id, source, layout, patterns, pages=None, limit=None):
    """The pack rows (name, type, bytes) texturing `mesh_id` over `source` and its `layout`: one LTEX per source
    material matching `patterns` that has a texture, those of the picture `pages` (held_pages.Hold) it draws, and the
    mesh's LUVS. `limit` is corner_uvs()'s."""
    entries, matches = ([], None) if pages is None else _used_pages(mesh, pages)
    chosen = textured_materials(source, patterns)
    if not chosen and not entries:
        return []
    luvs = source_luvs(mesh, layout, chosen, matches, limit)
    if matches is not None:
        _check_pictures(mesh, mesh_id, luvs.codes, matches[0])
    rows = [(texture_name(mesh_id, k), texture_asset.TYPE,
             texture_asset.pack_ltex(texture_asset.material_texture(source.textures[i].levels[0], layout.size,
                                                                    drawn_tint(mesh, luvs, k))))
            for k, i in enumerate(chosen)]
    rows += [(texture_name(mesh_id, len(chosen) + k), texture_asset.TYPE, entry) for k, entry in enumerate(entries)]
    return rows + [(name_for_mesh(mesh_id), TYPE, pack_luvs(luvs))]
