"""The before-and-after pictures of docs/render/offline/Flattening.md: a balcony corner, a hedge and a shop sign.

Both sides are starts of the whole street at one allowed error, so what differs is what the three settings changed: the
triangles drawn, and what broke. A start is drawn textured at its finest level, before the fit. `--with` is a locked
start; `--without` is baked once by hand from the commit of that start less geometry.pictures, bodies and walls, at the
shared error and floor share it settled on (297.773 and 0.2) with the triangle limits lifted. The declared run reads the
two from a folder git ignores: put them there first.

    python launcher/demo/bistro/flattening_figures.py --without START --with START --packs DIR

writes both streets as packs for a board, DIR/without and DIR/with: textured, with their levels, and the three views for
a camera path, each held still. board_pairs.py has the rest of the capture and reads it.
"""

import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

import numpy as np
from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
TOOLS = HERE.parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "render"))
from docs.producer import Producer  # noqa: E402

PRODUCER = Producer(area="render", needs=("host", "gpu"),
                    run=("--without", "launcher/tools/results/flattening/without.bundle",
                         "--with", "launcher/tools/results/flattening/with.bundle", "--out", "{out}"),
                    outputs=("flattening-balcony.png", "flattening-hedge.png", "flattening-sign.png"),
                    reads=("launcher/tools/results/flattening/without.bundle",
                           "launcher/tools/results/flattening/with.bundle"))

SCENE, IMPORT, OBJECT = "bistro.scene.toml", "bistro.import.toml", "street_fitted_full"
TEXTURES = "bistro.textures.toml"
SIZE = (368, 448)
# The size a board draws at, which the triangles in view are counted at.
BOARD_SIZE = (184, 224)
# The settings one side is baked without, as their lines in the import file.
FLATTENING = r"(?m)^(pictures|bodies|walls) = .*\n"
# A held view's keys in seconds from its start: the spline through them stands still between the middle two.
VIEW_KEYS, VIEW_SECONDS = (0.0, 0.25, 1.75, 1.95), 2.0
# The part of a view to measure: its levels are picked by then, and it is still.
VIEW_STILL = (0.5, 1.75)


@dataclass(frozen=True)
class Spot:
    """Where a sheet's camera stands and looks, in source units."""
    eye: tuple
    target: tuple


SPOTS = {"balcony": Spot((-738, 330, -418), (-132, 597, -68)),
         "hedge": Spot((2699, 170, 1445), (3062, 75, 1655)),
         "sign": Spot((-1622, 318, -434), (-1535.5, 438, -72.7))}


def side(folder, flattened):
    """The street's scene file in the new `folder`, its import file without the three settings unless `flattened`."""
    folder.mkdir(parents=True)
    for path in HERE.glob("*.toml"):
        shutil.copy(path, folder / path.name)
    (folder / "source").symlink_to(HERE / "source", target_is_directory=True)
    scene = folder / SCENE
    # The street alone: the scene's other objects have bakes of their own.
    scene.write_text(scene.read_text().split('[[objects]]\nname = "ground"')[0])
    if not flattened:
        text, off = re.subn(FLATTENING, "", (folder / IMPORT).read_text())
        if off != 3:
            raise SystemExit(f"{IMPORT} no longer has the three settings' lines")
        (folder / IMPORT).write_text(text)
    return scene


def dress(start, path, coarser=False):
    """The bundle `start` of the scene file `path` with its textures and its clusters cut to hold them: at its finest
    level alone, or with its `coarser` ones, as a bake without a GPU ends."""
    from asset.asset_pack import parse_pack
    from r3d import mesh_bundle
    from r3d.import_settings import load_scene, scene_mesh_renderer
    from r3d.lod.levels_stage import levels
    from r3d.mesh_import import cpu_finish
    from r3d.texture.texture_settings import load
    from r3d.texture.texture_stage import texture

    scene = load_scene(path)
    job = scene_mesh_renderer(scene, OBJECT)
    textures = load(path.with_name(TEXTURES))[OBJECT]
    drawn = cpu_finish(job, scene, start) if coarser else levels(
        start, job.asset_name, False, job.settings.meshlet_triangles, start=start, textures=textures, settings=job.settings)
    extra = parse_pack(texture(drawn, job, textures))
    rows, copies = mesh_bundle.decode(drawn)
    rows = [row for row in rows if row[0] not in extra] + [(name, kind, data) for name, (kind, data) in extra.items()]
    return mesh_bundle.encode(rows, copies)


def placed_meshes(bundle):
    """(corners, two-sided flags) of all `bundle` draws, in source units: its rest, then each copy."""
    from r3d import lit_mesh, mesh_bundle

    entries, copies = mesh_bundle.decode(bundle)
    shapes = {}

    def shape(name):
        if name not in shapes:
            mesh = lit_mesh.read_bundle_mesh(entries, name)
            points, _, tris, double, _ = lit_mesh.finest_triangles(mesh)
            shapes[name] = points[tris] / mesh.position_scale, double.astype(bool)
        return shapes[name]

    placed = [shape(name) for name in mesh_bundle.rest_parts(entries, copies)]
    for copy in copies:
        corners, double = shape(copy["mesh"])
        turn, move = np.array(copy["matrix"]), np.array(copy["position"])
        corners = corners @ turn.T + move
        placed.append((corners if np.linalg.det(turn) > 0 else corners[:, ::-1], double))
    corners, double = map(np.concatenate, zip(*placed))
    return corners, double


def in_view(placed, poses):
    """The triangles of placed_meshes() drawn from the one pose of the file `poses`."""
    from r3d import cost_model
    from r3d.appearance_simplify import projection
    from r3d.poses import read_poses

    corners, double = placed
    width, height, lens, near, (pose,) = read_poses(poses)
    matrix = projection(pose[:3], pose[3:], width, height, lens, near)
    clip = np.concatenate([corners.reshape(-1, 3), np.ones((3 * len(corners), 1))], axis=1) @ matrix.T
    drawn, *_ = cost_model.triangle_terms(np, clip, np.arange(len(clip)).reshape(-1, 3), double, width, height)
    return int(drawn.sum())


def write_pose(path, spot, size=SIZE):
    """`spot`'s camera as the poses file `path`, for a picture of `size`."""
    from r3d.import_settings import load_scene

    camera = load_scene(HERE / SCENE).camera.components["camera"]
    forward = np.subtract(spot.target, spot.eye).astype(float)
    forward /= np.linalg.norm(forward)
    path.write_text("size {} {}\nlens {} {}\npose {}\n".format(
        *size, camera.half_fov_short_tan, camera.near_z, " ".join(f"{value:.6f}" for value in (*spot.eye, *forward))))


def draw(host, path, poses):
    """The scene file `path` drawn by the firmware's renderer, as a picture."""
    from r3d.build_pack import pack_bytes, write_packs

    assets, bmp = path.parent / "assets", path.parent / "drawn.bmp"
    write_packs(assets, pack_bytes([path], offline=True))
    done = subprocess.run([str(part) for part in (host, "--scene", "bistro", "--object", OBJECT, "--quarter", 0,
                                                  "--frames", 1, "--dt", 33, "--camera-poses", poses, "--size",
                                                  "x".join(map(str, SIZE)), "--textured", OBJECT, "-o", bmp)],
                          env={**os.environ, "AUTANA_ASSET_DIR": str(assets)}, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"{path}: {(done.stdout + done.stderr)[-2000:]}")
    return Image.open(bmp).convert("RGB")


def sheets(work, starts):
    """(name, sheet) of each spot: the source, then the two sides `starts` = {"without": bundle, "with": bundle}."""
    from r3d import reference_render
    from r3d.mesh_bundle import SUFFIX
    from render.host_build import build_host
    from render_compare import still_sheet

    scenes = {name: side(work / name, flattened=name == "with") for name in starts}
    placed = {}
    for name, path in scenes.items():
        dressed = dress(starts[name], path)
        placed[name] = placed_meshes(dressed)
        if (drawn := len(placed[name][0])) != (made := len(placed_meshes(starts[name])[0])):
            raise SystemExit(f"{name}: {drawn} triangles drawn of the start's {made}")
        (path.parent / f"bistro.{OBJECT}{SUFFIX}").write_bytes(dressed)
    host = build_host(TOOLS / "render/scenes/scene_viewer_render_host.sh", work / "host", "--no-packs", "--asset-file",
                      scenes["with"])
    for name, spot in SPOTS.items():
        poses, source = work / f"{name}.txt", work / f"source-{name}"
        board = work / f"{name}-board.txt"
        write_pose(poses, spot)
        write_pose(board, spot, BOARD_SIZE)
        reference_render.main([str(scenes["with"]), "--object", OBJECT, "--poses", str(poses), "--out", str(source),
                               "--denoise"])
        counts = {arm: in_view(meshes, board) for arm, meshes in placed.items()}
        yield name, still_sheet([[("source", Image.open(source / "0000.png").convert("RGB")),
                                  *((f"{arm}: {counts[arm]:,} triangles in view", draw(host, scenes[arm], poses)) for arm in starts)]])


def held_views():
    """The camera's keys file (anim/keys_file.py) that holds each of SPOTS still in turn."""
    keys = [(index * VIEW_SECONDS + t, spot) for index, spot in enumerate(SPOTS.values()) for t in VIEW_KEYS]
    return 'node = "camera"\nanimation = "street"\n' + "".join(
        f"\n[[keys]]\nt = {t}\neye = {list(spot.eye)}\nlook_at = {list(spot.target)}\n" for t, spot in keys)


def board_pack(work, start, flattened):
    """The pack a board takes in place of the scene's: the street of the bundle `start` seen from the held views."""
    from r3d.build_pack import pack_bytes
    from r3d.mesh_bundle import SUFFIX

    path = side(work, flattened)
    path.with_name("street.keys.toml").write_text(held_views())
    path.with_name(f"bistro.{OBJECT}{SUFFIX}").write_bytes(dress(start, path, coarser=True))
    return pack_bytes([path], offline=True)["bistro"]


def main(argv=None):
    from docs.figures import save_png

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    made = parser.add_mutually_exclusive_group(required=True)
    made.add_argument("--out", type=pathlib.Path, help="the folder for the pictures")
    made.add_argument("--packs", type=pathlib.Path, help="the folder for both streets' packs")
    parser.add_argument("--without", required=True, type=pathlib.Path, help="the start baked without the three settings")
    parser.add_argument("--with", required=True, type=pathlib.Path, dest="flattened", help="a locked start")
    args = parser.parse_args(argv)
    starts = {"without": args.without.read_bytes(), "with": args.flattened.read_bytes()}
    with tempfile.TemporaryDirectory() as scratch:
        for name, start in starts.items() if args.packs else ():
            (args.packs / name).mkdir(parents=True, exist_ok=True)
            pack = board_pack(pathlib.Path(scratch) / name, start, flattened=name == "with")
            (args.packs / name / "bistro.apak").write_bytes(pack)
        if args.packs:
            return 0
        args.out.mkdir(parents=True, exist_ok=True)
        for name, sheet in sheets(pathlib.Path(scratch), starts):
            save_png(sheet, args.out / f"flattening-{name}.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
