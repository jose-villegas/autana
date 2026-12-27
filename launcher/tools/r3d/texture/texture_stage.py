"""The texture bake (bake.py's "texture" kind): a textured renderer's LTEX and LUVS entries as one asset pack, made
from its packed mesh bundle, the picture pages it carries and the import's source."""
import numpy as np

from asset.asset_pack import build_pack
from r3d import mesh_bundle
from r3d.lit_mesh import read_bundle_mesh
from r3d.mesh_source import load_source
from r3d.texture import held_pages
from r3d.texture.source_charts import ERROR_LIMIT, source_entries, source_layout


def texture(bundle, job, textures):
    """The pack of `job`'s entries drawing `textures` (texture_settings) and the pages of its pictures over its packed
    mesh `bundle` (bytes)."""
    entries, copies = mesh_bundle.decode(bundle)
    source = layout = None
    if textures.materials:
        source = load_source(job.settings, np.float32)
        layout = source_layout(source, textures.size)
    pages = held_pages.read(entries)
    # LUVS cluster and LTEX material references are local to each LMSH.
    return build_pack([row for index, part in enumerate(mesh_bundle.rest_parts(entries, copies))
                       for row in source_entries(read_bundle_mesh(entries, part),
                                                 mesh_bundle.part_name(job.asset_name, index),
                                                 source, layout, textures.materials, pages,
                                                 ERROR_LIMIT if textures.fill is None else textures.fill)])
