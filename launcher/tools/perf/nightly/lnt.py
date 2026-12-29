"""LNT v2 timing reports and board-local night manifests."""
from dataclasses import asdict
import json
from pathlib import Path

MICROSECONDS_PER_SECOND = 1_000_000
# Build variant and options every nightly capture uses.
VARIANT = "diag"
LAYOUT_SEED = 0
BUILD_FLAGS = ("--perf-scope", "--layout-seed", str(LAYOUT_SEED))
IMAGE = " ".join((VARIANT, *BUILD_FLAGS))
# A night's key, as MARKER_KEY_FORMAT writes it, and the folder of night records beside the boards'.
NIGHT_KEY_GLOB = "????-??-??-????"
NIGHTS = "nights"


def lnt_report(machine, board, commit, pr, role, night, build_id, image_hash, start, end, rows):
    return {
        "format_version": "2",
        "machine": {"name": machine, "board": board, "image": IMAGE},
        "run": {"start_time": start, "end_time": end, "llvm_project_revision": commit,
                "pr": pr, "build_id": build_id, "image_hash": image_hash, "night": night, "role": role},
        "tests": [{"name": name, "execution_time": [value / MICROSECONDS_PER_SECOND for value in values]}
                  for name, values in rows.items()],
    }


def night_manifest(board, machine, night, lane, results, stop_reason, last_measured, selftest, started, ended):
    steps = []
    for result in results:
        entry = asdict(result)
        entry.update(entry.pop("step"))
        steps.append(entry)
    return dict(board=board, machine=machine, night=night, lane=lane, steps=steps,
                stop_reason=stop_reason, last_measured=last_measured, selftest=selftest, started=started, ended=ended)


def night_ran(manifest):
    """True for completed board work, False for an outage, None for neither.
    A refused table still came from a complete capture. Cursors can come from an earlier night."""
    if not (manifest and manifest.get("ended")) or manifest.get("stop_reason") not in (None, "busy", "deadline"):
        return False
    outcomes = {step["outcome"] for step in manifest.get("steps", [])}
    selftest = manifest.get("selftest", {}).get("outcome")
    if selftest == "incomplete" or ("capture_failed" in outcomes and "measured" not in outcomes):
        return False
    if selftest in ("passed", "failed") or outcomes.intersection(("measured", "tables_refused")):
        return True
    return None


def read_night(data_dir, board, key):
    """A lane's manifest for the night keyed `key`, or None."""
    path = Path(data_dir) / "scoped" / board / key / "night.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def read_last_night(data_dir, board):
    paths = sorted((Path(data_dir) / "scoped" / board).glob(NIGHT_KEY_GLOB + "/night.json"))
    return json.loads(paths[-1].read_text(encoding="utf-8")) if paths else None


def manifests_since(data_dir, key):
    """Every board's night manifests from the night keyed `key` on."""
    return [json.loads(path.read_text(encoding="utf-8"))
            for path in sorted((Path(data_dir) / "scoped").glob(f"*/{NIGHT_KEY_GLOB}/night.json"))
            if path.parent.name >= key]


def night_record_path(data_dir, key):
    """Where the night keyed `key` records its queue: the tip it planned at, each lane's dealt steps and the rest."""
    return Path(data_dir) / "scoped" / NIGHTS / (key + ".json")


def read_last_night_record(data_dir):
    """The latest night record as (key, record), or None before the first."""
    paths = sorted((Path(data_dir) / "scoped" / NIGHTS).glob(NIGHT_KEY_GLOB + ".json"))
    return (paths[-1].stem, json.loads(paths[-1].read_text(encoding="utf-8"))) if paths else None
