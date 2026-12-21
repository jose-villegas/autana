"""Price opening rectangles including every border stitch."""

import numpy as np
from shapely import box, union_all
from shapely.affinity import affine_transform
from shapely.errors import ShapelyError

from r3d import log
from .emit import RIM_TRIANGLES
from .ornaments import FRONT, BEHIND, NEIGHBOURHOOD, polygon_parts, slab_section


def attribution_inputs(geometry):
    """Include placed prototypes and the cards selected by the ordinary fallback."""
    from r3d.objects.instances import place_triangles

    faces = [geometry.positions[geometry.tris]]
    objects = [geometry.owners]
    for group, shape, _ in getattr(geometry, "fallback_cards", ()):
        for instance in group.placed().copies:
            p, t = place_triangles(shape["positions"], shape["tris"], instance)
            faces.append(p[t])
            objects.append(np.full(len(t), int(instance.object_name)))
    for shape in geometry.shapes or ():
        if "vertex_uvs" in shape:
            continue
        for instance, (p, _, t, _) in shape.get("copies", ()):
            faces.append(p[t])
            objects.append(np.full(len(t), int(instance.object_name)))
    return np.concatenate(faces), np.concatenate(objects)


def attribution(cards, geometry):
    """Charge each centroid to its closest eligible rectangle, once."""
    corners, objects = attribution_inputs(geometry)
    centres = corners.mean(axis=1)
    best = np.full(len(centres), np.inf)
    owner = np.full(len(centres), -1)
    for index, card in enumerate(cards):
        plane = card.plane
        rows = np.flatnonzero(np.isin(objects, card.objects))
        uv = plane.uv(centres[rows])
        z = plane.depth(centres[rows])
        distance = np.maximum(card.lo - uv, uv - card.hi).max(axis=1)
        take = ((distance <= NEIGHBOURHOOD * plane.unit) & (distance < best[rows]) &
                (z >= -FRONT * plane.unit) & (z <= BEHIND * plane.unit))
        best[rows[take]] = distance[take]
        owner[rows[take]] = index
    return np.bincount(owner[owner >= 0], minlength=len(cards)), corners


def hidden_area(card, faces):
    """Union of foreground projections inside the cut prism."""
    plane = card.plane
    uv, depth = plane.uv(faces), plane.depth(faces)
    reach = FRONT * plane.unit
    near = ((uv.min(axis=1) < card.hi).all(axis=1) & (uv.max(axis=1) > card.lo).all(axis=1)
            & (depth.min(axis=1) < 0) & (depth.max(axis=1) >= -reach))
    if not near.any():
        return 0.
    try:
        region = box(*card.lo, *card.hi)
        polygons = []
        for row in np.flatnonzero(near):
            z, points = depth[row], uv[row]
            section = slab_section(points, -z, region, reach)
            for part in polygon_parts(section):
                matrix = np.r_[(points[1:] - points[0]).T.ravel(), points[0]]
                projection = affine_transform(part, matrix)
                if projection.area:
                    polygons.append(projection)
        return min(1., union_all(polygons).area / region.area) if region.area else None
    except ShapelyError as error:
        log(f"openings hidden unavailable: members={card.members} {error}")
        return None


def charge(row, cost):
    net = row["uncut"] - row["cut"] - cost
    row.update(triangles=cost, stitches=cost - len(RIM_TRIANGLES), net=net,
               card=net > 0, reason="saving" if net > 0 else "no saving")


def decide(cards, whole, trial):
    before, _ = attribution(cards, whole)
    after, faces = attribution(cards, trial)
    results = []
    for card, uncut, cut in zip(cards, before.tolist(), after.tolist(), strict=True):
        hidden = hidden_area(card, faces)
        row = dict(members=card.members, position=card.corners.mean(axis=0).tolist(),
                   size=(card.hi - card.lo).tolist(), margin_m=card.margin.tolist(),
                   uncut=uncut, cut=cut, card_triangles=len(RIM_TRIANGLES),
                   hidden=hidden, sky=card.sky, beyond=card.beyond, card_floor=card.swallowed)
        charge(row, len(card.mesh[2]))
        results.append(row)
        list_rectangle(row)
    return results


def list_rectangle(row):
    log("openings rectangle: " + " ".join(f"{key}={value}" for key, value in row.items()))
