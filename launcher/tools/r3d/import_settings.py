"""Reads and checks a mesh's import-settings file, a scene file of objects
and an app's demo-assets manifest.

Standard library only, so a settings error is reported, and tested, without the
numeric environment the bake itself needs. Every table is closed: a key nobody
reads is an error.
"""

import math
from fnmatch import fnmatchcase
import pathlib
import re
import tomllib
from types import SimpleNamespace

from r3d.cards import CARD_EPSILON, CARD_AREA_COST

from anim import clip_name, tracks_asset
from build.c_header import read_define
from build.math_constants import blank_comments, integer_defines
from build.name_hash import NONE as HASH_NONE, name_hash
from build.identifier import is_identifier
from asset.asset_pack import NAME_BYTES
from r3d.scene_name import scene_id
from r3d.mesh_bundle import SUFFIX as BUNDLE_SUFFIX
from gltf.gltf_read import ASSET_SUFFIXES

U16_MAX = (1 << 16) - 1
MESHLET_TRIANGLES = 32
# A baked mesh carries its levels of detail (docs/render/frame/Levels-of-Detail.md) unless its geometry says lod = false.
LOD = True
# Morph targets (an LMOR sibling) only where geometry says morph = true: the
# blend morphs those meshes and dithers the rest, which costs no bytes.
MORPH = False
SCENE_OWNER = pathlib.Path(__file__).resolve().parents[2] / "main/scene/scene_conventions.h"
LIGHT_AXIS = read_define(SCENE_OWNER, "SCENE_LIGHT_AXIS")
SKIN_LIGHTING = ("direct", "renormalised", "table")
ANIM_WRAPS = ("clamp", "loop")
BINDING_MODES = ("world_space", "lock_to_target", "lock_to_target_with_world_up")
WORLD_UP_TYPES = ("scene_up", "object_up", "object_rotation_up", "vector", "none")
WORLD_UP_OBJECT_TYPES = frozenset(("object_up", "object_rotation_up"))
SCENE_LIMITS = integer_defines((blank_comments(SCENE_OWNER.with_name("scene_format.h").read_text(encoding="utf-8")),))
CONSTRAINT_SOURCES_MAX = SCENE_LIMITS["SCENE_CONSTRAINT_SOURCES_MAX"]
CONSTRAINT_WEIGHT_MIN = SCENE_LIMITS["SCENE_CONSTRAINT_WEIGHT_MIN"]
CONSTRAINT_WEIGHT_MAX = SCENE_LIMITS["SCENE_CONSTRAINT_WEIGHT_MAX"]
SCENE_FORWARD = (0.0, 0.0, -1.0)
SCENE_UP = (0.0, 1.0, 0.0)
ZERO_VECTOR = (0.0, 0.0, 0.0)

LIGHT_MODES = ("realtime", "baked")
LIGHT_MODE_REALTIME, LIGHT_MODE_BAKED = LIGHT_MODES

# A point or spot light is placed at its object and fades by distance; a spot shines along the object's
# -SCENE_LIGHT_AXIS. Both are bake-only: only directional lights light movers at runtime.
LOCAL_LIGHTS = ("point", "spot")
# The lights from one point, the sun included: one shadow ray each, and placed by an object.
PUNCTUAL_LIGHTS = ("directional", *LOCAL_LIGHTS)
# A spot's cone half-angles, in degrees as object rotations are: a cone is at most a hemisphere (KHR_lights_punctual).
SPOT_MAX_ANGLE = 90.0

# The mesh sources an import reads: an OBJ with its MTL and textures, a binary glTF, or an FBX; or a
# Blender file, which the bake tool exports to a binary glTF (bake/bake.py) and the import then reads.
OBJ_SUFFIX = ".obj"
BLEND_SUFFIX = ".blend"
SOURCE_SUFFIXES = (OBJ_SUFFIX, *ASSET_SUFFIXES, BLEND_SUFFIX)

# The one declaration of each light type's fields; light.py pairs each with
# the function that bakes it. The placed fields come from the object's transform, not the table.
LIGHT_FIELDS = {
    "directional": {"direction": "vector", "color": "vector", "intensity": "number"},
    "point": {"position": "vector", "color": "vector", "intensity": "number", "range": "number"},
    "spot": {"position": "vector", "axis": "vector", "color": "vector", "intensity": "number", "range": "number",
             "inner_angle": "number", "outer_angle": "number"},
    "sky": {"color": "vector", "intensity": "number", "rays": "count"},
    "ambient": {"color": "vector", "intensity": "number"},
}
PLACED_LIGHT_FIELDS = ("direction", "position", "axis")


def far_skin_region(settings, scene):
    """The camera region whose centre picks the near skin of an import's closed double_sided shells, the one that
    moves onto their midsurface (mesh_import.far_skins), or None: the scene's, when the import lists double_sided
    materials."""
    return scene.region if scene is not None and settings.double_sided else None


class SettingsError(ValueError):
    """An import or scene setting cannot describe a bake."""


def check_keys(table, required, where, optional=()):
    """Every required key is present and nothing else but the optional ones."""
    if not isinstance(table, dict):
        raise SettingsError(f"{where} must be a table")
    for name in required:
        if name not in table:
            raise SettingsError(f"{where}.{name} is required")
    for name in table:
        if name not in required and name not in optional:
            raise SettingsError(f"{where}.{name} is not a known setting")


def load_fields(table, fields, where):
    """Read a closed table of required, typed fields as a namespace."""
    check_keys(table, tuple(fields), where)
    return SimpleNamespace(**{name: reader(table[name], f"{where}.{name}") for name, reader in fields.items()})


def text(value, where):
    if not isinstance(value, str) or not value:
        raise SettingsError(f"{where} must be a non-empty string")
    return value


def identifier(value, where):
    """Letters, digits and _, not starting with a digit, that fit a pack name
    field: an object's name names its baked mesh and its entity in the scene
    entry, a node's names its tracks."""
    if not is_identifier(value):
        raise SettingsError(f"{where} must be letters, digits and _, not starting with a digit, at most {NAME_BYTES - 1} bytes")
    return value


def strings(value, where):
    if not isinstance(value, list):
        raise SettingsError(f"{where} must be an array of strings")
    return [text(item, f"{where}[{index}]") for index, item in enumerate(value)]


def boolean(value, where):
    if not isinstance(value, bool):
        raise SettingsError(f"{where} must be true or false")
    return value


def number(value, where):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SettingsError(f"{where} must be a number")
    return float(value)


def integer(value, where):
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"{where} must be an integer")
    return value


def count(value, where):
    value = integer(value, where)
    if value < 1:
        raise SettingsError(f"{where} must be at least 1")
    return value


def pixel_size(value, where) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2:
        raise SettingsError(f"{where} must be [width, height]")
    return tuple(count(component, where) for component in value)


def colour_rgb(value, where):
    """A colour as 0xRRGGBB."""
    value = integer(value, where)
    if not 0 <= value <= 0xFFFFFF:
        raise SettingsError(f"{where} must be 0xRRGGBB")
    return value


def vector(value, where):
    if not isinstance(value, list) or len(value) != 3:
        raise SettingsError(f"{where} must be a three-component array")
    return [number(component, f"{where}[{index}]") for index, component in enumerate(value)]


READERS = {"vector": vector, "number": number, "count": count}


def face_sample_options(value, where):
    """(samples, min, max, area): a count per face, or "auto" from min to max
    with one sample per `area` of face (None for the mesh's median face)."""
    if not isinstance(value, dict) or len(value) != 1:
        raise SettingsError(f"{where} must contain exactly fixed or auto")
    if "fixed" in value:
        fixed = count(value["fixed"], f"{where}.fixed")
        return fixed, 1, fixed, None
    if "auto" not in value:
        raise SettingsError(f"{where} must contain exactly fixed or auto")
    auto = value["auto"]
    check_keys(auto, ("min", "max", "area"), f"{where}.auto")
    minimum, maximum = count(auto["min"], f"{where}.auto.min"), count(auto["max"], f"{where}.auto.max")
    if minimum > maximum:
        raise SettingsError(f"{where}.auto min must be no greater than max")
    area = auto["area"]
    if area != "median" and number(area, f"{where}.auto.area") <= 0:
        raise SettingsError(f"{where}.auto.area must be positive or 'median'")
    return "auto", minimum, maximum, None if area == "median" else float(area)


FIT_GROUPS = {
    "poses": ("samples", "denoise"),
    "optimise": ("steps", "batch", "laplacian", "normal_weight", "surface_weight", "surface_margin"),
}
FIT_KEYS = tuple(key for keys in FIT_GROUPS.values() for key in keys)


def load_fit(value, variant, where):
    """Read probe reference, optimisation and path scoring settings."""
    if "prune" in value:
        raise SettingsError(f"{where}.prune is gone: fits keep every start triangle")
    if "hashes" in value:
        raise SettingsError(f"{where}.hashes is gone: launcher/bakes.lock records what a fit made")
    for group, keys in FIT_GROUPS.items():
        for key in keys:
            if key in value:
                raise SettingsError(f"{where}.{key} moved to {where}.{group}.{key}")
    check_keys(value, (*FIT_GROUPS, "score"), where)
    values = {}
    for group, keys in FIT_GROUPS.items():
        table = value[group]
        check_keys(table, keys, f"{where}.{group}")
        values.update(table)
    if variant.triangles is None:
        raise SettingsError(f"{where} needs the variant's triangles, the budget its start is simplified to")
    fit = SimpleNamespace(**{key: values.get(key) for key in FIT_KEYS})
    for key in ("samples", "steps", "batch"):
        if getattr(fit, key) is not None:
            setattr(fit, key, count(values[key], f"{where}.{key}"))
    fit.score = load_fields(value["score"], {"every_ms": count, "size": pixel_size}, f"{where}.score")
    fit.denoise = boolean(values["denoise"], f"{where}.poses.denoise")
    fit.laplacian = number(values["laplacian"], f"{where}.laplacian")
    fit.normal_weight = number(values["normal_weight"], f"{where}.normal_weight")
    for key in ("surface_weight", "surface_margin"):
        value = number(values[key], f"{where}.{key}")
        if value < 0:
            raise SettingsError(f"{where}.{key} must be nonnegative")
        setattr(fit, key, value)
    return fit


def load_variant(value, steps, where):
    homes = {"shading": "objects.mesh_renderer.shading", "visibility": "objects.mesh_renderer.visibility",
             "fit": "objects.mesh_renderer.fit", "indirect": "objects.mesh_renderer.indirect"}
    if isinstance(value, dict):
        for name, home in homes.items():
            if name in value:
                raise SettingsError(f"{where}.{name} moved to {home}")
    check_keys(value, ("name",), where, optional=("triangles", "ceiling"))
    variant = SimpleNamespace(name=text(value["name"], f"{where}.name"), triangles=None,
                              ceiling=count(value["ceiling"], f"{where}.ceiling") if "ceiling" in value else None)
    if steps.simplify:
        if "triangles" not in value:
            raise SettingsError(f"{where}.triangles is required when geometry.simplify is present")
        variant.triangles = count(value["triangles"], f"{where}.triangles")
    elif "triangles" in value:
        raise SettingsError(f"{where}.triangles needs geometry.simplify")
    return variant


def load_visibility(table, where="visibility"):
    """Keep triangles seen from inside the scene camera's region."""
    source = text(table.get("source", "camera_region"), f"{where}.source")
    if source == "camera_path":
        raise SettingsError(f"{where}.source camera_path is gone; use camera_region: camera path views are for scoring only")
    if source != "camera_region":
        raise SettingsError(f"{where}.source must be camera_region")
    check_keys(table, ("rounds",), where, optional=("source",))
    return SimpleNamespace(source=source, rounds=count(table["rounds"], f"{where}.rounds"))


LEGACY_PROCESS_HOMES = {
    "alpha_mask": "[geometry] alpha_mask",
    "visibility": "objects.mesh_renderer.visibility",
    "thin": "[geometry] thin",
    "light": "scene [bake]",
    "simplify": "[geometry] simplify",
}


def load_process(process, steps):
    """The seed shared by every random import step."""
    if isinstance(process, dict):
        for name, home in LEGACY_PROCESS_HOMES.items():
            if name in process:
                raise SettingsError(f"[process.{name}] moved to {home}")
    check_keys(process, (), "process", optional=("seed",))
    steps.seed_given = "seed" in process
    steps.seed = integer(process["seed"], "process.seed") if steps.seed_given else 0


def load_geometry(table, steps):
    """The optional steps that decide which source triangles remain."""
    check_keys(table, (), "geometry", optional=("alpha_mask", "bodies", "cards", "thin", "curves", "simplify", "meshlet_triangles", "lod", "morph",
                                                "pictures", "probes", "walls"))
    steps.curves = boolean(table.get("curves", False), "geometry.curves")
    steps.meshlet_triangles = count(table.get("meshlet_triangles", MESHLET_TRIANGLES), "geometry.meshlet_triangles")
    steps.lod = boolean(table.get("lod", LOD), "geometry.lod")
    steps.morph = boolean(table.get("morph", MORPH), "geometry.morph")
    if steps.morph and not steps.lod:
        raise SettingsError("geometry.morph needs geometry.lod")
    if not 4 <= steps.meshlet_triangles <= 256:
        raise SettingsError("geometry.meshlet_triangles must be between 4 and 256")
    if "alpha_mask" in table:
        alpha_mask = table["alpha_mask"]
        check_keys(alpha_mask, ("keep_alpha",), "geometry.alpha_mask")
        steps.alpha_keep = number(alpha_mask["keep_alpha"], "geometry.alpha_mask.keep_alpha")
    steps.cards = None
    if "cards" in table or steps.alpha_keep is not None:
        cards = table.get("cards", {})
        where = "geometry.cards"
        check_keys(cards, (), where, optional=("epsilon", "area_cost", "never", "always"))
        if steps.alpha_keep is None:
            raise SettingsError("geometry.cards needs geometry.alpha_mask")
        epsilon = number(cards.get("epsilon", CARD_EPSILON), f"{where}.epsilon")
        cost = number(cards.get("area_cost", CARD_AREA_COST), f"{where}.area_cost")
        if epsilon <= 0:
            raise SettingsError(f"{where}.epsilon must be positive")
        if cost < 0:
            raise SettingsError(f"{where}.area_cost must be nonnegative")
        never = strings(cards.get("never", []), f"{where}.never")
        always = strings(cards.get("always", []), f"{where}.always")
        if set(never) & set(always):
            raise SettingsError("geometry.cards names a material in both never and always")
        steps.cards = SimpleNamespace(never=never, always=always, epsilon=epsilon, area_cost=cost)
    if "thin" in table:
        steps.thin = load_fields(table["thin"], {"material": text, "keep": number}, "geometry.thin")
    if "simplify" in table:
        steps.simplify = load_fields(table["simplify"], {
            "dense_edge": number, "seal_seams": boolean, "colour_deviation": number}, "geometry.simplify")
        if steps.simplify.colour_deviation <= 0:
            raise SettingsError("geometry.simplify.colour_deviation must be above 0")
    steps.fit = SimpleNamespace(probes=load_probes(table["probes"]) if "probes" in table else None)
    if steps.fit.probes is not None and not steps.simplify:
        raise SettingsError("geometry.probes shapes a fit, which needs geometry.simplify")
    steps.pictures = boolean(table.get("pictures", False), "geometry.pictures")
    if steps.pictures and steps.fit.probes is None:
        raise SettingsError("geometry.pictures judges faces from the probes, which need geometry.probes")
    steps.bodies = boolean(table.get("bodies", False), "geometry.bodies")
    if steps.bodies and (steps.fit.probes is None or steps.alpha_keep is None):
        raise SettingsError("geometry.bodies stands for cut-out plants, which need geometry.alpha_mask and geometry.probes")
    steps.walls = load_fields(table["walls"], {"texel": number}, "geometry.walls") if "walls" in table else None
    if steps.walls is not None:
        if steps.walls.texel <= 0:
            raise SettingsError("geometry.walls.texel must be above 0")
        if steps.fit.probes is None:
            raise SettingsError("geometry.walls judges walls from the probes, which need geometry.probes")


def load_probes(table, where="geometry.probes"):
    """Extra fit views from probes spread through the camera's region (r3d/views/probes.py): `spacing`
    world units apart, each face `face` pixels square; an unset one is the probes' own default."""
    check_keys(table, (), where, optional=("spacing", "face"))
    probes = SimpleNamespace(spacing=number(table["spacing"], f"{where}.spacing") if "spacing" in table else None,
                             face=count(table["face"], f"{where}.face") if "face" in table else None)
    if probes.spacing is not None and probes.spacing <= 0:
        raise SettingsError(f"{where}.spacing must be positive")
    return probes


SEAM_POLICIES = ("weld", "lock", "free")
# How a rule's objects are matched into shapes: by vertices and triangles, or also by surface
# (objects/surface_match.py), so copies whose triangles or materials differ share one shape.
SHAPE_MATCHES = ("exact", "surface")
# Whether a rule's prototypes take an impostor level: by the measured switch (auto), as their only level whatever it
# measures (always), or not at all (never).
IMPOSTOR_AUTO, IMPOSTOR_ALWAYS, IMPOSTOR_NEVER = IMPOSTOR_POLICIES = ("auto", "always", "never")


def load_object_meshes(table):
    """Closed rules for selecting carved objects and joining their seams and shapes."""
    if "overrides" in table:
        raise SettingsError("[objects] overrides is unsupported; use [[objects.meshes]]")
    check_keys(table, (), "objects", optional=("meshes",))
    rules = table.get("meshes", [])
    if not isinstance(rules, list):
        raise SettingsError("objects.meshes must be an array of tables")
    for index, rule in enumerate(rules):
        where = f"objects.meshes[{index}]"
        check_keys(rule, ("match",), where, optional=("seam", "shape", "impostor"))
        match = rule["match"]
        check_keys(match, (), f"{where}.match", optional=("material", "object"))
        if len(match) != 1:
            raise SettingsError(f"{where}.match needs exactly one of material/object")
        for selector, pattern in match.items():
            text(pattern, f"{where}.match.{selector}")
        if "seam" in rule and rule["seam"] not in SEAM_POLICIES:
            raise SettingsError(f"{where}.seam must be one of {', '.join(SEAM_POLICIES)}")
        if "shape" in rule and rule["shape"] not in SHAPE_MATCHES:
            raise SettingsError(f"{where}.shape must be one of {', '.join(SHAPE_MATCHES)}")
        if "impostor" in rule and rule["impostor"] not in IMPOSTOR_POLICIES:
            raise SettingsError(f"{where}.impostor must be one of {', '.join(IMPOSTOR_POLICIES)}")
    return rules


def thinned_triangles(thin, labels, material_names):
    """Which triangles `geometry.thin` thins: every one of its material, before the keep draw."""
    import numpy as np

    if not thin:
        return np.zeros(len(labels), dtype=bool)
    return np.isin(labels, [index for index, name in enumerate(material_names) if name == thin.material])


def match_meshes(tri_o, labels, object_names, material_names, rules):
    """Resolve mesh rules once per source object; overlapping rules are ambiguous."""
    selected = {}
    for rule in rules:
        hits = []
        for obj in sorted(set(tri_o)):
            match = rule["match"]
            names = ([object_names[obj]] if "object" in match else
                     [material_names[m] for m in set(labels[tri_o == obj])])
            if any(fnmatchcase(name, next(iter(match.values()))) for name in names):
                if obj in selected:
                    raise SettingsError(f"mesh rules overlap on {object_names[obj]!r}")
                hits.append(obj)
                selected[obj] = rule
        if not hits:
            raise SettingsError(f"mesh rule {rule['match']!r} matches no object or material")
    return selected


def active_mesh_rules(src, settings, *, carve):
    """Resolve the mesh rules a carving import runs; a bare import runs none."""
    rules = settings.meshes if carve else ()
    return match_meshes(src.tri_o, src.tri_m, src.object_names, src.names, rules) if rules else {}


def load_import_settings(path):
    """One mesh asset: its source, output and opt-in processing. With only
    those, the mesh is imported as authored."""
    path = pathlib.Path(path).resolve()
    with open(path, "rb") as source:
        values = tomllib.load(source)
    for name, home in (("visibility", "objects.mesh_renderer.visibility"), ("lighting", "scene [bake]")):
        if name in values:
            raise SettingsError(f"[{name}] moved to {home}")
    check_keys(values, ("source", "output"), "settings", optional=("materials", "process", "geometry", "variants", "skin", "objects"))
    skin = values.get("skin", {})
    check_keys(skin, (), f"{path}: skin", optional=("lighting",))
    lighting = skin.get("lighting", "direct")
    if lighting not in SKIN_LIGHTING:
        raise SettingsError(f"{path}: skin.lighting must be one of {', '.join(SKIN_LIGHTING)}")
    source = values["source"]
    check_keys(source, ("path", "credit"), "source", optional=("clips",))
    for name in ("path", "credit"):
        text(source[name], f"source.{name}")
    source["path"] = (path.parent / source["path"]).resolve()
    if source["path"].suffix.lower() not in SOURCE_SUFFIXES:
        raise SettingsError(f"source.path has an unsupported extension; supported: {', '.join(SOURCE_SUFFIXES)}")
    if "clips" in source:
        if source["path"].suffix.lower() != BLEND_SUFFIX:
            raise SettingsError("source.clips names the actions a .blend exports; this source is not one")
        source["clips"] = strings(source["clips"], "source.clips")
        if len(set(source["clips"])) != len(source["clips"]):
            raise SettingsError(f"{path}: duplicate clip names")
    output = values["output"]
    if "directory" in output:
        raise SettingsError("output.directory is gone: a mesh is a bake product, made into the bake cache "
                            "(bake/bake.py), never beside its import")
    check_keys(output, (), "output", optional=("name", "position_scale"))
    materials = values.get("materials", {})
    check_keys(materials, (), "materials", optional=("double_sided",))
    steps = SimpleNamespace(seed=0, seed_given=False, alpha_keep=None, thin=None, simplify=None, fit=None)
    load_process(values.get("process", {}), steps)
    load_geometry(values.get("geometry", {}), steps)
    if steps.seed_given and not steps.thin and steps.alpha_keep is None:
        raise SettingsError("process.seed needs geometry.thin or geometry.alpha_mask")
    if "variants" in values:
        variants = values["variants"]
        if not isinstance(variants, list) or not variants:
            raise SettingsError("variants must be a non-empty array of tables")
        if "name" in output:
            raise SettingsError("output.name is for an import without variants; each variant names its own mesh")
        variants = [load_variant(variant, steps, f"variants[{index}]") for index, variant in enumerate(variants)]
        names = [variant.name for variant in variants]
        if len(set(names)) != len(names):
            raise SettingsError("variants names must be unique")
        budgets = [(variant.triangles,
                    variant.ceiling if variant.ceiling is not None and
                    (variant.triangles is None or variant.ceiling < variant.triangles) else None)
                   for variant in variants]
        if len(set(budgets)) != len(budgets):
            raise SettingsError("variants with the same triangle budgets would produce the same mesh")
    else:
        if steps.simplify:
            raise SettingsError("geometry.simplify needs variants, each with its triangles budget")
        variants = [SimpleNamespace(name=text(output.get("name"), "output.name"), triangles=None)]
    if steps.curves and any(variant.triangles is None for variant in variants):
        raise SettingsError("geometry.curves needs a start triangle budget in every variant")
    meshes = load_object_meshes(values.get("objects", {}))
    if meshes and not steps.simplify:
        raise SettingsError("objects.meshes needs geometry.simplify")
    return SimpleNamespace(
        path=path, source=source, mesh_dir=path.parent,
        position_scale=count(output["position_scale"], "output.position_scale") if "position_scale" in output else None,
        double_sided=set(strings(materials.get("double_sided", []), "materials.double_sided")), seed=steps.seed,
        alpha_keep=steps.alpha_keep, thin=steps.thin, curves=steps.curves, simplify=steps.simplify,
        named=("variants" in values),
        meshes=meshes,
        meshlet_triangles=steps.meshlet_triangles, lod=steps.lod, morph=steps.morph, fit=steps.fit,
        variants=variants, skin_lighting=lighting,
        bodies=steps.bodies, cards=steps.cards, pictures=steps.pictures, walls=steps.walls)


def source_files(settings):
    """The source and every file it reads: an OBJ's sibling MTL and textures; a glTF binary or an FBX holds its own."""
    from r3d.obj import TEXTURE_KEYS, load_mtl

    path = settings.source["path"]
    if path.suffix.lower() in (*ASSET_SUFFIXES, BLEND_SUFFIX):
        return [path]
    material = path.with_suffix(".mtl")
    files = {path, material}
    for entry in load_mtl(material).values():
        for name in TEXTURE_KEYS:
            if name in entry:
                files.add((path.parent / entry[name]).resolve())
    return sorted(files)


def lfs_pointer_oid(path) -> bytes | None:
    with path.open("rb") as source:
        lines = source.read(1024).splitlines()
    if not lines or lines[0] != b"version https://git-lfs.github.com/spec/v1":
        return None
    oids = [line.removeprefix(b"oid sha256:") for line in lines if line.startswith(b"oid sha256:")]
    if len(oids) != 1 or re.fullmatch(rb"[0-9a-f]{64}", oids[0]) is None:
        raise SettingsError(f"{path}: malformed Git LFS pointer; run git lfs pull --exclude=\"\"")
    return oids[0]


def content_checksum(path):
    """An LFS pointer and its hydrated contents identify the same source."""
    import hashlib

    oid = lfs_pointer_oid(path)
    return oid if oid is not None else hashlib.sha256(path.read_bytes()).hexdigest().encode()


def source_digest(settings):
    """Hash source contents and relative names, including hydrated LFS objects."""
    import hashlib
    import os

    digest = hashlib.sha256()
    for path in source_files(settings):
        digest.update(pathlib.Path(os.path.relpath(path, settings.source["path"].parent)).as_posix().encode())
        digest.update(b"\0" + content_checksum(path))
    return digest.hexdigest()


def rotation_matrix(degrees):
    """Rows of the rotation for Euler angles [pitch, yaw, roll] in degrees:
    right-handed, applied roll about z first, then pitch about x, then yaw
    about y."""
    pitch, yaw, roll = (math.radians(angle) for angle in degrees)
    sx, cx, sy, cy, sz, cz = math.sin(pitch), math.cos(pitch), math.sin(yaw), math.cos(yaw), math.sin(roll), math.cos(roll)
    rx = ((1, 0, 0), (0, cx, -sx), (0, sx, cx))
    ry = ((cy, 0, sy), (0, 1, 0), (-sy, 0, cy))
    rz = ((cz, -sz, 0), (sz, cz, 0), (0, 0, 1))

    def product(a, b):
        return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)) for i in range(3))

    return product(ry, product(rx, rz))


def placement_matrix(rotation, scale):
    """Rotation times scale, the 3x3 a placed mesh's model units go through,
    as rows. The one place the rotation convention is written down."""
    matrix = rotation_matrix(rotation)
    return tuple(tuple(matrix[i][j] * scale[j] for j in range(3)) for i in range(3))


def rotate(degrees, vector_):
    matrix = rotation_matrix(degrees)
    return [sum(matrix[i][j] * vector_[j] for j in range(3)) for i in range(3)]


def color_fits(color):
    return all(math.isfinite(value) and 0 <= value <= 1 for value in color)


def light_values(light, where):
    if not color_fits(light["color"]):
        raise SettingsError(f"{where}.color must be linear components in 0..1")
    if light["intensity"] < 0:
        raise SettingsError(f"{where}.intensity must be nonnegative")
    if "range" in light and light["range"] <= 0:
        raise SettingsError(f"{where}.range must be positive")
    if "outer_angle" in light and not 0 <= light["inner_angle"] < light["outer_angle"] <= SPOT_MAX_ANGLE:
        raise SettingsError(f"{where}: spot angles need 0 <= inner_angle < outer_angle <= {SPOT_MAX_ANGLE:g} degrees")
    return light


def load_environment_light(kind, table, where):
    """Sky and ambient are scene settings, not objects."""
    fields = LIGHT_FIELDS[kind]
    check_keys(table, tuple(fields), where)
    light = {"type": kind, "mode": LIGHT_MODE_BAKED}
    for name, reader in fields.items():
        light[name] = READERS[reader](table[name], f"{where}.{name}")
    return light_values(light, where)


def world_placement(scene, obj):
    """The authored object-to-world transform, composed in source axes through the object's parents."""
    import numpy as np

    by_name = {item.name: item for item in scene.objects}
    matrix, position = np.asarray(obj.matrix), np.asarray(obj.position)
    while obj.parent is not None:
        obj = by_name[obj.parent]
        position = obj.matrix @ position + obj.position
        matrix = obj.matrix @ matrix
    return SimpleNamespace(matrix=matrix, position=position)


def load_light(component, rotation, where, position=(0.0, 0.0, 0.0)):
    """A light placed by its object: a directional light shines from the object's +Y axis turned by its rotation;
    a point light sits at the object's position; a spot sits there and shines along -Y turned by the rotation."""
    if not isinstance(component, dict):
        raise SettingsError(f"{where} must be a table")
    component = COMPONENT_DEFAULTS["light"] | component
    kind = component["type"]
    if kind not in PUNCTUAL_LIGHTS:
        raise SettingsError(f"{where}.type must be directional, point or spot: sky and ambient are scene settings")
    fields = {name: reader for name, reader in LIGHT_FIELDS[kind].items() if name not in PLACED_LIGHT_FIELDS}
    check_keys(component, ("type", *fields), where, optional=("mode",))
    mode = component["mode"]
    if mode not in LIGHT_MODES:
        raise SettingsError(f"{where}.mode must be one of {', '.join(LIGHT_MODES)}")
    if kind in LOCAL_LIGHTS and mode != LIGHT_MODE_BAKED:
        raise SettingsError(f"{where}: a {kind} light is baked only; give it mode = \"{LIGHT_MODE_BAKED}\"")
    light = {"type": kind, "mode": mode}
    if kind == "directional":
        light["direction"] = rotate(rotation, LIGHT_AXIS)
    else:
        light["position"] = [float(x) for x in position]
    if kind == "spot":
        light["axis"] = [-x for x in rotate(rotation, LIGHT_AXIS)]
    for name, reader in fields.items():
        light[name] = READERS[reader](component[name], f"{where}.{name}")
    return light_values(light, where)


def load_camera(component, where):
    check_keys(component, (), where, optional=("half_fov_short_tan", "near_z", "region", "background"))
    component = COMPONENT_DEFAULTS["camera"] | component
    camera = SimpleNamespace(half_fov_short_tan=number(component["half_fov_short_tan"], f"{where}.half_fov_short_tan"),
                             near_z=number(component["near_z"], f"{where}.near_z"),
                             background=colour_rgb(component["background"], f"{where}.background"))
    if camera.half_fov_short_tan <= 0 or camera.near_z <= 0:
        raise SettingsError(f"{where}: half_fov_short_tan and near_z must be positive")
    return camera


def load_scene_clip(value, base, where):
    animation = (base / text(value, where)).resolve()
    if not animation.name.endswith(clip_name.SUFFIX) or not animation.is_file():
        raise SettingsError(f"{where} {value!r} is not an {clip_name.SUFFIX} file")
    clip = clip_name.clip_id(animation)
    if len(clip.encode("utf-8")) >= NAME_BYTES:
        raise SettingsError(f"{where}: clip id {clip!r} exceeds the pack's {NAME_BYTES - 1}-byte limit")
    return SimpleNamespace(animation=animation, clip=clip)


def load_director(table, base, where):
    check_keys(table, ("timeline", "bind"), where, optional=("wrap", "play"))
    table = COMPONENT_DEFAULTS["director"] | table
    timeline = text(table["timeline"], f"{where}.timeline")
    clip = load_scene_clip(timeline + clip_name.SUFFIX, base, f"{where}.timeline")
    clip.wrap = text(table["wrap"], f"{where}.wrap")
    if clip.wrap not in DIRECTOR_WRAP_NAMES:
        raise SettingsError(f"{where}.wrap must be hold or loop")
    clip.play = boolean(table["play"], f"{where}.play")
    bindings = table["bind"]
    if not isinstance(bindings, dict) or not 1 <= len(bindings) <= DIRECTOR_BINDINGS_MAX:
        raise SettingsError(f"{where}.bind must have 1..{DIRECTOR_BINDINGS_MAX} entries")
    clip.bind = {identifier(role, f"{where}.bind track"): identifier(target, f"{where}.bind.{role}")
                 for role, target in bindings.items()}
    hashes = {name_hash(role) for role in clip.bind}
    if HASH_NONE in hashes or len(hashes) != len(clip.bind):
        raise SettingsError(f"{where}.bind track hashes must be unique and nonzero")
    return clip


def constraint_weight_fits(weight):
    return CONSTRAINT_WEIGHT_MIN <= weight <= CONSTRAINT_WEIGHT_MAX


def constraint_weight(value, where):
    weight = number(value, where)
    if not constraint_weight_fits(weight):
        raise SettingsError(f"{where} must be in {CONSTRAINT_WEIGHT_MIN}..{CONSTRAINT_WEIGHT_MAX}")
    return weight


def load_constraint(table, where, readers, defaults):
    check_keys(table, ("sources",), where, optional=(*readers, "weight"))
    sources = table["sources"]
    if not isinstance(sources, list) or not 1 <= len(sources) <= CONSTRAINT_SOURCES_MAX:
        raise SettingsError(f"{where}.sources must have 1..{CONSTRAINT_SOURCES_MAX} entries")
    parsed = []
    for index, source in enumerate(sources):
        spot = f"{where}.sources[{index}]"
        check_keys(source, ("target",), spot, optional=("weight",))
        parsed.append(SimpleNamespace(target=text(source["target"], f"{spot}.target"),
                                      weight=constraint_weight(source.get("weight", CONSTRAINT_WEIGHT_MAX), f"{spot}.weight")))
    values = defaults | table
    for key, reader in readers.items():
        if key in table:
            values[key] = reader(table[key], f"{where}.{key}")
    values["sources"] = parsed
    values["weight"] = constraint_weight(values["weight"], f"{where}.weight")
    return SimpleNamespace(**values)


def load_position_constraint(table, where):
    constraint = load_constraint(table, where, dict(binding_mode=text, translation_offset=vector),
                                 COMPONENT_DEFAULTS["position_constraint"])
    if constraint.binding_mode not in BINDING_MODES:
        raise SettingsError(f"{where}.binding_mode must be one of {', '.join(BINDING_MODES)}")
    return constraint


def load_aim_constraint(table, where):
    readers = dict(aim_vector=vector, up_vector=vector, world_up_type=text, world_up_vector=vector,
                   world_up_object=text, rotation_offset=vector)
    constraint = load_constraint(table, where, readers, COMPONENT_DEFAULTS["aim_constraint"])
    constraint.world_up_object = getattr(constraint, "world_up_object", None)
    if constraint.world_up_type not in WORLD_UP_TYPES:
        raise SettingsError(f"{where}.world_up_type must be one of {', '.join(WORLD_UP_TYPES)}")
    object_up = constraint.world_up_type in WORLD_UP_OBJECT_TYPES
    if object_up != (constraint.world_up_object is not None):
        raise SettingsError(f"{where}.world_up_object is required for object_up and object_rotation_up only")
    for key in ("aim_vector", "up_vector"):
        if not any(getattr(constraint, key)):
            raise SettingsError(f"{where}.{key} must be nonzero")
    return constraint


def load_hinge(table, where):
    check_keys(table, ("axis", "min", "max"), where, optional=("angle",))
    table = COMPONENT_DEFAULTS["hinge"] | table
    values = {key: number(table[key], f"{where}.{key}") for key in ("min", "max")}
    return SimpleNamespace(axis=vector(table["axis"], f"{where}.axis"), **values,
                           angle=number(table["angle"], f"{where}.angle"))


def load_renderer(component, base, where, kind):
    optional = ("variant", "bake", "shading", "visibility", "fit", "indirect", "colour_set", "backdrop")
    check_keys(component, ("mesh",), where, optional=optional if kind == "mesh_renderer" else ("variant",))
    component = COMPONENT_DEFAULTS["mesh_renderer"] | component
    path = (base / text(component["mesh"], f"{where}.mesh")).resolve()
    if not path.is_file():
        raise SettingsError(f"{where}.mesh {component['mesh']!r} is not a file")
    settings = load_import_settings(path)
    if settings.named:
        wanted = text(component.get("variant"), f"{where}.variant") if "variant" in component else None
        if wanted is None:
            raise SettingsError(f"{where}.variant is required: {component['mesh']!r} has variants")
        match = [variant for variant in settings.variants if variant.name == wanted]
        if not match:
            raise SettingsError(f"{where}.variant {wanted!r} is not in {component['mesh']!r}")
        variant = match[0]
    elif "variant" in component:
        raise SettingsError(f"{where}.variant: {component['mesh']!r} has no variants")
    else:
        variant = settings.variants[0]
    bake = boolean(component["bake"], f"{where}.bake")
    face_samples = None
    if "shading" in component:
        shading = component["shading"]
        if shading == "smooth":
            pass
        elif isinstance(shading, dict):
            check_keys(shading, ("flat",), f"{where}.shading")
            face_samples = face_sample_options(shading["flat"], f"{where}.shading.flat")
        else:
            raise SettingsError(f"{where}.shading must be smooth or {{ flat = ... }}")
    visibility = load_visibility(component["visibility"], f"{where}.visibility") if "visibility" in component else None
    if "fit" in component and settings.fit.probes is None:
        raise SettingsError(f"{where}.fit requires the import's geometry.probes; camera path views are for scoring only")
    fit = load_fit(component["fit"], variant, f"{where}.fit") if "fit" in component else None
    indirect = True
    if "indirect" in component:
        if boolean(component["indirect"], f"{where}.indirect"):
            raise SettingsError(f"{where}.indirect can only be false")
        indirect = False
    if not bake and (face_samples or visibility or fit or not indirect):
        raise SettingsError(f"{where} bake = true is required for shading, visibility, fit or indirect")
    colour_set = component.get("colour_set")
    if "colour_set" in component and (type(colour_set) is not int or not 0 <= colour_set <= U16_MAX):
        raise SettingsError(f"{where}.colour_set must fit the renderer colour-set field")
    backdrop = boolean(component["backdrop"], f"{where}.backdrop") if "backdrop" in component else False
    return SimpleNamespace(settings=settings, variant=variant, bake=bake, face_samples=face_samples, visibility=visibility,
                           fit=fit, indirect=indirect, colour_set=colour_set, backdrop=backdrop)


def make_job(settings, renderer, obj, asset_name, asset_path, bake):
    """One mesh to write: its import, the renderer that decides its look, the scene object it belongs to
    (None for a bare import), where it is written and the scene bake settings it is traced with (None for albedo)."""
    asset_path = asset_path.with_suffix(BUNDLE_SUFFIX)
    return SimpleNamespace(settings=settings, renderer=renderer, object=obj, asset_name=asset_name, asset_path=asset_path,
                           bake=bake)


def albedo_jobs(settings):
    """The jobs of a bare import: each variant's authored albedo, written beside the import file."""
    jobs = []
    for variant in settings.variants:
        renderer = SimpleNamespace(settings=settings, variant=variant, bake=False, face_samples=None, visibility=None,
                                   fit=None, indirect=True)
        jobs.append(make_job(settings, renderer, None, variant.name, settings.mesh_dir / f"{variant.name}{BUNDLE_SUFFIX}", None))
    return jobs


RENDERERS = ("mesh_renderer", "skinned_renderer")
DIRECTOR_WRAP_NAMES = {"hold": "clamp", "loop": "loop"}
DIRECTOR_BINDINGS_MAX = read_define(SCENE_OWNER.with_name("scene_format.h"), "SCENE_ASSET_DIRECTOR_BINDINGS_MAX")
REQUIRED = object()
CAMERA_HALF_FOV_SHORT_TAN = 0.62
CAMERA_NEAR_Z = 1.0
CONTACT_SHAPES = ("blob", "feet", "silhouette")
CONTACT_STRENGTH = 0.75  # SCENE_CONTACT_STRENGTH_DEFAULT; reading it here would move every bake key
COMPONENT_DEFAULTS = {
    "mesh_renderer": {"mesh": REQUIRED, "bake": False},
    "skinned_renderer": {"mesh": REQUIRED},
    "camera": {"half_fov_short_tan": CAMERA_HALF_FOV_SHORT_TAN, "near_z": CAMERA_NEAR_Z, "background": 0},
    "light": {"type": "directional", "mode": LIGHT_MODE_REALTIME, "color": [1.0, 1.0, 1.0], "intensity": 1.0},
    "contact_shadow": {"shape": REQUIRED, "strength": CONTACT_STRENGTH},
    "animator": {"wrap": "loop"},
    "director": {"timeline": REQUIRED, "bind": REQUIRED, "wrap": "hold", "play": False},
    "position_constraint": {"sources": REQUIRED, "binding_mode": BINDING_MODES[0], "translation_offset": ZERO_VECTOR,
                            "weight": CONSTRAINT_WEIGHT_MAX},
    "aim_constraint": {"sources": REQUIRED, "aim_vector": SCENE_FORWARD, "up_vector": SCENE_UP, "world_up_type": WORLD_UP_TYPES[0],
                       "world_up_vector": SCENE_UP, "rotation_offset": ZERO_VECTOR, "weight": CONSTRAINT_WEIGHT_MAX},
    "hinge": {"axis": REQUIRED, "min": REQUIRED, "max": REQUIRED, "angle": 0.0},
}
COMPONENTS = tuple(COMPONENT_DEFAULTS)


def check_components(parts, parent, where):
    rules = (
        (all(kind in parts for kind in RENDERERS), "cannot combine mesh_renderer and skinned_renderer"),
        ("animator" in parts and "skinned_renderer" not in parts, "animator requires a skinned_renderer"),
        (parent is not None and any(kind in parts for kind in ("camera", "light", "skinned_renderer")),
         "camera, light or skinned_renderer does not allow a parent"),
    )
    for violates, message in rules:
        if violates:
            raise SettingsError(f"{where}: {message}")


def load_contact_shadow(table, parts, where):
    """The ground shadow a renderer's object casts: scene_contact_t's shape and strength."""
    check_keys(table, ("shape",), where, optional=("strength",))
    table = COMPONENT_DEFAULTS["contact_shadow"] | table
    if not any(kind in parts for kind in RENDERERS):
        raise SettingsError(f"{where} requires a mesh_renderer or skinned_renderer")
    shape, strength = table["shape"], number(table["strength"], f"{where}.strength")
    if shape not in CONTACT_SHAPES:
        raise SettingsError(f"{where}.shape must be one of {', '.join(CONTACT_SHAPES)}")
    if shape == "feet" and "skinned_renderer" not in parts:
        raise SettingsError(f"{where}.shape: feet requires a skinned_renderer")
    if not 0 <= strength <= 1:
        raise SettingsError(f"{where}.strength must be between 0 and 1")
    percent = strength * 100
    if not math.isclose(percent, round(percent), abs_tol=1e-6):
        raise SettingsError(f"{where}.strength must be a whole percent, such as 0.1")
    return SimpleNamespace(shape=shape, strength=strength)


def load_animator(table, renderer, where):
    check_keys(table, (), where, optional=("clips", "default_clip", "wrap"))
    table = COMPONENT_DEFAULTS["animator"] | table
    available = renderer.settings.source.get("clips", [])
    clips = strings(table["clips"], f"{where}.clips") if "clips" in table else available
    if not clips or len(set(clips)) != len(clips) or (available and any(clip not in available for clip in clips)):
        raise SettingsError(f"{where}.clips must select unique import source.clips")
    default = table.get("default_clip")
    if default is not None and default not in clips:
        raise SettingsError(f"{where}.default_clip must name one of its clips")
    wrap = table["wrap"]
    if wrap not in ANIM_WRAPS:
        raise SettingsError(f"{where}.wrap must be loop or clamp")
    return SimpleNamespace(clips=clips, default_clip=default, wrap=wrap)


def load_object(value, base, where):
    check_keys(value, ("name",), where, optional=("parent", "position", "rotation", "scale", *COMPONENTS))
    present = [name for name in value if name in COMPONENTS]
    check_components(present, value.get("parent"), where)
    obj = SimpleNamespace(
        name=text(value["name"], f"{where}.name"),
        parent=text(value["parent"], f"{where}.parent") if "parent" in value else None,
        position=vector(value["position"], f"{where}.position") if "position" in value else [0.0, 0.0, 0.0],
        rotation=vector(value["rotation"], f"{where}.rotation") if "rotation" in value else [0.0, 0.0, 0.0],
        scale=vector(value["scale"], f"{where}.scale") if "scale" in value else [1.0, 1.0, 1.0])
    if not all(axis > 0 for axis in obj.scale):
        raise SettingsError(f"{where}.scale must be positive on every axis")
    obj.matrix = placement_matrix(obj.rotation, obj.scale)
    obj.identity = obj.position == [0.0] * 3 and obj.rotation == [0.0] * 3 and obj.scale == [1.0] * 3
    identifier(obj.name, f"{where}.name")
    components = {}
    for name in present:
        table, spot = value[name], f"{where}.{name}"
        if name in RENDERERS:
            components[name] = load_renderer(table, base, spot, name)
        elif name == "light":
            components[name] = load_light(table, obj.rotation, spot, obj.position)
        elif name == "camera":
            components[name] = load_camera(table, spot)
        elif name == "director":
            components[name] = load_director(table, base, spot)
        elif name == "position_constraint":
            components[name] = load_position_constraint(table, spot)
        elif name == "aim_constraint":
            components[name] = load_aim_constraint(table, spot)
        elif name == "hinge":
            components[name] = load_hinge(table, spot)
        elif name == "contact_shadow":
            components[name] = load_contact_shadow(table, present, f"scene.objects {obj.name!r}.contact_shadow")
    if "animator" in value:
        components["animator"] = load_animator(value["animator"], components["skinned_renderer"], f"{where}.animator")
    obj.components = {name: components[name] for name in present}
    return obj


def load_indirect_look(table):
    """The scene's `[indirect]` look controls; each defaults to the physical 1.0."""
    check_keys(table, (), "scene.indirect", optional=("intensity", "albedo_boost"))
    look = SimpleNamespace(intensity=number(table.get("intensity", 1.0), "scene.indirect.intensity"),
                           albedo_boost=number(table.get("albedo_boost", 1.0), "scene.indirect.albedo_boost"))
    if look.intensity < 0:
        raise SettingsError("scene.indirect.intensity must not be negative")
    if look.albedo_boost <= 0:
        raise SettingsError("scene.indirect.albedo_boost must be positive")
    return look


def load_bake(table):
    """The scene's bake settings: ray offset, colour merging, bounced light and local occlusion."""
    check_keys(table, ("ray_offset", "colour_merge_step"), "scene.bake", optional=("indirect", "ao"))
    bake = SimpleNamespace(ray_offset=number(table["ray_offset"], "scene.bake.ray_offset"),
                           colour_merge_step=count(table["colour_merge_step"], "scene.bake.colour_merge_step"),
                           indirect=None, ao=None)
    if "indirect" in table:
        bake.indirect = load_fields(table["indirect"], {"bounces": count, "rays": count}, "scene.bake.indirect")
    if "ao" in table:
        ao = table["ao"]
        check_keys(ao, ("distance", "rays"), "scene.bake.ao", optional=("strength", "indirect"))
        bake.ao = SimpleNamespace(distance=number(ao["distance"], "scene.bake.ao.distance"),
                                  rays=count(ao["rays"], "scene.bake.ao.rays"),
                                  strength=number(ao.get("strength", 1.0), "scene.bake.ao.strength"),
                                  indirect=boolean(ao.get("indirect", False), "scene.bake.ao.indirect"))
        if bake.ao.distance <= 0:
            raise SettingsError("scene.bake.ao.distance must be positive")
        if not 0.0 <= bake.ao.strength <= 1.0:
            raise SettingsError("scene.bake.ao.strength must be between 0 and 1")
    return bake


def load_demo_assets(path) -> list[str]:
    """The demo folder names in a manifest's `demo` list,
    each checked by identifier()."""
    path = pathlib.Path(path)
    try:
        with path.open("rb") as source:
            values = tomllib.load(source)
        check_keys(values, ("demo",), "demo assets")
        names = strings(values["demo"], "demo")
        return [identifier(name, f"demo[{index}]") for index, name in enumerate(names)]
    except (SettingsError, tomllib.TOMLDecodeError) as error:
        raise SettingsError(f"{path}: {error}") from error


def flight_clip(scene, camera_obj):
    """The animation file and track path of a director driving this camera."""
    objects = {obj.name: obj for obj in scene.objects}
    suffixes = {}
    target, suffix = camera_obj, ""
    while target is not None and target.name not in suffixes:
        suffixes[target.name] = suffix
        suffix = "/" + target.name + suffix
        target = objects.get(target.parent)

    found = None
    for obj in scene.objects:
        director = obj.components.get("director")
        if director is None:
            continue
        paths = {role + suffixes[target] for role, target in director.bind.items() if target in suffixes}
        if not paths:
            continue
        if not director.animation.is_file():
            raise SettingsError(f"camera path animation is missing: {director.animation}")
        tracks, _ = tracks_asset.decode(tracks_asset.bake(director.animation))
        path = next((track["path"] for track in tracks
                     if track["root"] == tracks_asset.ROOT_SCENE and track["path"] in paths), None)
        if path is not None:
            if found is not None:
                raise SettingsError(f"camera {camera_obj.name}: directors {found[0]} and {obj.name} both drive it")
            found = (obj.name, director.animation, path)
    return found[1:] if found is not None else None


def flight_camera(scene):
    """The first camera object and its bound flight, or None."""
    for obj in scene.objects:
        if "camera" in obj.components and (flight := flight_clip(scene, obj)) is not None:
            return obj, flight
    return None


def seal_camera(scene):
    """The region and near plane for leak probes, or None without a scene camera."""
    if scene is None or scene.camera is None:
        return None
    return scene.region, scene.camera.components["camera"].near_z


def load_scene(path):
    """A scenario: objects with transforms and components, the sky and
    ambient settings, and the tone map the lit meshes use."""
    path = pathlib.Path(path).resolve()
    with open(path, "rb") as source:
        values = tomllib.load(source)
    check_keys(values, ("objects",), "scene",
               optional=("tonemap_white", "sky", "ambient", "indirect", "bake"))
    objects = values["objects"]
    if not isinstance(objects, list) or not objects:
        raise SettingsError("scene.objects must be a non-empty array of tables")
    objects = [load_object(item, path.parent, f"scene.objects[{index}]") for index, item in enumerate(objects)]
    names = [item.name for item in objects]
    if len(set(names)) != len(names):
        raise SettingsError("scene.objects names must be unique")
    renderers = [(item, item.components[kind]) for item in objects for kind in RENDERERS if kind in item.components]
    first_camera = None
    region = None
    for index, item in enumerate(objects):
        if "camera" in item.components:
            table = values["objects"][index]["camera"]
            if "region" in table:
                if first_camera is not None:
                    raise SettingsError("only the first camera may have a region")
                bounds = table["region"]
                where = f"scene.objects[{index}].camera.region"
                check_keys(bounds, ("min", "max"), where)
                region = (vector(bounds["min"], f"{where}.min"), vector(bounds["max"], f"{where}.max"))
            if first_camera is None:
                first_camera = item
        director = item.components.get("director")
        if director is not None:
            for role, target in director.bind.items():
                if target not in names:
                    raise SettingsError(f"director {item.name}: {role} binds missing object {target!r}")
    if not renderers:
        raise SettingsError("scene.objects needs a mesh_renderer or skinned_renderer")
    lights = [item.components["light"] for item in objects if "light" in item.components]
    for name in ("sky", "ambient"):
        if name in values:
            lights.append(load_environment_light(name, values[name], f"scene.{name}"))
    bake = load_bake(values["bake"]) if "bake" in values else None
    if any(component.bake for _, component in renderers) and bake is None:
        raise SettingsError("scene [bake] is required: a renderer has bake = true")
    jobs = []
    scene_name = scene_id(path)
    for item, component in renderers:
        effective = None
        if component.bake:
            if not component.indirect and bake.indirect is None:
                raise SettingsError("objects.mesh_renderer.indirect = false needs scene.bake.indirect")
            effective = SimpleNamespace(
                ray_offset=bake.ray_offset, colour_merge_step=bake.colour_merge_step,
                indirect=bake.indirect if component.indirect else None, ao=bake.ao)
            asset_name = f"{scene_name}.{item.name}"
            asset_path = path.parent / f"{asset_name}{BUNDLE_SUFFIX}"
        else:
            asset_name = component.variant.name
            asset_path = component.settings.mesh_dir / f"{asset_name}{BUNDLE_SUFFIX}"
        try:
            too_long = len(asset_name.encode("ascii")) >= NAME_BYTES
        except UnicodeEncodeError:
            too_long = True
        if too_long:
            raise SettingsError(f"scene.objects {item.name!r}: asset name {asset_name!r} exceeds the pack's {NAME_BYTES - 1}-byte limit")
        jobs.append(make_job(component.settings, component, item, asset_name, asset_path, effective))
    scene = SimpleNamespace(
        path=path, objects=objects, renderers=jobs, bake=bake,
        camera=first_camera, region=region, lights=lights,
        tonemap_white=number(values["tonemap_white"], "scene.tonemap_white") if "tonemap_white" in values else None,
        indirect=load_indirect_look(values.get("indirect", {})))
    lit = any(item.renderer.bake for item in jobs)
    runtime_lit = any("skinned_renderer" in item.components for item in objects)
    if scene.tonemap_white is not None and scene.tonemap_white < 0:
        raise SettingsError("scene.tonemap_white must be nonnegative")
    if any(light["type"] == "sky" for light in lights) and not lit:
        raise SettingsError("scene sky is read by no placed mesh: only baked renderers read it")
    if any(light["type"] in LOCAL_LIGHTS for light in lights) and not lit:
        raise SettingsError("scene point and spot lights are read by no placed mesh: only baked renderers and "
                            "their probes read them")
    sources = {item.renderer.visibility.source for item in jobs if item.renderer.visibility}
    bounced = bool(bake and bake.indirect and any(item.renderer.indirect for item in jobs if item.renderer.bake))
    if bake and bake.ao:
        scaled = any(light["type"] == "ambient" for light in lights) or (bake.ao.indirect and bounced)
        if not scaled:
            raise SettingsError("scene.bake.ao scales the ambient light or, with indirect = true, the bounce light "
                                "a baked renderer takes bounced light: the scene has neither")
        if bake.ao.indirect and not bounced:
            raise SettingsError("scene.bake.ao.indirect is read by no placed mesh: no baked renderer takes bounced light")
    if "indirect" in values and not bounced:
        raise SettingsError("scene indirect settings is read by no placed mesh")
    region_users = any(item.renderer.fit or ("mesh_renderer" in item.object.components and item.settings.simplify)
                       for item in jobs)
    for name, present, needed in (("lights", bool(lights), lit or (runtime_lit and bool(lights))),
                                  ("tonemap_white", scene.tonemap_white is not None, lit or (runtime_lit and scene.tonemap_white is not None)),
                                  # A closed double_sided shell's near skin faces the region (mesh_import.far_skins).
                                  ("camera region", region is not None, "camera_region" in sources
                                   or any(far_skin_region(item.settings, scene) is not None for item in jobs)
                                   or (region is not None and region_users))):
        if needed and not present:
            raise SettingsError(f"scene {name} is required: a placed mesh has a step that reads it")
        if present and not needed:
            raise SettingsError(f"scene {name} is read by no placed mesh")
    for item in jobs:
        if item.renderer.bake and not item.object.identity:
            raise SettingsError(f"scene.objects {item.object.name!r}: a baked renderer is traced where it "
                                "sits, so its transform must be identity")
    return scene


def scene_mesh_renderer(scene, name):
    """The named static mesh renderer job in a loaded scene, or None; SettingsError when two share the name."""
    jobs = [job for job in scene.renderers if job.object.name == name and "mesh_renderer" in job.object.components]
    if len(jobs) > 1:
        raise SettingsError(f"scene objects: {len(jobs)} mesh renderers are named {name!r}")
    return jobs[0] if jobs else None
