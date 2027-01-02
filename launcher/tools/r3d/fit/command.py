#!/usr/bin/env python3
"""Run the appearance fit (appearance_simplify.py) by hand on one renderer of a scene.

    python launcher/tools/r3d/fit/command.py --scene SCENE.scene.toml [--object NAME] --start NAME.bundle \\
        --poses POSES.txt --reference DIR [--poses ... --reference ...] --out DIR [--per-shot] \\
        [--surface-weight W --surface-margin E --seam-margin E]

--scene is the scene the references were rendered from, whose camera background shows where nothing is drawn, and
--object the renderer whose alpha-masked source the surface term and the seal use. Every other option is the fit's.
A bake reads the same values through its record (inputs.py), so loading a scene is no part of its key.
"""

import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from r3d import appearance_simplify  # noqa: E402
from r3d.fit.inputs import fit_inputs  # noqa: E402
from r3d.import_settings import SettingsError, load_scene  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog=appearance_simplify.options().format_help(), allow_abbrev=False)
    parser.add_argument("--scene", required=True, help="the scene file the references were rendered from")
    parser.add_argument("--object", help="the scene object to fit; needed when the scene draws more than one mesh")
    args, fit_argv = parser.parse_known_args(argv)
    try:
        scene = load_scene(args.scene)
    except SettingsError as error:
        parser.error(str(error))
    if scene.camera is None:
        parser.error("--scene needs a camera")
    named = [job for job in scene.renderers if args.object in (None, job.object.name)]
    if len(named) != 1:
        parser.error("--object must name one of " + ", ".join(job.object.name for job in scene.renderers))
    return appearance_simplify.main(fit_argv, fit_inputs(named[0], scene))


if __name__ == "__main__":
    sys.exit(main())
