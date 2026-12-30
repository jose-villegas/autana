"""Read and edit scene components, probe settings and keys files while preserving their TOML layout, and
build a clip's TRCK entry.

    scene_edit.py read SCENE.scene.toml [--out OUT.json]
    scene_edit.py set SCENE.scene.toml --set NAME.COMPONENT.FIELD=VALUE [...]
    scene_edit.py add-component SCENE.scene.toml NAME COMPONENT [--set COMPONENT.FIELD=VALUE ...]
    scene_edit.py remove-component SCENE.scene.toml NAME COMPONENT
    scene_edit.py read-probes SCENE.probes.toml [--out OUT.json]
    scene_edit.py set-probes SCENE.probes.toml [--set KEY=VALUE ...] [--remove KEY ...]
    scene_edit.py read-keys PATH.keys.toml [--out OUT.json]
    scene_edit.py set-keys PATH.keys.toml --key FROM:T:EX,EY,EZ:LX,LY,LZ [...]
    scene_edit.py read-tracks PATH.keys.toml [--out OUT.json]
    scene_edit.py set-tracks PATH.keys.toml --tracks TRACKS.json
    scene_edit.py trck PATH.keys.toml [--tracks TRACKS.json] --out OUT.trck

read-probes returns file, valid, error and keys. Each entry has key, value and line (both null when omitted),
and default (a number or "automatic" when the scene cannot supply the grid bounds).
"""

import argparse
import json
import math
import pathlib
import re
import sys
import tempfile
import tomllib

import tomlkit

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from anim import keys_file, tracks_asset  # noqa: E402
from gltf.gltf_read import KEYS_SUFFIX  # noqa: E402
from r3d import import_edit, import_settings, sh_probe_settings  # noqa: E402
from r3d.settings_cli import Refused, add_reader, emit, read_text  # noqa: E402

SCENE_SUFFIX = ".scene.toml"
KEYS_HEADER = "[[keys]]"
# A [[keys]] header line, its key bare or quoted. A line inside a multi-line string can look like one: the
# headers found must then match the parsed keys, or the write is refused.
KEYS_HEADER_LINE = re.compile(r"""\s*\[\[\s*(keys|"keys"|'keys')\s*\]\]\s*(#.*)?""")
KEY_FIELDS = ("t", "eye", "look_at")
NEW_KEY = "new"
# A track's rows: curve keys, or a clip track's blocks. Each row given to set-tracks may name its place in the
# file's list as "from"; a row without one is new.
ROWS = ("keys", "blocks")
FROM = "from"
# What binds a track to its target: a set-tracks edit keeps each as the file has it.
BINDING = ("track", "path", "field")
FIELDS = ("position", "rotation", "scale")
AXES = 3


def scene_path(text):
    """`text` as a path, refused unless it names a .scene.toml."""
    path = pathlib.Path(text)
    if not path.name.endswith(SCENE_SUFFIX):
        raise Refused(f"{path}: only a {SCENE_SUFFIX} is written, never its meshes' sources")
    return path


def load(path):
    """import_settings' reading of the scene at `path`, its refusal as Refused."""
    try:
        return import_settings.load_scene(path)
    except (import_settings.SettingsError, OSError, ValueError) as error:
        raise Refused(f"{path}: {error}") from error


def placements(path):
    """The authored objects, with shared defaults, edit locks and what read derives (`derived`)."""
    scene = load(path)
    tables = tomllib.loads(read_text(path))["objects"]
    return [
        dict(name=item.name, parent=item.parent, transform={field: getattr(item, field) for field in FIELDS},
             components={name: import_settings.COMPONENT_DEFAULTS[name] | table[name] | derived(name, component)
                         for name, component in item.components.items()},
             locked=locked_fields(item))
        for item, table in zip(scene.objects, tables)
    ]


def derived(name, component):
    """What read adds to a component beyond its file's fields, never written back: a director's keys_file."""
    return dict(keys_file=timeline_keys(component)) if name == "director" else {}


def timeline_keys(director):
    """The .keys.toml a director's timeline plays, as an absolute path; None for a clip from a .glb or .fbx.
    A timeline whose .anim.toml does not read is refused, as the bake refuses it."""
    try:
        source, _ = tracks_asset.load_source(director.animation)
    except tracks_asset.TracksError as error:
        raise Refused(str(error)) from error
    return str(source.resolve()) if is_keys_file(source) else None


def parse_assignment(text, *, scoped=False):
    """A component-field address and its TOML value."""
    target, equals, raw = text.partition("=")
    parts = target.split(".")
    if not equals or len(parts) != (2 if scoped else 3) or not all(parts):
        shape = "COMPONENT.FIELD=VALUE" if scoped else "NAME.COMPONENT.FIELD=VALUE"
        raise Refused(f"--set {text!r}: expected {shape}")
    component, field = parts[-2:]
    try:
        value = (numbers(raw, AXES, f"--set {text!r}")
                 if component == "transform" and not raw.lstrip().startswith("[")
                 else tomllib.loads("value = " + raw)["value"])
    except tomllib.TOMLDecodeError as error:
        raise Refused(f"--set {text!r}: {error}") from error
    return (*parts, value)


def numbers(text, count, where):
    """`text`'s `count` comma-separated finite numbers, refused naming `where` otherwise."""
    try:
        values = [float(value) for value in text.split(",")]
    except ValueError as error:
        raise Refused(f"{where}: {error}") from error
    if len(values) != count:
        raise Refused(f"{where}: {count} numbers, comma-separated")
    if not all(math.isfinite(value) for value in values):
        raise Refused(f"{where}: every number must be finite")
    return values


def write_changed(array, values):
    """`values` into the TOML array `array`, element by element and only where they differ, so its comments, its
    layout and the spelling of every unchanged number stay."""
    for index, value in enumerate(values):
        if array[index] != value:
            array[index] = value


def locked_fields(item):
    if any(item.components[kind].bake for kind in import_settings.RENDERERS if kind in item.components):
        return {"transform": "a baked renderer is traced where it sits"}
    if item.components.keys() & {"light", "camera"}:
        return {"transform": "moving a light or camera changes the lighting every bake traces"}
    return {}


def set_value(table, field, vector):
    """Writes `vector` into `table`'s `field`: element by element when it is there, so its comment and layout
    stay; when it is not, as a line of its own in the scene format's order (name, parent, position, rotation,
    scale), ended as the line before it is."""
    if field in table:
        write_changed(table[field], vector)
        return
    order = ("name", "parent", *FIELDS)
    before = [key for key in order[:order.index(field)] if key in table][-1]
    item = tomlkit.item(vector)
    item.trivia.trail = table[before].trivia.trail
    # Container.add would put a blank line before a sub-table that follows; inserting after a key adds nothing.
    table.value._insert_after(before, field, item)  # tomlkit is pinned exactly, so its private call holds


def checked_origins(path, origins, count):
    """Refuses unless each of `origins` (None for a new row) is one place in the file's list of `count`."""
    seen = set()
    for origin in origins:
        if origin is None:
            continue
        if not isinstance(origin, int) or isinstance(origin, bool) or not 0 <= origin < count:
            raise Refused(f"{path}: no row {origin!r}; the file's list has {count}")
        if origin in seen:
            raise Refused(f"{path}: row {origin} is named twice")
        seen.add(origin)


def document_bytes(document, original):
    """Keep CRLF on new lines tomlkit inserts into a CRLF file."""
    written = tomlkit.dumps(document)
    if b"\r\n" in original and b"\n" not in original.replace(b"\r\n", b""):
        written = written.replace("\r\n", "\n").replace("\n", "\r\n")
    return written.encode("utf-8")


def save_scene(path, document):
    """Replace the file atomically and restore its bytes if the scene refuses the edit."""
    original = path.read_bytes()
    replace(path, document_bytes(document, original))
    try:
        load(path)
    except Refused:
        replace(path, original)
        raise


def apply(path, assignments):
    """Write all component field assignments or restore the original scene."""
    objects = {item.name: item for item in load(path).objects}
    document = tomlkit.parse(read_text(path))
    tables = {str(table["name"]): table for table in document["objects"]}
    for name, component, field, value in assignments:
        if name not in objects:
            raise Refused(f"{path}: no object {name!r}")
        locked = locked_fields(objects[name])
        address = f"{component}.{field}"
        reason = locked.get(address, locked.get(component))
        if reason is not None:
            raise Refused(f"{path}: {reason}")
        table = tables[name]
        if component == "transform":
            if field not in FIELDS or not isinstance(value, list) or len(value) != AXES:
                raise Refused(f"{path}: {address} must name a transform vector with {AXES} axes")
            set_value(table, field, value)
        else:
            if component not in objects[name].components:
                raise Refused(f"{path}: {name} has no {component} component")
            held = table[component].get(field)
            if isinstance(held, list) and isinstance(value, list) and len(held) == len(value):
                write_changed(held, value)
            elif held != value:
                table[component][field] = value
    save_scene(path, document)


def change_component(path, name, component, adding, assignments):
    """Add or remove a component under the scene's component rules."""
    load(path)
    document = tomlkit.parse(read_text(path))
    table = next((item for item in document["objects"] if item["name"] == name), None)
    if table is None:
        raise Refused(f"{path}: no object {name!r}")
    if not adding:
        if component not in table:
            raise Refused(f"{path}: {name} has no {component} component")
        del table[component]
    else:
        if component in table:
            raise Refused(f"{path}: {name} already has {component}")
        fields = {}
        for owner, field, value in assignments:
            if owner != component:
                raise Refused(f"{path}: expected fields of {component}, got {owner}.{field}")
            fields[field] = value
        merged = import_settings.COMPONENT_DEFAULTS[component] | fields
        missing = [field for field, value in merged.items() if value is import_settings.REQUIRED]
        if missing:
            raise Refused(f"{path}: {component} needs {', '.join(missing)}")
        table[component] = tomlkit.table()
        table[component].update(fields)
    save_scene(path, document)


def probe_scene(path):
    return path.with_name(path.name.removesuffix(sh_probe_settings.REQUEST_SUFFIX) + SCENE_SUFFIX)


def probe_settings(path, data):
    """The loader opens a scene's sibling, even for an empty request or an edit awaiting validation."""
    with tempfile.TemporaryDirectory() as folder:
        request = pathlib.Path(folder) / path.name
        request.write_bytes(data)
        try:
            return vars(sh_probe_settings.load(probe_scene(request)))
        except (ValueError, OverflowError) as error:
            raise Refused(str(error).replace(str(request), str(path))) from error


def probe_spacing(scene):
    """Without a camera region the baker needs mesh bounds."""
    try:
        camera = import_settings.seal_camera(load(scene))
        if camera and camera[0] is not None:
            from r3d.views.probes import spacing_for

            region, near = camera
            return spacing_for(*region, None, near)
    except (Refused, ImportError):
        pass
    return "automatic"


def probe_error(scene):
    try:
        sh_probe_settings.load(scene)
    except (ValueError, OverflowError) as refusal:
        return str(refusal)
    return None


def read_probes(path):
    text = read_text(path)
    defaults = probe_settings(path, b"")
    scene = probe_scene(path)
    values, lines = {}, {}
    error = probe_error(scene)
    try:
        values = tomllib.loads(text, parse_float=lambda raw: float(raw) if math.isfinite(float(raw)) else raw)
    except tomllib.TOMLDecodeError:
        pass
    else:
        for line, kind, parts in import_edit.statements(text):
            lines.setdefault(parts[0], line)
            if kind != "key":
                break
    keys = [dict(key=name, value=values.get(name), line=lines.get(name),
                 default=default if default is not None else probe_spacing(scene))
            for name, default in defaults.items()]
    return dict(file=str(path), valid=error is None, error=error, keys=keys)


def apply_probes(path, assignments, removals):
    if not assignments and not removals:
        raise Refused("give --set KEY=VALUE or --remove KEY")
    original = path.read_bytes()
    given = "\n".join(assignments)
    known = probe_settings(path, given.encode("utf-8"))
    changes = tomllib.loads(given)
    if len(changes) != len(assignments):
        raise Refused("give one KEY=VALUE per --set")
    for name in removals:
        if name not in known or name in changes:
            raise Refused(f"--remove {name}: expected a known key without a --set")
    try:
        source = tomlkit.parse(original)
    except tomlkit.exceptions.ParseError as error:
        raise Refused(f"{path}: {error}") from error
    document = tomlkit.document()
    for key, item in source.body:
        if key is None or key.key not in removals:
            document.append(key, item)
        elif item.trivia.comment:
            document.add(tomlkit.items.Comment(item.trivia))
    # Equal TOML numbers can have different types. Only preserve the spelling the loader accepts.
    valid = probe_error(probe_scene(path)) is None
    for name, value in changes.items():
        if not valid or document.get(name) != value:
            document[name] = value
    written = document_bytes(document, original)
    probe_settings(path, written)
    if written != original:
        replace(path, written)


def is_keys_file(path):
    """Whether `path` names a camera keys file, its suffix in any case, as gltf_read finds one."""
    return path.name.lower().endswith(KEYS_SUFFIX)


def keys_path(text):
    """`text` as a path, refused unless it names a .keys.toml."""
    path = pathlib.Path(text)
    if not is_keys_file(path):
        raise Refused(f"{path}: only a {KEYS_SUFFIX} is written, never its clip's other files")
    return path


def checked_keys(path, text):
    """The keys file text's values, refused unless keys_file builds a path from them."""
    try:
        values = tomllib.loads(text)
        keys_file.build(values)
    except (tomllib.TOMLDecodeError, ValueError, OverflowError) as error:
        raise Refused(f"{path}: {error}") from error
    return values


def read_keys(path):
    """The keys file's node, animation and keys, as authored."""
    values = checked_keys(path, read_text(path))
    return dict(node=values["node"], animation=values["animation"],
                keys=[{name: key[name] for name in KEY_FIELDS} for key in values["keys"]])


def plain(value):
    """`value` as the keys files write it: a whole number without a point."""
    return int(value) if value.is_integer() else value


def parse_key(text):
    """`FROM:T:EX,EY,EZ:LX,LY,LZ` as (FROM's index, or None for new; {t, eye, look_at})."""
    parts = text.split(":")
    if len(parts) != 4:
        raise Refused(f"--key {text!r}: expected FROM:T:EX,EY,EZ:LX,LY,LZ")
    origin, *values = parts
    if origin != NEW_KEY and not (origin.isascii() and origin.isdigit()):
        raise Refused(f"--key {text!r}: FROM is a key's index in the file, or {NEW_KEY}")
    where = f"--key {text!r}"
    t, eye, look_at = ([plain(value) for value in numbers(part, count, where)]
                       for part, count in zip(values, (1, AXES, AXES)))
    return (None if origin == NEW_KEY else int(origin)), dict(t=t[0], eye=eye, look_at=look_at)


def key_tables(text):
    """(the text before the first key's comments, [(the blank and comment lines above a key, its table)], the
    trailing text). A comment above a table belongs to that table. None when the keys are not [[keys]] tables."""
    lines = text.splitlines(keepends=True)
    headers = [index for index, line in enumerate(lines) if KEYS_HEADER_LINE.fullmatch(line.rstrip("\r\n"))]
    if not headers:
        return None

    def above(end, start):
        """Where the run of blank and comment lines ending before line `end` starts, no earlier than `start`."""
        while end > start and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
            end -= 1
        return end

    leads = [above(header, headers[index - 1] + 1 if index else 0) for index, header in enumerate(headers)]
    tail = above(len(lines), headers[-1] + 1)
    ends = leads[1:] + [tail]
    tables = [("".join(lines[leads[i]:headers[i]]), "".join(lines[headers[i]:ends[i]])) for i in range(len(headers))]
    return "".join(lines[:leads[0]]), tables, "".join(lines[tail:])


def edited_table(table, key):
    """The key table text `table` with `key`'s numbers written where they changed, element by element, so every
    comment and the layout stay."""
    document = tomlkit.parse(table)
    values = document["keys"][0]
    if values["t"] != key["t"]:
        values["t"] = key["t"]  # tomlkit keeps the line's comment
    for name in ("eye", "look_at"):
        write_changed(values[name], key[name])
    return tomlkit.dumps(document)


def new_table(key, newline):
    """A key table of its own, in the keys files' layout."""
    def vector(values):
        return "[" + ", ".join(str(value) for value in values) + "]"
    lines = (KEYS_HEADER, f"t = {key['t']}", f"eye = {vector(key['eye'])}", f"look_at = {vector(key['look_at'])}")
    return "".join(line + newline for line in lines)


def apply_keys(path, keys):
    """Writes `keys` ((FROM or None, key) each, in order) as the whole list of the keys file at `path`, or nothing."""
    text = read_text(path)
    held = checked_keys(path, text)["keys"]
    checked_origins(path, [origin for origin, _ in keys], len(held))
    cut = key_tables(text)
    if cut is None:
        raise Refused(f"{path}: keys are written only as {KEYS_HEADER} tables, one per key")
    before, tables, after = cut
    if len(tables) != len(held):
        raise Refused(f"{path}: {len(held)} keys but {len(tables)} {KEYS_HEADER} tables; keys are written only as "
                      "tables, one per key")
    newline = "\r\n" if "\r\n" in text else "\n"
    written = before
    for origin, key in keys:
        if written and not written.endswith("\n"):
            written += newline  # a last table the file ended without a line end
        if origin is None:
            written += newline + new_table(key, newline)
        else:
            lead, table = tables[origin]
            written += lead + edited_table(table, key)
    written += after
    if checked_keys(path, written)["keys"] != [key for _, key in keys]:
        raise Refused(f"{path}: the written file would not read back as the keys given")
    replace(path, written.encode("utf-8"))


def checked_tracks(path, text):
    """The track-form keys file text's values, refused unless keys_file builds a clip from them."""
    values = checked_keys(path, text)
    if "tracks" not in values:
        raise Refused(f"{path}: not a track-form keys file; read-keys reads the camera form")
    return values


def read_tracks(path):
    """The keys file's animation and tracks, as authored, each row with its place in the file as "from"."""
    values = checked_tracks(path, read_text(path))
    tracks = [{name: [dict(row, **{FROM: i}) for i, row in enumerate(value)] if name in ROWS else value
               for name, value in track.items()} for track in values["tracks"]]
    return dict(animation=values["animation"], tracks=tracks)


def given_tracks(text):
    """The tracks of the JSON set-tracks and trck are given, shaped as read-tracks prints it; refused unless its
    tracks are a list of tables."""
    try:
        tracks = json.loads(text)
    except json.JSONDecodeError as error:
        raise Refused(f"--tracks: {error}") from error
    tracks = tracks.get("tracks") if isinstance(tracks, dict) else None
    if not isinstance(tracks, list) or not all(isinstance(track, dict) for track in tracks):
        raise Refused('--tracks: expected {"tracks": [...]}, as read-tracks prints it')
    return tracks


def without_from(track):
    """`track` as the file holds it: its rows without their "from"."""
    return {name: [{field: value for field, value in row.items() if field != FROM} for row in value]
            if name in ROWS else value for name, value in track.items()}


def written(value):
    """`value` as the keys files write it: whole numbers without a point, at any depth."""
    if isinstance(value, float):
        return plain(value)
    if isinstance(value, list):
        return [written(item) for item in value]
    if isinstance(value, dict):
        return {name: written(item) for name, item in value.items()}
    return value


def edited_row(table, row):
    """The inline table `table` holding `row`'s fields: changed numbers written element by element, missing
    fields added, fields `row` lacks removed."""
    for field in [field for field in table if field not in row]:
        del table[field]
    for field, value in row.items():
        if isinstance(value, list) and field in table and len(table[field]) == len(value):
            write_changed(table[field], value)
        elif field not in table or table[field] != value:
            table[field] = value
    return table


def new_row(row):
    """`row` as an inline table in the keys files' layout: { t = 1, v = [0, 0, 0] }."""
    fields = ", ".join(f"{field} = {tomlkit.item(value).as_string()}" for field, value in row.items())
    return tomlkit.parse(f"row = {{ {fields} }}")["row"]


def edit_rows(path, array, rows):
    """The TOML array `array` (a track's keys or blocks) holding `rows`. A row with a "from" edits that row's
    table, a row without one is a new table, and the file's rows no row names are deleted, so every kept row
    keeps its comment. Rows named out of the file's order are written by place instead: each table takes the
    row now at its place, so a comment stays with its place, not its row."""
    origins = [row.get(FROM) for row in rows]
    checked_origins(path, origins, len(array))
    plain_rows = [written({field: value for field, value in row.items() if field != FROM}) for row in rows]
    kept = [origin for origin in origins if origin is not None]
    if kept == sorted(kept):
        for place in sorted(set(range(len(array))) - set(kept), reverse=True):
            del array[place]
        for place, (origin, row) in enumerate(zip(origins, plain_rows)):
            if origin is None:
                array.insert(place, new_row(row))
            else:
                edited_row(array[place], row)
        return
    for place, row in enumerate(plain_rows):
        if place < len(array):
            edited_row(array[place], row)
        else:
            array.append(new_row(row))
    while len(array) > len(plain_rows):
        del array[len(array) - 1]


def apply_tracks(path, tracks):
    """Writes `tracks` as the track-form keys file's tracks, or nothing. The tracks stay the file's, in its order:
    each track's rows, interpolation and numbers change; adding, removing or rebinding a track is refused."""
    text = read_text(path)
    held = checked_tracks(path, text)["tracks"]
    if len(tracks) != len(held) or any(track.get(name) != old.get(name) for track, old in zip(tracks, held)
                                       for name in BINDING):
        raise Refused(f"{path}: set-tracks keeps the file's tracks, in order; each track, path and field as the file "
                      "has")
    document = tomlkit.parse(text)
    for table, track, old in zip(document["tracks"], tracks, held):
        for name, value in track.items():
            if name in ROWS:
                if name not in old:
                    raise Refused(f"{path}: track {old['track']}.{old['field']} has no {name}")
                edit_rows(path, table[name], value)
            elif name not in BINDING and table.get(name) != value:
                table[name] = written(value)
    result = tomlkit.dumps(document)  # tomlkit keeps the file's line ends, new rows' too
    if checked_tracks(path, result)["tracks"] != [written(without_from(track)) for track in tracks]:
        raise Refused(f"{path}: the written file would not read back as the tracks given")
    replace(path, result.encode("utf-8"))


def clip_entry(path, tracks=None):
    """The TRCK entry bytes a pack holds for the clip of the keys file at `path`, with its tracks `tracks` when
    given: build_pack's own entry, made from a copy of the file and a .anim.toml beside it in a scratch folder."""
    values = checked_keys(path, read_text(path))
    if tracks is not None:
        if "tracks" not in values:
            raise Refused(f"{path}: --tracks needs a track-form keys file")
        values["tracks"] = [written(without_from(track)) for track in tracks]
        checked_keys(path, tomlkit.dumps(values))
    with tempfile.TemporaryDirectory() as folder:
        keys = pathlib.Path(folder) / path.name
        keys.write_text(tomlkit.dumps(values), encoding="utf-8")
        clip = pathlib.Path(folder) / "edited.anim.toml"
        clip.write_text(tomlkit.dumps(dict(source=keys.name, animation=values["animation"])), encoding="utf-8")
        # Here, not at the top: the commands that only read, the host editor's on each scene open, start without it.
        from r3d import build_pack

        try:
            return build_pack.pack_entry(tracks_asset.clip_id(clip), clip)[2]
        except (import_settings.SettingsError, ValueError) as error:
            raise Refused(f"{path}: {error}") from error


def replace(path, data):
    """`path` holds `data`, all of it or none, through bake.place's write by rename."""
    # Here, not at the top, as clip_entry's build_pack: the commands that only read start without it.
    from bake import bake

    try:
        bake.place(data, path)
    except bake.BakeMissing as error:
        raise Refused(str(error)) from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    add_reader(commands, "read", "scene", "print the objects' placements as JSON")
    write = commands.add_parser("set", help="change objects' placements in the file")
    write.add_argument("scene")
    write.add_argument("--set", dest="assignments", action="append", required=True, metavar="NAME.COMPONENT.FIELD=VALUE")
    for operation in ("add-component", "remove-component"):
        component = commands.add_parser(operation)
        component.add_argument("scene")
        component.add_argument("name")
        component.add_argument("component", choices=import_settings.COMPONENTS)
        if operation == "add-component":
            component.add_argument("--set", dest="assignments", action="append", default=[],
                                   metavar="COMPONENT.FIELD=VALUE")
    add_reader(commands, "read-probes", "probes", "print probe settings and defaults as JSON")
    probes = commands.add_parser("set-probes", help="change or remove probe settings")
    probes.add_argument("probes")
    probes.add_argument("--set", dest="assignments", action="append", default=[], metavar="KEY=VALUE")
    probes.add_argument("--remove", action="append", default=[], metavar="KEY")
    add_reader(commands, "read-keys", "keys", "print a camera keys file's keys as JSON")
    set_keys = commands.add_parser("set-keys", help="write a camera keys file's whole list of keys")
    set_keys.add_argument("keys")
    set_keys.add_argument("--key", dest="keys_given", action="append", required=True,
                          metavar="FROM:T:EX,EY,EZ:LX,LY,LZ")
    add_reader(commands, "read-tracks", "keys", "print a track-form keys file's tracks as JSON")
    set_tracks = commands.add_parser("set-tracks", help="write a track-form keys file's tracks")
    set_tracks.add_argument("keys")
    set_tracks.add_argument("--tracks", required=True, metavar="TRACKS.json")
    entry = commands.add_parser("trck", help="write the TRCK entry a pack holds for a keys file's clip")
    entry.add_argument("keys")
    entry.add_argument("--tracks", metavar="TRACKS.json", help="the tracks to build instead of the file's")
    entry.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "read":
            emit(json.dumps({"objects": placements(scene_path(args.scene))}), args.out)
        elif args.command == "set":
            apply(scene_path(args.scene), [parse_assignment(text) for text in args.assignments])
        elif args.command in ("add-component", "remove-component"):
            assignments = [parse_assignment(text, scoped=True) for text in getattr(args, "assignments", ())]
            change_component(scene_path(args.scene), args.name, args.component, args.command == "add-component",
                             assignments)
        elif args.command in ("read-probes", "set-probes"):
            path = pathlib.Path(args.probes)
            if not path.name.endswith(sh_probe_settings.REQUEST_SUFFIX):
                raise Refused(f"{path}: expected a {sh_probe_settings.REQUEST_SUFFIX} file")
            if args.command == "read-probes":
                emit(json.dumps(read_probes(path), default=str), args.out)
            else:
                apply_probes(path, args.assignments, args.remove)
        elif args.command == "read-keys":
            emit(json.dumps(read_keys(keys_path(args.keys))), args.out)
        elif args.command == "read-tracks":
            emit(json.dumps(read_tracks(keys_path(args.keys))), args.out)
        elif args.command == "set-tracks":
            apply_tracks(keys_path(args.keys), given_tracks(read_text(pathlib.Path(args.tracks))))
        elif args.command == "trck":
            tracks = given_tracks(read_text(pathlib.Path(args.tracks))) if args.tracks else None
            pathlib.Path(args.out).write_bytes(clip_entry(keys_path(args.keys), tracks))
        else:
            path = keys_path(args.keys)
            apply_keys(path, [parse_key(text) for text in args.keys_given])
    except (Refused, OSError) as error:
        print(f"scene_edit: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
