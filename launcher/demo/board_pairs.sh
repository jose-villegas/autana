#!/usr/bin/env bash
# The capture board_pairs.py reads: OUT/PAIR-board.log, two runs of either arm, alternating, on one board.
#
#   launcher/demo/board_pairs.sh light-dither OUT
#   launcher/demo/board_pairs.sh flattening OUT PACKS
#
# light-dither flies both textured scenes from one image, the light dither on and off. flattening flashes Bistro's
# street without geometry.pictures, bodies and walls and with them, from PACKS as flattening_figures.py --packs writes
# it, and turns settle off, so no frame of a held view spends time refining. Run it under one lock:
# autana lock run -- launcher/demo/board_pairs.sh ...
set -euo pipefail
[ $# -ge 2 ] || { sed -n '2,10s/^# \{0,1\}//p' "$0"; exit 2; }
pair=$1 out=$2 packs=${3:-}
capture="$out/$pair-board.log"
case $pair in
    light-dither) arms="on off" views=textures/184x224 ;;
    flattening) arms="without with" views=bistro/textures/184x224 ;;
    *) echo "board_pairs.sh: no pair $pair" >&2; exit 2 ;;
esac
mkdir -p "$out"
: > "$capture"
flash=--flash
for arm in $arms $arms; do
    case $arm in
        on) settings="--set render.texture_light_dither=1" ;;
        off) settings="--set render.texture_light_dither=0" ;;
        *)
            settings="--set render.settle_frame_us=0" flash=--flash
            export AUTANA_STAND_IN_PACKS="$packs/$arm"
            ;;
    esac
    # shellcheck disable=SC2086
    autana suite run_render_lab_dynres_steps_suite $flash ${flash:+--perf-scope} --test "$views" $settings \
        --out "$out/run.log"
    flash=""
    { echo "arm: $arm"; grep -hE '^- (Board|Build):' "$out/run.md"; grep -a 'dynres_steps:' "$out/run.log" | tr -d '\r'; } >> "$capture"
done
rm -f "$out/run.log" "$out/run.md"
