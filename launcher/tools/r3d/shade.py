"""Sample albedo and shade placed meshes, curves and cards in bake light."""

import numpy as np

from r3d import face_fit
from r3d.cards.bake import QUAD_TRIANGLES, opaque_samples, quad_points
from r3d.curves.curve_fit import light_curve
from r3d.geometry import compact, corner_normals, face_normals, vertex_normals
from r3d.light import (LIGHT_GAMMA, encode_srgb8, light, merge_matching_colours, points_seen, sample_albedo, to_srgb8,
                       tone_mapped)
from r3d.lit_mesh import POSITION_SCALE, RGB_CHANNELS, WELD_PER_TICK
from r3d.objects.instances import place, place_triangles
from r3d.source import midsurface


# A sample no camera sees weighs this share of its area in the colour fit: enough for a face with no other sample.
COVERED_WEIGHT = 1e-3


def vertex_spacing(vpos, vtris):
    """Mean length of the edges meeting at each vertex, for the texture's level of detail."""
    edge_len = np.linalg.norm(vpos[vtris] - vpos[np.roll(vtris, 1, axis=1)], axis=2)
    spacing, count = np.zeros(len(vpos)), np.zeros(len(vpos))
    np.add.at(spacing, vtris.reshape(-1), edge_len.reshape(-1))
    np.add.at(count, vtris.reshape(-1), 1)
    return spacing / np.maximum(count, 1)


def albedo_at(src, points, spacing, material):
    kd = src.materials.get(src.names[material], {}).get("Kd", (1.0, 1.0, 1.0))
    return sample_albedo(points, spacing, material, src.p, src.uv, src.tri_v, src.tri_t, src.tri_m, src.textures, kd,
                         src.colors)


def back_albedo_at(src, points, normals, front, spacing):
    """What vertices of a double-sided material show from behind: the far skin's albedo where the sheet stands for
    two skins (midsurface.back_albedo(); `normals` None reads its nearest point), else the front's."""
    far = src.far_skin
    if far is None:
        return front

    def at_hit(hits, rows, hit):
        out, spacing_at = np.empty((len(hits), RGB_CHANNELS)), spacing[hit]
        for material in np.unique(far.src.tri_m[rows]):
            mine = far.src.tri_m[rows] == material
            out[mine] = albedo_at(far.src, hits[mine], spacing_at[mine], material)
        return out

    return midsurface.back_albedo(points, normals, front, far.skin, at_hit)


def sided_light(points, normals, double, front_albedo, back_albedo, intersector, scene, job, **options):
    """sRGB colours lit on `normals`, with what a double-sided surface shows from behind beside them
    (lit_mesh.both_sides()): six channels, the back ones zero where `double` is False. Both sides of a double-sided
    point take the light of its brighter one, as light() gives it and the reference shows it."""
    double = np.asarray(double, dtype=bool)
    radiance = light(points, normals, double, intersector, scene.lights, job.bake.ray_offset,
                     bounce_intensity=scene.indirect.intensity, ao=job.bake.ao, **options)
    front, back = (to_srgb8(albedo * radiance, scene.tonemap_white) for albedo in (front_albedo, back_albedo))
    back[~double] = 0
    return np.concatenate([front, back], axis=1)


def solid_light(points, normals, albedo, intersector, scene, job, **options):
    """sided_light() of a flat stand-in for a solid part: each side is a surface of its own, lit where it faces."""
    alone = np.zeros(len(points), dtype=bool)
    return np.concatenate([sided_light(points, way * normals, alone, albedo, albedo, intersector, scene, job,
                                       **options)[:, :RGB_CHANNELS] for way in (1, -1)], axis=1)


def source_light(job, scene, occluder, bounce):
    """The colours source points show on the side of their normals, by albedo and whether they are double-sided, or None
    in a bake without light."""
    if not job.bake:
        return None

    def lit(points, normals, albedo, double):
        return sided_light(points, normals, double, albedo, albedo, occluder, scene, job, bounce=bounce)[:, :3]

    return lit


def lit_colour(src, job, scene, points, normals, albedo, spacing, double, query, bounce, groups=None):
    """Bake front and, for two-sided sources, back colours at vertices or probe hits."""
    double = np.broadcast_to(double, (len(points),))
    if src.two_sided:
        back = back_albedo_at(src, points, normals, albedo, spacing) if double.any() else albedo
        return sided_light(points, normals, double, albedo, back, query, scene, job,
                           bounce=bounce, bounce_groups=groups)
    radiance = light(points, normals, double, query, scene.lights, job.bake.ray_offset, bounce,
                     bounce_groups=groups, ao=job.bake.ao, bounce_intensity=scene.indirect.intensity)
    return to_srgb8(albedo * radiance, scene.tonemap_white)


def shade_lit(src, job, scene, material, mp, mt, double, intersector, bounce, *, labels, preserve_corners=False):
    """Vertices split along creases and lit on their own normals, near colours merged. With `preserve_corners`,
    for geometry already simplified, the colours are fitted to what the camera's region sees of its faces instead
    (face_fit) and no vertex merges. In a scene with a double-sided material (src.two_sided) colours have six channels:
    the front and the back (sided_light()), zero for a single-sided material."""
    normals = corner_normals(mp, mt)
    corner_pos, corner_n = mp[mt].reshape(-1, 3), normals.reshape(-1, 3)
    grid = WELD_PER_TICK * (job.settings.position_scale or POSITION_SCALE)
    key = np.concatenate([np.round(corner_pos * grid), np.round(corner_n * 64)], axis=1).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    vpos, vn, vtris = corner_pos[first], corner_n[first], inverse.reshape(-1, 3)

    def lit(points, normals, spacing, groups=None):
        albedo = albedo_at(src, points, spacing, material)
        return lit_colour(src, job, scene, points, normals, albedo, spacing, double, intersector, bounce, groups)

    if preserve_corners:
        face, weights, area, points, normals, spacing = face_fit.face_points(vpos, vn, vtris, intersector,
                                                                             job.bake.ray_offset)
        region = getattr(scene, "region", None)
        if job.renderer.visibility is not None and region is not None and len(points):
            seen = points_seen(points, normals, double, intersector, job.renderer.visibility.rounds, job.settings.seed,
                               *region)
            area = np.where(seen, area, area * COVERED_WEIGHT)
        vrgb = face_fit.vertex_colours(len(vpos), vtris, face, weights, area, lit(points, normals, spacing))
        return corner_pos, vrgb[inverse], np.arange(len(corner_pos)).reshape(-1, 3), labels
    welded = np.unique(np.round(vpos * grid).astype(np.int64), axis=0, return_inverse=True)[1].reshape(-1)
    vrgb = lit(vpos, vn, vertex_spacing(vpos, vtris), welded)
    return merge_matching_colours(vpos, vrgb, vtris, grid, job.bake.colour_merge_step, labels=labels)


def shade_unlit(src, material, mp, mt, double):
    """The material's albedo, with no light: the colour the source authored; in a scene with a double-sided
    material, the back's beside it (shade_lit())."""
    spacing = vertex_spacing(mp, mt)
    albedo = albedo_at(src, mp, spacing, material)
    rgb = encode_srgb8(albedo)
    if src.two_sided:
        back = np.zeros_like(rgb)
        if double:
            back = encode_srgb8(back_albedo_at(src, mp, vertex_normals(mp, mt), albedo, spacing))
        rgb = np.concatenate([rgb, back], axis=1)
    return mp, rgb, mt


def shade_curve(curve, src, part, job, scene, occluder, bounce):
    if job is None or not job.bake:
        return light_curve(curve, src, part, None, [], 0)
    double = [name in src.double_sided for name in src.names]
    return light_curve(curve, src, part, occluder, scene.lights, job.bake.ray_offset, bounce,
                       ao=job.bake.ao, bounce_intensity=scene.indirect.intensity,
                       double_sided=np.asarray(double)[src.tri_m[part.triangles]])


def piece_colours(vertices, tris, face, weights, lit):
    """8-bit corners of quads whose samples show pieces finer than a pixel, in display-linear light `lit`. The eye sums
    such pieces in linear light, so each quad is scaled to their linear mean. The fit across it stays after the gamma:
    in linear light it runs below black between sunlit and shaded pieces."""
    quad = face // len(QUAD_TRIANGLES)
    count = np.maximum(np.bincount(quad), 1)[:, None]

    def mean(values):
        return np.column_stack([np.bincount(quad, channel) for channel in values.T]) / count

    encoded = lit ** (1 / LIGHT_GAMMA)
    corners = np.clip(face_fit.vertex_values(vertices, tris, face, weights, np.ones(len(face)), encoded), 0, 1)
    linear = np.einsum("ij,ijk->ik", weights, corners[tris[face]]) ** LIGHT_GAMMA
    gain = mean(lit) / np.maximum(mean(linear), 1e-9)
    return encode_srgb8(corners ** LIGHT_GAMMA * np.repeat(gain, vertices // len(gain), axis=0))


def shade_cards(src, job, scene, group, shape, occluder, bounce):
    """Place and light a shared card shape at each copy's world transform."""
    albedo = shape['albedo']
    lit_at = shape.get('lit_at')
    if job.bake:
        if lit_at is not None:
            face, weights = map(np.concatenate, zip(*(quad_points(k, *at.T) for k, (at, _) in enumerate(lit_at))))
            spots = np.concatenate([views for _, views in lit_at], axis=1)
        elif 'masks' in shape:
            face, weights = opaque_samples(shape['masks'], len(QUAD_TRIANGLES) * face_fit.SAMPLES_PER_MEAN_FACE)
        else:
            face, weights = face_fit.face_points(shape['positions'], shape['normals'], shape['tris'])[:2]
        corners = shape['tris'][face]
        samples = np.einsum("ij,ijk->ik", weights, albedo[corners])
    copies = []
    for instance in group.copies:
        p, faces = place_triangles(shape['positions'], shape['tris'], instance)
        if not job.bake:
            colours = np.tile(encode_srgb8(albedo), 2)
        else:
            points = np.einsum("ij,ijk->ik", weights, p[corners])
            normals = face_normals(p, faces)[0][face]
            if lit_at is not None:
                # Each side of a texel takes the light that falls on the piece it shows there.
                thin = np.full(len(points), src.names[group.material] in src.double_sided)
                lit = np.hstack([tone_mapped(samples * light(
                    place(view[:, 0], instance.linear, instance.position), place(view[:, 1], instance.linear, 0.0), thin,
                    occluder, scene.lights, job.bake.ray_offset, bounce=bounce, ao=job.bake.ao,
                    bounce_intensity=scene.indirect.intensity), scene.tonemap_white) for view in spots])
            elif src.names[group.material] in src.double_sided:
                # Leaves on one card face every way, so both faces share the brighter light at each sample.
                radiance = light(points, normals, np.ones(len(points), bool), occluder, scene.lights, job.bake.ray_offset,
                                 bounce=bounce, ao=job.bake.ao, bounce_intensity=scene.indirect.intensity)
                lit = np.tile(to_srgb8(samples * radiance, scene.tonemap_white), 2)
            else:
                lit = solid_light(points, normals, samples, occluder, scene, job, bounce=bounce)
            colours = (piece_colours(len(p), shape['tris'], face, weights, lit) if lit_at is not None else
                       face_fit.vertex_colours(len(p), shape['tris'], face, weights, np.ones(len(face)), lit))
        copies.append((instance, (p, colours, faces, shape['labels'])))
    shape['copies'] = copies


def shade_placed(src, job, scene, positions, rgb, tris, labels, intersector, bounce, *, preserve_corners=False,
                 groups=None, lit=True):
    """Light placed triangles in material groups and return their source face rows."""
    out_p, out_c, out_t, out_rows = [], [], [], []
    base = 0
    groups = labels if groups is None else groups
    for group in np.unique(groups):
        rows = np.flatnonzero(groups == group)
        material = labels[rows[0]]
        p, t = compact(positions, tris[rows])
        double = src.names[material] in src.double_sided
        if lit:
            p, c, t, rows = shade_lit(src, job, scene, material, p, t, double, intersector, bounce,
                                      labels=rows, preserve_corners=preserve_corners)
        else:
            p, c, t = shade_unlit(src, material, p, t, double)
        out_p.append(p)
        out_c.append(c)
        out_t.append(t + base)
        out_rows.append(rows)
        base += len(p)
    rows = np.concatenate(out_rows)
    mesh = np.concatenate(out_p), np.concatenate(out_c), np.concatenate(out_t), labels[rows]
    return mesh, rows
