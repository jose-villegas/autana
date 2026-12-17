"""Pack opaque opening pictures and emit tiled lids on the wall boundary."""

import numpy as np
from scipy.cluster.hierarchy import DisjointSet

from r3d import log
from r3d.cards import CARD_MIP_LEVELS
from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES, page_uvs
from r3d.cards.choose import split_cards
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


def picture_tiles(size):
    """Integer texel bounds shared by geometry, page trials and capture slices."""
    cards, _ = split_cards([dict(lo=np.zeros_like(size), hi=np.asarray(size))], PAGE_CONTENT_SIDE,
                           texel_size=1., alignment=PAGE_PADDING)
    return [(card["lo"], card["hi"]) for card in cards]


def budget_scale(pockets, pitches, budget):
    """Bracket a fitting shelf layout, then bisect to floating-point resolution."""
    if budget is None:
        return 1., 0
    if budget < PAGE_BYTES:
        raise ValueError(f"opening texture budget needs at least {PAGE_BYTES} bytes")
    trials = 0

    def fits(scale):
        nonlocal trials
        trials += 1
        sizes = [(hi - lo)[::-1] for pocket, pitch in zip(pockets, pitches, strict=True)
                 for lo, hi in picture_tiles(picture_size(pocket.loops[0], pitch * scale))]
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


def held_rim(pocket, boundary, scale):
    """Match the simplified wall's open edges to the rectangle in output ticks."""
    plane = pocket.hole.plane
    corners = pocket.outline @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
    centre = corners.mean(axis=0)
    slack = np.sqrt(plane.n.size) / (2 * scale)
    ids = boundary.query_ball_point(centre, np.linalg.norm(corners[0] - centre) + slack)
    points = boundary.data[ids]
    points = points[np.abs(plane.depth(points)) <= slack]
    lo, hi = pocket.outline[[0, 2]] @ pocket.axes.T
    uv = plane.uv(points) @ pocket.axes.T
    distance = np.maximum(lo - uv, uv - hi).max(axis=1)
    points = points[np.abs(distance) <= slack]
    # A corner can be over a freed neighbour with no surviving wall face.
    missing = (np.linalg.norm(corners[:, None] - points, axis=2) > slack).all(axis=1)
    return np.unique(np.rint(np.vstack((points, corners[missing])) * scale), axis=0) / scale


def rim_mesh(pocket, size=None, *, border=None, scale=None):
    """Coverage preview or tiled lid. The outer loop uses the wall's exact stored positions."""
    plane = pocket.hole.plane
    uv = pocket.loops[0] if border is None else pocket.outline
    wall = uv @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
    depth = pocket.card_depth
    if border is not None:
        depth = max(depth, plane.depth(border).max())
    points = wall - depth * plane.n
    basis = wall[[1, -1]] - wall[0]
    if border is None:
        if size is None:
            return points, RIM_UVS, RIM_TRIANGLES
        return [(points[0] + ((lo + RIM_UVS * (hi - lo)) / size) @ basis, RIM_UVS, RIM_TRIANGLES)
                for lo, hi in picture_tiles(size)]

    from scipy.spatial import Delaunay

    span = np.linalg.norm(basis, axis=1)
    local = np.clip((border - wall[0]) @ basis.T / span**2, 0., 1.)
    # Only the texture coordinates snap to an edge.
    local = np.where(np.abs(local - np.rint(local)) * span <= np.sqrt(plane.n.size) / (2 * scale),
                     np.rint(local), local)
    recessed = np.any(np.rint(points * scale) != np.rint(wall * scale))
    bounds = [(np.zeros(2), np.ones(2))] if size is None else [(a / size, b / size) for a, b in picture_tiles(size)]
    meshes = []
    for lo, hi in bounds:
        tile = lo + RIM_UVS * (hi - lo)
        base = points[0] + tile @ basis
        if not recessed:
            inside = ((local >= lo) & (local <= hi)).all(axis=1)
            coords, index = np.unique(np.vstack((local[inside], tile)), axis=0, return_index=True)
            positions = np.vstack((border[inside], base))[index]
            triangles = Delaunay(coords).simplices[:, ::-1]
        else:
            # Walk each outer edge once. At a tile seam the next strip starts at the same rim vertex.
            triangles = list(RIM_TRIANGLES)
            for i, a in enumerate(tile):
                j = (i + 1) % len(tile)
                b = tile[j]
                fixed = np.flatnonzero(a == b)[0]
                if a[fixed] not in (0., 1.):
                    continue
                edge = np.flatnonzero(local[:, fixed] == a[fixed])
                along = (local[edge] - a) @ (b - a) / np.dot(b - a, b - a)
                order = np.argsort(along)
                start, end = np.searchsorted(along[order], [0., 1.], side="right")
                run = edge[order[max(0, start - 1):end]] + len(tile)
                triangles.extend([u, i, v] for u, v in zip(run, run[1:]))
                triangles.append([run[-1], i, j])
            used, ids = np.unique(triangles, return_inverse=True)
            positions = np.vstack((base, border))[used]
            coords = np.vstack((tile, local))[used]
            triangles = ids.reshape(-1, 3)
        meshes.append((np.rint(positions * scale) / scale, np.clip((coords - lo) / (hi - lo), 0., 1.), triangles))
    return meshes[0] if size is None else meshes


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
    tiles = [(index, lo, hi) for index, image in enumerate(rgb) for lo, hi in picture_tiles(image.shape[1::-1])]
    owners = [index for index, _, _ in tiles]
    inside = [np.ones((hi - lo)[::-1], dtype=bool) for _, lo, hi in tiles]
    means = np.rint([image.mean(axis=(0, 1)) for image in rgb]).astype(int)
    light = np.maximum(texture_asset.display_luma(means), 1)
    ratios = [np.clip(np.rint(image * texture_asset.ONE / value), 0, texture_asset.BYTE_MAX).astype(np.uint8)
              for image, value in zip(rgb, light, strict=True)]
    # The shelf packer's size ordering keeps the page count fixed when equal-sized cards are grouped by colour.
    mean_lab = lab(np, np.asarray(means) / texture_asset.BYTE_MAX)
    order = sorted(range(len(tiles)), key=lambda i: tuple(mean_lab[owners[i]]))
    masks, packed = pack_pages([inside[index] for index in order])
    rects = [packed[index] for index in np.argsort(order)]
    # Pages linked by a split picture must quantize the same colour to the same value.
    groups = DisjointSet(range(len(masks)))
    first = {}
    patterns = [np.zeros((*mask.shape, texture_asset.TINT_RGB), dtype=np.uint8) for mask in masks]
    for (owner, (u, v), _), (page, x, y, w, h) in zip(tiles, rects, strict=True):
        groups.merge(page, first.setdefault(owner, page))
        # Sample across interior edges. Clamp only at the picture's outer boundary.
        image = ratios[owner]
        width, height = padded_side(w, PAGE_PADDING), padded_side(h, PAGE_PADDING)
        columns = np.clip(u + np.arange(width) - PAGE_PADDING, 0, image.shape[1] - 1)
        rows = np.clip(v + np.arange(height) - PAGE_PADDING, 0, image.shape[0] - 1)
        x, y = x - PAGE_PADDING, y - PAGE_PADDING
        patterns[page][y:y + height, x:x + width] = image[np.ix_(rows, columns)]
    palettes = {}
    for group in groups.subsets():
        samples = np.concatenate([patterns[i][masks[i]] for i in sorted(group)])
        palettes.update(dict.fromkeys(group, texture_asset.opaque_palette(samples)))
    textures = []
    for page, mask in enumerate(masks):
        cards = [i for i, rect in enumerate(rects) if rect[0] == page]
        texture = texture_asset.opaque_page(mask, patterns[page], CARD_MIP_LEVELS, used=palettes[page])
        textures.append(texture)
        indices, palette = np.asarray(texture.levels[0]), np.asarray(texture.palette)
        errors = []
        for i in cards:
            _, x, y, w, h = rects[i]
            owner, (u, v), _ = tiles[i]
            restored = np.minimum(palette[indices[y:y + h, x:x + w]] * light[owner] / texture_asset.ONE,
                                  texture_asset.BYTE_MAX)
            expected = lab(np, rgb[owner][v:v + h, u:u + w] / texture_asset.BYTE_MAX)
            quantized = lab(np, restored / texture_asset.BYTE_MAX)
            errors.extend(np.linalg.norm(expected - quantized, axis=-1).ravel())
        log(f"openings page {page}: mean dE76 {np.mean(errors) if errors else 0.:.3f} ({len(errors)} texels)")
    sizes = [len(card) for card, _, _ in meshes]
    uvs = [uv for _, uv, _ in meshes]
    vertex_uvs = np.concatenate([page_uvs(corners, rect) for corners, rect in zip(uvs, rects, strict=True)])
    pages = [rect[0] for rect in rects]
    labels = np.full(len(shape["tris"]), TEXTURED_MATERIAL)
    shape.update(materials=labels,
                 normals=np.repeat([pockets[i].hole.plane.n for i in owners], sizes, axis=0),
                 vertex_uvs=vertex_uvs, pages=textures, page_of_card=pages, vertex_pages=np.repeat(pages, sizes),
                 name=SHAPE_NAME, rule=dict(match=dict(material=SHAPE_NAME)), labels=labels)
    colours = np.repeat(means[owners], sizes, axis=0)
    return shape, both_sides(colours, colours)
