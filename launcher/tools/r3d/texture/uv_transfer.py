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
import pathlib
import struct

import numpy as np

from build.c_header import read_define
from r3d.geometry import closest_point_on_triangles, face_normals, nearest_triangles, triangle_search
from r3d.lcol_asset import sibling_name
from r3d.mesh_asset import checked_struct
from r3d.texture import texture_asset

OWNER = pathlib.Path(__file__).resolve().parents[3] / "main/render/texture/r3d_texture.h"
TYPE = texture_asset.UVS_TYPE
VERSION = read_define(OWNER, "R3D_TEXTURE_UVS_VERSION")
NAME_SUFFIX = read_define(OWNER, "R3D_TEXTURE_UVS_NAME_SUFFIX")
NONE = read_define(OWNER, "R3D_TEXTURE_NONE")
UV_SHIFT = read_define(OWNER, "R3D_TEXTURE_UV_SHIFT")
MATERIALS_MAX = NONE
TEXTURE_SUFFIX = read_define(OWNER, "R3D_TEXTURE_MATERIAL_SUFFIX")
CHARTS = read_define(OWNER, "R3D_TEXTURE_CHARTS")
PLAIN = read_define(OWNER, "R3D_TEXTURE_PLAIN")
TRIANGLES_PER_BYTE = read_define(OWNER, "R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE")
CODE_BITS = read_define(OWNER, "R3D_TEXTURE_UVS_CODE_BITS")
HEADER_FIELDS = (("VERSION", "H"), ("MATERIAL_COUNT", "H"), ("VERTEX_COUNT", "I"), ("CLUSTER_COUNT", "I"),
                 ("TRIANGLE_COUNT", "I"), ("UV_COUNT", "I"), ("UVS_OFF", "I"),
                 ("SHIFTS_OFF", "I"), ("CLUSTERS_OFF", "I"), ("TRIANGLES_OFF", "I"))
HEADER = checked_struct(OWNER, "R3D_TEXTURE_UVS", HEADER_FIELDS)
PAIR = struct.Struct("<2h")
INT16 = np.iinfo(np.int16)
SHIFT = np.dtype("<i4")
# A baked triangle takes its nearest source triangle's material, and draws textured on a chart, when their normals
# agree within this.
NORMAL_DEGREES = 10.0
# Nearest-surface transfer (Cignoni et al. 1998): a corner looks up the source from a point pulled this share of the
# way to its triangle's centroid, so a corner on a UV seam finds the source triangle on its own triangle's side.
CORNER_PULL = 0.05
# A corner whose matched source triangle faces more than this away from its baked triangle is folded.
FOLD_DEGREES = 60.0
# A corner whose nearest-surface UV lies further than this share of its triangle's UV extent (plus one texel) from
# the plane of its triangle's own source match crossed a source UV seam: ambiguous, it takes the plane's UV.
SEAM_SHARE = 0.5
# Corners of one vertex whose UVs lie within this many texels share one UV row.
SAME_UV_TEXELS = 0.25


@dataclasses.dataclass
class Luvs:
    uvs: np.ndarray        # (uv count, 2) int16, 1/16 texel of level 0, whole sides dropped: each vertex's on
                           # chart 0, then each cluster's vertices' on chart 1 for the clusters with one
    shifts: np.ndarray     # (clusters,) int32, a vertex's UV on its cluster's chart 1 is uvs[vertex + shift]
    materials: np.ndarray  # (clusters, CHARTS) uint8, an index into the materials or NONE; a NONE chart has none after
    codes: np.ndarray      # (triangles,) uint8, PLAIN or 1 + the chart it draws with
    vertex_count: int
    material_count: int    # its materials' LTEX entries are the mesh's siblings texture_name(mesh, 0..count-1)
    corners: np.ndarray = None  # (triangles, 3) uint16 UV rows, or None: a corner reads its vertex's chart UV
    stats: dict = None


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


def nearest_materials(points, tris, source, search=None):
    """Nearest source triangle, its material, normal agreement, baked area and face normals for every baked triangle."""
    points, tris = np.asarray(points, dtype=np.float64), np.asarray(tris)
    triangles, source_normal = material_search(source) if search is None else search
    near, _bary, _distance = nearest_triangles(points[tris].mean(axis=1), triangles)
    baked_normal, area = face_normals(points, tris)
    agree = np.cos(np.radians(NORMAL_DEGREES))
    facing = (baked_normal * source_normal[near]).sum(axis=1) >= agree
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
    codes = pack_codes(luvs.codes).tobytes()
    # Prototype (bql9f): the corners' UV rows after the codes, 2-aligned.
    corners = b"" if luvs.corners is None else b"\0" * (len(codes) % 2) + luvs.corners.astype("<u2").tobytes()
    return (HEADER.pack(VERSION, luvs.material_count, luvs.vertex_count, len(luvs.materials), len(luvs.codes),
                        len(luvs.uvs), uvs_off, shifts_off, clusters_off, triangles_off)
            + luvs.uvs.astype("<i2").tobytes()
            + luvs.shifts.astype(SHIFT).tobytes() + luvs.materials.astype(np.uint8).tobytes()
            + codes + corners)


def decode(entry):
    """The Luvs an LUVS entry holds."""
    (version, count, vertices, clusters, triangles, uv_count, uvs_off, shifts_off, clusters_off,
     triangles_off) = HEADER.unpack_from(entry)
    if version != VERSION:
        raise ValueError("LUVS version is invalid")
    uvs = np.frombuffer(entry, "<i2", uv_count * 2, uvs_off).reshape(-1, 2)
    shifts = np.frombuffer(entry, SHIFT, clusters, shifts_off)
    materials = np.frombuffer(entry, np.uint8, clusters * CHARTS, clusters_off).reshape(-1, CHARTS)
    size = -(-triangles // TRIANGLES_PER_BYTE)
    corners_off = (triangles_off + size + 1) & ~1
    if triangles_off + size != len(entry) and corners_off + triangles * 6 != len(entry):
        raise ValueError("LUVS sections do not match the entry size")
    codes = unpack_codes(np.frombuffer(entry, np.uint8, size, triangles_off), triangles)
    corners = (np.frombuffer(entry, "<u2", triangles * 3, corners_off).reshape(-1, 3).copy()
               if len(entry) > triangles_off + size else None)
    return Luvs(uvs.copy(), shifts.astype(np.int32), materials.copy(), codes, vertices, count, corners)


def name_for_mesh(mesh):
    return sibling_name(mesh, NAME_SUFFIX)


def texture_name(mesh, index):
    """The pack id of the mesh's `index`th material texture: a sibling of the mesh, as a material's own name may
    not fit a pack name."""
    return sibling_name(mesh, f"{TEXTURE_SUFFIX}{index}")


def textured_entries(mesh, mesh_id, source, patterns, size, uvs="planar"):
    """The pack rows (name, type, bytes) texturing `mesh_id`: one LTEX per source material matching `patterns` that
    has a texture, and the mesh's LUVS."""
    textured = [i for i, texture in enumerate(source.textures) if texture is not None]
    names = [source.names[i] for i in textured]
    for pattern in patterns:
        if not matched(names, [pattern]):
            raise ValueError(f"no textured source material matches {pattern!r}")
    chosen = [textured[k] for k in matched(names, patterns)]
    luvs = (corner_luvs if uvs == "nearest" else cluster_uvs)(mesh, source, chosen, [size] * len(chosen))
    import os, pickle  # scratch (bql9f): the analysis reads the transfer
    if os.environ.get("BQL9F_DUMP"):
        pathlib.Path(os.environ["BQL9F_DUMP"]).write_bytes(pickle.dumps(dict(luvs=luvs, chosen=chosen,
            names=[source.names[i] for i in chosen], size=size)))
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


def corner_luvs(mesh, source, material_ids, sizes):
    """The Luvs of `mesh` over `source` with a UV per triangle corner, after Cignoni et al. 1998: each corner of a
    triangle on a textured material takes the UV of the nearest point on the source surface of that material, the
    barycentric blend of that source triangle's corner UVs. A vertex whose corners disagree (a source UV seam, a
    wrap, a second material) takes one UV row per distinct UV: a split vertex. A cluster's charts are its two
    textured materials of most area; a triangle on any other draws plain."""
    if len(material_ids) > MATERIALS_MAX:
        raise ValueError(f"{len(material_ids)} textured materials; LUVS holds {MATERIALS_MAX}")
    points = np.asarray(mesh.pos, dtype=np.float64) / float(mesh.position_scale)
    tris = np.asarray(mesh.tris)
    source_p = np.asarray(source.p, dtype=np.float64)
    source_corners = source_p[np.asarray(source.tri_v)]
    source_m = np.asarray(source.tri_m)
    centre = points[tris].mean(axis=1)
    near, _bary, _distance = nearest_triangles(centre, triangle_search(source_corners))
    baked_normal, area = face_normals(points, tris)
    source_normal, _ = face_normals(source_p, np.asarray(source.tri_v))
    slot = np.full(len(source.names), NONE)
    slot[list(material_ids)] = np.arange(len(material_ids))
    fold = np.cos(np.radians(FOLD_DEGREES))
    material = slot[source_m[near]]
    material[(baked_normal * source_normal[near]).sum(axis=1) < fold] = NONE  # the centroid's own match is folded
    corner_uv = np.zeros((len(tris), 3, 2))
    folded = np.zeros((len(tris), 3), dtype=bool)
    ambiguous = np.zeros((len(tris), 3), dtype=bool)
    anchor = np.full(len(tris), -1)
    for k, m in enumerate(material_ids):
        mine = np.flatnonzero(material == k)
        if not len(mine):
            continue
        own = np.flatnonzero(source_m == m)
        texels = texel_uvs(source, sizes[k])[own]
        search = triangle_search(source_corners[own])
        hit, _b, _d = nearest_triangles(centre[mine], search)
        anchor[mine] = own[hit]
        query = points[tris[mine]] + CORNER_PULL * (centre[mine][:, None] - points[tris[mine]])
        found, _bary, _d = nearest_triangles(query.reshape(-1, 3), search)
        # The pull picks the source triangle; the UV is its closest point to the vertex itself, so the corners of
        # one vertex on one source triangle (or across a seamless edge) agree.
        bary, _d = closest_point_on_triangles(points[tris[mine]].reshape(-1, 3),
                                              *(source_corners[own[found], j] for j in range(3)))
        uv = np.einsum("nk,nkj->nj", bary, texels[found]).reshape(-1, 3, 2)
        facing = (np.repeat(baked_normal[mine], 3, axis=0) * source_normal[own[found]]).sum(axis=1)
        folded[mine] = (facing < fold).reshape(-1, 3)
        # The plane of the centroid's own match: where a corner lands without crossing a seam.
        plane = uv.copy()
        for i, (t, h) in enumerate(zip(mine, hit)):
            projected = plane_uv(points[tris[t]], source_corners[own[h]], texels[h])
            if projected is not None:
                plane[i] = projected
        size = sizes[k]
        uv -= np.rint((uv - plane) / size) * size  # the texture repeats: take the wrap nearest the plane
        extent = np.ptp(plane, axis=1).max(axis=1)
        off = np.linalg.norm(uv - plane, axis=2) > SEAM_SHARE * extent[:, None] + 1.0
        ambiguous[mine] = off & ~folded[mine]
        corner_uv[mine] = np.where((off | folded[mine])[..., None], plane, uv)
    charts = np.full((len(mesh.clusters), CHARTS), NONE, dtype=np.uint8)
    codes = np.full(len(tris), PLAIN, dtype=np.uint8)
    for c, (_vb, _vc, tb, tc, *_box) in enumerate(mesh.clusters):
        own = material[tb:tb + tc]
        shares = np.bincount(own[own != NONE], area[tb:tb + tc][own != NONE], minlength=1)
        for chart, k in enumerate(np.argsort(-shares)[:CHARTS]):
            if shares[k] <= 0.0:
                break
            charts[c, chart] = k
            codes[tb:tb + tc][own == k] = chart + 1
        unify_wraps(tris[tb:tb + tc], corner_uv[tb:tb + tc], codes[tb:tb + tc], own, sizes)
    rows, corners, splits = corner_rows(mesh, tris, corner_uv, codes, material, sizes)
    stats = dict(material=material, folded=folded, ambiguous=ambiguous, splits=splits, corner_uv=corner_uv,
                 area=area, anchor=anchor)
    return Luvs(rows, np.zeros(len(mesh.clusters), dtype=np.int32), charts, codes, len(points), len(material_ids),
                corners, stats)


def unify_wraps(tris, uv, codes, material, sizes):
    """Shift each textured triangle of one cluster by whole texture sides so it meets the triangles before it at
    their shared vertices: a wrap jump in the source UVs splits no vertex the texture's repeat can join."""
    seen = {}
    for t in np.flatnonzero(codes != PLAIN):
        size = sizes[material[t]]
        moves = [tuple(np.rint((seen[(v, material[t])] - uv[t, i]) / size)) for i, v in enumerate(tris[t])
                 if (v, material[t]) in seen]
        if moves:
            best = max(set(moves), key=moves.count)
            uv[t] += np.array(best) * size
        for i, v in enumerate(tris[t]):
            seen.setdefault((v, material[t]), uv[t, i])


def corner_rows(mesh, tris, uv, codes, material, sizes):
    """The UV rows (stored units, whole sides under the middle of each cluster's range dropped) and each corner's row: row v is
    vertex v's first UV, a vertex's further distinct UVs are rows past the vertex count. Also the added rows per
    (material, "seam" | "material"): a seam row splits corners of one material, a material row is a second
    material's UV at the vertex."""
    rows = np.zeros((len(mesh.pos), 2), dtype=np.int64)
    extra = []
    corners = tris.copy()
    splits = {}
    same = SAME_UV_TEXELS * (1 << UV_SHIFT)
    for c, (_vb, _vc, tb, tc, *_box) in enumerate(mesh.clusters):
        drawn = np.flatnonzero(codes[tb:tb + tc] != PLAIN) + tb
        if not len(drawn):
            continue
        side = float(max(sizes))
        # Whole sides under the middle of the cluster's range are dropped (a tiled texture repeats them), so a
        # cluster as wide as an int16 UV holds fits whatever its triangles' spread.
        flat = uv[drawn].reshape(-1, 2)
        repeats = np.floor((flat.min(axis=0) + flat.max(axis=0)) / 2 / side)
        stored = np.rint((uv[drawn] - repeats * side) * (1 << UV_SHIFT)).astype(np.int64)
        if stored.min() < INT16.min or stored.max() > INT16.max:
            raise ValueError(f"cluster {c} spans more texels than an int16 UV holds")
        taken = {}
        for i, t in enumerate(drawn):
            for k in range(3):
                v = int(tris[t, k])
                here = stored[i, k]
                found = next((row for row, value, _owner in taken.get(v, ()) if np.abs(value - here).max() <= same),
                             None)
                if found is None:
                    if v not in taken:
                        found = v
                        rows[v] = here
                    else:
                        kind = "seam" if all(owner == material[t] for _r, _v, owner in taken[v]) else "material"
                        found = len(mesh.pos) + len(extra)
                        extra.append(here)
                        key = (int(material[t]), kind)
                        splits[key] = splits.get(key, 0) + 1
                    taken.setdefault(v, []).append((found, here, material[t]))
                corners[t, k] = found
    all_rows = np.concatenate([rows, np.array(extra, dtype=np.int64).reshape(-1, 2)])
    if len(all_rows) > np.iinfo(np.uint16).max + 1:
        raise ValueError(f"{len(all_rows)} UV rows; a corner's uint16 row holds {np.iinfo(np.uint16).max + 1}")
    return all_rows.astype(np.int16), corners.astype(np.uint16), splits
