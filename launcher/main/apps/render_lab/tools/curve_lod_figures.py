"""Render two presets with the curve LOD view and lay them out side by side."""
import argparse
import pathlib
import subprocess
import sys
import tempfile

from PIL import Image

TOOL = pathlib.Path(__file__).resolve().parent
ROOT = TOOL.parents[4]
sys.path.insert(0, str(ROOT / "launcher/tools"))
sys.path.insert(0, str(ROOT / "launcher/tools/render"))
from docs.figures import save_png  # noqa: E402
from docs.producer import Producer  # noqa: E402
from render_compare import still_sheet  # noqa: E402

PRODUCER = Producer(
    area="render",
    needs=("host", "bakes"),
    outputs=("curves-lod.png",),
    run=("--scene", "Cables=stress-curve-cables", "--scene", "Distant=stress-curve-distant",
         "--out", "{out}/curves-lod.png"),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", action="append", required=True, metavar="TITLE=KEY")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args()
    scenes = [spec.partition("=") for spec in args.scene]
    if any(not title or not key for title, _, key in scenes):
        parser.error("--scene expects TITLE=KEY")

    with tempfile.TemporaryDirectory() as work:
        folder = pathlib.Path(work)
        subprocess.run(["sh", str(TOOL / "render_lab_render_host.sh"), "--build-only", "-o", work], check=True)
        columns = []
        for i, (title, _, key) in enumerate(scenes):
            picture = folder / f"frame-{i}.bmp"
            subprocess.run([str(folder / "render_lab_render"), "--scene", key, "--quarter", "0", "--no-hud",
                            "--view", "curve-lod", "--frames", "1", "-o", str(picture)], check=True)
            with Image.open(picture) as image:
                columns.append((title, image.copy()))
        save_png(still_sheet([columns]), args.out)


if __name__ == "__main__":
    main()
