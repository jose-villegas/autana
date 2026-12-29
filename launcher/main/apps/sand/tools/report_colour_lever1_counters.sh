#!/bin/sh
#
# Build and run colour_lever1_counters.c: cells marked and bytes sent per
# frame, before and after lever 1's own suppression, on a busy landscape
# scene - see that file's own top comment.
#
# Usage:
#   main/apps/sand/tools/report_colour_lever1_counters.sh

set -eu
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=build_report.sh
. "$SCRIPT_DIR/build_report.sh"

mkdir -p "$BUILD_DIR"
OUT_BIN="$BUILD_DIR/colour_lever1_counters"

compile_sand_report \
    "$SCRIPT_DIR/colour_lever1_counters.c" \
    "$SAND_DIR/material_palette.c" \
    -o "$OUT_BIN"

[ -x "$OUT_BIN" ] || OUT_BIN="$OUT_BIN.exe"

"$OUT_BIN"
