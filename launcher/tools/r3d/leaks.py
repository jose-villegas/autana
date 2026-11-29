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
from r3d.poses import camera_rays
from r3d.ray_query import LAUNCH, RayQuery

# The seed of the probes' jitter.
PROBE_SEED = 1
# Sky pixels touching at a corner are one region.
CONNECTED = np.ones((3, 3), dtype=int)
# Most rounds of re-locking the assembled scene per allocation trial.
ROUNDS = 24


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
        self.source_sky = [~self.query.first_hits(origins, directions)[0] for _, origins, directions in self._batches()]

    def _batches(self):
        """(views, origins, directions) for runs of views of at most LAUNCH rays, a view's rays in rows."""
        start = 0
        while start < len(self.views):
            end, rays = start, 0
            while end < len(self.views) and (end == start or rays + self.views[end][0] * self.views[end][1] <= LAUNCH):
                rays += self.views[end][0] * self.views[end][1]
                end += 1
            traced = [camera_rays(width, height, lens, pose[:3], pose[3:6], 1) for width, height, lens, pose in self.views[start:end]]
            yield self.views[start:end], np.concatenate([o for o, _ in traced]), np.concatenate([d for _, d in traced])
            start = end

    def holes(self, positions, tris):
        """Per hole a mesh shows, the source triangles seen through it."""
        result = RayQuery(positions, tris)
        holes = []
        for (views, origins, directions), source_sky in zip(self._batches(), self.source_sky):
            sky = ~result.blocked(origins, directions)
            if not np.any(sky & ~source_sky):
                continue
            at = 0
            for width, height, _, _ in views:
                rows = slice(at, at + width * height)
                at += width * height
                if not np.any(sky[rows] & ~source_sky[rows]):
                    continue
                masks = view_holes(sky[rows].reshape(height, width), source_sky[rows].reshape(height, width))
                if masks:
                    _, _, seen = self.query.first_hits(origins[rows], directions[rows])
                    holes.extend(np.unique(seen[mask.reshape(-1)]) for mask in masks)
        return holes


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
