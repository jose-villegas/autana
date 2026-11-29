"""Sky a simplified mesh shows through its walls, and the source vertices that close it.

A source built from pieces that only overlap is not one surface: wherever a simplified piece moves off its source,
at a border or across a curve, the piece behind may no longer cover the gap. `LeakProbes` looks at the source from
probes spread through the camera's region (views/probes.py's placement), each through six cube faces, and from
`path` views when given. In a view, the pixels where a simplified mesh shows sky form connected
regions; a region with no pixel of the source's own sky is a hole. `pins` answers each hole with one source vertex
to lock: the vertex of the source triangles seen through the hole that lies farthest from the simplified surface,
the farthest-point step of Douglas and Peucker's line reduction, taken on a surface and only where sky shows.
simplify.py locks the pins and simplifies again until no view has a hole, ROUNDS run out or the locks would
break the pass's budget.
"""

import numpy as np
from scipy import ndimage

from r3d.views import probes
from r3d.geometry import face_normals, nearest_triangles, triangle_search
from r3d.poses import camera_basis, camera_rays, focal_px
from r3d.ray_query import LAUNCH, RayQuery

# The seed of the probes' jitter.
PROBE_SEED = 1
# Sky pixels touching at a corner are one region.
CONNECTED = np.ones((3, 3), dtype=int)
# Most rounds of re-locking the assembled scene per allocation trial.
ROUNDS = 24
# Pad projected bounds for the float32 ray origin, direction and intersection.
RAY_ROUNDING = 32 * np.finfo(np.float32).eps
BOX_CORNERS = np.indices((2, 2, 2)).reshape(3, -1).T


def changed_bounds(before, after):
    """Conservative bounds on the float32 faces whose coverage can change between two meshes."""
    old, new = (np.ascontiguousarray(points[faces], dtype=np.float32)
                for points, _, faces, _ in (before, after))
    if np.array_equal(old, new):
        return None
    face = np.dtype((np.void, old.dtype.itemsize * np.prod(old.shape[1:])))
    different = np.setxor1d(old.ravel().view(face), new.ravel().view(face))
    if not len(different):
        return None
    corners = different.view(np.float32).reshape(-1, 3)
    return np.stack([corners.min(axis=0), corners.max(axis=0)])


def _changed_pixels(view, corners, scales):
    """Pixels whose rays can reach a changed mesh's old or new bounds. None means the whole view."""
    if not len(corners):
        return np.empty(0, dtype=int)
    width, height, lens, pose = view
    eye = np.asarray(pose[:3], dtype=np.float32).astype(float)
    right, up, forward = camera_basis(pose[3:6])
    focal = focal_px(width, height, lens)
    size = np.array([width, height])
    pad = RAY_ROUNDING * np.maximum(scales, np.abs(eye).max())
    relative = corners + (2 * BOX_CORNERS - 1) * pad[:, None, None] - eye
    depth = relative @ forward
    xy = relative @ np.stack([right, -up], axis=1)
    extent = depth[..., None] * (size / 2 / focal)
    outside = np.all(xy > extent, axis=1) | np.all(-xy > extent, axis=1)
    visible = (depth.max(axis=1) >= 0) & ~outside.any(axis=1)
    depth, xy = depth[visible], xy[visible]
    if np.any(depth <= 0):
        return None
    screen = xy * (focal / depth[..., None]) + size / 2
    lo = np.clip(np.floor(screen.min(axis=1)), 0, size).astype(int)
    hi = np.clip(np.ceil(screen.max(axis=1)), 0, size).astype(int)
    if np.any(np.all(lo == 0, axis=1) & np.all(hi == size, axis=1)):
        return None
    affected = np.zeros((height, width), dtype=bool)
    for (left, top), (right, bottom) in zip(lo, hi):
        affected[top:bottom, left:right] = True
    return np.flatnonzero(affected)


class LeakProbes:
    """Views of a source mesh: cube faces from probes in `region` ((lo, hi), or the source's bounds when None),
    then the `path` views ((width, height, lens, poses) as views/probes.py's select takes them, or None)."""

    def __init__(self, positions, tris, region, near, path=None):
        self.positions, self.tris = np.asarray(positions, dtype=float), np.asarray(tris)
        lo, hi = region if region is not None else (self.positions.min(axis=0), self.positions.max(axis=0))
        self.query = RayQuery(self.positions, self.tris)
        poses, _ = probes.region_poses(self.query, face_normals(self.positions, self.tris)[0], lo, hi,
                                       probes.spacing_for(lo, hi, None, near), near, PROBE_SEED)
        face = probes.PROBE_FACE
        self.views = [(face, face, probes.FACE_LENS, pose) for pose in poses]
        if path is not None:
            width, height, lens, poses = path
            self.views += [(width, height, lens, pose) for pose in poses]
        self.source_sky = [~self.query.first_hits(origins, directions)[0]
                           for _, _, origins, directions in self._batches()]

    def _batches(self, changed=None):
        """Views, pixel selections and rays in launches bounded by the full view sizes."""
        if changed is not None:
            bounds = np.asarray(changed, dtype=float).reshape(-1, 2, 3)
            corners = bounds[:, BOX_CORNERS, np.arange(3)]
            scales = np.abs(bounds).max(axis=(1, 2))
        start = 0
        while start < len(self.views):
            end, rays = start, 0
            while end < len(self.views) and (end == start or rays + self.views[end][0] * self.views[end][1] <= LAUNCH):
                rays += self.views[end][0] * self.views[end][1]
                end += 1
            views = self.views[start:end]
            pixels = [None if changed is None else _changed_pixels(view, corners, scales) for view in views]
            traced = [camera_rays(width, height, lens, pose[:3], pose[3:6], 1, pixels=selected)
                      for (width, height, lens, pose), selected in zip(views, pixels)]
            yield views, pixels, np.concatenate([o for o, _ in traced]), np.concatenate([d for _, d in traced])
            start = end

    def holes(self, positions, tris, *, previous=None, changed=()):
        """Source triangles visible through each hole. Reuse the previous sky outside changed bounds."""
        result = RayQuery(positions, tris)
        holes = []
        incremental = bool(previous)
        batches = self._batches(changed if incremental else None)
        for batch, ((views, pixels, origins, directions), source_sky) in enumerate(zip(batches, self.source_sky)):
            traced = ~result.blocked(origins, directions) if len(origins) else np.empty(0, dtype=bool)
            if incremental:
                sky, records = previous[batch]
            else:
                sky = traced
                records = [()] * len(views)
                if previous is not None:
                    previous.append((sky, records))
                if not np.any(sky & ~source_sky):
                    continue
            at = start = 0
            for i, ((width, height, lens, pose), selected) in enumerate(zip(views, pixels)):
                rows = slice(at, at + width * height)
                at += width * height
                view_sky, source = sky[rows], source_sky[rows]
                if incremental:
                    count = len(view_sky) if selected is None else len(selected)
                    update = traced[start:start + count]
                    start += count
                    selection = slice(None) if selected is None else selected
                    if np.array_equal(view_sky[selection], update):
                        holes.extend(records[i])
                        continue
                    view_sky[selection] = update
                records[i] = self._view_holes(view_sky, source, width, height, lens, pose)
                holes.extend(records[i])
        return holes

    def _view_holes(self, sky, source, width, height, lens, pose):
        if not np.any(sky & ~source):
            return ()
        masks = view_holes(sky.reshape(height, width), source.reshape(height, width))
        if not masks:
            return ()
        union = np.logical_or.reduce(masks).ravel()
        rays = camera_rays(width, height, lens, pose[:3], pose[3:6], 1, pixels=np.flatnonzero(union))
        _, _, seen = self.query.first_hits(*rays)
        return [np.unique(seen[mask.ravel()[union]]) for mask in masks]


def view_holes(sky, source_sky):
    """The holes of one view, a mask each: the connected regions of `sky` (pixels where a mesh shows sky) that
    hold no pixel of `source_sky` (where the source shows it too). A region that reaches the source's sky is the
    mesh's outline moving, not a hole."""
    label, regions = ndimage.label(sky, CONNECTED)
    return [label == region for region in np.setdiff1d(np.arange(1, regions + 1), label[source_sky])]


def pins(positions, tris, holes, result_positions, result_tris, free, ownership=None):
    """One vertex per hole, the farthest first: of the vertices of its triangles (rows of `tris`) that `free`
    allows, the one farthest from the result's surface. A hole with no free vertex gets none, and holes that choose
    one vertex share it."""
    if not len(result_tris):
        return np.empty(0, dtype=np.int64)
    search = triangle_search(result_positions[result_tris])
    picked = {}
    for seen in holes:
        corners = tris[seen]
        allowed = free[corners]
        if ownership is not None:
            row_pass, vertex_pass = ownership
            allowed &= row_pass[seen, None] == vertex_pass[corners]
        candidates = np.unique(corners[allowed])
        if len(candidates):
            distance = nearest_triangles(positions[candidates], search)[2]
            picked[int(candidates[np.argmax(distance)])] = float(distance.max())
    return np.array(sorted(picked, key=lambda vertex: (-picked[vertex], vertex)), dtype=np.int64)
