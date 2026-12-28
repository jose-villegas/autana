"""Dense cut-out plants, a clipped hedge or a potted ball, that leave the mesh as one closed shape, found by shape alone.

A plant is an object's part in one cut-out material, in many loose pieces. It is dense when a footprint raised to a height
covers what its leaves cover (OVERLAP). The footprint is its outline from above, holes included; its height is an outline
from the side, so a ball rounds off and a cone tapers. Among the shapes tried, the one with the fewest triangles whose
outline is as near as the best one's to SPARE drawn pixels at WALK stands for it, and for every rigid copy.

Its faces repeat one square picture of the plants' own leaves, a page to itself (texture/picture_pages.py). A vertex holds
the light and colour of the leaves in front of it. The shape stops where something hides the plant from the side, a pot's
rim, and has no underside."""
import itertools
from typing import NamedTuple

import numpy as np

from r3d import log
from r3d.geometry import compact, face_normals, grouped_indices, hit_barycentrics
from r3d.light import AlphaTest, encode_srgb8, hit_albedo, light, to_srgb8
from r3d.mesh_source import with_triangles
from r3d.obj import alpha_tested
from r3d.objects.instances import MATCH_TOLERANCE, place
from r3d.ray_query import RayQuery
from r3d.source.walls import outline_triangles, polygons
from r3d.texture import picture_pages
from r3d.texture.texture_asset import BYTE_MAX, GAMMA
from r3d.thin import AGGREGATE_PIECES_MIN, pieces

# The least overlap of a shape's outline with its plant's, the mean over _views().
OVERLAP = 0.85
# Where outlines are judged, in near planes, and how far past the best outline a simpler shape's may lie, in drawn pixels.
WALK = 128.0
SPARE = 0.125
# A picture's texel is a drawn pixel at this many near planes; its sides are PAGE of them.
CLOSE = 64.0
PAGE = 64
# Cells of a view a drawn pixel, and the cells that gaps between leaves are closed over and stray leaves cut off by.
CELLS = 2
GAP = 3
# A footprint's smallest hole, and the sides of its simplified outlines may lie this far off, in cells.
HOLE = 8
FOOT_STEPS = (2, 4, 8, 12)
# As far for the outline from the side.
SIDE_STEPS = (1, 2, 4)
# Or its sides lie across it, with up to BENDS bends at some of BEND_PLACES even heights.
BENDS = 3
BEND_PLACES = 11
# Even polygons tried for a footprint without corners or hollows.
SIDES = (6, 7, 8, 10, 12)
ROUND = 0.95
# The shape begins at the first height where the plant is this wide, of its width, and ends at the last one where it is
# that wide: at the ground single leaves hang out, at the top a crown narrows.
BASE = 0.5
CROWN = 0.25
# The share of the plant's width that must show from the side past what stands around it.
SHOWS = 0.5
# A shape narrows by no more than this share of its half width before it closes flat.
NARROW = 0.75
AZIMUTHS = 8
SLOPES = 4
SLOPE = np.radians(25.0)
# A plant whose views take more rays than this, near 1 GiB of them, is left as it is.
VIEW_RAYS = 16_000_000
# Light samples a face, and how far in front of it the rays to its leaves start, in cells.
FACE_SAMPLES = 256
REACH = 12
# The picture is a quilt of patches, PATCH texels of PAGE apart and FADE wider, each the best covered of TRIES places.
PATCH = 16
FADE = 4
TRIES = 24
RAYS = 3  # rays a texel, per side
# Faces that turn no further share the light of the corner between them.
FOLD = np.radians(60.0)
# The picture keeps to what this many percent of its leaves' texels are brighter and darker than: two overlapping patches
# add up to deeper holes and brighter leaves than the plant has.
CALM = 10.0
# Brightness is evened out over this many texels: a dark clump would show at every repeat.
EVEN = 6.0


class Body(NamedTuple):
    rows: np.ndarray    # source triangles it replaces
    owner: int
    material: int
    points: np.ndarray  # (n, 3)
    faces: np.ndarray   # (t, 3) into points, counter-clockwise from outside
    uv: np.ndarray      # (t, 3, 2) texels of the picture, which repeats
    texel: float        # source units


class _Views(NamedTuple):
    origins: np.ndarray
    ways: np.ndarray
    spans: list   # (slice, shape) of each view: from above, AZIMUTHS level ones, SLOPES from above at a slant


def _looks(low, high, cell):
    """(way, up, columns, lines) of each parallel view of the box low..high, a ray a cell."""
    size, margin = high - low, 2 * GAP * cell
    level = np.hypot(size[0], size[2]) + 2 * margin
    looks = [(np.array([0.0, -1.0, 0.0]), np.array([0.0, 0.0, -1.0]), size[0] + 2 * margin, size[2] + 2 * margin)]
    for turn in np.arange(AZIMUTHS) * 2 * np.pi / AZIMUTHS:
        looks.append((np.array([np.cos(turn), 0.0, np.sin(turn)]), np.array([0.0, 1.0, 0.0]), level, size[1] + 2 * margin))
    for turn in (np.arange(SLOPES) + 0.25) * 2 * np.pi / SLOPES:
        across, down = np.cos(SLOPE), np.sin(SLOPE)
        looks.append((np.array([np.cos(turn) * across, -down, np.sin(turn) * across]),
                      np.array([np.cos(turn) * down, across, np.sin(turn) * down]), level,
                      size[1] * across + level * down))
    return [(way, up, int(np.ceil(width / cell)), int(np.ceil(height / cell))) for way, up, width, height in looks]


def view_rays(low, high, cell):
    """How many rays _views() makes."""
    return sum(columns * lines for _, _, columns, lines in _looks(low, high, cell))


def _views(low, high, cell):
    """The rays of the _looks() at the box low..high."""
    middle, far = (low + high) / 2, np.linalg.norm(high - low) / 2 + 2 * cell
    origins, ways, spans, at = [], [], [], 0
    for way, up, columns, lines in _looks(low, high, cell):
        x, y = np.meshgrid((np.arange(columns) + 0.5 - columns / 2) * cell, (lines / 2 - np.arange(lines) - 0.5) * cell)
        origins.append(middle - far * way + x.reshape(-1, 1) * np.cross(way, up) + y.reshape(-1, 1) * up)
        ways.append(np.broadcast_to(way, origins[-1].shape))
        spans.append((slice(at, at + x.size), x.shape))
        at += x.size
    return _Views(np.concatenate(origins), np.concatenate(ways), spans)


def _covered(query, views):
    """Each view's mask of what `query` covers."""
    hit = query.first_hits(views.origins, views.ways)[0]
    return [hit[span].reshape(shape) for span, shape in views.spans]


def _solid(mask):
    """`mask` with the gaps between leaves closed and stray leaves cut off."""
    from scipy import ndimage

    ring = ndimage.generate_binary_structure(2, 1)
    padded = ndimage.binary_closing(np.pad(mask, 2 * GAP), ring, iterations=GAP)
    return ndimage.binary_opening(padded, ring, iterations=GAP)[2 * GAP:-2 * GAP, 2 * GAP:-2 * GAP]


def _drawn(mask):
    """`mask` as pixels a cell or two wide would show it: covered where at least half around is."""
    from scipy import ndimage

    return ndimage.uniform_filter(mask.astype(np.float32), 2 * (CELLS // 2) + 1, mode="constant") >= 0.5


def _footprint(mask, low, high, cell):
    """The outline from above as a polygon in (x, -z), or None where the plant is not one piece."""
    import shapely
    from scipy import ndimage

    parts, count = ndimage.label(mask)
    if not count:
        return None
    sizes = ndimage.sum(mask, parts, np.arange(1, count + 1))
    if sizes.max() < OVERLAP * sizes.sum():
        return None
    mask = parts == 1 + int(sizes.argmax())
    lines, columns = mask.shape
    middle = (low + high) / 2
    boxes = []
    # Rows share their edges, to the bit: a gap of a rounding step would part them.
    edge = -middle[2] + (lines / 2 - np.arange(lines + 1)) * cell
    for line, row in enumerate(mask):
        ends = np.flatnonzero(np.diff(np.r_[0, row.astype(int), 0])).reshape(-1, 2)
        left = middle[0] + (ends - columns / 2) * cell
        boxes += [shapely.box(a, edge[line + 1], b, edge[line]) for a, b in left]
    whole = max(polygons(shapely.union_all(boxes)), key=lambda part: part.area)
    holes = [ring for ring in whole.interiors if shapely.Polygon(ring).area >= (HOLE * cell) ** 2]
    return shapely.Polygon(whole.exterior, holes)


def _footprints(outline, cell):
    """Simpler footprints of the outline's area."""
    import shapely
    from shapely import affinity

    found = [outline.simplify(step * cell) for step in FOOT_STEPS]
    if not outline.interiors:
        found.append(outline.minimum_rotated_rectangle)
        if outline.area >= ROUND * outline.convex_hull.area:
            shares = [np.arange(sides) / sides for sides in SIDES]
            found += [shapely.Polygon([outline.exterior.interpolate(share, normalized=True) for share in even])
                      for even in shares]
    kept = {}
    for shape in found:
        if shape.geom_type != "Polygon" or not shape.is_valid or shape.area <= 0:
            continue
        # A chord cuts its arc's outside off: the same area stands for the same outline.
        scale = np.sqrt(outline.area / shape.area)
        shape = shapely.geometry.polygon.orient(affinity.scale(shape, scale, scale, origin=shape.centroid))
        kept.setdefault(shape.wkb, shape)
    return list(kept.values())


def _profiles(heights, inset, cell):
    """Simpler outlines from the side, (height, how far in from the footprint) from the bottom up."""
    import shapely

    found = [((heights[0], 0.0), (heights[-1], 0.0))]
    line = shapely.LineString(np.column_stack([heights, inset]))
    for step in SIDE_STEPS:
        found.append(tuple((float(y), float(d)) for y, d in line.simplify(step * cell).coords))
    places = np.linspace(heights[0], heights[-1], BEND_PLACES + 2)
    for bends in range(1, BENDS + 1):
        found.append(min((_across(heights, inset, [places[0], *inner, places[-1]])
                          for inner in itertools.combinations(places[1:-1], bends)), key=lambda fit: fit[0])[1])
    return list(dict.fromkeys(found))


def _across(heights, inset, knots):
    """(squared error, profile) of the line with corners at the heights `knots` nearest the curve."""
    shares = np.column_stack([np.interp(heights, knots, one) for one in np.eye(len(knots))])
    at = np.maximum(np.linalg.lstsq(shares, inset, rcond=None)[0], 0.0)
    return float(((shares @ at - inset) ** 2).sum()), tuple(zip(map(float, knots), map(float, at)))


def _moved_in(ring, distance):
    """The corners of `ring`, the plant on its left, with each side `distance` further in."""
    along = np.roll(ring, -1, axis=0) - ring
    along /= np.linalg.norm(along, axis=1, keepdims=True)
    normal = np.column_stack([-along[:, 1], along[:, 0]])
    before = np.roll(normal, 1, axis=0)
    return ring + distance * (normal + before) / (1 + np.einsum("ij,ij->i", normal, before))[:, None]


def _raised(footprint, profile, texel):
    """(points, faces, corner texels) of `footprint` raised along `profile`, or None where it folds over. A side's texels
    run along its loop, a whole number of pictures to each, and down its slope. A part flatter than a half right angle
    and the top have the texels of the ground plan."""
    import shapely

    rings = [np.array(ring.coords)[:-1] for ring in (footprint.exterior, *footprint.interiors)]
    middle = np.array(footprint.centroid.coords[0])
    radius = shapely.maximum_inscribed_circle(footprint).length
    pointed = not footprint.interiors and footprint.area >= ROUND * footprint.convex_hull.area
    last, levels, closed = profile[-1][0], [], False
    widest = min(range(len(profile)), key=lambda k: profile[k][1])
    for k, (height, inset) in enumerate(profile):
        if inset > NARROW * radius and k > widest:
            closed = pointed and last - levels[-1][0] <= radius - levels[-1][1]
            levels.append((last, radius if closed else NARROW * radius))
            break
        levels.append((height, float(np.clip(inset, 0.0, NARROW * radius))))

    points, faces, texels = [], [], []

    def add(corners, own, uv):
        faces.append(np.asarray(own) + sum(map(len, points)))
        points.append(corners)
        texels.append(np.asarray(uv)[np.asarray(own)])

    def plan(flat):
        return (flat - middle) * [1, -1] / texel

    def placed(flat, height):
        return np.column_stack([flat[:, 0], np.full(len(flat), height), -flat[:, 1]])

    top = []
    for ring in rings:
        around = np.r_[0.0, np.cumsum(np.linalg.norm(np.roll(ring, -1, axis=0) - ring, axis=1))]
        around *= max(1, np.rint(around[-1] / (PAGE * texel))) * PAGE / around[-1]
        loop, down = np.vstack([ring, ring[:1]]), 0.0
        for (low, a), (high, b) in itertools.pairwise(levels):
            slant = np.hypot(high - low, b - a) / texel
            flat = [np.vstack([at, at[:1]]) for at in (_moved_in(ring, a), _moved_in(ring, b))]
            if closed and high == last:
                flat[1] = np.broadcast_to(middle, loop.shape)
            i = np.arange(len(ring))
            quads = np.concatenate([np.column_stack([i, i + 1, i + 1 + len(loop)]),
                                    np.column_stack([i, i + 1 + len(loop), i + len(loop)])])
            if closed and high == last:
                quads = quads[:len(ring)]
            if high - low >= abs(b - a):
                uv = np.concatenate([np.column_stack([around, np.full(len(loop), -at)]) for at in (down, down + slant)])
            else:
                uv = np.concatenate([plan(at) for at in flat])
            add(np.concatenate([placed(at, height) for at, height in zip(flat, (low, high))]), quads, uv)
            down += slant
        top.append(_moved_in(ring, levels[-1][1]))
    if not closed:
        lid = shapely.Polygon(top[0], top[1:])
        if not lid.is_valid or lid.area <= 0 or not shapely.Polygon(top[0]).exterior.is_ccw:
            return None
        flat, own = outline_triangles(lid)
        add(placed(flat, last), own, plan(flat))
    points, faces, texels = map(np.concatenate, (points, faces, texels))
    spans = face_normals(points, faces)[1] > 1e-9
    return points, faces[spans], texels[spans]


class _Fit(NamedTuple):
    overlap: float       # of the best shape's outline with the plant's
    shape: tuple         # _raised()'s
    off: float           # drawn pixels its outline lies off
    best: float          # as far for the best shape


def _outline_length(mask):
    return np.count_nonzero(np.diff(mask, axis=0)) + np.count_nonzero(np.diff(mask, axis=1))


def fit_body(query, low, high, cell, texel, floor=None):
    """The _Fit of the plant `query` hits in the box low..high, or None where no raised footprint can cover what it does.
    `floor()` is the height it is hidden below, slow to find and asked only for a dense plant."""
    views = _views(low, high, cell)
    leaves = _covered(query, views)
    solid = [_solid(mask) for mask in leaves]
    # What shows through the plant shows through no shape.
    if np.mean([mask.sum() / max(1, (mask | full).sum()) for mask, full in zip(leaves, solid)]) < OVERLAP:
        return None
    floor = floor and floor()
    outline = _footprint(solid[0], low, high, cell)
    if outline is None:
        return None
    side = slice(1, 1 + AZIMUTHS)
    lines = len(solid[1])
    heights = (low[1] + high[1]) / 2 + (np.arange(lines) + 0.5 - lines / 2) * cell
    width = np.mean([mask.sum(axis=1) for mask in solid[side]], axis=0)[::-1] * cell
    within = np.flatnonzero(width >= CROWN * width.max())
    base = np.flatnonzero((width >= BASE * width.max()) & (heights >= (heights[0] if floor is None else floor)))
    within = within[within >= base[0]] if len(base) else base
    if len(within) < 2 * GAP:
        return None
    within = slice(within[0], within[-1] + 1)
    heights, inset = heights[within], (width.max() - width[within]) / 2
    heights[0] -= cell / 2
    heights[-1] += cell / 2
    # Below the floor nothing shows.
    if floor is not None:
        above = [origins >= heights[0] - cell for origins in
                 (views.origins[span][:, 1].reshape(shape) for span, shape in views.spans[side])]
        for k, shown in enumerate(above, side.start):
            leaves[k] = leaves[k] & shown
    drawn = [_drawn(mask) for mask in leaves]
    length = np.mean([_outline_length(_solid(mask)) for mask in drawn])
    tried = []
    for footprint, profile in itertools.product(_footprints(outline, cell), _profiles(heights, inset, cell)):
        shape = _raised(footprint, profile, texel)
        if shape is None:
            continue
        masks = _covered(RayQuery(shape[0], shape[1]), views)
        off = np.mean([np.count_nonzero(a ^ _drawn(b)) for a, b in zip(drawn, masks)]) / length / CELLS
        overlap = np.mean([(a & b).sum() / max(1, (a | b).sum()) for a, b in zip(leaves, masks)])
        tried.append((len(shape[1]), off, overlap, shape))
    if not tried:
        return None
    best = min(off for _, off, _, _ in tried)
    _, off, _, shape = min((row for row in tried if row[1] <= best + SPARE), key=lambda row: row[:2])
    return _Fit(float(max(overlap for _, _, overlap, _ in tried)), shape, float(off), float(best))


def _hidden_below(query, plant, rows, low, high, cell):
    """The height that something around the plant, the triangles `rows`, hides it below from every side."""
    views = _views(low, high, cell)
    mine = np.zeros(len(query.tris), dtype=bool)
    mine[rows] = True
    own = _covered(plant, views)
    hit, _, tri = query.first_hits(views.origins, views.ways)
    shares = []
    for (span, shape), leaves in list(zip(views.spans, own))[1:1 + AZIMUTHS]:
        shown = (hit[span] & mine[np.where(hit[span], tri[span], 0)]).reshape(shape)
        shares.append((shown & leaves).sum(axis=1)[::-1] / np.maximum(leaves.sum(axis=1)[::-1], 1))
    seen = np.flatnonzero(np.max(shares, axis=0) >= SHOWS)
    lines = len(shares[0])
    bottom = seen[0] if len(seen) else 0
    return (low[1] + high[1]) / 2 + (bottom - lines / 2) * cell


def plant_rows(src, free):
    """{material: {object: triangles}} of the cut-out parts in many loose pieces among the triangles `free`."""
    rows = np.flatnonzero(alpha_tested(src.textures)[src.tri_m] & free)
    found = {}
    if not len(rows):
        return found
    parts = src.tri_m.astype(np.int64) * len(src.object_names) + src.tri_o
    whole = np.bincount(parts)
    for part, own in grouped_indices(parts[rows]).items():
        own = rows[own]
        if len(own) == whole[part] >= AGGREGATE_PIECES_MIN and \
                len(np.unique(pieces(*compact(src.p, src.tri_v[own]), src.tri_m[own]))) >= AGGREGATE_PIECES_MIN:
            found.setdefault(int(src.tri_m[own[0]]), {})[int(src.tri_o[own[0]])] = own
    return found


def find_bodies(src, keep_alpha, query, pixel, near, free):
    """(the Bodies of `src`, a report row per plant shape). `query` meets the whole alpha-tested source, `pixel` is a
    drawn one's length a unit of distance away, `near` the camera's near plane, and only the triangles in the mask `free`
    may leave."""
    from r3d.cards.decide import card_instances

    cell, texel = WALK * near * pixel / CELLS, CLOSE * near * pixel
    names = [str(i) for i in range(len(src.object_names))]
    bodies, report = [], []
    for material, plants in plant_rows(src, free).items():
        rows = np.concatenate(list(plants.values()))
        for alike in card_instances(src, rows, src.tri_o[rows], names):
            first = alike.instances[0]

            def seen(copy):
                """(the plant's rows, a query of its leaves, its box)."""
                own = plants[int(copy.object_name)]
                points = src.p[src.tri_v[own]].reshape(-1, 3)
                leaves = with_triangles(src, src.tri_v[own], src.tri_t[own], src.tri_m[own])
                return (own, RayQuery(src.p, leaves.tri_v, hit_filter=AlphaTest(leaves, keep_alpha)),
                        points.min(axis=0), points.max(axis=0))

            def floor():
                return first.position[1] + min(_hidden_below(query, leaves, own, low, high, cell) - copy.position[1]
                                               for copy in alike.instances for own, leaves, low, high in [seen(copy)])

            upright = all(copy.linear[1, 1] > 1 - MATCH_TOLERANCE for copy in alike.instances)
            _, leaves, low, high = seen(first)
            rays = view_rays(low, high, cell)
            fit = fit_body(leaves, low, high, cell, texel, floor) if upright and rays <= VIEW_RAYS else None
            row = dict(object=src.object_names[int(first.object_name)], material=src.names[material],
                       copies=len(alike.instances), source_triangles=len(plants[int(first.object_name)]), rays=rays,
                       overlap=None if fit is None else round(fit.overlap, 3),
                       triangles=0 if fit is None else len(fit.shape[1]),
                       pixels_off=None if fit is None else round(fit.off, 2),
                       best_off=None if fit is None else round(fit.best, 2),
                       kept=fit is not None and fit.overlap >= OVERLAP)
            report.append(row)
            log(f"body: {row}" + (f", over {VIEW_RAYS} rays: left as it is" if rays > VIEW_RAYS else ""))
            if not row["kept"]:
                continue
            points, faces, uv = fit.shape
            local = place(points - first.position, first.linear.T, 0.0)
            for copy in alike.instances:
                turned = slice(None, None, -1) if copy.mirrored else slice(None)
                bodies.append(Body(plants[int(copy.object_name)], int(copy.object_name), material,
                                   place(local, copy.linear, copy.position), faces[:, turned], uv[:, turned], texel))
    return bodies, report


class _Leaves:
    """The lit leaves of some plants, met by rays from in front of their shapes."""

    def __init__(self, src, bodies, job, scene, occluder, bounce):
        self.rows = np.concatenate([body.rows for body in bodies])
        self.src = with_triangles(src, src.tri_v[self.rows], src.tri_t[self.rows], src.tri_m[self.rows])
        self.query = RayQuery(src.p, self.src.tri_v, hit_filter=AlphaTest(self.src, job.settings.alpha_keep))
        self.normals = face_normals(src.p, self.src.tri_v)[0]
        self.job, self.scene, self.occluder, self.bounce = job, scene, occluder, bounce

    def seen(self, points, normals, reach):
        """(met, display colours 0..255) of the leaves along each inward ray from `reach` in front of the points to as far
        behind them."""
        hit, far, tri = self.query.first_hits(points + reach * normals, -normals)
        hit &= far <= 2 * reach
        met, tri = points[hit] + (reach - far[hit, None]) * normals[hit], tri[hit]
        colour = np.zeros((len(points), 3))
        if not len(tri):
            return hit, colour
        albedo = hit_albedo(self.src, tri, hit_barycentrics(self.src.p, self.src.tri_v, tri, met), query=self.query)
        if not self.job.bake:
            colour[hit] = encode_srgb8(albedo)
            return hit, colour
        facing = self.normals[tri]
        facing = facing * np.where(np.einsum("ij,ij->i", facing, normals[hit]) < 0, -1.0, 1.0)[:, None]
        scene, bake = self.scene, self.job.bake
        lit = light(met, facing, np.zeros(len(met), bool), self.occluder, scene.lights, bake.ray_offset, self.bounce,
                    ao=bake.ao, bounce_intensity=scene.indirect.intensity)
        colour[hit] = to_srgb8(albedo * lit, scene.tonemap_white)
        return hit, colour


def corner_means(points, faces, face, weights, area, colours):
    """The colour per point: the mean of the sample `colours` on the faces that meet there, the near ones first. Faces
    more than FOLD apart keep their own. A fit of the samples would swing from corner to corner on single leaves."""
    count = 3 * len(faces)
    corner = (3 * face[:, None] + np.arange(3)).ravel()
    share = (weights * area[:, None]).ravel()
    seen = np.bincount(corner, share, minlength=count)
    total = np.column_stack([np.bincount(corner, share * np.repeat(channel, 3), minlength=count) for channel in colours.T])
    normals = np.repeat(face_normals(points, faces)[0], 3, axis=0)
    spots = np.unique(np.round(points, 6), axis=0, return_inverse=True)[1].reshape(-1)
    own = faces.ravel()
    out = np.zeros((len(points), colours.shape[1]))
    for corners in grouped_indices(spots[own]).values():
        for point in np.unique(own[corners]):
            facing = normals[corners[own[corners] == point]].sum(axis=0)
            near = corners[normals[corners] @ facing >= np.cos(FOLD) * np.linalg.norm(facing)]
            out[point] = total[near].sum(axis=0) / seen[near].sum()
    return out


def leaf_picture(leaves, bodies, seed):
    """A PAGE square linear tile that repeats without a seam, its mean 1 in each channel: patches of the leaves before the
    `bodies`' faces, each over its own mean, their overlaps blended so that the contrast stays."""
    from scipy import ndimage

    rng, texel = np.random.default_rng(seed), bodies[0].texel
    corners = np.concatenate([body.points[body.faces] for body in bodies])
    normals, area = face_normals(corners.reshape(-1, 3), np.arange(3 * len(corners)).reshape(-1, 3))
    side, places = PATCH + FADE, (PAGE // PATCH) ** 2
    pick = rng.choice(len(corners), places * TRIES, p=area / area.sum())
    a, b = np.sqrt(rng.random(len(pick))), rng.random(len(pick))
    middle = np.einsum("ij,ijk->ik", np.column_stack([1 - a, a * (1 - b), a * b]), corners[pick])
    normal = normals[pick]
    up = np.where(np.abs(normal[:, 1:2]) > np.cos(np.pi / 4), [[0.0, 0.0, -1.0]], [[0.0, 1.0, 0.0]])
    right = np.cross(up, normal)
    right /= np.linalg.norm(right, axis=1, keepdims=True)
    up = np.cross(normal, right)
    grid = ((np.arange(side * RAYS) + 0.5) / RAYS - side / 2) * texel
    x, y = (each.reshape(1, -1, 1) for each in np.meshgrid(grid, -grid))
    points = (middle[:, None] + x * right[:, None] + y * up[:, None]).reshape(-1, 3)
    ways = np.repeat(normal, x.size, axis=0)
    # The best covered of each place's tries, before any light.
    reach = REACH * WALK / CLOSE / CELLS * texel
    hit, far, _ = leaves.query.first_hits(points + reach * ways, -ways)
    cover = (hit & (far <= 2 * reach)).reshape(places, TRIES, -1).mean(axis=2)
    chosen = np.arange(places) * TRIES + cover.argmax(axis=1)
    at = (chosen[:, None] * x.size + np.arange(x.size)).ravel()
    hit, colour = leaves.seen(points[at], ways[at], reach)
    linear = (colour / BYTE_MAX) ** GAMMA
    shape = places, side, RAYS, side, RAYS
    count = hit.reshape(shape).sum(axis=(2, 4))[..., None]
    patch = linear.reshape(*shape, 3).sum(axis=(2, 4)) / np.maximum(count, 1)
    mean = (patch * count).sum(axis=(1, 2), keepdims=True) / np.maximum(count.sum(axis=(1, 2), keepdims=True), 1)
    off = np.where((count > 0) & (mean > 1e-6), patch / np.maximum(mean, 1e-6) - 1, 0.0)
    ramp = np.minimum(np.minimum(np.arange(side) + 1, side - np.arange(side)) / (FADE + 1), 1.0)
    weight = (ramp[:, None] * ramp)[..., None]
    total, squares = np.zeros((PAGE, PAGE, 3)), np.zeros((PAGE, PAGE, 1))
    for number, (line, column) in enumerate(itertools.product(range(0, PAGE, PATCH), repeat=2)):
        cells = np.ix_((line + np.arange(side)) % PAGE, (column + np.arange(side)) % PAGE)
        total[cells] += weight * off[number]
        squares[cells] += weight ** 2
    least, most = np.percentile(off[(count > 0)[..., 0]], [CALM, 100 - CALM], axis=0)
    tile = 1 + np.clip(total / np.sqrt(squares), least, most)
    tile /= ndimage.gaussian_filter(tile, (EVEN, EVEN, 0), mode="wrap")
    return tile / tile.mean(axis=(0, 1))


def shade_bodies(bodies, src, job, scene, occluder, bounce):
    """((points, colours, triangles, materials), owners, corner texels, page per triangle, LTEX entries) of the Bodies of
    one material, as mesh_import.shade_pictures() gives them. Drawn, a face's mean is its leaves' in linear light."""
    from r3d.geometry import triangle_areas
    from r3d.light import face_sample_points
    from r3d.texture.scaled_texture import pack

    leaves = _Leaves(src, bodies, job, scene, occluder, bounce)
    first = np.cumsum([0, *(len(body.points) for body in bodies)])
    points = np.concatenate([body.points for body in bodies])
    faces = np.concatenate([body.faces + base for body, base in zip(bodies, first)])
    face, weights, area, samples, _ = face_sample_points(points, faces, triangle_areas(points, faces), FACE_SAMPLES)
    normals = face_normals(points, faces)[0]
    hit, colour = leaves.seen(samples, normals[face], REACH * WALK / CLOSE / CELLS * bodies[0].texel)
    if not hit.any():
        raise ValueError(f"{job.asset_name}: a plant's shape has no leaves in front of it")
    mean = np.average(colour[hit], axis=0, weights=area[hit])
    # A face without a leaf before it takes the plants' mean.
    bare = np.bincount(face, hit, minlength=len(faces))[face] == 0
    colour[bare] = mean
    use = hit | bare
    fitted = corner_means(points, faces, face[use], weights[use], area[use], colour[use])

    tile = leaf_picture(leaves, bodies, job.settings.seed)
    mean = np.maximum((mean / BYTE_MAX) ** GAMMA, 1e-6)
    packed = picture_pages.picture_pages([tile * mean])
    # The linear mean of the leaves' own spread, over the display mean the fit has, and the page's the other way round.
    spread = np.average((colour[hit] / BYTE_MAX) ** GAMMA, axis=0, weights=area[hit]) / mean
    gain = spread ** (1 / GAMMA) * packed.means[0] / (BYTE_MAX * mean ** (1 / GAMMA))
    colours = np.clip(np.rint(fitted * gain), 1, BYTE_MAX).astype(np.int64)
    counts = [len(body.faces) for body in bodies]
    log(f"bodies: {len(bodies)} of {src.names[bodies[0].material]}, {sum(counts)} triangles, "
        f"leaves before {hit.mean():.2f} of the samples, picture contrast {tile.std():.2f}")
    return ((points, colours, faces, np.full(len(faces), bodies[0].material)),
            np.repeat([body.owner for body in bodies], counts), np.concatenate([body.uv for body in bodies]),
            np.zeros(len(faces), dtype=int), [pack(page) for page in packed.pages])
