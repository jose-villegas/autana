"""Small triangle meshes for the r3d tests and the bake figures: just enough to build a floor and a wall and ask rays
about them."""

from types import SimpleNamespace

import numpy as np

from r3d.import_settings import LIGHT_MODE_BAKED, load_light
from r3d.geometry import BOX_FACES, corner_normals
from r3d.light import LIGHT_GAMMA
from r3d.ray_query import RayQuery
from tests import r3d_env  # noqa: F401  (keeps Windows LLVM loaded until exit)


class Soup:
    def __init__(self, vertices, faces):
        self.vertices = np.asarray(vertices, dtype=np.float64)
        self.faces = np.asarray(faces, dtype=np.int64)

    def apply_translation(self, offset):
        self.vertices = self.vertices + np.asarray(offset, dtype=np.float64)


def box(extents):
    """An axis-aligned box centred on the origin with outward-facing triangles."""
    half = np.asarray(extents, dtype=np.float64) / 2.0
    corners = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], dtype=np.float64) * half
    soup = Soup(corners, BOX_FACES)
    centre = corners.mean(axis=0)
    for index, (a, b, c) in enumerate(soup.faces):
        normal = np.cross(corners[b] - corners[a], corners[c] - corners[a])
        if np.dot(normal, corners[a] - centre) < 0:
            soup.faces[index] = (a, c, b)
    return soup


def concatenate(parts):
    offsets = np.cumsum([0] + [len(part.vertices) for part in parts[:-1]])
    return Soup(np.concatenate([part.vertices for part in parts]),
                np.concatenate([part.faces + offset for part, offset in zip(parts, offsets)]))


def rays(soup):
    """The ray queries of a mesh built here."""
    return RayQuery(soup.vertices, soup.faces)


class Open:
    """Ray queries without a mesh, on `ray_query.VARIANT`: nothing blocks."""

    def __init__(self):
        from r3d import mitsuba_reference, ray_query

        self.mi = mitsuba_reference.import_mitsuba()
        self.mi.set_variant(ray_query.VARIANT)

    def device_blocked(self, ray, active=True):
        import drjit as dr

        return dr.zeros(self.mi.Bool, dr.width(ray.d))

    positions, tris = np.empty((0, 3)), np.empty((0, 3), int)

    def first_hits(self, origins, directions):
        return np.zeros(len(origins), bool), np.zeros(len(origins)), np.zeros(len(origins), int)


def sun(direction=(0, 1, 0), color=(1, 1, 1), intensity=1):
    light = load_light(dict(type="directional", mode=LIGHT_MODE_BAKED, color=list(color), intensity=intensity),
                       [0, 0, 0], "test light")
    light["direction"] = direction
    return light


def lamp(position, range_, cone=None, rotation=(0, 0, 0), color=(1, 1, 1), intensity=1):
    """A baked point light, or with `cone` (inner, outer degrees) a spot shining down -Y turned by `rotation`."""
    fields = dict(type="point" if cone is None else "spot", mode=LIGHT_MODE_BAKED, color=list(color),
                  intensity=intensity, range=range_)
    if cone is not None:
        fields.update(inner_angle=cone[0], outer_angle=cone[1])
    return load_light(fields, list(rotation), "test light", position)


# The bounce scene: a large floor facing +y at y = 0 and a large wall at x = 0 facing it, lit by a sun on the wall's
# side. Its bounced light is known in closed form at the wall's foot.
BIG = 400.0
SUN = sun([0.6, 1.0, 0.0], intensity=2.0)


def grey(albedo):
    """The Kd that decodes to `albedo`, as the export reads an untextured material."""
    return (albedo ** (1 / LIGHT_GAMMA),) * 3


def corridor(albedo=0.5, wall_faces_floor=True, wall_kd=None, wall_height=BIG):
    """The floor (material 0) and the wall (material 1) as a bake source; `wall_kd` colours the wall."""
    floor = [[0, 0, BIG], [BIG * 2, 0, BIG], [BIG * 2, 0, -BIG], [0, 0, -BIG]]
    wall = [[0, 0, -BIG], [0, 0, BIG], [0, wall_height, BIG], [0, wall_height, -BIG]]
    if wall_faces_floor:
        wall = wall[::-1]
    corners, tris, tri_m = [], [], []
    for index, quad in enumerate((floor, wall)):
        base = 4 * index
        corners += quad
        tris += [[base, base + 1, base + 2], [base, base + 2, base + 3]]
        tri_m += [index] * 2
    p, tri_v = np.array(corners, dtype=float), np.array(tris)
    source = SimpleNamespace(double_sided=(), colors=None, p=p, uv=np.zeros((8, 2)), tri_v=tri_v, tri_t=tri_v, tri_m=np.array(tri_m),
                             names=["floor", "wall"],
                             materials={"floor": {"Kd": grey(albedo)}, "wall": {"Kd": wall_kd or grey(albedo)}},
                             textures=[None, None])
    source.corner_normals = corner_normals(p, tri_v)
    return source


def path_light(source=None, double=(), bounces=1, rays=256, boost=1.0, lights=(SUN,)):
    """The bake's bounced light over `source` (the corridor by default)."""
    from r3d.path_bake import PathLight

    return PathLight(source or corridor(), list(lights), set(double), SimpleNamespace(bounces=bounces, rays=rays), boost)


def floor_points(xs, height=0.0):
    """Points at x = `xs` and y = `height` (a number or one per point), facing +y as the corridor's floor does."""
    xs = np.asarray(xs, dtype=float)
    points = np.stack([xs, np.broadcast_to(height, xs.shape), np.zeros_like(xs)], axis=1)
    return points, np.tile([0.0, 1.0, 0.0], (len(xs), 1))


def sphere(seed):
    from scipy.spatial import ConvexHull

    points = np.random.default_rng(seed).normal(size=(120, 3))
    points /= np.linalg.norm(points, axis=1)[:, None]
    return points, ConvexHull(points).simplices


def subdivided(points, triangles):
    """Every triangle split in four at its edge midpoints: the same surface, triangulated differently."""
    points, faces, middle = [np.asarray(p, dtype=np.float64) for p in points], [], {}

    def midpoint(a, b):
        key = (min(a, b), max(a, b))
        if key not in middle:
            middle[key] = len(points)
            points.append((points[a] + points[b]) / 2)
        return middle[key]

    for a, b, c in triangles:
        ab, bc, ca = midpoint(a, b), midpoint(b, c), midpoint(c, a)
        faces += [[a, ab, ca], [ab, b, bc], [ca, bc, c], [ab, bc, ca]]
    return np.array(points), np.array(faces)


def edge_counts(faces):
    edges = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    return np.unique(edges, axis=0, return_counts=True)[1]


def split_sphere(seed, seam, report=None):
    from r3d.simplify import Allocation

    points, faces = sphere(seed)
    owners = (points[faces].mean(axis=1)[:, 0] > 0).astype(int)
    allocation = Allocation(tri_o=owners, object_names=('left', 'right'), material_names=('plain',), report=report,
                            meshes=({'match': {'object': 'left'}, 'seam': seam},))
    return points, faces, owners, allocation
