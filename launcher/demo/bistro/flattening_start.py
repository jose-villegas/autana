"""Bakes the whole street's start, its mesh before the appearance fit, without geometry.pictures, bodies and walls:
the other side of flattening_figures.py.

    python launcher/demo/bistro/flattening_start.py --out DIR

Runs in the r3d bake environment and takes as long as the street's own start. No budget decides here: every part is
simplified to the error, floor share and room for closing openings that the locked start settled on, so the two sides
differ by the three settings alone. Neither the lock nor the bake cache is touched.
"""
import argparse
import pathlib
import sys
import tempfile
from unittest import mock

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "tools")]
import flattening_figures  # noqa: E402

# What the locked start's bake log says it settled on: its shared error in source units ("shared error trial"), the
# floor share, and the (drawn, stored) triangles left for closing openings.
ERROR, FLOOR_SHARE, ROOM = 297.773, 0.2, (642.0, 4160.0)


def settled():
    """The patches under which a simplification takes the settled error in place of one its limits allow."""
    from r3d import simplify
    from r3d.objects import allocate

    if FLOOR_SHARE not in allocate.FLOOR_SHARES:
        raise SystemExit(f"no floor share {FLOOR_SHARE}: the locked start settled under another rule")
    close = simplify._seal_between

    def at_error(pieces, *_):
        return allocate.SharedError(ERROR, {piece.name: allocate.piece_count(piece, ERROR, FLOOR_SHARE)
                                            for piece in pieces}, FLOOR_SHARE)

    def seal(probes, passes, error, _, fits):
        close(probes, passes, error, np.array(ROOM), fits)

    return (mock.patch.object(allocate, "allocate", at_error), mock.patch.object(allocate, "within", lambda *_: True),
            mock.patch.object(simplify, "_seal_between", seal))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=pathlib.Path, help="the folder the bundle is written to")
    args = parser.parse_args(argv)
    from r3d.import_settings import load_scene, scene_mesh_renderer
    from r3d.mesh_import import write_baked

    args.out.mkdir(parents=True, exist_ok=True)
    error, within, room = settled()
    with tempfile.TemporaryDirectory() as scratch, error, within, room:
        scene = load_scene(flattening_figures.side(pathlib.Path(scratch) / "without", flattened=False))
        write_baked(scene_mesh_renderer(scene, flattening_figures.OBJECT), scene, args.out, "without")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
