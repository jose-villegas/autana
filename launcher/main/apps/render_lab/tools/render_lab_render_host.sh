#!/bin/sh
#
# Render this app's scenes on a host, with no board and no flash cycle.
#
#   ./launcher/main/apps/render_lab/tools/render_lab_render_host.sh [-o <dir>]
#
# Each declared render starts on one scene (--scene) via
# render_lab.start_key and steps 16 ms frames, full-framebuffer
# layout. Landscape is the shipping orientation, so it leads; a panel-native
# render is the shape tools/render/render_diff.sh compares a device capture against.
#
# Everything beyond the declarations below - finding a compiler, building,
# checking each image against its declared size and pin, converting to PNG -
# is launcher/tools/render/render_scene.sh.

set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

scene_name=render_lab

scene_ui=1
scene_target=render_host
scene_sources="
main/console/console_words.c
main/app/app_registry.c
main/input/touch/gesture.c
main/input/mapping/orbit_motion_touch.c
main/input/motion/gravity.c
main/shell/shell_home_edge.c
main/apps/render_lab/tools/render_lab_render_host.c
$(CDPATH= cd -- "$SCRIPT_DIR/../../../../" &&
    find main/apps/render_lab main/lab \( -type d \( -name tools -o -name tests -o -name test \) -prune \) -o \
        \( -type f -name '*.c' ! -name 'suite_*.c' -print \) | LC_ALL=C sort)
"
scene_defines="-DCONFIG_LAUNCHER_DEVELOPMENT=0"
case "${AUTANA_CURVE_BENCH:-}" in
    profile|counts)
        scene_provider=
        scene_sources="$scene_sources main/apps/render_lab/tools/curve_draw_bench.c"
        scene_out_dir="$SCRIPT_DIR/results/render/curve-$AUTANA_CURVE_BENCH"
        scene_defines="$scene_defines -fno-omit-frame-pointer"
        scene_link_options="-Wl,--wrap=raster_draw -Wl,--wrap=r3d_curve_prepare -Wl,--wrap=r3d_span_ribbon"
        if [ "$AUTANA_CURVE_BENCH" = profile ]; then
            scene_defines="$scene_defines -DR3D_PATHS=0"
        fi
        ;;
esac

# AUTANA_FRAME_COST=1 counts the frame's brackets as the board's perf-scope build
# does and prints their report line (render_lab_render_host.c).
if [ -n "${AUTANA_FRAME_COST:-}" ]; then
    scene_sources="$scene_sources tools/render/frame_cost_host.c"
    scene_defines="$scene_defines -DFRAME_COST_HOST -DCONFIG_LAUNCHER_SELFTEST_SCOPE_PERF=1"
fi

# The lit-mesh scene's views (--view shaded|depth|tiles|meshlets|cull|overdraw) are raster_show()
# over the same frame, so each is unpinned for the reason the shaded one is: its
# camera path is float, so which pixels a triangle reaches is not identical on
# every compiler. The tests in tools/tests compare the views with each other.
#
scene_renders="
sponza-landscape-hud|--quarter 1 --scene sponza --frames 2|448x368|nopin
sponza-portrait-hud|--quarter 0 --scene sponza --frames 2|368x448|nopin
sponza-title-fading|--quarter 1 --scene sponza --frames 110|448x368|nopin
sponza-landscape|--quarter 1 --no-hud --scene sponza --frames 2|448x368|nopin
sponza-portrait|--quarter 0 --no-hud --scene sponza --frames 2|368x448|nopin
sponza-flipped|--quarter 3 --no-hud --scene sponza --frames 2|448x368|nopin
sponza-depth-landscape|--quarter 1 --no-hud --scene sponza --frames 2 --view depth|448x368|nopin
sponza-depth-portrait|--quarter 0 --no-hud --scene sponza --frames 2 --view depth|368x448|nopin
sponza-depth-flipped|--quarter 3 --no-hud --scene sponza --frames 2 --view depth|448x368|nopin
sponza-tiles-landscape|--quarter 1 --no-hud --scene sponza --frames 2 --view tiles|448x368|nopin
sponza-tiles-portrait|--quarter 0 --no-hud --scene sponza --frames 2 --view tiles|368x448|nopin
sponza-tiles-flipped|--quarter 3 --no-hud --scene sponza --frames 2 --view tiles|448x368|nopin
menu-sponza-landscape|--quarter 1 --menu --scene sponza --frames 4|448x368
menu-sponza-portrait|--quarter 0 --menu --scene sponza --frames 4|368x448
menu-capybara-landscape|--quarter 1 --menu --scene capybara --frames 4|448x368
menu-capybara-portrait|--quarter 0 --menu --scene capybara --frames 4|368x448
menu-capybara-clips|--quarter 0 --menu --scene capybara --tap 184,172 --frames 6|368x448
menu-sponza-small-fill|--quarter 0 --menu --scene sponza --tap 184,342 --frames 6|368x448
menu-sponza-small-fill-landscape|--quarter 1 --menu --scene sponza --tap 46,224 --frames 6|448x368
menu-sponza-scene|--quarter 0 --menu --scene sponza --tap 184,72 --frames 6|368x448
menu-sponza-mesh|--quarter 0 --menu --scene sponza --tap 184,172 --frames 6|368x448
water-tour|--quarter 0 --no-hud --scene water --console 0:water tour --frames 880|368x448|nopin
stress-open|--quarter 1 --no-hud --scene stress-open --frames 2|448x368|nopin
stress-stack|--quarter 1 --no-hud --scene stress-stack --frames 2|448x368|nopin
stress-tiny-copies|--quarter 1 --no-hud --scene stress-tiny-copies --frames 2|448x368|nopin
stress-big-tris|--quarter 1 --no-hud --scene stress-big-tris --frames 2|448x368|nopin
stress-per-frame|--quarter 1 --no-hud --scene stress-per-frame --frames 2|448x368|nopin
stress-two-sided|--quarter 1 --no-hud --scene stress-two-sided --frames 2|448x368|nopin
stress-mix|--quarter 1 --no-hud --scene stress-mix --frames 2|448x368|nopin
stress-static-copies|--quarter 1 --no-hud --scene stress-static-copies --frames 2|448x368|nopin
stress-uniform-mid|--quarter 1 --no-hud --scene stress-uniform-mid --frames 2|448x368|nopin
stress-uniform-full|--quarter 1 --no-hud --scene stress-uniform-full --frames 2|448x368|nopin
stress-card|--quarter 1 --no-hud --scene stress-card --frames 2|448x368|nopin
stress-culled|--quarter 1 --no-hud --scene stress-culled --frames 2|448x368|nopin
stress-near|--quarter 1 --no-hud --scene stress-near --frames 2|448x368|nopin
stress-few-copies|--quarter 1 --no-hud --scene stress-few-copies --frames 2|448x368|nopin
stress-foliage-near|--quarter 1 --no-hud --scene stress-foliage-near --frames 2|448x368|nopin
stress-foliage-near-opaque|--quarter 1 --no-hud --scene stress-foliage-near-opaque --frames 2|448x368|nopin
stress-foliage-far|--quarter 1 --no-hud --scene stress-foliage-far --frames 2|448x368|nopin
stress-foliage-far-opaque|--quarter 1 --no-hud --scene stress-foliage-far-opaque --frames 2|448x368|nopin
stress-railing-near|--quarter 1 --no-hud --scene stress-railing-near --frames 2|448x368|nopin
stress-railing-near-bars|--quarter 1 --no-hud --scene stress-railing-near-bars --frames 2|448x368|nopin
stress-railing-far|--quarter 1 --no-hud --scene stress-railing-far --frames 2|448x368|nopin
stress-railing-far-bars|--quarter 1 --no-hud --scene stress-railing-far-bars --frames 2|448x368|nopin
stress-cull-setup|--quarter 1 --no-hud --scene stress-cull-setup --frames 2|448x368|nopin
stress-noisy-tiny|--quarter 1 --no-hud --scene stress-noisy-tiny --frames 2|448x368|nopin
stress-carved-near|--quarter 1 --no-hud --scene stress-carved-near --frames 2|448x368|nopin
stress-carved-far|--quarter 1 --no-hud --scene stress-carved-far --frames 2|448x368|nopin
stress-textured|--quarter 1 --no-hud --scene stress-textured --frames 2|448x368|nopin
stress-textured-far|--quarter 1 --no-hud --scene stress-textured-far --frames 2|448x368|nopin
stress-record|--quarter 1 --no-hud --scene stress-record --frames 2|448x368|nopin
stress-baked-tree|--quarter 1 --no-hud --scene stress-baked-tree --frames 2|448x368|nopin
stress-small-grain|--quarter 1 --no-hud --scene stress-small-grain --frames 2|448x368|nopin
stress-small-dither|--quarter 1 --no-hud --scene stress-small-dither --frames 2|448x368|nopin
stress-small-off|--quarter 1 --no-hud --scene stress-small-off --frames 2|448x368|nopin
stress-stack-skip|--quarter 1 --no-hud --scene stress-stack-skip --frames 2|448x368|nopin
stress-sliver-skip|--quarter 1 --no-hud --scene stress-sliver-skip --frames 2|448x368|nopin
"
# One initial draw, the default hold to the first run,
# then RENDER_SETTLE_RUNS minus one frames for the remaining runs.
scene_renders="$scene_renders
stress-settle|--quarter 1 --no-hud --scene stress-settle --frames 38|448x368|nopin
stress-carved-blend|--quarter 1 --no-hud --scene stress-carved-blend --frames 2|448x368|nopin
herd-1|--quarter 1 --no-hud --scene herd-1 --frames 60|448x368|nopin
herd-4|--quarter 1 --no-hud --scene herd-4 --frames 60|448x368|nopin
herd-8|--quarter 1 --no-hud --scene herd-8 --frames 60|448x368|nopin
"

# The scenes read their meshes from asset packs of the baked meshes in the tree.
scene_assets=main

# The pose-export fixture links this host with its app entry substituted.
if [ "${1:-}" = "--sources" ]; then
    . "$SCRIPT_DIR/../../../../tools/build/ui_sources.sh"
    printf '%s\n' $scene_sources $UI_RENDER_HOST_SOURCES
    exit 0
fi

# shellcheck source=../../../../tools/render/render_scene.sh
. "$SCRIPT_DIR/../../../../tools/render/render_scene.sh"
render_scene_run "$@"
