#!/bin/sh
#
# Build and run serial_lag.c: how far a two-core step falls behind a serial
# one, per scene, cell for cell.
#
# The split reorders work at a chunk boundary and defers every long-reach
# trigger; that only matters where serial would have done something different
# in the same step. This prints that difference, so a partition change can be
# judged by whether the numbers fall rather than by how a pour looks - see
# serial_lag.c's own top comment.
#
# Usage:
#   main/apps/sand/tools/report_serial_lag.sh
#
set -eu
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=build_report.sh
. "$SCRIPT_DIR/build_report.sh"

mkdir -p "$BUILD_DIR"
OUT_BIN="$BUILD_DIR/serial_lag"

compile_sand_report -g -O1 \
    "$SCRIPT_DIR/serial_lag.c" \
    -o "$OUT_BIN"

# MinGW appends .exe; elsewhere the plain name is produced.
[ -x "$OUT_BIN" ] || OUT_BIN="$OUT_BIN.exe"

"$OUT_BIN"
