"""Bakes a lit mesh into the r3d_lit_mesh_t C data render/r3d_lit_mesh.h reads,
and reads such data back.

The triangles are cut into meshlets, compact clusters of a few dozen
triangles, under a tree over the meshlets' boxes. Positions are
quantized to int16 ticks and the result is checked against the format's
invariants before a byte is written. A mesh's triangles are put in a canonical
order first, so the same triangles always bake to the same bytes. With levels
of detail (lod/bake_levels.py) the meshlets are clusterlod's finest clusters,
and the coarser levels' clusters and group records come with them."""

import pathlib
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "device"))
import gfx_color  # noqa: E402  (path must be set up first)
from build.c_header import read_define  # noqa: E402
from r3d.mesh_asset import BLOB_HEADER, CLUSTER, LOD_NONE, NODE, TYPE, back_entries, back_runs  # noqa: E402
from r3d.geometry import distinct_corners, face_normals
from r3d.worker_pool import NULL_RECORDER
from r3d.meshopt import build_meshlets  # noqa: E402
from r3d import mesh_bundle
from r3d.import_settings import MESHLET_TRIANGLES
from r3d.cluster_tree import build_tree, flatten_tree, node_bounds  # noqa: E402

INT16_MAX = 32767
INDEX_DTYPE = np.dtype("<u2")
MAX_VERTICES = np.iinfo(INDEX_DTYPE).max
MAX_TRIANGLES = np.iinfo(INDEX_DTYPE).max
MAX_CLUSTERS = np.iinfo(INDEX_DTYPE).max
MAX_NODES = np.iinfo(INDEX_DTYPE).max
MAX_NODE_CHILDREN = 255
# Children of a node that is not a leaf, as the cull walk sorts them.
NODE_FANOUT = read_define(pathlib.Path(__file__).resolve().parents[2] / "main/render/r3d_lit_mesh.h",
                          "R3D_LIT_NODE_CHILDREN_MAX")
# Edges from the root to the deepest leaf the runtime's walk stack holds.
TREE_DEPTH_MAX = read_define(pathlib.Path(__file__).resolve().parents[2] / "main/render/r3d_lit_mesh.h",
                             "R3D_LIT_TREE_DEPTH_MAX")

LEAF_TRIANGLES = 320
# Channels of one colour: a front or a back one.
RGB_CHANNELS = 3
POSITION_SCALE = 8

# A bake welds positions closer than half an output tick (position_scale ticks per unit) into one vertex.
WELD_PER_TICK = 2


class MeshIndexLimit(AssertionError):
    """A baked mesh exceeds its index or offset fields."""


def quantised_colours(rgb):
    """Integer colour keys used to weld a lit mesh."""
    return None if rgb is None else np.clip(np.rint(rgb), 0, 255).astype(np.int64)


def weld_quantised(q, rgb, tris, double, face=None):
    """(q, rgb, tris, double, face): one vertex per position and colour, in
    order of position then colour, the triangles that collapsed dropped and the
    vertices nothing uses gone. A triangle collapses when two of its corners
    weld, or when it welds onto another one's vertices in the same winding and
    sidedness: the first of those stays. A seam, two vertices at one position
    with different colours, stays a seam. Without vertex colours (`rgb` None, a
    flat mesh) only the position counts; `face`, a colour per triangle, keeps
    the rows of the triangles that stayed."""
    key = q if rgb is None else np.concatenate([q, rgb], axis=1)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    t = inverse.reshape(-1)[tris]
    double = np.asarray(double)
    keep = np.flatnonzero((t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2]))
    _, once = np.unique(np.column_stack([turned(t[keep]), double[keep]]), axis=0, return_index=True)
    keep = keep[np.sort(once)]
    t, double = t[keep], double[keep]
    used, local = np.unique(t, return_inverse=True)
    return (q[first][used], None if rgb is None else rgb[first][used], local.reshape(-1, 3), double,
            None if face is None else np.asarray(face)[keep])


def turned(tris):
    """Each triangle turned to start at its smallest vertex, which keeps its winding."""
    start = np.argmin(tris, axis=1)
    rows = np.arange(len(tris))
    return np.stack([tris[rows, (start + k) % 3] for k in range(3)], axis=1).reshape(-1, 3)


def canonical_order(tris, double, face=None):
    """(tris, double, face): the triangles each turned to start at its
    smallest vertex, which keeps its winding, and sorted, so the order says
    nothing of where they came from. `face` follows its triangles."""
    tris = turned(tris)
    order = np.lexsort((tris[:, 2], tris[:, 1], tris[:, 0]))
    return tris[order], np.asarray(double)[order], None if face is None else np.asarray(face)[order]


def oriented(t):
    """A triangle's vertices turned to start at the smallest, which keeps the
    winding: the same key for a triangle however the meshlet builder turned it,
    and a different one for its back-to-back twin."""
    k = int(np.argmin(t))
    return (int(t[k]), int(t[(k + 1) % 3]), int(t[(k + 2) % 3]))


def local_vertices(tris):
    """(vertices, local tris): the vertices a triangle list uses in order of
    first use, and the triangles indexing that list."""
    unique, first, inverse = np.unique(tris.reshape(-1), return_index=True, return_inverse=True)
    order = np.argsort(first)
    rank = np.empty(len(unique), dtype=np.int64)
    rank[order] = np.arange(len(unique))
    return unique[order], rank[inverse].reshape(-1, 3)


def bake_lit_mesh(positions, rgb, tris, double, position_scale=POSITION_SCALE, leaf_triangles=LEAF_TRIANGLES,
                  meshlet_triangles=MESHLET_TRIANGLES, face_rgb=None, vertex_uvs=None, vertex_pages=None,
                  back_rgb=None, back_face_rgb=None, pictures_of=None, parts_of=None):
    """Bakes positions (model units), rgb (0..255 per vertex) and tris
    (counter-clockwise seen from the front, `double` one flag per triangle)
    into a SimpleNamespace holding pos, rgb, tris, clusters, nodes, the
    position_scale and face_colors. A cluster holds at most meshlet_triangles
    triangles of one sidedness; a tree leaf holds meshlets to leaf_triangles
    triangles. Given face_rgb, one 0..255 colour per triangle, the mesh is
    flat: rgb is None, vertices weld by position alone and face_colors holds
    the colours; otherwise face_colors is None. With neither input colour
    array, the mesh is colourless. back_rgb (beside rgb) and back_face_rgb
    (beside face_rgb) are what a double-sided triangle shows from behind,
    returned as back_rgb and back_face_colors; they weld and cut with the
    front colours. Six-channel rgb or face_rgb holds the back colours beside
    the front ones already (both_sides()). `pictures_of(mesh)` is its held_pages.Pictures: their triangles are
    clustered apart from the rest, no more to a cluster than it can draw. `parts_of` (source_charts.filling()) cuts
    the rest's clusters."""
    q = np.round(np.asarray(positions) * position_scale).astype(np.int64)
    flat = face_rgb is not None
    front = face_rgb if flat else rgb
    both = None if front is None else both_sides(front, back_face_rgb if flat else back_rgb)
    sided = both is not None and np.shape(both)[1] > RGB_CHANNELS
    both = None if both is None else quantised_colours(both)
    col, face = (None, both) if flat else (both, None)
    assert not flat or len(face) == len(tris), "a flat bake needs one face colour per triangle"
    channels = 0 if col is None else col.shape[1]
    if vertex_uvs is not None:
        keys = np.column_stack([np.empty((len(q), 0)) if col is None else col, vertex_uvs, vertex_pages])
        q, keys, tris, double, face = weld_quantised(q, keys, np.asarray(tris, dtype=np.int64), double, face)
        col = keys[:, :channels] if channels else None
        vertex_uvs, vertex_pages = keys[:, channels:channels + 2], keys[:, -1].astype(int)
    else:
        q, col, tris, double, face = weld_quantised(q, col, np.asarray(tris, dtype=np.int64), double, face)
    tris, double, face = canonical_order(tris, double, face)
    if vertex_uvs is None:
        if pictures_of is None:
            entries = parted(meshlet_entries(q, tris, double, face, meshlet_triangles), q / position_scale, parts_of)
        else:
            paged = pictures_of(SimpleNamespace(pos=q, tris=tris)).page >= 0
            rest, pictures = (meshlet_entries(q, tris[own], double[own], None if face is None else face[own],
                                              meshlet_triangles) for own in (~paged, paged))
            entries = parted(rest, q / position_scale, parts_of) + [part for entry in pictures for part in
                              _drawable(entry, pictures_of(SimpleNamespace(pos=q, tris=entry["tris"])), q)]
    else:
        pages = vertex_pages[tris]
        if np.any(pages != pages[:, :1]):
            raise ValueError("a card triangle spans texture pages")
        entries = []
        for page in np.unique(pages):
            keep = pages[:, 0] == page
            part = meshlet_entries(q, tris[keep], double[keep], None if face is None else face[keep], meshlet_triangles)
            for entry in part:
                entry["page"] = int(page)
            entries.extend(part)
    return split_back(assemble(q, col, entries, position_scale, leaf_triangles, vertex_uvs=vertex_uvs), sided)


def both_sides(front, back):
    """Front colours with the back ones beside them as more channels, so the two weld and cut as one."""
    return front if back is None else np.concatenate([np.asarray(front), np.asarray(back)], axis=1)


def split_back(mesh, back):
    """`mesh` with the back half of its colour channels (both_sides()) moved to back_rgb or back_face_colors."""
    mesh.back_rgb = mesh.back_face_colors = None
    if back:
        if mesh.rgb is not None:
            mesh.rgb, mesh.back_rgb = mesh.rgb[:, :RGB_CHANNELS], mesh.rgb[:, RGB_CHANNELS:]
        if mesh.face_colors is not None:
            mesh.face_colors, mesh.back_face_colors = (mesh.face_colors[:, :RGB_CHANNELS],
                                                       mesh.face_colors[:, RGB_CHANNELS:])
    return mesh


def back_firsts(clusters, per_vertex):
    """Each cluster's back_first: a double-sided one's first entry in the back colours, one per vertex
    (`per_vertex`) or per triangle, the double-sided clusters' runs tiling them in order; 0 for the rest."""
    return [back_first for _, _, back_first in back_runs(clusters, per_vertex)]


def back_rows(clusters, colours, per_vertex):
    """The rows of `colours` (one per vertex, or per triangle) the double-sided clusters hold, in cluster order."""
    runs = [colours[first:first + count] for first, count, _ in back_runs(clusters, per_vertex) if count]
    return np.concatenate(runs) if runs else colours[:0]


def filled_back(clusters, front, rows, per_vertex):
    """Back colours as long as `front`, back_rows()'s inverse: `rows` where a double-sided cluster holds them, the
    front colours elsewhere, which a single-sided triangle never shows from behind."""
    full = np.array(front, copy=True)
    for first, count, back_first in back_runs(clusters, per_vertex):
        full[first:first + count] = rows[back_first:back_first + count]
    return full


def meshlet_entries(q, tris, double, face, meshlet_triangles):
    """The clusters of welded triangles in canonical order: meshlets of one
    sidedness each, as dicts of "double", "tris" (indices into q) and "face"
    (their colours, None unless flat)."""
    entries = []
    for is_double in (0, 1):
        member = double == is_double
        members = tris[member]
        if len(members):
            colours = {oriented(t): c for t, c in zip(members, face[member])} if face is not None else None
            assert colours is None or len(colours) == len(members), "two triangles repeat one winding of the same vertices"
            entries += [{"double": is_double, "tris": t,
                         "face": None if colours is None else np.array([colours[oriented(x)] for x in t])}
                        for t in build_meshlets(q, members, meshlet_triangles)]
    return entries


def parted(entries, points, parts_of):
    """The clusters `entries` over `points`, each in the parts `parts_of` cuts it into, or as they are without one."""
    if parts_of is None:
        return entries
    return [part for entry, parts in zip(entries, parts_of(points, [entry["tris"] for entry in entries]), strict=True)
            for part in _cut(entry, parts)]


def _cut(entry, parts):
    return [dict(entry, tris=entry["tris"][rows], face=None if entry["face"] is None else entry["face"][rows])
            for rows in parts]


def _drawable(entry, pictures, q):
    """The cluster `entry` of picture triangles over the ticks `q`, in parts whose charts draw every triangle that spans
    an area. `pictures` is its held_pages.Pictures."""
    from r3d.texture.source_charts import chart_parts

    area = face_normals(q, entry["tris"])[1]
    return _cut(entry, chart_parts(entry["tris"], pictures.page, pictures.uv, area, 0, page_sides=pictures.sides,
                                    first_page=0))


def assemble(q, col, entries, position_scale, leaf_triangles, groups=None, vertex_uvs=None):
    """The baked mesh of clusters cut by any means: a surface-area tree over
    the finest clusters' boxes, the coarse ones in runs under their own nodes,
    each cluster owning its vertices, checked against the format.
    With `groups`, each entry's "own" and "parent" become the cluster's
    group pair. `entry_order` names the entry each laid-out cluster came from."""
    for e in entries:
        e["box"] = box_of(q, e["tris"])
    lo = np.array([e["box"][0] for e in entries])
    hi = np.array([e["box"][1] for e in entries])
    weights = np.array([len(e["tris"]) for e in entries])

    coarse = np.array([groups is not None and e["own"] != LOD_NONE for e in entries], dtype=bool)

    def tree(items):
        # two_trees() adds a root above the finest tree, which costs one level of the depth limit.
        root = build_tree(lo[items], hi[items], weights[items], leaf_triangles, MAX_NODE_CHILDREN, NODE_FANOUT,
                          TREE_DEPTH_MAX - int(coarse.any()))
        order, nodes = flatten_tree(root)
        return [int(items[i]) for i in order], nodes

    if coarse.any():
        by_own = sorted(np.flatnonzero(coarse), key=lambda i: entries[i]["own"])
        order, nodes = two_trees(*tree(np.flatnonzero(~coarse)), *run_tree(by_own, weights, leaf_triangles))
    else:
        order, nodes = tree(np.arange(len(entries)))

    out = SimpleNamespace(position_scale=position_scale)
    ordered = [entries[i] for i in order]
    out.pos, out.rgb, out.tris, out.clusters, out.face_colors = lay_out(q, col, ordered)
    if vertex_uvs is not None:
        out.vertex_uvs = np.concatenate([vertex_uvs[local_vertices(e["tris"])[0]] for e in ordered])
        out.page_of_cluster = [e["page"] for e in ordered]
    node_bounds(nodes, out.clusters)
    out.nodes = nodes
    out.entry_order = order
    out.lod = None if groups is None else [(e["own"], e["parent"]) for e in ordered]
    out.groups = None if groups is None else with_saves(out.lod, np.asarray(groups, dtype=np.int64).reshape(-1, 5),
                                                         out.clusters)
    try:
        validate(out.pos, out.rgb, out.tris, out.clusters, out.nodes, out.face_colors)
    except MeshIndexLimit as error:
        error.mesh = out
        raise
    validate_levels(out.lod, out.groups, out.clusters)
    return out


def run_tree(items, weights, leaf_weight):
    """(order, nodes): `items` kept in their order, under leaves of
    consecutive items up to `leaf_weight` (and MAX_NODE_CHILDREN items), and
    those under nodes of up to NODE_FANOUT children, breadth first."""
    leaves, start, weight = [], 0, 0
    for i, item in enumerate(items):
        if i > start and (weight + weights[item] > leaf_weight or i - start == MAX_NODE_CHILDREN):
            leaves.append({"leaf": True, "first": start, "count": i - start})
            start, weight = i, 0
        weight += weights[item]
    leaves.append({"leaf": True, "first": start, "count": len(items) - start})
    level = leaves
    while len(level) > 1:
        level = [{"leaf": False, "children": level[i:i + NODE_FANOUT]} for i in range(0, len(level), NODE_FANOUT)]
    queue, nodes = [level[0]], []
    for node in queue:
        if node["leaf"]:
            nodes.append(node)
        else:
            nodes.append({"leaf": False, "first": len(queue), "count": len(node["children"])})
            queue.extend(node["children"])
    return [int(i) for i in items], nodes


def two_trees(finest_order, finest_nodes, coarse_order, coarse_nodes):
    """One tree whose root's first child is the finest clusters' tree and its
    second the coarse clusters', in the order of the group simplified into
    each: the cull walks the first, then takes the coarse clusters of the
    picked cut straight from their groups (r3d_lit_mesh_finest_root()). Each
    tree keeps its own node order after the two roots, and its clusters stay
    one run."""
    finest_count = len(finest_nodes)

    def placed(node, nodes_at, items_at):
        if node["leaf"]:
            return dict(node, first=node["first"] + items_at)
        return dict(node, first=nodes_at(node["first"]))

    def finest_at(j):
        return 1 if j == 0 else 2 + j

    def coarse_at(k):
        return 2 if k == 0 else finest_count + 1 + k

    root = {"leaf": False, "first": 1, "count": 2}
    finest = [placed(n, finest_at, 0) for n in finest_nodes]
    coarse = [placed(n, coarse_at, len(finest_order)) for n in coarse_nodes]
    return finest_order + coarse_order, [root, finest[0], coarse[0], *finest[1:], *coarse[1:]]


def box_of(q, tris):
    p = q[np.unique(tris.reshape(-1))]
    return p.min(axis=0), p.max(axis=0)


def lay_out(q, col, entries):
    """The vertex, colour and triangle arrays of a run of clusters, each
    owning the vertices its triangles use, and the cluster rows over them.
    Absent colour arrays stay absent."""
    flat = entries[0]["face"] is not None
    pos, rgb, tris, clusters, face = [], [], [], [], []
    vbase = tbase = 0
    for e in entries:
        used, local = local_vertices(e["tris"])
        pos.append(q[used])
        tris.append(local + vbase)
        if flat:
            face.append(e["face"])
        elif col is not None:
            rgb.append(col[used])
        clusters.append((vbase, len(used), tbase, len(local), e["box"][0], e["box"][1], bool(e["double"])))
        vbase += len(used)
        tbase += len(local)
    return (np.concatenate(pos), np.concatenate(rgb) if rgb else None, np.concatenate(tris), clusters,
            np.concatenate(face) if flat else None)


def validate(pos, rgb, tris, clusters, nodes, face_colors=None):
    if len(pos) > MAX_VERTICES or len(tris) > MAX_TRIANGLES:
        raise MeshIndexLimit(f"{len(pos)} vertices (limit {MAX_VERTICES}), "
                             f"{len(tris)} triangles (limit {MAX_TRIANGLES}) exceed uint16 mesh fields")
    if len(clusters) > MAX_CLUSTERS or len(nodes) > MAX_NODES:
        raise MeshIndexLimit(f"{len(clusters)} clusters (limit {MAX_CLUSTERS}), "
                             f"{len(nodes)} nodes (limit {MAX_NODES}) exceed uint16 offsets")
    assert np.abs(pos).max() <= INT16_MAX, "a position does not fit int16"
    assert face_colors is None or rgb is None, "vertex colours or face colours, never both"
    colours = rgb if rgb is not None else face_colors
    if colours is not None:
        assert colours.min() >= 0 and colours.max() <= 255
        assert len(colours) == (len(pos) if rgb is not None else len(tris))
    assert tris.min() >= 0 and tris.max() < len(pos)
    assert np.all(distinct_corners(tris))
    next_v = next_t = 0
    for vbase, vcount, tbase, tcount, lo, hi, _ in clusters:
        assert vbase == next_v and tbase == next_t, "clusters must tile both arrays in order"
        ct = tris[tbase : tbase + tcount]
        assert ct.min() >= vbase and ct.max() < vbase + vcount, "a triangle reaches outside its cluster"
        cp = pos[vbase : vbase + vcount]
        assert np.all(cp >= lo) and np.all(cp <= hi)
        next_v, next_t = vbase + vcount, tbase + tcount
    assert next_v == len(pos) and next_t == len(tris)
    reached = np.zeros(len(clusters), dtype=np.int64)
    stack = [(0, 0)]
    while stack:
        index, depth = stack.pop()
        node = nodes[index]
        assert node["count"] <= MAX_NODE_CHILDREN
        assert depth <= TREE_DEPTH_MAX, "the tree is deeper than the runtime walks"
        if node["leaf"]:
            reached[node["first"] : node["first"] + node["count"]] += 1
        else:
            stack.extend((child, depth + 1) for child in range(node["first"], node["first"] + node["count"]))
    assert np.all(reached == 1), "every cluster must hang off exactly one leaf"


def with_saves(lod, groups, clusters):
    """Group rows (centre, radius, error) with each one's saves column
    (lod_asset.group_saves()) from the clusters' triangle counts."""
    from r3d import lod_asset
    saves = lod_asset.group_saves(lod, [c[3] for c in clusters], len(groups))
    return np.column_stack([groups, np.asarray(saves, dtype=np.int64)])


def validate_levels(lod, groups, clusters):
    """Check the level records with their entry-format owner, each group's
    saves among them."""
    from r3d import lod_asset
    if lod is None:
        assert groups is None
    else:
        assert len(lod) == len(clusters)
        assert np.array_equal(np.asarray(groups)[:, 5], lod_asset.group_saves(lod, [c[3] for c in clusters],
                                                                               len(groups))), "group saves are stale"
        lod_asset.encode(lod, groups)


def build_lit_mesh(positions, rgb, tris, double, recorder=None, colourless=False, mesh_builder=bake_lit_mesh, **options):
    """The baked mesh main/render/r3d_lit_mesh.h reads. positions are model units, rgb 0..255 per
    vertex (None for a flat mesh), tris counter-clockwise seen from the front, double one flag per
    triangle; options, face_rgb among them, go to bake_lit_mesh. With colourless, colour columns are
    weld keys returned in colour_keys or face_keys, and the mesh holds neither colour array. A bundle
    builds each of its meshes here, so the meshlets step sums over them."""
    recorder = NULL_RECORDER if recorder is None else recorder
    with recorder.step("meshlets", len(tris), summed=True) as step:
        mesh = mesh_builder(positions, rgb, tris, double, **options)
        step["triangles_out"] = len(mesh.tris)
    if colourless:
        mesh.colour_keys = None if mesh.rgb is None else both_sides(mesh.rgb, mesh.back_rgb)
        mesh.face_keys = None if mesh.face_colors is None else both_sides(mesh.face_colors, mesh.back_face_colors)
        mesh.rgb = mesh.face_colors = mesh.back_rgb = mesh.back_face_colors = None
    return mesh


def with_pages_apart(source, pictures_of):
    """`source`'s finest clusters as a mesh with those on pictures at its end, page by page, so a split leaves each page
    in one part while they all fit in one. `pictures_of(mesh)` is its held_pages.Pictures."""
    clusters = [cluster for cluster, keep in zip(source.clusters, finest(source)) if keep]
    page = pictures_of(source).page
    own = [page[c[2]:c[2] + c[3]].max() for c in clusters]
    order = np.argsort(own, kind="stable")

    moved, vertices, faces, tris, vb, tb = [], [], [], [], 0, 0
    for k in order:
        first_v, vc, first_t, tc, *rest = clusters[k]
        moved.append((vb, vc, tb, tc, *rest))
        vertices.append(np.arange(first_v, first_v + vc))
        faces.append(np.arange(first_t, first_t + tc))
        tris.append(np.asarray(source.tris[first_t:first_t + tc]) - first_v + vb)
        vb, tb = vb + vc, tb + tc
    vertices, faces = np.concatenate(vertices), np.concatenate(faces)
    result = SimpleNamespace(position_scale=source.position_scale, clusters=moved, lod=None, tris=np.concatenate(tris))
    for names, rows in ((("pos", "rgb", "back_rgb"), vertices), (("face_colors", "back_face_colors"), faces)):
        for field in names:
            value = getattr(source, field, None)
            setattr(result, field, None if value is None else value[rows])
    return result


def rest_bundle_entries(name, positions, rgb, tris, double, recorder=None, morph=None, pictures_of=None, **options):
    """Build the rest bundle entries and return the joined mesh for offline use. `pictures_of` is
    with_pages_apart()'s."""
    recorder = NULL_RECORDER if recorder is None else recorder
    if pictures_of is not None:
        options["pictures_of"] = pictures_of
    with recorder.step("meshlets", len(tris), summed=True) as step:
        try:
            meshes = [build_lit_mesh(positions, rgb, tris, double, **options)]
        except MeshIndexLimit as error:
            source = error.mesh if pictures_of is None else with_pages_apart(error.mesh, pictures_of)
            clusters = [cluster for cluster, keep in zip(source.clusters, finest(source)) if keep]

            def build_range(first, end):
                vb, _, tb, *_ = clusters[first]
                last_vb, vc, last_tb, tc, *_ = clusters[end - 1]
                vertices = slice(vb, last_vb + vc)
                faces = slice(tb, last_tb + tc)
                part_clusters = clusters[first:end]
                sides = np.repeat([c[-1] for c in part_clusters], [c[3] for c in part_clusters])
                back, back_face = getattr(source, "back_rgb", None), getattr(source, "back_face_colors", None)
                part_options = dict(options, face_rgb=None if source.face_colors is None else source.face_colors[faces],
                                    back_rgb=None if back is None else back[vertices],
                                    back_face_rgb=None if back_face is None else back_face[faces])
                if hasattr(source, "vertex_uvs"):
                    part_options.update(vertex_uvs=source.vertex_uvs[vertices],
                                        vertex_pages=np.repeat(source.page_of_cluster[first:end],
                                                               [c[1] for c in part_clusters]))
                try:
                    return [build_lit_mesh(source.pos[vertices] / source.position_scale,
                                           None if source.rgb is None else source.rgb[vertices],
                                           source.tris[faces] - vb, sides, **part_options)]
                except MeshIndexLimit:
                    if end - first == 1:
                        raise
                    return bisect(first, end)

            def bisect(first, end):
                # Halve the range in the original tree's cluster order to keep nearby faces together.
                middle = (first + end) // 2
                return build_range(first, middle) + build_range(middle, end)

            if len(clusters) < 2:
                raise
            meshes = bisect(0, len(clusters))
        step["triangles_out"] = sum(len(mesh.tris) for mesh in meshes)
    entries = [row for index, mesh in enumerate(meshes)
               for row in bundle_entries(mesh_bundle.part_name(name, index), mesh, morph)]
    return entries, join_rest_meshes(meshes)


def write_lit_mesh(out_dir, name, positions, rgb, tris, double, recorder=None, morph=None, **options):
    """build_lit_mesh's mesh written alone as <name>.bundle into out_dir, with `morph` its morph targets
    too (bundle_entries); returns the mesh."""
    recorder = NULL_RECORDER if recorder is None else recorder
    entries, mesh = rest_bundle_entries(name, positions, rgb, tris, double, recorder, morph, **options)
    with recorder.step("write", len(mesh.tris)):
        (pathlib.Path(out_dir) / f"{name}{mesh_bundle.SUFFIX}").write_bytes(
            mesh_bundle.encode(entries, []))
    return mesh


def panel_colour(rgb):
    """The panel's RGB565 with its bytes swapped, what RGB565BE(0xRRGGBB) gives."""
    c = np.asarray(rgb, dtype=np.int64)
    return gfx_color.swap(gfx_color.rgb565(c[:, 0], c[:, 1], c[:, 2])).astype("<u2")


def rgb888(panel):
    """The 0..255 channels a panel colour stands for, with the low bits
    refilled from the high ones so panel_colour() returns the same value."""
    return np.stack(gfx_color.rgb888_of_rgb565(gfx_color.swap(np.asarray(panel, dtype=np.int64))), axis=1)


def mesh_blob(mesh):
    """The entry's bytes for a baked mesh: BLOB_HEADER, then each array at an
    offset from the entry's first byte, in the layouts r3d_lit_mesh.h's
    structs have. A double-sided cluster's back colours run from its
    back_first, counted in the mesh's colours or colour keys: per vertex, or
    per triangle for a flat mesh."""
    per_vertex = mesh.face_colors is None and getattr(mesh, "face_keys", None) is None
    firsts = back_firsts(mesh.clusters, per_vertex)
    back_rgb, back_face = mesh.back_rgb, mesh.back_face_colors
    if back_rgb is not None:
        back = np.asarray(back_rows(mesh.clusters, back_rgb, True), dtype="u1").tobytes()
    else:
        back = b"" if back_face is None else panel_colour(back_rows(mesh.clusters, back_face, False)).tobytes()
    arrays = [
        ("positions", np.asarray(mesh.pos, dtype="<i2").tobytes()),
        ("colors", b"" if mesh.rgb is None else np.asarray(mesh.rgb, dtype="u1").tobytes()),
        ("triangles", np.asarray(mesh.tris, dtype=INDEX_DTYPE).tobytes()),
        ("clusters", b"".join(CLUSTER.pack(vb, vc, tb, tc, *lo, *hi, int(dbl), first)
                              for (vb, vc, tb, tc, lo, hi, dbl), first in zip(mesh.clusters, firsts))),
        ("nodes", b"".join(NODE.pack(*n["lo"], *n["hi"], n["first"], n["count"], int(n["leaf"])) for n in mesh.nodes)),
        ("face_colors", b"" if mesh.face_colors is None else panel_colour(mesh.face_colors).tobytes()),
        ("back_colors", back),
    ]
    offsets, body, at = {}, b"", BLOB_HEADER.size
    for key, data in arrays:
        offsets[key] = at if data else 0
        body += data + bytes(-len(data) % 4)
        at += len(data) + (-len(data) % 4)
    head = BLOB_HEADER.pack(len(mesh.pos), len(mesh.tris), len(mesh.clusters), len(mesh.nodes), mesh.position_scale,
                            *(offsets[key] for key, _ in arrays))
    return head + body


def morph_targets(pos, clusters, entry):
    """Each row's target in ticks as LMOR `entry` decodes it: its position plus
    its delta times its cluster's step."""
    from r3d import morph_asset
    shifts, deltas, _ = morph_asset.decode(entry)
    deltas = np.asarray(deltas, dtype=np.int64).reshape(-1, morph_asset.AXES)
    target = np.asarray(pos, dtype=np.int64).copy()
    for (first, count, *_), shift in zip(clusters, shifts):
        target[first:first + count] += deltas[first:first + count] << shift
    return target


def cover_targets(mesh, entry):
    """Grows `mesh`'s cluster and node boxes, in place, to hold the targets of
    LMOR `entry` too, so a cull by those boxes keeps every cluster however far
    it morphs. Returns whether a box grew."""
    from r3d.cluster_tree import node_bounds
    target = morph_targets(mesh.pos, mesh.clusters, entry)
    grown = False
    for c, (first, count, tb, tc, lo, hi, double) in enumerate(mesh.clusters):
        rows = target[first:first + count]
        if not len(rows):
            continue
        new_lo, new_hi = np.minimum(lo, rows.min(axis=0)), np.maximum(hi, rows.max(axis=0))
        if np.any(new_lo != lo) or np.any(new_hi != hi):
            mesh.clusters[c] = (first, count, tb, tc, new_lo, new_hi, double)
            grown = True
    if grown:
        node_bounds(mesh.nodes, mesh.clusters)
    return grown


def morph_deltas(pos, target, clusters, parents):
    """(shift per cluster, int8 delta per row): the least shift that fits the
    largest move of every cluster under one parent group in an int8, and each
    move rounded to it. Clusters under one parent share their shift, so rows
    they share land on one target."""
    from r3d import morph_asset
    move = np.asarray(target, dtype=np.int64) - np.asarray(pos, dtype=np.int64)
    reach = {}
    for (first, count, *_), parent in zip(clusters, parents):
        reach[parent] = max(reach.get(parent, 0), int(np.abs(move[first:first + count]).max(initial=0)))
    shifts, deltas = [], np.zeros_like(move)
    for (first, count, *_), parent in zip(clusters, parents):
        shift = 0
        while (reach[parent] + (1 << shift >> 1)) >> shift > morph_asset.DELTA_MAX:
            shift += 1
        half = (1 << shift) >> 1
        deltas[first:first + count] = np.clip(np.floor_divide(move[first:first + count] + half, 1 << shift),
                                              morph_asset.DELTA_MIN, morph_asset.DELTA_MAX)
        shifts.append(shift)
    return shifts, deltas


def lod_blob(mesh):
    """The sibling LLOD bytes, or None for a mesh without levels."""
    from r3d import lod_asset
    return None if mesh.lod is None else lod_asset.encode(mesh.lod, mesh.groups)


def bundle_entries(name, mesh, morph=None):
    """A bundle's entries for one assembled mesh: its LMSH, with levels its LLOD sibling, and with `morph`
    (lod/morph.py's morph_blob) its LMOR sibling too; then the LMSH's boxes hold the targets too
    (cover_targets). Passed in, so the stages that read meshes do not key on the morph code."""
    from r3d import lod_asset, morph_asset
    blob = mesh_blob(mesh)
    levels = lod_blob(mesh)
    extra = []
    if levels is not None:
        extra.append((lod_asset.name_for_mesh(name), lod_asset.TYPE, levels))
        if morph is not None:
            targets = morph(blob, levels)
            if cover_targets(mesh, targets):
                blob = mesh_blob(mesh)
            extra.append((morph_asset.name_for_mesh(name), morph_asset.TYPE, targets))
    return [(name, TYPE, blob)] + extra


def read_bundle_mesh(entries, name):
    """A bundle mesh read together with its optional LLOD sibling."""
    from r3d import lod_asset
    blobs = {key: blob for key, _, blob in entries}
    return read_lit_mesh(blobs[name], blobs.get(lod_asset.name_for_mesh(name)))


def join_rest_meshes(meshes):
    """Join part arrays, rebasing triangle, cluster, node and LOD references for offline readers."""
    if len(meshes) == 1:
        return meshes[0]
    scale = meshes[0].position_scale
    nodes = [dict(first=1, count=len(meshes), leaf=False)] + [None] * len(meshes)
    clusters, triangles, lod, groups = [], [], [], []
    vbase = tbase = group_base = 0
    for index, mesh in enumerate(meshes, 1):
        assert mesh.position_scale == scale, "rest parts must share a position scale"
        cluster_base = len(clusters)
        triangles.append(mesh.tris + vbase)
        clusters.extend((vb + vbase, vc, tb + tbase, tc, lo, hi, double)
                        for vb, vc, tb, tc, lo, hi, double in mesh.clusters)
        rebased = [dict(node, first=node["first"] + (cluster_base if node["leaf"] else len(nodes) - 1))
                   for node in mesh.nodes]
        nodes[index] = rebased[0]
        nodes.extend(rebased[1:])
        if mesh.lod is None:
            lod.extend([(LOD_NONE, LOD_NONE)] * len(mesh.clusters))
        else:
            lod.extend(tuple(group + group_base if group != LOD_NONE else LOD_NONE for group in pair)
                       for pair in mesh.lod)
            groups.append(mesh.groups)
            group_base += len(mesh.groups)
        vbase += len(mesh.pos)
        tbase += len(mesh.tris)
    node_bounds(nodes, clusters)

    def joined(key):
        columns = [getattr(mesh, key) for mesh in meshes]
        return None if columns[0] is None else np.concatenate(columns)

    combined = SimpleNamespace(position_scale=scale, pos=joined("pos"), tris=np.concatenate(triangles),
                               rgb=joined("rgb"), face_colors=joined("face_colors"), clusters=clusters, nodes=nodes,
                               lod=lod if groups else None, groups=np.concatenate(groups) if groups else None)
    for front, back in (("rgb", "back_rgb"), ("face_colors", "back_face_colors")):
        columns = [getattr(mesh, back) for mesh in meshes]
        colours = [getattr(mesh, front) if column is None else column for mesh, column in zip(meshes, columns)]
        setattr(combined, back, np.concatenate(colours) if any(column is not None for column in columns) else None)
    if hasattr(meshes[0], "vertex_uvs"):
        combined.vertex_uvs = joined("vertex_uvs")
        combined.page_of_cluster = [page for mesh in meshes for page in mesh.page_of_cluster]
    if hasattr(meshes[0], "colour_keys"):
        combined.colour_keys, combined.face_keys = joined("colour_keys"), joined("face_keys")
    return combined


def read_rest_mesh(entries, copies):
    """Read the complete rest, including all of its parts."""
    names = mesh_bundle.rest_parts(entries, copies)
    return join_rest_meshes([read_bundle_mesh(entries, name) for name in names])


def read_lit_mesh(path, levels=None):
    """Reads a <name>.bundle back into what bake_lit_mesh returns."""
    if not isinstance(path, (bytes, bytearray)):
        entries, copies = mesh_bundle.decode(pathlib.Path(path).read_bytes())
        return read_rest_mesh(entries, copies)
    blob = path
    vertices, triangles, clusters, nodes, scale, *at = BLOB_HEADER.unpack_from(blob)
    pos_at, col_at, tri_at, cl_at, node_at, face_at, back_at = at

    def array(offset, dtype, count):
        return np.frombuffer(blob, dtype=dtype, count=count, offset=offset).astype(np.int64)

    mesh = SimpleNamespace(position_scale=scale)
    mesh.pos = array(pos_at, "<i2", vertices * 3).reshape(-1, 3)
    mesh.rgb = array(col_at, "u1", vertices * 3).reshape(-1, 3) if col_at else None
    mesh.face_colors = rgb888(array(face_at, "<u2", triangles)) if face_at else None
    mesh.tris = array(tri_at, INDEX_DTYPE, triangles * 3).reshape(-1, 3)
    mesh.clusters = []
    for i in range(clusters):
        vb, vc, tb, tc, *box, dbl, _ = CLUSTER.unpack_from(blob, cl_at + i * CLUSTER.size)
        mesh.clusters.append((vb, vc, tb, tc, np.array(box[:3]), np.array(box[3:]), bool(dbl)))
    mesh.back_rgb = mesh.back_face_colors = None
    if back_at:
        per_vertex = not face_at
        count = back_entries(blob, per_vertex)
        rows = (array(back_at, "u1", count * 3).reshape(-1, 3) if per_vertex
                else rgb888(array(back_at, "<u2", count)))
        full = filled_back(mesh.clusters, mesh.rgb if per_vertex else mesh.face_colors, rows, per_vertex)
        if per_vertex:
            mesh.back_rgb = full
        else:
            mesh.back_face_colors = full
    mesh.nodes = []
    for i in range(nodes):
        *box, first, count, leaf = NODE.unpack_from(blob, node_at + i * NODE.size)
        mesh.nodes.append({"lo": np.array(box[:3]), "hi": np.array(box[3:]), "first": first, "count": count, "leaf": bool(leaf)})
    mesh.lod = mesh.groups = None
    if levels is not None:
        from r3d import lod_asset
        lod_asset.validate_mesh(levels, blob)
        mesh.lod, groups = lod_asset.decode(levels)
        mesh.groups = np.asarray(groups, dtype=np.int64)
        validate_levels(mesh.lod, mesh.groups, mesh.clusters)
    return mesh


def finest(mesh):
    """Whether each cluster of a read mesh is on its finest level."""
    if mesh.lod is None:
        return np.ones(len(mesh.clusters), dtype=bool)
    return np.array([own == LOD_NONE for own, _ in mesh.lod], dtype=bool)


def drawn_at_error(own, group, tau):
    """Select clusters at a tolerance in the same units as their errors."""
    return (own <= tau) & ((tau < group) | np.isinf(group))


def object_cuts(mesh):
    """Cluster masks in increasing error order, with deeper groups taking precedence at a tie."""
    if mesh.lod is None:
        return (finest(mesh),)
    groups = range(len(mesh.groups))
    _, _, _, radii, errors, _ = np.asarray(mesh.groups).T
    parents = [[] for _ in groups]
    for own, parent in mesh.lod:
        if own != LOD_NONE and parent != LOD_NONE:
            parents[own].append(parent)
    depths = [0] * len(groups)
    # LLOD enclosure guarantees that every parent has a strictly larger radius.
    for group in sorted(groups, key=radii.__getitem__, reverse=True):
        depths[group] = 1 + max((depths[parent] for parent in parents[group]), default=-1)
    order = sorted(groups, key=lambda group: (errors[group], -depths[group]))
    ranks = np.empty(len(groups) + 1, dtype=int)
    ranks[order] = np.arange(1, len(groups) + 1)
    ranks[-1] = len(groups) + 1
    own, parent = np.asarray(mesh.lod).T
    own_rank = np.where(own == LOD_NONE, 0, ranks[np.where(own == LOD_NONE, -1, own)])
    parent_rank = ranks[np.where(parent == LOD_NONE, -1, parent)]
    return tuple(drawn_at_error(own_rank, parent_rank, rank) for rank in range(len(groups) + 1))


def cut_count(mesh, shown):
    """The triangle count of a read mesh's clusters a cut mask shows."""
    return int(sum(cluster[3] for cluster, drawn in zip(mesh.clusters, shown) if drawn))


def finest_count(mesh):
    """The triangle count of a read mesh's finest clusters."""
    return cut_count(mesh, finest(mesh))


def finest_triangles(mesh):
    """(pos, rgb, tris, double, face) of a read mesh's finest level with the
    per-cluster vertex copies welded back together: one vertex per position
    and colour, or per position alone for a flat mesh, whose rgb is None. A
    mesh with back colours gives them beside the front ones (both_sides()),
    six channels a row."""
    double = np.zeros(len(mesh.tris), dtype=np.int64)
    shown = np.zeros(len(mesh.tris), dtype=bool)
    for (_, _, tbase, tcount, _, _, is_double), level0 in zip(mesh.clusters, finest(mesh)):
        double[tbase : tbase + tcount] = int(is_double)
        shown[tbase : tbase + tcount] = level0
    rgb = None if mesh.rgb is None else both_sides(mesh.rgb, mesh.back_rgb)
    face = None if mesh.face_colors is None else both_sides(mesh.face_colors, mesh.back_face_colors)[shown]
    return weld_quantised(mesh.pos, rgb, mesh.tris[shown], double[shown], face)
