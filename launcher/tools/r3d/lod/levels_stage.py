"""CPU levels stage: rebake a fit's rest mesh beside its start's copy entries."""
from functools import partial

import numpy as np

from asset.asset_pack import PackError, parse_pack
from r3d import lcol_asset, lod_asset, mesh_bundle, morph_asset
from r3d.curves import curve_format
from r3d.fit.copies import drawn_copies
from r3d.import_settings import SettingsError
from r3d.lit_mesh import finest_triangles, read_rest_mesh, rest_bundle_entries
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.lod.morph import morph_blob
from r3d.lod.seen_triangles import cull_scene
from r3d.texture import held_pages
from r3d.texture.uv_transfer import check_count


def levels(data, name, lod, meshlet_triangles, start=None, *, camera=None, textures=None, settings=None, **options):
    """Rebake the fitted rest with levels beside the start's copy geometry and curves.

    Fitted copy colours require the start's copy layout. Keep the rest's morph targets.
    With `camera`, cut finest rest and copy-shape triangles no free-space probe sees, keeping each
    cluster nonempty. `textures` (texture_settings) cut the clusters over the source `settings` import."""
    if start is not None:
        entries, copies = mesh_bundle.decode(start)
    try:
        if start is not None and copies:
            entries = _fitted_copy_colours(data, entries, copies)
        fitted, fitted_copies = mesh_bundle.decode(data, rest_only=start is not None)
    except PackError as error:
        raise SettingsError(f"fitted bundle: {error}") from error
    mesh = read_rest_mesh(fitted, fitted_copies)
    if start is None:
        entries, copies = fitted, fitted_copies
    entries = mesh_bundle.rename_rest(entries, copies, name)
    rest_assets = mesh_bundle.rest_asset_names(entries, mesh_bundle.rest_parts(entries, copies))
    expected = {kind for _, kind, _ in entries}
    retained = (curve_format.TYPE, *mesh_bundle.CARRIED_TYPES)
    claims = {key: (kind, blob) for key, kind, blob in entries if kind in retained}
    manifest = mesh_bundle.encode_manifest(copies)
    replaced = {key for key, kind, _ in entries if key in rest_assets and kind not in retained}
    morph = any(kind == morph_asset.TYPE and key in replaced for key, kind, _ in entries)
    q, rgb, tris, double, face = finest_triangles(mesh)
    build_morph = morph_blob if morph else None
    pages = held_pages.read(entries)
    rest, _ = rest_bundle_entries(name, q / mesh.position_scale, rgb, tris, double, position_scale=mesh.position_scale,
                                  meshlet_triangles=meshlet_triangles, face_rgb=face, lod=lod, mesh_builder=bake_lit_mesh,
                                  morph=build_morph if camera is None else None,
                                  parts_of=_parts_of(textures, settings, 0 if pages is None else len(pages.pages)),
                                  pictures_of=None if pages is None else partial(held_pages.pictures, pages),
                                  **options)
    entries = [row for row in entries if row[0] not in replaced]
    if camera is not None:
        rest, entries = cull_scene(rest, entries, copies, camera, build_morph)
    result = mesh_bundle.encode(entries + rest, copies)
    if start is not None:
        final, placements = mesh_bundle.decode(result)
        missing = expected - {kind for _, kind, _ in final}
        if {key: (kind, blob) for key, kind, blob in final if kind in retained} != claims:
            raise SettingsError("levels changed the start's curves or held source faces")
        if missing or mesh_bundle.encode_manifest(placements) != manifest:
            raise SettingsError(f"levels lost start entries {sorted(missing)} or changed copy placements")
        from r3d.fit.held_parts import labels

        if mesh_bundle.HOLD_TYPE in expected:
            stored = read_rest_mesh(final, placements)
            q, _, triangles, *_ = finest_triangles(stored)
            labels(final, q, triangles)
    return result


def _parts_of(textures, settings, pages):
    if textures is None or not textures.materials:
        return None
    from r3d.mesh_source import load_source
    from r3d.texture.source_charts import filling, textured_materials

    source = load_source(settings, np.float32)
    check_count(pages, len(textured_materials(source, textures.materials)))
    return filling(source, textures)


def _fitted_copy_colours(data, entries, copies):
    """Reuse fitted LCOL only when its placements and stored row layout match the start."""
    fitted = parse_pack(data)
    shapes = {row["mesh"] for row in copies}
    far_shapes = {row["far"] for row in copies if row.get("far")}
    colour_keys = {lcol_asset.name_for_mesh(shape) for shape in shapes | far_shapes}
    for key, (kind, _) in fitted.items():
        if kind == lcol_asset.TYPE and key not in colour_keys:
            raise SettingsError(f"fitted bundle LCOL {key} has no copy in the start")
    manifest = fitted.get(mesh_bundle.MANIFEST)
    if manifest != (mesh_bundle.MANIFEST_TYPE, mesh_bundle.encode_manifest(copies)):
        raise SettingsError(f"fitted bundle copy manifest differs from the start ({', '.join(sorted(shapes))})")
    start = {name: (kind, blob) for name, kind, blob in entries}
    selected = {}
    for row in drawn_copies(entries, copies):
        shape = row["mesh"]
        selected[shape] = max(row["colour_set"], selected.get(shape, 0))
    replacements = {}
    for shape, colour_set in selected.items():
        lod = lod_asset.name_for_mesh(shape)
        key = lcol_asset.name_for_mesh(shape)
        try:
            if fitted.get(shape) != start[shape]:
                raise ValueError("LMSH differs from the start")
            if fitted.get(lod) != start.get(lod):
                raise ValueError("LLOD differs from the start")
            kind, blob = fitted.get(key, (None, None))
            if kind != lcol_asset.TYPE:
                raise ValueError("fitted LCOL is missing or has the wrong type")
            if blob[:lcol_asset.HEADER.size] != start[key][1][:lcol_asset.HEADER.size]:
                raise ValueError("LCOL layout differs from the start")
            lcol_asset.validate_mesh(blob, start[shape][1], colour_set)
        except ValueError as error:
            raise SettingsError(f"copy {shape}: {error}") from error
        replacements[key] = blob
    return [(name, kind, replacements.get(name, blob)) for name, kind, blob in entries]
