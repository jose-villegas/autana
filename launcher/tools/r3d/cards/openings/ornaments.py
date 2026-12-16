"""Assign proud geometry by its projected contact with opening rims."""

from dataclasses import replace

import numpy as np
from shapely import Polygon, STRtree, convex_hull, intersects_xy, multipoints

from r3d.cards.openings.walls import LAYER
from r3d.geometry import WELD_TOLERANCE, grouped_indices, part_labels, triangle_search, triangles_within, weld_map

# A wall face within its plane bin cannot also be an ornament.
WALL_LAYER = LAYER
# Limit facade ownership to this many metres in front of the wall.
REACH = 1.0


def off_wall_parts(src, plane):
    """Proud geometry including relief that returns to the wall."""
    proud = -plane.depth(src.p)[src.tri_v]
    rows = np.flatnonzero((proud.min(axis=1) >= -WELD_TOLERANCE) & (proud.max(axis=1) > WALL_LAYER * plane.unit)
                          & (proud.max(axis=1) <= REACH * plane.unit))
    if not len(rows):
        return []
    labels, _ = part_labels(src.p, src.tri_v[rows], np.zeros(len(rows), dtype=int))
    return [rows[group] for group in grouped_indices(labels).values()]


def owned_parts(parts, pockets, plane, points, units, *, ornaments=True):
    """Only an entire part meeting one opening and no reserved unit can move to a card."""
    rims = STRtree([Polygon(p.aperture) for p in pockets])
    reserved = np.zeros(len(points), dtype=bool)
    for unit in units:
        reserved[unit] = True
    owned = [[] for _ in pockets]
    for part in parts:
        if reserved[part].any():
            continue
        footprint = convex_hull(multipoints(plane.uv(points[part])))
        hits = np.unique(rims.query(footprint, predicate="intersects")[1])
        if len(hits) == 1:
            index = hits[0]
            if not ornaments:
                centres = plane.uv(points[part].mean(axis=1))
                if not intersects_xy(rims.geometries[index], *centres.T).any():
                    continue
            owned[index].append(part)
    return {i: np.concatenate(rows) if rows else np.empty(0, dtype=int) for i, rows in enumerate(owned)}


def flattened(pocket, front, uv):
    """Fill the outer boundary of a frame or relief joined to the current opening."""
    from shapely import area, polygons, union_all

    if not len(front):
        return pocket
    faces = polygons(uv[front])
    footprint = union_all([Polygon(pocket.aperture), *faces[area(faces) > 0]])
    if footprint.geom_type != "Polygon":
        return pocket
    outline = np.asarray(footprint.simplify(WELD_TOLERANCE).exterior.coords)[:-1]
    owned = np.union1d(front, pocket.front)
    return replace(pocket, footprint=outline, front=owned, tris=np.setdiff1d(pocket.tris, owned))


def grow_assemblies(src, pockets, reserved, planes):
    """Follow welded rim supports to the frame, leaving the surrounding wall in place."""
    from r3d.cards.openings.holes import DEPTH
    from r3d.cards.openings.pockets import prism_rows

    labels, _ = part_labels(src.p, src.tri_v, np.zeros(len(src.tri_v), dtype=int))
    parts = grouped_indices(labels)
    supports = [p.supports for p in pockets]
    _, welded = weld_map(np.vstack([src.p, *supports]))
    by_vertex = np.full(welded.max() + 1, -1, dtype=int)
    by_vertex[welded[src.tri_v]] = labels[:, None]
    reserved_rows = np.concatenate(reserved) if reserved else np.empty(0, dtype=int)
    blocked = set(labels[reserved_rows])
    points = src.p[src.tri_v]
    for plane in planes:
        wall = plane.uv(points[plane.tris])
        lo, hi = wall.min(axis=(0, 1)), wall.max(axis=(0, 1))
        border = ((wall == lo) | (wall == hi)).any(axis=(1, 2))
        blocked.update(labels[plane.tris[border]])

    start = len(src.p)
    previous = None
    grown = []
    for pocket in pockets:
        plane = pocket.hole.plane
        end = start + len(pocket.supports)
        seeds = set(by_vertex[welded[start:end]]) - blocked
        start = end
        rows = [parts[i] for i in seeds if i in parts and np.abs(plane.depth(points[parts[i]])).max() <= pocket.reach]
        if plane is not previous:
            previous = plane
            depth, uv = plane.depth(points), plane.uv(points)
            centre_depth, centre_uv = depth.mean(axis=1, keepdims=True), uv.mean(axis=1, keepdims=True)
        if rows:
            pocket = flattened(pocket, np.concatenate(rows), uv)
        local = prism_rows(pocket, depth, uv, within_reach=True)
        local = np.setdiff1d(local, reserved_rows)
        front = local[(depth[local] <= pocket.card_depth).any(axis=1)]
        pocket = replace(pocket, front=np.union1d(pocket.front, front))
        behind = np.union1d(pocket.tris, prism_rows(pocket, depth, uv))
        centres = prism_rows(pocket, centre_depth, centre_uv, within_reach=True)
        seeds = set(labels[np.union1d(centres, behind)]) - blocked
        for label in sorted(seeds):
            part = parts[label]
            if (np.abs(depth[part]).max() > DEPTH * plane.unit or (depth[part] <= pocket.card_depth).any()
                    or np.isin(part, behind).all()):
                continue
            if np.abs(depth[part]).max() <= pocket.reach:
                envelope = np.vstack((pocket.outline, uv[part].reshape(-1, 2)))
                pocket = replace(pocket, envelope=envelope)
            pocket = replace(pocket, front=np.union1d(pocket.front, part))
        pocket = replace(pocket, tris=np.setdiff1d(behind, pocket.front))
        grown.append(pocket)
    return grown


# Coordinates in the source triangle, along its two edges from the first corner.
BASIS = np.array([[0., 0.], [1., 0.], [0., 1.]])
FACE = Polygon(BASIS)


def face_coordinates(face, polygon):
    """Express a projected polygon in the source triangle's barycentric chart."""
    from shapely.affinity import affine_transform

    inverse = np.linalg.inv((face[1:] - face[0]).T)
    return affine_transform(polygon, [*inverse.flat, *(-inverse @ face[0])])


def slab_section(face, depth, aperture, far):
    """Pull the aperture prism back to the triangle, including faces edge-on to the wall."""
    from shapely import LineString, MultiPoint, get_parts, union_all

    def half_space(values):
        inside = values >= 0
        if inside.all():
            return FACE
        if not inside.any():
            return Polygon()
        a = np.flatnonzero(inside != np.roll(inside, -1))
        b = (a + 1) % len(values)
        fraction = values[a] / (values[a] - values[b])
        cross = BASIS[a] + fraction[:, None] * (BASIS[b] - BASIS[a])
        return MultiPoint(np.vstack((BASIS[inside], cross))).convex_hull

    slab = half_space(depth).intersection(half_space(far - depth))
    if not slab.area:
        return Polygon()
    edges = (face[1:] - face[0]).T
    if np.linalg.matrix_rank(edges) == len(edges):
        return slab.intersection(face_coordinates(face, aperture))

    axis = np.ptp(face, axis=0).argmax()
    values = face[:, axis]
    line = LineString(face[[values.argmin(), values.argmax()]])
    strips = []
    for part in get_parts(line.intersection(aperture).difference(aperture.boundary)):
        if part.length:
            lo, hi = part.bounds[axis::len(edges)]
            strips.append(half_space(values - lo).intersection(half_space(hi - values)))
    return slab.intersection(union_all(strips))


def pocket_faces(pocket, search, protected=None):
    """Bound the retained ring and the volume cut by the actual quad and wall depth."""
    from shapely import intersects

    plane = pocket.hole.plane
    quad, = pocket.loops
    near = min(-pocket.reach, pocket.near)
    far = max(0., pocket.card_depth)
    centre = quad.mean(axis=0)
    middle = (near + far) / 2
    point = centre @ np.array([plane.u, plane.v]) + (plane.d0 - middle) * plane.n
    radius = np.hypot(np.linalg.norm(quad - centre, axis=1).max(), far - middle)
    rows = triangles_within(search, point, radius + WELD_TOLERANCE)
    if protected is not None:
        rows = rows[~protected[rows]]
    corners = search.corners[rows]
    depth = plane.depth(corners)
    uv = plane.uv(corners)
    local = (uv - centre) @ pocket.axes.T
    extent = np.ptp(quad @ pocket.axes.T, axis=0) / 2 + WELD_TOLERANCE
    near_quad = ((local.max(axis=1) >= -extent) & (local.min(axis=1) <= extent)).all(axis=1)
    near_quad &= (depth.max(axis=1) >= near) & (depth.min(axis=1) <= far)
    indices = np.flatnonzero(near_quad)
    footprints = convex_hull(multipoints(uv[indices]))
    keep = intersects(Polygon(quad), footprints)
    indices = indices[keep]
    return rows[indices], uv[indices], depth[indices], footprints[keep]


def volume_cuts(pocket, nearby, wall):
    """Clip the footprint from its foremost owned face and the lip from the wall."""
    from shapely import area, covered_by, covers, relate_pattern, union_all

    rows, uv, depths, footprints = nearby
    aperture = Polygon(pocket.outline)
    quad = Polygon(pocket.loops[0])
    low, high = depths.min(axis=1), depths.max(axis=1)
    wall_faces = np.isin(rows, wall)
    eligible = (high >= pocket.near) & (low <= pocket.card_depth) & ~wall_faces
    inside = relate_pattern(footprints, aperture, "T********")
    edge = (area(footprints) == 0) & covered_by(footprints, aperture.boundary.buffer(WELD_TOLERANCE))
    inside &= ~edge
    lip = ~edge & (high > 0) & relate_pattern(footprints, quad.difference(aperture), "T********")
    full = ((high <= pocket.card_depth) &
            ((inside & (low >= pocket.near) & covers(aperture, footprints)) |
             (lip & (low >= 0) & covers(quad, footprints))))
    for i in np.flatnonzero(eligible & (inside | lip)):
        if full[i]:
            yield rows[i], FACE
            continue
        sections = []
        if inside[i]:
            sections.append(slab_section(uv[i], depths[i] - pocket.near, aperture, pocket.card_depth - pocket.near))
        if lip[i] and not aperture.covers(footprints[i]):
            sections.append(slab_section(uv[i], depths[i], quad, pocket.card_depth))
        section = union_all(sections)
        if section.area:
            yield rows[i], section


def border_corners(pocket, points, triangles):
    """Endpoints and turns of open runs on the capture volume, including freed neighbours."""
    from shapely import dwithin, points as xy
    from r3d.geometry import open_edges

    plane = pocket.hole.plane
    used, local = np.unique(triangles, return_inverse=True)
    first, welded = weld_map(points[used])
    edges, _ = open_edges(welded[local.reshape(triangles.shape)])
    vertices = points[used[first]]
    uv, depth = plane.uv(vertices), plane.depth(vertices)
    on_cut = np.zeros(len(edges), dtype=bool)
    for outline, near in ((pocket.outline, pocket.near), (pocket.loops[0], 0.)):
        shape = Polygon(outline)
        side = dwithin(shape.boundary, xy(uv), WELD_TOLERANCE)
        within = (depth >= near - WELD_TOLERANCE) & (depth <= pocket.card_depth + WELD_TOLERANCE)
        on_cut |= (side & within)[edges].all(axis=1)
        for limit in (near, pocket.card_depth):
            cap = (np.abs(depth - limit) <= WELD_TOLERANCE) & dwithin(shape, xy(uv), WELD_TOLERANCE)
            on_cut |= cap[edges].all(axis=1)
    edges = edges[on_cut]
    both = np.vstack((edges, edges[:, ::-1]))
    delta = vertices[both[:, 1]] - vertices[both[:, 0]]
    lengths = np.linalg.norm(delta, axis=1)
    directions = np.zeros_like(vertices)
    np.add.at(directions, both[:, 0], delta / lengths[:, None])
    degree = np.bincount(both[:, 0], minlength=len(vertices))
    turns = np.linalg.norm(directions, axis=1) > np.finfo(float).eps ** .5
    return vertices[(degree > 0) & ((degree != 2) | turns)]


def cut_wall(src, cards, replaced, *, protected=None):
    """Cut the wall and intersecting surfaces once per face, retaining winding and UVs."""
    from shapely import constrained_delaunay_triangles, dwithin, points as xy, union_all
    from r3d.mesh_source import with_triangles

    cuts = {}
    supports = []
    borders = []
    search = triangle_search(src.p[src.tri_v]) if len(src.tri_v) else None
    remap = np.cumsum(~replaced) - 1
    for pocket, rim in cards:
        plane = pocket.hole.plane
        polygon = Polygon(pocket.aperture)
        wall = remap[plane.tris[~replaced[plane.tris]]]
        adjacent = np.empty(0, dtype=int)
        if search is not None and (pocket.card_depth > pocket.near or np.any(pocket.lip)):
            nearby = pocket_faces(pocket, search, protected)
            # A second skin can supply corners missing from the detected plane.
            rows, _, depths, _ = nearby
            skin = (np.abs(depths) <= WALL_LAYER * plane.unit).all(axis=1)
            adjacent = rows[skin]
            # Coplanar skins share the wall's coordinates so both cuts land on the same line.
            coplanar = (depths == 0).all(axis=1)
            borders.append((pocket, rim, rows[~np.isin(rows, wall)]))
            wall = np.union1d(wall, rows[coplanar])
            for row, section in volume_cuts(pocket, nearby, wall):
                cuts.setdefault(row, []).append((BASIS, section, rim))
        uv = plane.uv(src.p[src.tri_v[wall]])
        lo, hi = pocket.box.reshape(2, 2)
        near = ((uv.max(axis=1) >= lo) & (uv.min(axis=1) <= hi)).all(axis=1)
        supports.append(np.union1d(wall[near], adjacent))
        vertices = np.unique(src.tri_v[supports[-1]])
        border = dwithin(polygon.boundary, xy(plane.uv(src.p[vertices])), WELD_TOLERANCE)
        rim["points"].extend(src.p[vertices[border]].tolist())
        for row, face in zip(wall[near], uv[near], strict=True):
            # Boundary-only contact can carry a rim corner in the middle of a long wall edge.
            overlap = Polygon(face).intersection(polygon)
            if overlap.area or overlap.length:
                cuts.setdefault(row, []).append((face, polygon, rim))
    rows, weights = [], []
    for row, sections in cuts.items():
        face = sections[0][0]
        if all(np.array_equal(uv, face) for uv, _, _ in sections):
            polygons = [(polygon, rim) for _, polygon, rim in sections]
        else:
            # One source face can meet openings on different planes.
            face = BASIS
            polygons = [(face_coordinates(uv, polygon), rim) for uv, polygon, rim in sections]
        triangle = Polygon(face)
        outside = triangle.difference(union_all([polygon for polygon, _ in polygons]))
        for piece in constrained_delaunay_triangles(outside).geoms:
            points = np.array(piece.exterior.coords)[:-1]
            if piece.exterior.is_ccw != triangle.exterior.is_ccw:
                points = points[::-1]
            pairs = np.linalg.solve((face[1:] - face[0]).T, (points - face[0]).T).T
            basis = np.column_stack((1 - pairs.sum(axis=1), pairs))
            for polygon, rim in polygons:
                on_edge = dwithin(polygon.boundary, xy(points), WELD_TOLERANCE)
                rim["points"].extend((basis[on_edge] @ src.p[src.tri_v[row]]).tolist())
            weights.append(basis)
            rows.append(row)
    for pocket, rim in cards:
        # The aperture owns its corners even where no wall survives. Keep off-plane supports locked too.
        plane = pocket.hole.plane
        outline = Polygon(pocket.aperture).simplify(WELD_TOLERANCE)
        corners = np.asarray(outline.exterior.coords)[:-1]
        border = corners @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
        if rim["points"]:
            supports_at_rim = np.asarray(rim["points"])
            match = dwithin(multipoints(corners), xy(plane.uv(supports_at_rim)), WELD_TOLERANCE)
            border = np.vstack((supports_at_rim[match], border))
        first, _ = weld_map(border)
        rim["points"] = border[first].tolist()
    # Coincident wedges make a border ambiguous to the permissive simplifier.
    used = np.unique(src.tri_v[np.concatenate(supports)]) if supports else []
    key = src.p[used]
    if src.colors is not None:
        key = np.column_stack((key, src.colors[used]))
    first, inverse = weld_map(key, tolerance=None)
    if len(first) < len(used):
        remap = np.arange(len(src.p))
        remap[used] = used[first[inverse]]
        src = with_triangles(src, remap[src.tri_v], src.tri_t, src.tri_m)
    if not cuts and not borders:
        return src, np.empty(0, dtype=int)
    removed = np.array(list(cuts), dtype=int)
    keep = np.setdiff1d(np.arange(len(src.tri_v)), removed)
    owners = np.concatenate((keep, np.asarray(rows, dtype=int)))
    weights = np.asarray(weights).reshape(-1, src.tri_v.shape[1], src.tri_v.shape[1])

    # Original indices also address the light-only faces. Append only new positions.
    def interpolate(values, indices):
        return (weights @ values[indices[rows]]).reshape(-1, values.shape[1])

    used = np.unique(src.tri_v[removed])
    added = interpolate(src.p, src.tri_v)
    first, inverse = weld_map(np.vstack((src.p[used], added)))
    fresh = first >= len(used)
    new = first[fresh] - len(used)
    ids = np.empty(len(first), dtype=int)
    ids[~fresh] = used[first[~fresh]]
    ids[fresh] = len(src.p) + np.arange(len(new))
    points = np.vstack((src.p, added[new]))
    faces = np.vstack((src.tri_v[keep], ids[inverse[len(used):]].reshape(-1, 3)))
    for pocket, rim, nearby in borders:
        local = faces[np.isin(owners, nearby)]
        if len(local):
            rim["points"].extend(border_corners(pocket, points, local).tolist())
    colours = src.colors
    if colours is not None:
        colours = np.vstack((colours, interpolate(colours, src.tri_v)[new]))

    uv, textures = src.uv, faces.copy()
    if len(uv):
        added = interpolate(uv, src.tri_t)
        textures = np.vstack((src.tri_t[keep], len(uv) + np.arange(len(added)).reshape(-1, 3)))
        uv = np.vstack((uv, added))
    return with_triangles(src, faces, textures, src.tri_m[owners], p=points, uv=uv, colors=colours,
                          tri_o=src.tri_o[owners]), removed
