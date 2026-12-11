"""Texture-Mapping.md's figure of Bistro's cobblestone mip chain over the span fill's level picks
(r3d/texture/mip_figures.py).

    python launcher/demo/bistro/bistro_figures.py --cc CC --out DIR
"""
import argparse
import pathlib
import sys

TOOLS = pathlib.Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "r3d" / "texture"))
import mip_figures  # noqa: E402
from docs.producer import Producer  # noqa: E402

PRODUCER = Producer(area="render", needs=("host",), run=("--cc", "{cc}", "--out", "{out}"),
                    outputs=("texture-mip-levels.png",))
MIP = ("--textures", "launcher/demo/bistro/bistro.textures.toml",
       "--source", "launcher/demo/bistro/source/textures/pavement_cobblestone_02_basecolor.png",
       "--title", "A Bistro cobblestone's mip chain, each level half the last, at true size")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cc", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    return mip_figures.main([*MIP, "--cc", args.cc, "--out", args.out])


if __name__ == "__main__":
    raise SystemExit(main())
