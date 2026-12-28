"""Prepare source reference sets and the inputs their keys describe."""

import dataclasses
import io
import pathlib
import tarfile
from types import SimpleNamespace

HELD_OUT = ("held_out.txt", "reference_held_out")
PROBE_TRAINING = ("probes.txt", "reference_probes")
PROBE_HELD_OUT = ("probes_held_out.txt", "reference_probes_held_out")
PROBE_RECORD = "probes.json"
# Pixels the board draws per reference pixel along a side.
BOARD_SCALE = 2
# Probe placement is random; one fixed seed keeps a reference set's key its content.
PROBE_SEED = 1
# What a packed set (pack_references) holds of a reference: the picture the fit compares and its normals.
PACKED_SUFFIXES = (".png", ".normal.npy")


def fit_sets():
    """Training and closure inputs from probe faces."""
    return SimpleNamespace(training=(PROBE_TRAINING,),
                           held_out=(PROBE_HELD_OUT,))


def read_views(folder, sets):
    """(width, height, lens, pose, picture, normal) of every pose of the (poses file, picture folder) pairs `sets`."""
    import numpy as np
    from PIL import Image

    from r3d.poses import read_poses

    views = []
    for poses_name, pictures_name in sets:
        width, height, lens, _near, poses = read_poses(pathlib.Path(folder) / poses_name)
        pictures = sorted((pathlib.Path(folder) / pictures_name).glob("*.png"))
        if len(pictures) != len(poses):
            raise ValueError(f"{pictures_name}: {len(pictures)} pictures for {len(poses)} poses")
        for pose, path in zip(poses, pictures):
            with Image.open(path) as picture:
                views.append((width, height, lens, pose, np.asarray(picture.convert("RGB")),
                              np.load(path.with_suffix(".normal.npy"))))
    return views


def poses_text(width, height, lens, near, poses):
    lines = [f"size {width} {height}", f"lens {lens!r} {near!r}"]
    lines += ["pose " + " ".join("%.9g" % value for value in pose) for pose in poses]
    return "\n".join(lines) + "\n"


def held_out_rows(clip, lens, score):
    """Sample the path for scoring, excluding its time-zero pose."""
    from r3d.poses import sample_camera_rows

    width, height, lens, near, rows = sample_camera_rows(
        *clip, score.every_ms, *score.size, lens.half_fov_short_tan, lens.near_z)
    return width, height, lens, near, rows[1:]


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
    """Inputs common to tracing probe faces and held-out camera views."""
    settings: SimpleNamespace     # the import
    bake: SimpleNamespace         # the renderer's [bake]: ray offset, occlusion, bounced light
    lights: list
    indirect: SimpleNamespace
    tonemap_white: float
    camera: SimpleNamespace       # the scene camera lens and background
    region: tuple | None
    samples: int                  # the fit recipe's rays per pixel side of a reference render
    denoise: bool                 # the fit recipe's: denoise each reference render
    probes: SimpleNamespace       # the import's geometry.probes
    triangle_ceiling: int | None = None
    triangle_budget: int | None = None  # The start budget can change which units hide on camera rays.
    visibility: SimpleNamespace | None = None
    score_size: tuple | None = None  # The start judges flat pictures and plant bodies at this size.

    def sets(self):
        return fit_sets()

    def job(self):
        variant = SimpleNamespace(triangles=self.triangle_budget, ceiling=self.triangle_ceiling)
        score = None if self.score_size is None else SimpleNamespace(size=self.score_size)
        renderer = SimpleNamespace(variant=variant, visibility=self.visibility, fit=SimpleNamespace(score=score))
        return SimpleNamespace(settings=self.settings, bake=self.bake, renderer=renderer)

    def scene(self):
        return SimpleNamespace(lights=self.lights, indirect=self.indirect, tonemap_white=self.tonemap_white,
                               camera=SimpleNamespace(components={"camera": self.camera}), region=self.region)


def reference_inputs(job, scene):
    """The reference inputs of a fitted renderer, with its recipe's samples and denoise."""
    renderer = job.renderer
    return ReferenceInputs(settings=job.settings, bake=job.bake, lights=scene.lights, indirect=scene.indirect,
                           tonemap_white=scene.tonemap_white, camera=scene.camera.components["camera"],
                           region=scene.region, samples=renderer.fit.samples, denoise=renderer.fit.denoise,
                           probes=job.settings.fit.probes,
                           triangle_ceiling=getattr(renderer.variant, "ceiling", None) if job.settings.cards else None,
                           triangle_budget=renderer.variant.triangles if job.settings.cards is not None else None,
                           visibility=renderer.visibility if job.settings.cards and job.settings.simplify else None,
                           score_size=(getattr(getattr(renderer.fit, "score", None), "size", None)
                                       if job.settings.cards is not None else None))


def prepare_references(inputs, work, store=None, progress=None, *, hidden_cards=None):
    """Write and render the probe faces and return the training view count."""
    from r3d.reference_render import render_sets

    work.mkdir(parents=True, exist_ok=True)
    count = probe_poses(inputs, work)
    sets = inputs.sets()
    render_sets(inputs, [(work / poses, work / reference) for poses, reference in sets.training + sets.held_out],
                store=store, progress=progress, hidden_cards=hidden_cards)
    return count


def probe_views(settings, scene, *, source=None, query=None, targets=None):
    """Choose training and held-out probe faces. Alpha-masked triangles let rays through cut texels."""
    import numpy as np

    from r3d.light import AlphaTest
    from r3d.mesh_source import load_source
    from r3d.ray_query import RayQuery
    from r3d.import_settings import seal_camera
    from r3d.views import probes

    if source is None:
        source = load_source(settings, np.float32)
    if query is None and settings.alpha_keep is not None:
        query = RayQuery(source.p, source.tri_v, hit_filter=AlphaTest(source, settings.alpha_keep))
    region, near = seal_camera(scene) or (None, None)
    options = settings.fit.probes
    spacing = options.spacing if options is not None else None
    return probes.select(source.p, source.tri_v, region, near, spacing, PROBE_SEED, query=query, targets=targets)


def probe_face(settings):
    """A probe face's square size in pixels: geometry.probes.face, or the probes' default."""
    from r3d.views import probes

    face = settings.fit.probes.face if settings.fit.probes is not None else None
    return probes.PROBE_FACE if face is None else face


def probe_poses(inputs, work):
    """Writes the probes' training and held-out faces (probe_views) and their record; returns the training
    faces."""
    import json

    settings, scene = inputs.job().settings, inputs.scene()
    camera = scene.camera.components["camera"]
    face = probe_face(settings)
    views = probe_views(settings, scene)
    for (poses, _), faces in ((PROBE_TRAINING, views.training), (PROBE_HELD_OUT, views.held_out)):
        (work / poses).write_text(poses_text(face, face, views.face_lens, camera.near_z, faces))
    (work / PROBE_RECORD).write_text(json.dumps(views.record) + "\n")
    return len(views.training)


def pack_references(work, sets):
    """Pack fit pose files and training and closure pictures and normals into a deterministic archive."""
    work = pathlib.Path(work)
    poses = {poses for poses, _ in sets.training + sets.held_out}
    references = sets.training + sets.held_out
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
