"""The texture bake (bake.py's "texture" kind): a textured renderer's LTEX and LUVS entries as one asset pack, made
from its packed mesh bundle and the import's source."""
import numpy as np

from asset.asset_pack import build_pack
from r3d import mesh_bundle
from r3d.lit_mesh import read_bundle_mesh
from r3d.mesh_source import load_source
from r3d.texture import texture_asset, uv_transfer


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
    rows = [(uv_transfer.texture_name(mesh_id, k), texture_asset.TYPE,
             texture_asset.pack_ltex(texture_asset.material_texture(source.textures[i].levels[0], size)))
            for k, i in enumerate(chosen)]
    return rows + [(uv_transfer.name_for_mesh(mesh_id), uv_transfer.TYPE, uv_transfer.pack_luvs(luvs))]
