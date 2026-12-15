"""LUVS v2 mesh texturing: a baked mesh's UVs, carried over from the source's, and each cluster's charts.
The layout constants belong to render/texture/r3d_texture.h.

A cluster takes up to CHARTS planar charts. Each is a textured material and the source triangle under the largest of
the cluster's triangles of that material no earlier chart took; chart 0's material is the one most of the cluster's
area lies on, the next chart's the one most of what is left lies on. Every vertex of the cluster takes a UV per chart
from that triangle's plane, so a chart's UVs agree at every vertex and a planar wall keeps the source's mapping
exactly. A triangle draws with the first chart whose material it lies on and whose plane it faces; the rest of the
cluster draws plain, so a texture ends where its material does, not at a cluster's edge."""
import dataclasses
import fnmatch

import numpy as np

from build.c_header import read_define
from r3d.geometry import closest_point_on_triangles, face_normals, nearest_triangles, triangle_search
from r3d.texture import luvs_layout, texture_asset
from r3d.texture.luvs_layout import (CHARTS, HEADER, MATERIALS_MAX, NAME_SUFFIX, NONE, OWNER, PAIR, TEXTURE_SUFFIX,
                                     TRIANGLES_PER_BYTE, VERSION, name_for_mesh, texture_name)

TYPE = texture_asset.UVS_TYPE
UV_SHIFT = read_define(OWNER, "R3D_TEXTURE_UV_SHIFT")
PLAIN = read_define(OWNER, "R3D_TEXTURE_PLAIN")
CODE_BITS = read_define(OWNER, "R3D_TEXTURE_UVS_CODE_BITS")
INT16 = np.iinfo(np.int16)
SHIFT = np.dtype(luvs_layout.SHIFT.format)
# A baked triangle takes its nearest source triangle's material, and draws textured on a chart, when their normals
# agree within this.
NORMAL_DEGREES = 10.0
NO_SOURCE = -1


@dataclasses.dataclass
class Luvs:
    uvs: np.ndarray        # (uv count, 2) int16, 1/16 texel of level 0, whole sides dropped: each vertex's on
                           # chart 0, then each cluster's vertices' on chart 1 for the clusters with one
    shifts: np.ndarray     # (clusters,) int32, a vertex's UV on its cluster's chart 1 is uvs[vertex + shift]
    materials: np.ndarray  # (clusters, CHARTS) uint8, an index into the materials or NONE; a NONE chart has none after
    codes: np.ndarray      # (triangles,) uint8, PLAIN or 1 + the chart it draws with
    vertex_count: int
    material_count: int    # its materials' LTEX entries are the mesh's siblings texture_name(mesh, 0..count-1)


def matched(names, patterns):
    """The indices of `names` matching any of `patterns`, as import tables match objects."""
    return [i for i, name in enumerate(names) if any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)]


def texel_uvs(source, size):
    """Each source triangle's corner UVs in texels of a `size` texture, v down the image as obj.Texture samples."""
    uv = np.asarray(source.uv, dtype=np.float64)[np.asarray(source.tri_t)]
    return np.stack([uv[..., 0] * size, (1.0 - uv[..., 1]) * size], axis=-1)


def plane_uv(points, corners, uv):
    """UVs of `points` projected on the plane of triangle `corners` (3, 3) with corner UVs `uv` (3, 2), by the
    barycentrics of the projection, unclamped: exact for a planar mapping, outside the triangle too. None for a
    triangle with no area."""
    e1, e2 = corners[1] - corners[0], corners[2] - corners[0]
    gram = np.array([[e1 @ e1, e1 @ e2], [e1 @ e2, e2 @ e2]])
    if abs(np.linalg.det(gram)) <= np.finfo(np.float64).eps * max(gram[0, 0] * gram[1, 1], 1.0):
        return None
    d = points - corners[0]
    st = np.linalg.solve(gram, np.stack([d @ e1, d @ e2]))
    return uv[0] + st[0][:, None] * (uv[1] - uv[0]) + st[1][:, None] * (uv[2] - uv[0])


def material_search(source):
    """A reusable nearest-triangle search and normals in the source frame."""
    points, tris = np.asarray(source.p, dtype=np.float64), np.asarray(source.tri_v)
    normals, _ = face_normals(points, tris)
    return triangle_search(points[tris]), normals


def facing_sources(centres, normals, areas, triangles, source_normal, agree):
    """Per baked triangle, the nearest source triangle to its centre facing its way, or NO_SOURCE: no further than a
    triangle of its area departs from its plane when tilted by NORMAL_DEGREES."""
    near, best = np.full(len(centres), NO_SOURCE), np.sqrt(areas) * np.tan(np.radians(NORMAL_DEGREES))
    for tree, owner, radius in triangles.groups:
        balls = tree.query_ball_point(centres, best + radius.max(), return_sorted=False)
        query = np.repeat(np.arange(len(centres)), [len(ball) for ball in balls])
        found = np.concatenate([[], *balls]).astype(int)
        keep = np.linalg.norm(centres[query] - tree.data[found], axis=1) - radius[found] <= best[query]
        keep &= np.einsum("ij,ij->i", source_normal[owner[found]], normals[query]) >= agree
        query, found = query[keep], owner[found[keep]]
        _, distance = closest_point_on_triangles(centres[query], *triangles.corners[found].transpose(1, 0, 2))
        order = np.lexsort((found, distance, query))
        order = order[np.unique(query[order], return_index=True)[1]]
        order = order[distance[order] <= best[query[order]]]
        near[query[order]], best[query[order]] = found[order], distance[order]
    return near


def nearest_materials(points, tris, source, search=None):
    """Nearest source triangle, its material, normal agreement, baked area and face normals for every baked triangle.
    A triangle whose nearest source faces another way (a thin wall's other skin) takes the nearest one facing its way
    within facing_sources()'s reach."""
    points, tris = np.asarray(points, dtype=np.float64), np.asarray(tris)
    triangles, source_normal = material_search(source) if search is None else search
    near, _bary, _distance = nearest_triangles(points[tris].mean(axis=1), triangles)
    baked_normal, area = face_normals(points, tris)
    agree = np.cos(np.radians(NORMAL_DEGREES))
    facing = (baked_normal * source_normal[near]).sum(axis=1) >= agree
    away = np.flatnonzero(~facing & (area > 0))
    found = facing_sources(points[tris[away]].mean(axis=1), baked_normal[away], area[away], triangles, source_normal, agree)
    away, found = away[found != NO_SOURCE], found[found != NO_SOURCE]
    near[away], facing[away] = found, True
    return near, np.asarray(source.tri_m)[near], facing, area, baked_normal, source_normal, agree


def cluster_uvs(mesh, source, material_ids, sizes):
    """The Luvs of `mesh` (lit_mesh.read_lit_mesh's) over `source` (mesh_source.load_source's, in the bake's frame)
    for source materials `material_ids`, each `sizes[k]` texels a side."""
    if len(material_ids) > MATERIALS_MAX:
        raise ValueError(f"{len(material_ids)} textured materials; LUVS holds {MATERIALS_MAX}")
    points = np.asarray(mesh.pos, dtype=np.float64) / float(mesh.position_scale)
    tris = np.asarray(mesh.tris)
    search = material_search(source)
    source_corners = search[0].corners
    near, source_material, facing, area, baked_normal, source_normal, agree = nearest_materials(points, tris, source, search)
    slot = np.full(len(source.names), NONE)
    slot[list(material_ids)] = np.arange(len(material_ids))
    material = np.where(facing, slot[source_material], NONE)
    uvs = [np.zeros((len(points), 2), dtype=np.int16)]
    uv_count = len(points)
    shifts = np.zeros(len(mesh.clusters), dtype=np.int32)
    materials = np.full((len(mesh.clusters), CHARTS), NONE, dtype=np.uint8)
    codes = np.full(len(tris), PLAIN, dtype=np.uint8)
    for c, (vb, vc, tb, tc, *_box) in enumerate(mesh.clusters):
        own, own_area, own_code = material[tb:tb + tc], area[tb:tb + tc], codes[tb:tb + tc]
        for chart in range(CHARTS):
            found = cluster_chart(points[vb:vb + vc], own, own_area, own_code == PLAIN, near[tb:tb + tc],
                                  source_corners, source, sizes)
            if found is None:
                break
            k, plane, uv = found
            size = sizes[k]
            # The texture repeats every side, so dropping the whole sides under the cluster's mean draws the same.
            repeats = np.floor(uv.mean(axis=0) / size)
            stored = np.rint((uv - repeats * size) * (1 << UV_SHIFT))
            if stored.min() < INT16.min or stored.max() > INT16.max:
                raise ValueError(f"cluster {c} spans more texels than an int16 UV holds; lower the texture size")
            if chart == 0:
                uvs[0][vb:vb + vc] = stored
            else:
                shifts[c] = uv_count - vb
                uvs.append(stored.astype(np.int16))
                uv_count += vc
            materials[c, chart] = k
            on_plane = baked_normal[tb:tb + tc] @ source_normal[plane] >= agree
            own_code[(own_code == PLAIN) & (own == k) & on_plane] = chart + 1
    return Luvs(np.concatenate(uvs), shifts, materials, codes, len(points), len(material_ids))


def card_luvs(mesh, uvs, page_of_cluster):
    """Card UVs already in UV_SHIFT units, one MASK1 page on each cluster's chart 0."""
    pages = np.asarray(page_of_cluster, dtype=np.int64)
    uv = np.asarray(uvs)
    if len(pages) != len(mesh.clusters) or uv.shape != (len(mesh.pos), 2):
        raise ValueError("card UVs or page assignments do not match the mesh")
    if not len(pages) or pages.min() < 0 or pages.max() >= MATERIALS_MAX:
        raise ValueError("card pages exceed LUVS materials")
    if uv.min() < INT16.min or uv.max() > INT16.max:
        raise ValueError("card UVs exceed int16")
    materials = np.full((len(pages), CHARTS), NONE, dtype=np.uint8)
    materials[:, 0] = pages
    return Luvs(uv.astype(np.int16), np.zeros(len(pages), dtype=np.int32), materials,
                np.ones(len(mesh.tris), dtype=np.uint8), len(mesh.pos), int(pages.max()) + 1)


def cluster_chart(points, own, own_area, left, near, source_corners, source, sizes):
    """The next chart of a cluster whose `points` are its vertices and whose triangles lie on materials `own` with
    areas `own_area` and nearest source triangles `near`, of those `left` no chart took: (material, source triangle,
    the vertices' texel UVs), or None when no textured material is left."""
    shares = np.bincount(own[left & (own != NONE)], own_area[left & (own != NONE)], minlength=1)
    if shares.max() <= 0.0:
        return None
    k = int(shares.argmax())
    texels = texel_uvs(source, sizes[k])
    for t in np.argsort(-np.where(left & (own == k), own_area, -1.0)):
        if not left[t] or own[t] != k:
            break
        uv = plane_uv(points, source_corners[near[t]], texels[near[t]])
        if uv is not None:
            return k, near[t], uv
    return None


def pack_codes(codes):
    """Each triangle's code, CODE_BITS of it, triangle t at bit CODE_BITS × (t % TRIANGLES_PER_BYTE) of byte
    t / TRIANGLES_PER_BYTE."""
    padded = np.full(-(-len(codes) // TRIANGLES_PER_BYTE) * TRIANGLES_PER_BYTE, PLAIN, dtype=np.uint32)
    padded[:len(codes)] = codes
    shift = np.arange(TRIANGLES_PER_BYTE, dtype=np.uint32) * CODE_BITS
    return (padded.reshape(-1, TRIANGLES_PER_BYTE) << shift).sum(axis=1).astype(np.uint8)


def unpack_codes(packed, count):
    shift = np.arange(TRIANGLES_PER_BYTE, dtype=np.uint8) * CODE_BITS
    return ((packed[:, None] >> shift) & ((1 << CODE_BITS) - 1)).ravel()[:count].astype(np.uint8)


def pack_luvs(luvs):
    """The LUVS entry: header, UVs, shifts, cluster materials, then triangle codes."""
    uvs_off = HEADER.size
    shifts_off = uvs_off + len(luvs.uvs) * PAIR.size
    clusters_off = shifts_off + luvs.shifts.size * SHIFT.itemsize
    triangles_off = clusters_off + luvs.materials.size
    return (HEADER.pack(VERSION, luvs.material_count, luvs.vertex_count, len(luvs.materials), len(luvs.codes),
                        len(luvs.uvs), uvs_off, shifts_off, clusters_off, triangles_off)
            + luvs.uvs.astype("<i2").tobytes()
            + luvs.shifts.astype(SHIFT).tobytes() + luvs.materials.astype(np.uint8).tobytes()
            + pack_codes(luvs.codes).tobytes())


def decode(entry):
    """The Luvs an LUVS entry holds."""
    (_, count, vertices, clusters, triangles, uv_count, uvs_off, shifts_off, clusters_off,
     triangles_off) = luvs_layout.header(entry)
    uvs = np.frombuffer(entry, "<i2", uv_count * 2, uvs_off).reshape(-1, 2)
    shifts = np.frombuffer(entry, SHIFT, clusters, shifts_off)
    materials = np.frombuffer(entry, np.uint8, clusters * CHARTS, clusters_off).reshape(-1, CHARTS)
    size = len(entry) - triangles_off
    codes = unpack_codes(np.frombuffer(entry, np.uint8, size, triangles_off), triangles)
    return Luvs(uvs.copy(), shifts.astype(np.int32), materials.copy(), codes, vertices, count)


def textured_entries(mesh, mesh_id, source, patterns, size):
    """The pack rows (name, type, bytes) texturing `mesh_id`: one LTEX per source material matching `patterns` that
    has a texture, and the mesh's LUVS."""
    textured = [i for i, texture in enumerate(source.textures) if texture is not None]
    names = [source.names[i] for i in textured]
    for pattern in patterns:
        if not matched(names, [pattern]):
            raise ValueError(f"no textured source material matches {pattern!r}")
    chosen = [textured[k] for k in matched(names, patterns)]
    luvs = cluster_uvs(mesh, source, chosen, [size] * len(chosen))
    rows = [(texture_name(mesh_id, k), texture_asset.TYPE,
             texture_asset.pack_ltex(texture_asset.material_texture(source.textures[i].levels[0], size,
                                                                    drawn_tint(mesh, luvs, k))))
            for k, i in enumerate(chosen)]
    return rows + [(name_for_mesh(mesh_id), TYPE, pack_luvs(luvs))]


def drawn_tint(mesh, luvs, material):
    """The mean vertex colour of the triangles `luvs` draws with `material`: the hue its colormap lights the pattern
    with, so the light level keeps the fit's colour. None when no triangle takes it."""
    if mesh.rgb is None:
        return None
    cluster = np.zeros(len(luvs.codes), dtype=np.int64)
    for c, (_vb, _vc, tb, tc, *_box) in enumerate(mesh.clusters):
        cluster[tb:tb + tc] = c
    drawn = np.nonzero(luvs.codes != PLAIN)[0]
    drawn = drawn[luvs.materials[cluster[drawn], luvs.codes[drawn] - 1] == material]
    if not len(drawn):
        return None
    return np.asarray(mesh.rgb, dtype=np.float64)[np.asarray(mesh.tris)[drawn].ravel()].mean(axis=0)
