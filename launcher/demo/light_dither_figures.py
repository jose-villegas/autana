"""Texture-Mapping.md's sheets of texture.light_dither: two places of Bistro's street and two of Sponza's atrium,
each drawn on host (scene_viewer.sh) with the light dithered and with each pixel at its nearest light level.

    python launcher/demo/light_dither_figures.py --out DIR
"""
import argparse
import pathlib
import sys
import tempfile
from typing import NamedTuple

from PIL import Image, ImageDraw

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "launcher/tools"))
sys.path.insert(0, str(ROOT / "launcher/tools/render"))
import render_compare  # noqa: E402
from docs.figures import render_scene, save_png  # noqa: E402
from docs.producer import Producer  # noqa: E402

PRODUCER = Producer(area="render", needs=("host", "bakes"), run=("--out", "{out}"),
                    outputs=("light-dither-bistro.png", "light-dither-sponza.png"))
TUNABLE = "render.texture_light_dither"
# The panel shows each drawn pixel this many times along each axis.
PANEL_SCALE = 2
# A place's side in drawn pixels, and how many times larger the sheet shows them.
SIDE, ZOOM = 48, 5
STEP_MS = 1000
MARK = (255, 40, 200)


class Place(NamedTuple):
    frame: int  # the camera path's, STEP_MS apart
    left: int  # in drawn pixels
    top: int


# Each sheet's scene, object and places: first where the dither hides steps, then a pale wall.
SHEETS = {
    "light-dither-bistro.png": ("launcher/demo/bistro/bistro.scene.toml", "street_fitted_full",
                                (Place(12, 120, 0), Place(90, 136, 30))),
    "light-dither-sponza.png": ("launcher/demo/sponza/sponza.scene.toml", "atrium_fitted_full",
                                (Place(4, 72, 144), Place(55, 48, 24))),
}


def draw(scene, name, frame, dither, work):
    """Path frame `frame` of the textured object, one pixel for each pixel drawn."""
    bmp = work / f"{frame}-{dither}.bmp"
    render_scene(ROOT / scene, "--object", name, "--textured", name, "--quarter", 0, "--frames", frame + 1,
                 "--dt", STEP_MS, "--set", f"{TUNABLE}={dither}", "-o", bmp, log=work / "log.txt")
    with Image.open(bmp) as picture:
        size = (picture.width // PANEL_SCALE, picture.height // PANEL_SCALE)
        return picture.convert("RGB").resize(size, Image.NEAREST)


def row(scene, name, place, work):
    """The dithered frame with the place marked, then the place dithered and at the nearest level."""
    pictures = [draw(scene, name, place.frame, dither, work) for dither in (1, 0)]
    box = (place.left, place.top, place.left + SIDE, place.top + SIDE)
    crops = [picture.crop(box).resize((SIDE * ZOOM, SIDE * ZOOM), Image.NEAREST) for picture in pictures]
    whole = pictures[0].copy()
    ImageDraw.Draw(whole).rectangle((box[0], box[1], box[2] - 1, box[3] - 1), outline=MARK)
    frame = Image.new("RGB", (whole.width, crops[0].height), "white")
    frame.paste(whole, (0, 0))
    return list(zip(("the frame", "light dither on", "light dither off"), (frame, *crops)))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=pathlib.Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        for image, (scene, name, places) in SHEETS.items():
            rows = [row(scene, name, place, pathlib.Path(scratch)) for place in places]
            save_png(render_compare.still_sheet(rows), args.out / image)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
