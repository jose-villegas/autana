"""Whole flat walls that leave the mesh as pictures, found by shape alone.

A wall is a connected upright stretch of triangles in one plane, whatever objects they belong to. Everything its outline
closes around goes with it: panes, blinds and frames, each welded part whole or not at all, so what sticks out of the
wall stays geometry. It becomes its own outline, cut into tiles (source/pictures.py's Picture) that hold the wall as it
is lit, `texel` source units a texel. Every length here counts in texels."""
import itertools
from typing import NamedTuple

import numpy as np

from r3d.geometry import face_normals, weld_map
from r3d.light import LIGHT_GAMMA, AlphaTest, encode_srgb8, light, sky_directions, to_srgb8
from r3d.mesh_source import with_triangles
from r3d.obj import alpha_tested
from r3d.ray_query import RayQuery
from r3d.source.pictures import Picture, _seen, upright_axes
from r3d.texture.picture_pages import PAGE_SIDE, tile_sides
from r3d.texture.texture_asset import BYTE_MAX

# A texel of a cut-out printed on the wall, lettering, in the wall's.
PRINT = 0.28125
# Off its plane a wall's own triangles lie at most this far: a surface set back farther is another wall.
FLAT = 0.5625
# As far in what is left, panels and pillars too small to be walls alone. Also the cell a wall's stretches are joined
# in, and how far past its outline a part it takes may reach.
LAYER = 1.125
# The rays of its picture start this far in front, and a part it takes lies behind that: what it prints, it takes.
REACH = LAYER + 0.5625
# How near counts as meeting.
MEET = 0.3
# The deepest a part it takes lies behind it, a blind or a pane in its reveal.
BEHIND = 6.75
# How far apart the rays are that find what shows behind it.
LOOK = 0.75
# How far a wall runs on behind a nearer one, in their distance: a look this steep meets no gap between the two.
TUCK = 2.0
# A gap whose sight line runs farther than this is a passage and stays open.
DEEP = 72.0
STEEP = 0.1  # the most a wall's normal leans
FLAT_ANGLE = np.radians(8.0)
CLOSE = 3    # cells closed between a wall's stretches: a string course or a downpipe's shadow
NEAR = 8     # cells a side of the blocks that part far stretches: more than two closings reach
SEED_AREA = 7.875
LEAST_AREA = 632.8125
# The widest joint an outline closes, half of it, and how far it may then lie off its triangles.
JOINT = 0.5625
SLACK = 0.15
LEAST_TRIANGLES = 200
# A stretch that is mostly gaps is a row of frames.
SOLID = 0.5
CLOSED = 0.95
# Seen from behind by more than this share, it stands free: a barrier or a screen.
BACK = 0.25
FRONT = 0.02
PROBES = 200
# As many points find how near a wall is seen.
NEAREST = 1500
# A viewpoint that sees more backs than this stands inside a hollow building.
HOLLOW = 0.05
WAYS = 64
SAMPLES = 4  # rays a texel, per side
# A point of the wall is covered when what stands within COVER of it leaves no more than OPEN of its light a way out.
COVER = 18.0
OPEN = 0.1


class Wall(NamedTuple):
    rows: np.ndarray  # source triangles it replaces
    axes: np.ndarray  # (3, 3) rows: right, up, normal
    plane: float      # along the normal
    shape: object     # its outline in the plane, a shapely polygon or several
    prints: tuple = ()  # the boxes around the cut-outs it shows finer
    stays: np.ndarray = np.empty(0, dtype=int)  # triangles in front of any wall that no picture prints
    doors: tuple = ()  # the boxes around the gaps closed at its foot, which have tiles of their own

    def placed(self, points, off=0.0):
        return np.column_stack([points, np.full(len(points), self.plane + off)]) @ self.axes


def open_views(src, views, double_sided=()):
    """The poses `views` that do not stand inside a hollow building, where walls show their backs."""
    eyes, of = np.unique(np.array([view[:3] for view in views], dtype=float), axis=0, return_inverse=True)
    ways = np.random.default_rng(0).normal(size=(WAYS, 3))
    ways = np.tile(ways / np.linalg.norm(ways, axis=1, keepdims=True), (len(eyes), 1))
    hit, _, face = RayQuery(src.p, src.tri_v).first_hits(np.repeat(eyes, WAYS, axis=0), ways)
    face = np.where(hit, face, 0)
    one_sided = ~alpha_tested(src.textures) & [name not in double_sided for name in src.names]
    back = hit & one_sided[src.tri_m[face]] & (np.einsum("ij,ij->i", face_normals(src.p, src.tri_v)[0][face], ways) > 0)
    share = back.reshape(-1, WAYS).sum(axis=1) / np.maximum(hit.reshape(-1, WAYS).sum(axis=1), 1)
    return [view for view, eye in zip(views, of.ravel()) if share[eye] <= HOLLOW]


def _edge_parts(corners):
    """The number of the part each triangle of `corners` (t, 3, 3) is on. Only a shared edge joins two: a cut leaves
    blocks that touch their wall at a corner."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    weld = weld_map(corners.reshape(-1, 3))[1].reshape(-1, 3)
    ends = np.sort(np.stack([weld, np.roll(weld, -1, axis=1)], axis=2).reshape(-1, 2), axis=1)
    edge = np.unique(ends, axis=0, return_inverse=True)[1].ravel() + len(weld)
    graph = coo_matrix((np.ones(len(edge), dtype=bool), (np.repeat(np.arange(len(weld)), 3), edge)),
                       shape=(edge.max() + 1,) * 2)
    return connected_components(graph, directed=False)[1][:len(weld)]


def polygons(shape):
    return [part for part in getattr(shape, "geoms", [shape]) if part.geom_type == "Polygon" and part.area > 0]


class Turned:
    """The triangles `rows` in the order their normals turn around the vertical: one side's are a slice."""

    def __init__(self, rows, normals, centre):
        turn = np.arctan2(normals[rows, 0], normals[rows, 2])
        order = np.argsort(turn, kind="stable")
        self.turn = np.concatenate([turn[order] + turns for turns in (-2 * np.pi, 0, 2 * np.pi)])
        self.rows = np.tile(rows[order], 3)
        self.normals, self.centre = normals[self.rows], centre[self.rows]

    def near(self, free, normal, plane, distance):
        """The `free` rows that face along the level `normal` within `distance` of `plane`, ascending."""
        turn = np.arctan2(normal[0], normal[2])
        side = slice(*np.searchsorted(self.turn, [turn - 1.01 * FLAT_ANGLE, turn + 1.01 * FLAT_ANGLE]))
        rows = self.rows[side]
        return np.sort(rows[free[rows] & (self.normals[side] @ normal > np.cos(FLAT_ANGLE))
                            & (np.abs(self.centre[side] @ normal - plane) < distance)])


def _near_seed(cells, seed):
    """The mask of the (t, 3, 2) triangles `cells` that blocks of NEAR cells may join to the cell `seed`: any other lies
    too far from them for closed cells to meet."""
    from scipy import ndimage

    low, high = (np.floor(edge(axis=1) / NEAR).astype(int) for edge in (cells.min, cells.max))
    low, high = np.vstack([low, seed // NEAR]), np.vstack([high, seed // NEAR])
    # Each box adds one at its low corner and takes it off past its others, so the sums count the boxes on a block.
    blocks = np.zeros(high.max(axis=0) + 2, dtype=int)
    for x, y, one in ((low, low, 1), (low, high + 1, -1), (high + 1, low, -1), (high + 1, high + 1, 1)):
        np.add.at(blocks, (x[:, 0], y[:, 1]), one)
    joined = ndimage.label(blocks.cumsum(axis=0).cumsum(axis=1) > 0, structure=np.ones((3, 3)))[0]
    own = joined[low[:, 0], low[:, 1]]
    return own[:-1] == own[-1]


def _stretch(corners, turned, area, free, seed, normals, cell, flatness):
    """(rows, axes, plane) of the connected stretch of near-coplanar triangles around `seed`."""
    from PIL import Image, ImageDraw
    from scipy import ndimage

    normal, plane = normals[seed], corners[seed].mean(axis=0) @ normals[seed]
    for _ in range(3):
        axes = upright_axes(normal * [1, 0, 1])
        near = turned.near(free, axes[2], plane, 2 * flatness)
        rows = near[(np.abs(corners[near] @ axes[2] - plane) <= flatness).all(axis=1)]
        if not len(rows):
            return None
        flat = corners[rows] @ axes[:2].T
        low = flat.min(axis=(0, 1)) - 2 * CLOSE * cell
        size = np.ceil(np.ptp(flat, axis=(0, 1)) / cell).astype(int) + 4 * CLOSE + 1
        middle = corners[np.r_[seed, rows]].mean(axis=1)
        own = np.clip(((middle @ axes[:2].T - low) / cell).astype(int), 0, size - 1)
        cells = (flat - low) / cell
        near = _near_seed(cells, own[0])
        if not near.any():
            return None
        rows, cells, own = rows[near], cells[near], own[np.r_[True, near]]
        # Whole cells off, so every triangle covers the cells it would in an image of them all.
        corner = np.minimum(np.floor(cells.min(axis=(0, 1))).astype(int) - 2 * CLOSE, own[0])
        size = np.maximum(np.ceil(cells.max(axis=(0, 1))).astype(int) + 2 * CLOSE, own[0]) + 1 - corner
        image = Image.new("1", tuple(size.tolist()))
        draw = ImageDraw.Draw(image)
        for triangle in cells - corner:
            draw.polygon([tuple(q) for q in triangle.tolist()], fill=1)
        parts = ndimage.label(ndimage.binary_closing(np.asarray(image), iterations=CLOSE))[0]
        own = own - corner
        own = parts[own[:, 1], own[:, 0]]
        rows = rows[own[1:] == own[0]] if own[0] else rows[:0]
        if not len(rows):
            return None
        # The median: frames set back in the wall do not move it off its own surface.
        depth = corners[rows].mean(axis=1) @ axes[2]
        order = np.argsort(depth)
        half = np.searchsorted(np.cumsum(area[rows][order]), area[rows].sum() / 2)
        normal, plane = area[rows] @ normals[rows], depth[order[half]]
    return rows, axes, float(plane)


def _outline(flat, texel):
    """The silhouette of the (t, 3, 2) triangles `flat`, their seams closed, as whole polygons with their gaps."""
    import shapely

    shape = _joined(shapely.union_all(shapely.make_valid(shapely.polygons(flat))), texel).simplify(SLACK * texel)
    return [part for part in polygons(shape) if part.area > 4 * SEED_AREA * texel ** 2]


def _joined(shape, texel):
    """`shape` with its joints closed."""
    return shape.buffer(JOINT * texel, join_style="mitre").buffer(-JOINT * texel, join_style="mitre")


def _foot_gaps(whole, texel):
    """The gaps of the outline `whole` that open at its foot alone: it closes them above and on both sides."""
    import shapely
    from scipy import ndimage

    cell = LOOK * texel
    low, high = np.reshape(whole.bounds, (2, 2))
    xs, ys = (np.arange(a - 1.5 * cell, b + 2 * cell, cell) for a, b in zip(low, high))
    solid = shapely.contains_xy(whole, *np.meshgrid(xs, ys))
    closed = [np.flip(np.maximum.accumulate(np.flip(solid, flip), axis=axis), flip)
              for axis, flip in ((1, ()), (1, (1,)), (0, (0,)))]
    outside = ndimage.label(~solid)[0]
    parts, count = ndimage.label(~solid & (outside == outside[0, 0]) & np.logical_and.reduce(closed))
    gaps = []
    for part in range(1, count + 1):
        down, across = np.nonzero(parts == part)
        cells = shapely.box(xs[across] - cell / 2, ys[down] - cell / 2, xs[across] + cell / 2, ys[down] + cell / 2)
        # A cell's middle is out of the outline when up to half of it is in: the gap runs to the outline's own edge.
        foot = shapely.box(low[0], ys[down.min()] - cell / 2, *high)
        gap = shapely.make_valid(shapely.union_all(cells).buffer(cell, join_style="mitre")).intersection(foot)
        gaps.append(max(polygons(gap), key=lambda part: part.area, default=shapely.Polygon()))
    return gaps


def _inside(shape, count, rng):
    """At most `count` random points of the polygon `shape`."""
    import shapely

    low, high = np.reshape(shape.bounds, (2, 2))
    points = rng.uniform(low, high, (int(count * (high - low).prod() / shape.area) + 1, 2))
    return points[shapely.contains_xy(shape, *points.T)][:count]


def _with_parts(src, corners, wall, solid, used, query, texel):
    """`wall` with the parts its outline closes around: every corner of one is inside the outline and none past REACH
    or deeper than BEHIND, which may be the front across the house. One behind it goes when a ray of the picture meets
    it: another may hang on the other side of a thin wall. The outline grows over what it takes."""
    import shapely

    (rows, axes, plane, shape), layer = wall[:4], LAYER * texel
    low, high = np.reshape(shape.bounds, (2, 2))
    spots = np.stack(np.meshgrid(*(np.arange(a, b, LOOK * texel) for a, b in zip(low, high))), axis=-1)
    spots = wall.placed(spots.reshape(-1, 2), REACH * texel)
    hit, _, face = query.first_hits(spots, np.broadcast_to(-axes[2], spots.shape))
    shown = np.isin(np.arange(len(corners)), face[hit])
    low, high = low - layer, high + layer
    near = np.setdiff1d(np.flatnonzero(solid & ~used & (np.abs(corners[:, 0] @ axes[2] - plane) < DEEP * texel)
                                       & (corners[:, 0] @ axes[:2].T > low).all(axis=1)
                                       & (corners[:, 0] @ axes[:2].T < high).all(axis=1)), rows)
    if not len(near):
        return wall
    near = np.flatnonzero(np.isin(src.tri_o, src.tri_o[near]) & solid)
    near = np.setdiff1d(near, rows)
    at = corners[near] @ axes.T
    fits = shapely.contains_xy(shape.buffer(layer), at[..., 0], at[..., 1]).all(axis=1)
    fits &= (at[..., 2] < plane + REACH * texel).all(axis=1) & (at[..., 2] >= plane - BEHIND * texel).all(axis=1)
    part = _edge_parts(corners[near])
    part = np.unique(np.column_stack([src.tri_o[near], part]), axis=0, return_inverse=True)[1].ravel()
    behind = np.bincount(part, (at[..., 2] < plane - layer).any(axis=1)) > 0
    behind &= np.bincount(part, shown[near]) == 0
    fits = ~(behind | (np.bincount(part, ~fits) > 0))[part]
    # A ledge at the outline's edge, a pane that spans an opening there.
    flat = shapely.polygons(at[fits & ~used[near]][..., :2])
    over = flat[(shapely.area(flat) > 0) & ~shapely.covers(shape, flat)]
    if len(over):
        shape = _joined(shapely.union_all([shape, *over]), texel).simplify(SLACK * texel)
    near = near[fits]
    return wall._replace(rows=np.union1d(rows, near[~used[near]]), shape=shape)


def _with_doorways(src, corners, found, solid, used, query, rng, texel):
    """The walls of `found`, each a (Wall, its first outline), with the gaps at their foot that are closed
    within the wall's own depth, a door's, and what lies in them. A gap that is most of its wall is no opening: a frame
    leaves the front inside it to that front's own wall. So does a gap another wall runs on behind; one that lies in the
    gap whole, a door's leaves, goes with it. The wall nearest to a door takes it."""
    import shapely

    layer, asked, walls = LAYER * texel, [], [wall for wall, _ in found]
    for number, (wall, whole) in enumerate(found):
        for gap in _foot_gaps(whole, texel):
            gap = gap.difference(wall.shape)
            if gap.area < 4 * SEED_AREA * texel ** 2 or wall.shape.area < SOLID * (wall.shape.area + gap.area):
                continue
            points = wall.placed(_inside(gap, PROBES, rng), REACH * texel)
            hit, far, face = query.first_hits(points, np.broadcast_to(-wall.axes[2], points.shape))
            depth = np.where(hit, far - REACH * texel, np.inf)
            if (depth <= BEHIND * texel).mean() >= CLOSED:
                asked.append((float(np.median(np.abs(depth))), number, gap, face[hit]))
    for _, number, gap, met in sorted(asked, key=lambda door: door[:2]):
        wall = walls[number]
        if wall is None:
            continue
        for other, front in enumerate(walls):
            if other == number or front is None or front.axes[2] @ wall.axes[2] <= np.cos(FLAT_ANGLE):
                continue
            if not np.isin(met, front.rows).any():
                continue
            cover = shapely.transform(front.shape, lambda points, front=front: front.placed(points) @ wall.axes[:2].T)
            if gap.buffer(layer, join_style="mitre").covers(cover):
                used[front.rows] = False
                walls[other] = None
            else:
                gap = gap.difference(cover)
        gap = shapely.union_all([part for part in polygons(gap) if part.area >= 4 * SEED_AREA * texel ** 2])
        if gap.is_empty:
            continue
        shape = _joined(wall.shape.union(gap), texel).simplify(SLACK * texel)
        wall = wall._replace(shape=shape, doors=(*wall.doors, shapely.box(*gap.bounds)))
        walls[number] = _with_parts(src, corners, wall, solid, used, query, texel)
        used[walls[number].rows] = True
    return walls


def _tucked(back, walls, texel):
    """The outline of the wall `back`, run on behind those of `walls` that face its way in front of it and over the joint
    between, which only a moulding may have hidden."""
    import shapely

    shape = back.shape
    for front in walls:
        if front.axes[2] @ back.axes[2] <= np.cos(FLAT_ANGLE):
            continue
        step = np.median(front.placed(shapely.get_coordinates(front.shape)) @ back.axes[2]) - back.plane
        if 0 < step < BEHIND * texel:
            cover = shapely.transform(front.shape, lambda points, front=front: front.placed(points) @ back.axes[:2].T)
            reach = back.shape.buffer(TUCK * step + 2 * JOINT * texel, join_style="mitre")
            shape = shape.union(reach.intersection(_joined(back.shape.union(cover), texel)))
    return shape


def _finished(wall, walls, nearest, focal, texel, signs):
    """`wall` with its final outline: run on behind the `walls` in front of it, a drawn pixel off at most where a view
    is nearest, and without the `signs` that lie in it. It runs on behind one that stands off it."""
    import shapely

    shape = _tucked(wall, walls, texel)
    points = wall.placed(_inside(shape, NEAREST, np.random.default_rng(0)), REACH * texel)
    near = nearest(points, np.broadcast_to(wall.axes[2], points.shape)).min()
    shape = shape.simplify(min(near / focal, LAYER * texel))
    for sign in signs:
        at = sign.points @ wall.axes.T
        if (np.abs(at[:, 2] - wall.plane) < BEHIND * texel).all() and at[:, 2].min() < wall.plane + texel:
            step = max(np.median(at[:, 2]) - wall.plane, 0.0)
            hole = shapely.union_all(shapely.polygons(at[sign.faces][..., :2]))
            shape = shape.difference(hole.buffer(-TUCK * step, join_style="mitre"))
    return wall._replace(shape=shape)


def find_walls(src, nearest, focal, texel, held, signs=(), log=print):
    """The Walls of `src`, largest seed first. `nearest(points, normals)` and `focal` are pictures.find_pictures()'s. A
    triangle in the mask `held` is never taken; the Pictures `signs` keep their place, cut out of a wall they lie in."""
    import shapely

    corners = src.p[src.tri_v].astype(float)
    normals, area = face_normals(src.p, src.tri_v)
    solid = ~alpha_tested(src.textures)[src.tri_m] & ~held
    upright = solid & (np.abs(normals[:, 1]) < STEEP) & (area > 0)
    turned = Turned(np.flatnonzero(upright), normals, corners.mean(axis=1))
    untried = {FLAT: upright, LAYER: upright.copy()}
    query, rng = RayQuery(src.p, src.tri_v), np.random.default_rng(0)
    layer, kept, own, used = LAYER * texel, [], [], np.zeros(len(corners), dtype=bool)

    def seen(points, normal):
        return float(np.isfinite(nearest(points, np.broadcast_to(normal, points.shape))).mean())

    seeds = np.argsort(-area, kind="stable")[:np.count_nonzero(area >= SEED_AREA * texel ** 2)]
    for flatness, seed in itertools.product((FLAT, LAYER), seeds):
        free = untried[flatness]
        found = _stretch(corners, turned, area, free, seed, normals, layer, flatness * texel) if free[seed] else None
        free[seed] = False
        if found is None:
            continue
        rows, axes, plane = found
        free[rows] = False
        whole = _outline(corners[rows] @ axes[:2].T, texel)
        shape = shapely.union_all([shapely.Polygon(part.exterior) for part in whole])
        if shape.area < LEAST_AREA * texel ** 2 or sum(part.area for part in whole) < SOLID * shape.area:
            continue
        wall = Wall(rows, axes, plane, shape)
        points, off = _inside(shape, PROBES, rng), REACH * texel
        front, back = seen(wall.placed(points, off), axes[2]), seen(wall.placed(points, -off), -axes[2])
        if front < FRONT or back > BACK:
            log(f"wall kept as mesh: {shape.area / texel ** 2:.0f} texels, seen front {front:.2f} back {back:.2f}")
            continue
        for gap in (shapely.Polygon(ring) for part in whole for ring in part.interiors):
            points = wall.placed(_inside(gap, PROBES, rng), off)
            hit, far, _ = query.first_hits(points, np.broadcast_to(-axes[2], points.shape))
            if (hit & (far < DEEP * texel)).mean() < CLOSED:
                shape = shape.difference(gap)
        stretch, wall = rows, wall._replace(shape=shape)
        wall = _with_parts(src, corners, wall, solid, used, query, texel)
        if len(wall.rows) < LEAST_TRIANGLES:
            continue
        own.append(stretch)
        used[wall.rows] = True
        untried[FLAT][wall.rows] = untried[LAYER][wall.rows] = False
        kept.append((wall, shapely.make_valid(shapely.union_all(whole))))
        log(f"wall: {wall.shape.area / texel ** 2:.0f} texels, {len(wall.rows)} triangles")
    walls = _with_doorways(src, corners, kept, solid, used, query, rng, texel)
    own = [stretch for stretch, wall in zip(own, walls) if wall is not None]
    walls = [wall for wall in walls if wall is not None]
    solid = ~alpha_tested(src.textures)[src.tri_m]
    walls = _without_met(src, corners, walls, own, solid & ~used, texel)
    log(f"walls: {len(walls)}, {len(walls[0].stays) if walls else 0} triangles stay with what rests against them")
    return [_finished(wall, walls, nearest, focal, texel, signs) for wall in walls]


def _shows_inside(src, wall, corners, texel):
    """Whether what a ray along the wall's normal sees of each of the (t, 3, 3) `corners` in front of it lies inside its
    outline. The rest may reach past it, behind a pillar or a frame."""
    import shapely

    inside = shapely.covers(wall.shape, shapely.polygons((corners @ wall.axes.T)[..., :2]))
    over = np.flatnonzero(~inside)
    if not len(over):
        return inside
    points, owner = _lattice(corners[over], LOOK * texel)
    at = points @ wall.axes.T
    out = ~shapely.contains_xy(wall.shape.buffer(SLACK * texel, join_style="mitre"), *at[:, :2].T)
    solid = src.tri_v[~alpha_tested(src.textures)[src.tri_m]]
    hidden = RayQuery(src.p, solid).first_hits(points[out], np.broadcast_to(wall.axes[2], (out.sum(), 3)))
    hidden = hidden[0] & (hidden[1] < BEHIND * texel)
    inside[over] = (np.bincount(owner[out][~hidden], minlength=len(over)) == 0) & (
        np.bincount(owner[~out], minlength=len(over)) > 0)
    return inside


def with_cut_outs(src, walls, texel, taken, log=print):
    """`walls`, each with the flat cut-outs that lie on it: whole parts that face its way, at most LAYER in front of it,
    with all that shows of them inside its outline. One that has a triangle in the mask `taken` stays, and so does one under SEED_AREA, a leaf."""
    import shapely

    free = alpha_tested(src.textures)[src.tri_m] & ~taken
    owners = np.unique(src.tri_o[free])
    rows = np.flatnonzero(alpha_tested(src.textures)[src.tri_m] & np.isin(src.tri_o, owners))
    if not walls or not len(rows):
        return walls
    corners, normals = src.p[src.tri_v[rows]].astype(float), face_normals(src.p, src.tri_v[rows])[0]
    part = np.unique(np.column_stack([src.tri_o[rows], _edge_parts(corners)]), axis=0, return_inverse=True)[1].ravel()
    nearest, on = np.full(part.max() + 1, np.inf), np.full(part.max() + 1, -1)
    for number, wall in enumerate(walls):
        at = corners @ wall.axes.T
        off = at[..., 2] - wall.plane
        lies = free[rows] & (normals @ wall.axes[2] > np.cos(FLAT_ANGLE)) & (off > 0).all(axis=1)
        lies &= (off <= LAYER * texel).all(axis=1)
        lies[lies] = _shows_inside(src, wall, corners[lies], texel)
        far = np.bincount(part, off.mean(axis=1)) / np.bincount(part)
        size = np.bincount(part, shapely.area(shapely.polygons(at[..., :2])))
        better = (np.bincount(part, ~lies) == 0) & (size >= SEED_AREA * texel ** 2) & (far < nearest)
        nearest[better], on[better] = far[better], number
    out = list(walls)
    for number in np.unique(on[on >= 0]):
        wall, boxes = walls[number], []
        for k in np.flatnonzero(on == number):
            flat = corners[part == k] @ wall.axes[:2].T
            boxes.append(shapely.box(*flat.min(axis=(0, 1)), *flat.max(axis=(0, 1))))
            first = rows[part == k][0]
            log(f"wall: cut-out {src.object_names[src.tri_o[first]]} / {src.names[src.tri_m[first]]}, "
                f"{np.ptp(flat, axis=(0, 1)).round().astype(int).tolist()}, {nearest[k]:.1f} in front")
        mine = rows[on[part] == number]
        out[number] = wall._replace(rows=np.union1d(wall.rows, mine), prints=(*wall.prints, *boxes))
    return out


def with_hidden_cut_outs(src, walls, texel, taken, log=print):
    """`walls`, each with the cut-outs it hides, a window's curtain: whole parts behind its plane, as deep as BEHIND,
    inside its outline, that a ray of its picture meets. None that has a triangle in the mask `taken`."""
    import shapely

    rows = np.flatnonzero(alpha_tested(src.textures)[src.tri_m])
    if not walls or not len(rows):
        return walls
    corners, free = src.p[src.tri_v[rows]].astype(float), ~taken[rows]
    part = np.unique(np.column_stack([src.tri_o[rows], _edge_parts(corners)]), axis=0, return_inverse=True)[1].ravel()
    free &= np.bincount(part, ~free)[part] == 0
    query, out = RayQuery(src.p, src.tri_v), []
    for wall in walls:
        at = corners @ wall.axes.T
        off = at[..., 2] - wall.plane
        hidden = free & (off <= 0).all(axis=1) & (off >= -BEHIND * texel).all(axis=1)
        hidden[hidden] = shapely.covers(wall.shape, shapely.polygons(at[hidden][..., :2]))
        hidden &= np.bincount(part, ~hidden)[part] == 0
        near = np.flatnonzero(hidden)
        if len(near):
            points, owner = _lattice(corners[near], LOOK * texel)
            points += np.outer(REACH * texel + wall.plane - points @ wall.axes[2], wall.axes[2])
            hit, _, face = query.first_hits(points, np.broadcast_to(-wall.axes[2], points.shape))
            met = hit & (face == rows[near[owner]])
            hidden &= np.bincount(part[near[owner[met]]], minlength=part.max() + 1)[part] > 0
            free &= ~hidden
        if hidden.any():
            log(f"wall: hides {len(np.unique(part[hidden]))} cut-outs, {hidden.sum()} triangles")
        out.append(wall._replace(rows=np.union1d(wall.rows, rows[hidden])))
    return out


def _lattice(corners, step):
    """(points, triangle) no farther than `step` apart on each of the (t, 3, 3) `corners`, edges included."""
    count = np.ceil(np.linalg.norm(corners - np.roll(corners, 1, axis=1), axis=2).max(axis=1) / step).astype(int)
    points, owner = [np.empty((0, 3))], [np.empty(0, dtype=int)]
    for k in np.unique(count[count > 0]):
        rows = np.flatnonzero(count == k)
        a, b = (side.ravel() / k for side in np.meshgrid(np.arange(k + 1), np.arange(k + 1)))
        inside = a + b < 1 + 0.5 / k
        weights = np.column_stack([1 - a - b, a, b])[inside]
        points.append(np.einsum("ij,tjk->tik", weights, corners[rows]).reshape(-1, 3))
        owner.append(np.repeat(rows, len(weights)))
    return np.concatenate(points), np.concatenate(owner)


def _without_met(src, corners, walls, own, stays, texel):
    """`walls` without the parts that a triangle of the mask `stays` meets in front of the wall's own surface, or that
    such a part meets in turn: printed flat, one leaves a gap there, and a thing of several parts is torn. What stays
    and reaches back to that surface at the same place leaves none. Each wall keeps `own`, its stretch."""
    sides, parts = [], []
    for wall, stretch in zip(walls, own):
        more = np.setdiff1d(wall.rows, stretch)
        if not len(more):
            continue
        part = np.unique(np.column_stack([src.tri_o[more], _edge_parts(corners[more])]), axis=0, return_inverse=True)[1]
        part, order = part.ravel(), np.argsort(part.ravel(), kind="stable")
        far = (corners[more] @ wall.axes[2]).max(axis=1) - wall.plane > FLAT * texel
        sides.append((wall, more[far], part[far] + len(parts)))
        parts.extend(np.split(more[order], np.flatnonzero(np.diff(part[order])) + 1))
    gone, new, queries = np.zeros(len(parts), dtype=bool), np.flatnonzero(stays), []

    def meets(query, points, way):
        hit, far, _ = query.first_hits(points - MEET * texel * way, np.broadcast_to(way, points.shape))
        return hit & (far < 2 * MEET * texel)

    while len(new):
        queries.append(RayQuery(src.p, src.tri_v[new]))
        now = gone.copy()
        for wall, rows, part in sides:  # the points of all walls at once would not fit in memory
            rows, part = rows[~gone[part]], part[~gone[part]]
            spots, owner = _lattice(corners[rows], MEET * texel)
            height = spots @ wall.axes[2] - wall.plane - FLAT * texel
            spots, owner, height = spots[height > 0], owner[height > 0], height[height > 0]
            feet = spots - np.outer(height, wall.axes[2])
            for way in (*wall.axes, *-wall.axes):
                here = np.flatnonzero(meets(queries[-1], spots, way))
                for query in queries:
                    here = here[~meets(query, feet[here], way)]
                now[part[owner[here]]] = True
        new = np.concatenate([np.empty(0, dtype=int), *(parts[k] for k in np.flatnonzero(now & ~gone))])
        gone = now
    left = np.concatenate([np.empty(0, dtype=int), *(parts[k] for k in np.flatnonzero(gone))])
    return [wall._replace(rows=np.setdiff1d(wall.rows, left), stays=left) for wall in walls]


def _covered(points, wall, texel, kept, everything, offset):
    """The mask of `points` on `wall` that no eye reaches: something of the RayQuery `kept`, what stays geometry, is
    right in front, and `everything` closes them in."""
    out = np.zeros(len(points), dtype=bool)
    if kept is None or not len(points):
        return out
    start, normal, reach = points + offset * wall.axes[2], wall.axes[2], COVER * texel
    under = np.flatnonzero(kept.blocked(start, np.broadcast_to(normal, start.shape), np.full(len(start), reach)))
    left = np.zeros(len(under), dtype=int)
    for way in sky_directions(WAYS) @ wall.axes:
        left += ~everything.blocked(start[under], np.broadcast_to(way, (len(under), 3)), np.full(len(under), reach))
    out[under] = left <= OPEN * WAYS
    return out


def _filled(tiles, seen):
    """The images `tiles`, each a (corner, step, image) whose texels lie on one grid, with those out of the masks `seen`
    in the colour of the nearest seen one, on another tile too."""
    from scipy.spatial import cKDTree

    at = [np.stack(np.meshgrid(corner[0] + step[0] * (np.arange(image.shape[1]) + 0.5),
                               corner[1] - step[1] * (np.arange(image.shape[0]) + 0.5)), axis=-1)
          for corner, step, image in tiles]
    near = cKDTree(np.concatenate([own[mask] for own, mask in zip(at, seen)]))
    colours = np.concatenate([image[mask] for (*_, image), mask in zip(tiles, seen)])
    out = []
    for own, mask, (*_, image) in zip(at, seen, tiles):
        image = image.copy()
        if not mask.all():
            image[~mask] = colours[near.query(own[~mask])[1]]
        out.append(image)
    return out


def outline_triangles(shape):
    """(points, faces) over the polygons of `shape`, counter-clockwise."""
    import shapely

    corners = np.array([triangle.exterior.coords[:3] for part in polygons(shape)
                        for triangle in shapely.constrained_delaunay_triangles(part).geoms]).reshape(-1, 3, 2)
    a, b = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
    turn = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
    corners[turn < 0] = corners[turn < 0, ::-1]
    points, faces = np.unique(corners[turn != 0].reshape(-1, 2), axis=0, return_inverse=True)
    return points, faces.reshape(-1, 3)


def _tiles(wall, texel):
    """(polygon, texel length) of each tile: the printed cut-outs, the doors, whose colours would be lost among a light
    wall's on one page, then the wall in cells a page wide."""
    import shapely

    prints = shapely.union_all(list(wall.prints))
    doors = shapely.union_all(list(wall.doors)).difference(prints)
    for region, length in [*((box, PRINT * texel) for box in polygons(prints)), *((box, texel) for box in polygons(doors)),
                           (wall.shape.difference(prints).difference(doors), texel)]:
        if region.is_empty:
            continue
        low, high = np.reshape(region.bounds, (2, 2))
        for y in np.arange(low[1], high[1], PAGE_SIDE * length):
            for x in np.arange(low[0], high[0], PAGE_SIDE * length):
                part = wall.shape.intersection(region).intersection(
                    shapely.box(x, y, x + PAGE_SIDE * length, y + PAGE_SIDE * length))
                if part.area > texel ** 2:
                    yield part, length


def wall_pictures(wall, texel, src, job, scene, occluder, bounce, hidden=None, others=None):
    """The wall's lit Pictures. Rays go in along its normal from REACH in front, past what sticks out of it and past the
    triangles in the mask `hidden`, which stay geometry. A cut-out behind the wall shows where its texture is solid, a
    curtain behind clear glass; one in front of its plane is ivy, geometry too, or lettering, which shows on its own
    tiles alone. What the mask `others` says is drawn in some other way it does not print in front of its plane. Wall
    that geometry covers has no light of its own and takes the nearest colour that shows: coarse geometry bares it."""
    axes, front = wall.axes, wall.plane + REACH * texel
    corners = src.p[src.tri_v] @ axes.T
    low, high = np.reshape(wall.shape.bounds, (2, 2))
    shown = ((corners[..., 2] < front).all(axis=1) & (corners[..., 2].max(axis=1) > wall.plane - DEEP * texel)
             & (corners[..., :2].max(axis=1) > low).all(axis=1) & (corners[..., :2].min(axis=1) < high).all(axis=1)
             & (~alpha_tested(src.textures)[src.tri_m] | (corners[..., 2] <= wall.plane).all(axis=1)))
    if hidden is not None:
        shown &= ~hidden
    if others is not None:
        shown &= ~(others & (corners[..., 2].max(axis=1) > wall.plane))
    shown[wall.stays] = False
    shown[wall.rows] = True
    letters = alpha_tested(src.textures)[src.tri_m] & (corners[..., 2] > wall.plane).all(axis=1)

    def view(mask):
        rows = np.flatnonzero(mask)
        uv = None if src.tri_t is None else src.tri_t[rows]
        drawn = with_triangles(src, src.tri_v[rows], uv, src.tri_m[rows])
        return (rows, RayQuery(src.p, drawn.tri_v, hit_filter=AlphaTest(drawn, job.settings.alpha_keep)),
                face_normals(src.p, drawn.tri_v)[0])

    reach = COVER * texel
    near = (~alpha_tested(src.textures)[src.tri_m] & (corners[..., 2].min(axis=1) < wall.plane + reach)
            & (corners[..., 2].max(axis=1) > wall.plane - DEEP * texel)
            & (corners[..., :2].max(axis=1) > low - reach).all(axis=1)
            & (corners[..., :2].min(axis=1) < high + reach).all(axis=1))
    kept = near & ~shown & (corners[..., 2].max(axis=1) > wall.plane)
    kept = RayQuery(src.p, src.tri_v[kept]) if job.bake and kept.any() else None
    everything = None if kept is None else RayQuery(src.p, src.tri_v[near])
    plain = view(shown & ~letters)
    lettered = view(shown) if wall.prints else plain
    owner = int(np.bincount(src.tri_o[wall.rows]).argmax())
    material = int(np.bincount(src.tri_m[wall.rows]).argmax())
    made = {}
    for part, length in _tiles(wall, texel):
        rows, query, normals = lettered if length < texel else plain
        low, high = np.reshape(part.bounds, (2, 2))
        size = high - low
        width, height = tile_sides(size, length)
        across, down = np.meshgrid((np.arange(width * SAMPLES) + 0.5) / (width * SAMPLES),
                                   (np.arange(height * SAMPLES) + 0.5) / (height * SAMPLES))
        flat = np.column_stack([low[0] + across.ravel() * size[0], high[1] - down.ravel() * size[1]])
        start = np.column_stack([flat, np.full(len(flat), front)]) @ axes
        hit, far, face = query.first_hits(start, np.broadcast_to(-axes[2], start.shape))
        points = start[hit] - far[hit, None] * axes[2]
        at = src.p[src.tri_v[rows[face[hit]]]]
        across = np.cross(at[:, 1] - at[:, 0], at[:, 2] - at[:, 0])
        weights = np.stack([np.einsum("ij,ij->i", np.cross(at[:, k - 1] - at[:, k - 2], points - at[:, k - 2]), across)
                            for k in range(3)], axis=1) / np.einsum("ij,ij->i", across, across)[:, None]
        colour, _ = _seen(src, rows, face[hit], weights, (size / [width, height] / SAMPLES).prod())
        if job.bake:
            turned = normals[face[hit]] * np.where(normals[face[hit]] @ axes[2] < 0, -1.0, 1.0)[:, None]
            colour = colour * light(points, turned, np.zeros(len(points), bool), occluder, scene.lights,
                                    job.bake.ray_offset, bounce, ao=job.bake.ao,
                                    bounce_intensity=scene.indirect.intensity)
        covered = np.zeros(len(flat), dtype=bool)
        if job.bake:
            covered[hit] = _covered(points, wall, texel, kept, everything, job.bake.ray_offset)
        image, clear = np.zeros((len(flat), 3)), hit & ~covered
        image[hit] = colour

        def summed(mask):
            count = mask.reshape(height, SAMPLES, width, SAMPLES).sum(axis=(1, 3))
            total = (image * mask[:, None]).reshape(height, SAMPLES, width, SAMPLES, 3).sum(axis=(1, 3))
            return total / np.maximum(count, 1)[..., None], count > 0

        (own, met), (shows, seen) = summed(hit), summed(clear)
        if met.any():
            made.setdefault(length, []).append((part, size, met, seen, np.where(seen[..., None], shows, own)))
    out = []
    for tiles in made.values():
        placed = [((part.bounds[0], part.bounds[3]), size / met.shape[::-1], image)
                  for part, size, met, _, image in tiles]
        seen = [own for *_, own, _ in tiles]
        if not any(own.any() for own in seen):
            seen = [met for _, _, met, *_ in tiles]
        for (part, size, *_), image in zip(tiles, _filled(placed, seen)):
            low, high = np.reshape(part.bounds, (2, 2))
            flat = image.reshape(-1, 3)
            shades = to_srgb8(flat, scene.tonemap_white) if job.bake else encode_srgb8(flat)
            tile = (np.clip(shades, 0, BYTE_MAX) / BYTE_MAX).reshape(image.shape) ** LIGHT_GAMMA
            points, faces = outline_triangles(part)
            out.append(Picture(owner, wall.rows, material, axes, np.array([low[0], high[1], wall.plane]) @ axes,
                               tuple(size), tile, wall.placed(points), faces, np.full((3, 2), np.nan)))
    return out
