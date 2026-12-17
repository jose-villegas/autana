#!/bin/sh
#
# Build and render every declared scene, and fail if any of them stops
# producing the image it declared.
#
#   ./launcher/tools/render/render_all_scenes.sh [-o <dir>]
#
# The standing check that the host render harness still works. Scenes are
# found, never listed: every *_render_host.sh under launcher/ is one,
# whether it belongs to the engine (tools/render/scenes/) or to an app (that app's own
# tools/), so adding a scene is one file and deleting an app takes its
# scenes with it.
#
# Self-checking without Python: each scene script compares what the binary
# says it wrote against the size that scene declared AND against the content
# hash pinned beside that scene, and this fails on the first scene that
# fails. A missing compiler or CMake skips the scenes here, the
# same way test/check_app_sources.sh treats it.
#
# Every render also runs the frame watch (render_watch.h): a scene whose
# steady state allocates or prints fails. tests/check_frame_watch.sh, run
# first, proves that check still fails what it should.
# tests/check_render_clock.sh proves a render never reads this machine's clock.
# tests/check_scene_assets.sh, run next, proves a scene's scene_assets
# packs are found, overridable and required.
#
# --update-baseline re-pins every scene's hashes. It is a deliberate act:
# run it only after looking at the images and agreeing the pixels should
# have changed.
#
# With -o, each scene writes into its own subdirectory of that directory
# instead of the results/render/ folder beside it.
#
# --video asks every scene to also write each render's frames to an AVI
# beside its BMP; it does not change what gets pinned.
#
# POSIX sh, like the rest of this directory.

set -eu

TOOLS_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
LAUNCHER_DIR=$(CDPATH= cd -- "$TOOLS_DIR/../.." && pwd)

OUT_ROOT=""
SCENE_ARGS=""
while [ $# -gt 0 ]; do
    case "$1" in
        -o) OUT_ROOT="$2"; shift 2 ;;
        --update-baseline) SCENE_ARGS="$SCENE_ARGS --update-baseline"; shift ;;
        --video) SCENE_ARGS="$SCENE_ARGS --video"; shift ;;
        *) echo "usage: $0 [-o <dir>] [--update-baseline] [--video]" >&2; exit 2 ;;
    esac
done

# shellcheck source=../build/find_cc.sh
. "$TOOLS_DIR/../build/find_cc.sh"
if ! find_cc > /dev/null; then
    echo "No C compiler found - skipping the host render scenes." >&2
    echo "  Windows: winget install BrechtSanders.WinLibs.POSIX.UCRT" >&2
    echo "  Debian:  sudo apt install build-essential" >&2
    exit 0
fi

if ! command -v cmake > /dev/null 2>&1; then
    echo "No CMake found - skipping the host render scenes." >&2
    echo "  Windows: winget install Kitware.CMake" >&2
    echo "  Debian:  sudo apt install cmake" >&2
    exit 0
fi

scenes=$(find "$LAUNCHER_DIR" -name '*_render_host.sh' ! -path '*/build*' | sort)
if [ -z "$scenes" ]; then
    echo "No *_render_host.sh found under $LAUNCHER_DIR" >&2
    exit 1
fi

echo "--- frame watch"
sh "$TOOLS_DIR/tests/check_frame_watch.sh"
echo "--- render clock"
sh "$TOOLS_DIR/tests/check_render_clock.sh"
echo "--- scene assets"
sh "$TOOLS_DIR/tests/check_scene_assets.sh"

count=0
for scene in $scenes; do
    name=$(basename "$scene" _render_host.sh)
    echo "--- $name"
    # shellcheck disable=SC2086
    if [ -n "$OUT_ROOT" ]; then
        sh "$scene" -o "$OUT_ROOT/$name" $SCENE_ARGS
    else
        sh "$scene" $SCENE_ARGS
    fi
    count=$((count + 1))
done

echo "$count scenes rendered, every image the size its scene declared"
