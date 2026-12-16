"""The texture bake (bake.py's "texture" kind): a textured renderer's LTEX and LUVS entries as one asset pack, made
from its packed mesh bundle, the import's source and the references its materials are chosen on."""
import numpy as np

from asset.asset_pack import build_pack
from r3d import log, mesh_bundle
from r3d.colours.texture_gain import gain_beyond_error, texture_gains
from r3d.lit_mesh import read_bundle_mesh
from r3d.mesh_source import load_source
from r3d.texture.source_charts import source_entries, source_layout, textured_materials


def texture(bundle, job, textures, references):
    """The pack of `job`'s entries over its packed mesh `bundle` (bytes), each texture `textures.size` texels a side:
    the source materials whose texture brings the renderer nearer the training views unpacked in the folder
    `references` (texture_gain.py). The others stay vertex coloured."""
    entries, copies = mesh_bundle.decode(bundle)
    source = load_source(job.settings, np.float32)
    layout = source_layout(source, textures.size)
    # LUVS cluster and LTEX material references are local to each LMSH.
    parts = [(read_bundle_mesh(entries, part), mesh_bundle.part_name(job.asset_name, index))
             for index, part in enumerate(mesh_bundle.rest_parts(entries, copies))]

    def pack(chosen):
        return build_pack([row for mesh, name in parts for row in source_entries(mesh, name, source, layout, chosen)])

    every = textured_materials(source)
    gains = gain_beyond_error(texture_gains(bundle, pack(every), references, len(every)))
    chosen = [material for material, gain in zip(every, gains) if gain]
    log(f"textures: {len(chosen)} of {len(every)} materials gain")
    return pack(chosen) if chosen else build_pack([])
