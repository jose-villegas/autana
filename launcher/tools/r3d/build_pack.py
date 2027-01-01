#!/usr/bin/env python3
"""Write the asset packs: one pack per root asset, named after it.

    python launcher/tools/r3d/build_pack.py -o DIR [--image FILE] [PATH ...] [--replace NAME=FILE ...]
                                            [--skip-unlocked FILE]
    python launcher/tools/r3d/build_pack.py --pack-of ID [PATH ...]
    python launcher/tools/r3d/build_pack.py --formats
    python launcher/tools/r3d/build_pack.py --export ARCHIVE

Each PATH is an .import.toml, a .scene.toml, an .anim.toml, an .image.toml, an
.icons.toml, a .curve.toml, a .sound.toml or a folder searched for these
roots; with none, launcher/main is searched. An app's demo_assets.toml adds
launcher/demo/NAME for each NAME in its `demo` list; one inside launcher/demo
is refused. A folder reached twice is searched once. A root is a file nothing
else names: NAME.scene.toml is pack NAME, holding the scene entry NAME, every
mesh, skin, skeleton and clip it names; an NAME.import.toml no scene places is
pack NAME, holding its variants; an NAME.anim.toml no scene names is pack
NAME, holding its one clip; an NAME.image.toml is pack NAME, holding its one
picture; an NAME.icons.toml is pack NAME, holding an image entry per icon,
each named by the icon; an NAME.curve.toml is pack NAME, holding its one table
entry; an NAME.sound.toml is pack NAME, holding its one sound.
A NAME.pack.toml makes its folder one pack NAME instead:
every root under that folder puts its entries there, and folder packs do
not nest. `development = true` limits a folder pack to development images;
host builds and bake discovery include every pack. `render = "PATH"` names a
.render.toml, relative to the .pack.toml, that the pack holds as its render
settings entry (render/settings/render_asset.py). A mesh is the entry
<id>.bundle that mesh_import.py wrote, and its pack id is that id; a scene (r3d/scene_asset.py), a clip
(anim/tracks_asset.py), a picture (gfx/image_asset.py), a curve
(gfx/curve_asset.py) and an icon (gfx/icons_asset.py) are baked here from
their files, each with its stem for
id but an icon. Every scene, clip and mesh is mirrored into the engine frame
on the way in (asset/engine_frame.py); a picture, an icon, a curve or a sound
has no 3D frame. Ids are unique within a pack, whatever their type. A skinned mesh also brings
its <mesh id>.skin, its rig's skeleton and each clip in its source.clips
(docs/render/animation/Skeleton-and-Skin.md). Each pack is written to DIR/<name>.apak;
--image also writes the partition image, the pack directory and every pack.
A single .scene.toml can reuse the pack after checking its bytes and inputs
against DIR/.pack-inputs.json. Images and --skip-unlocked always rebuild.
Every mesh and sound come from the bake cache by launcher/bakes.lock (bake/bake.py):
the user cache, or --bake-cache DIR, or AUTANA_BAKE_CACHE when a process sets
it. What the cache lacks is downloaded, so a cold cache needs the network once;
--offline never downloads, and a bake that is not available fails, naming
each; --skip-unlocked FILE instead leaves out a pack whose bakes only lack
their lock rows, writing its name to FILE. The lock is this repository's,
and it serves a scene in another autana checkout (a folder holding
launcher/bakes.lock) too: its bakes are this lock's by key, which reads their
sources by content, so a source that differs from this checkout's fails
unlocked, naming it. A mesh of a scene outside any checkout is the file
beside it.
--formats prints, as JSON, every versioned entry format this tool writes and
its version: each writer it loads reads its version from the reader's header
(build/c_header.py read_version), so a reader can tell whether this checkout
writes the packs it reads. An unversioned format (LMSH) is not covered.
--export writes ARCHIVE, a .tar.gz of the files of this checkout
the tools read when they run, which run from it unpacked anywhere, with no
git (r3d/tool_export.py); an application carries it to build packs for its
own reader's formats.
It exits 3 when a file it was given, or one that file names, is refused: a
setting it does not know, a value out of range, broken TOML. Anything else
that fails, a wrong argument or a bake that is not available among them, exits
another status, so a caller can tell them apart without reading the message.
--pack-of prints the pack that holds entry ID. Run from the repository
root; standard library only, and no mesh or sound is baked. Packs are build
products, never committed.
"""

import argparse
import contextlib
import functools
import hashlib
import json
import math
import os
import pathlib
from types import SimpleNamespace
import sys
import tempfile
import tomllib

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from bake import bake  # noqa: E402
from build import c_header  # noqa: E402
from build.c_header import read_define  # noqa: E402
from docs.producer import DEPENDS_FOLDER  # noqa: E402
from audio import sound_asset  # noqa: E402
from anim import tracks_asset  # noqa: E402
from asset.engine_frame import to_engine  # noqa: E402
from gfx import icons_asset, image_asset, curve_asset  # noqa: E402
from asset.asset_pack import NAME_BYTES, PackError, build_pack, parse_pack  # noqa: E402
from asset.asset_directory import build_directory, parse_directory  # noqa: E402
from r3d import mesh_bundle, mesh_asset, scene_asset, scene_name, skin_asset, skin_pack, lcol_asset  # noqa: E402
from r3d.import_settings import SettingsError, albedo_jobs, load_demo_assets, load_import_settings, load_scene  # noqa: E402
from r3d.mesh_asset import TYPE as LIT_MESH  # noqa: E402
from r3d.batch.copy_batches import f32  # noqa: E402
from r3d import sh_probe_settings  # noqa: E402
from r3d.sh_probe_asset import SUFFIX as PROBES, TYPE as SH_PROBES  # noqa: E402
from render.settings import render_asset  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[3]
DEFAULT_SEARCH = REPO / "launcher" / "main"
DEMO = REPO / "launcher" / "demo"
SCENE, IMPORT, CLIP = scene_name.SUFFIX, ".import.toml", tracks_asset.SUFFIX
IMAGE, ICONS = image_asset.SUFFIX, icons_asset.SUFFIX
SOUND = sound_asset.SUFFIX
CURVE = curve_asset.SUFFIX
ROOTS = (IMPORT, SCENE, CLIP, IMAGE, ICONS, CURVE, SOUND)
BAKED_HERE = (SCENE, CLIP, IMAGE, ICONS, CURVE)  # entries baked from their file here; meshes and sounds come from the cache
FETCHED = (mesh_bundle.SUFFIX, SOUND)
FOLDER_PACK = ".pack.toml"
PACK_DEVELOPMENT, PACK_RENDER = "development", "render"
PACK_SUFFIX = ".apak"
# The environment variable naming a folder whose packs stand in for the tree's in a development image: how a
# scratch bake gets onto a board. An image that ships refuses it.
STAND_INS = "AUTANA_STAND_IN_PACKS"
# The exit status for a refused input file, and what its readers raise.
REFUSED_STATUS = 3
REFUSED = (SettingsError, PackError, tracks_asset.TracksError, scene_asset.SceneError, image_asset.ImageError,
           icons_asset.IconsError, sound_asset.SoundError, tomllib.TOMLDecodeError)


class ArgumentError(SettingsError):
    """The command names something that is not there."""


def naming(load, path):
    """load(path), with a refusal saying what was being read: `path`, or a file it names."""
    try:
        return load(path)
    except (SettingsError, tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        said = str(error)
        raise SettingsError(said if str(path) in said else f"while reading {path}: {said}") from error


def input_files(paths):
    """The import, scene, clip, image, curve, sound and icon set files under `paths` and app-selected demos;
    manifests inside DEMO are refused, and each folder is searched once."""
    found, searched = set(), set()
    pending = list(map(pathlib.Path, paths))
    while pending:
        path = pending.pop(0).resolve()
        if path in searched:
            continue
        searched.add(path)
        if path.is_dir():
            found.update(p for p in path.rglob("*.toml") if p.name.endswith((*ROOTS, FOLDER_PACK)))
            for manifest in sorted(path.rglob("demo_assets.toml")):
                if manifest.is_relative_to(DEMO.resolve()):
                    raise SettingsError(f"{manifest}: only an app names demo assets")
                for name in load_demo_assets(manifest):
                    demo = DEMO / name
                    if not demo.is_dir():
                        raise SettingsError(f"{manifest}: no demo folder for {name!r}")
                    pending.append(demo)
        elif not path.exists():
            raise ArgumentError(f"{path}: no such file or folder")
        elif path.name.endswith((*ROOTS, FOLDER_PACK)):
            found.add(path)
        else:
            raise ArgumentError(f"{path}: not an .import.toml, a .scene.toml, an .anim.toml, an .image.toml, "
                                "an .icons.toml, a .curve.toml, a .sound.toml, a .pack.toml or a folder")
    return sorted(found)


def add_entry(entries, key, source, root):
    """Adds entry `key` from `source`; ids are unique within a pack, whatever their type."""
    if entries.setdefault(key, source) != source:
        raise SettingsError(f"{root}: {entries[key]} and {source} both make entry {key!r}: "
                            "ids are unique within a pack, so rename one")


def scene_entries(path, scene):
    """{entry id: its source} of a scene's pack: its entry, meshes and animation clips."""
    entries = {}
    add_entry(entries, scene_name.scene_id(path), path, path)
    for item in scene.renderers:
        add_entry(entries, item.asset_name, item.asset_path, path)
    for obj in scene.objects:
        if "director" in obj.components:
            director = obj.components["director"]
            add_entry(entries, director.clip, director.animation, path)
    return entries


@functools.cache
def folder_packs(folder):
    """{NAME.pack.toml path: (development-only, its .render.toml or None)}, with settings validated."""
    found = {}
    for path in sorted(folder.glob("*" + FOLDER_PACK)):
        try:
            values = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as error:
            raise SettingsError(f"{path}: {error}") from None
        unknown = values.keys() - {PACK_DEVELOPMENT, PACK_RENDER}
        if unknown:
            raise SettingsError(f"{path}: unknown keys {sorted(unknown)}")
        development = values.get(PACK_DEVELOPMENT, False)
        if not isinstance(development, bool):
            raise SettingsError(f"{path}: development must be a boolean")
        render = values.get(PACK_RENDER)
        if render is not None:
            render = (folder / render).resolve() if isinstance(render, str) else None
            if render is None or not render.name.endswith(render_asset.SUFFIX) or not render.is_file():
                raise SettingsError(f"{path}: render must name a {render_asset.SUFFIX} file, relative to it")
        found[path] = development, render
    return found


def folder_pack(path):
    """The NAME.pack.toml whose folder holds root `path`, or None."""
    found = [pack for folder in path.resolve().parents for pack in folder_packs(folder)]
    if len(found) > 1:
        raise SettingsError(f"{path} is under {len(found)} folder packs ({', '.join(map(str, found))}); "
                            "a folder pack holds every root under it, so they do not nest")
    return found[0] if found else None


def pack_files(paths):
    """{pack name: {entry id: its source}}, one pack per root under `paths`;
    a mesh's source is its .bundle file, a scene's its .scene.toml, a clip's
    its .anim.toml, a picture's its .image.toml."""
    return pack_jobs(paths)[0]


def pack_jobs(paths, development=True):
    """pack_files() and, for each mesh source, the job that bakes it:
    {resolved .bundle path: (job, its scene or None, the file that asks for it)}.
    Non-development images omit development-only folder packs."""
    files = input_files(paths)
    roots, placed, jobs = {}, set(), {}
    for path in files:
        if path.name.endswith(SCENE):
            scene = naming(load_scene, path)
            placed.update(item.settings.path for item in scene.renderers)
            roots[path] = scene_entries(path, scene)
            jobs.update((item.asset_path.resolve(), (item, scene, path)) for item in scene.renderers)
            placed.update(source.resolve() for source in roots[path].values() if source.name.endswith(CLIP))
    for path in files:
        if path.name.endswith(IMPORT) and path.resolve() not in placed:
            settings = naming(load_import_settings, path)
            imports = albedo_jobs(settings)
            roots[path] = {item.asset_name: item.asset_path for item in imports}
            jobs.update((item.asset_path.resolve(), (item, None, path)) for item in imports)
    for path in files:
        if path.name.endswith(CLIP) and path.resolve() not in placed:
            roots[path] = {tracks_asset.clip_id(path): path}
    for path in files:
        if path.name.endswith(FOLDER_PACK) and folder_packs(path.parent)[path][1] is not None:
            roots[path] = {}  # a pack of its render settings alone; added below
        elif path.name.endswith(IMAGE):
            roots[path] = {image_asset.image_id(path): path}
        elif path.name.endswith(SOUND):
            roots[path] = {sound_asset.sound_id(path): path}
        elif path.name.endswith(CURVE):
            roots[path] = {curve_asset.curve_id(path): path}
        elif path.name.endswith(ICONS):
            roots[path] = {name: path for name in icons_asset.names(path)}
    packs, owner = {}, {}
    for path, entries in roots.items():
        maker = folder_pack(path) or path
        if maker.name.endswith(FOLDER_PACK) and folder_packs(maker.parent)[maker][0] and not development:
            continue
        name = maker.name
        for suffix in (FOLDER_PACK, *ROOTS):
            name = name.removesuffix(suffix)
        if owner.setdefault(name, maker) != maker:
            raise SettingsError(f"two roots make a pack named {name!r}: {owner[name]} and {maker}")
        pack = packs.setdefault(name, {})
        render = folder_packs(maker.parent)[maker][1] if maker.name.endswith(FOLDER_PACK) else None
        for key, source in (entries | {render_asset.ENTRY: render} if render else entries).items():
            add_entry(pack, key, source, maker)
    holder = {}
    for name, entries in packs.items():
        for entry, source in entries.items():
            if source.name.endswith(render_asset.SUFFIX):
                continue  # every pack has its own render settings
            if entry in holder:
                raise SettingsError(f"{entry!r} is named by packs {holder[entry]!r} and {name!r}: "
                                    "a shared asset needs a pack of its own, which is not built yet")
            holder[entry] = name
    return packs, jobs


def checkout_of(path):
    """The autana checkout holding `path`: the nearest folder above it with launcher/bakes.lock; None for none."""
    lock = bake.LOCK.relative_to(REPO)
    return next((folder for folder in pathlib.Path(path).resolve().parents if (folder / lock).is_file()), None)


def locked_jobs(jobs):
    """The `jobs` (pack_jobs()'s) whose bakes come from this repository's lock: those of a source in a
    checkout, this one or another. Bake keys read sources by content, never by path, so a source another checkout
    holds unchanged keys as this one's does."""
    return {path: job for path, job in jobs.items() if checkout_of(path) is not None}


def probes_beside(entries):
    """{entry id: its file} of the probe grids that `entries`' scenes outside any checkout ask for, each beside its
    scene as its meshes are."""
    asking = [source for source in entries.values() if source.name.endswith(SCENE) and checkout_of(source) is None
              and sh_probe_settings.load(source) is not None]
    grids = [source.with_name(scene_name.scene_id(source) + PROBES) for source in asking]
    return {grid.name: grid for grid in grids}


def pack_bytes(paths, replace=(), cache=None, offline=False, unlocked=None,
               max_influences=skin_asset.DEFAULT_INFLUENCES, development=True, host_provenance=False, record=None):
    """{pack name: its bytes}. Every mesh and sound come from the bake cache by its locked key (bake/bake.py),
    `cache` or the user cache, downloading what it lacks unless `offline`; each --replace NAME=FILE takes
    mesh NAME from FILE instead and is never fetched. The lock is this repository's, for its own scenes
    and those of another checkout (locked_jobs); a mesh of a scene or import outside any (a test's or a
    scratch scene) is the file beside it. With `unlocked` a list, a
    pack whose bakes only lack their lock rows (bake.BakeUnlocked) is left out and its name appended.
    The uncached skin step adds rig entries with `max_influences` weights per vertex.
    `development=False` omits development-only folder packs. `host_provenance` records the
    source bundle and texture pack digests of each mesh for host id captures.
    Returns None if `record` verifies the complete output already on disk."""
    packs, jobs = pack_jobs(paths) if development else pack_jobs(paths, development=False)
    replaced = {}
    for item in replace:
        mesh, _, file = item.partition("=")
        holder = next((entries for entries in packs.values() if mesh in entries), None)
        if holder is None or not holder[mesh].name.endswith((mesh_bundle.SUFFIX,)):
            raise ArgumentError(f"--replace {mesh}: no such mesh")
        replaced[mesh] = pathlib.Path(file)
    locked = locked_jobs(jobs)
    if record and record.matches(packs, jobs, locked, PACK_SUFFIX):
        return None
    owner = {source.resolve(): name for name, entries in packs.items() for source in entries.values()}
    wanted = {}
    for found in bake.bakes_in(packs, locked):
        if found.packed and found.output.removesuffix(found.suffix) not in replaced:
            # A texture bake joins the pack of the mesh it textures.
            entry = found.start if found.kind == "texture" else found
            source = found.scene.path if found.kind == "sh_probes" else entry.tree
            wanted.setdefault(owner[source.resolve()], []).append(found)
    lock, cache = bake.read_lock(), cache or bake.default_cache()
    fetched, errors = {}, []
    for name in sorted(packs):
        try:
            fetched.update((found.tree.resolve(), path) for found, path in
                           bake.fetch_all(wanted.get(name, []), lock, cache, offline).items())
        except bake.BakeUnlocked as error:
            if unlocked is None:
                errors.append(error)
            else:
                unlocked.append(name)
        except bake.BakeMissing as error:
            errors.append(error)
    if errors:
        error = bake.BakeUnlocked if all(isinstance(item, bake.BakeUnlocked) for item in errors) else bake.BakeMissing
        raise error("\n".join(map(str, errors)))
    packs = {name: entries for name, entries in packs.items() if name not in (unlocked or ())}
    unkeyed = [f"{name}/{entry}" for name, entries in packs.items() for entry, source in entries.items()
               if source.name.endswith(FETCHED) and entry not in replaced
               and source.resolve() in locked and source.resolve() not in fetched]
    if unkeyed:
        raise bake.BakeMissing("no bake keys these meshes, so the cache cannot give them and the tree's "
                               "copy is never taken: " + ", ".join(unkeyed))
    original_packs = packs
    packs = {name: {entry: fetched.get(source.resolve(), source) for entry, source in entries.items()}
             for name, entries in packs.items()}
    for name, entries in packs.items():
        entries.update((mesh, file) for mesh, file in replaced.items() if mesh in entries)
        entries.update(probes_beside(entries))
    missing = [str(source) for sources in packs.values() for source in sources.values() if not source.is_file()]
    if missing:
        raise bake.BakeMissing("no baked mesh or probe grid at " + ", ".join(missing)
                               + "; run mesh_import.py, or bake.py bake --kind sh_probes, first")
    result = {}
    for name, sources in sorted(packs.items()):
        texture_packs = {found.start.tree.resolve(): fetched[found.tree.resolve()].read_bytes()
                         for found in wanted.get(name, []) if found.kind == "texture"}
        bundle_rows, bundle_copies, rest_parts, provenance = [], {}, {}, []
        for key, source in sources.items():
            if source.suffix == mesh_bundle.SUFFIX:
                data = source.read_bytes()
                rows, bundle_copies[key] = mesh_bundle.decode(data)
                if key in replaced:
                    rows = mesh_bundle.rename_rest(rows, bundle_copies[key], key)
                rest_parts[key] = mesh_bundle.rest_parts(rows, bundle_copies[key], allow_empty=True)[1:]
                bundle_rows.extend(row for row in rows if row[1] not in mesh_bundle.CARRIED_TYPES)
                if host_provenance:
                    texture = texture_packs.get(original_packs[name][key].resolve())
                    bundle_hash = hashlib.sha256(data).digest()
                    texture_hash = hashlib.sha256(texture).digest() if texture is not None else bytes(len(bundle_hash))
                    provenance.extend(mesh.encode("ascii").ljust(NAME_BYTES, b"\0") + bundle_hash + texture_hash
                                      for mesh, kind, _ in rows if kind == LIT_MESH)
        entry_rows = [pack_entry(key, source, engine_frame=False, cache=cache, offline=offline,
                                 copies=bundle_copies, rest_parts=rest_parts)
                      for key, source in sorted(sources.items())
                      if source.suffix != mesh_bundle.SUFFIX]
        entry_rows.extend(bundle_rows)
        for texture in texture_packs.values():
            entry_rows.extend((key, kind, data) for key, (kind, data) in parse_pack(texture).items())
        mesh_rows = [(key, original_packs[name][key], data) for key, kind, data in entry_rows
                     if kind == LIT_MESH and key in original_packs[name] and original_packs[name][key].resolve() in jobs]
        additions = skin_pack.entries(mesh_rows, jobs, cache or bake.default_cache(), offline, max_influences)
        skin_pack.append(entry_rows, additions, dict(original_packs[name]))
        entry_rows.extend((found.output, SH_PROBES,
                         fetched[found.tree.resolve()].read_bytes())
                        for found in wanted.get(name, []) if found.kind == "sh_probes")
        mirrored = []
        for key, kind, data in entry_rows:
            try:
                mirrored.append((key, kind, to_engine(kind, data)))
            except ValueError as error:
                raise SettingsError(f"entry {key!r}: {error}") from error
        validate_colour_sets(mirrored)
        validate_scene_tracks(mirrored)
        if provenance:
            header = REPO / "launcher/tools/render/render_host.h"
            entry = read_define(header, "RENDER_HOST_BAKE_PROVENANCE_NAME")
            kind = read_define(header, "RENDER_HOST_BAKE_PROVENANCE_TYPE").encode("ascii")
            mirrored.append((entry, kind, b"".join(provenance)))
        result[name] = build_pack(sorted(mirrored))
    return result


def validate_scene_tracks(rows):
    """Validate writers and parent scale curves from the clips in the pack."""
    scenes = {name: scene_asset.decode(data) for name, kind, data in rows if kind == scene_asset.TYPE}
    decoded = {name: tracks_asset.decode(data) for name, kind, data in rows if kind == tracks_asset.TYPE}
    clips = {name: tracks for name, (tracks, _) in decoded.items()}
    durations = {name: duration for name, (_, duration) in decoded.items()}
    for name, scene in scenes.items():
        try:
            scene_asset.check_writers(scene, clips, durations)
            scene_asset.check_clip_scales(scene, clips)
        except scene_asset.SceneError as error:
            raise SettingsError(f"{name}: {error}") from error


def validate_colour_sets(rows):
    """Validate each scene renderer against its mesh and optional LCOL owner."""
    entries = {name: (kind, data) for name, kind, data in rows}
    colour_set_counts = {}
    for name, kind, data in rows:
        if kind == lcol_asset.TYPE and len(data) >= lcol_asset.HEADER.size and name.endswith(lcol_asset.NAME_SUFFIX):
            _, _, count, _, _ = lcol_asset.HEADER.unpack_from(data)
            colour_set_counts[name.removesuffix(lcol_asset.NAME_SUFFIX)] = count
    for name, kind, data in rows:
        if kind != scene_asset.TYPE:
            continue
        scene = scene_asset.decode(data, colour_set_counts=colour_set_counts)
        copy_sets = {}
        for batch in scene["batches"]:
            sets = {colour_set for *_, colour_set in batch["copies"]}
            copy_sets[batch["renderer"]] = sets
            if batch["far_renderer"] is not None:
                copy_sets[batch["far_renderer"]] = sets
        for index, row in enumerate(scene["renderers"] + scene["skinned_renderers"]):
            if row["mesh"] not in entries:
                raise SettingsError(f"{name}: renderer mesh is missing")
            mesh_kind, mesh = entries[row["mesh"]]
            if mesh_kind != LIT_MESH:
                raise SettingsError(f"{name}: renderer mesh has the wrong type")
            if "colour_set" not in row:
                header = mesh_asset.read_mesh_header(mesh)
                if not (header.colors_at or header.face_at):
                    raise SettingsError(f"{name}: skinned renderer requires a coloured mesh")
                continue
            try:
                colors = entries.get(lcol_asset.name_for_mesh(row["mesh"]))
            except PackError:
                if row["colour_set"] != scene_asset.COLOUR_SET_OWN:
                    raise
                colors = None
            if row["colour_set"] == scene_asset.COLOUR_SET_OWN:
                header = mesh_asset.read_mesh_header(mesh)
                if colors is not None or not (header.colors_at or header.face_at):
                    raise SettingsError(f"{name}: own colours require a coloured mesh without LCOL")
            else:
                if colors is None or colors[0] != lcol_asset.TYPE:
                    raise SettingsError(f"{name}: colour set requires an LCOL entry")
                for colour_set in copy_sets.get(index, {row["colour_set"]}):
                    lcol_asset.validate_mesh(colors[1], mesh, colour_set)


IDENTITY = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def batch_name(owner, mesh):
    """The entity of `owner`'s copies of `mesh`: as its copies were named, less their number."""
    return mesh_bundle.copy_name(owner, mesh, "copies")


def copy_far(mesh, rows):
    """The shape's shared impostor id and representable SCNE error."""
    far = rows[0].get("far", "")
    if any(row.get("far", "") != far for row in rows):
        raise SettingsError(f"{mesh}: copies must agree on their far mesh")
    if not far:
        return None, 0.0
    error = rows[0].get("far_error", 0.0)
    if any(row.get("far_error", 0.0) != error for row in rows):
        raise SettingsError(f"{mesh}: copies must agree on their far error")
    try:
        stored = f32(error)
    except OverflowError as exc:
        raise SettingsError(f"{mesh}: far error must fit an f32") from exc
    if not math.isfinite(stored) or stored <= 0:
        raise SettingsError(f"{mesh}: far error must be finite and positive")
    return far, stored


def expand_copies(scene, copies, rest_parts=None):
    """The scene with one child for each rest part after the first, and one batch child per copy shape."""
    objects, renderers = list(scene.objects), list(scene.renderers)
    rest_parts = {} if rest_parts is None else rest_parts
    for item in scene.renderers:
        several = rest_parts.get(item.asset_name) or copies.get(item.asset_name)
        if several and "contact_shadow" in item.object.components:
            raise SettingsError(f"scene.objects {item.object.name!r}.contact_shadow: {item.asset_name} is packed as "
                                "parts or copies, and a shadow is sized from one renderer's mesh")
        for index, mesh in enumerate(rest_parts.get(item.asset_name, ()), 1):
            obj = SimpleNamespace(name=mesh_bundle.part_name(item.object.name, index), matrix=IDENTITY,
                                  position=[0.0, 0.0, 0.0], parent=item.object.name, components={"mesh_renderer": {}})
            objects.append(obj)
            renderers.append(SimpleNamespace(object=obj, asset_name=mesh,
                                             renderer=SimpleNamespace(colour_set=getattr(item.renderer, "colour_set", None),
                                                                      backdrop=getattr(item.renderer, "backdrop", False))))
        shapes = {}
        for row in copies.get(item.asset_name, ()):
            shapes.setdefault(row["mesh"], []).append(row)
        for mesh, rows in shapes.items():
            obj = SimpleNamespace(name=batch_name(item.object.name, mesh), matrix=IDENTITY, position=[0.0, 0.0, 0.0],
                                  parent=item.object.name, components={"mesh_renderer": {}})
            objects.append(obj)
            far, error = copy_far(mesh, rows)
            alternate = (SimpleNamespace(object=obj, asset_name=far,
                                         renderer=SimpleNamespace(colour_set=scene_asset.BATCH_COLOUR_SET))
                         if far else None)
            renderers.append(SimpleNamespace(object=obj, asset_name=mesh,
                                             renderer=SimpleNamespace(copies=rows, far=alternate, far_error=error,
                                                                       backdrop=getattr(item.renderer, "backdrop", False))))
            if alternate is not None:
                renderers.append(alternate)
    return SimpleNamespace(**(vars(scene) | dict(objects=objects, renderers=renderers)))


def pack_entry(key, source, engine_frame=True, cache=None, offline=False, copies=None, rest_parts=None):
    """The pack entry `key`: a scene, clip, picture, icon, sound, curve or render settings
    baked from its recipe, or cached mesh or sound bytes. A scene, clip or mesh is in the
    engine frame unless `engine_frame` is false (the skin step matches the
    source-frame mesh)."""
    try:
        if source.suffix == bake.SOUND_SUFFIX:
            return key, sound_asset.TYPE, source.read_bytes()
        if source.name.endswith(PROBES):
            return key, SH_PROBES, to_engine(SH_PROBES, source.read_bytes()) if engine_frame else source.read_bytes()
        if source.name.endswith(SOUND):
            raise SettingsError("sound needs a cached bake: " + str(source))
        if source.name.endswith(CURVE):
            return key, curve_asset.TYPE, curve_asset.bake(source)
        if source.name.endswith(render_asset.SUFFIX):
            return key, render_asset.TYPE, render_asset.bake(source)
        if source.name.endswith(IMAGE):
            return key, *image_asset.bake(source)
        if source.name.endswith(ICONS):
            return key, image_asset.TYPE, icons_asset.bake(source, key)
        if source.name.endswith(SCENE):
            scene = expand_copies(load_scene(source), copies or {}, rest_parts)
            kind, data = scene_asset.TYPE, scene_asset.encode(scene, cache, offline)
        elif source.name.endswith(CLIP):
            kind, data = tracks_asset.TYPE, tracks_asset.bake(source)
        else:
            raise SettingsError("unsupported asset source: " + str(source))
        return key, kind, to_engine(kind, data) if engine_frame else data
    except ValueError as error:
        raise SettingsError(f"entry {key!r} ({source}): {error}") from error


def write_if_changed(path, data):
    if not path.is_file() or path.read_bytes() != data:
        path.write_bytes(data)
        return True
    return False


def write_packs(out, packs, image=None):
    """Writes each pack to out/<name>.apak, removing any other .apak there, and
    with `image` the partition image; returns the names of the packs whose
    bytes changed. Every pack is parsed first, so a bad one is never written."""
    for pack in packs.values():
        parse_pack(pack)
    out.mkdir(parents=True, exist_ok=True)
    for stale in out.glob("*" + PACK_SUFFIX):
        if stale.name.removesuffix(PACK_SUFFIX) not in packs:
            stale.unlink()
    changed = [name for name, pack in packs.items() if write_if_changed(out / f"{name}{PACK_SUFFIX}", pack)]
    if image is not None:
        data = build_directory(sorted(packs.items()))
        parse_directory(data)
        image.parent.mkdir(parents=True, exist_ok=True)
        write_if_changed(image, data)
    return changed


def stand_in(packs, folder, development):
    """Puts each pack of `folder` in place of the one of its name in `packs`, saying so."""
    files = sorted(pathlib.Path(folder).glob("*" + PACK_SUFFIX))
    if not development or not files:
        raise SettingsError(f"{STAND_INS}={folder}: " + ("it holds no pack" if development else
                                                         "only a development image takes stand-in packs"))
    for path in files:
        name = path.name.removesuffix(PACK_SUFFIX)
        if name not in packs:
            raise SettingsError(f"{path}: the image has no pack {name!r}")
        packs[name] = path.read_bytes()
        print(f"{name}{PACK_SUFFIX}: {path} stands in for the tree's")


def list_reads(paths, folder):
    """Into `folder`, a dependency list (.d) of what packing `paths` reads beside the bakes the lock pins: this
    script, the root files and each entry made from a source file. figures_runner.py sets the folder
    (docs/producer.py DEPENDS_FOLDER) to learn what a run's images were made from."""
    packs, jobs = pack_jobs(paths)
    read = {pathlib.Path(__file__).resolve(), *input_files(paths),
            *(source.resolve() for pack in packs.values() for source in pack.values() if source.resolve() not in jobs)}
    names = " ".join(path.as_posix().replace(" ", chr(92) + " ") for path in sorted(read))
    listing = tempfile.NamedTemporaryFile("w", suffix=".d", dir=folder, delete=False, encoding="utf-8", newline=chr(10))
    with listing:
        listing.write(f"packs: {names}" + chr(10))


def written_formats():
    """{define: version} of every versioned entry format this tool writes: each
    loaded writer's read_version (build/c_header.py). Exact in a fresh run of
    this script, which loads every writer at the top."""
    return dict(sorted(c_header.WRITTEN_VERSIONS.items()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="import, scene, clip or icon set files, or folders; launcher/main when omitted")
    parser.add_argument("-o", "--out", help="the folder the packs are written to")
    parser.add_argument("--image", help="also write the partition image: the pack directory and every pack")
    parser.add_argument("--development", action="store_true", help="include development-only packs in the partition image")
    parser.add_argument("--replace", action="append", default=[], metavar="NAME=FILE",
                        help="take mesh NAME from FILE: a scratch bake beside the committed ones")
    parser.add_argument("--host-provenance", action="store_true", help="record input digests for host id captures")
    parser.add_argument("--pack-of", metavar="ID", help="print the pack that holds entry ID and write nothing")
    parser.add_argument("--formats", action="store_true",
                        help="print every versioned entry format written and its version, as JSON, and write nothing")
    parser.add_argument("--export", metavar="ARCHIVE",
                        help="write the tools as one archive that runs unpacked, with no git, and build nothing")
    parser.add_argument("--bake-cache", metavar="DIR", help="the bake cache; the user cache when omitted")
    parser.add_argument("--offline", action="store_true", help="never download a bake the cache lacks")
    parser.add_argument("--max-influences", type=int, choices=skin_asset.INFLUENCES, default=skin_asset.DEFAULT_INFLUENCES,
                        help="heaviest skin influences per vertex (uncached skin step)")
    parser.add_argument("--skip-unlocked", metavar="FILE",
                        help="leave out each pack whose bakes only lack their lock rows, naming it in FILE, "
                             "one per line; any other missing bake still fails")
    args = parser.parse_args(argv)
    paths = args.paths or [DEFAULT_SEARCH]
    try:
        if args.formats:
            print(json.dumps(written_formats(), indent=1))
            return 0
        if args.export:
            from r3d import tool_export

            try:
                files, size, packed = tool_export.export(args.export)
            except tool_export.ExportError as error:
                parser.error(str(error))
            print(f"wrote {args.export}: {files} files, {size} bytes, {packed} packed")
            return 0
        if args.pack_of:
            holder = [name for name, entries in pack_files(paths).items() if args.pack_of in entries]
            if not holder:
                parser.error(f"no pack holds entry {args.pack_of!r}")
            print(holder[0])
            return 0
        if not args.out:
            parser.error("-o DIR is required")
        cache = pathlib.Path(args.bake_cache) if args.bake_cache else None
        unlocked = [] if args.skip_unlocked else None
        record = None
        if (bake.tool_cache.enabled and len(args.paths) == 1 and args.paths[0].endswith(SCENE)
                and not (args.image or args.skip_unlocked or os.environ.get(DEPENDS_FOLDER))):
            from r3d.pack_record import SceneRecord

            tools = bake.tool_cache.current()
            if tools:
                key = [written_formats(), vars(args), os.getcwd(), str(cache or bake.default_cache())]
                record = SceneRecord(pathlib.Path(args.out), pathlib.Path(paths[0]).resolve(), tools, key)
        with record.recording() if record else contextlib.nullcontext():
            packs = pack_bytes(paths, args.replace, cache, args.offline, unlocked, args.max_influences,
                               development=args.development or not args.image, host_provenance=args.host_provenance,
                               record=record)
        if packs is None:
            return 0
        if args.image and os.environ.get(STAND_INS):
            stand_in(packs, os.environ[STAND_INS], args.development)
        if os.environ.get(DEPENDS_FOLDER):
            list_reads(paths, os.environ[DEPENDS_FOLDER])
        if args.skip_unlocked:
            pathlib.Path(args.skip_unlocked).write_text("".join(f"{name}\n" for name in unlocked), newline="\n")
        for name in write_packs(pathlib.Path(args.out), packs, pathlib.Path(args.image) if args.image else None):
            print(f"wrote {name}{PACK_SUFFIX} ({len(packs[name])} bytes): " + ", ".join(sorted(parse_pack(packs[name]))))
        if record:
            record.finish(packs, PACK_SUFFIX)
    except ArgumentError as error:
        parser.error(str(error))
    except REFUSED as error:
        print(f"build_pack.py: {error}", file=sys.stderr)
        return REFUSED_STATUS
    except bake.BakeMissing as error:
        print(f"build_pack.py: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    bake.tool_cache.enabled = True
    sys.exit(main())
