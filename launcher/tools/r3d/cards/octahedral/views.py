"""Octahedral impostors: a prototype seen from a grid of directions folded onto an octahedron, one masked quad a
view, and the view whose cell holds the direction toward the eye drawn alone (Brucks 2018, with no
blend between views). The hemi grid covers the directions above the prototype's centre, the full grid every one."""

import numpy as np

from r3d.cards import IMPOSTOR_TEXELS
from r3d.cards.bake import bake_card
from r3d.cards.choose import material_samples, plane_axes
from r3d.cards.emit import card_corners, masked_shape
from r3d.cards.impostor import Impostor
from r3d.geometry import compact
from r3d.light import AlphaTest
from r3d.objects.instances import place
from r3d.ray_query import RayQuery
from r3d.texture import texture_asset

UP_AXIS = 1
PLANE_AXES = (0, 2)
# Directions the view error is bounded over: dense enough that a cell of the finest grid holds hundreds.
ERROR_SAMPLES = 1 << 16
# A step across a cell edge, in direction units, small beside the finest cell.
EDGE_STEP = 1e-4


def _sign(values):
    return np.where(values >= 0, 1.0, -1.0)


def _directions(x, y, z):
    d = np.zeros((len(x), 3))
    d[:, PLANE_AXES[0]], d[:, UP_AXIS], d[:, PLANE_AXES[1]] = x, y, z
    return d / np.linalg.norm(d, axis=1, keepdims=True)


def encode(directions, hemi):
    """Directions to the unit square: the octahedron's upper faces fill the hemi square, the lower ones fold into
    the full square's corners."""
    d = np.atleast_2d(np.asarray(directions, dtype=float))
    d = d / np.abs(d).sum(axis=-1, keepdims=True)
    x, y, z = d[:, PLANE_AXES[0]], d[:, UP_AXIS], d[:, PLANE_AXES[1]]
    if hemi:
        u, v = x + z, x - z
    else:
        below = y < 0
        u = np.where(below, (1 - np.abs(z)) * _sign(x), x)
        v = np.where(below, (1 - np.abs(x)) * _sign(z), z)
    return np.column_stack([u, v]) * 0.5 + 0.5


def decode(uv, hemi):
    u, v = (np.atleast_2d(np.asarray(uv, dtype=float)) * 2 - 1).T
    if hemi:
        x, z = (u + v) / 2, (u - v) / 2
        return _directions(x, 1 - np.abs(x) - np.abs(z), z)
    y = 1 - np.abs(u) - np.abs(v)
    below = y < 0
    x = np.where(below, (1 - np.abs(v)) * _sign(u), u)
    z = np.where(below, (1 - np.abs(u)) * _sign(v), v)
    return _directions(x, y, z)


def view_directions(side, hemi):
    """The direction at each cell's centre, row by row."""
    cells = (np.arange(side) + 0.5) / side
    u, v = np.meshgrid(cells, cells)
    return decode(np.column_stack([u.ravel(), v.ravel()]), hemi)


def view_index(directions, side, hemi):
    """The cell each direction falls in; a hemi grid draws its horizon views for directions below it."""
    single = np.ndim(directions) == 1
    d = np.atleast_2d(np.asarray(directions, dtype=float)).copy()
    if hemi:
        d[:, UP_AXIS] = np.maximum(d[:, UP_AXIS], 0)
    cell = np.minimum((encode(d, hemi) * side).astype(int), side - 1)
    index = cell[:, 1] * side + cell[:, 0]
    return int(index[0]) if single else index


def strip_row(directions, views):
    """Select a uniform elevation bin from horizon to zenith."""
    single = np.ndim(directions) == 1
    d = np.atleast_2d(np.asarray(directions, dtype=float))
    horizontal = np.hypot(d[:, PLANE_AXES[0]], d[:, PLANE_AXES[1]])
    elevation = np.arctan2(np.maximum(d[:, UP_AXIS], 0), horizontal)
    rows = np.minimum((elevation * views / (np.pi / 2)).astype(int), views - 1)
    return int(rows[0]) if single else rows


def sphere_samples(count, hemi):
    """Evenly spread unit directions (a Fibonacci sphere), the upper half alone for a hemi grid."""
    k = np.arange(count) + 0.5
    y = 1 - k / count if hemi else 1 - 2 * k / count
    ring = np.sqrt(np.maximum(0, 1 - y ** 2))
    turn = np.pi * (3 - np.sqrt(5)) * k
    return _directions(ring * np.cos(turn), y, ring * np.sin(turn))


def view_errors(vertices, centre, side, hemi, samples=ERROR_SAMPLES):
    """(deviation, pop) in model units. A view draws each vertex where its own direction flattens it onto the quad
    through `centre`; seen from another direction that point is off the vertex by its depth times the sine between
    the two. The deviation is the largest such offset from any direction to the view its cell draws, the pop the
    largest jump between the two views either side of a cell edge."""
    views = view_directions(side, hemi)
    relative = np.asarray(vertices, dtype=float) - centre
    depth = relative @ views.T
    eyes = sphere_samples(samples, hemi)
    cells = view_index(eyes, side, hemi)
    cosine = np.einsum('ij,ij->i', eyes, views[cells])
    deviation = float((np.abs(depth).max(axis=0)[cells] * np.sqrt(np.maximum(0, 1 - cosine ** 2))).max())
    pop = 0.0
    for tangent in np.eye(3):
        stepped = eyes + EDGE_STEP * np.cross(eyes, tangent)
        stepped /= np.linalg.norm(stepped, axis=1, keepdims=True)
        across = view_index(stepped, side, hemi)
        edge = np.flatnonzero(across != cells)
        for a, b in {(int(cells[i]), int(across[i])) for i in edge}:
            # A vertex's drawn point moves by the difference of its two flattenings; the eye sees the part across
            # its line of sight.
            seen = eyes[edge[(cells[edge] == a) & (across[edge] == b)]]
            moved = np.outer(depth[:, a], views[a]) - np.outer(depth[:, b], views[b])
            along = moved @ seen.T
            square = np.einsum('ij,ij->i', moved, moved)[:, None] - along ** 2
            pop = max(pop, float(np.sqrt(np.maximum(0, square)).max()))
    return deviation, pop


def make_view_impostor(src, carved, keep_alpha, seed, side, hemi):
    """(impostor, pop, page_bytes): the prototype's first copy baked from each grid direction (the grid in the
    copy's own frame), its deviation and pop bounds, and the bytes of all views' masks packed into pages. None when
    nothing is opaque. A view that sees no texel, the prototype edge-on, borrows the first view's quad."""
    first, _ = carved['copies'][0]
    ids = np.flatnonzero(src.tri_o == int(first.object_name))
    sub, _, (_, _, _, opaque, hits) = material_samples(src, ids, keep_alpha, seed)
    if not opaque.any():
        return None
    material = int(np.bincount(sub.tri_m[hits[opaque]]).argmax())
    bounds, triangles = compact(sub.p, sub.tri_v)
    centre = (bounds.min(axis=0) + bounds.max(axis=0)) / 2
    texel_size = 2 * float(np.linalg.norm(bounds - centre, axis=1).max()) / IMPOSTOR_TEXELS
    query = RayQuery(bounds, triangles, hit_filter=AlphaTest(sub, keep_alpha))
    name = src.names[material]
    kd = src.materials.get(name, {}).get('Kd', (1.0, 1.0, 1.0))
    shapes, quads, colours, masks, cards = [], [], [], [], []
    for direction in view_directions(side, hemi):
        normal = first.linear @ direction
        normal /= np.linalg.norm(normal)
        a, b = plane_axes(normal)
        xy = np.column_stack([(bounds - centre) @ a, (bounds - centre) @ b])
        reach = float(np.abs((bounds - centre) @ normal).max())
        card = dict(c=centre, a=a, b=b, n=normal, lo=xy.min(axis=0), hi=xy.max(axis=0), depth=(-reach, reach),
                    texel_size=texel_size)
        baked = bake_card(card, query)
        if baked is None:
            shapes.append(None)
            continue
        card, mask, albedo, coverage, _ = baked
        quad, rgb = card_corners(card, mask, albedo, coverage, kd, src.textures[material])
        shape = masked_shape(name, material, [quad], [rgb], [mask], [card], side=None)
        shape['positions'] = place(shape['positions'] - first.position, first.linear.T, 0.0)
        shapes.append(shape)
        quads.append(quad)
        colours.append(rgb)
        masks.append(mask)
        cards.append(card)
    if not cards:
        return None
    shapes = [next(s for s in shapes if s is not None) if shape is None else shape for shape in shapes]
    # Fixed pages hold every grid; a dense grid fills several.
    packed = masked_shape(name, material, quads, colours, masks, cards)
    page_bytes = sum(len(texture_asset.pack_ltex(page)) for page in packed['pages'])
    local = place(bounds - first.position, first.linear.T, 0.0)
    local_centre = place((centre - first.position)[None], first.linear.T, 0.0)[0]
    deviation, pop = view_errors(local, local_centre, side, hemi)
    impostor = Impostor(shapes[0], 0.0, 0.0, 0.0, 0.0, deviation, views=tuple(shapes),
                        view_of=lambda direction: view_index(direction, side, hemi))
    return impostor, pop, page_bytes
