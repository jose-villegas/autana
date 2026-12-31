"""Alpha-test source triangles into trimmed card masks and quadrant albedos."""

import numpy as np


SUPERSAMPLES = 2
QUAD_TRIANGLES = np.array([[0, 1, 2], [2, 1, 3]])
MIN_TEXELS = 2
KEEP_COVERAGE = 0.5
KEEP_ANY_COVERAGE = 1 / SUPERSAMPLES ** 2


def silhouette_rule(unit, clump=False):
    """Samples per pixel axis for scoring, and coverage retained by both mask and silhouette. A clump's leaves are finer
    than a pixel, and its silhouette is the coverage itself, None."""
    if clump:
        return SUPERSAMPLES, None
    return (SUPERSAMPLES, KEEP_ANY_COVERAGE) if unit else (1, KEEP_COVERAGE)


def bake_pixels(card, query, *, keep=KEEP_COVERAGE, tints=None):
    size = card['hi'] - card['lo']
    texel_size = card["texel_size"]
    width, height = np.maximum(MIN_TEXELS, np.rint(size / texel_size).astype(int))
    gx, gy = np.meshgrid((np.arange(width * SUPERSAMPLES) + 0.5) / (width * SUPERSAMPLES),
                         (np.arange(height * SUPERSAMPLES) + 0.5) / (height * SUPERSAMPLES))
    xy = card['lo'] + np.column_stack([gx.ravel(), gy.ravel()]) * size
    origins = (card['c'] + xy[:, :1] * card['a'] + xy[:, 1:] * card['b'] +
               card['depth'][1] * card['n'])
    directions = np.tile(-card['n'], (len(origins), 1))
    coverage = np.zeros(len(origins))
    alpha = np.zeros(len(origins))
    albedo = np.zeros((len(origins), 3))
    active = np.ones(len(origins), bool)
    alpha_test = query.hit_filter
    for tri, ids, points in query.hit_rounds(origins, directions, active):
        inside = ((points - card['c']) @ card['n']) >= card['depth'][0]
        active[ids] = False
        ids, tri, points = ids[inside], tri[inside], points[inside]
        rgba = alpha_test.rgba(tri, points)
        if tints is not None:
            rgba[:, :3] *= tints[tri]
        coverage[ids] = 1
        alpha[ids] = rgba[:, 3]
        albedo[ids] = rgba[:, :3] * rgba[:, 3:4]
    layout = (height, SUPERSAMPLES, width, SUPERSAMPLES)
    coverage = coverage.reshape(layout).mean(axis=(1, 3))
    alpha = alpha.reshape(layout).mean(axis=(1, 3))
    albedo = albedo.reshape(*layout, 3).mean(axis=(1, 3)) / np.maximum(alpha[..., None], np.finfo(float).eps)
    return coverage >= keep, albedo, alpha


def bake_card(card, query, **sampling):
    if not np.any(card['hi'] > card['lo']):
        return None  # no extent: nothing to cover, and no texel size to measure one
    mask, albedo, coverage = bake_pixels(card, query, **sampling)
    if not mask.any():
        return None
    y, x = np.nonzero(mask)
    height, width = mask.shape
    if x.min() == y.min() == 0 and x.max() == width - 1 and y.max() == height - 1:
        return card, mask, albedo, coverage
    size = card['hi'] - card['lo']
    trimmed = dict(card, lo=card['lo'] + size * [x.min() / width, y.min() / height],
                   hi=card['lo'] + size * [(x.max() + 1) / width, (y.max() + 1) / height])
    mask, albedo, coverage = bake_pixels(trimmed, query, **sampling)
    return (trimmed, mask, albedo, coverage) if mask.any() else None


def quad_points(index, u, v):
    """(face, barycentric weights) of points `u`, `v` across quad `index`, in QUAD_TRIANGLES order."""
    upper = u + v > 1
    weights = np.where(upper[:, None], np.column_stack([1 - u, 1 - v, u + v - 1]), np.column_stack([1 - u - v, u, v]))
    return index * len(QUAD_TRIANGLES) + upper, weights


def opaque_samples(masks, count):
    """Equal-area strata of opaque texels per quad, in QUAD_TRIANGLES order."""
    samples = []
    for index, mask in enumerate(masks):
        opaque = np.flatnonzero(mask)
        if not len(opaque):
            continue
        if len(opaque) < count:
            mask = mask.repeat(SUPERSAMPLES, axis=0).repeat(SUPERSAMPLES, axis=1)
            opaque = np.flatnonzero(mask)
        size = min(count, len(opaque))
        # Stagger the strata so equal-length rows do not all sample the same column.
        golden_ratio = (1 + np.sqrt(5)) / 2
        phase = (np.arange(size) / golden_ratio + .5) % 1
        ids = ((np.arange(size) + phase) * len(opaque) / size).astype(int)
        y, x = np.unravel_index(opaque[ids], mask.shape)
        samples.append(quad_points(index, (x + .5) / mask.shape[1], (y + .5) / mask.shape[0]))
    return tuple(map(np.concatenate, zip(*samples)))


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
