"""Pack opaque opening pictures and emit their exact rim polygons."""

import numpy as np

from r3d import log
from r3d.cards import CARD_MIP_LEVELS
from r3d.cards.emit import page_uvs
from r3d.cards.openings.capture import rim_mask
from r3d.cards.pages import pack_pages, padded_side
from r3d.light import to_srgb8
from r3d.lit_mesh import both_sides
from r3d.texture import texture_asset
from render.colour_maths import lab

SHAPE_NAME = "opening"
# One shape and material let the openings share transform batches.
TEXTURED_MATERIAL = 0


def rim_mesh(pocket):
    """Inward axes give counterclockwise UV triangles inward normals."""
    from shapely import Polygon, constrained_delaunay_triangles

    uv = np.concatenate(pocket.rim.polygons)
    outer, *holes = pocket.rim.polygons
    by_uv = {tuple(point): index for index, point in enumerate(uv)}
    triangles = []
    for triangle in constrained_delaunay_triangles(Polygon(outer, holes)).geoms:
        ring = list(triangle.exterior.coords)[:-1]
        if triangle.exterior.is_ccw:
            ring.reverse()
        triangles.append([by_uv[point] for point in ring])
    tris = np.asarray(triangles, dtype=int)
    if np.unique(tris).size != len(uv):
        raise ValueError("opening triangulation did not retain every rim vertex")
    plane = pocket.hole.plane
    points = uv @ np.array([plane.u, plane.v]) + (plane.d0 - pocket.card_depth) * plane.n
    lo, hi = pocket.box.reshape(2, 2)
    return points, (uv - lo) / (hi - lo), tris


def opening_shape(pockets, captures, *, tonemap_white):
    """Put all cards in one shape, with one INDEX4 palette per page."""
    rgb = [to_srgb8(image, tonemap_white) for image in captures]
    inside = [rim_mask(pocket, *image.shape[:2][::-1]) for pocket, image in zip(pockets, rgb, strict=True)]
    means = [np.rint(image[mask].mean(axis=0) if mask.any() else image.mean(axis=(0, 1))).astype(int)
             for image, mask in zip(rgb, inside, strict=True)]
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
        # A narrow polygon can miss every base texel centre.
        texture = texture_asset.opaque_page(mask if mask.any() else ~mask, pattern, CARD_MIP_LEVELS)
        textures.append(texture)
        indices, palette = np.asarray(texture.levels[0]), np.asarray(texture.palette)
        errors = []
        for i in cards:
            _, x, y, w, h = rects[i]
            light = texture_asset.display_luma(means[i])
            restored = np.minimum(palette[indices[y:y + h, x:x + w]] * light / texture_asset.ONE,
                                  texture_asset.BYTE_MAX)
            expected = lab(np, rgb[i][inside[i]] / texture_asset.BYTE_MAX)
            quantized = lab(np, restored[inside[i]] / texture_asset.BYTE_MAX)
            errors.extend(np.linalg.norm(expected - quantized, axis=-1))
        log(f"openings page {page}: mean dE76 {np.mean(errors) if errors else 0.:.3f} ({len(errors)} texels)")
    positions, uvs, triangles = zip(*(rim_mesh(pocket) for pocket in pockets), strict=True)
    sizes = [len(card) for card in positions]
    starts = np.cumsum([0, *sizes[:-1]])
    tris = np.concatenate([faces + start for faces, start in zip(triangles, starts, strict=True)])
    vertex_uvs = np.concatenate([page_uvs(corners, rect) for corners, rect in zip(uvs, rects, strict=True)])
    pages = [rect[0] for rect in rects]
    labels = np.full(len(tris), TEXTURED_MATERIAL)
    shape = dict(positions=np.concatenate(positions), tris=tris, materials=labels,
                 normals=np.repeat([pocket.hole.plane.n for pocket in pockets], sizes, axis=0),
                 vertex_uvs=vertex_uvs, pages=textures, page_of_card=pages, vertex_pages=np.repeat(pages, sizes),
                 name=SHAPE_NAME, rule=dict(match=dict(material=SHAPE_NAME)), labels=labels)
    colours = np.repeat(means, sizes, axis=0)
    return shape, both_sides(colours, colours)
