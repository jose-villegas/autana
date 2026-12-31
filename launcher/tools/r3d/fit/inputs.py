"""What the fit, levels and texture stages take from a scene: a record of values, which their keys name (bake/bake.py).

A stage gets the record in place of the scene and its import, in their shape, so the code that reads those reads it.
It holds what the stage reads and no more: a new scene field moves no key, and a value the record lacks stops the
bake instead of leaving its key as it was."""

from types import SimpleNamespace

# r3d/lit_mesh.py's, held equal by tests/test_fit_inputs.py: importing it needs numpy, and naming a key must not.
POSITION_SCALE = 8

# What the fit reads of its recipe. The rest shapes the reference set, whose bytes the key names, or the scoring.
RECIPE = ("steps", "batch", "laplacian", "normal_weight", "surface_weight", "surface_margin")


class Unrecorded(Exception):
    """A stage read a value its record lacks. Not an AttributeError, which getattr's default would hide."""


class Values(SimpleNamespace):
    """Named values; reading any other name raises Unrecorded."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise Unrecorded(f"{name!r} is read but not recorded: add it to r3d/fit/inputs.py, whose values the bake key names")


def source_inputs(settings):
    """What loading an import's source reads (mesh_source.load_source)."""
    return Values(source={"path": settings.source["path"]}, double_sided=settings.double_sided)


def texture_inputs(job):
    """What the texture stage reads of `job`."""
    return Values(asset_name=job.asset_name, settings=source_inputs(job.settings))


def fit_inputs(job, scene):
    """What a fit of `job` in `scene` reads beside its start and reference set. `units` says what the numbers measure:
    the start's ticks per source unit, and the object's place in the scene."""
    settings, variant, recipe = job.settings, job.renderer.variant, job.renderer.fit
    probes, camera = settings.fit.probes, scene.camera.components["camera"]
    ticks = settings.position_scale or POSITION_SCALE
    return Values(
        asset_name=job.asset_name,
        settings=Values(
            **vars(source_inputs(settings)), position_scale=ticks, alpha_keep=settings.alpha_keep, curves=settings.curves,
            thin=Values(material=settings.thin.material) if settings.thin else None,
            meshes=[{"match": rule["match"]} for rule in settings.meshes],
            fit=Values(probes=None if probes is None else Values(spacing=probes.spacing))),
        renderer=Values(
            variant=Values(name=variant.name, triangles=variant.triangles, ceiling=getattr(variant, "ceiling", None)),
            fit=None if recipe is None else Values(**{name: getattr(recipe, name) for name in RECIPE},
                                                   score=Values(size=recipe.score.size))),
        scene=Values(
            region=scene.region,
            camera=Values(components={"camera": Values(background=camera.background, near_z=camera.near_z,
                                                       half_fov_short_tan=camera.half_fov_short_tan)})),
        units=Values(ticks=ticks, position=job.object.position, matrix=job.object.matrix, identity=job.object.identity))
