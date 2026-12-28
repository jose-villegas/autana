#!/usr/bin/env python3
"""Turn a device capture into a Markdown report of checkpoint frame costs.

Total/Image/Present/Draw/Wait/Send carry a full min/max/avg/med/p95 breakdown;
Clear/Floor/Axes/Curve/Zeros/Title are logged as averages.
A DEVICE_BUILD suite has no mounted filesystem, so the host generates
this report from a captured serial log.

Each checkpoint's own label states what point in the animation it froze
time at (curve_climbing, crossfade_mid, ...), see suite_boot_anim_perf.c's
own build_checkpoints(), rather than this script needing to know what any
particular one means, so a new checkpoint added to the suite shows up in
the report with no changes needed here.

The Timings table holds one mean per checkpoint, layout and chosen phase, named
`<checkpoint>/<layout>/<phase>`, the rows perf_compare reads. It shows the
whole frame (Total) unless --phase names others: a phase a layout does not
run logs 0 us, which perf_compare counts as not measured.

Usage:
    python tools/boot_anim/report_boot_anim_perf.py <raw_capture.txt> <out.md> [--phase NAME ...]

Exit 2 means the capture has no checkpoint in it to report on.
"""
import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "perf"))
from phase_report import phase_stats, write_phase_report  # noqa: E402

# "I (2795) boot_anim_perf: === BOOT_ANIM PERF curve_climbing (now_ms=1510, 60 samples) ==="
HEADER_RE = re.compile(
    r"boot_anim_perf:\s*===\s*BOOT_ANIM PERF\s+(?P<label>\S+)\s+"
    r"\(now_ms=(?P<now_ms>\d+),\s+(?P<samples>\d+)\s+samples(?:,\s+mode=(?P<mode>\w+))?\)\s*==="
)

# "I (...) boot_anim_perf: Total:   min=29997us max=30607us avg=30009us med=29999us p95=29999us (33.3/33.3/33.3 fps)"
FULL_PHASE_RE = re.compile(
    r"boot_anim_perf:\s*(?P<phase>Total|Image|Present|Draw|Wait|Send):\s*"
    r"min=(?P<min>\d+)us\s+max=(?P<max>\d+)us\s+avg=(?P<avg>\d+)us\s+"
    r"med=(?P<med>\d+)us\s+p95=(?P<p95>\d+)us"
)

# "I (...) boot_anim_perf: Floor:   avg=6852us (22.8%)"
AVG_PHASE_RE = re.compile(
    r"boot_anim_perf:\s*(?P<phase>Clear|Floor|Axes|Curve|Zeros|Title):\s*"
    r"avg=(?P<avg>\d+)us"
)

PHASE_ORDER = ["Total", "Clear", "Floor", "Axes", "Curve", "Zeros", "Image", "Title", "Present", "Draw", "Wait", "Send"]
LAYOUT_PHASES = {"Draw", "Wait", "Send"}
FRAME_PHASE = "Total"


def parse_capture(capture_path: str):
    with open(capture_path, "r", errors="replace") as f:
        lines = f.read().splitlines()

    runs = {}          # label -> {"now_ms": int, "samples": int, "phases": {phase: {...}}}
    order = []          # labels in the order they first appeared
    duplicates = []     # labels whose header line appeared more than once
    current_label = None

    for line in lines:
        hm = HEADER_RE.search(line)
        if hm:
            mode = hm.group("mode")
            label = hm.group("label")
            current_label = f"{label}/{mode}" if mode else label
            if current_label not in runs:
                order.append(current_label)
            else:
                # A second header for a label already seen; two runs of the
                # same suite concatenated into one capture (e.g. re-run after
                # a fix, or a full-selftest capture that looped). Silently
                # overwriting here would let a LATER, possibly-worse run
                # (still contended, still warming up) quietly replace an
                # earlier one with no trace in the report, the exact "which
                # numbers am I actually looking at" trap this list exists to
                # avoid. Last occurrence still wins (the most recent run in
                # the capture is the most likely one anybody meant to keep),
                # but every overwrite is now surfaced instead of silent.
                duplicates.append(current_label)
            runs[current_label] = {
                "label": label,
                "mode": mode,
                "now_ms": int(hm.group("now_ms")),
                "samples": int(hm.group("samples")),
                "phases": {},
            }
            continue

        fm = FULL_PHASE_RE.search(line)
        if fm and current_label is not None:
            runs[current_label]["phases"][fm.group("phase")] = phase_stats(fm)
            continue

        am = AVG_PHASE_RE.search(line)
        if am and current_label is not None:
            runs[current_label]["phases"][am.group("phase")] = phase_stats(am)

    return runs, order, duplicates


def incomplete_labels(runs, order):
    """Labels whose run is missing one or more of PHASE_ORDER's lines; a
    capture that was cut off (timeout, device reset, a too-short
    --max-seconds on device.py's own run-suite/selftest) mid-checkpoint
    would otherwise produce a report that LOOKS complete: every table still
    renders, just with a "?" in a cell here and there that is easy to read
    as "this phase cost nothing" rather than "this line never arrived".
    Surfaced as an explicit warning instead, both to stdout and in the
    report itself."""
    missing = []
    for label in order:
        have = set(runs[label]["phases"].keys())
        required = PHASE_ORDER if runs[label]["mode"] else [p for p in PHASE_ORDER if p not in LAYOUT_PHASES]
        gap = [p for p in required if p not in have]
        if gap:
            missing.append((label, gap))
    return missing


def timing_lines(runs, order, phases):
    """One uniquely named mean per run and phase, as a table perf_compare reads."""
    lines = ["## Timings", "", "| Name | Mean (us) |", "|---|---:|"]
    for key in order:
        measured = runs[key]["phases"]
        lines += [f"| `{key}/{phase}` | {measured[phase]['avg']} |" for phase in phases if phase in measured]
    return lines + [""]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture_path", help="Raw capture (RUNSUITE run_boot_anim_perf_suite, or a full selftest capture)")
    parser.add_argument("out_path", help="Markdown file to write")
    parser.add_argument("--phase", action="append", choices=PHASE_ORDER,
                        help=f"a phase the Timings table lists, repeatable; {FRAME_PHASE} when omitted")
    args = parser.parse_args()

    runs, order, duplicates = parse_capture(args.capture_path)
    if not runs:
        # A header-and-timestamp report over an empty table reads like a
        # clean run of nothing. A report of nothing is not a report.
        print(f"{args.capture_path} has no BOOT_ANIM PERF run headers in it - "
              "the RUNSUITE line never reached a listener, the suite is not "
              "in this image, or the device crashed before the first "
              "checkpoint.", file=sys.stderr)
        return 2

    lines = []
    lines.append("# Boot Animation Performance Report")
    lines.append("")
    lines.append(f"Captured: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    lines.append(f"Source: `{args.capture_path}`")
    lines.append("")

    gaps = incomplete_labels(runs, order)
    if gaps or duplicates:
        lines.append("## Warnings")
        lines.append("")
        for label, missing_phases in gaps:
            msg = (f"`{label}` is missing {', '.join(missing_phases)} - "
                   f"the capture was likely cut off before this checkpoint "
                   f"finished logging; treat its numbers below as incomplete, "
                   f"not zero.")
            lines.append(f"- {msg}")
            print(f"WARNING: {msg}", file=sys.stderr)
        for label in duplicates:
            msg = (f"`{label}` had more than one BOOT_ANIM PERF header in "
                   f"this capture - only the LAST occurrence is reported "
                   f"below, earlier ones were discarded.")
            lines.append(f"- {msg}")
            print(f"WARNING: {msg}", file=sys.stderr)
        lines.append("")
    lines.append("## Checkpoints")
    lines.append("")
    lines.append("| Checkpoint | now_ms | samples |")
    lines.append("|---|---:|---:|")
    for label in order:
        run = runs[label]
        lines.append(f"| `{label}` | {run['now_ms']} | {run['samples']} |")
    lines.append("")

    lines += timing_lines(runs, order, args.phase or [FRAME_PHASE])

    lines.extend(["## PSRAM contention", "", "Draw while sending minus FULL_FB draw with panel idle.", "",
                  "| Checkpoint | Average draw difference (us) |", "|---|---:|"])
    for key in order:
        run = runs[key]
        if run["mode"] != "DOUBLE_FB_CONTENDED":
            continue
        idle = runs.get(f"{run['label']}/FULL_FB", {})
        idle_draw = idle.get("phases", {}).get("Draw", {}).get("avg")
        contended_draw = run["phases"].get("Draw", {}).get("avg")
        if idle_draw is not None and contended_draw is not None:
            lines.append(f"| `{run['label']}` | {contended_draw - idle_draw} |")
    lines.append("")

    write_phase_report(args.out_path, lines, runs, order, PHASE_ORDER,
                       lambda label, run: f"## `{label}` (now_ms={run['now_ms']}, {run['samples']} samples)")

    warning_count = len(gaps) + len(duplicates)
    suffix = f" ({warning_count} warning(s) - see stderr)" if warning_count else ""
    print(f"{len(runs)} checkpoint(s) -> {args.out_path}{suffix}")
    return 1 if gaps else 0


if __name__ == "__main__":
    sys.exit(main())
