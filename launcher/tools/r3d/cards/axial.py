"""Bake an upright billboard from azimuth views with a shared texel grid."""

import numpy as np

from r3d.cards import AXIAL_KEEP, AXIAL_TURNS, IMPOSTOR_TEXELS
from r3d.cards.bake import bake_pixels, lit_texels, prototype_samples, source_card
from r3d.cards.emit import cut_shape
from r3d.cards.far_chain import FAR_AXIAL, FarLevel
from r3d.objects.instances import place


def make_axial(src, carved, keep_alpha, seed, radiance, tonemap_white) -> FarLevel | None:
    sampled = prototype_samples(src, carved, keep_alpha, seed)
    if sampled is None:
        return None
    first, material, bounds, _, query, _, _ = sampled
    local = place(bounds - first.position, first.linear.T, 0)
    x, y, z = local.T
    radius = np.hypot(x, z).max()
    lo, hi = np.array([-radius, y.min()]), np.array([radius, y.max()])
    if np.any(hi <= lo):
        return None
    texel_size = (hi - lo).max() / IMPOSTOR_TEXELS
    colours, masks = [], []
    turns = np.linspace(0, 2 * np.pi, AXIAL_TURNS, endpoint=False)
    for turn in turns:
        sin, cos = np.sin(turn), np.cos(turn)
        card = source_card(first, np.zeros(3), np.array([cos, 0, -sin]), np.array([0, 1, 0]),
                           np.array([sin, 0, cos]), lo, hi, radius, texel_size)
        if turn == 0:
            front = card
        mask, albedo, _, points = bake_pixels(card, query, linear_albedo=True)
        masks.append(mask)
        colours.append(lit_texels(mask, albedo, points, card['n'], radiance, tonemap_white))
    count = np.sum(masks, axis=0)
    mask = count >= AXIAL_KEEP
    if not mask.any():
        return None
    mean = np.sum(colours, axis=0) / np.maximum(count[..., None], 1)
    shape = cut_shape(src.names[material], material, [mask], [mean], [front], first)
    return FarLevel(FAR_AXIAL, shape, 0.0, 0, False, deviation=radius)
