#!/bin/sh
# Git supplies every ref update on stdin; check_bakes_push.py checks the bake lock
# of each pushed commit whose range changes launcher/tools/ or a *.scene.toml.
set -eu
GATE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=../lib/python.sh
. "$GATE_DIR/../lib/python.sh"
PYTHON=$(find_python) || exit 1
exec "$PYTHON" "$GATE_DIR/check_bakes_push.py"
