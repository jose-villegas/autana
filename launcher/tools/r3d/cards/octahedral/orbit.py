#!/usr/bin/env python3
"""One prototype circled: its textured source beside its crossed cards and its octahedral views, the source in its
albedo and each impostor as the board draws a MASK1 card: its page's tint, the mean of its cards' corner colours, lit
at the dithered luminance level of those corners. Then each impostor dimmed with the pixels where its silhouette
differs from the source's in magenta. Writes a looping GIF to --out.

    python launcher/tools/r3d/cards/octahedral/orbit.py SCENE.scene.toml --object NAME (--match TEXT | --material NAME)
        --side N --out OUT.gif

The prototype is picked as compare.py picks one. The eye circles the prototype's sphere above its centre, so the
octahedral grid covers the upper half. Colours are unlit albedo in 8-bit display values, before the panel's RGB565.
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
from r3d.light import AlphaTest, albedo_from_uv, encode_srgb8  # noqa: E402
from r3d.mesh_source import load_source, with_triangles  # noqa: E402
from r3d.poses import camera_rays  # noqa: E402
from r3d.ray_query import RayQuery  # noqa: E402
from r3d.texture.texture_asset import OWNER as TEXTURE_OWNER  # noqa: E402
from build.c_header import read_defines  # noqa: E402
from render_compare import captioned, diff_pixels  # noqa: E402

ORBIT_PIXELS = 160  # each panel's side
ORBIT_DISTANCE = 3.0  # the eye's distance from the prototype's centre, in sphere radii
ORBIT_ELEVATION_DEGREES = 20  # the eye's height above the centre, as an angle
BACKGROUND = 255  # the panels' white
TEXTURE_LEVEL = 0  # the source's textures are sampled at their finest level
BYTE = 255
LUMA_R, LUMA_G, LUMA_B, LUMA_SHIFT, LIGHT_LEVELS = read_defines(
    TEXTURE_OWNER, "R3D_TEXTURE_", ("LUMA_R", "LUMA_G", "LUMA_B", "LUMA_SHIFT", "LIGHT_LEVELS"))
BAYER_SIDE = 4  # the span fill's ordered dither, bayer4x4 in image/pixel/bayer.h


def eyes(centre, radius):
    """GIF_FRAMES eye positions evenly around the up axis, ORBIT_ELEVATION_DEGREES above the centre."""
    elevation = np.radians(ORBIT_ELEVATION_DEGREES)
    turns = 2 * np.pi * np.arange(GIF_FRAMES) / GIF_FRAMES
    offsets = np.zeros((GIF_FRAMES, 3))
    offsets[:, PLANE_AXES[0]] = np.cos(elevation) * np.cos(turns)
    offsets[:, PLANE_AXES[1]] = np.cos(elevation) * np.sin(turns)
    offsets[:, UP_AXIS] = np.sin(elevation)
    return centre + ORBIT_DISTANCE * radius * offsets


def trace(query, eye, centre, radius):
    """(hit mask, triangle, point) for each of the panel's pixels, row by row, the sphere just filling the panel."""
    distance = np.linalg.norm(centre - eye)
    lens = radius / np.sqrt(distance ** 2 - radius ** 2)
    origins, directions = camera_rays(ORBIT_PIXELS, ORBIT_PIXELS, lens, eye, (centre - eye) / distance, 1)
    hit, along, tri = query.first_hits(origins, directions)
    return hit, tri, origins + directions * along[:, None]


def barycentric(corners, points):
    """Barycentric weights (N x 3) of `points` in the triangles `corners` (N x 3 x 3)."""
    a, b, c = corners[:, 0], corners[:, 1], corners[:, 2]
    e1, e2, d = b - a, c - a, points - a
    d11, d12, d22 = (e1 * e1).sum(1), (e1 * e2).sum(1), (e2 * e2).sum(1)
    d31, d32 = (d * e1).sum(1), (d * e2).sum(1)
    det = np.where(np.abs(d11 * d22 - d12 * d12) > 0, d11 * d22 - d12 * d12, 1.0)
    v, w = (d22 * d31 - d12 * d32) / det, (d11 * d32 - d12 * d31) / det
    return np.column_stack([1 - v - w, v, w])


def source_albedo(model, tri, points):
    """Linear albedo of the source at hits: each material's texture (or colour) times its vertex colours."""
    bary = barycentric(model.p[model.tri_v[tri]], points)
    albedo = np.ones((len(tri), 3))
    for material in np.unique(model.tri_m[tri]):
        rows = model.tri_m[tri] == material
        kd = model.materials.get(model.names[material], {}).get('Kd', (1.0, 1.0, 1.0))
        texture = model.textures[material]
        uv = (model.uv[model.tri_t[tri[rows]]] * bary[rows, :, None]).sum(axis=1)
        albedo[rows] = albedo_from_uv(texture, kd, uv, None if texture is None else np.full(len(uv), TEXTURE_LEVEL))
    if model.colors is not None:
        albedo *= (model.colors[model.tri_v[tri]] * bary[:, :, None]).sum(axis=1)
    return albedo


def luma_weights():
    """The board's luminance weights per 8-bit channel, as r3d_texture.h's R3D_TEXTURE_LUMA_*."""
    return np.array([LUMA_R, LUMA_G, LUMA_B]) / (1 << LUMA_SHIFT)


def luma(rgb):
    """The board's integer luminance of 8-bit colours, as r3d_texture.c's luma()."""
    rgb = np.asarray(rgb, dtype=np.int64)
    return (LUMA_R * rgb[..., 0] + LUMA_G * rgb[..., 1] + LUMA_B * rgb[..., 2]) >> LUMA_SHIFT


def bayer(side):
    """The ordered-dither threshold matrix, side x side, values 0 .. side^2 - 1."""
    matrix = np.zeros((1, 1), dtype=np.int64)
    while len(matrix) < side:
        matrix = np.block([[4 * matrix, 4 * matrix + 2], [4 * matrix + 3, 4 * matrix + 1]])
    return matrix


def page_tints(shape):
    """Each page's tint: the mean 8-bit corner colour over the triangles drawn with it, as uv_transfer.drawn_tint."""
    rgb = encode_srgb8(np.asarray(shape['albedo']))
    tris = np.asarray(shape['tris'])
    page = np.repeat(shape['page_of_card'], len(tris) // len(shape['page_of_card']))
    return {p: rgb[tris[page == p]].reshape(-1, 3).mean(axis=0) for p in np.unique(page)}


def card_pixels(cards, shape, first, tri, points, where):
    """The 8-bit colours the board draws at hits on one copy's cards (`tri` counts the shape's faces): the page's tint
    at the corners' dithered light level. `where` holds each hit's flat pixel index in the panel, for the dither."""
    corners = cards.tri_v[tri]
    bary = barycentric(cards.p[corners], points)
    rgb = encode_srgb8(np.asarray(shape['albedo']))[corners - first]
    level_max = LIGHT_LEVELS - 1
    level = (rgb @ luma_weights()) * level_max / BYTE
    threshold = bayer(BAYER_SIDE)[(where // ORBIT_PIXELS) % BAYER_SIDE, (where % ORBIT_PIXELS) % BAYER_SIDE]
    lit = np.minimum(np.floor((level * bary).sum(axis=1) + threshold / BAYER_SIDE ** 2), level_max)
    tints = page_tints(shape)
    page = np.repeat(shape['page_of_card'], len(shape['tris']) // len(shape['page_of_card']))[tri]
    tint = np.array([tints[p] for p in page]).reshape(-1, 3)
    tint_luma = np.maximum(luma(np.round(tint)), 1)
    return np.minimum(np.round(tint) * lit[:, None] * BYTE // (level_max * tint_luma[:, None]), BYTE)


def picture(hit, colours):
    """The panel's pixels: the 8-bit `colours` where hit, white elsewhere."""
    pixels = np.full((ORBIT_PIXELS * ORBIT_PIXELS, 3), BACKGROUND, dtype=np.uint8)
    pixels[hit] = np.asarray(colours).astype(np.uint8)
    return pixels.reshape(ORBIT_PIXELS, ORBIT_PIXELS, 3)


def silhouette_diff(pixels, hit, source_hit):
    """(the impostor's pixels dimmed with where its silhouette differs from the source's in magenta, that count)."""
    differ = (hit != source_hit).reshape(ORBIT_PIXELS, ORBIT_PIXELS)
    return diff_pixels(pixels, differ), int(differ.sum())


class Drawn:
    """An impostor's cards per view, traced and coloured, built once per view as the orbit first needs it."""

    def __init__(self, src, impostor, copy, cutoff):
        self.src, self.impostor, self.copy, self.cutoff, self.views = src, impostor, copy, cutoff, {}

    def draw(self, eye, centre, radius):
        index = self.impostor.view(eye - centre)
        if index not in self.views:
            shape = self.impostor.shapes()[index]
            nothing = np.zeros(len(self.src.tri_v), dtype=bool)
            cards = replace_with_cards(self.src, shape, [self.copy], nothing, nearest=True)
            self.views[index] = shape, cards, RayQuery(cards.p, cards.tri_v, hit_filter=AlphaTest(cards, self.cutoff))
        shape, cards, query = self.views[index]
        hit, tri, points = trace(query, eye, centre, radius)
        colours = card_pixels(cards, shape, len(self.src.p), tri[hit], points[hit], np.flatnonzero(hit))
        return hit, picture(hit, colours)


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
        truth, tri, points = trace(source, eye, centre, radius)
        albedo = encode_srgb8(source_albedo(alone, tri[truth], points[truth]))
        panels = [captioned(Image.fromarray(picture(truth, albedo)), 'source')]
        differences = []
        for label, drawn in methods:
            hit, pixels = drawn.draw(eye, centre, radius)
            panels.append(captioned(Image.fromarray(pixels), label))
            marked, count = silhouette_diff(pixels, hit, truth)
            differences.append(captioned(Image.fromarray(marked), f'{count} px differ'))
        frames.append(np.concatenate([np.asarray(panel) for panel in panels + differences], axis=1))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    save_gif(frames, args.out, GIF_MILLISECONDS_PER_SECOND / GIF_FPS)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
