"""Trade a unit's masked quad for an opaque plane when every placement can use the same two faces."""
import json
from functools import partial
from math import fsum
from types import SimpleNamespace

import numpy as np

from r3d.cards import emit
from r3d.geometry import compact, grouped_indices
from r3d.objects.instances import place, place_triangles
from r3d.source import plate_fit, plates


def _panels(src, rows):
    p, t = compact(src.p, src.tri_v[rows])
    unit = SimpleNamespace(p=p, tri_v=t, tri_m=src.tri_m[rows], tri_o=src.tri_o[rows])
    for parts in plates.groups(unit, np.ones(len(rows), bool), grouped_indices(plates.pieces(unit))):
        yield [rows[part] for part in parts]


def _remaining(shape, remove, match):
    """Keep the other quads' light and masks, packing only pages that are still used."""
    keep = np.delete(np.arange(len(shape['masks'])), remove)
    if not len(keep):
        return
    vertices = (keep[:, None] * 4 + np.arange(4)).ravel()
    faces = (keep[:, None] * 2 + np.arange(2)).ravel()
    masks = [shape['masks'][i] for i in keep]
    planes = [dict(n=shape['normals'][i * 4]) for i in keep]
    p, c = (shape[key].reshape(-1, 4, 3)[keep] for key in ('positions', 'albedo'))
    pack = partial(emit.masked_shape, shape['name'], shape['labels'][0], p, c, masks, planes, directional=True)
    rest = pack()
    if len(rest['pages']) == 1:
        rest = pack(side=None)
    rest['rule'] = dict(match=match)
    rest['copies'] = [(copy, (p[vertices], c[vertices], np.searchsorted(vertices, t[faces]), m[faces]))
                      for copy, (p, c, t, m) in shape['copies']]
    return rest


def _apart(a, b):
    distance = np.linalg.norm(a[..., :, None, :] - b, axis=-1)
    return np.maximum(distance.min(axis=-2).max(axis=-1), distance.min(axis=-1).max(axis=-1))


def _mask_outline(points, faces, quad, mask):
    """Keep the card's depth, enclosing its opaque texels along the fitted outline's axes."""
    origin = quad[0]
    normal = np.cross(*np.diff(points[faces[0]], axis=0))
    edges = points[1:] - points[0]
    u = edges[np.argmin(np.linalg.norm(edges, axis=1))]
    n = np.cross(quad[1] - origin, quad[2] - origin)
    if n @ normal < 0:
        n = -n
    v = np.cross(n, u)
    axes = np.stack((np.cross(v, n), v))
    axes /= np.linalg.norm(axes, axis=1)[:, None]
    size = np.array(mask.shape[::-1]) - 1 / emit.UV_SCALE
    cells = np.argwhere(mask)[:, ::-1]
    corners = np.minimum((cells[:, None] + emit.QUAD_CORNERS) / size, 1.)
    xy = corners.reshape(-1, 2) @ ((quad[1:3] - origin) @ axes.T)
    return origin + (xy.min(axis=0) + emit.QUAD_CORNERS * np.ptp(xy, axis=0)) @ axes


def _keeps_fittings(src, other, mesh, masks, index, points, faces, double, views, query, doubles):
    """Keep every visible fitting sample that depended on the removed quad."""
    if not len(other):
        return True
    samples = plate_fit.visible(src.p, src.tri_v[other], np.isin(src.tri_m[other], doubles), views, query)
    if samples is None:
        return True
    p, _, t, _ = mesh
    after = samples.hits(points, faces, double)[0] >= 0
    kept = np.zeros_like(after)
    for i, mask in enumerate(masks):
        hit = samples.hits(p[4*i:4*i+4], t[2*i:2*i+2] - 4*i, True, mask)[0] >= 0
        if i == index:
            before = hit
        else:
            kept |= hit
    return not (before & ~kept & ~after).any()


def _candidate(src, rows, mesh, shape, views, query, around, focal, doubles, light, prototype, copy, *,
               keep_quad=False):
    p, rgb, t, _ = mesh
    for parts in _panels(src, rows):
        source = np.concatenate(parts)
        mat = src.tri_m[source[0]]
        samples = plate_fit.visible(src.p, src.tri_v[source], mat in doubles, views, query)
        if samples is None:
            continue
        pixel = samples.depth / focal
        near = around.near(src.p[src.tri_v[source]], plates.NEAR_PX * pixel)
        fit = plates._outline(src, parts, source, around, near, samples, pixel, mat in doubles)
        if fit is None or len(fit[1]) != 2:
            continue
        points, faces, double = fit
        # Match all corners, so a nearby narrow rail cannot pay for the broad panel above it.
        apart = _apart(p.reshape(-1, 4, 3), points)
        index = int(apart.argmin())
        if apart[index] > pixel * plates.FLAT_FRONT_SHIFT_PX:
            continue
        vertices = slice(4 * index, 4 * index + 4)
        quad = t[2 * index:2 * index + 2] - vertices.start
        candidate = prototype
        if candidate is None:
            if keep_quad:
                mask = shape['masks'][index]
                if not mask.any():
                    continue
                points = _mask_outline(points, faces, p[vertices], mask)
                faces = emit.QUAD_TRIANGLES
            local = place(points - copy.position, copy.linear.T, 0.)
            candidate = index, local, faces[:, ::-1] if copy.mirrored else faces, double
        elif index != candidate[0] or double != candidate[3]:
            continue
        placed, faces = place_triangles(candidate[1], candidate[2], copy)
        if plates._outline(src, parts, source, around, near, samples, pixel, double,
                           placed=(placed, faces)) is None:
            continue
        points = placed
        target = samples.colours(src, source, light)
        before = samples.loss(target, p[vertices], rgb[vertices], quad, True, shape['masks'][index])
        colours, after = samples.fit(target, points, faces, double)
        other = np.setdiff1d(rows, source)
        if _keeps_fittings(src, other, mesh, shape['masks'], index, points, faces, double, views, query, doubles):
            lit = points, colours, faces, np.full(len(faces), mat)
            return candidate, source, lit, samples.weight.sum() * (before ** 2 - after ** 2)


def replace_quad(src, group, shape, views, query, around, focal, doubles, light):
    """Keep a shared prototype shared. A partial win would require an extra stored mesh."""
    for keep_quad in (False, True):
        result = _shared(src, group, shape, views, query, around, focal, doubles, light, keep_quad)
        if result is not None:
            return result


def _shared(src, group, shape, views, query, around, focal, doubles, light, keep_quad):
    prototype, copies, exclude = None, [], []
    gains = []
    for unit, (copy, mesh) in zip(group.copies, shape['copies'], strict=True):
        rows = group.units[int(unit.object_name)].unit.triangles
        candidate = _candidate(src, rows, mesh, shape, views, query, around, focal, doubles, light, prototype, copy,
                               keep_quad=keep_quad)
        if candidate is None:
            return
        prototype, source, lit, gain = candidate
        gains.append(gain)
        copies.append((copy, lit))
        exclude.append(np.flatnonzero(np.isin(rows, source)).tolist())
    if fsum(gains) < 0:
        return
    index, _, _, double = prototype
    match = dict(shape['rule']['match'], plane_rows=exclude)
    plane = dict(name=shape['name'], rule=dict(match=match, plane=index), copies=copies, double=double,
                 tris=copies[0][1][2])
    return plane, _remaining(shape, index, match)


def replace_units(plan, job, scene, focal, occluder, bounce):
    """Split winning quads from their units before registering the copy names and camera masks."""
    from r3d.shade import shade_cards, source_light
    from r3d.texture.texture_asset import pack_ltex

    src = plan.source
    doubles = tuple(i for i, name in enumerate(src.names) if name in job.settings.double_sided)
    light = source_light(job, scene, occluder, bounce)
    around = plates.Surroundings(src)
    for i, (group, shape, report) in enumerate(plan.accepted):
        if (group.unit is None or not group.unit.is_row or group.unit.lattice or group.unit.outline is not None
                or 'masks' not in shape or plan.cut[src.tri_m[group.triangles]].any()):
            continue
        shade_cards(src, job, scene, group.placed(), shape, occluder, bounce)
        result = replace_quad(src, group, shape, plan.bar_views()[0], plan.query(), around, focal, doubles, light)
        if not result:
            continue
        plane, rest = result
        old = json.dumps(shape['rule']['match'], sort_keys=True)
        match = plane['rule']['match']
        new = json.dumps(match, sort_keys=True)
        for copy, indices in zip(group.copies, match['plane_rows'], strict=True):
            owner = src.object_names[group.owner(copy)]
            plan.ownership.cards[owner, old] -= 1
            if rest:
                plan.ownership.cards[owner, new] += 1
            rows = group.units[int(copy.object_name)].unit.triangles[indices]
            plan.ownership.owners[rows] = 0
            plan.ownership.claim(rows, 'plate')
        pages = rest['pages'] if rest else []
        stored = len(group.prototypes())
        report.update(match=match, cards=len(shape['masks']) - 1, plane_copies=len(group.copies),
                      pages=stored * len(pages), texture_bytes=stored * sum(len(pack_ltex(p)) for p in pages))
        total = plan.reports[src.names[group.material]]
        if 'groups' in total:
            for key in ('pages', 'texture_bytes'):
                total[key] = sum(row[key] for row in total['groups'])
        plan.accepted[i] = group, dict(rest, plane=plane) if rest else plane, report
