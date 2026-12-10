"""Sample source triangles into trimmed card masks, albedos and surface points."""

import numpy as np

from r3d.light import tone_map


SUPERSAMPLES = 2
MIN_TEXELS = 2
KEEP_COVERAGE = 0.5


def texel_grid(width, height, samples=1):
    """Row-major texel or subsample centres in the unit square."""
    x = (np.arange(width * samples) + 0.5) / (width * samples)
    y = (np.arange(height * samples) + 0.5) / (height * samples)
    return np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2)


def bake_pixels(card, query, *, linear_albedo=False):
    """Return the mask, albedo, alpha and first surface point of the texel's first covered subsample."""
    size = card['hi'] - card['lo']
    texel_size = card["texel_size"]
    width, height = np.maximum(MIN_TEXELS, np.rint(size / texel_size).astype(int))
    xy = card['lo'] + texel_grid(width, height, SUPERSAMPLES) * size
    origins = (card['c'] + xy[:, :1] * card['a'] + xy[:, 1:] * card['b'] +
               card['depth'][1] * card['n'])
    directions = np.tile(-card['n'], (len(origins), 1))
    coverage = np.zeros(len(origins))
    alpha = np.zeros(len(origins))
    albedo = np.zeros((len(origins), 3))
    surface = np.zeros_like(origins)
    active = np.ones(len(origins), bool)
    alpha_test = query.hit_filter
    for tri, ids, points in query.hit_rounds(origins, directions, active):
        inside = ((points - card['c']) @ card['n']) >= card['depth'][0]
        active[ids] = False
        ids, tri, points = ids[inside], tri[inside], points[inside]
        rgba = (alpha_test.rgba(tri, points, linear_albedo=True) if linear_albedo
                else alpha_test.rgba(tri, points))
        coverage[ids] = 1
        alpha[ids] = rgba[:, 3]
        albedo[ids] = rgba[:, :3] * rgba[:, 3:4]
        surface[ids] = points
    layout = (height, SUPERSAMPLES, width, SUPERSAMPLES)
    covered = coverage.reshape(layout).transpose(0, 2, 1, 3).reshape(height, width, -1)
    samples = surface.reshape(*layout, 3).transpose(0, 2, 1, 3, 4).reshape(height, width, -1, 3)
    point = np.take_along_axis(samples, covered.argmax(axis=2)[..., None, None], axis=2).squeeze(axis=2)
    alpha = alpha.reshape(layout).mean(axis=(1, 3))
    albedo = albedo.reshape(*layout, 3).mean(axis=(1, 3)) / np.maximum(alpha[..., None], np.finfo(float).eps)
    return covered.mean(axis=2) >= KEEP_COVERAGE, albedo, alpha, point


def bake_card(card, query, *, linear_albedo=False):
    if not np.any(card['hi'] > card['lo']):
        return None  # no extent: nothing to cover, and no texel size to measure one
    mask = bake_pixels(card, query)[0]
    if not mask.any():
        return None
    y, x = np.nonzero(mask)
    height, width = mask.shape
    size = card['hi'] - card['lo']
    trimmed = dict(card, lo=card['lo'] + size * [x.min() / width, y.min() / height],
                   hi=card['lo'] + size * [(x.max() + 1) / width, (y.max() + 1) / height])
    mask, albedo, coverage, points = bake_pixels(trimmed, query, linear_albedo=linear_albedo)
    return (trimmed, mask, albedo, coverage, points) if mask.any() else None


def lit_texels(mask, albedo, points, normal, radiance, tonemap_white):
    """Tone-mapped linear light at kept texels, with holes set to zero."""
    colours = np.zeros(albedo.shape, dtype=float)
    if mask.any():
        linear = albedo[mask] * radiance(points[mask], normal)
        colours[mask] = tone_map(linear, tonemap_white)
    return colours


def corner_colours(mask, albedo, coverage):
    height, width = mask.shape
    out = []
    fallback = np.average(albedo[mask], axis=0, weights=coverage[mask])
    for ys in (slice(0, (height + 1) // 2), slice(height // 2, height)):
        for xs in (slice(0, (width + 1) // 2), slice(width // 2, width)):
            member = mask[ys, xs]
            out.append(np.average(albedo[ys, xs][member], axis=0, weights=coverage[ys, xs][member])
                       if member.any() else fallback)
    return np.asarray(out)


def prototype_samples(src, carved, keep_alpha, seed):
    """The first copy's samples, compact bounds and alpha query in the source frame."""
    from r3d.cards.choose import material_samples
    from r3d.geometry import compact
    from r3d.light import AlphaTest
    from r3d.ray_query import RayQuery

    first, _ = carved['copies'][0]
    ids = np.flatnonzero(src.tri_o == int(first.object_name))
    sub, _, (points, _, area, opaque, hits) = material_samples(src, ids, keep_alpha, seed)
    if not opaque.any():
        return None
    material = int(np.bincount(sub.tri_m[hits[opaque]], weights=area[opaque]).argmax())
    bounds, triangles = compact(sub.p, sub.tri_v)
    query = RayQuery(bounds, triangles, hit_filter=AlphaTest(sub, keep_alpha))
    return first, material, bounds, triangles, query, points[opaque], area[opaque]


def source_card(first, centre, right, up, normal, lo, hi, reach, texel_size):
    """Place a copy-local card for tracing in the prototype's source frame."""
    from r3d.objects.instances import place

    return dict(c=place(centre[None], first.linear, first.position)[0], a=first.linear @ right,
                b=first.linear @ up, n=first.linear @ normal, lo=lo, hi=hi,
                depth=(-reach, reach), texel_size=texel_size)
