"""Sky a simplified mesh shows through its walls, and the source vertices that close it.

A source built from pieces that only overlap is not one surface: wherever a simplified piece moves off its source,
at a border or across a curve, the piece behind may no longer cover the gap. `LeakProbes` looks at the source from
probes spread through the camera's region (views/probes.py's placement), each through six cube faces.
Holes are connected regions of flagged sky pixels. A sky pixel is flagged if its region
holds no source sky or it lies more than REACH probe pixels from the source's sky. `pins` answers each hole with one
source vertex to lock: the vertex of the source triangles seen through the hole that lies farthest from the simplified surface,
the farthest-point step of Douglas and Peucker's line reduction, taken on a surface and only where sky shows.
simplify.py locks the pins and simplifies again until no view has a hole, ROUNDS run out or the locks would
break the pass's budget.
"""

from copy import copy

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
# Simplification can move an outline by this many probe pixels.
# Sky beyond that reach is a hole even if it joins the source's sky.
REACH = 3
# A hit past this multiple of the source distance counts as see-through.
BEHIND = 1.5
# Openings of fewer probe pixels stay open.
OPENING_PIXELS = 16
# Between the probes, eyes at most a probe spacing above a floor glance around through faces of GLANCE_FACE pixels, from
# a grid of up to GLANCE_EYES cells. An opening they glimpse, except in a double-sided sheet such as leaves, is judged
# from the one that sees most of it, through a face of NEAR_FACE pixels: at most NEAR_VIEWS. First come those that show
# most sky level or upwards, since looking down through a gap meets the ground.
GLANCE_EYES = 32768
GLANCE_FACE = 32
# As fine as a probe's face, and half as wide.
NEAR_FACE, NEAR_LENS = probes.PROBE_FACE // 2, probes.FACE_LENS / 2
NEAR_VIEWS = 512
# Those views are closed this many at a time, so that room for few triangles goes to the largest openings.
NEAR_STEP = 32
# Least upward part of a floor's normal.
FLOOR_UP = 0.5
# A picture is hidden by a surface this share of the shared error in front of it.
PICTURE_SHARE = 0.01
# Points of a wrong region whose own source surface is looked up.
REGION_POINTS = 64
# A see-through region must contain a square this many pixels on a side.
OPENING = 3


def see_through_count(source_depth, fit_depth):
    """Count see-through pixels in two view depth images with infinite depth for misses."""
    past = np.isfinite(source_depth) & (fit_depth > BEHIND * source_depth)
    return np.count_nonzero(ndimage.binary_opening(past, np.ones((OPENING, OPENING), bool)))


def probe_depth(query, origins, directions):
    """First-hit distances for probe rays, with infinite depth for misses."""
    hit, distance, _ = query.first_hits(origins, directions)
    return np.where(hit, distance, np.inf)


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


def changed_pixels(view, corners, scales):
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


def view_batches(views, changed=None, *, wanted=None, samples=1, ray_limit=None):
    """Views, pixel selections and rays in launches bounded by the full view sizes. A view `wanted` leaves out keeps
    its place without rays."""
    if changed is not None:
        bounds = np.asarray(changed, dtype=float).reshape(-1, 2, 3)
        corners = bounds[:, BOX_CORNERS, np.arange(3)]
        scales = np.abs(bounds).max(axis=(1, 2))
    pixels_per_batch = (LAUNCH if ray_limit is None else ray_limit) // samples ** 2
    start = 0
    while start < len(views):
        end, rays = start, 0
        while end < len(views) and (end == start or rays + views[end][0] * views[end][1] <= pixels_per_batch):
            rays += views[end][0] * views[end][1]
            end += 1
        batch = views[start:end]
        pixels = [np.empty(0, dtype=int) if wanted is not None and not wanted[start + i]
                  else None if changed is None else changed_pixels(view, corners, scales) for i, view in enumerate(batch)]
        traced = [camera_rays(width, height, lens, pose[:3], pose[3:6], samples, pixels=selected)
                  for (width, height, lens, pose), selected in zip(batch, pixels)]
        yield batch, pixels, np.concatenate([o for o, _ in traced]), np.concatenate([d for _, d in traced])
        start = end


class FrontFaces:
    """What the device draws: a face turned away is looked through, unless its material is in `double`. The faces of
    `cover` (n, 3, 3) are drawn beside every mesh and never simplified; `both` marks those drawn from both sides."""

    def __init__(self, double, cover=None, both=False):
        self.double = np.asarray(sorted(double), dtype=int)
        self.cover = np.empty((0, 3, 3)) if cover is None else np.asarray(cover, dtype=float)
        self.both = np.broadcast_to(np.asarray(both, dtype=bool), len(self.cover))

    def query(self, positions, tris, materials):
        faces = np.arange(len(self.cover) * 3).reshape(-1, 3) + len(positions)
        solid = np.concatenate([np.isin(materials, self.double), self.both])
        return FrontQuery(np.concatenate([positions, self.cover.reshape(-1, 3)]), np.concatenate([tris, faces]), solid)


class FrontQuery(RayQuery):
    """Rays that look through a triangle from behind unless `solid` marks it."""

    def __init__(self, positions, tris, solid):
        super().__init__(positions, tris)
        self.solid = self.mi.Bool(solid)

    def _turned(self, prim, where, direction, active):
        a, b, c = self.corners(prim, active)
        normal = self.dr.cross(b - a, c - a)
        return (self.dr.dot(normal, direction) > 0) & ~self.dr.gather(self.mi.Bool, self.solid, prim, active)

    def device_hits(self, ray, active=True, passes=None):
        return super().device_hits(ray, active, passes or self._turned)

    def device_blocked(self, ray, active=True):
        return self.device_hits(ray, active).valid


class LeakProbes:
    """Cube faces from probes in `region` ((lo, hi), or the source's bounds when None). With `fronts` they see what
    the device draws, by each triangle's `materials`; without it, every face from both sides. `views` are another's."""

    fronts = None
    search = None
    glancing = None
    leaves = None

    def __init__(self, positions, tris, region, near, reference=None, *, fronts=None, materials=None,
                 views=None):
        self.positions, self.tris = np.asarray(positions, dtype=float), np.asarray(tris)
        lo, hi = region if region is not None else (self.positions.min(axis=0), self.positions.max(axis=0))
        self.region, self.near, self.materials = (np.asarray(lo, dtype=float), np.asarray(hi, dtype=float)), near, materials
        self.query = self.walls = RayQuery(self.positions, self.tris)
        self.views = views
        if views is None:
            poses, _ = probes.region_poses(self.query, face_normals(self.positions, self.tris)[0], lo, hi,
                                           probes.spacing_for(lo, hi, None, near), near, PROBE_SEED)
            face = probes.PROBE_FACE
            self.views = [(face, face, probes.FACE_LENS, pose) for pose in poses]
        self.fronts = fronts
        if fronts is not None:
            self.query = fronts.query(self.positions, self.tris, materials)
        self.source_sky, self.reference_depth, self.surfaces = [], [], []
        if fronts is not None:
            normals = np.vstack([face_normals(self.positions, self.tris)[0],
                                 face_normals(fronts.cover.reshape(-1, 3), np.arange(3 * len(fronts.cover)).reshape(-1, 3))[0]])
        for batch, _, origins, directions in view_batches(self.views):
            hit, distance, seen = self.query.first_hits(origins, directions)
            self.source_sky.append(~hit)
            if fronts is not None:
                depth = np.where(hit, distance, np.inf).astype(np.float32)
                facing = np.where(hit, np.abs((directions * normals[seen]).sum(axis=1)), 1.0).astype(np.float32)
                picture = hit & (seen >= len(self.tris))
                at = 0
                for width, height, _, _ in batch:
                    rows = slice(at, at + width * height)
                    at += width * height
                    image = depth[rows].reshape(height, width)
                    self.surfaces.append((depth[rows], ndimage.minimum_filter(image, 2 * REACH + 1).ravel(),
                                          ndimage.maximum_filter(image, 2 * REACH + 1).ravel(), facing[rows], picture[rows]))
            if reference is not None:
                self.reference_depth.append(probe_depth(reference, origins, directions))

    def holes(self, positions, tris, reach=REACH, *, previous=None, changed=()):
        """Source triangles visible through each hole. Reuse the previous sky outside changed bounds."""
        result = RayQuery(positions, tris)
        holes = []
        incremental = bool(previous)
        batches = view_batches(self.views, changed if incremental else None)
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
                records[i] = self._view_holes(view_sky, source, width, height, lens, pose, reach)
                holes.extend(records[i])
        return holes

    def openings(self, positions, tris, error, *, materials=None, previous=None, changed=(), holed_only=False):
        """The source triangles to hold for each region of a view where the result shows sky behind everything the source
        shows within REACH pixels, or a surface in front of a picture by more than PICTURE_SHARE of `error`. `previous`,
        `changed` as in `holes`; `holed_only` looks again only from the views that showed a region before."""
        result = self.fronts.query(positions, tris, materials)
        incremental = bool(previous)
        wanted = [bool(found) for _, found in previous] if incremental and holed_only else None
        views = []
        for batch, pixels, origins, directions in view_batches(self.views, changed if incremental else None, wanted=wanted):
            traced = (probe_depth(result, origins, directions) if len(origins) else np.empty(0)).astype(np.float32)
            at = 0
            for (width, height, _, _), selected in zip(batch, pixels):
                depth, found = previous[len(views)] if incremental else (np.empty(width * height, dtype=np.float32), None)
                selection = slice(None) if selected is None else selected
                count = len(depth[selection])
                part = traced[at:at + count]
                at += count
                if found is None or not np.array_equal(depth[selection], part):
                    depth[selection] = part
                    found = self._regions(len(views), depth, PICTURE_SHARE * error)
                views.append((depth, found))
        if previous is not None:
            previous[:] = views
        return [region for _, found in views for region in found]

    def _regions(self, index, depth, slack):
        width, height, lens, pose = self.views[index]
        source, nearest, farthest, facing, picture = self.surfaces[index]
        found = []
        with np.errstate(invalid="ignore"):
            hidden = picture & (depth < nearest) & ((source - depth) * facing > slack)
        for ahead, wrong in ((False, np.isinf(depth) & np.isfinite(farthest)), (True, hidden)):
            if np.count_nonzero(wrong) < OPENING_PIXELS:
                continue
            label = ndimage.label(wrong.reshape(height, width), CONNECTED)[0].ravel()
            for region in np.flatnonzero(np.bincount(label)[1:] >= OPENING_PIXELS) + 1:
                pixels = np.flatnonzero(label == region)
                origins, directions = camera_rays(width, height, lens, pose[:3], pose[3:6], 1, pixels=pixels)
                if ahead:
                    some = np.linspace(0, len(pixels) - 1, min(len(pixels), REGION_POINTS)).astype(int)
                    points = origins[some] + directions[some] * depth[pixels[some], None]
                    if self.search is None:
                        self.search = triangle_search(self.positions[self.tris])
                    rows = nearest_triangles(points, self.search)[0]
                else:
                    hit, _, seen = self.query.first_hits(origins, directions)
                    rows = seen[hit]
                rows = np.unique(rows[rows < len(self.tris)])
                if self.leaves is not None:
                    rows = rows[~self.leaves[rows]]
                if len(rows):
                    found.append(rows)
        return found

    def nearer(self, positions, tris, materials):
        """Probes at the openings that eyes between these probes glimpse in a result, or None without any."""
        spacing = probes.PROBE_SPACING_NEAR_PLANES * self.near
        eye, spot, up = self._glimpses(self.fronts.query(positions, tris, materials))
        if not len(eye):
            return None
        cell = np.floor(spot / spacing).astype(int)
        seen, group, count = np.unique(np.column_stack([cell, eye]), axis=0, return_inverse=True, return_counts=True)
        middle = np.column_stack([np.bincount(group.ravel(), weights=axis) for axis in spot.T]) / count[:, None]
        sky = np.bincount(group.ravel(), weights=up)
        order = np.lexsort((-count, -sky))
        _, first = np.unique(seen[order, :3], axis=0, return_index=True)
        chosen = order[np.sort(first)][:NEAR_VIEWS]
        eyes = self.glancing[seen[chosen, 3]]
        views = [(NEAR_FACE, NEAR_FACE, NEAR_LENS, pose) for pose in np.column_stack([eyes, middle[chosen] - eyes])]
        near = LeakProbes(self.positions, self.tris, self.region, self.near, fronts=self.fronts, materials=self.materials,
                          views=views)
        near.leaves = np.isin(self.materials, self.fronts.double)
        return near

    def steps(self):
        """These probes, NEAR_STEP views at a time."""
        for start in range(0, len(self.views), NEAR_STEP):
            some = copy(self)
            some.views, some.surfaces = (rows[start:start + NEAR_STEP] for rows in (self.views, self.surfaces))
            yield some

    def _glimpses(self, result):
        """(eye row, point on the source, whether it looks level or up) of each glancing ray that meets sky where the
        source shows a surface, there and in the pixels around it."""
        if self.glancing is None:
            lo, hi = self.region
            spacing = probes.PROBE_SPACING_NEAR_PLANES * self.near
            wider = max(1.0, (np.prod(np.maximum((hi - lo) / spacing, 1)) / GLANCE_EYES) ** (1 / 3))
            points, cell = probes.probe_points(lo, hi, spacing * wider, PROBE_SEED)
            normals = face_normals(self.positions, self.tris)[0]
            hit, height, below = self.walls.first_hits(points, np.tile([0.0, -1.0, 0.0], (len(points), 1)))
            points = points[hit & (height <= spacing) & (normals[np.where(hit, below, 0), 1] >= FLOOR_UP)]
            moved, state = probes.classify(self.walls, normals, points, cell, self.near)
            self.glancing = moved[state == "kept"]
        rays = np.concatenate([camera_rays(GLANCE_FACE, GLANCE_FACE, probes.FACE_LENS, np.zeros(3), np.array(face, dtype=float), 1)[1]
                               for face in probes.FACES])
        leaves = np.concatenate([np.isin(self.materials, self.fronts.double), np.zeros(len(self.fronts.cover), dtype=bool)])
        eyes, spots, up = [np.empty(0, dtype=int)], [np.empty((0, 3))], [np.empty(0, dtype=bool)]
        step = max(LAUNCH // len(rays), 1)
        for start in range(0, len(self.glancing), step):
            origins = np.repeat(self.glancing[start:start + step], len(rays), axis=0)
            directions = np.tile(rays, (len(origins) // len(rays), 1))
            sky = np.flatnonzero(~result.blocked(origins, directions))
            if not len(sky):
                continue
            hit, distance, seen = self.query.first_hits(origins[sky], directions[sky])
            solid = np.ones(len(origins), dtype=bool)
            solid[sky] = hit
            inside = ndimage.minimum_filter(solid.reshape(-1, GLANCE_FACE, GLANCE_FACE), (1, 3, 3)).ravel()[sky] & hit
            inside &= ~leaves[np.where(hit, seen, 0)]
            eyes.append(start + sky[inside] // len(rays))
            spots.append(origins[sky[inside]] + directions[sky[inside]] * distance[inside, None])
            up.append(directions[sky[inside], 1] >= 0)
        return np.concatenate(eyes), np.concatenate(spots), np.concatenate(up)

    def _view_holes(self, sky, source, width, height, lens, pose, reach):
        if not np.any(sky & ~source):
            return ()
        masks = view_holes(sky.reshape(height, width), source.reshape(height, width), reach=reach)
        if not masks:
            return ()
        union = np.logical_or.reduce(masks).ravel()
        rays = camera_rays(width, height, lens, pose[:3], pose[3:6], 1, pixels=np.flatnonzero(union))
        _, _, seen = self.query.first_hits(*rays)
        return [np.unique(seen[mask.ravel()[union]]) for mask in masks]

    def restore_views(self, result, width, reach):
        """Each holed view's eye, rays, reference depth, and pairs of rim and start triangle rows per hole."""
        for batch, rows, eye, origins, directions, masks in self._restore_masks(result, reach):
            hit, _, seen = result.first_hits(origins, directions)
            start_hit, _, start_seen = self.query.first_hits(origins, directions)
            holes = []
            for mask in masks:
                ring = (ndimage.binary_dilation(mask, CONNECTED, iterations=width) & ~mask).reshape(-1)
                holes.append((np.unique(seen[ring & hit]), np.unique(start_seen[mask.reshape(-1) & start_hit])))
            yield eye, origins, directions, self.reference_depth[batch][rows].reshape(masks[0].shape), holes

    def _restore_masks(self, result, reach):
        """Batch index, ray slice, eye, rays and masks for each view where `result` shows a hole."""
        for batch, (views, _, origins, directions) in enumerate(view_batches(self.views)):
            source_sky = self.source_sky[batch]
            sky = ~result.blocked(origins, directions)
            if not np.any(sky & ~source_sky):
                continue
            at = 0
            for width, height, _, pose in views:
                rows = slice(at, at + width * height)
                at += width * height
                if not np.any(sky[rows] & ~source_sky[rows]):
                    continue
                masks = view_holes(sky[rows].reshape(height, width), source_sky[rows].reshape(height, width), reach=reach)
                if masks:
                    yield batch, rows, pose[:3], origins[rows], directions[rows], masks


def _unshared_sky(sky, other_sky):
    """Mask of connected sky regions with no pixels in the other sky mask."""
    label, regions = ndimage.label(sky, CONNECTED)
    isolated = np.ones(regions + 1, dtype=bool)
    isolated[0] = False
    isolated[label[other_sky]] = False
    return isolated[label]


def view_holes(sky, source_sky, reach=REACH):
    """One mask per connected hole in a view. Combine sky regions holding no source sky with sky pixels
    whose chessboard distance from the nearest source sky pixel exceeds `reach`. A reach of None
    uses only the regions holding no source sky."""
    holes = _unshared_sky(sky, source_sky)
    if reach is not None and source_sky.any():
        distance = ndimage.distance_transform_cdt(~source_sky, metric="chessboard")
        holes |= sky & (distance > reach)
    label, regions = ndimage.label(holes, CONNECTED)
    return [label == region for region in range(1, regions + 1)]


def pins(positions, tris, holes, result_positions, result_tris, free, ownership=None):
    """One vertex per hole, the farthest first: of the vertices of its triangles (rows of `tris`) that `free`
    allows, the one farthest from the result's surface. A hole with no free vertex gets none, and holes that choose
    one vertex share it."""
    search = triangle_search(result_positions[result_tris]) if len(result_tris) else None
    picked = {}
    for seen in holes:
        corners = tris[seen]
        allowed = free[corners]
        if ownership is not None:
            row_pass, vertex_pass = ownership
            allowed &= row_pass[seen, None] == vertex_pass[corners]
        candidates = np.unique(corners[allowed])
        if len(candidates):
            distance = (np.full(len(candidates), np.inf) if search is None
                        else nearest_triangles(positions[candidates], search)[2])
            picked[int(candidates[np.argmax(distance)])] = float(distance.max())
    return np.array(sorted(picked, key=lambda vertex: (-picked[vertex], vertex)), dtype=np.int64)
