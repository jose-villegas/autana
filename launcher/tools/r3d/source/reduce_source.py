"""Reduce a large model to an OBJ source an import can read.

    python launcher/tools/r3d/source/reduce_source.py IN OUT_DIR --name NAME --error E \\
        [--gate SCENE] [--error-for MATERIALS=E ...] [--texture-size PX] [--objects PATTERN] [--source-up Z|Y] \\
        [--blender PATH]

Blender exports IN's meshes and base-colour textures (blend_export_obj.py,
which reads its options); an IN that is a folder holds that export already.
meshoptimizer's simplifier then removes every vertex whose removal moves the
surface less than an error. The error is per piece, the triangles joined
through shared vertices: THICKNESS_SHARE of the piece's own thickness, E
source units at most, so a thin piece keeps its shape, and no piece goes
entirely. An open edge, where a surface stops, keeps its corners
(edge_corners.py), so it stays on what it rests on. --error-for gives the materials whose names match a glob another
cap, in a pass of their own, for a material such as alpha-tested cards that
the import thins or masks anyway.

--gate names the scene that draws the model. Each round source_gate.py looks at
the result from the scene's probe views, and a piece that loses too many of
its pixels to the sky or to what lies behind it is simplified again at half
its error. It traces rays, so it runs where the bakes do.

Rigid copies (objects/instances.py) are reduced once. An object that copies
another is that one's result moved as a whole, and a piece that repeats across
the others is its first's, so the import finds the copies again; each keeps
its own texture coordinates. Where a texture coordinate or a material
changes, the vertices on either side stay a seam that both sides keep, so no
crack opens. Writes OUT_DIR/NAME.obj, one `o` group per object, its .mtl and
OUT_DIR/textures/, and prints the triangle count before and after.

A source too large to commit, or to trace in a bake, is reduced once
with this and the result committed beside its import file with the original's
credit; the import's own `simplify` then brings it to each variant's budget.
"""
import argparse
import fnmatch
import pathlib
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from typing import NamedTuple

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from r3d.meshopt import ERROR_ABSOLUTE, SIMPLIFY_VERTEX_LOCK, simplify_to_error, vertex_locks  # noqa: E402
from r3d.obj import load_obj, write_obj  # noqa: E402
from r3d.geometry import bounds_diagonal, grouped_indices, principal_frame  # noqa: E402
from r3d.objects.object_error import part_labels, part_names  # noqa: E402
from r3d.objects.instances import MATCH_TOLERANCE, match_instances, place, source_objects  # noqa: E402
from r3d.source.edge_corners import edge_corners  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
# A piece may move by this share of its own thickness.
THICKNESS_SHARE = 0.5
# An open edge may move by this share of the error: past it, the edge leaves what it rests on and a gap opens. 0.1, 0.2
# and 0.4 of an error of 5 units closed the same gaps on a street of buildings, and 0.4 keeps the fewest triangles.
EDGE_SHARE = 0.4
# The simplifier squares distances in single precision: a move under this share of a piece's size reads as none.
ROUNDING = float(np.sqrt(np.finfo(np.float32).eps))
# A piece that an error deletes is tried again at half of it, this many times, before it is kept whole.
HALVINGS = 8
# A part the gate fails is halved this many times, then stands as the original has it.
REFINEMENTS = 5


def arguments():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("source", help="a model Blender reads, or a folder blend_export_obj.py wrote")
    parser.add_argument("out_dir")
    parser.add_argument("--name", required=True, help="the OBJ's file name, without extension")
    parser.add_argument("--error", type=float, required=True, help="the largest surface move, in source units")
    parser.add_argument("--gate", type=pathlib.Path, metavar="SCENE",
                        help="refine the pieces this scene's probe views see lost")
    parser.add_argument("--error-for", action="append", default=[], metavar="MATERIALS=E",
                        help="simplify materials matching the glob MATERIALS on their own, to error E")
    parser.add_argument("--texture-size", default="512", help="the longest texture side, in pixels")
    parser.add_argument("--objects", default="*", help="keep mesh objects whose names match this glob")
    parser.add_argument("--source-up", default="Z", help="the up axis as Blender read the source")
    parser.add_argument("--blender", default="blender", help="the Blender to export with")
    return parser.parse_args()


def export(args, directory):
    subprocess.run([args.blender, "--background", "--factory-startup", "--python", str(HERE / "blend_export_obj.py"),
                    "--", str(pathlib.Path(args.source).resolve()), str(directory), "--name", args.name,
                    "--texture-size", args.texture_size, "--objects", args.objects, "--source-up", args.source_up],
                   check=True)


def piece_error(points, share):
    """The most a piece may move: `share` of its thickness, its smallest extent along its principal axes. A flat
    piece has none, so it may move by what its size loses to rounding, which still frees its flat vertices."""
    extents = np.ptp(principal_frame(points)[2], axis=0)
    return max(share * extents[0], ROUNDING * extents[-1])


def simplify(positions, triangles, error, edge_error):
    """The triangles that remain once no vertex can go without moving the surface more than `error`, halved until
    some do, so no piece goes entirely. An open edge moves `edge_error` at most."""
    used, local = np.unique(triangles, return_inverse=True)
    points, local = positions[used], local.reshape(-1, 3)
    held = edge_corners(points, local, edge_error).astype(np.uint8) * SIMPLIFY_VERTEX_LOCK
    locks = vertex_locks(points, local, held)
    for halvings in range(HALVINGS):
        kept = simplify_to_error(points, local, error / 2 ** halvings, ERROR_ABSOLUTE, locks)
        if len(kept):
            return used[kept]
    return triangles


def material_errors(names, error, error_for):
    """Each material's error: `error`, or the last MATERIALS=E rule whose glob matches it."""
    errors = np.full(len(names), float(error))
    for rule in error_for:
        pattern, _, value = rule.rpartition("=")
        errors[[i for i, name in enumerate(names) if fnmatch.fnmatchcase(name, pattern)]] = float(value)
    return errors


def part_ranks(shapes, index, owner, tolerance):
    """Each part's rank within its object: by shape, then by its place in the frame of the object's largest part,
    so objects assembled alike list their triangles alike and the import matches them whole."""
    placed = {index[copy.object_name]: (number, copy) for number, shape in enumerate(shapes)
              for copy in shape.instances}
    anchors = {}
    for part, (number, copy) in sorted(placed.items()):
        size = len(shapes[number].triangles)
        if size > anchors.get(owner[part], (0, None))[0]:
            anchors[owner[part]] = (size, copy)
    keys = {}
    for part, (number, copy) in placed.items():
        anchor = anchors[owner[part]][1]
        local = (copy.position - anchor.position) @ anchor.linear
        keys[part] = (int(owner[part]), number, *np.rint(local / tolerance).tolist(), part)
    ranks = np.zeros(len(owner), dtype=np.int64)
    ranks[sorted(keys, key=keys.__getitem__)] = np.arange(len(keys))
    return ranks


class Made(NamedTuple):
    """Triangles made so far; `source` is the original's vertex each position stands for, so it keeps that one's
    texture coordinate."""

    positions: np.ndarray
    source: np.ndarray
    triangles: np.ndarray
    materials: np.ndarray
    labels: np.ndarray  # the part or object each triangle is in


def place_copies(shapes, index, made, original, rows):
    """`made` with each later rigid copy of a shape as the first's triangles, moved by the copy's transform (and
    rewound when it mirrors), so the copies stay exact and the import finds them again. `original` is the source's
    own positions and triangles, and `rows` the triangles of each of its labels: a copy's vertex stands for the one
    at the corner the match pairs with the first's."""
    columns, base = [made], len(made.positions)
    own = grouped_indices(made.labels)
    for shape in shapes:
        first, *copies = shape.instances
        if not copies:
            continue
        mine = own[index[first.object_name]]
        corners, faces = np.unique(made.triangles[mine], return_inverse=True)
        faces, local = faces.reshape(-1, 3), made.positions[corners] - first.position
        drawn, at = np.unique(original.triangles[rows[index[first.object_name]]], return_index=True)
        triangle = at[np.searchsorted(drawn, made.source[corners])] // 3
        for copy in copies:
            moved = place(local, copy.linear, copy.position)
            paired = original.triangles[rows[index[copy.object_name]][np.asarray(copy.triangle_order)[triangle]]]
            away = ((original.positions[paired] - moved[:, None]) ** 2).sum(axis=2)
            columns.append(Made(moved, paired[np.arange(len(paired)), away.argmin(axis=1)],
                                (faces[:, ::-1] if copy.mirrored else faces) + base, made.materials[mine],
                                np.full(len(faces), index[copy.object_name])))
            base += len(corners)
    return Made(*(np.concatenate(column) for column in zip(*columns)))


def first_parts(shapes, index, rows, parts):
    """Each part's counterpart in the object its own is a copy of: itself in an object that copies none."""
    first = np.arange(parts.max() + 1)
    for shape in shapes:
        mine = parts[rows[index[shape.instances[0].object_name]]]
        for copy in shape.instances[1:]:
            first[parts[rows[index[copy.object_name]][np.asarray(copy.triangle_order)]]] = mine
    return first


def reduce(exported, name, out, error, error_for=(), share=THICKNESS_SHARE, failing=None):
    """Simplifies the exported NAME.obj in `exported` object by object into `out`, beside its .mtl and textures;
    returns the triangle counts before and after. `failing(positions, uvs, triangles, materials)` names the
    original's parts a copy loses too much of: those, with their rigid copies, are simplified again at half the
    error, and stand as the original has them after REFINEMENTS rounds."""
    obj_path = exported / f"{name}.obj"
    p, uv, tri_v, tri_t, tri_m, names, tri_o, object_names = load_obj(str(obj_path))
    if len(uv) == 0:
        uv = np.zeros((1, 2))
    tri_p, _ = part_labels(p, tri_v, tri_o)
    names_of_parts, owner, _ = part_names(tri_p, tri_o, object_names)
    # One vertex per (position, texture coordinate, material, part) corner:
    # a change in the first three is a seam the simplifier keeps on both
    # sides, and no vertex is shared between parts.
    corners = np.stack([tri_v.reshape(-1), tri_t.reshape(-1), np.repeat(tri_m, 3), np.repeat(tri_p, 3)], axis=1)
    unique, inverse = np.unique(corners, axis=0, return_inverse=True)
    triangles = inverse.reshape(-1, 3)
    material_error = material_errors(names, error, error_for)
    source_positions, source_uvs = p[unique[:, 0]], uv[unique[:, 1]]
    # Whole objects are matched first: a part with symmetries fits another turned any of several ways, so copies
    # placed part by part need not stay copies of each other.
    objects, object_index = grouped_indices(tri_o), {name: i for i, name in enumerate(object_names)}
    # Match the split vertices in both passes. Copies may use different UVs, but where one has a seam the
    # other must too: a single simplified vertex can carry only one of the copy's UVs.
    wholes = match_instances(source_objects(source_positions, triangles, tri_m, tri_o, object_names))
    counterpart = first_parts(wholes, object_index, objects, tri_p)
    alone = counterpart[tri_p] == tri_p
    faces, index = grouped_indices(tri_p), {name: i for i, name in enumerate(names_of_parts)}
    shapes = match_instances(source_objects(source_positions, triangles[alone], tri_m[alone], tri_p[alone],
                                            names_of_parts))
    first = counterpart.copy()
    for shape in shapes:
        first[[index[copy.object_name] for copy in shape.instances]] = index[shape.instances[0].object_name]
    first = first[counterpart]
    passes, which = np.unique(np.stack([tri_p, np.searchsorted(np.unique(material_error), material_error[tri_m])],
                                       axis=1), axis=0, return_inverse=True)
    rows = grouped_indices(which.reshape(-1))
    rows = {k: rows[k] for k, (part, _) in enumerate(passes) if first[part] == part}
    limit = {part: piece_error(p[np.unique(tri_v[faces[part]])], share) for part in np.unique(first)}
    original = SimpleNamespace(positions=source_positions, triangles=triangles)
    ranks = part_ranks(shapes, index, owner, MATCH_TOLERANCE * bounds_diagonal(p))
    halved, simplified, stale = np.zeros(len(owner), dtype=np.int64), {}, set(rows)
    while True:
        for k in stale:
            part, mine = passes[k][0], triangles[rows[k]]
            most = min(material_error[tri_m[rows[k][0]]], limit[part]) / 2 ** halved[part]
            whole = halved[part] > REFINEMENTS
            simplified[k] = mine if whole else simplify(source_positions, mine, most, EDGE_SHARE * error)
        kept = np.concatenate([simplified[k] for k in sorted(simplified)])
        # Each kept triangle's material and part are its corners' own.
        made = place_copies(shapes, index, Made(source_positions, np.arange(len(source_positions)), kept,
                                                unique[kept[:, 0], 2], unique[kept[:, 0], 3]), original, faces)
        order = np.argsort(ranks[made.labels], kind="stable")
        made = made._replace(triangles=made.triangles[order], materials=made.materials[order],
                             labels=owner[made.labels[order]])
        made = place_copies(wholes, object_index, made, original, objects)
        uvs = source_uvs[made.source]
        worse = np.unique(first[failing(made.positions, uvs, made.triangles, made.materials)]) if failing else []
        worse = [part for part in worse if halved[part] <= REFINEMENTS]
        if not len(worse):
            break
        halved[worse] += 1
        stale = {k for k in rows if passes[k][0] in set(worse)}
        print(f"reduce_source: {len(made.triangles)} triangles, {len(worse)} shapes refined", flush=True)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(exported / f"{name}.mtl", out / f"{name}.mtl")
    if (exported / "textures").is_dir():
        shutil.copytree(exported / "textures", out / "textures", dirs_exist_ok=True)
    used, kept = np.unique(made.triangles, return_inverse=True)
    kept = kept.reshape(-1, 3)
    groups = [(object_names[obj], names[material], kept[(made.labels == obj) & (made.materials == material)])
              for obj in np.unique(made.labels) for material in np.unique(made.materials[made.labels == obj])]
    write_obj(out / f"{name}.obj", f"{name}.mtl", made.positions[used], groups, uvs=uvs[used])
    return len(tri_v), len(kept)


def main():
    args = arguments()
    with tempfile.TemporaryDirectory() as temporary:
        exported = pathlib.Path(args.source)
        if not exported.is_dir():
            exported = pathlib.Path(temporary)
            export(args, exported)
        fails = None
        if args.gate:
            from r3d.source.source_gate import scene_gate

            fails = scene_gate(args.gate.resolve(), exported / f"{args.name}.obj", args.error)
        before, after = reduce(exported, args.name, pathlib.Path(args.out_dir), args.error, args.error_for,
                               failing=fails)
    print(f"reduce_source: {before} triangles to {after}")


if __name__ == "__main__":
    main()
