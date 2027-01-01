"""Build tiny, unlit Cornell scenes with the normal import and pack tools."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[4] / "tools/r3d"
sys.path.insert(0, str(TOOLS.parent))
from asset import asset_pack
from build.c_header import read_define

BLOCK_BYTES = read_define(Path(__file__).resolve().parents[1] / "live_scene.h", "LIVE_SCENE_BLOCK_BYTES")

ROOM = (
    ("floor", (0.53, 0.51, 0.46), ((-3, -2, -5), (-3, -2, 3), (3, -2, 3), (3, -2, -5))),
    ("red", (0.70, 0.13, 0.10), ((-3, -2, -5), (-3, 3, -5), (-3, 3, 3), (-3, -2, 3))),
    ("green", (0.17, 0.57, 0.20), ((3, -2, 3), (3, 3, 3), (3, 3, -5), (3, -2, -5))),
    ("back", (0.68, 0.64, 0.56), ((-3, -2, -5), (3, -2, -5), (3, 3, -5), (-3, 3, -5))),
    ("ceiling", (0.58, 0.55, 0.51), ((-3, 3, -5), (3, 3, -5), (3, 3, 3), (-3, 3, 3))),
)

CUBE = (
    ("top", (0.94, 0.88, 0.74), ((-1, 1, -1), (-1, 1, 1), (1, 1, 1), (1, 1, -1))),
    ("bottom", (0.44, 0.41, 0.33), ((-1, -1, 1), (-1, -1, -1), (1, -1, -1), (1, -1, 1))),
    ("left", (0.73, 0.67, 0.50), ((-1, -1, 1), (-1, 1, 1), (-1, 1, -1), (-1, -1, -1))),
    ("right", (0.54, 0.49, 0.36), ((1, -1, -1), (1, 1, -1), (1, 1, 1), (1, -1, 1))),
    ("front", (0.80, 0.76, 0.62), ((-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1))),
    ("back", (0.64, 0.59, 0.44), ((1, -1, -1), (-1, -1, -1), (-1, 1, -1), (1, 1, -1))),
)


def mesh(root, name, faces):
    obj = [f"mtllib {name}.mtl", f"o {name}"]
    mtl = []
    for i, (face, color, points) in enumerate(faces):
        mtl.extend((f"newmtl {face}", "Kd " + " ".join(map(str, color))))
        obj.extend("v " + " ".join(map(str, point)) for point in points)
        obj.extend((f"usemtl {face}", "f " + " ".join(str(i * 4 + k) for k in range(1, 5))))
    (root / f"{name}.obj").write_text("\n".join(obj) + "\n", encoding="ascii")
    (root / f"{name}.mtl").write_text("\n".join(mtl) + "\n", encoding="ascii")
    return (f'[source]\npath = "{name}.obj"\ncredit = "Generated Cornell fixture"\n'
            f'[output]\nname = "{name}"\n')


def instance(name, asset, position, scale=1):
    xyz = ", ".join(map(str, position))
    return (f'[[objects]]\nname = "{name}"\nposition = [{xyz}]\nscale = [{scale}, {scale}, {scale}]\n'
            f'[objects.mesh_renderer]\nmesh = "{asset}.import.toml"\n\n')


def build(out):
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cornell-") as scratch:
        root = Path(scratch)
        for name, faces in (("room", ROOM), ("cube", CUBE)):
            path = root / f"{name}.import.toml"
            path.write_text(mesh(root, name, faces), encoding="ascii")
            subprocess.run([sys.executable, TOOLS / "mesh_import.py", path, "--out", root], check=True)
        camera = """[[objects]]
name = "camera"
position = [0.0, 0.0, 7.0]
[objects.camera]
half_fov_short_tan = 0.38
near_z = 0.1
background = 0x18202B

"""
        room = instance("room", "room", (0, 0, 0))
        first = instance("left", "cube", (-1.25, -1.4, -2.6), 0.6)
        moved = instance("left", "cube", (-0.9, -1.4, -1.5), 0.6)
        second = instance("right", "cube", (1.1, -1.4, -3.1), 0.6)
        third = instance("middle", "cube", (0.2, -1.6, 0.1), 0.4)
        hinge = "[objects.hinge]\naxis = [0, 1, 0]\nmin = -1.0\nmax = 1.0\n\n"
        for name, pieces in (("box", first + second), ("added", moved + second + third), ("removed", moved + third),
                             ("hinged", first + hinge + second)):
            path = root / f"{name}.scene.toml"
            path.write_text(camera + room + pieces, encoding="ascii")
            packed = root / "packed"
            subprocess.run([sys.executable, TOOLS / "build_pack.py", "--offline", "-o", packed, path], check=True)
            data = (packed / f"{name}.apak").read_bytes()
            if name == "box":
                entries = [(key, kind, value) for key, (kind, value) in asset_pack.parse_pack(data).items()]
                data = asset_pack.build_pack(entries + [("block-probe", b"TEST", bytes(BLOCK_BYTES))])
            (out / f"{name}.apak").write_bytes(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    build(parser.parse_args().out.resolve())
