"""Offer connected pieces for growth and cut the retained wall at the chosen footprint."""

import numpy as np
from shapely import Polygon, STRtree, convex_hull, multipoints

from r3d.cards.openings.walls import LAYER
from r3d.cards.openings.pockets import CLEARANCE_STEPS
from r3d.geometry import WELD_TOLERANCE, grouped_indices, part_labels, triangle_search, triangles_within, weld_map

# A wall face within its plane bin cannot also be an ornament.
WALL_LAYER = LAYER
# Limit facade ownership to this many metres in front of the wall.
REACH = 1.0


def off_wall_parts(src, plane):
    """Connected non-wall pieces within reach of the opening plane."""
    within = (np.abs(plane.depth(src.p)) <= REACH * plane.unit)[src.tri_v]
    local = within.any(axis=1)
    local[plane.tris] = False
    rows = np.flatnonzero(local)
    if not len(rows):
        return []
    labels, _ = part_labels(src.p, src.tri_v[rows], np.zeros(len(rows), dtype=int))
    within = within[rows].all(axis=1)
    return [rows[group] for group in grouped_indices(labels).values() if within[group].all()]


def owned_parts(parts, pockets, plane, points, units):
    """Offer whole pieces to just one opening, excluding reserved units."""
    rims = STRtree([Polygon(p.outline) for p in pockets])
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
            owned[hits[0]].append(part)
    return dict(enumerate(owned))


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
    far = max(0., pocket.card_depth + pocket.clearance)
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
    """Clip the footprint through the card clearance, keeping the lip over the intact wall."""
    from shapely import area, covered_by, covers, relate_pattern

    rows, uv, depths, footprints = nearby
    aperture = Polygon(pocket.outline)
    far = pocket.card_depth + pocket.clearance
    low, high = depths.min(axis=1), depths.max(axis=1)
    wall_faces = np.isin(rows, wall)
    eligible = (high >= pocket.near) & (low <= far) & ~wall_faces
    inside = relate_pattern(footprints, aperture, "T********")
    edge = (area(footprints) == 0) & covered_by(footprints, aperture.boundary.buffer(WELD_TOLERANCE))
    inside &= ~edge
    full = (high <= far) & (low >= pocket.near) & covers(aperture, footprints)
    for i in np.flatnonzero(eligible & inside):
        section = FACE if full[i] else slab_section(uv[i], depths[i] - pocket.near, aperture, far - pocket.near)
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
    uv = plane.uv(vertices)
    shape = Polygon(pocket.loops[0])
    inside = dwithin(shape, xy(uv), WELD_TOLERANCE)
    edges = edges[inside[edges].any(axis=1)]
    both = np.vstack((edges, edges[:, ::-1]))
    delta = vertices[both[:, 1]] - vertices[both[:, 0]]
    lengths = np.linalg.norm(delta, axis=1)
    directions = np.zeros_like(vertices)
    np.add.at(directions, both[:, 0], delta / lengths[:, None])
    degree = np.bincount(both[:, 0], minlength=len(vertices))
    turns = np.linalg.norm(directions, axis=1) > np.finfo(float).eps ** .5
    return vertices[inside & (degree > 0) & ((degree != 2) | turns)]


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
            borders.append((pocket, rim, rows))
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
            step = pocket.clearance / CLEARANCE_STEPS
            if step and pocket.card_depth > step:
                # A cut rounded outwards exposes the lip through an intact source wall.
                plane = pocket.hole.plane
                ids = np.unique(local)
                corners = pocket.outline @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
                values = np.vstack((points[ids], rim["points"], corners))
                axes = pocket.axes @ np.array([plane.u, plane.v])
                bounds = pocket.outline[[0, 2]] @ pocket.axes.T
                for axis, (lo, hi) in zip(axes, bounds.T, strict=True):
                    uv = values @ axis
                    rounded = np.rint(values / step) * step @ axis
                    for edge, sign in ((lo, 1), (hi, -1)):
                        outside = (rounded - edge) * sign < -np.spacing(abs(edge))
                        values[outside & (np.abs(uv - edge) < WELD_TOLERANCE)] += sign * axis * step
                points[ids] = values[:len(ids)]
                rim["points"] = values[len(ids):-len(corners)].tolist()
                rim["polygons"] = [plane.uv(np.rint(values[-len(corners):] / step) * step).tolist()]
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
