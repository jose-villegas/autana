"""Cards for a clump: one object's many small loose pieces, such as the blossoms of a potted plant or a tree's leaves.

The pieces are split into sets that lie together. Each set has crossed upright planes and a level one, and each plane
holds one mask per colour layer of the pieces. A texel belongs to one layer, and each layer gets the share of texels its
pieces show from the plane's two sides."""

from dataclasses import replace

import numpy as np

from r3d.cards import CARD_MIP_LEVELS
from r3d.cards.choose import plane_axes
from r3d.cards.pages import PAGE_MASK_SIDE
from r3d.geometry import closed_shells, face_normals, grouped_indices, triangle_areas
from r3d.light import LIGHT_GAMMA
from r3d.obj import alpha_tested
from r3d.objects.instances import match_instances, source_objects
from r3d.ray_query import STEP, STEP_RELATIVE
from r3d.thin import AGGREGATE_PIECES_MIN, pieces

# A small piece's diagonal over its object's, and the least share of the object's area in small pieces: a measured street's
# plants hold 0.89 or more, its tree trunks, which also turn every way, 0.38 at most.
PIECE_SIZE_MAX = 0.2
SMALL_AREA_MIN = 0.75
# Built parts face a few ways and leaves every way: a clump has most of its area outside its three main directions.
DIRECTIONS = 3
DIRECTION_COS = 0.94
DIRECTION_SEEDS = 400
DIRECTED_AREA_MAX = 0.5
# Colour layers a clump may have, and the least CIELAB distance that is worth one more.
LAYERS_MAX = 3
LAYER_STEP = 30.0
LAYER_ROUNDS = 10
# Upright planes of a set.
UPRIGHT_CARDS = 2
# Samples per texel axis, the page side that holds the masks, and the most texels a mask can have in it.
SAMPLES = 4
PAGE_SIDE = 128
MASK_TEXELS = PAGE_SIDE - 2 * (1 << (CARD_MIP_LEVELS - 1))
# Ray steps between the colour layers of a plane while the cards are scored.
LAYER_GAP_STEPS = 4
# Most outline score a clump may lose to fewer sets: the middle of 0.032 to 0.042, between which no clump of a measured
# street changes.
SILHOUETTE_LOSS_MAX = 0.037
# Most texels of a quad that are lit.
LIT_TEXELS = 256


def directed_share(normals, area):
    """The share of `area` whose normals, either way round, lie near one of the few directions that hold the most."""
    left, held = area.astype(np.float64), 0.0
    seeds = normals[np.argsort(-area, kind="stable")[:DIRECTION_SEEDS]]
    near = np.abs(seeds @ normals.T) > DIRECTION_COS
    for _ in range(DIRECTIONS):
        sums = near @ left
        best = int(np.argmax(sums))
        held += sums[best]
        left[near[best]] = 0
    return held / area.sum() if area.sum() else 1.0


def is_clump(p, tris, piece):
    """Whether triangles `tris`, in connected pieces `piece`, are many small ones turned every way, most of their area
    open sheets: leaves have no inside, and small goods on a shelf do."""
    ids, local = np.unique(piece, return_inverse=True)
    if len(ids) < AGGREGATE_PIECES_MIN:
        return False
    corners = p[tris]
    low, high = np.full((len(ids), 3), np.inf), np.full((len(ids), 3), -np.inf)
    np.minimum.at(low, local, corners.min(axis=1))
    np.maximum.at(high, local, corners.max(axis=1))
    normals, area = face_normals(p, tris)
    size = np.linalg.norm(np.ptp(corners.reshape(-1, 3), axis=0))
    small = (np.linalg.norm(high - low, axis=1) < PIECE_SIZE_MAX * size)[local]
    if not area[small].sum() >= SMALL_AREA_MIN * area.sum() > 0 or directed_share(normals, area) >= DIRECTED_AREA_MAX:
        return False
    used, own = np.unique(tris, return_inverse=True)
    closed = closed_shells(p[used], own.reshape(-1, 3)) >= 0
    return bool(area[closed].sum() < area.sum() / 2)


def clump_rows(src, cards):
    """{material: {object: its triangles}} of the clumps the card settings leave to choose. The cut-out leaves of an
    object that holds a clump are one more."""
    chosen = {*cards.never, *cards.always}
    named = np.array([name in chosen for name in src.names])
    tested = alpha_tested(src.textures)
    rows = np.flatnonzero(~named[src.tri_m])
    _, part = np.unique(np.column_stack([src.tri_m[rows], src.tri_o[rows]]), axis=0, return_inverse=True)
    part = part.reshape(-1)
    many = np.bincount(part)[part] >= AGGREGATE_PIECES_MIN if len(rows) else np.zeros(0, bool)
    rows, part = rows[many], part[many]
    found = {}
    if not len(rows):
        return found
    piece = pieces(src.p, src.tri_v[rows], part)
    for mine in grouped_indices(part).values():
        own = rows[mine]
        if is_clump(src.p, src.tri_v[own], piece[mine]):
            found.setdefault(int(src.tri_m[own[0]]), {})[int(src.tri_o[own[0]])] = own
    owners = sorted({owner for clumps in found.values() for owner in clumps})
    leaves = np.flatnonzero((tested & ~named)[src.tri_m] & np.isin(src.tri_o, owners))
    for own in grouped_indices(src.tri_m[leaves] * len(src.object_names) + src.tri_o[leaves]).values():
        own = leaves[own]
        found.setdefault(int(src.tri_m[own[0]]), {})[int(src.tri_o[own[0]])] = own
    return found


def groups(src, cards, taken=None):
    """A card group per clump shape without a triangle in the mask `taken`: copies are rigid ones whose texture lies the
    same way."""
    from r3d.cards.decide import CardGroup

    for material, clumps in clump_rows(src, cards).items():
        if taken is not None:
            clumps = {owner: own for owner, own in clumps.items() if not taken[own].any()}
        if not clumps:
            continue
        rows = np.concatenate(list(clumps.values()))
        owners = src.tri_o[rows]
        objects = source_objects(src.p, src.tri_v[rows], src.tri_m[rows], owners,
                                 [str(i) for i in range(len(src.object_names))])
        if src.textures[material] is not None:
            objects = [replace(obj, corner_uvs=src.uv[src.tri_t[rows[mine]]])
                       for obj, mine in zip(objects, grouped_indices(owners).values(), strict=True)]
        for shape in match_instances(objects, texture_tolerance=1 / PAGE_MASK_SIDE):
            yield CardGroup(material, 0.0, shape.instances, clumps[int(shape.instances[0].object_name)], clump=True)


def colour_layers(colours, area):
    """The layer of each piece from its linear colour: a layer starts at the piece whose area and distance from the
    others' middles stand out most, while that distance is worth a layer."""
    from render.colour_maths import lab

    points = np.asarray(lab(np, np.clip(colours, 0, 1) ** (1 / LIGHT_GAMMA)))
    middles = np.average(points, axis=0, weights=area)[None]
    while True:
        for _ in range(LAYER_ROUNDS):
            apart = np.linalg.norm(points[:, None] - middles, axis=2)
            layer = apart.argmin(axis=1)
            middles = np.array([np.average(points[layer == k], axis=0, weights=area[layer == k])
                                if area[layer == k].sum() else middles[k] for k in range(len(middles))])
        nearest = np.linalg.norm(points[:, None] - middles, axis=2).min(axis=1)
        best = int(np.argmax(np.where(nearest >= LAYER_STEP, area * nearest ** 2, 0)))
        if len(middles) == LAYERS_MAX or nearest[best] < LAYER_STEP or not area[best]:
            return np.unique(layer, return_inverse=True)[1].reshape(-1)
        middles = np.concatenate([middles, points[best][None]])


def layer_masks(shares):
    """One mask per layer from its coverage (layers, height, width): as many texels in all as the layers cover, the
    fullest ones, split between them by area. The rarest layer picks its texels first."""
    cover = shares.sum(axis=0)
    count = int(round(cover.sum()))
    free = np.zeros(cover.size, bool)
    free[np.argsort(-cover.ravel(), kind="stable")[:count]] = True
    masks = np.zeros((len(shares), cover.size), bool)
    order = np.argsort(shares.sum(axis=(1, 2)), kind="stable")
    for layer in order[:-1]:
        wanted = int(round(shares[layer].sum()))
        texels = np.argsort(-np.where(free, shares[layer].ravel(), -1.0), kind="stable")[:wanted]
        texels = texels[free[texels] & (shares[layer].ravel()[texels] > 0)]
        masks[layer, texels] = True
        free[texels] = False
    masks[order[-1]] = free
    return masks.reshape(shares.shape)


class LayeredCards:
    """Bakes each plane of a clump as one quad per colour layer, for emit.bake_shape in place of CappedCards."""

    full = False

    def __init__(self, layer, part, texel):
        """`layer` is each source triangle's colour layer and `part` the set it is in; `texel` the smallest texel."""
        self.layer, self.part, self.texel = layer, part, texel
        self.queries = []

    def aim(self, source, keep_alpha):
        """Bake from `source`, a clump alone, each set by itself."""
        from r3d.light import AlphaTest
        from r3d.mesh_source import with_triangles
        from r3d.ray_query import RayQuery

        self.queries = []
        for k in range(int(self.part.max()) + 1):
            own = np.flatnonzero(self.part == k)
            one = with_triangles(source, source.tri_v[own], source.tri_t[own], source.tri_m[own])
            self.queries.append((RayQuery(one.p, one.tri_v, hit_filter=AlphaTest(one, keep_alpha)), self.layer[own]))

    def planes(self, points, area, bounds):
        """volume.crossed_cards over each set, their sides level and upright. `bounds` holds every triangle's corners."""
        from r3d.cards.volume import crossed_cards

        corners = bounds.reshape(-1, 3, 3)
        middles = np.array([corners[self.part == k].mean(axis=(0, 1)) for k in range(int(self.part.max()) + 1)])
        near = np.linalg.norm(points[:, None] - middles, axis=2).argmin(axis=1)
        cards = []
        for k in range(len(middles)):
            own, around = near == k, corners[self.part == k].reshape(-1, 3)
            for card in crossed_cards(points[own], area[own], around, upright=UPRIGHT_CARDS):
                a, b = plane_axes(card["n"])
                flat = np.column_stack([(around - card["c"]) @ a, (around - card["c"]) @ b])
                cards.append(dict(card, a=a, b=b, lo=flat.min(axis=0), hi=flat.max(axis=0), part=k))
        return cards

    def batch(self, selected):
        return [quad for card in selected for quad in self.bake(card)], 0

    def bake(self, card):
        query, own_layer = self.queries[card["part"]]
        texel = max((card["hi"] - card["lo"]).max() / MASK_TEXELS, self.texel)
        width, height = np.maximum(1, np.ceil((card["hi"] - card["lo"]) / texel - 1e-6)).astype(int)
        x, y = np.meshgrid((np.arange(width * SAMPLES) + 0.5) / SAMPLES, (np.arange(height * SAMPLES) + 0.5) / SAMPLES)
        flat = card["lo"] + np.column_stack([x.ravel(), y.ravel()]) * texel
        at = card["c"] + flat[:, :1] * card["a"] + flat[:, 1:] * card["b"]
        layers = int(self.layer.max()) + 1
        shares, colours = np.zeros((layers, height * width)), np.zeros((layers, height * width, 3))
        cell = y.astype(int).ravel() * width + x.astype(int).ravel()
        # The piece each texel shows from the front and from behind: a point of it and its normal there.
        spots, found = np.zeros((2, layers, height * width, 2, 3)), np.zeros((2, layers, height * width), bool)
        for view, (depth, side) in enumerate(((card["depth"][1], -1), (card["depth"][0], 1))):
            points, ray, tri = query.first_hit(at + depth * card["n"], np.tile(side * card["n"], (len(at), 1)))
            normals = face_normals(query.positions, query.tris[tri])[0]
            normals *= np.where(normals @ card["n"] * side > 0, -1, 1)[:, None]
            spots[view, own_layer[tri], cell[ray]] = np.stack([points, normals], axis=1)
            found[view, own_layer[tri], cell[ray]] = True
            rgb = query.hit_filter.rgba(tri, points)[:, :3]
            np.add.at(shares, (own_layer[tri], cell[ray]), 1)
            np.add.at(colours, (own_layer[tri], cell[ray]), rgb)
        whole = colours.sum(axis=1) / np.maximum(shares.sum(axis=1), 1)[:, None]
        colours = np.where(shares[..., None] > 0, colours / np.maximum(shares, 1)[..., None], whole[:, None])
        shares = (shares / (2 * SAMPLES ** 2)).reshape(layers, height, width)
        out = []
        rows = zip(layer_masks(shares), shares, colours.reshape(layers, height, width, 3))
        for layer, (mask, share, colour) in enumerate(rows):
            seen = np.flatnonzero(mask.ravel() & found[:, layer].any(axis=0))
            if not len(seen):
                continue
            ys, xs = np.nonzero(mask)
            box = slice(ys.min(), ys.max() + 1), slice(xs.min(), xs.max() + 1)
            quad = dict(card, layer=layer, lo=card["lo"] + texel * np.array([xs.min(), ys.min()]),
                        hi=card["lo"] + texel * np.array([xs.max() + 1, ys.max() + 1]))
            seen = seen[np.linspace(0, len(seen) - 1, min(len(seen), LIT_TEXELS)).astype(int)]
            views = [np.where(found[view, layer, seen, None, None], spots[view, layer, seen], spots[1 - view, layer, seen])
                     for view in range(2)]
            place = np.column_stack([(seen % width - xs.min() + 0.5) / np.ptp([*xs, xs.max() + 1]),
                                     (seen // width - ys.min() + 0.5) / np.ptp([*ys, ys.max() + 1])])
            quad["lit_at"] = place, np.stack(views)
            # A texel given to a layer that hardly shows there still weighs in with that layer's colour.
            out.append((quad, mask[box], colour[box], np.maximum(share[box], 1e-6)))
        return out


def sets(source, reach):
    """(the set of each triangle of `source`, a clump alone; the length of each split): its pieces, split in two with
    half their area on either side, across the longest side of their middles' box, while that is longer than `reach`."""
    piece = pieces(source.p, source.tri_v, np.zeros(len(source.tri_v), int))
    area = triangle_areas(source.p, source.tri_v)
    weight = np.bincount(piece, area)
    corners = source.p[source.tri_v].mean(axis=1)
    middles = np.column_stack([np.bincount(piece, area * along) for along in corners.T]) / np.maximum(weight, 1e-30)[:, None]
    part, waiting, count, lengths = np.zeros(len(weight), int), [np.arange(len(weight))], 0, []
    while waiting:
        own = waiting.pop()
        sides = np.ptp(middles[own], axis=0)
        if sides.max() <= reach:
            part[own] = count
            count += 1
            continue
        lengths.append(sides.max())
        order = own[np.argsort(middles[own, sides.argmax()], kind="stable")]
        half = np.clip(np.searchsorted(np.cumsum(weight[order]), weight[order].sum() / 2), 1, len(order) - 1)
        waiting += [order[half:], order[:half]]
    return part[piece], lengths


def coarser_sets(source, reach):
    """The sets of `source` no longer than `reach`, then with half as many each time by undoing the shortest splits."""
    while True:
        part, lengths = sets(source, reach)
        yield part
        if not lengths:
            return
        # No split is longer than the one it lies in, so a longer reach undoes whole branches.
        reach = sorted(lengths, reverse=True)[(len(lengths) + 1) // 2 - 1]


def coarsest_alike(splits, fit, passes):
    """fit(split)'s (shape, report) for the last of `splits`, finest first, whose cards pass, keep every copy and look
    about like the best so far. The first that does not ends the search."""
    splits = iter(splits)
    kept = fit(next(splits))
    if not passes(*kept):
        return kept
    best = kept[1]["silhouette"]
    for split in splits:
        shape, report = fit(split)
        if (not passes(shape, report) or report["silhouette"] < best - SILHOUETTE_LOSS_MAX
                or len(report["objects_kept"]) < len(kept[1]["objects_kept"])):
            break
        kept, best = (shape, report), max(best, report["silhouette"])
    return kept


def triangle_layers(source, triangles, points, area, colours):
    """Each triangle's colour layer, from surface samples `points` on `triangles` of `source`, a clump alone."""
    piece = pieces(source.p, source.tri_v, np.zeros(len(source.tri_v), int))
    count = piece.max() + 1
    weight = np.bincount(piece[triangles], area, count)
    mean = np.column_stack([np.bincount(piece[triangles], area * channel, count) for channel in colours.T])
    return colour_layers(mean / np.maximum(weight, 1e-30)[:, None], weight)[piece]


def with_unseen(kept, weights):
    """The copies `kept` by their fit and those no training view sees, whose view `weights` are all zero: nothing can
    be measured on them, and they are the same shape."""
    return [copy for copy, weight in weights.items() if copy in kept or not np.any(weight)] if kept else []


def apart(positions, copies):
    """The corners `positions` of a clump's quads, four each, with the colour layers of a plane moved off each other for
    tracing. A ray that passes a cut-out texel steps on past every quad in that same plane, and which quad it met first
    depends on the rest of the scene."""
    quads = np.array(positions, dtype=float).reshape(-1, 4, 3)
    reach = max(float(np.abs(copy.position).max()) for copy in copies) + float(np.abs(quads).max())
    step = LAYER_GAP_STEPS * max(STEP, STEP_RELATIVE * reach)
    normals = np.cross(quads[:, 1] - quads[:, 0], quads[:, 3] - quads[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), np.finfo(float).tiny)
    level = np.zeros(len(quads), int)
    for k in range(1, len(quads)):
        parallel = np.abs(normals[:k] @ normals[k]) > 1 - 1e-9
        level[k] = np.count_nonzero(parallel & (np.abs((quads[:k, 0] - quads[k, 0]) @ normals[k]) < step / 2))
    return (quads + (level * step)[:, None, None] * normals[:, None]).reshape(-1, 3)
