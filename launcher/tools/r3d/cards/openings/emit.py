"""Pack opaque opening pictures and emit one quad per opening."""

import numpy as np

from r3d import log
from r3d.cards import CARD_MIP_LEVELS
from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES, page_uvs
from r3d.cards.pages import pack_pages, padded_side
from r3d.light import to_srgb8
from r3d.lit_mesh import both_sides
from r3d.texture import texture_asset
from render.colour_maths import lab

SHAPE_NAME = "opening"
# One shape and material let the openings share transform batches.
TEXTURED_MATERIAL = 0
# A perimeter walks the upper edge in reverse, and the wall UV frame faces inward.
RIM_UVS = QUAD_CORNERS[[0, 1, 3, 2]]
RIM_TRIANGLES = np.array([0, 3, 1, 2])[QUAD_TRIANGLES]


def rim_mesh(pocket):
    """Inward axes give counterclockwise UV triangles inward normals."""
    uv, = pocket.loops
    plane = pocket.hole.plane
    points = uv @ np.array([plane.u, plane.v]) + (plane.d0 - pocket.card_depth) * plane.n
    return points, RIM_UVS, RIM_TRIANGLES


def opening_mesh(meshes):
    """Geometry shared by visibility and the textured shape."""
    positions, _, triangles = zip(*meshes, strict=True)
    sizes = [len(card) for card in positions]
    starts = np.cumsum([0, *sizes[:-1]])
    tris = np.concatenate([faces + start for faces, start in zip(triangles, starts, strict=True)])
    return dict(positions=np.concatenate(positions), tris=tris)


def opening_shape(pockets, captures, meshes, *, shape, tonemap_white):
    """Put all cards in one shape, with one INDEX4 palette per page."""
    rgb = [to_srgb8(image, tonemap_white) for image in captures]
    inside = [np.ones(image.shape[:2], dtype=bool) for image in rgb]
    means = [np.rint(image.mean(axis=(0, 1))).astype(int) for image in rgb]
    # The shelf packer's size ordering keeps the page count fixed when equal-sized cards are grouped by colour.
    mean_lab = lab(np, np.asarray(means) / texture_asset.BYTE_MAX)
    order = sorted(range(len(means)), key=lambda index: tuple(mean_lab[index]))
    masks, packed = pack_pages([inside[index] for index in order])
    rects = [packed[index] for index in np.argsort(order)]
    padding = 1 << (CARD_MIP_LEVELS - 1)
    textures = []
    for page, mask in enumerate(masks):
        pattern = np.zeros((*mask.shape, texture_asset.TINT_RGB), dtype=np.uint8)
        cards = [i for i, rect in enumerate(rects) if rect[0] == page]
        for i in cards:
            _, x, y, w, h = rects[i]
            light = max(texture_asset.display_luma(means[i]), 1)
            ratio = np.clip(np.rint(rgb[i] * texture_asset.ONE / light), 0, texture_asset.BYTE_MAX).astype(np.uint8)
            pattern[y - padding:y - padding + padded_side(h, padding),
                    x - padding:x - padding + padded_side(w, padding)] = np.pad(
                        ratio, ((padding, padded_side(h, padding) - h - padding),
                                (padding, padded_side(w, padding) - w - padding), (0, 0)), mode="edge")
        texture = texture_asset.opaque_page(mask, pattern, CARD_MIP_LEVELS)
        textures.append(texture)
        indices, palette = np.asarray(texture.levels[0]), np.asarray(texture.palette)
        errors = []
        for i in cards:
            _, x, y, w, h = rects[i]
            light = texture_asset.display_luma(means[i])
            restored = np.minimum(palette[indices[y:y + h, x:x + w]] * light / texture_asset.ONE,
                                  texture_asset.BYTE_MAX)
            expected = lab(np, rgb[i] / texture_asset.BYTE_MAX)
            quantized = lab(np, restored / texture_asset.BYTE_MAX)
            errors.extend(np.linalg.norm(expected - quantized, axis=-1).ravel())
        log(f"openings page {page}: mean dE76 {np.mean(errors) if errors else 0.:.3f} ({len(errors)} texels)")
    sizes = [len(card) for card, _, _ in meshes]
    uvs = [uv for _, uv, _ in meshes]
    vertex_uvs = np.concatenate([page_uvs(corners, rect) for corners, rect in zip(uvs, rects, strict=True)])
    pages = [rect[0] for rect in rects]
    labels = np.full(len(shape["tris"]), TEXTURED_MATERIAL)
    shape.update(materials=labels,
                 normals=np.repeat([pocket.hole.plane.n for pocket in pockets], sizes, axis=0),
                 vertex_uvs=vertex_uvs, pages=textures, page_of_card=pages, vertex_pages=np.repeat(pages, sizes),
                 name=SHAPE_NAME, rule=dict(match=dict(material=SHAPE_NAME)), labels=labels)
    colours = np.repeat(means, sizes, axis=0)
    return shape, both_sides(colours, colours)
