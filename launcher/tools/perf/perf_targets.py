"""Read timing goals and ceilings emitted by the device perf budget helpers."""
import pathlib
import re

from build.c_header import read_define
from perf.log_format import log_pattern

HEADER = pathlib.Path(__file__).resolve().parents[2] / "test/perf_budget.h"
TAG = read_define(HEADER, "PERF_BUDGET_TAG") + ": "
TARGET_FIELDS = (("name", r"[^\n]+?"), ("measured", r"\d+"))
CEILING_FIELDS = (("name", r"[^\n]+?"), ("measured", r"\d+"), ("ceiling", r"\d+"))
PERF_TARGET_RE = re.compile(log_pattern(HEADER, "PERF_BUDGET_GOAL",
                                        (*TARGET_FIELDS, ("goal", r"\d+"), ("distance", r"[+-]?\d+(?:\.\d+)?"))))
PERF_SUMMARY_RE = re.compile(log_pattern(HEADER, "PERF_BUDGET_SUMMARY", (("unmet", r"\d+"),)))
PERF_UNPEGGED_RE = re.compile(log_pattern(HEADER, "PERF_BUDGET_UNPEGGED", TARGET_FIELDS))
PERF_CEILING_RES = [re.compile(log_pattern(HEADER, "PERF_BUDGET_" + kind + "_CEILING", CEILING_FIELDS, prefix=TAG))
                    for kind in ("UNDER", "OVER", "BOARD")]


def parse_perf_targets(text):
    targets = []
    summary_unmet = None
    for line in text.splitlines():
        m = PERF_SUMMARY_RE.search(line)
        if m:
            summary_unmet = int(m.group("unmet"))
            continue
        m = PERF_TARGET_RE.search(line)
        if m:
            targets.append(dict(m.groupdict(), distance=m["distance"] + "%"))
    return targets, summary_unmet


def parse_unpegged_targets(text):
    """Targets measured with no goal yet, as {name, measured}."""
    return [m.groupdict() for m in PERF_UNPEGGED_RE.finditer(text)]


def parse_perf_ceilings(text):
    """Timing guard ceilings, including board failures and QEMU's unenforced limits."""
    matches = sorted((match for pattern in PERF_CEILING_RES for match in pattern.finditer(text)),
                     key=lambda match: match.start())
    return [{field: match[field] for field in ("name", "ceiling")} for match in matches]
