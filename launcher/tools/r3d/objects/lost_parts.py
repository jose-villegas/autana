"""Keep the connected parts of a shape: joined into one surface, or each with its own shape."""

from functools import cached_property
import pathlib
import sys

import numpy as np

from ..geometry import BOX_FACES, grouped_indices, object_groups, surface_samples, weld_map
from ..meshopt import ERROR_ABSOLUTE, PRUNE, simplify_with_update
from .detail import SourceSurface
from .joined_shape import joined_surface
from .stand_ins import box_minimum, box_stand_in, shape_at_floor
from .surface_distance import SurfaceDistance

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "device"))
from board import PANEL_HEIGHT, PANEL_WIDTH  # noqa: E402  (path must be set up first)

# At 12 pixels the street light's post stays lost, and at 6 the rule costs half as much again.
LOST_PIXELS = 8
# A restored shape stays within this share of the distance that lost it, so it is never lost itself.
SHAPE_SHARE = 0.5


def connected_parts(points, tris, labels):
    """The connected part of each triangle, joined through welded corners of one label."""
    _, welded = weld_map(points.astype(np.float32), tolerance=None)
    _, corners = np.unique(np.column_stack([welded[tris].ravel(), np.repeat(labels, 3)]), axis=0, return_inverse=True)
    return object_groups(None, np.arange(tris.size).reshape(-1, 3), np.arange(len(tris)), welded=corners.reshape(-1))


def lost_distance(points):
    """LOST_PIXELS in source units, where the object just fits the panel's short side."""
    return LOST_PIXELS * np.ptp(points, axis=0).max() / min(PANEL_WIDTH, PANEL_HEIGHT)


def thickness(corners):
    """The mean thickness of a part's triangles: a long round post's diameter, and zero for a flat sheet."""
    a, b, c = np.moveaxis(corners - corners.mean(axis=(0, 1)), 1, 0)
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2
    return 4 * abs(np.einsum("ij,ij->", a, np.cross(b, c))) / 6 / area if area > 0 else 0.0


def triangle_count(meshes):
    return sum(len(tris) for _, _, tris, _ in meshes)


class LostParts:
    """The connected parts of a shape. One counts as lost with a point farther than `lost` from what is drawn."""

    def __init__(self, points, colours, tris, labels, lost, options):
        self.points, self.colours, self.tris, self.labels = points, colours, tris, labels
        self.lost, self.options, self.shapes, self.wholes = lost, options, {}, {}

    @cached_property
    def by_label(self):
        """{label: [(rows, distance that restores it, samples)]} for each connected part."""
        found = {}
        for rows in grouped_indices(connected_parts(self.points, self.tris, self.labels)).values():
            corners = self.points[self.tris[rows]]
            # No stretch of a part this small is long enough to miss.
            small = np.ptp(corners.reshape(-1, 3), axis=0).max() <= 2 * self.lost
            reach = np.inf if small else max(self.lost, thickness(corners))
            samples = surface_samples(corners, self.lost) if self.lost > 0 else corners.reshape(-1, 3)
            found.setdefault(int(self.labels[rows[0]]), []).append((rows, reach, samples))
        return found

    @staticmethod
    def _beyond(surface, parts):
        """The rows of each part with a point farther than the lost distance from the surface. A surface moved by less
        than a part's own thickness still draws it: a coarse ball is not a lost one."""
        for rows, reach, samples in parts:
            if reach < np.inf and surface.farthest(samples) > reach:
                yield rows

    def completed(self, mesh, held):
        """The meshes that draw `mesh` (positions, colours, triangles, labels) with each label's joined shape in place of
        its faces where that is cheaper than those with the parts they lost, and those parts beside them where not."""
        p, c, t, m = mesh
        surface = SurfaceDistance(p[t]) if len(t) else None
        keep, added = np.ones(len(t), dtype=bool), []
        for label, parts in self.by_label.items():
            faces = np.count_nonzero(m == label)
            lost = self._beyond(surface, parts) if faces else (rows for rows, _, _ in parts)
            shapes = [self.shape(rows) for rows in lost]
            whole = self.joined(label, held)
            if whole and triangle_count(whole) < faces + triangle_count(shapes):
                keep &= m != label
                shapes = whole
            added.extend(shapes)
        return [(p, c, t[keep], m[keep]), *added]

    def joined(self, label, held):
        """The meshes that draw the label's parts as one closed surface, at the count that is cheapest with the shapes
        of the parts it still loses and passes a collapse's shape checks. None with a held vertex or a single part."""
        parts = self.by_label[label]
        rows = np.concatenate([part[0] for part in parts])
        used = np.unique(self.tris[rows])
        if len(parts) < 2 or held is not None and np.any(held[used]):
            return None
        if label not in self.wholes:
            self.wholes[label] = self._joined(label, parts, rows, used)
        return self.wholes[label]

    def _joined(self, label, parts, rows, used):
        from scipy.spatial import cKDTree

        from .allocate import GRID_STEP, Piece

        lost = self.lost
        cell = lost / LOST_PIXELS
        points, tris = joined_surface(self.points[self.tris[rows]], cell, 2 * lost)
        source, search = Piece("", self.points[used], np.searchsorted(used, self.tris[rows]), 1), cKDTree(self.points[used])
        samples, within = np.concatenate([part[2] for part in parts]), SurfaceDistance(self.points[self.tris[rows]])
        # The closed gaps already stand off the source.
        off = max(lost, within.farthest(surface_samples(points[tris], lost))) if len(tris) else 0.0
        owner = np.repeat(np.arange(len(parts)), [len(part[2]) for part in parts])
        joints = {}

        def joint(k):
            """Where part `k` touches the others."""
            if k not in joints:
                joints[k] = parts[k][2][cKDTree(samples[owner != k]).query(parts[k][2])[0] <= 2 * cell]
            return joints[k]

        best, least, count = None, len(rows), len(BOX_FACES)
        while count < least and len(tris):
            p, _, t, _ = simplify_with_update(points, np.zeros_like(points), tris, count, 0.0, PRUNE)
            count = int(np.ceil(count * np.sqrt(GRID_STEP)))
            if not len(t):
                continue
            # Both ways: every part can lie near a surface that also cuts across the space between them.
            if within.farthest(surface_samples(p[t], lost)) > off:
                continue
            surface = SurfaceDistance(p[t])
            gone = [k for k, part in enumerate(parts) if list(self._beyond(surface, [part]))]
            # A part drawn beside a surface that no longer reaches it would leave a gap.
            if any(surface.farthest(joint(k)) > SHAPE_SHARE * lost for k in gone):
                continue
            meshes = [(p, self.colours[used[search.query(p)[1]]], t, np.full(len(t), label)),
                      *(self.shape(parts[k][0]) for k in gone)]
            corners = np.concatenate([own[faces] for own, _, faces, _ in meshes])
            if len(corners) < least and source.matches_shape(corners.reshape(-1, 3), np.arange(corners.size // 3).reshape(-1, 3)):
                best, least = meshes, len(corners)
        return best

    def shape(self, rows):
        """(positions, colours, triangles, labels) of the part's simplest shape within SHAPE_SHARE of the lost distance."""
        used, tris = np.unique(self.tris[rows], return_inverse=True)
        tris = tris.reshape(-1, 3)
        key = int(rows[0])
        if key not in self.shapes:
            self.shapes[key] = self._shape(self.points[used], self.colours[used], tris, self.labels[rows],
                                           SHAPE_SHARE * self.lost)
        return self.shapes[key]

    def _shape(self, points, colours, tris, labels, error):
        source = SourceSurface(points, tris)
        least = box_minimum(points, tris)
        if least < len(tris):
            box = box_stand_in(points, colours, tris, labels)
            corners = box.positions[box.tris]
            # Both ways: a box round an open frame lies near all of the frame, and fills its opening.
            if (source.error(box.positions, box.tris) <= error
                    and SurfaceDistance(points[tris]).farthest(surface_samples(corners, error)) <= error / SHAPE_SHARE):
                return box.positions, box.rgb, box.tris, box.materials
        whole = points, tris, colours

        def run(asked):
            p, c, t, _ = simplify_with_update(points, colours, tris, 0, 0.0, ERROR_ABSOLUTE, vertex_lock=source.flap_locks,
                                              target_error=asked)
            return whole if len(t) == len(tris) else (p, t, c)

        p, t, c = source.measured(error, run, whole)[0]
        if len(t) < least:
            floor = shape_at_floor(points, colours, tris, labels, self.options, None)
            return floor.positions, floor.rgb, floor.tris, floor.materials
        return p, c, t, np.full(len(t), labels[0])