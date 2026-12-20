"""The `--test` limits a project's firmware accepts, read from that project's own suites.h."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "launcher/tools"))
from build.math_constants import blank_comments, integer_defines  # noqa: E402

SUITES_HEADER = "launcher/test/suites.h"


def filter_limits(project):
    """The longest pattern and the most patterns one request of `project`'s firmware accepts."""
    text = (Path(project) / SUITES_HEADER).read_text(encoding="utf-8")
    definitions = integer_defines([blank_comments(text)])
    for name in ("SUITE_FILTER_LEN", "SUITE_FILTER_MAX"):
        if definitions.get(name, 0) <= 0:
            raise ValueError(f"invalid filter limit {name}")
    return definitions["SUITE_FILTER_LEN"] - 1, definitions["SUITE_FILTER_MAX"]
