"""Octahedral impostors: a prototype seen from a grid of directions folded onto an octahedron, one masked quad a
view, and the view whose cell holds the direction toward the eye drawn alone (Brucks 2018, with no
blend between views). The hemi grid covers the directions above the prototype's centre, the full grid every one."""

from itertools import batched, chain, repeat

import numpy as np

from r3d.cards import IMPOSTOR_TEXELS, VIEWS_SIDE
from r3d.cards.bake import bake_card, lit_texels, prototype_samples, source_card
from r3d.cards.choose import plane_axes
from r3d.cards.emit import cut_batches
from r3d.cards.far_chain import FAR_VIEWS, FarLevel
from r3d.cards.pages import PAGE_SIDE
from r3d.objects.instances import place
from r3d.ray_query import chunks
from r3d.texture import texture_asset

UP_AXIS = 1
PLANE_AXES = (0, 2)
VIEWS_PER_BATCH = VIEWS_SIDE ** 2
# Bound the vertex-by-view and vertex-by-edge-eye scratch arrays.
VIEW_ERROR_VALUES = 1 << 20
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
    length = np.abs(d).sum(axis=-1, keepdims=True)
    d = np.divide(d, length, out=np.zeros_like(d), where=length != 0)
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
    eyes = sphere_samples(samples, hemi)
    cells = view_index(eyes, side, hemi)
    cosine = np.einsum('ij,ij->i', eyes, views[cells])
    sine = np.sqrt(np.maximum(0, 1 - cosine ** 2))
    edges = []
    for tangent in np.eye(3):
        stepped = eyes + EDGE_STEP * np.cross(eyes, tangent)
        stepped /= np.linalg.norm(stepped, axis=1, keepdims=True)
        across = view_index(stepped, side, hemi)
        edge = np.flatnonzero(across != cells)
        for a, b in {(int(cells[i]), int(across[i])) for i in edge}:
            seen = eyes[edge[(cells[edge] == a) & (across[edge] == b)]]
            edges.append((a, b, seen))
    deviation = pop = 0.0
    columns = max(len(views), max((len(seen) for _, _, seen in edges), default=0))
    for start, count in chunks(len(relative), max(1, VIEW_ERROR_VALUES // columns)):
        depth = relative[start:start + count] @ views.T
        deviation = max(deviation, float((np.abs(depth).max(axis=0)[cells] * sine).max()))
        for a, b, seen in edges:
            # At the edge the eye sees the difference of the two flattenings across its line of sight.
            moved = np.outer(depth[:, a], views[a]) - np.outer(depth[:, b], views[b])
            along = moved @ seen.T
            square = np.einsum('ij,ij->i', moved, moved)[:, None] - along ** 2
            pop = max(pop, float(np.sqrt(np.maximum(0, square)).max()))
    return deviation, pop


def strip_directions(side):
    """Elevation-bin centres facing copy-local +Z at azimuth zero."""
    elevations = (np.arange(side) + 0.5) * (np.pi / 2) / side
    return _directions(np.zeros(side), np.sin(elevations), np.cos(elevations))


def bake_views(src, carved, keep_alpha, seed, side, symmetric, radiance, tonemap_white, *, hemi, page_side):
    sampled = prototype_samples(src, carved, keep_alpha, seed)
    if sampled is None:
        return None
    first, material, bounds, _, query, _, _ = sampled
    local = place(bounds - first.position, first.linear.T, 0)
    centre = (local.min(axis=0) + local.max(axis=0)) / 2
    if symmetric:
        centre[list(PLANE_AXES)] = 0
    relative = local - centre
    radius = np.linalg.norm(relative, axis=1).max()
    texel_size = 2 * radius / IMPOSTOR_TEXELS
    directions = strip_directions(side) if symmetric else view_directions(side, hemi)

    def bake_direction(normal):
        right, up = plane_axes(normal)
        xy = relative @ np.stack((right, up)).T
        reach = np.abs(relative @ normal).max()
        card = source_card(first, centre, right, up, normal, xy.min(axis=0), xy.max(axis=0), reach, texel_size)
        result = bake_card(card, query, linear_albedo=True)
        if result is None:
            return None
        card, mask, albedo, _, points = result
        return mask, lit_texels(mask, albedo, points, card['n'], radiance, tonemap_white), card

    baked = map(bake_direction, directions)
    for index, fallback in enumerate(baked):
        if fallback is not None:
            break
    else:
        return None
    filled = chain(repeat(fallback, index + 1), (result or fallback for result in baked))
    batches = (tuple(zip(*batch, strict=True)) for batch in batched(filled, VIEWS_PER_BATCH))
    shape = cut_batches(src.names[material], material, batches, first, side=page_side)
    if symmetric:
        deviation = radius * np.sin(np.pi / (4 * side))
        pop = radius * np.sin(np.pi / (2 * side))
        picker = lambda direction: strip_row(direction, side)  # noqa: E731
    else:
        deviation, pop = view_errors(local, centre, side, hemi)
        picker = lambda direction: view_index(direction, side, hemi)  # noqa: E731
    return FarLevel(FAR_VIEWS, shape, 0.0, side, symmetric, deviation=deviation, view_of=picker), pop


def make_views(src, carved, keep_alpha, seed, side, symmetric, radiance, tonemap_white) -> FarLevel | None:
    result = bake_views(src, carved, keep_alpha, seed, side, symmetric, radiance, tonemap_white,
                        hemi=True, page_side=None if side <= VIEWS_SIDE else PAGE_SIDE)
    return None if result is None else result[0]


def make_view_impostor(src, carved, keep_alpha, seed, side, hemi):
    """An unlit grid with the bounds and packed byte count used by the comparison tools."""
    result = bake_views(src, carved, keep_alpha, seed, side, False, lambda points, normal: 1.0, 0.0,
                        hemi=hemi, page_side=PAGE_SIDE)
    if result is None:
        return None
    impostor, pop = result
    page_bytes = sum(len(texture_asset.pack_ltex(page)) for page in impostor.shape['pages'])
    return impostor, pop, page_bytes
