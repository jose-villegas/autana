#!/bin/sh
# Sourced by the reports that run the grid simulation.
SAND_DIR=$(CDPATH='' cd -- "$SCRIPT_DIR/.." && pwd)
LAUNCHER_DIR=$(CDPATH='' cd -- "$SCRIPT_DIR/../../../.." && pwd)
# shellcheck disable=SC2034
BUILD_DIR="$SCRIPT_DIR/build"

# shellcheck source=../../../../tools/build/find_cc.sh
. "$LAUNCHER_DIR/tools/build/find_cc.sh"
# shellcheck source=../../../../tools/build/packages.sh
. "$LAUNCHER_DIR/tools/build/packages.sh"
# shellcheck source=../../../../../scripts/lib/native_path.sh
. "$LAUNCHER_DIR/../scripts/lib/native_path.sh"

if ! CC_BIN=$(find_cc); then
    echo "No C compiler found." >&2
    echo "  Windows: winget install BrechtSanders.WinLibs.POSIX.UCRT" >&2
    echo "  Debian:  sudo apt install build-essential" >&2
    exit 1
fi

ENGINE=$(cmake -DENGINE_PART=jobs -P "$(to_native "$LAUNCHER_DIR/tools/render/engine_sources.cmake")")
compile_sand_report() {
    # shellcheck disable=SC2046,SC2086
    "$CC_BIN" -std=c11 -Wall -Wextra -Werror -Wno-unused-parameter \
        $ENGINE $(package_includes "$LAUNCHER_DIR") -I "$SAND_DIR" \
        "$SAND_DIR/sand.c" "$SAND_DIR/sand_chunk_sched.c" "$SAND_DIR/sand_impulse.c" \
        "$SAND_DIR/sand_reactions.c" "$SAND_DIR/sand_plants.c" "$SAND_DIR/sand_gas.c" \
        "$SAND_DIR/sand_liquid.c" "$SAND_DIR/material.c" "$@"
}
