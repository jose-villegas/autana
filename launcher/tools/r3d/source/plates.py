"""Fit adjacent opaque pieces to one outline and compare it with their share of the repaired mesh."""
from typing import NamedTuple

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from r3d.cards.flush import FLAT_FRONT_SHIFT_PX
from r3d.cards.units import LATTICE_FILL_MAX, UNIT_BAR_REACH, UNIT_PARALLEL_COS, UNIT_PLANARITY_MAX
from r3d.geometry import (compact, corner_edges, edge_uses, face_normals, grouped_indices, nearest_triangles,
                          object_groups, open_edges, principal_frame, triangle_search, weld_map)
from r3d.obj import alpha_tested
from r3d.objects import allocate
from r3d.source import pictures, plate_fit
from r3d.source.walls import outline_triangles


class Plate(NamedTuple):
    points: np.ndarray
    faces: np.ndarray
    rows: np.ndarray
    double: bool
    colours: np.ndarray


class Offer(NamedTuple):
    plate: Plate
    remove: np.ndarray
    before: float
    after: float
    weight: float

    @property
    def cost(self):
        return len(self.plate.faces) - len(self.remove)

    @property
    def gain(self):
        return (self.before ** 2 - self.after ** 2) * self.weight / self.cost


def choose(offers, price, fits):
    """Spend savings before adding any triangles. `fits` sees the cumulative change to both budgets."""
    delta = 0
    repairs = []
    for offer in offers:
        if offer.cost <= 0:
            delta += offer.cost
            yield offer
        elif offer.gain >= price:
            repairs.append(offer)
    for offer in sorted(repairs, key=lambda x: -x.gain):
        if fits(delta + offer.cost):
            delta += offer.cost
            yield offer


def _groups(src, free):
    """Whole welded parts with similar spans and parallel faces, grouped within each object."""
    _, welded = weld_map(src.p)
    for whole in grouped_indices(src.tri_o).values():
        if not free[whole].any():
            continue
        parts, frames = [], []
        labels = object_groups(src.p, src.tri_v[whole], whole, welded=welded)
        for indices in grouped_indices(labels).values():
            rows = whole[indices]
            mat = src.tri_m[rows[0]]
            if len(rows) < 2 or not free[rows].all() or (src.tri_m[rows] != mat).any():
                continue
            centre, axes, local = principal_frame(src.p[np.unique(src.tri_v[rows])])
            depth, width, length = np.ptp(local, axis=0)
            if width > 0 and depth <= pictures.BOARD_DEPTH * width:
                parts.append(rows)
                frames.append((centre, axes[:, 0], width, length, mat))
        if len(parts) < 2:
            continue
        centre, normal, width, length, material = map(np.asarray, zip(*frames))
        neighbours = cKDTree(centre).query_ball_point(centre, UNIT_BAR_REACH * length)
        a = np.repeat(np.arange(len(parts)), list(map(len, neighbours)))
        b = np.concatenate(neighbours)
        same = (a != b) & (material[a] == material[b])
        same &= np.minimum(length[a], length[b]) >= np.maximum(length[a], length[b]) / UNIT_BAR_REACH
        same &= np.abs((normal[a] * normal[b]).sum(axis=1)) >= UNIT_PARALLEL_COS
        offset = np.abs(((centre[a] - centre[b]) * normal[a]).sum(axis=1))
        same &= offset <= pictures.BOARD_DEPTH * np.maximum(width[a], width[b])
        graph = coo_matrix((np.ones(same.sum(), bool), (a[same], b[same])), shape=(len(parts),) * 2)
        for group in grouped_indices(connected_components(graph, directed=False)[1]).values():
            if len(group) > 1:
                yield whole, [parts[k] for k in group]


def _split(points, faces):
    """Bisect a quadrilateral across its longer span."""
    edge, counts = np.unique(np.sort(corner_edges(faces), axis=1), axis=0, return_counts=True)
    a, b = edge[counts == 2][0]
    c, d = (f[~np.isin(f, [a, b])][0] for f in faces)
    if np.linalg.norm(points[a] - points[c]) < np.linalg.norm(points[a] - points[d]):
        c, d = d, c
    p = np.vstack([points, (points[[a, b]] + points[[c, d]]) / 2])
    t = np.array([[a, 4, d], [d, 4, 5], [4, c, 5], [5, c, b]])
    if np.cross(*np.diff(p[t[0]], axis=0)) @ np.cross(*np.diff(points[faces[0]], axis=0)) < 0:
        t = t[:, ::-1]
    return p, t


def _overlap(shapes, pixel, flat, starts):
    """Tilted edges can overlap by a pixel. A second layer reaches past the edge or covers a part's centre."""
    import shapely

    a, b = shapely.STRtree(shapes).query(shapes, predicate="intersects")
    a, b = a[a < b], b[a < b]
    area = shapely.area(shapely.intersection(shapes[a], shapes[b]))
    if not area.any():
        return False
    normals = np.cross(flat[:, 1] - flat[:, 0], flat[:, 2] - flat[:, 0])
    broad = np.array([group[np.abs(group[:, 2]).argmax()] for group in np.split(normals, starts[1:])])
    level = np.abs(broad[:, 2]) >= pictures.FLAT_COS * np.linalg.norm(broad, axis=1)
    if area[level[a] | level[b]].sum() > pixel ** 2:
        return True
    centres = shapely.point_on_surface(shapes)
    cores = shapely.buffer(shapes, -pixel / 2)
    return (shapely.contains(shapes[a], centres[b]).any() or shapely.contains(shapes[b], centres[a]).any()
            or shapely.intersects(cores[a], cores[b]).any())


def _outline(src, parts, rows, other, pixel, double, *, placed=None):
    import shapely

    centre, axes, local = principal_frame(src.p[np.unique(src.tri_v[rows])])
    depth, width, _ = np.ptp(local, axis=0)
    if depth > UNIT_PLANARITY_MAX * width or depth / 2 > FLAT_FRONT_SHIFT_PX * pixel:
        return
    centre += (local[:, 0].min() + depth / 2) * axes[:, 0]
    axes = axes[:, [1, 2, 0]]
    axes[:, 2] = np.cross(axes[:, 0], axes[:, 1])
    flat = (src.p[src.tri_v[rows]] - centre) @ axes
    area = np.linalg.det(np.diff(flat[..., :2], axis=1))
    starts = np.r_[0, np.cumsum(list(map(len, parts)))[:-1]]
    sides = [np.add.reduceat(np.maximum(sign * area, 0), starts) for sign in (1, -1)]
    front, back = (side > pictures.OUTLINE * np.maximum(*sides) for side in sides)
    if not (front.all() or back.all()) or front.any() != front.all() or back.any() != back.all():
        return
    if not front.all():
        axes[:, [0, 2]] *= -1
        flat[..., [0, 2]] *= -1
    double = double or (front.all() and back.all())
    triangles = shapely.polygons(flat[..., :2])
    triangles[area == 0] = None
    shapes = np.array([shapely.union_all(group) for group in np.split(triangles, starts[1:])])
    surface = shapely.union_all(shapes)
    if not surface.area or _overlap(shapes, pixel, flat, starts):
        return
    box = surface.minimum_rotated_rectangle
    if surface.area < LATTICE_FILL_MAX * box.area:
        return
    # Every point, including the middle of a gap, must lie within one pixel of actual material.
    reach = surface.buffer(pixel * allocate.OUTLINE_SPILL_PIXELS)
    outline = box
    if placed is not None:
        points, faces = placed
        normal = np.cross(*np.diff(points[faces[0]], axis=0))
        length = np.linalg.norm(normal)
        if not length or (not double and normal @ axes[:, 2] <= 0):
            return
        if np.abs((src.p[src.tri_v[rows]] - points[0]) @ normal).max() > FLAT_FRONT_SHIFT_PX * pixel * length:
            return
        outline = shapely.MultiPoint(((points - centre) @ axes)[:, :2]).convex_hull
        if not outline.area or not reach.covers(outline) or not outline.buffer(pixel).covers(surface):
            return
    elif not reach.covers(box):
        closed = surface.buffer(pixel, join_style="mitre").buffer(-pixel, join_style="mitre")
        if closed.is_empty or closed.geom_type != "Polygon" or closed.interiors:
            return
        loop = pictures._simplified(np.asarray(closed.exterior.coords[:-1]) / pixel, allocate.OUTLINE_SPILL_PIXELS)
        if len(loop) < 3:
            return
        outline = shapely.Polygon(loop * pixel)
        if not outline.is_valid or not reach.covers(outline) or not outline.buffer(pixel).covers(surface):
            return
    if len(other):
        adjacent = (src.p[src.tri_v[other]] - centre) @ axes
        near = np.abs(adjacent[..., 2]).max(axis=1) <= depth / 2
        # A rim can meet the pieces anywhere within their outline tolerance.
        if near.any():
            gaps = outline.buffer(-pixel).difference(surface)
            strips = shapely.polygons(adjacent[near, :, :2])
            if shapely.relate_pattern(strips[shapely.area(strips) > 0], gaps, "2********").any():
                return
    if placed is not None:
        return points, faces, double
    points, faces = outline_triangles(outline)
    if len(faces):
        return centre + points @ axes[:, :2].T, faces, double


def _rim(points, faces, corners, pixel):
    """A narrow solid edging along a whole long side. Both skins must cover the strip up to the panel."""
    import shapely

    normal = face_normals(points, faces)[0][0]
    edges, _, counts = edge_uses(faces)
    for a, b in points[edges[counts == 1]]:
        length = np.linalg.norm(b - a)
        along = (b - a) / length
        out = np.cross(normal, along)
        if (points.mean(axis=0) - a) @ out > 0:
            out = -out
        width = ((a - points) @ out).max()
        if length <= width:
            continue
        flat = (corners - a) @ np.stack([along, out, normal]).T
        x, y, z = np.moveaxis(flat, -1, 0)
        height = y.max()
        if (not 0 < height <= width * pictures.BOARD_DEPTH or abs(y.min()) > pixel
                or abs(x.min()) > pixel or abs(x.max() - length) > pixel
                or np.abs(z).max() > FLAT_FRONT_SHIFT_PX * pixel):
            continue
        box = shapely.box(0, 0, length, height)
        normals = np.cross(flat[:, 1] - flat[:, 0], flat[:, 2] - flat[:, 0])
        area = normals[:, 2]
        broad = normals[np.abs(area).argmax()]
        if abs(broad[2]) < UNIT_PARALLEL_COS * np.linalg.norm(broad):
            continue
        for side in (area > 0, area < 0):
            skin = shapely.union_all(shapely.polygons(flat[side, :, :2]))
            if skin.intersection(box).area < LATTICE_FILL_MAX * box.area or not skin.buffer(pixel).covers(box):
                break
        else:
            return np.array([a, b, b + height * out, a + height * out]), np.array([[0, 1, 2], [0, 2, 3]]), True


def _attached(panel, edge, drawn, corners, pixel):
    """Anchor a rectangle to the closest whole boundary edge of the surviving rim."""
    vertices, indices = np.unique(drawn.reshape(-1, 3), axis=0, return_inverse=True)
    boundary, parents = open_edges(indices.reshape(-1, 3))
    if not len(boundary):
        return
    pairs = vertices[np.vstack([boundary, boundary[:, ::-1]])]
    distance = np.linalg.norm(pairs - edge, axis=2).max(axis=1)
    i = distance.argmin()
    if not 0 < distance[i] <= pixel:
        return
    a, b = pairs[i]
    along = (b - a) / np.linalg.norm(b - a)
    across = panel.points.mean(axis=0) - a
    across -= along * (along @ across)
    # The rim's triangle and the panel must lie on opposite sides of the join.
    if (drawn[parents[i % len(boundary)]].mean(axis=0) - a) @ across >= 0:
        return
    across /= np.linalg.norm(across)
    normal = np.cross(along, across)
    # Allow for parallax at 45 degrees on the free edge. The outline still limits the result to one pixel.
    reach = ((corners - a) @ across + np.abs((corners - a) @ normal)).max()
    points = np.array([a, b, b + reach * across, a + reach * across])
    faces = np.array([[0, 1, 2], [0, 2, 3]])
    if normal @ face_normals(panel.points, panel.faces)[0][0] < 0:
        faces = faces[:, ::-1]
    return points, faces


def offers(src, free, views, query, focal, mesh, owners, doubles, light, *, protected=None):
    """A simplified face belongs to the source triangle nearest its centre within its object and material."""
    p, c, t, m = mesh
    drawn = grouped_indices(owners)
    assigned = {}
    free = free & ~alpha_tested(src.textures)[src.tri_m]

    def matching(whole, rows):
        obj, mat = src.tri_o[rows[0]], src.tri_m[rows[0]]
        if (obj, mat) not in assigned:
            indices = drawn.get(obj, np.empty(0, int))
            indices = indices[m[indices] == mat]
            source = whole[src.tri_m[whole] == mat]
            closest = nearest_triangles(p[t[indices]].mean(axis=1), triangle_search(src.p[src.tri_v[source]]))[0]
            assigned[obj, mat] = indices, source[closest]
        indices, closest = assigned[obj, mat]
        return indices[np.isin(closest, rows)]

    def compare(rows, shape, samples, remove):
        mat = src.tri_m[rows[0]]
        points, faces, double = shape
        if protected is not None and protected[remove].any():
            return
        limit = max(2, len(remove))
        if len(faces) > min(len(rows), limit):
            return
        target = samples.colours(src, rows, light)
        before = samples.loss(target, p, c, t[remove], mat in doubles)
        colours, after = samples.fit(target, points, faces, double)
        if after > before and len(points) == 4 and len(faces) == 2 and limit >= 4:
            points, faces = _split(points, faces)
            colours, after = samples.fit(target, points, faces, double)
        if after <= before and (len(remove) >= len(faces) or after < before):
            return Offer(Plate(points, faces, rows, double, colours), remove, before, after, samples.weight.sum())

    panels = []
    for whole, parts in _groups(src, free):
        rows = np.concatenate(parts)
        double = src.tri_m[rows[0]] in doubles
        samples = plate_fit.visible(src.p, src.tri_v[rows], double, views, query)
        if samples is None:
            continue
        pixel = samples.depth / focal
        shape = _outline(src, parts, rows, np.setdiff1d(whole, rows), pixel, double)
        if shape and (offer := compare(rows, shape, samples, matching(whole, rows))):
            free[rows] = False
            panels.append((whole, parts, offer, pixel))

    rims, joins = [], {}
    for index, (whole, parts, panel, pixel) in enumerate(panels):
        points, faces = panel.plate.points, panel.plate.faces
        if len(faces) != 2:
            continue
        attached = None
        start = len(rims)
        vertices, local = compact(src.p, src.tri_v[whole])
        labels = object_groups(vertices, local, whole)
        for group in grouped_indices(labels).values():
            rows = whole[group]
            mat = src.tri_m[rows[0]]
            if not free[rows].all() or (src.tri_m[rows] != mat).any():
                continue
            corners = src.p[src.tri_v[rows]]
            if _rim(points, faces, corners, pixel) is None:
                continue
            samples = plate_fit.visible(src.p, src.tri_v[rows], mat in doubles, views, query)
            if samples is None:
                continue
            shape = _rim(points, faces, corners, samples.depth / focal)
            if not shape:
                continue
            remove = matching(whole, rows)
            if offer := compare(rows, shape, samples, remove):
                rims.append(offer)
                free[rows] = False
            elif len(remove) and attached is None:
                source = src.p[src.tri_v[panel.plate.rows]]
                placed = _attached(panel.plate, shape[0][:2], p[t[remove]], source, pixel)
                if placed:
                    attached = rows, placed
        if attached is not None and len(rims) == start:
            joins[index] = attached

    # A later panel may have claimed this rim. Only attach to geometry that stays in the draw.
    for index, (whole, parts, panel, pixel) in enumerate(panels):
        if index not in joins or not free[joins[index][0]].all():
            yield panel
            continue
        _, placed = joins[index]
        rows = panel.plate.rows
        double = src.tri_m[rows[0]] in doubles
        shape = _outline(src, parts, rows, np.setdiff1d(whole, rows), pixel, double, placed=placed)
        if shape:
            samples = plate_fit.visible(src.p, src.tri_v[rows], double, views, query)
            fit = compare(rows, shape, samples, panel.remove)
            if fit and fit.after <= panel.after and fit.cost == panel.cost:
                panel = fit
        yield panel
    yield from rims


def select(src, free, views, query, focal, mesh, owners, allocation, triangles, light, protected):
    """Only restorations can increase the rest count. Keep the existing split reserve when the count falls."""
    report = allocation.report
    drawn, stored = report['scene_total'], report['stored_total']
    reserve = report['split_reserve']
    doubles = allocation.double_sided
    choices = list(offers(src, free, views, query, focal, mesh, owners, doubles, light, protected=protected))
    price = 0.
    if any(offer.cost > 0 for offer in choices):
        price = plate_fit.repair_price(allocation.last_repair, doubles, views, query, src, light,
                                       allocation.shade_shared or allocation.shade)

    def extra(delta):
        return allocate.split_reserve(max(0, delta), allocation.split_rate)

    def fits(delta):
        change = delta + reserve + extra(delta)
        return allocate.within(drawn + change, stored + change, triangles, allocation.ceiling)

    chosen = list(choose(choices, price, fits))
    if chosen:
        delta = sum(offer.cost for offer in chosen)
        report.update(scene_total=drawn + delta, stored_total=stored + delta, output_triangles=drawn + delta,
                      split_reserve=reserve + extra(delta), plate_price=price,
                      plate_triangles=sum(len(offer.plate.faces) for offer in chosen))
        for offer in chosen:
            owner = int(src.tri_o[offer.plate.rows[0]])
            counts = report['object_triangles']
            counts[owner] = counts.get(owner, 0) - len(offer.remove)
    return chosen
