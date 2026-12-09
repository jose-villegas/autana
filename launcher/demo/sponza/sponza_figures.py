"""LTEX.md's sheet of Sponza's atrium with and without its textures (r3d/texture/texture_figures.py).

    python launcher/demo/sponza/sponza_figures.py --out DIR
"""
import argparse
import pathlib
import sys

TOOLS = pathlib.Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "r3d" / "texture"))
import texture_figures  # noqa: E402
from docs.producer import Producer  # noqa: E402

PRODUCER = Producer(area="render", needs=("host", "bakes"), run=("--out", "{out}"),
                    outputs=("sponza-atrium-textured.png", "sponza-atrium-textured.crops.png"))
ATRIUM = ("--scene", "launcher/demo/sponza/sponza.scene.toml", "--object", "atrium_fitted_full",
          "--frame", "24", "--dt", "1000",
          "--title", "Sponza atrium, fitted full: floor and bricks textured",
          "--image", "sponza-atrium-textured.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    return texture_figures.main([*ATRIUM, "--out", args.out])


if __name__ == "__main__":
    raise SystemExit(main())
