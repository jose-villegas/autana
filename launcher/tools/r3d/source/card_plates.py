"""Trade a unit's masked quad for an opaque plane when every placement can use the same two faces."""
import json
from types import SimpleNamespace

import numpy as np

from r3d.cards import emit
from r3d.geometry import compact
from r3d.objects.instances import place, place_triangles
from r3d.source import plate_fit, plates


def _panels(src, rows):
    p, t = compact(src.p, src.tri_v[rows])
    unit = SimpleNamespace(p=p, tri_v=t, tri_m=src.tri_m[rows], tri_o=src.tri_o[rows])
    for _, parts in plates._groups(unit, np.ones(len(rows), bool)):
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
    try:
        rest = emit.masked_shape(shape['name'], shape['labels'][0], p, c, masks, planes, side=None, directional=True)
    except ValueError:
        rest = emit.masked_shape(shape['name'], shape['labels'][0], p, c, masks, planes, directional=True)
    rest['rule'] = dict(match=match)
    rest['copies'] = [(copy, (p[vertices], c[vertices], np.searchsorted(vertices, t[faces]), m[faces]))
                      for copy, (p, c, t, m) in shape['copies']]
    return rest


def _candidate(src, rows, mesh, shape, views, query, focal, doubles, light, prototype, copy):
    p, rgb, t, _ = mesh
    for parts in _panels(src, rows):
        source = np.concatenate(parts)
        mat = src.tri_m[source[0]]
        samples = plate_fit.visible(src.p, src.tri_v[source], mat in doubles, views, query)
        if samples is None:
            continue
        pixel = samples.depth / focal
        fit = plates._outline(src, parts, source, np.setdiff1d(rows, source), pixel, mat in doubles)
        if fit is None or len(fit[1]) != 2:
            continue
        points, faces, double = fit
        # Match all corners, so a nearby narrow rail cannot pay for the broad panel above it.
        distance = np.linalg.norm(p.reshape(-1, 4, 1, 3) - points, axis=-1)
        apart = np.maximum(distance.min(axis=1).max(axis=1), distance.min(axis=2).max(axis=1))
        index = int(apart.argmin())
        if apart[index] > pixel * plates.FLAT_FRONT_SHIFT_PX:
            continue
        if prototype is None:
            local = place(points - copy.position, copy.linear.T, 0.)
            prototype = index, local, faces[:, ::-1] if copy.mirrored else faces, double
        elif index != prototype[0] or double != prototype[3]:
            continue
        points, faces = place_triangles(prototype[1], prototype[2], copy)
        target = samples.colours(src, source, light)
        vertices = slice(4 * index, 4 * index + 4)
        quad = t[2 * index:2 * index + 2] - vertices.start
        before = samples.loss(target, p[vertices], rgb[vertices], quad, True, shape['masks'][index])
        colours, after = samples.fit(target, points, faces, double)
        if after <= before:
            return prototype, source, (points, colours, faces, np.full(len(faces), mat))


def replace_quad(src, group, shape, views, query, focal, doubles, light):
    """Keep a shared prototype shared. A partial win would require an extra stored mesh."""
    prototype, copies, exclude = None, [], []
    for unit, (copy, mesh) in zip(group.copies, shape['copies'], strict=True):
        rows = group.units[int(unit.object_name)].unit.triangles
        candidate = _candidate(src, rows, mesh, shape, views, query, focal, doubles, light, prototype, copy)
        if candidate is None:
            return
        prototype, source, lit = candidate
        copies.append((copy, lit))
        exclude.append(np.flatnonzero(np.isin(rows, source)).tolist())
    index, _, _, double = prototype
    match = dict(shape['rule']['match'], plane_rows=exclude)
    plane = dict(name=shape['name'], rule=dict(match=match, plane=index), copies=copies, double=double,
                 tris=copies[0][1][2])
    return plane, _remaining(shape, index, match)


def replace_units(plan, job, scene, focal, occluder, bounce):
    """Split winning quads from their units before registering the copy names and camera masks."""
    from r3d.shade import shade_cards, sided_light
    from r3d.texture.texture_asset import pack_ltex

    src = plan.source
    doubles = tuple(i for i, name in enumerate(src.names) if name in job.settings.double_sided)

    def light(p, n, albedo):
        return sided_light(p, n, np.zeros(len(p), bool), albedo, albedo, occluder, scene, job, bounce=bounce)[:, :3]

    for i, (group, shape, report) in enumerate(plan.accepted):
        if (group.unit is None or not group.unit.is_row or group.unit.lattice or group.unit.outline is not None
                or 'masks' not in shape or plan.cut[src.tri_m[group.triangles]].any()):
            continue
        shade_cards(src, job, scene, group.placed(), shape, occluder, bounce)
        result = replace_quad(src, group, shape, plan.bar_views()[0], plan.query(), focal, doubles,
                              light if job.bake else None)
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
        plan.accepted[i] = group, dict(rest, plane=plane) if rest else plane, report
