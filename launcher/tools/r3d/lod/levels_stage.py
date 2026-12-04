"""CPU levels stage: rebake a fit's rest mesh beside its start's copy entries."""
from r3d import mesh_bundle, morph_asset
from r3d.curves import curve_format
from r3d.lit_mesh import finest_triangles, read_rest_mesh, rest_bundle_entries
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.lod.morph import morph_blob


def levels(data, name, lod, meshlet_triangles, start=None, *, camera=None, **options):
    """The bundle `data` with its rest `name` rebaked with levels. Every other entry and the copy rows come from
    `start`, the bytes the fit began from, when given: the fit only moves the rest, so a fit that kept a start's
    copies, levelled or not, in this LLOD or an older one, gives the same bundle. The rest's curves stay, and
    so do its morph targets when the bundle the entries come from had them."""
    fitted, fitted_copies = mesh_bundle.decode(data, rest_only=start is not None)
    mesh = read_rest_mesh(fitted, fitted_copies)
    entries, copies = (fitted, fitted_copies) if start is None else mesh_bundle.decode(start)
    entries = mesh_bundle.rename_rest(entries, copies, name)
    rest_assets = mesh_bundle.rest_asset_names(entries, mesh_bundle.rest_parts(entries, copies))
    replaced = {key for key, kind, _ in entries if key in rest_assets and kind != curve_format.TYPE}
    morph = any(kind == morph_asset.TYPE and key in replaced for key, kind, _ in entries)
    q, rgb, tris, double, face = finest_triangles(mesh)
    if camera is not None:
        from r3d.lod.seen_triangles import seen_triangles

        rest_data = data if start is None else mesh_bundle.encode(fitted, [])
        keep = seen_triangles(rest_data, camera, start=start)
        tris, double = tris[keep], double[keep]
        if face is not None:
            face = face[keep]
    rest, _ = rest_bundle_entries(name, q / mesh.position_scale, rgb, tris, double, position_scale=mesh.position_scale,
                                  meshlet_triangles=meshlet_triangles, face_rgb=face, lod=lod, mesh_builder=bake_lit_mesh,
                                  morph=morph_blob if morph else None, **options)
    return mesh_bundle.encode([row for row in entries if row[0] not in replaced] + rest, copies)
