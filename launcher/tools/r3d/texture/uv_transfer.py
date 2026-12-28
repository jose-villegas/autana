"""The LUVS v2 entry that textures a baked mesh: its UVs, each cluster's charts and each triangle's code, packed and
decoded. The layout constants belong to render/texture/r3d_texture.h; source_charts.py cuts the charts of a mesh from
its source. Also which source material each baked triangle lies on."""
import dataclasses
import fnmatch

import numpy as np

from build.c_header import read_define
from r3d.geometry import face_normals, nearest_triangles, triangle_search
from r3d.import_settings import SettingsError
from r3d.texture import luvs_layout, texture_asset
from r3d.texture.luvs_layout import (CHARTS, HEADER, MATERIALS_MAX, NAME_SUFFIX, NONE, OWNER, PAIR, TEXTURE_SUFFIX,
                                     TRIANGLES_PER_BYTE, VERSION, name_for_mesh, texture_name)

TYPE = texture_asset.UVS_TYPE
UV_SHIFT = read_define(OWNER, "R3D_TEXTURE_UV_SHIFT")
PLAIN = read_define(OWNER, "R3D_TEXTURE_PLAIN")
CODE_BITS = read_define(OWNER, "R3D_TEXTURE_UVS_CODE_BITS")
INT16 = np.iinfo(np.int16)
SHIFT = np.dtype(luvs_layout.SHIFT.format)
# A baked triangle faces as its nearest source triangle does when their normals agree within this.
NORMAL_DEGREES = 10.0


@dataclasses.dataclass
class Luvs:
    uvs: np.ndarray        # (uv count, 2) int16, 1/16 texel of level 0, whole sides dropped: each vertex's on
                           # chart 0, then each cluster's vertices' on chart 1 for the clusters with one
    shifts: np.ndarray     # (clusters,) int32, a vertex's UV on its cluster's chart 1 is uvs[vertex + shift]
    materials: np.ndarray  # (clusters, CHARTS) uint8, an index into the materials or NONE; a NONE chart has none after
    codes: np.ndarray      # (triangles,) uint8, PLAIN or 1 + the chart it draws with
    vertex_count: int
    material_count: int    # its materials' LTEX entries are the mesh's siblings texture_name(mesh, 0..count-1)


def check_count(pages, textured):
    """Raise where a mesh's picture pages and textured source materials are more than its LUVS entry numbers."""
    if pages + textured > MATERIALS_MAX:
        raise SettingsError(f"{pages} picture pages and {textured} textured materials, and a mesh draws {MATERIALS_MAX}: "
                            "geometry.walls needs a longer texel")


def matched(names, patterns):
    """The indices of `names` matching any of `patterns`, as import tables match objects."""
    return [i for i, name in enumerate(names) if any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)]


def texel_uvs(source, size):
    """Each source triangle's corner UVs in texels of a `size` texture, v down the image as obj.Texture samples."""
    uv = np.asarray(source.uv, dtype=np.float64)[np.asarray(source.tri_t)]
    return np.stack([uv[..., 0] * size, (1.0 - uv[..., 1]) * size], axis=-1)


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
