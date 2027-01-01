#!/usr/bin/env bash
# Exercise the development viewer once under board-job's held board.
set -euo pipefail

packs=$1
test "$2" = "--out"
out=$(dirname "$3")
mkdir -p "$out"
exec > >(tee "$3") 2>&1

if [[ ${4:-} != --already-flashed ]]; then
    autana flash dev --quiet
fi
autana r3d live open capybara
autana r3d live upload "$packs/box.apak" box --camera camera
autana screenshot --framebuffer -o "$out/01-box.png"
autana r3d live transform left -0.9 -1.4 1.5 0 0 0 1 0.6 0.6 0.6
autana screenshot --framebuffer -o "$out/02-moved.png"
if cmp -s "$out/01-box.png" "$out/02-moved.png"; then
    echo "Expected the move to change the picture"
    exit 1
fi
if output=$(autana r3d live upload "$packs/box.apak" box --camera absent 2>&1); then
    echo "Expected the absent camera to be refused"
    exit 1
fi
printf '%s\n' "$output"
grep -q 'NO_CAMERA' <<< "$output"
autana screenshot --framebuffer -o "$out/02-refused.png"
cmp "$out/02-moved.png" "$out/02-refused.png"
autana r3d live upload "$packs/hinged.apak" hinged
autana screenshot --framebuffer -o "$out/03-hinged.png"
if [[ ${5:-} == --short ]]; then
    exit 0
fi
autana r3d live view 0.3 0 -7 0 0 0 1 0.38 0.1
autana r3d live upload "$packs/added.apak" added --camera camera
autana screenshot --framebuffer -o "$out/03-added.png"
autana r3d live upload "$packs/removed.apak" removed
autana screenshot --framebuffer -o "$out/04-removed.png"
autana r3d live camera camera
autana r3d live status
