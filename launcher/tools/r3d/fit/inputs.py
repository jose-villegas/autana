"""What the fit, levels and texture stages take from a scene: a record of values, which their keys name (bake/bake.py).

A stage gets the record in place of the scene and its import, in their shape, so the code that reads those reads it.
It holds what the stage reads and no more: a new scene field moves no key, unless it is a light's (light.py reads
the table of them), and a value the record lacks stops the bake instead of leaving its key as it was."""

import pathlib
from types import SimpleNamespace

# r3d/lit_mesh.py's, held equal by tests/test_fit_inputs.py: importing it needs numpy, and naming a key must not.
POSITION_SCALE = 8

# Where a job's record holds its source file, the one path a record may hold.
SOURCE = ("settings", "source", "path")
# What the fit reads of its recipe. The rest shapes the reference set, whose bytes the key names, or the scoring.
RECIPE = ("steps", "batch", "laplacian", "normal_weight", "surface_weight", "surface_margin")


class Unrecorded(Exception):
    """A stage read a value its record lacks. Not an AttributeError, which getattr's default would hide."""


class Values(SimpleNamespace):
    """Named values; reading any other name raises Unrecorded."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise unrecorded(name)


class Table(dict):
    """A table of named values; reading or asking for any other name raises Unrecorded, whatever its default."""

    def __missing__(self, name):
        raise unrecorded(name)

    def get(self, name, default=None):
        return self[name]

    def __contains__(self, name):
        return super().__contains__(name) or self[name]


def unrecorded(name):
    return Unrecorded(f"{name!r} is read but not recorded: add it to r3d/fit/inputs.py, whose values the bake key names")


def checked(record, source):
    """`record`, refused when it holds a path other than `source`, its source file: the key leaves paths out and
    counts that one file by content."""
    def check(value, at):
        items = vars(value).items() if isinstance(value, SimpleNamespace) else value.items() if isinstance(value, dict) \
            else enumerate(value) if isinstance(value, (list, tuple, set, frozenset)) else ()
        for name, item in items:
            check(item, (*at, str(name)))
        if isinstance(value, pathlib.PurePath) and at != source:
            raise TypeError(f"{'.'.join(at)} is a path, which the bake key does not count")

    check(record, ())
    return record


def source_inputs(settings):
    """What loading an import's source reads (mesh_source.load_source)."""
    return checked(Values(source=Table(path=settings.source["path"]), double_sided=settings.double_sided), ("source", "path"))


def texture_inputs(job):
    """What the texture stage reads of `job`."""
    return checked(Values(asset_name=job.asset_name, settings=source_inputs(job.settings)), SOURCE)


def fit_inputs(job, scene):
    """What a fit of `job` in `scene` reads beside its start and reference set. `position_scale` is the ticks per
    source unit, as a number also when the import leaves it out."""
    settings, variant, recipe = job.settings, job.renderer.variant, job.renderer.fit
    probes, camera = settings.fit.probes, scene.camera.components["camera"]
    return checked(Values(
        asset_name=job.asset_name,
        settings=Values(
            **vars(source_inputs(settings)), position_scale=settings.position_scale or POSITION_SCALE,
            alpha_keep=settings.alpha_keep, curves=settings.curves,
            thin=Values(material=settings.thin.material) if settings.thin else None,
            meshes=[Table(match=rule["match"]) for rule in settings.meshes],
            fit=Values(probes=None if probes is None else Values(spacing=probes.spacing))),
        renderer=Values(
            variant=Values(name=variant.name, triangles=variant.triangles, ceiling=getattr(variant, "ceiling", None)),
            fit=None if recipe is None else Values(**{name: getattr(recipe, name) for name in RECIPE},
                                                   score=Values(size=recipe.score.size))),
        scene=Values(
            region=scene.region,
            camera=Values(components={"camera": Values(background=camera.background, near_z=camera.near_z,
                                                       half_fov_short_tan=camera.half_fov_short_tan)})),
        object=Values(identity=job.object.identity)), SOURCE)
