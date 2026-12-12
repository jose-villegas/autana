"""Propose crossed card planes and compare their silhouettes with the source."""

import numpy as np

from r3d.cards import decide, CARD_RING_VIEWS
from r3d.cards.bake import silhouette_rule
from r3d.cards.choose import card_from, plane_axes
from r3d.cards.switch_inputs import bake_inputs
from r3d.geometry import principal_frame
from r3d.leaks import BOX_CORNERS, changed_pixels
from r3d.light import AlphaTest
from r3d.mesh_source import with_triangles
from r3d.obj import Texture
from r3d.objects.instances import place, place_triangles
from r3d.poses import WORLD_UP, camera_rays
from r3d.ray_query import RayQuery
from r3d.texture.uv_transfer import UV_SHIFT
from r3d.views import probes


CROSSED_VERTICAL_CARDS = 3


def crossed_planes(points, area):
    """Planes through the area centroid, normal to the three principal axes in both signs."""
    if not area.sum():
        return []
    centre, axes, local = principal_frame(points, area)
    # Plane order breaks ties in greedy selection.
    order = np.argsort(area @ (local ** 2))
    return [(centre, sign * axes[:, axis]) for axis in order for sign in (1, -1)]


def bounded_card(card, bounds, up):
    """Keep the upright and top quads inside the source bounds."""
    normal, centre = card['n'], card['c']
    a, b = plane_axes(normal)
    if abs(normal @ up) < 1:
        b = up if b @ up > 0 else -up
    bounds = np.stack([bounds.min(axis=0), bounds.max(axis=0)]) - centre
    limits = []
    for axis in (a, b):
        used = np.abs(axis) > np.finfo(float).eps
        distances = bounds[:, used] / axis[used]
        limits.append((distances.min(axis=0).max(), distances.max(axis=0).min()))
    lo, hi = np.asarray(limits).T
    return dict(card, a=a, b=b, lo=lo, hi=hi) if (hi > lo).all() else card


def crossed_cards(points, area, bounds, *, bounded=False):
    """Silhouette cards through the opaque centroid, with depth reaching the source vertices."""
    if not area.sum():
        return []
    centre, _, _ = principal_frame(points, area)
    up = np.asarray(WORLD_UP)
    horizontal = points - np.outer(points @ up, up)
    _, axes, local = principal_frame(horizontal, area)
    principal = (axes[:, np.argmax(area @ (local ** 2))] if np.any(np.ptp(horizontal, axis=0))
                 else np.eye(len(up))[np.argmin(np.abs(up))])
    tangent = np.cross(up, principal)
    if bounded:
        # A bounded card cannot leave the source box, so a diagonal one shrinks to the box's thin side. Two cards on
        # the principal axes, the one facing across the shape first, keep its widest and its side outline whole.
        normals = np.stack([tangent, principal])
    else:
        angles = np.linspace(0., np.pi, CROSSED_VERTICAL_CARDS, endpoint=False)
        normals = np.outer(np.cos(angles), principal) + np.outer(np.sin(angles), tangent)
    # Ray origins and mesh vertices are stored as float32 by the tracer.
    padding = np.spacing(np.float32(np.abs(bounds).max()))
    cards = []
    for normal in (*normals, up):
        card = card_from(centre, normal, points, epsilon=0.)
        if bounded:
            card = bounded_card(card, bounds, up)
        if not (card['hi'] > card['lo']).all():
            continue
        depth = (bounds - card['c']) @ normal
        cards.append(dict(card, depth=(depth.min() - padding, depth.max() + padding), silhouette=True))
    return cards


def ring_directions():
    azimuths = np.linspace(0., 2 * np.pi, CARD_RING_VIEWS, endpoint=False)
    return np.column_stack([np.cos(azimuths), np.zeros_like(azimuths), np.sin(azimuths)])


def ring_views(points, area, copies, training, camera_floor):
    """Face the first copy from a ring at the camera floor, raised to the group's lower edge."""
    if camera_floor is None or not len(training) or not area.sum():
        return []
    centre, _, _ = principal_frame(points, area)
    first = copies[0]
    local = place(centre[None] - first.position, first.linear.T, 0.)
    centres = np.concatenate([place(local, copy.linear, copy.position) for copy in copies])
    eyes = np.asarray(training)[:, :3]
    radius = np.median(np.linalg.norm(eyes[:, None] - centres, axis=2).min(axis=1))
    if not radius:
        return []
    eyes = centre + radius * ring_directions()
    eyes[:, 1] = max(camera_floor, points[:, 1].min())
    return np.column_stack([eyes, centre - eyes])


def card_prediction(src, group, shape, targets, keep_alpha):
    """One occluding scene for all views of a placement."""
    candidate = replace_with_cards(src, shape, group.copies, ~targets, nearest=group.unit is not None)
    return candidate, RayQuery(candidate.p, candidate.tri_v, hit_filter=AlphaTest(candidate, keep_alpha))


def silhouette_iou(src, group, shape, query, faces, keep_alpha, face_lens, *, targets=None, prediction=None):
    """Mean silhouette overlap over faces where either mesh shows the group."""
    report = score_views(src, group, shape, query, faces, keep_alpha, face_lens, targets=targets, prediction=prediction)
    return None if report is None else report['iou']


def score_views(src, group, shape, query, faces, keep_alpha, face_lens, *, targets=None, prediction=None):
    """Silhouette IoU by view, plus pooled hit counts, precision and recall."""
    if not len(faces):
        return None
    if targets is None:
        targets = decide.replaced_triangles(src, [shape['rule']['match']], keep_alpha=keep_alpha)
    unit = group.unit is not None
    samples, keep = silhouette_rule(unit)
    candidate, predicted = prediction or card_prediction(src, group, shape, targets, keep_alpha)

    def silhouette(hits):
        return hits.reshape(-1, samples ** 2).mean(axis=1) >= keep

    side = probes.SELECT_SIZE
    if unit:
        side = min(bake_inputs()[0])
        owners = np.full(len(targets), -1, int)
        objects = [int(copy.object_name) for copy in group.copies]
        placed = candidate.p[len(src.p):].reshape(len(objects), -1, 3)
        bounds = []
        for index, obj in enumerate(objects):
            rows = group.units[obj].unit.triangles
            owners[rows] = index
            points = np.concatenate([src.p[src.tri_v[rows]].reshape(-1, 3), placed[index]])
            bounds.append([points.min(axis=0), points.max(axis=0)])
        corners = np.asarray(bounds)[:, BOX_CORNERS, np.arange(3)]
        scales = np.abs(bounds).max(axis=(1, 2))
        seen = np.zeros(len(objects), int)
        covered = np.zeros_like(seen)
        first_card = len(candidate.tri_v) - len(objects) * len(shape['tris'])
    intersection = union = expected_count = predicted_count = 0
    by_view = []
    for pose in faces:
        pixels = changed_pixels((side, side, face_lens, pose), corners, scales) if unit else None
        if pixels is not None and not len(pixels):
            continue
        origins, directions = camera_rays(side, side, face_lens, pose[:3], pose[3:], samples, pixels=pixels)
        hit, _, tri = query.first_hits(origins, directions)
        expected = hit & targets[np.where(hit, tri, 0)]
        hit, _, card = predicted.first_hits(origins, directions)
        actual = hit & (candidate.tri_m[np.where(hit, card, 0)] >= len(src.textures))
        if unit:
            reference = np.full(len(expected), -1, int)
            reference[expected] = owners[tri[expected]]
            drawn = np.where(actual, (card.astype(int) - first_card) // len(shape['tris']), -1)
            for index in np.unique(reference[expected]):
                visible = silhouette(reference == index)
                seen[index] += visible.sum()
                covered[index] += (visible & silhouette(drawn == index)).sum()
            expected, actual = silhouette(expected), silhouette(actual)
        common = int(np.count_nonzero(expected & actual))
        either = int(np.count_nonzero(expected | actual))
        if either:
            by_view.append(common / either)
        intersection += common
        union += either
        expected_count += int(np.count_nonzero(expected))
        predicted_count += int(np.count_nonzero(actual))
    report = dict(faces=len(faces), intersection=intersection, union=union,
                  expected=expected_count, predicted=predicted_count,
                  iou=sum(by_view) / len(by_view) if by_view else None,
                  precision=intersection / predicted_count if predicted_count else None,
                  recall=intersection / expected_count if expected_count else None)
    if unit:
        report['object_coverage'] = {obj: float(c / n) if n else 0. for obj, c, n in zip(objects, covered, seen)}
    return report


def replace_with_cards(src, shape, copies, keep, *, nearest=False, source_alpha=True, mask_mips=False):
    """Replace selected triangles with packed card pages at the given copies.

    With mask_mips, a page's mips occupy consecutive material slots starting at the base level.
    """
    textures = list(src.textures) if source_alpha else [None] * len(src.textures)
    page_materials = []
    for page in shape['pages']:
        page_materials.append(len(textures))
        for level in page.levels if mask_mips else page.levels[:1]:
            mask = np.asarray(level)
            rgba = np.ones((*mask.shape, 4))
            rgba[..., 3] = mask
            textures.append(Texture.from_levels([rgba]))
    placed = [place_triangles(shape['positions'], shape['tris'], copy) for copy in copies]
    stride = len(shape['positions'])
    positions = np.concatenate([points for points, _ in placed])
    tris = np.concatenate([triangles + k * stride for k, (_, triangles) in enumerate(placed)])
    page_sides = [len(page.levels[0]) for page in shape['pages']]
    vertices_per_card = len(shape['positions']) // len(shape['page_of_card'])
    vertex_sides = np.repeat(np.take(page_sides, shape['page_of_card']), vertices_per_card)
    uvs = shape['vertex_uvs'] / ((1 << UV_SHIFT) * vertex_sides[:, None])
    faces_per_card = len(shape['tris']) // len(shape['page_of_card'])
    uvs = np.column_stack([uvs[:, 0], 1 - uvs[:, 1]])
    masks = range(len(src.textures), len(textures)) if nearest else ()
    source_uvs = src.tri_t[keep] if len(src.uv) else np.zeros_like(src.tri_t[keep])
    card_materials = np.take(page_materials, shape['page_of_card'])
    return with_triangles(src, p=np.concatenate([src.p, positions]),
                          uv=np.concatenate([src.uv.reshape(-1, 2), np.tile(uvs, (len(copies), 1))]), textures=textures,
                          nearest_textures=masks,
                          tri_v=np.concatenate([src.tri_v[keep], tris + len(src.p)]),
                          tri_t=np.concatenate([source_uvs, tris + len(src.uv)]),
                          tri_m=np.concatenate([src.tri_m[keep], np.tile(
                              np.repeat(card_materials, faces_per_card), len(copies))]))
