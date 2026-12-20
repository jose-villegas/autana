"""Pack opaque opening pictures and stitch the rectangle to its wall."""

import pathlib

import numpy as np

from build.c_header import read_define
from r3d import log
from r3d.cards import CARD_MIP_LEVELS
from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES, page_uvs
from r3d.cards.openings.capture import picture_size
from r3d.cards.pages import PAGE_CONTENT_SIDE, PAGE_PADDING, PAGE_SIDE, pack_pages, padded_side, shelf_layout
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
PAGE_BYTES = texture_asset.entry_size(PAGE_SIDE, CARD_MIP_LEVELS)
TINT_HEADER = pathlib.Path(__file__).resolve().parents[4] / "main/render/texture/r3d_texture_tint.h"
TINT_DARK = read_define(TINT_HEADER, "R3D_TEXTURE_TINT_DARK")


def budget_scale(cards, pitches, budget):
    """Bracket a fitting shelf layout, then bisect to floating-point resolution."""
    if budget is None:
        return 1., 0
    if budget < PAGE_BYTES:
        raise ValueError(f"opening texture budget needs at least {PAGE_BYTES} bytes")
    trials = 0

    def fits(scale):
        nonlocal trials
        trials += 1
        sizes = [picture_size(card.outline, pitch * scale)[::-1] for card, pitch in zip(cards, pitches, strict=True)]
        pages, _ = shelf_layout(sizes)
        if pages * PAGE_BYTES <= budget:
            return True
        if all(max(size) == 1 for size in sizes):
            raise ValueError(f"opening texture budget needs at least {pages * PAGE_BYTES} bytes")
        return False

    low = high = 1.
    while not fits(high):
        low, high = high, high * 2
    while low < (mid := (low + high) / 2) < high:
        if fits(mid):
            high = mid
        else:
            low = mid
    return high, trials


def edge_runs(card, points, tolerance):
    """Indices in increasing perimeter order, including both endpoints."""
    local = card.plane.uv(points)
    on = np.abs(card.plane.depth(points)) <= tolerance
    for i, a in enumerate(card.outline):
        b = card.outline[(i + 1) % len(card.outline)]
        axis = np.argmax(abs(b - a))
        along = (local[:, axis] - a[axis]) / (b[axis] - a[axis])
        mask = on & (abs(local[:, 1 - axis] - a[1 - axis]) <= tolerance)
        indices = np.flatnonzero(mask & (along >= 0) & (along <= 1))
        yield i, indices[np.argsort(along[indices])]


def stitched_mesh(card, points, tolerance=None):
    """One textured triangle per surviving mid-edge point, wound against the card."""
    from r3d.geometry import WELD_TOLERANCE

    tolerance = WELD_TOLERANCE if tolerance is None else tolerance
    corners = card.corners
    vertices, uv, faces = list(corners), list(RIM_UVS), list(RIM_TRIANGLES)
    for i, run in edge_runs(card, points, tolerance):
        j = (i + 1) % len(corners)
        for point in np.unique(points[run], axis=0):
            if (np.rint(corners / tolerance) == np.rint(point / tolerance)).all(axis=1).any():
                continue
            faces.append([j, len(vertices), i])
            vertices.append(point)
            uv.append(np.clip((card.plane.uv(point) - card.lo) / (card.hi - card.lo), 0., 1.))
    return np.array(vertices), np.array(uv), np.array(faces)


def opening_mesh(meshes):
    """Geometry shared by visibility and the textured shape."""
    positions, _, triangles = zip(*meshes, strict=True)
    sizes = [len(card) for card in positions]
    starts = np.cumsum([0, *sizes[:-1]])
    tris = np.concatenate([faces + start for faces, start in zip(triangles, starts, strict=True)])
    return dict(positions=np.concatenate(positions), tris=tris)


def opening_shape(rectangles, captures, meshes, *, shape, tonemap_white):
    """Put all cards in one shape, with one INDEX4 palette per page."""
    rgb = [to_srgb8(image, tonemap_white) for image in captures]
    inside = [np.ones(image.shape[:2], dtype=bool) for image in rgb]
    means = np.rint([image.mean(axis=(0, 1)) for image in rgb]).astype(int)
    # The span restores the vertex hue except on dark triangles, which keep the page's neutral tint.
    light = means.astype(float)
    dark = means.sum(axis=1) < TINT_DARK
    light[dark] = texture_asset.display_luma(means[dark])[:, None]
    ratios = [np.clip(np.rint(image * texture_asset.ONE / value), 0, texture_asset.BYTE_MAX).astype(np.uint8)
              for image, value in zip(rgb, np.maximum(light, 1), strict=True)]
    # The shelf packer's size ordering keeps the page count fixed when equal-sized cards are grouped by colour.
    mean_lab = lab(np, np.asarray(means) / texture_asset.BYTE_MAX)
    order = sorted(range(len(rgb)), key=lambda i: tuple(mean_lab[i]))
    masks, packed = pack_pages([inside[index] for index in order])
    rects = [packed[index] for index in np.argsort(order)]
    patterns = [np.zeros((*mask.shape, texture_asset.TINT_RGB), dtype=np.uint8) for mask in masks]
    for image, (page, x, y, w, h) in zip(ratios, rects, strict=True):
        width, height = padded_side(w, PAGE_PADDING), padded_side(h, PAGE_PADDING)
        columns = np.clip(np.arange(width) - PAGE_PADDING, 0, image.shape[1] - 1)
        rows = np.clip(np.arange(height) - PAGE_PADDING, 0, image.shape[0] - 1)
        x, y = x - PAGE_PADDING, y - PAGE_PADDING
        patterns[page][y:y + height, x:x + width] = image[np.ix_(rows, columns)]
    textures = []
    for page, mask in enumerate(masks):
        cards = [i for i, rect in enumerate(rects) if rect[0] == page]
        texture = texture_asset.opaque_page(mask, patterns[page], CARD_MIP_LEVELS, used=texture_asset.opaque_palette(patterns[page][mask]))
        textures.append(texture)
        indices, palette = np.asarray(texture.levels[0]), np.asarray(texture.palette)
        errors = []
        for i in cards:
            _, x, y, w, h = rects[i]
            restored = np.minimum(palette[indices[y:y + h, x:x + w]] * light[i] / texture_asset.ONE,
                                  texture_asset.BYTE_MAX)
            expected = lab(np, rgb[i] / texture_asset.BYTE_MAX)
            quantized = lab(np, restored / texture_asset.BYTE_MAX)
            errors.extend(np.linalg.norm(expected - quantized, axis=-1).ravel())
        log(f"openings page {page}: mean dE76 {np.mean(errors) if errors else 0.:.3f} "
            f"({len(errors)} texels before tint grouping)")
    sizes = [len(card) for card, _, _ in meshes]
    uvs = [uv for _, uv, _ in meshes]
    vertex_uvs = np.concatenate([page_uvs(corners, rect) for corners, rect in zip(uvs, rects, strict=True)])
    pages = [rect[0] for rect in rects]
    labels = np.full(len(shape["tris"]), TEXTURED_MATERIAL)
    shape.update(materials=labels,
                 normals=np.repeat([card.plane.n for card in rectangles], sizes, axis=0),
                 vertex_uvs=vertex_uvs, pages=textures, page_of_card=pages, vertex_pages=np.repeat(pages, sizes),
                 name=SHAPE_NAME, rule=dict(match=dict(material=SHAPE_NAME)), labels=labels)
    colours = np.repeat(means, sizes, axis=0)
    return shape, both_sides(colours, colours)


def capture_cards(cards, shape, job, scene, source_rows, eyes, focal):
    """One bounded picture per card, with a common pitch multiplier for the page budget."""
    from r3d.objects.instances import Instance
    from r3d.reference_render import lit_source, reference_variant
    from .capture import backing_source, capture_opaque
    from .ornaments import FRONT, BEHIND

    source = lit_source(job, scene, variant=reference_variant())
    backing = backing_source(source, cards[0].plane.unit)
    pitches = [max(np.median(np.linalg.norm(eyes - card.corners.mean(axis=0), axis=1)) / focal,
                   max(card.hi - card.lo) / PAGE_CONTENT_SIDE) for card in cards]
    scale, _ = budget_scale(cards, pitches, getattr(job.settings.openings, "texture_bytes", None))
    pictures = []
    for card, pitch in zip(cards, pitches, strict=True):
        plane = card.plane
        limits = (-FRONT * plane.unit, BEHIND * plane.unit)
        resolution = tuple(np.minimum(picture_size(card.outline, pitch * scale), PAGE_CONTENT_SIDE))
        pictures.append(capture_opaque(plane, (card.outline,), limits, pitch * scale, source, job, scene,
                                       triangles=source_rows[card.touched], resolution=resolution, backing=backing))
    _, rgb = opening_shape(cards, pictures, [card.mesh for card in cards], shape=shape,
                           tonemap_white=scene.tonemap_white)
    shape["name"] += f".{job.asset_name}"
    shape["rule"]["match"] = None
    placement = Instance(int(cards[0].objects[0]), np.eye(3), np.zeros(3), False, 0.)
    shape["copies"] = [(placement, (shape["positions"], rgb, shape["tris"], shape["materials"]))]
