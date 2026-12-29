"""A host render's AVI as an H.264 MP4, every frame at the AVI's own rate and size.

    python launcher/tools/render/avi_to_mp4.py AVI MP4

Apart from docs/figures.py, whose imports key every doc figure: a new encoder must not redraw them.
"""
import argparse
import pathlib
import sys

from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "device"))
from check_avi import read_video
from video_encode import VideoWriter  # noqa: E402


def convert(avi, out):
    rate, frames = read_video(avi)
    pathlib.Path(out).parent.mkdir(parents=True, exist_ok=True)
    writer = VideoWriter(out, rate)
    whole = False
    try:
        for frame in frames:
            writer.add(Image.fromarray(frame))
        whole = True
    finally:
        writer.close(abort=not whole)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("avi", type=pathlib.Path)
    parser.add_argument("mp4", type=pathlib.Path)
    args = parser.parse_args(argv)
    convert(args.avi, args.mp4)


if __name__ == "__main__":
    main()
