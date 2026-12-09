#!/usr/bin/env python3
"""One prototype circled: its source's silhouette beside its crossed cards' and its octahedral views', each impostor
with the pixels where it differs from the source in magenta. Writes a looping GIF to --out.

    python launcher/tools/r3d/cards/octahedral/orbit.py SCENE.scene.toml --object NAME (--match TEXT | --material NAME)
        --side N --out OUT.gif

The prototype is picked as compare.py picks one. The eye circles the prototype's sphere above its centre, so the
octahedral grid covers the upper half.
"""

import argparse
from pathlib import Path
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'render'))

from docs.figures import save_gif  # noqa: E402
from docs.plot_style import GIF_FPS, GIF_FRAMES, GIF_MILLISECONDS_PER_SECOND  # noqa: E402
from r3d.cards.impostor import MASK_CUT, make_impostor, shape_sphere  # noqa: E402
from r3d.cards.octahedral.compare import carved_object, prototypes  # noqa: E402
from r3d.cards.octahedral.views import PLANE_AXES, UP_AXIS, make_view_impostor  # noqa: E402
from r3d.cards.volume import replace_with_cards  # noqa: E402
from r3d.import_settings import load_scene, scene_mesh_renderer  # noqa: E402
from r3d.light import AlphaTest  # noqa: E402
from r3d.mesh_source import load_source, with_triangles  # noqa: E402
from r3d.poses import camera_rays  # noqa: E402
from r3d.ray_query import RayQuery  # noqa: E402
from render_compare import CHANGED_MAGENTA, DIFF_DIM, captioned  # noqa: E402

ORBIT_PIXELS = 160  # each panel's side
ORBIT_DISTANCE = 3.0  # the eye's distance from the prototype's centre, in sphere radii
ORBIT_ELEVATION_DEGREES = 20  # the eye's height above the centre, as an angle
SILHOUETTE = 255  # the source's covered pixels; an impostor's matching ones are dimmed by DIFF_DIM


def eyes(centre, radius):
    """GIF_FRAMES eye positions evenly around the up axis, ORBIT_ELEVATION_DEGREES above the centre."""
    elevation = np.radians(ORBIT_ELEVATION_DEGREES)
    turns = 2 * np.pi * np.arange(GIF_FRAMES) / GIF_FRAMES
    offsets = np.zeros((GIF_FRAMES, 3))
    offsets[:, PLANE_AXES[0]] = np.cos(elevation) * np.cos(turns)
    offsets[:, PLANE_AXES[1]] = np.cos(elevation) * np.sin(turns)
    offsets[:, UP_AXIS] = np.sin(elevation)
    return centre + ORBIT_DISTANCE * radius * offsets


def covered(query, eye, centre, radius):
    """Which of the panel's pixels the query hits, the sphere just filling the panel."""
    distance = np.linalg.norm(centre - eye)
    lens = radius / np.sqrt(distance ** 2 - radius ** 2)
    origins, directions = camera_rays(ORBIT_PIXELS, ORBIT_PIXELS, lens, eye, (centre - eye) / distance, 1)
    hit, _, _ = query.first_hits(origins, directions)
    return np.asarray(hit).reshape(ORBIT_PIXELS, ORBIT_PIXELS)


def panel(mask, source=None):
    """The source's silhouette, or an impostor's dimmed with where it differs from the source in magenta;
    (picture, differing pixel count)."""
    pixels = np.full((*mask.shape, 3), SILHOUETTE, dtype=np.uint8)
    pixels[mask] = 0
    if source is None:
        return Image.fromarray(pixels), 0
    pixels[mask] = SILHOUETTE * (1 - DIFF_DIM)
    differ = mask != source
    pixels[differ] = CHANGED_MAGENTA
    return Image.fromarray(pixels), int(differ.sum())


class Drawn:
    """An impostor's card queries, built once per view as the orbit first needs it."""

    def __init__(self, src, impostor, copy, cutoff):
        self.src, self.impostor, self.copy, self.cutoff, self.queries = src, impostor, copy, cutoff, {}

    def query(self, direction):
        index = self.impostor.view(direction)
        if index not in self.queries:
            nothing = np.zeros(len(self.src.tri_v), dtype=bool)
            cards = replace_with_cards(self.src, self.impostor.shapes()[index], [self.copy], nothing, nearest=True)
            self.queries[index] = RayQuery(cards.p, cards.tri_v, hit_filter=AlphaTest(cards, self.cutoff))
        return self.queries[index]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('scene', type=Path)
    parser.add_argument('--object', required=True)
    parser.add_argument('--match', action='append', default=[])
    parser.add_argument('--material', action='append', default=[])
    parser.add_argument('--side', required=True, type=int)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args(argv)
    job = scene_mesh_renderer(load_scene(args.scene), args.object)
    if job is None:
        parser.error('--object must name a mesh renderer')
    src = load_source(job.settings)
    picked = prototypes(src, args.match, args.material)
    if len(picked) != 1:
        parser.error('give one --match or --material that names a prototype')
    _, object_id = picked[0]
    carved, _ = carved_object(src, object_id)
    centre, radius = shape_sphere(carved)
    copy = carved['copies'][0][0]
    keep_alpha, seed = job.settings.alpha_keep, job.settings.seed
    cutoff = keep_alpha or MASK_CUT
    own = src.tri_o == object_id
    alone = with_triangles(src, src.tri_v[own], src.tri_t[own], src.tri_m[own])
    source = RayQuery(alone.p, alone.tri_v, hit_filter=AlphaTest(alone, keep_alpha))
    octahedral, _, _ = make_view_impostor(src, carved, keep_alpha, seed, args.side, True)
    methods = (('crossed cards', Drawn(src, make_impostor(src, carved, keep_alpha, seed), copy, cutoff)),
               (f'octahedral {args.side}', Drawn(src, octahedral, copy, cutoff)))
    frames = []
    for eye in eyes(centre, radius):
        truth = covered(source, eye, centre, radius)
        pictures = [captioned(panel(truth)[0], 'source')]
        for label, drawn in methods:
            picture, differ = panel(covered(drawn.query(eye - centre), eye, centre, radius), truth)
            pictures.append(captioned(picture, f'{label}: {differ} px'))
        frames.append(np.concatenate([np.asarray(picture) for picture in pictures], axis=1))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    save_gif(frames, args.out, GIF_MILLISECONDS_PER_SECOND / GIF_FPS)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
