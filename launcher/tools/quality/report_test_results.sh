#!/bin/sh
#
# One-click device self-test report: build+flash the diagnostics image,
# capture the boot-time run of every suite, write a markdown results report.
#
# Usage:
#   tools/quality/report_test_results.sh [--no-restore] [OUT.md]
#
#   --board SERIAL
#                the board's USB serial number. Omitted: the only board
#                plugged in.
#   OUT.md       markdown report path, ending in .md. Default:
#                tools/results/test_results_<timestamp>.md
#   --no-restore leave the device on the diagnostics image afterwards.
#
# CAPTURE_TIMEOUT sets an optional cap in seconds for the self-test capture.
#
# Everything this does beyond the declarations below (which image, deleting
# a build directory's sdkconfig that disagrees, asserting the flags took,
# capturing, validating, restoring release) is tools/device/device_report.sh.

set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

report_name=test_results
report_dir="$SCRIPT_DIR/../results"
report_timeout="${CAPTURE_TIMEOUT:-}"
report_suite=""

# Exit 1 here means the capture contains a failing test, which is what this
# report exists to show. The reporter refuses an empty capture with a
# different code, and that one is fatal.
report_failures_ok=1

report_generate() {
    "$PYTHON" "$SCRIPT_DIR/report_test_results.py" "$1" "$2"
}

# shellcheck source=./device_report.sh
. "$SCRIPT_DIR/../device/device_report.sh"
device_report_run "$@"
