#!/bin/sh
#
# Regenerate host images and measured Markdown tables from the source.
# GPU and board stages share the block writer and use separate output folders.
#
#   ./launcher/tools/render/render_doc_images.sh            # rewrite images and tables
#   ./launcher/tools/render/render_doc_images.sh --check    # only report which changed
#   ./launcher/tools/render/render_doc_images.sh --audio [--check]
#   ./launcher/tools/render/render_doc_images.sh --orphans  # only report images no script names
#   ./launcher/tools/render/render_doc_images.sh --stage gpu [--smoke|--check]
#   ./launcher/tools/render/render_doc_images.sh --stage gpu --inputs  # print its input fingerprint
#   ./launcher/tools/render/render_doc_images.sh --stage board --capture PATH [--check]
#   ./launcher/tools/render/render_doc_images.sh --stage meshlets [--check]
#
# Needs host C and C++ compilers, Python with Pillow and numpy, ffmpeg for
# the comparison videos, and the initialized meshoptimizer submodule for scratch bakes.
# Runs in Git Bash on Windows and on Linux.
#
# This makes the launcher and UI toolkit images itself and then runs every
# launcher/main/apps/*/tools/doc_images.sh, which makes that app's images into
# the out tree it is given. It also runs doc_images_demo.sh for the demo scene.
# Everything is rendered into
# launcher/tools/results/doc_images/out/cpu/, laid out like docs/images/, first.
#
# --check compares each result with the committed image by decoded pixels
# (compare_images.py), never by bytes: two encoder versions write different
# files for one picture. It prints "same <image>" or "changed <image>: <how>"
# per image and "changed <doc>#<name>" per changed table, and exits 1 when
# any changed. An image in the folder that no script made is reported as
# "orphan" and also exits 1. Exit 2 means the images or tables could not be
# made or compared; the failed command is printed, with the end of each log
# that records a failure (a command's own error goes to its log).
#
# A step that fails loses only its own images: the rest are compared or
# written, "failed <command>" names each such step, "unmade <image>" each
# committed image nothing made, and the exit is 3.
#
# doc_images_demo.sh and the dynamic-resolution report write out/tables/NAME.md.
# generated_blocks.py rewrites the matching named blocks; --check compares
# them without writing.
#
# A GIF is drawn from the one palette in figures.py and a WebP by the encoder the
# pinned Pillow carries, so an animation's pixels are the same on every OS.

set -eu

TOOLS_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$TOOLS_DIR/../../.." && pwd)
cd "$ROOT"

. scripts/lib/run.sh
. launcher/tools/build/packages.sh

app_image_scripts=
for app_dir in $(app_directories launcher); do
    script="${app_dir}tools/doc_images.sh"
    [ -f "$script" ] && app_image_scripts="$app_image_scripts $script"
done

DEMO_SCENE=launcher/demo/sponza/sponza.scene.toml
DEMO_OBJECT=atrium_fitted_full
# The prototype the GPU stage circles for docs/render/offline/Impostors.md, and its octahedral grid side.
ORBIT_MATERIAL=vase
ORBIT_SIDE=16
# The skinned mesh the skeleton and skin figures draw, a cached bake, and its clip.
SKIN_BAKE=capybara.glb
SKIN_CLIP=gallop
# Three of its clips the playback figures blend: first to second to third, then back to the first.
PLAYBACK_CLIPS="walk gallop idle"
# The clips the update-rate figure measures, slowest to fastest.
RATE_CLIPS="idle walk gallop"
# The tree depth whose node boxes the cull figures draw.
CULL_LEVEL=2
# The cull chase GIFs play one path sample per frame at this rate.
CULL_GIF_FPS=8
# Where Bistro's high view looks down on its street over the ground square: the depth figure's first frame.
DEPTH_FIT_AT_MS=54300

AUDIO_ONLY=0
if [ "${1:-}" = --audio ]; then
    AUDIO_ONLY=1
    shift
fi

if [ "${1:-}" = --stage ]; then
    if [ "${2:-}" = gpu ] && [ "${3:-}" != --inputs ]; then
        shift 2
        exec sh "$TOOLS_DIR/run_doc_gpu.sh" --scene "$DEMO_SCENE" --object "$DEMO_OBJECT" \
            --orbit-material "$ORBIT_MATERIAL" --orbit-side "$ORBIT_SIDE" "$@"
    fi
    . "$ROOT/scripts/lib/python.sh"
    # --inputs needs no third-party module (doc_stages.py checks the Python version).
    if [ "${3:-}" = --inputs ]; then
        PYTHON=$(find_python) || exit 2
    else
        PYTHON=$(find_python numpy scipy) || exit 2
    fi
    exec "$PYTHON" "$TOOLS_DIR/doc_stages.py" --scene "$DEMO_SCENE" --object "$DEMO_OBJECT" "$@"
fi

IMAGES=docs/images
RESULTS=launcher/tools/results/doc_images
WORK=$RESULTS/work/cpu
OUT=$RESULTS/out/cpu

# Exit status when some steps failed and the rest were made; figures_runner.py --keep-going has the same.
SOME_FAILED=3
FAILED_STEPS=$WORK/failed-steps.txt

# A step that makes images: its failure is recorded and the script goes on.
# What a failed step wrote is dropped, since a check after the write may be
# what failed, and its work files with it, so a step that converts them fails
# too. One that exits SOME_FAILED has kept only its good images.
attempt() {
    : > "$WORK/step-started"
    attempt_code=0
    run "$@" || attempt_code=$?
    [ "$attempt_code" != 0 ] || return 0
    echo "failed $*" >> "$FAILED_STEPS"
    [ "$attempt_code" = "$SOME_FAILED" ] ||
        find "$OUT" "$WORK" -type f -newer "$WORK/step-started" ! -name '*.log' ! -path "$FAILED_STEPS" \
            -exec rm -f {} +
}

# A command run with its output sent to a log leaves its error and run's
# "failed (exit N)" line there; print only those logs.
print_failed_logs() {
    [ -d "$WORK" ] || return 0
    find "$WORK" -type f -name '*.log' -exec grep -l ': failed (exit [0-9]*):' {} + |
        while read -r log; do
            echo "--- $log" >&2
            tail -n 40 "$log" >&2
        done
}

# Any failure outside a step and before the compare loop is "could not
# render", exit 2. An `|| exit 2` per command would not do: set -e is off
# inside AND-OR lists.
comparing=0
finish() {
    code=$?
    if [ "$comparing" = 0 ] && [ "$code" != 0 ]; then
        print_failed_logs
        exit 2
    fi
}
trap finish 0

# The last thing a run does: names the failed steps, or leaves with `$1`.
finish_steps() {
    comparing=1
    [ -s "$FAILED_STEPS" ] || exit "$1"
    print_failed_logs
    cat "$FAILED_STEPS"
    exit "$SOME_FAILED"
}

# The one orphan report: --check prints it for an image no run made, --orphans
# for an image no script names.
orphan() {
    echo "orphan $1: no script makes it"
}

# Whether a script ends NAME with a loop's variable, as render-lab-stress-$key or ${ID}-view-$view;
# the variable's value may hold dashes: ends_with_variable NAME SCRIPT...
ends_with_variable() {
    prefix=$1
    shift
    while [ "${prefix%-*}" != "$prefix" ]; do
        prefix=${prefix%-*}
        if grep -qF -- "$prefix-\$" "$@"; then
            return 0
        fi
    done
    return 1
}

CHECK=0
case "${1:-}" in
    "") ;;
    --check) CHECK=1 ;;
    --orphans)
        # Cheap enough for a pull request: nothing is rendered. An image is claimed
        # when its name up to the first dot appears in the code, or its file name in
        # a comment, of the script that makes the launcher images, the scene scripts,
        # or an app's doc_images.sh; when the
        # demo script spells it ${ID}-... or ends it with a loop variable, which
        # claims any name under that prefix (${ID}-view-$view); or when a producer
        # declares it (figures_runner.py list --outputs).
        comparing=1
        status=0
        . "$ROOT/scripts/lib/python.sh"
        PYTHON=$(find_python) || exit 2
        declared=$("$PYTHON" launcher/tools/docs/figures_runner.py list --outputs) || exit 2
        image_scripts="launcher/tools/render/render_doc_images.sh $(ls launcher/tools/render/scenes/*.sh 2>/dev/null || true)
            launcher/tools/render/doc_images_demo.sh launcher/tools/render/doc_import_examples.py $app_image_scripts"
        # Any word of prose could be some image's stem, so a comment must give the file name.
        # shellcheck disable=SC2086 # a list of paths without spaces
        code=$(grep -hv '^[[:space:]]*#' $image_scripts)
        for image in $(cd "$IMAGES" && find . -type f | sed 's|^\./||' | LC_ALL=C sort); do
            case "$image" in render/gpu/*|render/meshlets/*) continue ;; esac
            if printf '%s\n' "$declared" | grep -qxF -- "$image"; then
                continue
            fi
            stem=$(basename "$image")
            stem=${stem%%.*}
            # A face example's renders are named after its file.
            case "$image" in
                ui/*)
                    example=${stem%%-*}
                    if [ -f "$TOOLS_DIR/ui_examples/$example.c" ] || [ -f "$TOOLS_DIR/ui_examples/screens/$example.c" ]; then
                        continue
                    fi ;;
            esac
            if ! printf '%s\n' "$code" | grep -qF -- "$stem" && ! grep -qF -- "${image##*/}" $image_scripts; then
                claimed=0
                # shellcheck disable=SC2086 # a list of paths without spaces
                if [ -n "$app_image_scripts" ] && ends_with_variable "$stem" $app_image_scripts; then
                    claimed=1
                fi
                for scene in launcher/demo/*/*.scene.toml; do
                    [ "$claimed" = 1 ] && break
                    id=$(basename "$scene" .scene.toml)
                    case "$stem" in
                        "$id"-*)
                            template='${ID}'${stem#"$id"}
                            if grep -qF -- "$template" "$TOOLS_DIR/doc_images_demo.sh" ||
                                ends_with_variable "$template" "$TOOLS_DIR/doc_images_demo.sh"; then
                                claimed=1
                                break
                            fi ;;
                    esac
                done
                if [ "$claimed" = 0 ]; then
                    orphan "$image"
                    status=1
                fi
            fi
        done
        exit $status
        ;;
    *) echo "usage: $0 [--check|--orphans]" >&2; exit 2 ;;
esac

# Windows has a python3 launcher stub that is not Python; ask for Pillow, numpy and matplotlib.
# shellcheck source=../../../scripts/lib/python.sh
. "$(dirname "$0")/../../../scripts/lib/python.sh"
PYTHON=$(find_python PIL numpy matplotlib) || exit 2
export PYTHON

run rm -rf "$WORK" "$OUT"
run mkdir -p "$WORK" "$OUT/overview" "$OUT/ui"

if [ "$AUDIO_ONLY" = 0 ]; then
# The cached bakes the figures draw, fetched first so a renamed output fails here, not after the renders.
skin_asset=$("$PYTHON" launcher/tools/bake/bake.py path "$SKIN_BAKE") || exit 2
# The demo object's delivered mesh bundle.
tree_stem="$(basename "$DEMO_SCENE" .scene.toml).$DEMO_OBJECT"
tree_mesh=$("$PYTHON" launcher/tools/bake/bake.py path "$tree_stem.bundle") || exit 2

# The launcher lists the release build's apps, read from the tree.
L=$WORK/launcher_home
attempt sh launcher/tools/render/scenes/launcher_home_render_host.sh -o "$L" > "$WORK/launcher_home.log"
set --
for dir in $(app_directories launcher); do
    [ -f "${dir}development_only.cmake" ] && continue
    for source in "$dir"app_*.c; do
        names=$(sed -n 's/^ *\.name = "\(.*\)",\r\{0,1\}$/\1/p' "$source")
        # The kind orders the home screen; none is an app.
        kind=$(sed -n 's/^ *\.kind = APP_KIND_\([A-Z]*\),\r\{0,1\}$/\1/p' "$source" | tr 'A-Z' 'a-z')
        old_ifs=$IFS
        IFS='
'
        for name in $names; do
            set -- "$@" --row "$name${kind:+:$kind}"
        done
        IFS=$old_ifs
    done
done
# Two frames settle the window before the scene's synthetic press.
attempt "$L/launcher_home_render" --quarter 1 --frames 2 "$@" -o "$L/release.bmp" 2> "$WORK/launcher_home_png.log"
attempt "$PYTHON" launcher/tools/docs/figures.py png "$L/release.bmp" "$OUT/overview/launcher-home.png"
# The board rocking either way.
attempt "$L/launcher_home_render" --quarter 1 --tilt-sweep "$@" --frames 250 --dt 16 \
    -o "$L/sweep.bmp" --video "$L/sweep.avi" 2> "$WORK/launcher_home_sweep.log"
attempt "$PYTHON" launcher/tools/docs/figures.py clip "$L/sweep.avi" "$OUT/overview/launcher-home.gif" --fps 15

# The boot animation draws in panel orientation; turn it to the landscape the
# other overview clips use.
B=$WORK/boot_anim
attempt sh launcher/tools/render/scenes/boot_anim_render_host.sh --build-only -o "$B" > "$WORK/boot_anim.log"
boot_ms=$(sed -n 's/^#define BOOT_ANIM_MS \([0-9]*\).*/\1/p' launcher/main/boot/boot_anim_timeline.h)
attempt "$B/boot_anim_render" 0 "$@" --frames "$(((boot_ms + 15) / 16 + 1))" --dt 16 \
    -o "$B/boot.bmp" --video "$B/boot.avi" 2> "$WORK/boot_anim_video.log"
attempt "$PYTHON" launcher/tools/docs/figures.py clip "$B/boot.avi" "$OUT/overview/boot-anim.gif" --quarter 1 --fps 15
# As a power-on runs: boot dissolves into the home screen it paints under itself
# (boot_anim_draw_frame), which then rocks. Only the loop back to boot is made
# up, a fade. Both render at 16 ms, and the clip shows every fourth frame.
attempt "$B/boot_anim_render" --quarter 1 0 "$@" --frames "$((boot_ms / 16))" --dt 16 \
    -o "$B/boot-landscape.bmp" --video "$B/boot-landscape.avi" 2> "$WORK/boot_anim_landscape.log"
attempt "$PYTHON" launcher/tools/docs/figures.py clip "$B/boot-landscape.avi" "$L/sweep.avi" \
    "$OUT/overview/boot-launcher.webp" --fps 125/8 --fade 2

# UI render tables; source embedding: docs/tools/Generated-Files.md#usage-examples.
U=$WORK/ui_examples
attempt sh launcher/tools/render/scenes/ui_examples_render_host.sh -o "$U" > "$WORK/ui_examples.log"
attempt "$PYTHON" "$TOOLS_DIR/ui_examples_doc.py" --renders "$U" --out "$OUT"

# Each app that has doc images makes them.
for script in $app_image_scripts; do
    [ -f "$script" ] || continue
    app=$(basename "$(dirname "$(dirname "$script")")")
    attempt bash "$script" "$OUT" "$WORK/$app"
done

attempt bash "$TOOLS_DIR/doc_images_demo.sh" "$OUT" "$WORK/demo" "$DEMO_SCENE" "$DEMO_OBJECT"

# The math, kinematics and physics references' figures, from the libraries' own functions.
# shellcheck source=../build/find_cc.sh
. launcher/tools/build/find_cc.sh
cc=$(find_cc) || exit 2
attempt "$PYTHON" launcher/tools/input/contact_figures.py --cc "$cc" --button "$OUT/input/button-timeline.png" \
    > "$WORK/button_timeline.log"
attempt "$PYTHON" launcher/tools/input/shake_figures.py --cc "$cc" --out "$OUT/input/shake-level.png" \
    > "$WORK/shake_figures.log"
attempt "$PYTHON" launcher/tools/input/gravity_figures.py --cc "$cc" --out "$OUT/input" \
    > "$WORK/gravity_figures.log"
# --orphans scans this runner: gravity-trust.png, gravity-bias.gif, gravity-reader.gif, gravity-motion.gif
attempt "$PYTHON" launcher/tools/input/motion_axes_figures.py --cc "$cc" --out "$OUT/input" \
    > "$WORK/motion_axes_figures.log"
# --orphans scans this runner: motion-axes.png, motion-rotation.gif
attempt "$PYTHON" launcher/tools/input/motion_calibration_figures.py --cc "$cc" --out "$OUT/input" \
    > "$WORK/motion_calibration_figures.log"
# --orphans scans this runner: motion-calibration-round.gif, motion-calibration-fit.png
# The producers that declare their images (launcher/tools/docs/producer.py) and need only this machine and the
# bake cache, in parallel. A run whose inputs match its record is skipped and leaves the committed images in
# $OUT; deleting launcher/tools/results/doc_images/fingerprints.json runs them all.
figures_start=$(date +%s)
attempt "$PYTHON" launcher/tools/docs/figures_runner.py build --keep-going --needs host,bakes --changed --into "$OUT" \
    > "$WORK/figures.log"
# The job log shows what the record saved: the producers skipped and the time the runner took.
grep '^unchanged ' "$WORK/figures.log" >&2 || true
echo "figures_runner.py took $(($(date +%s) - figures_start)) s" >&2
attempt "$PYTHON" launcher/tools/physics/spring_figures.py --cc "$cc" --out "$OUT/physics" > "$WORK/spring_figures.log"
# --orphans scans this runner: spring-line-wave.gif, spring-line-spacetime.png
attempt "$PYTHON" launcher/tools/kinematics/orbit_figures.py --cc "$cc" --out "$OUT/kinematics" > "$WORK/orbit_figures.log"
# --orphans scans this runner: orbit-fling.gif, orbit-fling-decay.png, orbit-reset-spring.png, orbit-fit-distance.png

fi

if [ -f docs/audio/data/mic_eq_probe_capture.txt ]; then
    attempt "$PYTHON" launcher/tools/audio/mic/mic_eq_probe_figures.py --out "$OUT/audio" > "$WORK/mic_eq_probe_figures.log"
fi
# --orphans scans this runner: mic-eq-probe-adc.png, mic-eq-probe-adc-dark.png,
# mic-eq-probe-dac.png, mic-eq-probe-dac-dark.png, mic-eq-probe-hpf.png, mic-eq-probe-hpf-dark.png
if [ -f docs/audio/data/mic_eq_slots_capture.txt ]; then
    attempt "$PYTHON" launcher/tools/audio/mic/mic_eq_probe_figures.py --capture docs/audio/data/mic_eq_slots_capture.txt \
        --out "$OUT/audio" > "$WORK/mic_eq_slots_figures.log"
fi
# --orphans scans this runner: mic-eq-slots-adc.png, mic-eq-slots-adc-dark.png, mic-eq-slots-dac.png,
# mic-eq-slots-dac-dark.png, mic-eq-scale-adc.png, mic-eq-scale-adc-dark.png, mic-eq-scale-dac.png,
# mic-eq-scale-dac-dark.png
if [ -f docs/audio/data/audio_mic_dsp_capture.txt ]; then
    attempt "$PYTHON" launcher/tools/audio/audio_mic_dsp_figures.py --out "$OUT/audio" > "$WORK/audio_mic_dsp_figures.log"
fi
# --orphans scans this runner: mic-dsp-level.png, mic-dsp-level-dark.png, mic-dsp-noise.png,
# mic-dsp-noise-dark.png, mic-dsp-hpf.png, mic-dsp-hpf-dark.png
attempt "$PYTHON" launcher/tools/audio/audio_drc_figures.py --out "$OUT/audio" > "$WORK/audio_drc_figures.log"
attempt "$PYTHON" launcher/tools/audio/audio_path_figures.py --out "$OUT/audio" > "$WORK/audio_path_figures.log"
attempt "$PYTHON" launcher/tools/audio/audio_buzz_doc.py --out "$OUT/audio" > "$WORK/audio_buzz_doc.log"
attempt "$PYTHON" launcher/tools/audio/sound_mix_figures.py --out "$OUT/audio" > "$WORK/sound_mix_figures.log"
attempt "$PYTHON" launcher/tools/audio/sound_onset_figures.py --out "$OUT/audio" > "$WORK/sound_onset_figures.log"
# --orphans scans this runner: drc-level.png, drc-thd.png, drc-level-dark.png, drc-thd-dark.png,
# audio-frequency.png, audio-volume.png, audio-frequency-dark.png, audio-volume-dark.png,
# sound-onset.png, sound-onset-dark.png,
# sound_mix_capture_v8.png, sound_mix_capture_v32.png, sound_mix_capture_v8-dark.png, sound_mix_capture_v32-dark.png,
# sound_mix_capture_long.png, sound_mix_capture_long-dark.png,
# buzz-shake.png, buzz-score.png, buzz-shake-dark.png, buzz-score-dark.png

if [ "$AUDIO_ONLY" = 0 ]; then

attempt "$PYTHON" launcher/tools/power/power_budget_doc.py --figures "$OUT/power" > "$WORK/power_budget_doc.log"
# --orphans scans this runner: power_budget_states.png, power_budget_states-dark.png

# The skeleton and skin figures: the demo rig over one clip, and a limb through the skinning kernel.
run mkdir -p "$OUT/render" "$OUT/tables"
attempt "$PYTHON" launcher/tools/r3d/skin/skin_sheet.py "$skin_asset" "$OUT/render" "$OUT/tables" \
    --sheet "$SKIN_CLIP" > "$WORK/skin_sheet.log"
attempt "$PYTHON" launcher/tools/r3d/skin/skin_figures.py --cc "$cc" --out "$OUT/render/skin-limb.png" \
    > "$WORK/skin_figures.log"
# --orphans scans this runner: skin-skeleton.gif, skin-weights.gif, skin-influences.png, skin-limb.png

# The scene playback figures: those clips through the animation layer's playheads and blends.
run mkdir -p "$OUT/anim"
# shellcheck disable=SC2086 # PLAYBACK_CLIPS is three words
attempt "$PYTHON" launcher/tools/anim/playback/playback_figures.py "$skin_asset" $PLAYBACK_CLIPS --cc "$cc" \
    --out "$OUT/anim" > "$WORK/playback_figures.log"
# --orphans scans this runner: anim-playhead.png, anim-blend.png, anim-nlerp.png, anim-blend.gif
# shellcheck disable=SC2086 # RATE_CLIPS is three words
attempt "$PYTHON" launcher/tools/anim/playback/rate_figures.py "$skin_asset" $RATE_CLIPS --out "$OUT/anim/anim-rate-lag.png" > "$WORK/rate_figures.log"
# --orphans scans this runner: anim-rate-lag.png

# The bake method's figures: local occlusion and bounced light on a floor beside a wall, and the scores.
R3D_PYTHON=$(run find_r3d_python "$PWD")
attempt "$R3D_PYTHON" launcher/tools/r3d/bake_figures/bake_figures.py --out "$OUT/render" > "$WORK/bake_figures.log" 2>&1
# --orphans scans this runner: bake-ao-rays.png, bake-ao-falloff.png, bake-directions.png, bake-bounce-rays.png, bake-bounce-sweep.png, bake-scores.png
# The import's seam policies: a pillar on a floor through the importer's contact graph and simplify pass.
attempt "$R3D_PYTHON" launcher/tools/r3d/bake_figures/contact_figures.py --out "$OUT/render" > "$WORK/contact_figures.log" 2>&1
# --orphans scans this runner: import-mesh-contact.png
# A point and a spot light baked into a floor, a box and a pillar, drawn by the host renderer.
attempt "$R3D_PYTHON" launcher/tools/r3d/bake_figures/light_figures.py --out "$OUT/render" > "$WORK/light_figures.log" 2>&1
# --orphans scans this runner: light-point-spot.png

# The baked mesh's figures: the demo scene's delivered mesh, its clusters and tree, and the clusterizer's build.
attempt "$R3D_PYTHON" launcher/tools/r3d/bake_figures/mesh_figures.py --mesh "$tree_mesh" --rest "$tree_stem" --out "$OUT/render" \
    > "$WORK/mesh_figures.log" 2>&1
# --orphans scans this runner: baked-mesh-tree.gif, baked-mesh-ranges.png, meshlet-build.gif

# Dynamic resolution's tables and chart, from the board capture and the
# reference scores kept beside its page.
run mkdir -p "$OUT/render" "$OUT/tables"
set --
for csv in docs/render/data/dynamic-resolution-quality-*.csv; do
    [ -f "$csv" ] || continue
    camera=${csv##*/dynamic-resolution-quality-}
    camera=${camera%.csv}
    set -- "$@" --quality "$camera=$csv"
done
[ -f docs/render/data/upscale-filter-quality.csv ] && set -- "$@" --upscale docs/render/data/upscale-filter-quality.csv
attempt "$PYTHON" launcher/tools/r3d/dynres_report.py docs/render/data/dynamic-resolution-board.log \
    "$@" --tables "$OUT/tables" --chart "$OUT/render/dynamic-resolution-flight.png" --figures "$OUT/render" > "$WORK/dynres.log"
# --orphans scans this runner: dynamic-resolution-stages.png, dynamic-resolution-stages-dark.png, dynamic-resolution-one-core.png, dynamic-resolution-one-core-dark.png, dynamic-resolution-sizes.png, dynamic-resolution-sizes-dark.png, dynamic-resolution-flight-sizes.png, dynamic-resolution-flight-sizes-dark.png
# Surface upscaling's sheet and edge crops, from the frame the upscale
# quality script keeps beside the page (<scene>-<size>-<frame>-*.png).
UPSCALE_CROPS=3
for reference in docs/render/data/upscale-frames/*-reference.png; do
    [ -f "$reference" ] || continue
    stem=${reference%-reference.png}
    frame=${stem##*-}
    size=${stem%-*}
    size=${size##*-}
    attempt "$PYTHON" launcher/tools/render/render_compare.py --out "$OUT/render/upscale-surface.png"         --reference-stills "frame $frame" "$reference" "$stem-nearest.png" "$stem-surface.png"         --label-a "nearest $size" --label-b "surface $size" --crops "$UPSCALE_CROPS" > "$WORK/upscale_surface.log"
done
# Every mesh scene's frame at each ladder step, and the predictor flown over it.
attempt "$PYTHON" launcher/tools/r3d/dynres_replay.py docs/render/data/dynamic-resolution-steps-board.log --cc "$cc" \
    --lead bistro --tables "$OUT/tables" --figures "$OUT/render" > "$WORK/dynres_replay.log"

# Frame generation: every mesh scene's warped frames scored on the host.
attempt sh launcher/tools/r3d/framegen/framegen_docs.sh --out "$OUT/render" "$OUT/tables" > "$WORK/framegen.log" 2>&1
# --orphans scans this runner: framegen-bistro-holes.png, framegen-bistro-path.png, framegen-bistro-path-dark.png, framegen-bistro.gif, framegen-sponza-holes.png, framegen-bistro-sheet.png, framegen-bistro-sheet.crops.png, framegen-bistro-cracks.png

# The frame stages as shipped, what is inside the lapped stages, and what
# each debug view adds, from the pipeline captures beside the page.
attempt "$PYTHON" launcher/tools/render/frame_stages.py --present docs/render/data/pipeline-present-board.log \
    --laps docs/render/data/pipeline-laps-board.log \
    --views 'docs/render/data/pipeline-view-{view}-board.log' --tables "$OUT/tables" \
    --chart "$OUT/render/pipeline-frame-stages.png" > "$WORK/frame_stages.log"

# What the cull keeps along each scene's camera path, from the cull view, and
# what a cluster and a triangle cost, from the board capture beside the page.
for cull in "launcher/demo/bistro/bistro.scene.toml street_fitted_full cull-bistro Bistro --overdraw overdraw-bistro" \
    "$DEMO_SCENE atrium_fitted_full cull-sponza Sponza"; do
    # shellcheck disable=SC2086 # scene, object, stem, label and optional flags
    set -- $cull
    scene=$1 object=$2 stem=$3 label=$4
    shift 4
    attempt "$PYTHON" launcher/tools/render/cull_figures.py --scene "$scene" --object "$object" --camera camera --stem "$stem" \
        --label "$label" --level "$CULL_LEVEL" --out "$OUT/render" --tables "$OUT/tables" --work "$WORK/cull" \
        "$@" > "$WORK/$stem.log"
    attempt "$PYTHON" launcher/tools/docs/figures.py clip "$WORK/cull/$stem-chase.avi" \
        "$OUT/render/$stem-chase.gif" --rate "$CULL_GIF_FPS" --fps "$CULL_GIF_FPS"
done
# --orphans scans this runner: cull-bistro-sheet.png, cull-bistro-counts.png, cull-bistro-chase.gif,
# overdraw-bistro-sheet.png, cull-sponza-sheet.png, cull-sponza-counts.png, cull-sponza-chase.gif
attempt "$PYTHON" launcher/tools/render/cull_cost.py docs/render/data/cull-cost-board.log --tables "$OUT/tables" \
    --chart "$OUT/render/cull-cost.png" > "$WORK/cull_cost.log"

# What the LOD settings decide, drawn from the default values.
attempt "$PYTHON" launcher/tools/render/settings/lod_figure.py "$OUT/render/lod-settings.png"

# The same frames with depth scaled by near_z and by the per-frame fit, cut
# where the fit stops the most surfaces fighting.
attempt "$PYTHON" launcher/tools/render/depth_figures.py --scene launcher/demo/bistro/bistro.scene.toml \
    --object street_fitted_full --object ground --camera camera --at-ms "$DEPTH_FIT_AT_MS" \
    --out "$OUT/render/depth-fit-bistro.png" --work "$WORK/depth" > "$WORK/depth.log"
# --orphans scans this runner: depth-fit-bistro-diff.png, depth-fit-bistro-diff.crops.png, depth-fit-bistro.gif

# The same locked bakes drawn with the view's curves off and on, cut where they add the most.
attempt "$PYTHON" launcher/tools/render/curves_figures.py --scene launcher/demo/bistro/bistro.scene.toml \
    --object street_fitted_full --object ground --camera camera \
    --out "$OUT/render/import-curves.png" --work "$WORK/curves" > "$WORK/curves.log"

# Each fitted scene's held-out error by source object part, from the rows
# objects_report.py --held-out --docs keeps beside the page.
for data in docs/render/data/*-object-error.csv; do
    [ -f "$data" ] || continue
    stem=$(basename "$data" .csv)
    attempt "$PYTHON" launcher/tools/r3d/objects/object_error.py "${data%.csv}" --figure "$OUT/render/$stem.png" \
        --table "$OUT/tables/$stem.md" > "$WORK/$stem.log"
done
# --orphans scans this runner: bistro-street-fitted-full-object-error.png, sponza-atrium-fitted-full-object-error.png

# Each fitted scene's card candidates against its triangle ceiling, from the rows
# cards_report.py --docs keeps beside the page.
for data in docs/render/offline/data/*-cards.csv; do
    [ -f "$data" ] || continue
    stem=$(basename "$data" .csv)
    attempt "$PYTHON" launcher/tools/r3d/cards/cards_report.py "$data" \
        --table "$OUT/tables/$stem.md" > "$WORK/$stem.log"
done

# Impostors: the parallax bound, each fitted scene's switch rows from
# octahedral/compare.py kept beside the page, and the far rung along Bistro's path.
attempt "$PYTHON" launcher/tools/render/impostor_figures.py bound "$OUT/render/impostor-bound.png"
attempt "$PYTHON" launcher/tools/render/impostor_figures.py switch docs/render/offline/data/*-switch.csv \
    --chart "$OUT/render/impostor-switch.png" --tables "$OUT/tables" > "$WORK/impostor-switch.log"
attempt "$PYTHON" launcher/tools/render/impostor_figures.py path --scene launcher/demo/bistro/bistro.scene.toml \
    --object street_fitted_full --camera camera --stem impostor-path-bistro --label Bistro --out "$OUT/render" \
    --tables "$OUT/tables" --work "$WORK/impostor-path" > "$WORK/impostor-path.log"
# --orphans scans this runner: impostor-bound-dark.png, impostor-switch-dark.png, impostor-path-bistro-dark.png,
# impostor-path-bistro-sheet.png

# Each picture's frame cost in each framebuffer layout, from the scene and
# boot animation captures beside the render pages.
attempt "$PYTHON" launcher/tools/render/layout_costs.py --mesh docs/render/data/layout-mesh-board.log \
    --boot docs/render/data/layout-boot-board.log --tables "$OUT/tables" \
    --chart "$OUT/render/gfx-layout-costs.png" > "$WORK/layout_costs.log"
fi

table_status=0
if [ "$AUDIO_ONLY" = 0 ]; then
if [ "$CHECK" = 1 ]; then
    "$PYTHON" "$TOOLS_DIR/generated_blocks.py" --tables "$OUT/tables" --check || table_status=$?
    [ "$table_status" -le 1 ] || exit 2
else
    "$PYTHON" "$TOOLS_DIR/generated_blocks.py" --tables "$OUT/tables"
fi

fi

if [ "$CHECK" = 0 ]; then
    for dir in "$OUT"/*; do
        [ "$(basename "$dir")" = tables ] && continue
        run cp -R "$dir" "$IMAGES"/
    done
    echo "wrote $(find "$OUT" -type f ! -path "*/tables/*" | wc -l | tr -d ' ') images to $IMAGES"
    finish_steps 0
fi

comparing=1
status=$table_status
made_list=$(cd "$OUT" && find . -type f ! -path "./tables/*" | sed 's|^\./||' | LC_ALL=C sort)
kept_list=$(cd "$IMAGES" && find . -type f | sed 's|^\./||' | LC_ALL=C sort)
for name in $made_list; do
    if [ ! -f "$IMAGES/$name" ]; then
        echo "changed $name: new image"
        status=1
        continue
    fi
    rc=0
    result=$("$PYTHON" "$TOOLS_DIR/compare_images.py" "$IMAGES/$name" "$OUT/$name") || rc=$?
    case $rc in
        0) echo "same $name" ;;
        1) echo "changed $name: ${result#different: }"; status=1 ;;
        *) echo "unreadable $name: $result" >&2; exit 2 ;;
    esac
done
for name in $kept_list; do
    if [ "$AUDIO_ONLY" = 1 ]; then
        case "$name" in audio/*) ;; *) continue ;; esac
    fi
    case "$name" in render/gpu/*|render/meshlets/*) continue ;; esac
    if [ ! -f "$OUT/$name" ]; then
        # With a failed step, no telling its images from an orphan.
        if [ -s "$FAILED_STEPS" ]; then
            echo "unmade $name"
        else
            orphan "$name"
            status=1
        fi
    fi
done
finish_steps $status
