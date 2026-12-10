"""Markdown tables for generated doc blocks: write, parse back and collapse
them, plus the CPU fidelity tables from the doc-image run's comparison logs."""
import argparse
import csv
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

SETTINGS_HEADER = pathlib.Path(__file__).resolve().parents[2] / "main/render/settings/render_settings.h"
SWEEP_GATE_OFF = 64
# A fidelity table's score columns after Variant, as r3d/bake_fidelity.py's table() writes them too; the doc
# charts read them back by these names.
MEAN, P95, SSIM, EDGE, INTERIOR, BLURRED, FLIP = (
    "Mean dE76", "p95 dE76", "Luma SSIM", "Edge dE76", "Interior dE76", "Blurred dE76", "Mean FLIP")
SCORE_COLUMNS = (MEAN, P95, BLURRED, FLIP, SSIM, EDGE, INTERIOR)
# The indirect-look table's columns after Look; the doc charts read them back by these names.
LOOK_MEAN_COLUMNS = ("Mean dE76, physical", "Mean dE76, own")
LOOK_COLUMNS = LOOK_MEAN_COLUMNS + ("p95, physical", "Blurred dE76, physical", "Mean FLIP, physical", "SSIM, physical",
                                   "Blurred dE76, own", "Mean FLIP, own", "SSIM, own")
MICROSECONDS_PER_MILLISECOND = 1000

SCORE = re.compile(r"^(.+): mean DeltaE76 ([\d.]+), p95 DeltaE76 ([\d.]+), "
                   r"(?:blurred DeltaE76 ([\d.]+), mean FLIP ([\d.]+), )?luma SSIM (-?[\d.]+), "
                   r"edge DeltaE76 ([\d.]+), interior DeltaE76 ([\d.]+)", re.M)


def small_fill_styles():
    return re.findall(r"SMALL_FILL_([A-Z]+)(?=\s*[,}])", re.search(
        r"typedef enum \{([^}]+)\} small_fill_style_t;", SETTINGS_HEADER.read_text()).group(1) + "}")


def markdown(headers, rows):
    cell = lambda value: str(value).replace("|", "\\|").replace("\n", " ")
    headers = [cell(value) for value in headers]
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    return "\n".join(lines + ["| " + " | ".join(map(cell, row)) + " |" for row in rows]) + "\n"


def table_rows(text, include_empty=False):
    """Yield line number, headers and cells; include_empty also yields header-only tables with no cells."""
    lines = text.splitlines()
    number = 0
    cells = lambda row: [cell.strip().replace('\\|', '|') for cell in re.split(r'(?<!\\)\|', row.strip())[1:-1]]
    while number + 1 < len(lines):
        header, divider = lines[number].strip(), lines[number + 1].strip()
        if not (header.startswith("|") and divider.startswith("|") and
                re.fullmatch(r"[| :\-]+", divider)):
            number += 1
            continue
        headings = cells(header)
        number += 2
        if include_empty and (number == len(lines) or not lines[number].lstrip().startswith("|")):
            yield number, headings, []
        while number < len(lines) and lines[number].lstrip().startswith("|"):
            yield number + 1, headings, cells(lines[number])
            number += 1



def parse_table(body, key, required=()):
    tables = []
    previous = None
    for line, headers, cells in table_rows(body, include_empty=True):
        if key not in headers:
            continue
        if headers is not previous:
            missing = set(required) - set(headers)
            if missing:
                raise ValueError(f'{key}: missing columns: {", ".join(sorted(missing))}')
            tables.append((headers, []))
            previous = headers
        if not cells:
            continue
        if len(cells) != len(headers):
            raise ValueError(f'{key}: malformed table row: {body.splitlines()[line - 1]}')
        tables[-1][1].append(dict(zip(headers, cells)))
    if len(tables) != 1:
        raise ValueError(f'{key}: expected one table, found {len(tables)}')
    return tables[0]


def collapsed(summary, table):
    return f'<details><summary>{summary}</summary>\n\n{table}\n</details>\n'


def scores(path):
    found = {}
    for label, mean, p95, blurred, flip, ssim, edge, interior in SCORE.findall(path.read_text(encoding="utf-8")):
        found[label] = tuple(float(value) if value else None
                             for value in (mean, p95, ssim, edge, interior, blurred, flip))
    if not found:
        raise ValueError(f"no fidelity scores in {path}")
    return found


def sweep_rows(data, name):
    """Validated perf_sweep rows and their recorded plan."""
    plan = json.loads((data / f"{name}-plan.json").read_text())
    rows = json.loads((data / f"{name}-sweep.json").read_text())["rows"]
    if len(rows) != len(plan["points"]) or len({row["build"] for row in rows}) != 1:
        raise ValueError(f"{name}: needs one build and every planned point")
    if len({capture["board"] for capture in plan["captures"]}) != 1:
        raise ValueError(f"{name}: needs one board")
    rows = sorted(rows, key=lambda row: row["point"])
    for index, row in enumerate(rows):
        point = plan["points"][index]
        if row["point"] != index or row["knobs"] != point.get("knobs", point):
            raise ValueError(f"{name}: sweep differs from its plan")
        for metric in row["metrics"].values():
            if not metric["observations"] or metric["mean"] <= 0:
                raise ValueError(f"{name}: missing positive measurements")
    return plan, rows


SWEEP_SUMMARIES = {"ceiling-gate": "Ceiling by gate, FLAT, rows in the sweep's point order",
                   "styles": "Camera style, rows in the sweep's point order"}


def small_fill_board(data, scene_id, object_name):
    """Flat camera settings plus optional camera-style measurements, each a collapsed sweep."""
    styles = small_fill_styles()
    mesh = f"run_{scene_id}_perf_suite/{object_name} quarter=landscape"
    tables = []
    for name in ("ceiling-gate", "styles"):
        if name == "styles" and not (data / f"{name}-plan.json").exists():
            continue
        _, rows = sweep_rows(data, name)
        skin = [key for key in rows[0]["metrics"] if re.search(
            r"/render paused=0 (?:joints=\d+ )?quarter=landscape$", key)]
        if len(skin) != 1:
            raise ValueError(f"{name}: needs one skinned landscape render metric")
        base = rows[0]["metrics"]
        measured = []
        for row in rows:
            knobs = row["knobs"]
            if name == "ceiling-gate":
                ceiling = knobs["r3d_span.small_max_side"]
                gate = knobs["r3d_span.small_flat_spread_far"]
                gate = 0 if gate == SWEEP_GATE_OFF else gate
                style = styles[0]
            else:
                ceiling = knobs["render_lab.small_fill_ceiling"]
                gate = knobs["render_lab.small_fill_gate"]
                style = styles[knobs["render_lab.small_fill_style"]]
            values = []
            for metric in (mesh, skin[0]):
                value = row["metrics"][metric]["mean"]
                values.extend((f"{value / MICROSECONDS_PER_MILLISECOND:.3f}", f"{100 * (value / base[metric]['mean'] - 1):+.2f}%"))
            measured.append((ceiling, gate, style, *values))
        tables.append(collapsed(SWEEP_SUMMARIES[name], markdown(
            ["Ceiling", "Gate", "Style", "Mesh frame ms", "vs first row", "Skinned render ms", "vs first row"],
            measured)))
    return "\n".join(tables)


def write_small_fill(work, out, scene_id, object_name, data):
    """Temporal CSVs and recorded board sweeps."""
    out.mkdir(parents=True, exist_ok=True)
    temporal = []
    for line in (work / "small-fill-looks.tsv").read_text().splitlines():
        name, label = line.split("|")[:2]
        with (work / f"small-fill-{name}.frames.csv").open() as handle:
            frames = list(csv.DictReader(handle))[1:]
        if not frames:
            raise ValueError("temporal table needs frame transitions")
        temporal.append((label, f'{sum(float(f["extra_change_levels"]) for f in frames) / len(frames):.3f}',
                         f'{sum(float(f["blocks_popping_pct"]) for f in frames) / len(frames):.4f}%'))
    (out / "small-fill-temporal.md").write_text(markdown(
        ["Look vs SMOOTH", "Extra frame-to-frame change (levels of 255)", "Blocks popping (>8/255)"], temporal), encoding="utf-8")
    (out / "small-fill-board.md").write_text(small_fill_board(data, scene_id, object_name), encoding="utf-8")


def score_table(rows):
    """A fidelity table of (label, scores) rows in the order given."""
    lines = ["| Variant | " + " | ".join(SCORE_COLUMNS) + " |", "|---|" + "---:|" * len(SCORE_COLUMNS)]
    for label, values in rows:
        mean, p95, ssim, edge, interior, *perceptual = values
        blurred, flip = perceptual or (None, None)
        cells = (mean, p95, blurred, flip, ssim, edge, interior)
        formats = (".3f", ".3f", ".3f", ".4f", ".4f", ".3f", ".3f")
        lines.append("| " + " | ".join([label] + [
            format(value, form) if value is not None else "" for value, form in zip(cells, formats)]) + " |")
    return "\n".join(lines) + "\n"


def write_tables(work, out, scene_id, object_name):
    """The CPU fidelity tables of the scene's renderer `object_name`."""
    out.mkdir(parents=True, exist_ok=True)
    indirect = scores(work / "indirect-compare.log")
    (out / f"{scene_id}-fidelity.md").write_text(score_table(
        [(object_name, scores(work / "committed-smooth-compare.log")["frames mean"])]), encoding="utf-8")
    (out / f"{scene_id}-indirect.md").write_text(score_table(
        [(f"{object_name}, {kind} light", indirect[label])
         for kind, label in (("direct", "direct light only"), ("indirect", "two bounces"))]), encoding="utf-8")
    look = scores(work / "indirect-look.log")
    lines = ["| Look | " + " | ".join(LOOK_COLUMNS) + " |", "|---|" + "---:|" * len(LOOK_COLUMNS)]
    for label, (physical, own) in [("Direct light only", (indirect["direct light only"], None))] + [
        (label, (look[label], look[label + " (own reference)"]))
        for label in ("intensity 1", "intensity 2", "intensity 3", "albedo boost 2")
    ]:
        mean, p95, ssim, _edge, _interior, *perceptual = physical
        blurred, flip = perceptual or (None, None)
        own_mean, _p95, own_ssim, _edge, _interior, *own_perceptual = own or (None,) * 5
        own_blurred, own_flip = own_perceptual or (None, None)
        cells = (mean, own_mean, p95, blurred, flip, ssim, own_blurred, own_flip, own_ssim)
        lines.append("| " + " | ".join([label] + [
            f"{value:.4f}" if value is not None else "" for value in cells]) + " |")
    (out / f"{scene_id}-indirect-look.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=pathlib.Path)
    parser.add_argument("out", type=pathlib.Path)
    parser.add_argument("scene_id")
    parser.add_argument("object_name")
    parser.add_argument("--small-fill-data", type=pathlib.Path)
    args = parser.parse_args()
    if args.small_fill_data:
        write_small_fill(args.work, args.out, args.scene_id, args.object_name, args.small_fill_data)
    else:
        write_tables(args.work, args.out, args.scene_id, args.object_name)
