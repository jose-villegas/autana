#!/bin/sh
#
# The input lab's images for docs/images/, made by
# launcher/tools/render/render_doc_images.sh.
#
#   doc_images.sh <out-tree> <work-dir>
#
# <out-tree> gets input/: host-rendered pages, a scripted touch trace,
# and the shake reader's trace and animation over the mixed-direction capture.
#
# Run from the repository root with $PYTHON set to a Python that has Pillow,
# numpy and matplotlib. Renderer output goes to logs under <work-dir>.

set -eu

. scripts/lib/run.sh
. launcher/tools/build/find_cc.sh

OUT=$1/input
W=$2
APP=launcher/main/apps/input_lab
run mkdir -p "$W" "$OUT"

run sh "$APP/tools/input_lab_render_host.sh" -o "$W" > "$W/scenes.log"
# The page is pinned to the shell's default quarter; turn it by that many quarters to read upright.
DISPLAY_H=launcher/main/display/display.h
quarter_name=$(sed -n 's/^#define DISPLAY_DEFAULT_QUARTER *\([A-Z_]*\).*/\1/p' "$DISPLAY_H")
quarter=$(sed -n "s/^#define $quarter_name *\([0-9]*\).*/\1/p" "$DISPLAY_H")
for page in motion:motion-page motion-results:motion-results; do
    run "$PYTHON" launcher/tools/docs/figures.py png "$W/${page%%:*}.bmp" "$OUT/${page#*:}.png" --quarter "$quarter"
done

tap=$("$PYTHON" -c 'import sys; sys.path.insert(0, "launcher/tools"); from build.c_header import read_define; print(",".join(map(str, read_define(sys.argv[1], "INPUT_LAB_RENDER_TAP_POINT"))))' \
    "$APP/tools/input_lab_render_tap.h")
cc=$(find_cc) || exit 2
run "$PYTHON" launcher/tools/input/contact_figures.py --cc "$cc" --random-tap "$W/random-tap.bmp" --tap "$tap" \
    --touch "$OUT/touch-trace.png"

samples=$W/shake-mixed.txt
run "$PYTHON" "$APP/tools/shake_fit.py" "$APP/tools/data/shake-mixed.log.gz" --samples "$samples"
run "$PYTHON" launcher/tools/input/shake_figures.py --cc "$cc" --samples "$samples" \
    --trace "$OUT/shake-trace.png" --animation "$OUT/shake-motion.webp" --step "WALK:Walking" --step "GENTLE:Gentle shaking" --step "HARD:Hard shaking" \
    > "$W/shake_figures.log"
