"""The colours stage (bake.py's "colours" kind): a fitted renderer's stored colours solved again once its levels and
its texture are known. The fit moves points and colours together and without the texture; here both are fixed, so the
colours that show the references best are a linear solve (colour_solve.py), for every level and every colour set."""
import pathlib

import numpy as np

from asset.asset_pack import parse_pack
from r3d import log
from r3d.colours.colour_solve import blended, cut_pixels, scene_cuts, solve
from r3d.colours.stored_colours import stored_colours, with_colours
from r3d.import_settings import SettingsError
from r3d.poses import read_poses
from r3d.reference_set import fit_sets


def colours(bundle, references, texture_pack=None):
    """`bundle`'s bytes with its colours solved on the training views unpacked in the folder `references`, drawing
    the entries of `texture_pack` (bytes, None for a renderer without textures). Geometry and copies stay."""
    stored = stored_colours(bundle)
    cuts, textures = scene_cuts(stored, {} if texture_pack is None else parse_pack(texture_pack))
    views = training_views(references, fit_sets().training)
    pixels = [cut_pixels(cut, textures, views) for cut in cuts]
    solved = solve(stored.rgb, cuts, pixels)
    for number, (cut, seen) in enumerate(zip(cuts, pixels)):
        before, after = (np.abs(np.clip(blended(cut, seen, rgb), 0, 255) - seen.shown).mean() for rgb in (stored.rgb, solved))
        log(f"colours: cut {number + 1} of {len(cuts)}, {len(cut.tris)} triangles, {len(seen.corner)} pixels, "
            f"mean channel error {before:.2f} to {after:.2f} of 255")
    return with_colours(stored, solved)


def training_views(folder, sets):
    """(width, height, lens, pose, picture, normal) of every pose of the (poses file, picture folder) pairs `sets`."""
    from PIL import Image

    views = []
    for poses_name, pictures_name in sets:
        width, height, lens, _near, poses = read_poses(pathlib.Path(folder) / poses_name)
        pictures = sorted((pathlib.Path(folder) / pictures_name).glob("*.png"))
        if len(pictures) != len(poses):
            raise SettingsError(f"{pictures_name}: {len(pictures)} pictures for {len(poses)} poses")
        for pose, path in zip(poses, pictures):
            with Image.open(path) as picture:
                views.append((width, height, lens, pose, np.asarray(picture.convert("RGB")),
                              np.load(path.with_suffix(".normal.npy"))))
    return views
