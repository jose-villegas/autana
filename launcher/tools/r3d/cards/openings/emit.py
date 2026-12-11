"""Pack lit opening furniture planes and the flat-colour rooms around them."""

import numpy as np

from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES, cut_batches
from r3d.cards.openings.pockets import Pocket
from r3d.geometry import face_normals
from r3d.lcol_asset import STORED_CHANNEL_MAX
from r3d.light import encode_srgb8
from r3d.lit_mesh import RGB_CHANNELS, both_sides
from r3d.objects.instances import Instance
from r3d.texture.uv_transfer import NONE

# Output entry prefix for opening cards.
SHAPE_NAME = "opening"
# Baked colours and the cut texture carry the light; the mesh material label is unused.
TEXTURED_MATERIAL = 0
ROOM_EDGE_TEXELS = 2
# Back, low and high u walls, floor, ceiling in the pocket's (u, v, depth) frame.
ROOM_CORNERS = np.array([
    [(0, 0, 1), (0, 1, 1), (1, 0, 1), (1, 1, 1)],
    [(0, 0, 0), (0, 1, 0), (0, 0, 1), (0, 1, 1)],
    [(1, 0, 0), (1, 0, 1), (1, 1, 0), (1, 1, 1)],
    [(0, 0, 0), (0, 0, 1), (1, 0, 0), (1, 0, 1)],
    [(0, 1, 0), (1, 1, 0), (0, 1, 1), (1, 1, 1)],
])


def room_planes(pocket, points, mask, mapped):
    """The five inward room quads and one baked colour per quad."""
    plane = pocket.hole.plane
    local = np.column_stack((plane.uv(points), plane.depth(points)))
    lo, hi = local.min(axis=0), local.max(axis=0)
    u, v, depth = (lo + ROOM_CORNERS * (hi - lo)).reshape(-1, lo.size).T
    positions = u[:, None] * plane.u + v[:, None] * plane.v + (plane.d0 - depth[:, None]) * plane.n
    edge = ROOM_EDGE_TEXELS
    regions = (np.s_[:, :edge], np.s_[:, -edge:], np.s_[:edge, :], np.s_[-edge:, :])
    rgb = encode_srgb8(mapped)
    fallback = rgb[mask].mean(axis=0) if mask.any() else np.zeros(RGB_CHANNELS)
    edges = [rgb[region][mask[region]] for region in regions]
    samples = [np.concatenate(edges), *edges]
    colours = [sample.mean(axis=0) if len(sample) else fallback for sample in samples]
    return positions, np.repeat(np.rint(colours), len(QUAD_CORNERS), axis=0)


def opening_shape(pockets: list[Pocket], captures: list[tuple[np.ndarray, np.ndarray]],
                  source_points: list[np.ndarray], *, tonemap_white: float, name: str = SHAPE_NAME):
    """Emit each pocket's furniture and room planes together."""
    batches, rooms = [], []
    for pocket, (mask, linear), points in zip(pockets, captures, source_points, strict=True):
        plane = pocket.hole.plane
        lo_u, lo_v, hi_u, hi_v = pocket.hole.box
        # The wall's raster axes face inward. Reverse its u axis for the quad's outward winding.
        quad = dict(c=(plane.d0 - pocket.card_depth) * plane.n, a=-plane.u, b=plane.v, n=plane.n,
                    lo=np.array([-hi_u, lo_v]), hi=np.array([-lo_u, hi_v]))
        # Match light.to_srgb8's tone map for the linear texture palette.
        mapped = linear / (1.0 + linear * tonemap_white)
        batches.append(([mask[:, ::-1]], [mapped[:, ::-1]], [quad]))
        rooms.append(room_planes(pocket, points, mask, mapped))
    placement = Instance(0, np.eye(3), np.zeros(3), False, 0.)
    shape = cut_batches(name, TEXTURED_MATERIAL, batches, placement)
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
