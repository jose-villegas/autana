"""Propose crossed card planes and compare their silhouettes with the source."""

from types import SimpleNamespace

import numpy as np

from r3d.texture import texture_asset
from r3d.cards import decide, CARD_RING_VIEWS
from r3d.cards.choose import card_from, plane_axes
from r3d.geometry import principal_frame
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


def silhouette_iou(src, group, shape, query, faces, keep_alpha, face_lens):
    """Mean silhouette overlap over faces where either mesh shows the group."""
    report = score_views(src, group, shape, query, faces, keep_alpha, face_lens)
    return None if report is None else report['iou']


def score_views(src, group, shape, query, faces, keep_alpha, face_lens):
    """Silhouette IoU by view, plus pooled hit counts, precision and recall."""
    if not len(faces):
        return None
    other = ~decide.replaced_triangles(src, [shape['rule']['match']])
    candidate = replace_with_cards(src, shape, group.copies, other)
    predicted = RayQuery(candidate.p, candidate.tri_v, hit_filter=AlphaTest(candidate, keep_alpha))
    intersection = union = expected_count = predicted_count = 0
    by_view = []
    for pose in faces:
        origins, directions = camera_rays(probes.SELECT_SIZE, probes.SELECT_SIZE, face_lens, pose[:3], pose[3:], 1)
        hit, _, tri = query.first_hits(origins, directions)
        expected = hit & ~other[np.where(hit, tri, 0)]
        hit, _, tri = predicted.first_hits(origins, directions)
        actual = hit & (candidate.tri_m[np.where(hit, tri, 0)] >= len(src.textures))
        common = int(np.count_nonzero(expected & actual))
        either = int(np.count_nonzero(expected | actual))
        if either:
            by_view.append(common / either)
        intersection += common
        union += either
        expected_count += int(np.count_nonzero(expected))
        predicted_count += int(np.count_nonzero(actual))
    return dict(faces=len(faces), intersection=intersection, union=union,
                expected=expected_count, predicted=predicted_count,
                iou=sum(by_view) / len(by_view) if by_view else None,
                precision=intersection / predicted_count if predicted_count else None,
                recall=intersection / expected_count if expected_count else None)


def replace_with_cards(src, shape, copies, keep, *, nearest=False, source_alpha=True, mask_mips=False):
    """Replace selected triangles with packed card pages at the given copies.

    With mask_mips, a page's mips occupy consecutive material slots starting at the base level.
    """
    cards = placed_cards(shape, copies, nearest=nearest, mask_mips=mask_mips)
    textures = list(src.textures) if source_alpha else [None] * len(src.textures)
    masks = range(len(textures), len(textures) + len(cards.textures)) if nearest else ()
    source_uvs = src.tri_t[keep] if len(src.uv) else np.zeros_like(src.tri_t[keep])
    return with_triangles(src, p=np.concatenate([src.p, cards.p]),
                          uv=np.concatenate([src.uv.reshape(-1, 2), cards.uv]), textures=textures + cards.textures,
                          nearest_textures=masks,
                          tri_v=np.concatenate([src.tri_v[keep], cards.tri_v + len(src.p)]),
                          tri_t=np.concatenate([source_uvs, cards.tri_t + len(src.uv)]),
                          tri_m=np.concatenate([src.tri_m[keep], cards.tri_m + len(textures)]))


def card_yaw(direction):
    """Rotation that faces copy-local +Z toward the eye in the horizontal plane."""
    x, _, z = direction
    horizontal = np.hypot(x, z)
    if not horizontal:
        return np.eye(len(direction))
    sine, cosine = x / horizontal, z / horizontal
    return np.array([[cosine, 0, sine], [0, 1, 0], [-sine, 0, cosine]])


def placed_cards(shape, copies, *, nearest=False, mask_mips=False):
    """The placed card triangles and their atlas textures, with no background geometry."""
    textures = []
    page_materials = []
    for page in shape['pages']:
        page_materials.append(len(textures))
        for level in page.levels if mask_mips else page.levels[:1]:
            indices = np.asarray(level)
            rgba = np.ones((*indices.shape, 4))
            rgba[..., 3] = indices != texture_asset.CUT
            if page.format == texture_asset.INDEX4_CUT:
                palette = np.asarray(page.palette) / texture_asset.ONE
                rgba[..., :3] = palette[indices] ** texture_asset.GAMMA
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
    card_materials = np.take(page_materials, shape['page_of_card'])
    return SimpleNamespace(p=positions, uv=np.tile(uvs, (len(copies), 1)), textures=textures,
                           nearest_textures=range(len(textures)) if nearest else (),
                           tri_v=tris, tri_t=tris, tri_m=np.tile(np.repeat(card_materials, faces_per_card), len(copies)))
