#!/bin/sh
#
# Build and run rng_low_bits.c: whether masking the low bits of a draw
# gives correlated rolls, and whether the sealed gas pocket that raised
# the question is explained by the generator or by the scene.
#
# Everything here is host-only and deterministic - no device, no clock.
# See rng_low_bits.c's own top comment for what each section measures.
#
# Usage:
#   main/apps/sand/tools/report_rng_low_bits.sh

set -eu
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=build_report.sh
. "$SCRIPT_DIR/build_report.sh"

mkdir -p "$BUILD_DIR"
OUT_BIN="$BUILD_DIR/rng_low_bits"

compile_sand_report -g -O2 \
    "$SCRIPT_DIR/rng_low_bits.c" \
    -o "$OUT_BIN"

# MinGW appends .exe; elsewhere the plain name is produced.
[ -x "$OUT_BIN" ] || OUT_BIN="$OUT_BIN.exe"

"$OUT_BIN"
