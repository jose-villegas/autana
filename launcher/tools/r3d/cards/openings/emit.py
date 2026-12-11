"""Pack lit opening furniture planes and the flat-colour rooms around them."""

import numpy as np

from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES, cut_batches
from r3d.cards.openings.capture import ROOM_CORNERS, tile_bounds, tile_slices
from r3d.cards.openings.pockets import Pocket
from r3d.geometry import face_normals
from r3d.lcol_asset import STORED_CHANNEL_MAX
from r3d.light import encode_srgb8
from r3d.lit_mesh import RGB_CHANNELS, both_sides
from r3d.objects.instances import Instance
from r3d.texture.texture_asset import quantize_cut
from r3d.texture.uv_transfer import NONE

# Output entry prefix for opening cards.
SHAPE_NAME = "opening"
# Baked colours and the cut texture carry the light; the mesh material label is unused.
TEXTURED_MATERIAL = 0



def room_bounds(pocket, points):
    """The source bounds of the parts assigned to the room."""
    plane = pocket.hole.plane
    local = np.column_stack((plane.uv(points), plane.depth(points)))
    return local.min(axis=0), local.max(axis=0)


def room_planes(pocket, bounds, colours):
    """The five inward room quads and one baked colour per quad."""
    plane = pocket.hole.plane
    lo, hi = bounds
    u, v, depth = (lo + ROOM_CORNERS * (hi - lo)).reshape(-1, lo.size).T
    positions = u[:, None] * plane.u + v[:, None] * plane.v + (plane.d0 - depth[:, None]) * plane.n
    return positions, np.repeat(encode_srgb8(colours), len(QUAD_CORNERS), axis=0)


def opening_shape(pockets: list[Pocket], captures, bounds, *, tonemap_white: float, name: str = SHAPE_NAME):
    """Emit each pocket's furniture and room planes together."""
    batches, rooms, palettes = [], [], []
    for pocket, (mask, linear, colours), room in zip(pockets, captures, bounds, strict=True):
        plane = pocket.hole.plane
        height, width = mask.shape
        mapped = linear / (1.0 + linear * tonemap_white)
        colours_for_tiles = None
        tiles = list(tile_slices(width, height))
        if len(tiles) > 1 and mask.any():
            palette, ids = quantize_cut(mapped[mask])
            colours_for_tiles = palette[:ids.max()]
        for tile in tiles:
            (lo_u, lo_v), (hi_u, hi_v) = tile_bounds(pocket, width, height, tile)
            # The wall axes face inward. Reverse u for the quad's outward winding.
            quad = dict(c=(plane.d0 - pocket.card_depth) * plane.n, a=-plane.u, b=plane.v, n=plane.n,
                        lo=np.array([-hi_u, lo_v]), hi=np.array([-lo_u, hi_v]))
            tile_mask, colours_at_tile = mask[tile], mapped[tile]
            if not tile_mask.any():
                tile_mask, colours_at_tile = tile_mask[:1, :1], colours_at_tile[:1, :1]
            batches.append(([tile_mask[:, ::-1]], [colours_at_tile[:, ::-1]], [quad]))
            palettes.append(colours_for_tiles)
        rooms.append(room_planes(pocket, room, colours / (1.0 + colours * tonemap_white)))
    placement = Instance(0, np.eye(3), np.zeros(3), False, 0.)
    shape = cut_batches(name, TEXTURED_MATERIAL, batches, placement, palettes=palettes)
    room_positions, room_rgb = map(np.concatenate, zip(*rooms, strict=True))
    start = len(shape["positions"])
    room_bases = start + np.arange(0, len(room_positions), len(QUAD_CORNERS))
    room_tris = (QUAD_TRIANGLES + room_bases[:, None, None]).reshape(-1, QUAD_TRIANGLES.shape[-1])
    room_normals, _ = face_normals(room_positions, room_tris[::len(QUAD_TRIANGLES)] - start)
    shape["positions"] = np.concatenate((shape["positions"], room_positions))
    shape["tris"] = np.concatenate((shape["tris"], room_tris))
    shape["normals"] = np.concatenate((shape["normals"], np.repeat(room_normals, len(QUAD_CORNERS), axis=0)))
    shape["vertex_uvs"] = np.concatenate((shape["vertex_uvs"], np.zeros((len(room_positions), QUAD_CORNERS.shape[1]))))
    shape["page_of_card"].extend([NONE] * len(room_bases))
    shape["materials"] = shape["labels"] = np.full(len(shape["tris"]), TEXTURED_MATERIAL)
    rgb = np.concatenate((np.full((start, RGB_CHANNELS), STORED_CHANNEL_MAX), room_rgb))
    return shape, both_sides(rgb, rgb)
