"""Compiler inputs shared with the host renderer."""
from pathlib import Path
import subprocess


def engine_sources(part="", script=Path(__file__).with_suffix(".cmake")):
    """Return source paths and compiler flags, keeping paths with spaces intact."""
    lines = subprocess.check_output(["cmake", f"-DENGINE_PART={part}", "-P", script], text=True).splitlines()
    return ([Path(line) for line in lines if not line.startswith("-")],
            [line for line in lines if line.startswith("-")])
