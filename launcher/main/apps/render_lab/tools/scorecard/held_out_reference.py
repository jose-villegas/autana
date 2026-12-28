"""Score the fit on its held-out reference sets with its own rasterizer."""
import re

from r3d import appearance_simplify as appearance
from r3d.fitted_variant import BOARD_SCALE
from r3d.import_settings import flight_camera
from r3d.reference_set import HELD_OUT, reference_inputs, unpack_references

# Parses appearance.held_out_line pending a separate held_out_mean at the next fit re-key.
SCORE = re.compile(r"^held-out dE76 \(fit rasteriser\): (?P<mean>\d+\.\d+) over (?P<views>\d+) views$")
RGB_CHANNELS = 3
RGB8_MAX = 255


def fit_rasterizer_reason():
    """Why the fit's CUDA rasterizer is unavailable, or None."""
    try:
        import torch
        import nvdiffrast.torch  # noqa: F401
    except ImportError as error:
        return f"fit rasterizer dependencies unavailable ({error})"
    if not torch.cuda.is_available():
        return "CUDA unavailable for the fit rasterizer"
    return None


def held_out_sets(fit, cache, work, *, camera_flight=None):
    """(name, poses, pictures) of each set the fit is scored on: the probe faces the fit stage holds out, from its
    reference set, and the camera path's held-out views, traced into the scoring cache, when the scene has a path."""
    from bake import bake, produce

    cached = produce.reference_folder(cache, fit.stages["reference"])
    if (cached / produce.DONE).is_file():
        produce.read_references(cached)
        work = cached
    else:
        work.mkdir(parents=True, exist_ok=True)
        unpack_references(bake.fetch(fit.reference, cache).read_bytes(), work)
    sets = [("probe", work / poses, work / pictures)
            for poses, pictures in reference_inputs(fit.job, fit.scene).sets().held_out]
    camera_flight = flight_camera(fit.scene) if camera_flight is None else camera_flight
    if camera_flight is not None:
        path = produce.held_out_set(fit.job, fit.scene, cache, camera_flight=camera_flight,
                                    hidden_cards=produce.start_cards(fit, cache, bake.read_lock()))
        sets.append(("path", path / HELD_OUT[0], path / HELD_OUT[1]))
    return sets


def measure_held_out(fit, cache, work, mesh, *, camera_flight=None):
    """The fit's mean dE76, view count and set names, or why it could not run."""
    reason = fit_rasterizer_reason()
    if reason:
        return {"reason": reason}
    from bake.bake import RowsUnavailable

    try:
        sets = held_out_sets(fit, cache, work, camera_flight=camera_flight)
    except RowsUnavailable as error:
        return {"reason": str(error)}
    if not sets:
        return {"reason": "the fit declares no held-out views"}
    views = [appearance.load_views([(poses, reference)], BOARD_SCALE) for _, poses, reference in sets]
    clear = tuple(value / RGB8_MAX for value in fit.scene.camera.components["camera"].background.to_bytes(RGB_CHANNELS, "big"))
    line = appearance.held_out_line(mesh, views, clear)
    score = SCORE.search(line)
    if score is None:
        raise ValueError(f"unrecognized fit rasterizer score: {line}")
    return dict(mean=float(score["mean"]), views=int(score["views"]), sets=[name for name, _, _ in sets])
