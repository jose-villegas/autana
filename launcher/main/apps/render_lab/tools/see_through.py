"""Measure source-closed pixels that the drawn bake opens along a camera path."""
import pathlib
import sys

LAUNCHER = pathlib.Path(__file__).resolve().parents[4]
sys.path.insert(0, str(LAUNCHER / "tools"))

import numpy as np

from bake import bake
from r3d.fit.copies import drawn_mesh
from r3d.import_settings import flight_camera, load_scene, world_placement
from r3d.leaks import probe_depth, see_through_count
from r3d.light import drop_masked
from r3d.mesh_source import load_source
from r3d.objects.instances import place
from r3d.poses import path_poses
from r3d.ray_query import RayQuery
from render.pinhole_rays import FrontMesh, front_hits, pose_rays

# The landscape panel at half resolution, as the host renderer draws a --quarter 1 frame.
RENDER_SIZE = (224, 184)
LANDSCAPE_QUARTER = "1"
# The camera path's step that the see-through check samples.
EVERY_MS = 500
# Per scene, the most see-through pixels its bakes may show over the path: the measured sum plus PEG_MARGIN of it.
# Bistro's is the probe-only fit's, mostly facade windows and doors, until carving touching repeats (autana-dazb3)
# lands; autana-zgnw3 brings it back down.
MOST_SEE_THROUGH = {
    "bistro": 398295,
    "sponza": 2306,
    "stress_openings": 716,  # Facade sweep with opaque opening cards.
}
PEG_MARGIN = 0.01


def placed(points, scene, job):
    """`points` in the scene, under the renderer's object's world transform."""
    placement = world_placement(scene, job.object)
    return place(points, placement.matrix, placement.position)


def kept_source(scene, job, source, *, thin):
    """Place source triangles kept by alpha masking and, with `thin`, import thinning."""
    settings = job.settings
    triangles, materials = source.tri_v, source.tri_m
    if settings.alpha_keep is not None:
        triangles, _, materials, _ = drop_masked(source.p, source.uv, source.tri_v, source.tri_t, source.tri_m,
                                                 source.textures, settings.alpha_keep)
    if thin and settings.thin:
        triangles = triangles[np.array([source.names[m] != settings.thin.material for m in materials], dtype=bool)]
    return placed(source.p, scene, job), triangles


def drawn_bake(scene, job, locked=None):
    """The bundle the renderer draws, with world-space positions and its cut pages."""
    if locked is None:
        locked = bake.locked_bake(scene.path, job.object.name, "levels" if job.renderer.fit else "mesh")
    bundle = bake.fetch(locked)
    mesh = drawn_mesh(bundle)
    return (placed(mesh.points[mesh.vertex_point], scene, job), np.asarray(mesh.tris),
            np.asarray(mesh.double, bool), mesh.cut_pages)


def merged(parts):
    """One (points, triangles, ...) of several, each part's triangles offset past the points before it."""
    points, triangles, rest, offset = [], [], [], 0
    for part in parts:
        points.append(part[0])
        triangles.append(part[1] + offset)
        rest.append(part[2:])
        offset += len(part[0])
    return (np.concatenate(points), np.concatenate(triangles), *(np.concatenate(column) for column in zip(*rest)))


class SceneSources:
    """Source meshes loaded once, with exact ray queries for each source filter."""

    def __init__(self, scene):
        self.scene = scene
        self.meshes = {}
        self.queries = {}

    def mesh(self, job):
        path = job.settings.source["path"]
        if path not in self.meshes:
            self.meshes[path] = load_source(job.settings)
        return self.meshes[path]

    def kept_query(self):
        """Trace the imported source of baked renderers."""
        return self._query(kept=True, drop_alpha=True)

    def source_query(self, drop_alpha):
        """Trace all source meshes, optionally alpha-masked."""
        return self._query(kept=False, drop_alpha=drop_alpha)

    def _query(self, *, kept, drop_alpha):
        jobs = self.scene.renderers
        drop_alpha = drop_alpha and any(job.settings.alpha_keep is not None for job in jobs)
        kept = kept and any(not job.bake or job.settings.thin for job in jobs)
        key = (kept, drop_alpha)
        if key not in self.queries:
            parts = []
            for job in jobs:
                if kept and not job.bake:
                    continue
                source = self.mesh(job)
                parts.append(kept_source(self.scene, job, source, thin=kept) if kept or drop_alpha
                             else (placed(source.p, self.scene, job), source.tri_v))
            self.queries[key] = RayQuery(*merged(parts))
        return self.queries[key]


class Tracer:
    """The source and the drawn bake of a scene's baked renderers, traced from one pose at a time."""

    def __init__(self, source, drawn):
        self.source = source if isinstance(source, RayQuery) else RayQuery(*source)
        self.drawn = FrontMesh(*drawn)

    def see_through(self, width, height, lens, near, pose):
        """The pose's see-through pixel count."""
        origins, directions = pose_rays(width, height, lens, near, pose)
        source_depth = probe_depth(self.source, origins, directions)
        _, depth = front_hits(self.drawn, pose[:3], origins, directions)
        return see_through_count(source_depth.reshape(height, width), depth.reshape(height, width))


def baked_scenes():
    """(key, scene, camera_flight) for demo scenes with a flight and a baked renderer."""
    for path in sorted((LAUNCHER / "demo").glob("*/*.scene.toml")):
        scene = load_scene(path)
        if any(job.bake for job in scene.renderers) and (camera_flight := flight_camera(scene)) is not None:
            yield path.name.removesuffix(".scene.toml"), scene, camera_flight


def measure_see_through(scene, sources=None, locked=None, *, camera_flight=None):
    """See-through pixel counts in camera path order."""
    sources = SceneSources(scene) if sources is None else sources
    source = sources.kept_query()
    drawn = [drawn_bake(scene, job, locked[job.object.name] if locked is not None else None)
             for job in scene.renderers if job.bake]
    pages, offset = [], 0
    for _points, triangles, _double, cut_pages in drawn:
        pages.extend(page._replace(faces=page.faces + offset) for page in cut_pages)
        offset += len(triangles)
    tracer = Tracer(source, (*merged([part[:3] for part in drawn]), tuple(pages)))
    camera_flight = flight_camera(scene) if camera_flight is None else camera_flight
    width, height, lens, near, poses = path_poses(camera_flight, RENDER_SIZE, EVERY_MS)
    return [int(tracer.see_through(width, height, lens, near, pose)) for pose in poses]


def see_through_ceiling(key):
    """The total pixel ceiling of a scene, including its margin."""
    measured = MOST_SEE_THROUGH.get(key)
    return None if measured is None else round(measured * (1 + PEG_MARGIN))
