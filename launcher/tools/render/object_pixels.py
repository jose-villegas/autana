"""Count the pixels each source object draws in a triangle ID capture, and find objects one revision erases.

    object_pixels.py count SCENE.scene.toml OBJECT IDS_DIR --out counts.csv
    object_pixels.py compare A.csv B.csv [--label-a TEXT] [--label-b TEXT] [--reduced SHARE]

count reads a capture written with `scene_viewer.sh SCENE --view triangles --ids IDS_DIR` (the same
--frames and --dt for both revisions), maps every pixel's drawn triangle to its nearest source triangle,
as `render_compare.py --material-ids` does (the scene's other renderers are left out), and writes one `frame,object,pixels` row for each source
object a frame shows. Run it in the checkout that made the capture: it reads that checkout's bakes.

compare sums each object over the path and lists every object A draws and B never does, exiting 1 if
there is one. With --reduced SHARE it also lists, without failing, the objects B draws with less than SHARE
of A's pixels.
"""
import argparse
import csv
import pathlib
import sys
from collections import Counter

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d import material_ids  # noqa: E402

FIELDS = ('frame', 'object', 'pixels')


def object_counts(scene_path, object_name, ids_dir):
    """{(frame, source object name): pixels} of a triangle ID capture."""
    source, _job, bundle, texture_pack, placement = material_ids.drawn_assets(scene_path, object_name)
    maps = []
    material_ids.drawn_ids(ids_dir, bundle, source, placement, texture_pack, object_maps=maps,
                           other_bundles=True)
    counts = {}
    for frame, owners in enumerate(maps):
        shown, pixels = np.unique(owners[owners != material_ids.EMPTY], return_counts=True)
        counts.update({(frame, source.object_names[obj]): int(n) for obj, n in zip(shown, pixels)})
    return counts


def write_counts(path, counts):
    with open(path, 'w', newline='') as handle:
        rows = csv.writer(handle)
        rows.writerow(FIELDS)
        rows.writerows((frame, name, pixels) for (frame, name), pixels in sorted(counts.items()))


def read_counts(path):
    with open(path, newline='') as handle:
        return {(int(row['frame']), row['object']): int(row['pixels']) for row in csv.DictReader(handle)}


def path_totals(counts):
    """{object: (pixels over every frame, frame where it draws most)}."""
    totals, peak = Counter(), {}
    for (frame, name), pixels in counts.items():
        totals[name] += pixels
        if pixels > peak.get(name, (0, -1))[0]:
            peak[name] = pixels, frame
    return {name: (total, peak[name][1]) for name, total in totals.items()}


def erased(a, b):
    """(A pixels, object, A's busiest frame) for each object A draws along the path and B never draws, most first.
    The whole path is the unit: between two bakes, edge pixels change owner under the nearest-triangle mapping,
    so one frame's zero is not an erased object."""
    a, b = path_totals(a), path_totals(b)
    return sorted(((total, name, frame) for name, (total, frame) in a.items() if name not in b), reverse=True)


def reduced(a, b, share):
    """(B's share of A's pixels, A pixels, B pixels, object, A's busiest frame) for each object B draws with less
    than `share` of A's pixels along the path, smallest share first."""
    a, b = path_totals(a), path_totals(b)
    return sorted((b[name][0] / total, total, b[name][0], name, frame) for name, (total, frame) in a.items()
                  if name in b and b[name][0] < share * total)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    count = commands.add_parser('count', help='pixels per source object of one capture')
    count.add_argument('scene')
    count.add_argument('object')
    count.add_argument('ids')
    count.add_argument('--out', required=True)
    compare = commands.add_parser('compare', help='objects B erases where A draws them')
    compare.add_argument('a')
    compare.add_argument('b')
    compare.add_argument('--label-a', default='A')
    compare.add_argument('--label-b', default='B')
    compare.add_argument('--reduced', type=float, metavar='SHARE')
    args = parser.parse_args(argv)
    if args.command == 'count':
        write_counts(args.out, object_counts(args.scene, args.object, args.ids))
        return 0
    a, b = read_counts(args.a), read_counts(args.b)
    lost = erased(a, b)
    print(f"{len(lost)} object(s) {args.label_a} draws along the path and {args.label_b} never draws")
    for total, name, frame in lost:
        print(f"  {name}: {args.label_a} {total} px, most at frame {frame}")
    if args.reduced is not None:
        fewer = reduced(a, b, args.reduced)
        print(f"{len(fewer)} object(s) {args.label_b} draws with under {args.reduced:g} of {args.label_a}'s pixels")
        for kept, total, drawn, name, frame in fewer:
            print(f"  {name}: {kept:.2f}, {args.label_a} {total} px, {args.label_b} {drawn} px, most at frame {frame}")
    return 1 if lost else 0

if __name__ == '__main__':
    sys.exit(main())
