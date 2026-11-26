"""Prepare source reference sets and the inputs their keys describe."""

import dataclasses
import io
import pathlib
import tarfile
from types import SimpleNamespace

POSE_SPACING = ("train_every_ms", "held_out_every_ms", "coverage_every_ms")
# File names by role for the camera path and probes: training pairs, prune coverage and held-out pairs.
TRAINING = (("train.txt", "reference"), ("train_landscape.txt", "reference_landscape"))
COVERAGE = "coverage.txt"
HELD_OUT = ("held_out.txt", "reference_held_out")
PROBE_TRAINING = ("probes.txt", "reference_probes")
PROBE_HELD_OUT = ("probes_held_out.txt", "reference_probes_held_out")
PROBE_RECORD = "probes.json"
# Probe placement is random; one fixed seed keeps a reference set's key its content.
PROBE_SEED = 1
# What a packed set (pack_references) holds of a reference: the picture the fit compares and its normals.
PACKED_SUFFIXES = (".png", ".normal.npy")


def fit_sets(path, probed):
    """Training, coverage and held-out fit inputs. A probe fit uses probe faces for all three."""
    if probed:
        return SimpleNamespace(training=(PROBE_TRAINING,), coverage=(PROBE_TRAINING[0],),
                               held_out=(PROBE_HELD_OUT,))
    return SimpleNamespace(training=TRAINING if path else (), coverage=(COVERAGE,) if path else (),
                           held_out=(HELD_OUT,) if path else ())


def poses_text(width, height, lens, near, poses):
    lines = [f"size {width} {height}", f"lens {lens!r} {near!r}"]
    lines += ["pose " + " ".join("%.9g" % value for value in pose) for pose in poses]
    return "\n".join(lines) + "\n"


def split_poses(fit, poses):
    """(training, held out): the poses sampled every train_every_ms, those at
    multiples of held_out_every_ms (time 0 aside) held out."""
    training, held_out = [], []
    for index, pose in enumerate(poses):
        time = index * fit.train_every_ms
        (held_out if time and time % fit.held_out_every_ms == 0 else training).append(pose)
    return training, held_out


def canonical(value):
    """A JSON-ready form of parsed settings, independent of parser layout.
    The digest hashes parser fields, so an explicit default differs from an omitted one; the stamp test catches it."""
    if isinstance(value, pathlib.Path):
        return None
    if isinstance(value, SimpleNamespace):
        return {name: canonical(item) for name, item in sorted(vars(value).items())
                if name != "seed_given" and not isinstance(item, pathlib.Path)}
    if isinstance(value, dict):
        return {name: canonical(item) for name, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [canonical(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(canonical(item) for item in value)
    return value


@dataclasses.dataclass(frozen=True)
class ReferenceInputs:
    """Everything a fit's reference set reads, and so everything its bake key counts (bake/bake.py): the
    import, the scene's bake light, tone map and camera, the size and spacing of the poses, the import's
    probes (None without geometry.probes). Nothing of
    the start or its renderer, so fits that differ only there share one set. The set is rendered from
    these fields alone (`job()`, `scene()`): one the render reads and this lacks fails there."""
    settings: SimpleNamespace     # the import
    bake: SimpleNamespace         # the renderer's [bake]: ray offset, occlusion, bounced light
    lights: list
    indirect: SimpleNamespace
    tonemap_white: float
    camera: SimpleNamespace       # the scene camera: lens, background and path
    size: tuple                   # the fit recipe's pose size
    samples: int                  # the fit recipe's rays per pixel side of a reference render
    denoise: bool                 # the fit recipe's: denoise each reference render
    poses: dict                   # the fit recipe's POSE_SPACING fields
    probes: SimpleNamespace = None  # the import's geometry.probes

    def sets(self):
        return fit_sets(self.camera.path is not None, self.probes is not None)

    def job(self):
        return SimpleNamespace(settings=self.settings, bake=self.bake)

    def scene(self):
        return SimpleNamespace(lights=self.lights, indirect=self.indirect, tonemap_white=self.tonemap_white,
                               camera=SimpleNamespace(component=self.camera))


def reference_inputs(job, scene):
    """The reference inputs of a fitted renderer, with its recipe's pose size, samples and denoise."""
    renderer = job.renderer
    size = tuple(renderer.fit.size)
    return ReferenceInputs(settings=job.settings, bake=job.bake, lights=scene.lights, indirect=scene.indirect,
                           tonemap_white=scene.tonemap_white, camera=scene.camera.component, size=size,
                           samples=renderer.fit.samples, denoise=renderer.fit.denoise,
                           poses={name: getattr(renderer.fit, name) for name in POSE_SPACING},
                           probes=job.settings.fit.probes)


def fit_probe_views(job, scene):
    """The probe faces the fitted renderer trains on and keeps with probes visibility."""
    return probe_views(job.settings, scene.camera.component)


def prepare_references(inputs, work, store=None, progress=None):
    """Write and render the fit's training and held-out sets and write its pruning poses.
    For a probe fit, the camera path supplies a held-out score only. Returns the training view count.
    Each rendered pose uses the pose store when given, with progress() after each pose traced.
    """
    from r3d.mesh_source import camera_path_poses
    from r3d.reference_render import render_sets

    scene, spacing = inputs.scene(), SimpleNamespace(**inputs.poses)
    camera = scene.camera.component
    work.mkdir(parents=True, exist_ok=True)
    sets = inputs.sets()
    rendered = sets.training + sets.held_out
    count = 0
    if camera.path is not None:
        visibility = SimpleNamespace(size=inputs.size, every_ms=None)
        w, h, lens, near, poses = camera_path_poses(scene, visibility, spacing.train_every_ms, either_way_up=False)
        training, held_out = split_poses(spacing, poses)
        (work / HELD_OUT[0]).write_text(poses_text(w, h, lens, near, held_out))
        if inputs.probes is None:
            (portrait, _), (landscape, _) = TRAINING
            (work / portrait).write_text(poses_text(w, h, lens, near, training))
            (work / landscape).write_text(poses_text(h, w, lens, near, training))
            coverage = camera_path_poses(scene, visibility, spacing.coverage_every_ms)
            (work / COVERAGE).write_text(poses_text(*coverage))
            count = len(training)
        else:
            rendered += (HELD_OUT,)
    if inputs.probes is not None:
        count = probe_poses(inputs, work)
    render_sets(inputs, [(work / poses, work / reference) for poses, reference in rendered],
                store=store, progress=progress)
    return count


def probe_views(settings, camera):
    """Choose training and held-out probe faces. Alpha-masked triangles let rays through cut texels."""
    import numpy as np

    from r3d.light import AlphaTest
    from r3d.mesh_source import load_source
    from r3d.ray_query import RayQuery
    from r3d.views import probes

    source = load_source(settings, np.float32)
    query = None
    if settings.alpha_keep is not None:
        query = RayQuery(source.p, source.tri_v, hit_filter=AlphaTest(source, settings.alpha_keep))
    return probes.select(source.p, source.tri_v, camera.region, camera.near_z, settings.fit.probes.spacing,
                         PROBE_SEED, query=query)


def probe_face(settings):
    """A probe face's square size in pixels: geometry.probes.face, or the probes' default."""
    from r3d.views import probes

    face = settings.fit.probes.face
    return probes.PROBE_FACE if face is None else face


def probe_poses(inputs, work):
    """Writes the probes' training and held-out faces (probe_views) and their record; returns the training
    faces."""
    import json

    settings, camera = inputs.job().settings, inputs.scene().camera.component
    face = probe_face(settings)
    views = probe_views(settings, camera)
    for (poses, _), faces in ((PROBE_TRAINING, views.training), (PROBE_HELD_OUT, views.held_out)):
        (work / poses).write_text(poses_text(face, face, views.face_lens, camera.near_z, faces))
    (work / PROBE_RECORD).write_text(json.dumps(views.record) + "\n")
    return len(views.training)


def pack_references(work, sets):
    """Pack fit pose files and training and closure pictures and normals into a deterministic archive."""
    work = pathlib.Path(work)
    poses = {poses for poses, _ in sets.training + sets.held_out} | set(sets.coverage)
    references = sets.training + (sets.held_out if PROBE_TRAINING in sets.training else ())
    names = sorted(poses) + sorted(
        f"{folder}/{path.name}" for _, folder in references for path in (work / folder).iterdir()
        if path.name.endswith(PACKED_SUFFIXES))
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:xz", format=tarfile.USTAR_FORMAT) as tar:
        for name in names:
            data = (work / name).read_bytes()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return packed.getvalue()


def unpack_references(data, work):
    """A packed reference set (pack_references) into the folder `work`, laid out as prepare_references writes it."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as tar:
        tar.extractall(work, filter="data")
