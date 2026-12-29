#!/bin/sh
#
# Build and run chunk_layout.c: how evenly each candidate chunk layout
# divides a board's work, per quality grid, scene and gravity class, with a
# shortlist of sides per quality for the QEMU sweep to measure for real.
#
# Host-only and deterministic - no device, no clock, no wall time anywhere in
# the output. See chunk_layout.c's own top comment for what the numbers are
# and, more to the point, what they are not.
#
# Usage:
#   main/apps/sand/tools/report_chunk_layout.sh [OUT.md]
#
#   OUT.md   markdown report path. Default:
#            main/apps/sand/tools/results/chunk_layout_<timestamp>.md

set -eu
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=build_report.sh
. "$SCRIPT_DIR/build_report.sh"
REPORT_DIR="$SCRIPT_DIR/results"

mkdir -p "$BUILD_DIR" "$REPORT_DIR"
OUT_BIN="$BUILD_DIR/chunk_layout"

# shellcheck disable=SC2046
compile_sand_report -g -O2 \
    $(testkit_includes "$LAUNCHER_DIR") \
    "$SCRIPT_DIR/chunk_layout.c" \
    "$SAND_DIR/tests/suite_sand_scenes.c" \
    "$SAND_DIR/tests/suite_sand_common.c" \
    "$LAUNCHER_DIR/packages/testkit/unity/unity.c" \
    "$LAUNCHER_DIR/test/suites.c" "$LAUNCHER_DIR/packages/testkit/harness/registry.c" \
    -lm -o "$OUT_BIN"

# MinGW appends .exe; elsewhere the plain name is produced.
[ -x "$OUT_BIN" ] || OUT_BIN="$OUT_BIN.exe"

OUT_MD="${1:-$REPORT_DIR/chunk_layout_$(date +%Y%m%d_%H%M%S).md}"
"$OUT_BIN" > "$OUT_MD"
echo "chunk layout report: $OUT_MD"
