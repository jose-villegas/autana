"""Flat faces that are their object's picture, a sign's or a poster's, found by shape and look alone.

A face is one flat connected piece of an object, at least SHARE of its surface. It is the object's picture when the
object is a board around it (BOARD_DEPTH, OUTLINE) and it is flat to a drawn pixel at the nearest view, is opaque and
does not repeat its texture. It leaves the mesh as its own outline, a few triangles, and an upright tile of what it
shows (texture/picture_pages.py) or, without CONTRAST, in the one colour that covers most of it. An object no deeper
than a drawn pixel goes onto the picture whole. Every face of that size is reported with what kept it out.

A picture takes its whole board with it: the part the face is on, those that close around it and those within their
outline. Where a view sees the board's edge, each side stays on its own plane with the edge between them; otherwise
all of it goes onto one. A board without a print is taken last, where it keeps its shape and costs no triangles
(plain_pictures()). Several faces on one side of a board are one picture. A part that stands off that outline, a
bracket, stays geometry; its end on the board is carried to it and held there (End)."""
from typing import NamedTuple

import numpy as np

from r3d.geometry import corner_edges, face_normals, weld_map
from r3d.light import LIGHT_GAMMA
from r3d.objects.surface_distance import SurfaceDistance
from r3d.texture.picture_pages import ALIGN, LUMA, tile_sides

# Of its object's surface: one side of a box is 1/6, less when the box is rounded or trimmed. Smaller faces are not
# looked at.
SHARE = 1 / 8
# A picture hangs on a board: an object no deeper than this share of the face's short side.
BOARD_DEPTH = 1 / 2
# The least share of its object's outline, the convex one seen head-on: a pane is part of a window, not its picture.
OUTLINE = 1 / 8
# Display steps of 255, the spread of a picture's luminance away from its edge: with less, it is not worth texels.
CONTRAST = 20.0
# Neighbours whose normals turn less than this lie in one piece.
FLAT_COS = np.cos(np.radians(10.0))
# A texture drawn across more than one of itself is a pattern, not a picture; past one by half a texel's rounding.
REPEAT = 1.05
# Two pictures are one where their texture coordinates, and their sides' ratios, agree to this.
SAME_UV = 0.02
# The share of a picture its texture may cut out before its outline shows it.
CUT_OUT = 0.02
# Cells along an object's longer side where its board is looked for.
BOARD_CELLS = 256
# Grid cells a tile texel is sampled at, per side.
CELLS = 8
# The least outline tolerance in cells: a slanted edge steps by one.
STEP_CELLS = 1.5
# Drawn pixels an end carried to a board's plane stops short of it, so the two never share a depth.
END_GAP = 0.25
# A part that ends on a board is held whole up to this many triangles: thinned, an arm stops short of its wall. The
# street's bracket arms have 4 to 27.
ARM_TRIANGLES = 32
LOOP_POINTS = 128
# Triangles sharing an edge are paired this far along its list: a back or a side may lie between two of one piece.
EDGE_REACH = 3


class End(NamedTuple):
    """Where a part that stays geometry met a board that left the mesh."""
    rows: np.ndarray      # the source triangles held for it: its whole part, or those with a corner there
    vertices: np.ndarray  # those corners, into the source's points
    shift: np.ndarray     # (3,) what carries them onto the board


class Picture(NamedTuple):
    owner: int
    rows: np.ndarray     # source triangles it replaces
    material: int
    axes: np.ndarray     # (3, 3) rows: right, up, normal
    corner: np.ndarray   # (3,) the tile's top left, on the plane
    size: tuple          # (width, height), source units
    tile: np.ndarray     # (height, width, 3) linear; a single texel when it is plain
    points: np.ndarray   # (n, 3) the outline's corners
    faces: np.ndarray    # (t, 3) into points, counter-clockwise from the front
    uv: np.ndarray       # (3, 2) the texture at the tile's top left, top right and bottom left; NaN where it bends
    lift: float = 0.0    # from the plane out to the front it shows, where its light falls
    ends: tuple = ()     # the Ends on its board, listed with one of a board's pictures
    rim: tuple = ()      # its board's edge as plain Pictures, listed likewise

    @property
    def printed(self):
        return self.tile.size > 3

    def parts(self):
        """What is drawn of it: itself, then the edge."""
        return self, *self.rim

    def across(self):
        """Each outline point as its share of the tile's width and height, from the top left."""
        return (self.points - self.corner) @ self.axes[:2].T * [1, -1] / self.size


class _Rejected(Exception):
    pass


def flat_pieces(p, tri_v, tri_o):
    """(piece per triangle, normals, areas): triangles of one object joined over shared edges with like normals."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    normals, area = face_normals(p, tri_v)
    edges = np.sort(corner_edges(weld_map(p)[1][tri_v]), axis=1)
    owner = np.tile(np.arange(len(tri_v)), 3)
    keys = np.column_stack([edges, np.asarray(tri_o)[owner]])
    order = np.lexsort(keys.T)
    keys, owner = keys[order], owner[order]
    pairs = []
    for reach in range(1, EDGE_REACH + 1):
        same = np.flatnonzero((keys[reach:] == keys[:-reach]).all(axis=1))
        a, b = owner[same], owner[same + reach]
        like = np.einsum("ij,ij->i", normals[a], normals[b]) >= FLAT_COS
        pairs.append((a[like], b[like]))
    a, b = (np.concatenate(side) for side in zip(*pairs))
    graph = coo_matrix((np.ones(len(a), dtype=bool), (a, b)), shape=(len(tri_v),) * 2)
    return connected_components(graph, directed=False)[1], normals, area


def _check_board(whole, face, normal, area, record):
    """Refuses a flat `face` of `area` (corners, (t, 3, 3)) whose object `whole` is no board around it."""
    from scipy.spatial import ConvexHull

    axes = upright_axes(normal)
    seen = whole.reshape(-1, 3) @ axes.T
    depth = np.ptp(seen[:, 2]) / np.ptp(face.reshape(-1, 3) @ axes[:2].T, axis=0).min()
    outline = area / ConvexHull(seen[:, :2]).volume
    record.update(depth=round(float(depth), 3), of_outline=round(float(outline), 3))
    if depth > BOARD_DEPTH:
        raise _Rejected("no board")
    if outline < OUTLINE:
        raise _Rejected("a part")


def upright_axes(normal):
    """Rows right, up, normal: up as near the world's as the plane allows, and north on a level one."""
    normal = normal / np.linalg.norm(normal)
    world = np.array([0.0, 1.0, 0.0]) if abs(normal[1]) < np.cos(np.radians(1.0)) else np.array([0.0, 0.0, -1.0])
    right = np.cross(world, normal)
    right /= np.linalg.norm(right)
    return np.array([right, np.cross(normal, right), normal])


def _rasterised(cells, shape):
    """(triangle, barycentrics) of the frontmost of `cells`, (triangles, 3, 3) as column, row and depth towards the
    eye, at each cell centre of a (rows, columns) grid; -1 where none is."""
    owner, depth = np.full(shape, -1), np.full(shape, -np.inf)
    weights = np.zeros((*shape, 3))
    for number, corners in enumerate(cells):
        across = np.column_stack([corners[:, :2], np.ones(3)])
        if abs(np.linalg.det(across)) < 1e-9:
            continue
        low = np.maximum(np.floor(corners[:, 1::-1].min(axis=0)), 0).astype(int)
        high = np.minimum(np.ceil(corners[:, 1::-1].max(axis=0)), shape).astype(int)
        if (low >= high).any():
            continue
        y, x = np.mgrid[low[0]:high[0], low[1]:high[1]]
        weight = np.stack([x + 0.5, y + 0.5, np.ones(x.shape)], axis=-1) @ np.linalg.inv(across)
        near = weight @ corners[:, 2]
        inside = (weight >= -1e-9).all(axis=2) & (near > depth[y, x])
        at = y[inside], x[inside]
        owner[at], depth[at], weights[at] = number, near[inside], weight[inside]
    return owner, weights


def _seen(src, rows, owner, weights, cell_area):
    """(linear RGB, alpha) of each covered cell, sampled at the level its size asks for."""
    on = owner >= 0
    number, bary = owner[on], weights[on]
    rgb, alpha = np.zeros((len(number), 3)), np.ones(len(number))
    corners = src.p[src.tri_v[rows]]
    world = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
    for material in np.unique(src.tri_m[rows][number]):
        mine = src.tri_m[rows][number] == material
        kd = np.array(src.materials.get(src.names[material], {}).get("Kd", (1.0, 1.0, 1.0)))
        texture = src.textures[material]
        if texture is None:
            rgb[mine] = kd ** LIGHT_GAMMA
            continue
        uv = np.asarray(src.uv)[src.tri_t[rows[number[mine]]]]
        spans = _crossed(*uv.transpose(1, 2, 0)) * np.prod(texture.size)
        texels = np.abs(spans) / np.maximum(world[number[mine]], 1e-12) * cell_area
        shown = texture.sample(np.einsum("ij,ijk->ik", bary[mine], uv), 0.5 * np.log2(np.maximum(texels, 1.0)))
        rgb[mine], alpha[mine] = shown[:, :3] * kd, shown[:, 3]
    if src.colors is not None:
        rgb *= np.einsum("ij,ijk->ik", bary, src.colors[src.tri_v[rows[number]]])
    return rgb, alpha


def _boundary(mask):
    """The corners (column, row) around the one part of `mask`, with it on the left as rows run up the page."""
    padded = np.pad(mask, 1)
    inner = padded[1:-1, 1:-1]
    starts = {}
    # Rows run down, so a cell's four sides are walked to be counter-clockwise once they are turned up.
    for (dy, dx), first, last in (((1, 0), (0, 1), (1, 1)), ((0, 1), (1, 1), (1, 0)),
                                  ((-1, 0), (1, 0), (0, 0)), ((0, -1), (0, 0), (0, 1))):
        beside = padded[1 + dy:padded.shape[0] - 1 + dy, 1 + dx:padded.shape[1] - 1 + dx]
        for y, x in np.argwhere(inner & ~beside):
            starts.setdefault((x + first[0], y + first[1]), []).append((x + last[0], y + last[1]))
    at = begin = min(starts)
    loop, heading = [], None
    while True:
        ways = starts[at]
        if heading is not None and len(ways) > 1:
            # Two cells touch at this corner: turning towards the part keeps the walk on one of them.
            ways.sort(key=lambda way: -((way[1] - at[1]) * heading[0] - (way[0] - at[0]) * heading[1]))
        way = ways.pop()
        loop.append(at)
        heading = way[0] - at[0], way[1] - at[1]
        at = way
        if at == begin:
            return np.array(loop, dtype=float)


def _simplified(loop, tolerance):
    """The fewest corners of the closed `loop` with each side within `tolerance` of it, chosen among LOOP_POINTS even
    points and the corners Douglas and Peucker keep at a cell's step."""
    def off(first, last):
        a, b = loop[first], loop[last % len(loop)]
        between = loop[first + 1:last]
        along = b - a
        length = np.linalg.norm(along)
        if not len(between):
            return 0.0, first
        away = (np.abs((between[:, 0] - a[0]) * along[1] - (between[:, 1] - a[1]) * along[0]) / length if length
                else np.linalg.norm(between - a, axis=1))
        return away.max(), first + 1 + int(away.argmax())

    def kept(first, last):
        distance, middle = off(first, last)
        return [first] if distance <= STEP_CELLS else kept(first, middle) + kept(middle, last)

    # Both ends of the loop's longest chord from its corner are corners.
    begin = int(np.linalg.norm(loop - loop.mean(axis=0), axis=1).argmax())
    loop = np.roll(loop, -begin, axis=0)
    far = int(np.linalg.norm(loop - loop[0], axis=1).argmax())
    even = np.linspace(0, len(loop), LOOP_POINTS, endpoint=False).astype(int).tolist()
    corners = sorted({*kept(0, far), *kept(far, len(loop)), *even, len(loop)})
    # (sides, summed error, the corner before) of the best way to each corner.
    best = [(0, 0.0, None)]
    for k in range(1, len(corners)):
        ways = []
        for before in range(k - 1, -1, -1):
            distance = off(corners[before], corners[k])[0]
            if k - before == 1 or distance <= tolerance:
                ways.append((best[before][0] + 1, best[before][1] + distance, before))
            elif distance > 2 * tolerance:
                break
        best.append(min(ways))
    chosen, at = [], best[-1][2]
    while at is not None:
        chosen.append(corners[at])
        at = best[at][2]
    return loop[chosen[::-1]]


def _crossed(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def ear_clipped(points):
    """Triangles over the simple counter-clockwise polygon `points`, its fattest ear first."""
    left, faces = list(range(len(points))), []
    while len(left) > 3:
        best = None
        for k, tip in enumerate(left):
            before, after = left[k - 1], left[(k + 1) % len(left)]
            a, b, c = points[before], points[tip], points[after]
            area = _crossed(a, b, c)
            if area <= 0 or any(_crossed(a, b, q) >= 0 and _crossed(b, c, q) >= 0 and _crossed(c, a, q) >= 0
                                for q in (points[i] for i in left if i not in (before, tip, after))):
                continue
            longest = max(np.linalg.norm(b - a), np.linalg.norm(c - b), np.linalg.norm(a - c))
            if best is None or area / longest ** 2 > best[0]:
                best = area / longest ** 2, k, (before, tip, after)
        if best is None:
            raise _Rejected("outline crosses itself")
        faces.append(best[2])
        del left[best[1]]
    return np.array([*faces, tuple(left)])


def _outline(covered, corners, tolerance):
    """The outline of the cells `covered` as (column, row) points with rows up, and its triangles. `corners` are the
    source's own, taken where a traced one lies on it."""
    from scipy import ndimage

    height, width = covered.shape
    parts, count = ndimage.label(covered)
    sizes = np.bincount(parts.ravel())[1:]
    if (sizes > CELLS ** 2).sum() > 1:
        raise _Rejected("more than one part")
    covered = parts == 1 + int(sizes.argmax())
    outside, count = ndimage.label(np.pad(~covered, 1, constant_values=True))
    holes = np.bincount(outside.ravel())[1:]
    holes[outside[0, 0] - 1] = 0
    if (holes > CELLS ** 2).any():
        raise _Rejected("has a hole")
    covered = (outside != outside[0, 0])[1:-1, 1:-1]
    if ndimage.distance_transform_edt(~covered).max() <= tolerance:
        points = np.array([[0, 0], [width, 0], [width, height], [0, height]], dtype=float)
        return points, np.array([[0, 1, 2], [0, 2, 3]])
    loop = _boundary(covered)
    loop[:, 1] = height - loop[:, 1]
    points = _simplified(loop, tolerance)
    apart = np.linalg.norm(points[:, None] - corners[None], axis=2)
    points = np.where(apart.min(axis=1, keepdims=True) <= 2 * STEP_CELLS, corners[apart.argmin(axis=1)], points)
    points = points[(points != np.roll(points, 1, axis=0)).any(axis=1)]
    if len(points) < 3:
        raise _Rejected("no area")
    return points, ear_clipped(points)


def _contrast(tile, covered):
    """The luminance spread, in display steps, of the texels away from the edge."""
    from scipy import ndimage

    luma = 255 * np.maximum(tile, 0.0) ** (1 / LIGHT_GAMMA) @ LUMA
    inside = ndimage.binary_erosion(covered, iterations=max(1, min(covered.shape) // 10), border_value=0)
    return float(luma[inside].std()) if inside.any() else 0.0


def _tile_uv(src, piece, low, size, flat, material):
    """The texture coordinates `material` has at the tile's top left, top right and bottom left, NaN unless one
    affine map gives every corner of the flat `piece` its own."""
    own = src.tri_m[piece] == material
    if src.textures[material] is None:
        return np.full((3, 2), np.nan)
    at = (flat[own][..., :2].reshape(-1, 2) - low) / size
    at = np.column_stack([at[:, 0], 1 - at[:, 1], np.ones(len(at))])
    uv = np.asarray(src.uv)[src.tri_t[piece[own]]].reshape(-1, 2)
    turn = np.linalg.lstsq(at, uv, rcond=None)[0]
    if np.abs(at @ turn - uv).max() > SAME_UV:
        return np.full((3, 2), np.nan)
    return np.array([[0, 0, 1], [1, 0, 1], [0, 1, 1]]) @ turn


def _shared_tiles(pictures):
    """Each picture with the largest tile among those showing the same part of a texture at the same shape."""
    out, kept = list(pictures), []
    for i in sorted(range(len(pictures)), key=lambda i: (-pictures[i].tile.size, i)):
        own = pictures[i]
        same = next((big for big in kept if big.material == own.material
                     and np.allclose(np.divide(big.size, own.size), 1, atol=SAME_UV)
                     and np.allclose(big.uv, own.uv, rtol=0, atol=SAME_UV)), None)
        if same is None:
            kept.append(own)
        else:
            out[i] = own._replace(tile=same.tile)
    return out


def _board(src, whole, faces, axes):
    """(rows, edges) of the board the object `whole` is around its flat `faces` (one, or two back to back; rows each),
    in whole welded parts, so an arm is never cut. A face's edge is the part it is on and every part that closes
    around it, seen head-on along `axes`; `rows` adds the parts within that outline."""
    from scipy import ndimage

    corners = src.p[src.tri_v[whole]] @ axes.T
    low = corners[..., :2].min(axis=(0, 1))
    cell = np.ptp(corners[..., :2], axis=(0, 1)).max() / BOARD_CELLS
    grid = corners.copy()
    grid[..., :2] = (corners[..., :2] - low) / cell + 1
    shape = tuple(np.ceil(grid[..., 1::-1].max(axis=(0, 1))).astype(int) + 1)

    def filled(on):
        return ndimage.binary_fill_holes(_rasterised(grid[on], shape)[0] >= 0)

    part = _welded_parts(corners)
    parts = [part == k for k in np.unique(part)]
    outlines = [filled(on) for on in parts]
    at = tuple(np.clip(grid[..., axis].astype(int), 0, shape[1 - axis] - 1) for axis in (1, 0))
    within, edges = np.zeros(len(whole), dtype=bool), []
    for face in faces:
        own = np.isin(whole, face)
        shown = filled(own)
        edge = own | np.any([on for on, outline in zip(parts, outlines)
                             if (on & own).any() or (shown & ~outline).sum() <= CUT_OUT * shown.sum()], axis=0)
        inside = (ndimage.distance_transform_edt(~filled(edge)) <= STEP_CELLS)[at].all(axis=1)
        within |= edge | np.isin(part, np.setdiff1d(part, part[~inside]))
        edges.append(whole[edge])
    return whole[within], edges


def _welded_parts(corners):
    """The number of the part each triangle of `corners` (t, 3, 3) is on: those that share a corner share a part."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    weld = weld_map(corners.reshape(-1, 3))[1].reshape(-1, 3)
    graph = coo_matrix((np.ones(2 * len(weld), dtype=bool), (weld[:, :2].T.ravel(), weld[:, 1:].T.ravel())),
                       shape=(weld.max() + 1,) * 2)
    return connected_components(graph, directed=False)[1][weld[:, 0]]


def _ends(src, rest, rows, pictures, axes, low, high, gap):
    """The Ends of an object's triangles `rest` on its board, the triangles `rows` from `low` to `high` along `axes`
    now drawn as `pictures`. One moves as a whole: into every outline, and to `gap` short of what is drawn unless it
    already reaches it."""
    from scipy.spatial import cKDTree

    if not len(rest):
        return ()
    corners = src.p[src.tri_v[rest]] @ axes.T
    board = src.p[src.tri_v[rows]] @ axes.T
    start = board[..., :2].min(axis=(0, 1))
    cell = np.ptp(board[..., :2], axis=(0, 1)).max() / BOARD_CELLS
    shape = tuple(np.ceil((board[..., 1::-1].max(axis=(0, 1)) - start[::-1]) / cell).astype(int) + 3)
    grid = board.copy()
    grid[..., :2] = (board[..., :2] - start) / cell + 1
    ys, xs = np.nonzero(_rasterised(grid, shape)[0] >= 0)
    reach = STEP_CELLS * cell
    away, _ = cKDTree((np.column_stack([xs, ys]) - 0.5) * cell + start).query(corners[..., :2].reshape(-1, 2))
    over = away.reshape(-1, 3) <= reach
    level = (corners[..., 2] >= low - reach) & (corners[..., 2] <= high + reach)
    drawn = np.concatenate([part.points for picture in pictures for part in picture.parts()]) @ axes[2]
    # Corners of one end share a triangle.
    weld = weld_map(corners.reshape(-1, 3))[1].reshape(-1, 3)
    group = _joined(weld, over)
    part = _welded_parts(corners)
    small = np.bincount(part)[part] <= ARM_TRIANGLES
    out = []
    for k in np.unique(group[over & level]):
        across = corners[over & (group == k)][:, 2]
        mine = over & level & (group == k)
        points = corners[mine]
        shift = np.zeros(3)
        for picture in pictures:
            shift[:2] += _into_outline(points[:, :2] + shift[:2], picture.points[picture.faces] @ axes[:2].T)
        if across.max() < drawn.min():
            shift[2] = drawn.min() - gap - points[:, 2].max()
        elif across.min() > drawn.max():
            shift[2] = drawn.max() + gap - points[:, 2].min()
        arm = mine.any(axis=1)
        arm |= small & np.isin(part, part[arm])
        out.append(End(rest[arm], np.unique(src.tri_v[rest][mine]), shift @ axes))
    return tuple(out)


def _joined(weld, on):
    """The number of the group each marked corner of the triangles `weld` (t, 3) is in: two marked corners of one
    triangle share a group."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    a, b = np.concatenate([weld[on[:, i] & on[:, j]][:, [i, j]] for i, j in ((0, 1), (1, 2), (2, 0))]).T
    graph = coo_matrix((np.ones(len(a), dtype=bool), (a, b)), shape=(weld.max() + 1,) * 2)
    return connected_components(graph, directed=False)[1][weld]


def _into_outline(points, outline):
    """The least move of the (n, 2) `points` as a whole that takes the farthest of them into the (t, 3, 2) triangles
    `outline`."""
    start, along = outline, np.roll(outline, -1, axis=1) - outline
    to = points[:, None, None] - start
    side = along[..., 0] * to[..., 1] - along[..., 1] * to[..., 0]
    within = ((side >= 0).all(axis=2) | (side <= 0).all(axis=2)).any(axis=1)
    if within.all():
        return np.zeros(2)
    share = np.clip((to * along).sum(axis=3) / np.maximum((along ** 2).sum(axis=2), 1e-30), 0.0, 1.0)
    move = (share[..., None] * along - to).reshape(len(points), -1, 2)
    length = np.linalg.norm(move, axis=2)
    nearest = length.argmin(axis=1)
    far = np.where(within, 0.0, length[np.arange(len(points)), nearest]).argmax()
    return move[far, nearest[far]]


def carried(p, pictures):
    """The source's points `p` with every End on the boards of `pictures` moved onto them."""
    ends = [end for picture in pictures for end in picture.ends]
    p = np.array(p, dtype=np.float64) if ends else p
    for end in ends:
        p[end.vertices] += end.shift
    return p


def _rim(src, rows, front, depth, lift):
    """The edge of a board `depth` deep behind its Picture `front`: a plain Picture per side of the outline, in the
    look of the source's edge triangles `rows`. The outline may run up to `lift` inside them, where no light falls."""
    area = face_normals(src.p, src.tri_v[rows])[1]
    colours = _seen(src, rows, np.arange(len(rows)), np.full((len(rows), 3), 1 / 3), float(area.mean()))[0]
    order = np.argsort(colours, axis=0, kind="stable")
    reached = np.cumsum(area[order], axis=0)
    colour = np.take_along_axis(colours, order, axis=0)[(reached >= reached[-1] / 2).argmax(axis=0), np.arange(3)]
    material = int(np.bincount(src.tri_m[rows], weights=area).argmax())
    down, out = depth * front.axes[2], []
    for a, b in zip(front.points, np.roll(front.points, -1, axis=0)):
        out.append(Picture(front.owner, np.empty(0, dtype=int), material, upright_axes(np.cross(b - a, down)), a,
                           (float(np.linalg.norm(b - a)), depth), colour.reshape(1, 1, 3),
                           np.array([a, a - down, b - down, b]), np.array([[0, 1, 2], [0, 2, 3]]),
                           np.full((3, 2), np.nan), lift))
    return tuple(out)

def _flattened(src, whole, sides, normals, nearest, focal, tolerance, held, spent):
    """`sides`, one or two back to back as (Picture, pixel, record), as the Pictures of their whole board. Where a view
    sees its edge deeper than `tolerance` drawn pixels they stay on their own planes, the edge between them; otherwise
    they go half way through it, or on the front when no view sees a lone side's back. A back that is seen is a side of
    its own. Raises _Rejected to leave them as they are, as when plain ones lie past `tolerance` from what a view
    sees of the board, or take more triangles than `spent` of it."""
    axes = upright_axes(sides[0][0].axes[2])
    faces = [picture.rows for picture, _, _ in sides]
    rows, edges = _board(src, whole, faces, axes)
    if held is not None and held[rows].any():
        raise _Rejected("in a unit")
    depth = src.p[src.tri_v[rows]] @ axes[2]
    low, high = float(depth.min()), float(depth.max())
    shown = [(face, edge, pixel, dict(record)) for face, edge, (_, pixel, record) in zip(faces, edges, sides)]
    if len(sides) == 1:
        back = np.setdiff1d(rows[normals[rows] @ axes[2] <= -FLAT_COS], faces[0])
        least = nearest(src.p[src.tri_v[back]].mean(axis=1), normals[back]).min() if len(back) else np.inf
        if np.isfinite(least):
            shown.append((back, edges[0], least / focal, dict(sides[0][2], nearest=round(float(least), 1))))
    rim = rows[np.abs(normals[rows] @ axes[2]) < FLAT_COS]
    least = nearest(src.p[src.tri_v[rim]].mean(axis=1), normals[rim]).min() if len(rim) else np.inf
    solid = (high - low) * focal > tolerance * least
    planes = (high, low) if solid else ((low + high) / 2,) * 2 if len(shown) == 2 else (high, high)
    out = []
    for k, ((face, edge, pixel, record), normal, at, front) in enumerate(
            zip(shown, (axes[2], -axes[2]), (planes[0], -planes[1]), (high, -low))):
        picture = _picture(src, rows, face, normal, pixel, record, plane=at, edge=rows if solid else edge,
                           printed=sides[k][0].printed if k < len(sides) else None)
        out.append(picture._replace(lift=front - at))
    if solid:
        through = (high - low) * axes[2]
        out[1:] = [back._replace(points=out[0].points - through, faces=out[0].faces[:, ::-1]) for back in out[1:]]
        out[0] = out[0]._replace(rim=_rim(src, rim, out[0], high - low, shown[0][2]))
    count = [sum(len(part.faces) for part in picture.parts()) for picture in out]
    if spent is not None:
        corners = src.p[src.tri_v[rows]]
        seen = corners[np.isfinite(nearest(corners.mean(axis=1), normals[rows]))]
        drawn = [part.points[part.faces] for picture in out for part in picture.parts()]
        points = np.concatenate([seen, seen.mean(axis=1, keepdims=True)], axis=1)
        if SurfaceDistance(np.concatenate(drawn)).farthest(points) > tolerance * shown[0][2]:
            raise _Rejected("another shape")
        if sum(count) > spent(rows):
            raise _Rejected("more triangles")
    if len(out) == 2:
        # Each source triangle leaves with one of them.
        out = [out[0]._replace(rows=np.setdiff1d(rows, shown[1][0])), out[1]._replace(rows=shown[1][0])]
    ends = _ends(src, np.setdiff1d(whole, rows), rows, out, axes, low, high,
                 END_GAP * min(pixel for _, _, pixel, _ in shown))
    out[0] = out[0]._replace(ends=ends)
    kind = "solid board" if solid else "flat board"
    for k, ((_, _, _, record), flat) in enumerate(zip(shown, out)):
        record.update(status="picture", triangles=len(flat.rows), outline=count[k], thickness=round(high - low, 1),
                      reason=kind if k < len(sides) else f"back of a {kind}")
    return list(zip(out, (record for _, _, _, record in shown)))


def _boards(src, whole, sides):
    """[(sides, rows)] of one object: its `sides`, by number, whose boards share a triangle, and those boards."""
    if len(sides) == 1:
        return [([0], np.zeros(0, dtype=int))]
    boards = []
    for i, (picture, _, _) in enumerate(sides):
        own, rows = [i], _board(src, whole, [picture.rows], upright_axes(picture.axes[2]))[0]
        for board in [board for board in boards if np.isin(board[1], rows).any()]:
            boards.remove(board)
            own, rows = board[0] + own, np.union1d(board[1], rows)
        boards.append((sorted(own), rows))
    return sorted(boards, key=lambda board: board[0])


def _whole_boards(report, src, whole, sides, normals, *judged, spent=None):
    """The Pictures of one object's `sides`, each with its whole board, then of the backs they show, whose rows join the
    `report`. Sides that look the same way from one board leave as one. `judged` is _flattened()'s, as is `spent`, given
    for plain sides: one that _flattened() rejects is no picture, where a print stays one without its board."""
    out, backs = {}, []
    boards = _boards(src, whole, sides)
    taken = np.zeros(0, dtype=int)
    for k, (board, _) in enumerate(boards):
        way = np.array([sides[i][0].axes[2] @ sides[board[0]][0].axes[2] for i in board])
        looks = [[i for i, on in zip(board, mask) if on] for mask in (way >= FLAT_COS, way <= -FLAT_COS) if mask.any()]
        flat = [(sides[i][0], sides[i][2]) for i in board]
        if spent is None and len(sides[board[0]][0].rows) == len(whole):
            picture, _, record = sides[board[0]]
            record["thickness"] = round(float(np.ptp(src.p[src.tri_v[whole]] @ picture.axes[2])), 1)
        else:
            try:
                if sum(map(len, looks)) < len(board):
                    raise _Rejected("faces apart")
                merged = [(sides[look[0]][0]._replace(rows=np.concatenate([sides[i][0].rows for i in look])),
                           *sides[look[0]][1:]) for look in looks]
                shown = _flattened(src, whole, merged, normals, *judged, spent)
                rows = np.concatenate([picture.rows for picture, _ in shown])
                if np.isin(rows, np.concatenate([taken, *(other for _, other in boards[:k] + boards[k + 1:])])).any():
                    raise _Rejected("another board's")
                other = dict(status="picture", triangles=0, outline=0, reason="on another's board")
                flat = {i: (None, other) for i in board}
                flat.update((look[0], drawn) for look, drawn in zip(looks, shown))
                flat = [flat[i] for i in board]
                backs += shown[len(looks):]
                taken = np.union1d(taken, rows)
            except _Rejected as why:
                for i in board:
                    sides[i][2]["reason"] = f"no flat board: {why}" if spent is None else f"plain: {why}"
                flat = flat if spent is None else []
        out.update(zip(board, flat))
    for i, (_, record) in out.items():
        sides[i][2].update(record)
    report += [record for _, record in backs]
    return [picture for picture, _ in [*(out[i] for i in sorted(out)), *backs] if picture is not None]


def _picture(src, rows, piece, normal, pixel, record, *, plane=None, edge=None, printed=None):
    """The Picture the object's triangles `rows` show from the front of their flat `piece`, on its plane or, for a
    board, on the one at `plane` along `normal`, as far as its triangles `edge` reach. A texel is a drawn `pixel` long.
    Without a print, which `printed` says or else its contrast, it is plain, and has no outline but its board's."""
    from scipy import ndimage

    axes = upright_axes(normal)
    corners = src.p[src.tri_v[rows]] @ axes.T
    flat = src.p[src.tri_v[piece]] @ axes.T
    if plane is None and np.ptp(flat[..., 2]) > pixel:
        raise _Rejected("not flat")
    reach = corners if edge is None else src.p[src.tri_v[edge]] @ axes.T
    low, high = reach[..., :2].min(axis=(0, 1)), reach[..., :2].max(axis=(0, 1))
    size = high - low
    if max(size) < ALIGN * pixel:
        raise _Rejected("small")
    width, height = tile_sides(size, pixel)
    record.update(texels=f"{width}x{height}")
    cell = size / (np.array([width, height]) * CELLS)

    def on_tile(at):
        return np.stack([(at[..., 0] - low[0]) / cell[0], (high[1] - at[..., 1]) / cell[1], at[..., 2]], axis=-1)

    grid = on_tile(corners)
    owner, weights = _rasterised(grid, (height * CELLS, width * CELLS))
    covered = owner >= 0
    rgb, alpha = _seen(src, rows, owner, weights, cell.prod())
    if (alpha < 0.5).mean() > CUT_OUT:
        raise _Rejected("cut out")
    image = np.zeros((*covered.shape, 3))
    image[covered] = rgb
    # What the outline takes in beyond the source shows the nearest of it.
    image = image[tuple(ndimage.distance_transform_edt(~covered, return_distances=False, return_indices=True))]
    tile = image.reshape(height, CELLS, width, CELLS, 3).mean(axis=(1, 3))
    texels = covered.reshape(height, CELLS, width, CELLS).all(axis=(1, 3))
    contrast = _contrast(tile, texels)
    closed = printed is not False
    if printed is None:
        record.update(contrast=round(contrast, 1))
        printed = contrast >= CONTRAST
    materials, counts = np.unique(src.tri_m[piece], return_counts=True)
    material = int(materials[counts.argmax()])
    uv = _tile_uv(src, piece, low, size, flat, material)
    if not printed:
        tile, uv = np.median(rgb, axis=0).reshape(1, 1, 3), np.full((3, 2), np.nan)
        record.update(texels="")
    own = on_tile(reach)[..., :2].reshape(-1, 2) * [1, -1] + [0, height * CELLS]
    tolerance = max(STEP_CELLS, 0.5 * pixel / cell.max())
    if plane is None:
        points, faces = np.zeros((0, 2)), np.zeros((0, 3), dtype=int)
        if printed:
            points, faces = _outline(covered, own, tolerance)
        plane = float(np.average(flat[..., 2]))
    else:
        # A slit between a print and its frame shows the nearest of them, and is closed on the board's back too.
        ends = _rasterised(on_tile(reach), covered.shape)[0] >= 0
        points, faces = _outline(ndimage.binary_fill_holes(ends) if closed else ends, own, tolerance)
    placed = np.column_stack([points * cell + low, np.full(len(points), plane)]) @ axes
    return Picture(int(src.tri_o[rows[0]]), rows, material, axes, np.array([low[0], high[1], plane]) @ axes,
                   tuple(size), tile, placed, faces, uv)


def nearest_seen(query, views, face_lens):
    """find_pictures()'s `nearest` over the (eye, forward) `views`: a point counts where `query` sees it unhidden."""
    from r3d.cards.choose import traced_probes

    def nearest(points, normals):
        depth = np.full(len(points), np.inf)
        for ids, z, _, directions, _, _, _, _, seen in traced_probes(points, views, face_lens, query):
            shown = seen & (np.einsum("ij,ij->i", directions, normals[ids]) < 0)
            np.minimum.at(depth, ids[shown], z[shown])
        return depth
    return nearest


def plain_pictures(report, src, plain, nearest, focal, tolerance, held, walled, spent):
    """The Pictures of the boards `plain`, as find_pictures() leaves them, whose rows in its `report` are updated. They
    take nothing `held` (a mask), and of what a wall has, the mask `walled`, only a board's edge. Each takes no more
    triangles than `spent(rows)`, what the simplifier would leave of the ones it replaces."""
    normals = face_normals(src.p, src.tri_v)[0]
    found = []
    for whole, sides in plain:
        mine = held.copy()
        for picture, _, _ in sides:
            mine[picture.rows] |= walled[picture.rows]
        found += _whole_boards(report, src, whole, sides, normals, nearest, focal, tolerance, mine, spent=spent)
    return [picture._replace(ends=tuple(end for end in picture.ends if not (held | walled)[end.rows].any()))
            for picture in found]


def find_pictures(src, nearest, focal, tolerance, held=None):
    """(pictures, report, plain): the Pictures of `src` (mesh_source.load_source's), a row for every textured face of
    at least SHARE of its object, and for plain_pictures() the faces without a print, by object.
    `nearest(points, normals)` is the least depth a view sees each point's front at,
    infinite where none does, and `focal` the drawn pixels a unit of slope covers. A board's
    edge is seen from `tolerance` drawn pixels. A board with a triangle that is
    `held` (a mask) keeps its form."""
    if not len(src.tri_v):
        return [], [], []
    tri_o, tri_m = np.asarray(src.tri_o), np.asarray(src.tri_m)
    piece, normals, area = flat_pieces(src.p, src.tri_v, tri_o)
    of_object = np.bincount(tri_o, weights=area)
    piece_area = np.bincount(piece, weights=area)
    order = np.argsort(piece, kind="stable")
    first = np.searchsorted(piece[order], np.arange(len(piece_area)))
    holder = tri_o[order[first]]
    textured = np.array([texture is not None for texture in src.textures], dtype=bool)
    pictured = np.bincount(piece, weights=textured[tri_m]) > 0
    large = np.flatnonzero(pictured & (piece_area >= SHARE * of_object[holder]) & (piece_area > 0))
    by_object = np.argsort(tri_o, kind="stable")
    ends = np.searchsorted(tri_o[by_object], np.arange(len(of_object) + 1))

    members = [order[first[k]:first[k + 1] if k + 1 < len(first) else len(order)] for k in large]
    normal = np.array([area[rows] @ normals[rows] for rows in members]).reshape(-1, 3)
    normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-30)
    samples = [src.p[src.tri_v[rows]].mean(axis=1) for rows in members]
    count = [len(points) for points in samples]
    depth = (np.minimum.reduceat(nearest(np.concatenate(samples), np.repeat(normal, count, axis=0)),
                                 np.r_[0, np.cumsum(count)[:-1]]) if members else np.zeros(0))
    pictures, report, plain = [], [], []
    pieces_of = {}
    for index, k in enumerate(large):
        pieces_of.setdefault(int(holder[k]), []).append(index)
    for owner, own in sorted(pieces_of.items()):
        whole = by_object[ends[owner]:ends[owner + 1]]
        left = np.setdiff1d(whole, np.concatenate([members[i] for i in own]))
        sides, blank = [], []
        # The nearest first: it takes what is left of an object flat enough to go onto it.
        for i in sorted(own, key=lambda i: (depth[i], -piece_area[large[i]], i)):
            rows, pixel = members[i], depth[i] / focal
            record = dict(object=src.object_names[owner], material=src.names[tri_m[rows[area[rows].argmax()]]],
                          triangles=len(rows), share=round(float(piece_area[large[i]] / of_object[owner]), 3),
                          depth="", of_outline="", nearest=round(float(depth[i]), 1), texels="", contrast="", outline="",
                          thickness="", status="kept", reason="")
            report.append(record)
            try:
                if not np.isfinite(depth[i]):
                    raise _Rejected("unseen")
                _check_board(src.p[src.tri_v[whole]], src.p[src.tri_v[rows]], normal[i], piece_area[large[i]], record)
                for material in np.unique(tri_m[rows]):
                    if textured[material]:
                        uv = np.asarray(src.uv)[src.tri_t[rows[tri_m[rows] == material]]]
                        if (np.ptp(uv, axis=(0, 1)) > REPEAT).any():
                            raise _Rejected("repeats")
                taken = rows
                if len(left) and np.ptp(src.p[src.tri_v[whole]] @ normal[i]) <= pixel:
                    taken = np.union1d(rows, left)
                try:
                    picture = _picture(src, taken, rows, normal[i], pixel, record)
                except _Rejected:
                    if taken is rows:
                        raise
                    picture = None
                if taken is not rows and (picture is None or not picture.printed):
                    taken = rows
                    picture = _picture(src, taken, rows, normal[i], pixel, record)
            except _Rejected as why:
                record["reason"] = str(why)
                continue
            if not picture.printed:
                record["reason"] = "contrast"
                blank.append((picture, pixel, record))
                continue
            left = np.setdiff1d(left, taken)
            record.update(status="picture", reason="whole object" if len(taken) > len(rows) else "", triangles=len(taken),
                          outline=len(picture.faces))
            sides.append((picture, pixel, record))
        pictures += _whole_boards(report, src, whole, sides, normals, nearest, focal, tolerance, held)
        plain += [(whole, blank)] if blank else []
    return _shared_tiles(pictures), report, plain
