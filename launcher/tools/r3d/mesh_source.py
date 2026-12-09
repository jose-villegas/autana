"""Load reference source geometry, its path light and the source camera samples."""

from types import SimpleNamespace

import numpy as np

from gltf.gltf_read import ASSET_SUFFIXES
from r3d import log, ray_query
from r3d.gltf_mesh import load_gltf_mesh
from r3d.import_settings import BLEND_SUFFIX, SettingsError, lfs_pointer_oid, source_files
from r3d.light import drop_masked
from r3d.obj import load_mtl, load_obj, load_textures
from r3d.path_bake import PathLight


def load_source(settings, texture_dtype=np.float64):
    if settings.source["path"].suffix.lower() == BLEND_SUFFIX:
        raise SettingsError(f"{settings.source['path'].name}: a .blend is exported by launcher/tools/bake/bake.py "
                            "bake, which hands this import the export")
    for path in source_files(settings):
        if lfs_pointer_oid(path) is not None:
            raise SettingsError(f'{path}: Git LFS source is not pulled; run git lfs pull --exclude=""')
    if settings.source["path"].suffix.lower() in ASSET_SUFFIXES:
        return load_glb_source(settings)
    obj_path = settings.source["path"]
    materials = load_mtl(obj_path.with_suffix(".mtl"))
    p, uv, tri_v, tri_t, tri_m, names, tri_o, object_names = load_obj(obj_path)
    log(f"loaded {len(p)} vertices, {len(tri_v)} triangles, {len(names)} materials")
    textures = load_textures(obj_path.parent, materials, names, texture_dtype)
    return SimpleNamespace(p=p, uv=uv, tri_v=tri_v, tri_t=tri_t, tri_m=tri_m, names=names, materials=materials,
                           textures=textures, colors=None, tri_o=tri_o, object_names=object_names,
                           **sides(settings, names))


def load_glb_source(settings):
    """A glTF binary, or an FBX, as the OBJ path's source: untextured, its colour per vertex."""
    mesh = load_gltf_mesh(settings.source["path"])
    tri_v = np.array(mesh.tri_v, dtype=np.int64)
    log(f"loaded {len(mesh.positions)} vertices, {len(tri_v)} triangles, {len(mesh.names)} materials")
    return SimpleNamespace(p=np.array(mesh.positions, dtype=np.float64), uv=np.zeros((0, 2)), tri_v=tri_v,
                           tri_t=tri_v.copy(), tri_m=np.array(mesh.tri_m, dtype=np.int64), names=mesh.names,
                           materials={}, textures=[None] * len(mesh.names),
                           tri_o=np.asarray(mesh.tri_o, dtype=np.int64), object_names=mesh.object_names,
                           colors=np.array(mesh.colors, dtype=np.float64), **sides(settings, mesh.names))


def sides(settings, names):
    """two_sided: whether any material is double_sided, so colours hold a back beside the front
    (lit_mesh.both_sides()); far_skin: what a midsurface sheet shows from behind, set by the import's collapse
    (midsurface.collapse()), None until then."""
    return dict(two_sided=any(name in settings.double_sided for name in names), far_skin=None)


def with_triangles(src, tri_v, tri_t, tri_m, **attributes):
    """`src` with other triangles and optional replacement vertex, UV or material arrays; `src`'s SurfaceTable is
    not carried over, so the copy does not keep `src` alive."""
    kept = {key: value for key, value in vars(src).items() if key != "_surface_table"}
    return SimpleNamespace(**(kept | dict(tri_v=tri_v, tri_t=tri_t, tri_m=tri_m) | attributes))


def with_layer_pieces(src, split):
    """Replace source faces with pieces whose attributes come from their parent corners."""
    keep = np.ones(len(src.tri_v), dtype=bool)
    keep[split.replaced] = False
    parents, weights = split.parents, split.barycentrics
    parent_v = src.tri_v[parents]
    piece_v = np.arange(parent_v.size).reshape(parent_v.shape)
    points = np.concatenate((src.p, (weights @ src.p[parent_v]).reshape(-1, src.p.shape[-1])))
    tris = np.concatenate((src.tri_v[keep], len(src.p) + piece_v))

    uv, tri_t = src.uv, src.tri_t
    if tri_t is not None:
        piece_t = tri_t[parents]
        if len(uv):
            piece_t, uv = len(uv) + piece_v, np.concatenate((uv, (weights @ uv[piece_t]).reshape(-1, uv.shape[-1])))
        tri_t = np.concatenate((tri_t[keep], piece_t))
    colors = src.colors
    if colors is not None:
        colors = np.concatenate((colors, (weights @ colors[parent_v]).reshape(-1, colors.shape[-1])))
    normals = getattr(src, "corner_normals", None)
    attributes = {} if normals is None else dict(corner_normals=np.concatenate((normals[keep], weights @ normals[parents])))
    return with_triangles(src, tris, tri_t, np.concatenate((src.tri_m[keep], src.tri_m[parents])),
                          p=points, uv=uv, colors=colors, tri_o=np.concatenate((src.tri_o[keep], src.tri_o[parents])),
                          **attributes)


def alpha_kept_source(src, keep_alpha):
    """Source faces surviving the triangle alpha mask, and their mask in source order."""
    if keep_alpha is None:
        return src, slice(None)
    tri_v, tri_t, tri_m, keep = drop_masked(src.p, src.uv, src.tri_v, src.tri_t, src.tri_m, src.textures, keep_alpha)
    return with_triangles(src, tri_v, tri_t, tri_m, tri_o=src.tri_o[keep]), keep


def camera_filter(source, *, alpha=True):
    """A hit filter for hidden materials and, with `alpha`, cut texels; None when neither applies."""
    alpha = getattr(source, "alpha_test", None) if alpha else None
    alpha = alpha if alpha is not None and alpha.tested.any() else None
    hidden = getattr(source, "camera_hidden", None)
    hidden = hidden if hidden is not None and hidden.any() else None
    if alpha is None and hidden is None:
        return None
    from r3d.light import AlphaTest

    return AlphaTest(source, None if alpha is None else alpha.keep_alpha, hidden)


PATH_LIGHTS = {}


def path_light_for(src, job, scene, variant=None):
    """The bounced-light tracer of a renderer's source on `variant` (`ray_query.VARIANT` when None), built once per
    run: renderers of one import with the same lights, settings and variant share it. None when the renderer takes no
    bounced light. Only the latest is kept: each holds the source's textures a second time."""
    if job.bake is None or job.bake.indirect is None:
        return None
    settings = job.settings
    boost = scene.indirect.albedo_boost
    variant = variant or ray_query.VARIANT
    alpha = getattr(src, "alpha_test", None)
    key = (str(settings.path), repr(vars(job.bake.indirect)), repr(scene.lights), boost, variant,
           None if alpha is None else alpha.keep_alpha)
    if key not in PATH_LIGHTS:
        PATH_LIGHTS.clear()
        PATH_LIGHTS[key] = PathLight(src, scene.lights, settings.double_sided, job.bake.indirect, boost, variant)
    return PATH_LIGHTS[key]
