#!/bin/sh
# Host-only pass timing. Dispatch runs inline; these are overhead and work counts, not a two-core speedup.
set -eu
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=build_report.sh
. "$SCRIPT_DIR/build_report.sh"

mkdir -p "$BUILD_DIR"
# shellcheck disable=SC2046
compile_sand_report -g -O1 $(testkit_includes "$LAUNCHER_DIR") \
    "$SCRIPT_DIR/crossflow_bench.c" "$SAND_DIR/tests/suite_sand_scenes.c" "$SAND_DIR/tests/suite_sand_common.c" \
    "$LAUNCHER_DIR/packages/testkit/unity/unity.c" "$LAUNCHER_DIR/test/suites.c" "$LAUNCHER_DIR/packages/testkit/harness/registry.c" \
    -Wl,--wrap=sand_step_liquids -lm -o "$BUILD_DIR/crossflow_bench"
OUT="$BUILD_DIR/crossflow_bench"
[ -x "$OUT" ] || OUT="$OUT.exe"
exec "$OUT"
