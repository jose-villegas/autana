#!/bin/sh
# Check that a render's clock is its frame time, not this machine's: a draw
# that adapts to its own cost must give the same picture on every run.
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
scene_name=render_clock_fixture
scene_sources="tools/render/tests/render_clock_fixture.c"
scene_renders=""
. "$SCRIPT_DIR/../render_scene.sh"
render_scene_build "$@"
"$_rs_bin" --dt 40 -o "$scene_out_dir/clock.bmp"
echo "ok render clock: it holds within a frame and moves by --dt"
