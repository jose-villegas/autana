"""The texture bake (bake.py's "texture" kind): a textured renderer's LTEX and LUVS entries as one asset pack, made
from its packed mesh bundle and the import's source."""
from pathlib import Path

import numpy as np

from asset.asset_pack import build_pack
from build.c_header import read_define, read_defines
from r3d import mesh_bundle
from r3d.lit_mesh import read_bundle_mesh
from r3d.mesh_source import load_source
from r3d.texture import texture_asset, uv_transfer


TEXTURE_RUNTIME = texture_asset.OWNER.with_name("r3d_texture.h")
LIGHT_ROWS = read_define(TEXTURE_RUNTIME, "R3D_TEXTURE_LIGHT_LEVELS")
HALF_LIGHT_STEP = texture_asset.BYTE_MAX / (2 * (LIGHT_ROWS - 1))
PANEL_LAYOUT = Path(__file__).resolve().parents[3] / "packages/image/include/image/pixel/rgb565_layout.h"
PANEL_C5, PANEL_G6 = read_defines(PANEL_LAYOUT, "RGB565_", ("C5_MAX", "G6_MAX"))
TINT_TOLERANCE = (texture_asset.BYTE_MAX + 1) / (np.array([PANEL_C5, PANEL_G6, PANEL_C5]) + 1)


def tint_only_triangles(mesh, luvs, textures):
    """The scalar path uses the dominant tint channel as its light coordinate on both sides."""
    flags = np.zeros(len(mesh.tris), dtype=bool)
    if mesh.rgb is None or not textures:
        return flags
    back = getattr(mesh, "back_rgb", None)
    tints = np.asarray([texture.tint for texture in textures], dtype=float)
    dominant = tints.argmax(axis=1)
    directions = tints / np.maximum(tints[np.arange(len(tints)), dominant, None], 1)
    gains = np.asarray([np.max(texture.palette, axis=0) for texture in textures]) / texture_asset.ONE
    for cluster, (_, _, first, count, *rest) in enumerate(mesh.clusters):
        codes = luvs.codes[first:first + count]
        for chart, material in enumerate(luvs.materials[cluster]):
            if material == uv_transfer.NONE:
                break
            rows = first + np.flatnonzero(codes == chart + 1)
            direction = directions[material]
            gain = gains[material]
            vertices = mesh.tris[rows]
            colours = (mesh.rgb, back) if back is not None and rest[-1] else (mesh.rgb,)
            flags[rows] = True
            for side in colours:
                corners = side[vertices]
                scalar_rgb = corners[..., dominant[material], None] * direction
                error = np.abs(corners - scalar_rgb)
                # The brightest texel can amplify the tint residual and the lookup's rounding.
                lookup_error = (error + direction * HALF_LIGHT_STEP) * gain
                flags[rows] &= np.all(np.maximum(error, lookup_error) <= TINT_TOLERANCE, axis=(1, 2))
    return flags


def texture(bundle, job, textures):
    """The pack of `job`'s entries drawing `textures` (texture_settings) over its packed mesh `bundle` (bytes)."""
    entries, copies = mesh_bundle.decode(bundle)
    source = load_source(job.settings, np.float32)
    # LUVS cluster and LTEX material references are local to each LMSH.
    return build_pack([row for index, part in enumerate(mesh_bundle.rest_parts(entries, copies))
                       for row in textured_entries(read_bundle_mesh(entries, part),
                                                   mesh_bundle.part_name(job.asset_name, index),
                                                   source, textures.materials, textures.size)])


def textured_entries(mesh, mesh_id, source, patterns, size):
    """The pack rows (name, type, bytes) texturing `mesh_id`: one LTEX per source material matching `patterns` that
    has a texture, and the mesh's LUVS."""
    textured = [i for i, texture in enumerate(source.textures) if texture is not None]
    names = [source.names[i] for i in textured]
    for pattern in patterns:
        if not uv_transfer.matched(names, [pattern]):
            raise ValueError(f"no textured source material matches {pattern!r}")
    chosen = [textured[k] for k in uv_transfer.matched(names, patterns)]
    luvs = uv_transfer.cluster_uvs(mesh, source, chosen, [size] * len(chosen))
    textures = [texture_asset.material_texture(source.textures[i].levels[0], size) for i in chosen]
    luvs.tint_only = tint_only_triangles(mesh, luvs, textures)
    rows = [(uv_transfer.texture_name(mesh_id, k), texture_asset.TYPE, texture_asset.pack_ltex(indexed))
            for k, indexed in enumerate(textures)]
    return rows + [(uv_transfer.name_for_mesh(mesh_id), uv_transfer.TYPE, uv_transfer.pack_luvs(luvs))]
