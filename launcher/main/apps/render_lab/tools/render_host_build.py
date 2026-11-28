"""Build the Render Lab host renderer and locate its executable."""
import pathlib
import sys

TOOLS = pathlib.Path(__file__).resolve().parents[4] / "tools"
sys.path.insert(0, str(TOOLS))
from render.host_build import build_host

SCRIPT = pathlib.Path(__file__).with_name("render_lab_render_host.sh")


def build_render_lab_host(out, *args, cwd=None):
    """Build the app host with the requested asset options."""
    return build_host(SCRIPT, out, *args, cwd=cwd)
