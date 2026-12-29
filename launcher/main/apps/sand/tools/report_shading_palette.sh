#!/bin/sh
#
# Build and run shading_palette.c: every colour sand's shading can produce,
# a proposed 256-entry palette for it, and six landscape scenes rendered
# both ways for a human to judge - see shading_palette.c's own top comment.
#
# Usage:
#   main/apps/sand/tools/report_shading_palette.sh [header-path] [results-dir]
#
# Regenerates header-path (default main/apps/sand/sand_palette256.h, the
# device's own copy of the same palette) and writes stats.txt, mapping.csv,
# palette_swatches.png, and per scene scene_<name>.png (original | 256 | 16
# dithered) and scene_<name>_16_per_scene.png into results-dir (default:
# build/shading_palette_results/ beside this script). The sweep calls material_colours()
# a few billion times, so a run takes a minute or two.

set -eu
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=build_report.sh
. "$SCRIPT_DIR/build_report.sh"
RESULTS_DIR="${2:-$BUILD_DIR/shading_palette_results}"

mkdir -p "$RESULTS_DIR"
# A binary of its own per run, so two runs in one tree (a gate and a person)
# never link over each other's executable.
BIN_DIR=$(mktemp -d)
trap 'rm -rf "$BIN_DIR"' EXIT HUP INT TERM
OUT_BIN="$BIN_DIR/shading_palette"

compile_sand_report -g -O2 -I "$LAUNCHER_DIR/tools/gen" \
    "$SCRIPT_DIR/shading_palette.c" \
    "$SAND_DIR/material_palette.c" \
    "$LAUNCHER_DIR/tools/gen/draw_palette_gen.c" \
    -o "$OUT_BIN" -lm

[ -x "$OUT_BIN" ] || OUT_BIN="$OUT_BIN.exe"

"$OUT_BIN" "$RESULTS_DIR" minimax "${1:-$SAND_DIR/sand_palette256.h}"
