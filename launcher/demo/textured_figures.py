"""Each textured scene's sheet of one path frame with and without its textures (r3d/texture/texture_figures.py):
LTEX.md's sheets, and Texture-Mapping.md's of Bistro's near floor at each perspective divide spacing and of its
high view with and without its far levels drawn untextured.

    python launcher/demo/textured_figures.py --out DIR
"""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools" / "r3d" / "texture"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import texture_figures  # noqa: E402
from docs.producer import Producer  # noqa: E402

PRODUCER = Producer(area="render", needs=("host", "bakes"), run=("--out", "{out}"),
                    outputs=("bistro-street-textured.png", "bistro-street-textured.crops.png",
                             "bistro-street-divide.png", "bistro-street-far-levels.png",
                             "bistro-street-far-levels.crops.png",
                             "sponza-atrium-textured.png", "sponza-atrium-textured.crops.png"))
# One texture_figures.py run a scene: its object, the path frame, the sheet's title and image, and its extra sheets.
SHEETS = (
    ("--scene", "launcher/demo/bistro/bistro.scene.toml", "--object", "street_fitted_full",
     "--frame", "9", "--dt", "1000",
     "--title", "Bistro street, fitted full: cobblestones and beige brick textured",
     "--image", "bistro-street-textured.png", "--divides", "1,0,16,8", "--divide-image", "bistro-street-divide.png",
     "--far-frame", "49", "--far-image", "bistro-street-far-levels.png",
     "--far-title", "Bistro street from above: every level textured, then far levels untextured"),
    ("--scene", "launcher/demo/sponza/sponza.scene.toml", "--object", "atrium_fitted_full",
     "--frame", "24", "--dt", "1000",
     "--title", "Sponza atrium, fitted full, textured",
     "--image", "sponza-atrium-textured.png"),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    for sheet in SHEETS:
        texture_figures.main([*sheet, "--out", args.out])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
