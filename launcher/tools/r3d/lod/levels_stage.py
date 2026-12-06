"""CPU levels stage: rebake a fit's rest mesh beside its start's copy entries."""
from asset.asset_pack import parse_pack
from r3d import lcol_asset, lod_asset, mesh_bundle, morph_asset
from r3d.curves import curve_format
from r3d.lit_mesh import finest_triangles, read_rest_mesh, rest_bundle_entries
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.lod.morph import morph_blob
from r3d.lod.seen_triangles import cull_rest


def levels(data, name, lod, meshlet_triangles, start=None, *, camera=None, **options):
    """Rebake the fitted rest with levels beside the start's copy geometry and curves.

    Use fitted copy colours when the fit and start share the same copy layout. Keep the rest's morph targets.
    With `camera`, trim finest triangles that free-space probes cannot see, keeping each cluster nonempty."""
    fitted, fitted_copies = mesh_bundle.decode(data, rest_only=start is not None)
    mesh = read_rest_mesh(fitted, fitted_copies)
    entries, copies = (fitted, fitted_copies) if start is None else mesh_bundle.decode(start)
    if start is not None and copies:
        entries = _fitted_copy_colours(data, entries, copies)
    entries = mesh_bundle.rename_rest(entries, copies, name)
    rest_assets = mesh_bundle.rest_asset_names(entries, mesh_bundle.rest_parts(entries, copies))
    replaced = {key for key, kind, _ in entries if key in rest_assets and kind != curve_format.TYPE}
    morph = any(kind == morph_asset.TYPE and key in replaced for key, kind, _ in entries)
    q, rgb, tris, double, face = finest_triangles(mesh)
    build_morph = morph_blob if morph else None
    rest, _ = rest_bundle_entries(name, q / mesh.position_scale, rgb, tris, double, position_scale=mesh.position_scale,
                                  meshlet_triangles=meshlet_triangles, face_rgb=face, lod=lod, mesh_builder=bake_lit_mesh,
                                  morph=build_morph if camera is None else None, **options)
    if camera is not None:
        rest = cull_rest(rest, camera, build_morph)
    return mesh_bundle.encode([row for row in entries if row[0] not in replaced] + rest, copies)


def _fitted_copy_colours(data, entries, copies):
    """Reuse fitted LCOL only when its placements and stored row layout match the start."""
    fitted = parse_pack(data)
    if fitted[mesh_bundle.MANIFEST][1] != mesh_bundle.encode_manifest(copies):
        return entries
    start = {name: (kind, blob) for name, kind, blob in entries}
    replacements = {}
    for shape in {row["mesh"] for row in copies}:
        lod = lod_asset.name_for_mesh(shape)
        if fitted.get(shape) != start[shape] or fitted.get(lod) != start.get(lod):
            continue
        key = lcol_asset.name_for_mesh(shape)
        kind, blob = fitted.get(key, start[key])
        if kind == lcol_asset.TYPE and blob[:lcol_asset.HEADER.size] == start[key][1][:lcol_asset.HEADER.size]:
            replacements[key] = blob
    return [(name, kind, replacements.get(name, blob)) for name, kind, blob in entries]
