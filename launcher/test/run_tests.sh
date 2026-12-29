#!/bin/sh
#
# Build and run the portable test suites on this machine.
#
#   ./test/run_tests.sh
#   CC=clang ./test/run_tests.sh
#   ./test/run_tests.sh --verbose
#   ./test/run_tests.sh --build-only     # compile, link and the stack gate; run nothing
#   ./test/run_tests.sh --jobs 4         # parallel compiles (default: half the CPUs, at most 8)
#   ./test/run_tests.sh --sanitize       # with UBSan, and ASan on Linux
#   ./test/run_tests.sh --build-dir DIR  # build here, not in test/build
#
# This is the fast loop: it compiles for THIS machine, not the ESP32, and runs
# in well under a second. Red-green-refactor is only practical with instant
# feedback, and a build-and-flash cycle is about ninety seconds.
#
# It runs only the PORTABLE suites. The hardware ones need real framebuffer
# memory, DMA and I2C, so they live in the firmware and run at boot on the
# device; see main/selftest/selftest.c. The suite sources are shared, so what passes
# here is the same set of assertions the board makes.
#
# Default output is the verdict and test count. A passing run can emit
# thousands of characters; the full stream is in the printed log path.
#
# POSIX sh on purpose: works under Git Bash or MSYS on Windows, and natively
# on Linux.

set -eu

VERBOSE=0
SANITIZE=0
BUILD_DIR=""
BUILD_ONLY=0
JOBS=""
while [ $# -gt 0 ]; do
    case "$1" in
        --verbose) VERBOSE=1 ;;
        --sanitize) SANITIZE=1 ;;
        --build-dir)
            [ $# -ge 2 ] || { echo "--build-dir needs a folder" >&2; exit 2; }
            BUILD_DIR=$2
            shift
            ;;
        --build-only) BUILD_ONLY=1 ;;
        --jobs)
            [ $# -ge 2 ] || { echo "--jobs needs a number" >&2; exit 2; }
            JOBS=$2
            shift
            ;;
        --print-sources|--print-flags) break ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done
export VERBOSE

# shellcheck disable=SC1007
TEST_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# shellcheck disable=SC1007
MAIN_DIR=$(CDPATH= cd -- "$TEST_DIR/../main" && pwd)
# shellcheck disable=SC1007
LAUNCHER_DIR=$(CDPATH= cd -- "$TEST_DIR/.." && pwd)
# A build dir holds one host_tests binary and its logs, so runs in one dir
# take turns (build_lock.py, below); --build-dir lets two runs (two terminals,
# a sweep script beside a manual run) go at once.
BUILD_DIR="${BUILD_DIR:-$TEST_DIR/build}"

# --- find a compiler -------------------------------------------------------
# Sourced rather than defined here, so that report_reactions.sh (main/apps/
# sand/tools/) can find a compiler the same way without a hand-copied twin;
# see tools/build/find_cc.sh's own top comment.
# shellcheck source=../tools/build/find_cc.sh
. "$TEST_DIR/../tools/build/find_cc.sh"

if ! CC_BIN=$(find_cc); then
    echo "No C compiler found." >&2
    echo "  Windows: winget install BrechtSanders.WinLibs.POSIX.UCRT" >&2
    echo "  Debian:  sudo apt install build-essential" >&2
    exit 1
fi

# Warnings are errors: a host build catches mistakes the target build misses,
# and strictness costs nothing in tests.
# 64-bit pointers and 8-byte alignment make every command bigger on the host.
POSIX_CFLAGS="-D_POSIX_C_SOURCE=200809L"
BASE_CFLAGS="-std=c11 $POSIX_CFLAGS -Wall -Wextra -Werror -Werror=vla -ffp-contract=off -Wno-unused-parameter -g -O1"
CFLAGS="$BASE_CFLAGS"
# shellcheck source=../tools/build/host_make.sh
. "$TEST_DIR/../tools/build/host_make.sh"
if [ "$SANITIZE" = 1 ]; then
    # Instrumentation widens the ranges that format-truncation reasons about.
    SANITIZER_FLAGS=$(host_sanitizer_flags "$CC_BIN") || exit 1
    CFLAGS="$CFLAGS $SANITIZER_FLAGS -Wno-format-truncation"
fi
# A compiler that lists -fcallgraph-info (gcc) writes each object's call graph
# (.ci) beside it, so a host-built function's callers come from the compiler.
CALL_GRAPHS=0
if "$CC_BIN" --help=common 2>/dev/null | grep -q -- '-fcallgraph-info'; then
    CALL_GRAPHS=1
    CFLAGS="$CFLAGS -fcallgraph-info"
fi

# --- the device's heap, on this machine ------------------------------------
# Sourced the same way find_cc.sh is, one block above. The cap is a profile
# field rather than a literal here for the reason device_profile.sh's own
# header gives: it is a per-chip number, and a second board may join the
# test family. Selection is $DEVICE_PROFILE, default esp32s3.
# shellcheck source=../tools/device/device_profile.sh
. "$TEST_DIR/../tools/device/device_profile.sh"
device_profile_load "" "$TEST_DIR/../tools/device/device_profiles" || exit 1
HOST_HEAP_ARENA_BYTES=$(device_profile_require DP_FREE_HEAP_BYTES) || exit 1
HOST_HEAP_ARENA_PSRAM_BYTES=$(device_profile_require DP_PSRAM_BYTES) || exit 1
HOST_HEAP_ARENA_ALWAYSINTERNAL_BYTES=$(device_profile_require DP_SPIRAM_ALWAYSINTERNAL_BYTES) || exit 1
# One list for the test binary and --print-flags, so the complexity gate parses
# heap_arena.c with every define the real compile has.
HEAP_ARENA_DEFINES="-DHOST_HEAP_ARENA -DHOST_HEAP_ARENA_BYTES=$HOST_HEAP_ARENA_BYTES -DHOST_HEAP_ARENA_PSRAM_BYTES=$HOST_HEAP_ARENA_PSRAM_BYTES -DHOST_HEAP_ARENA_ALWAYSINTERNAL_BYTES=$HOST_HEAP_ARENA_ALWAYSINTERNAL_BYTES"

SOURCES="
$TEST_DIR/host_main.c
$TEST_DIR/clock_fake.c
$TEST_DIR/stubs/clock_sync_stub.c
$TEST_DIR/input_fake.c
$TEST_DIR/suites.c
$TEST_DIR/timing.c
$LAUNCHER_DIR/packages/testkit/harness/bench.c
$LAUNCHER_DIR/packages/testkit/harness/cleanup.c
$LAUNCHER_DIR/packages/testkit/harness/registry.c
$TEST_DIR/frame_profile.c
$TEST_DIR/ui_probe.c
$TEST_DIR/heap_arena.c
$TEST_DIR/pack_reads.c
$TEST_DIR/job_calls.c
$TEST_DIR/test_asset_dir.c
$TEST_DIR/test_fence.c
$MAIN_DIR/sound/sound_mixer.c
$MAIN_DIR/power/axp2101/axp2101_decode.c
$MAIN_DIR/clock/clock_decode.c
$MAIN_DIR/clock/console/console_time.c
$MAIN_DIR/clock/pcf85063/pcf85063_decode.c
$MAIN_DIR/clock/pcf85063/pcf85063.c
$MAIN_DIR/power/power_names.c
$MAIN_DIR/power/power_cache.c
$MAIN_DIR/power/power_log.c
$MAIN_DIR/audio/audio_tone.c
$MAIN_DIR/audio/audio_frequency.c
$MAIN_DIR/audio/audio_loopback_detector.c
$MAIN_DIR/console/console_words.c
$MAIN_DIR/app/app_registry.c
$MAIN_DIR/shell/shell_system.c
$MAIN_DIR/shell/shell_home_edge.c
$MAIN_DIR/shell/shell_frame.c
$MAIN_DIR/input/touch/touch_fsm.c
$MAIN_DIR/input/touch/touch_report.c
$MAIN_DIR/input/motion/imu_rest.c
$MAIN_DIR/input/motion/imu_calib.c
$MAIN_DIR/input/touch/touch_calib.c
$MAIN_DIR/input/touch/touch_inject_fsm.c
$MAIN_DIR/input/touch/gesture.c
$MAIN_DIR/input/motion/imu_queue.c
$MAIN_DIR/input/motion/motion_reader.c
$MAIN_DIR/input/motion/gravity.c
$MAIN_DIR/input/motion/shake.c
$MAIN_DIR/input/buttons/button_fsm.c
$MAIN_DIR/display/display.c
$MAIN_DIR/boot/boot_anim.c
$MAIN_DIR/boot/boot_anim_motion.c
$MAIN_DIR/boot/boot_anim_photo.c
$MAIN_DIR/selftest/post_layout.c
$MAIN_DIR/shell/asset_system.c
$MAIN_DIR/shell/pending_system.c
$MAIN_DIR/shell/render_system.c
$MAIN_DIR/core/memory.c
$MAIN_DIR/services/settings_policy.c
$MAIN_DIR/sound/sound.c
$MAIN_DIR/audio/audio_adpcm.c
$MAIN_DIR/asset/asset_directory.c
$MAIN_DIR/input/mapping/orbit_motion_touch.c
$MAIN_DIR/console/console_verbs.c
$MAIN_DIR/console/verbs/console_tune.c
$MAIN_DIR/sound/console/console_tone.c
$MAIN_DIR/sound/console/console_melody.c
$MAIN_DIR/console/console_frame_request.c
$MAIN_DIR/sound/console/console_sound_views.c
$MAIN_DIR/display/panel_clock.c
$MAIN_DIR/shell/ui/ui_launcher.c
$MAIN_DIR/shell/ui/ui_launcher_draw.c
$MAIN_DIR/shell/ui/ui_ridge.c
$MAIN_DIR/../tools/gen/draw_palette_gen.c
$MAIN_DIR/../tools/anim/camera_poses.c
$MAIN_DIR/../tools/render/edit/director_edit.c
$MAIN_DIR/../tools/r3d/triangle_sizes.c
"

# The engine's drawing, assets, tune, jobs, pending requests and renderer: autana::render_engine's
# own list (tools/render/engine_sources.cmake), read rather than repeated.
if ! command -v cmake > /dev/null 2>&1; then
    echo "No CMake found." >&2
    echo "  Windows: winget install Kitware.CMake" >&2
    echo "  Debian:  sudo apt install cmake" >&2
    exit 1
fi
# cmake, like make below, is a native program and reads native paths.
. "$TEST_DIR/../../scripts/lib/native_path.sh"
ENGINE=$(cmake -DENGINE_PART=tests -P "$(to_native "$LAUNCHER_DIR/tools/render/engine_sources.cmake")")
ENGINE_FLAGS=$(printf '%s\n' "$ENGINE" | awk '/^-I/ { print "-I"; print substr($0, 3) }')
SOURCES="$SOURCES
$(printf '%s\n' "$ENGINE" | sed '/^-/d')"
# shellcheck source=../tools/build/ui_sources.sh
. "$LAUNCHER_DIR/tools/build/ui_sources.sh"
for shared_source in $UI_SOURCES; do
    SOURCES="$SOURCES
$LAUNCHER_DIR/$shared_source"
done

# Every package's sources and suites, found the same way (tools/build/packages.sh).
# shellcheck source=../tools/build/packages.sh
. "$TEST_DIR/../tools/build/packages.sh"
SOURCES="$SOURCES
$(package_sources "$LAUNCHER_DIR")
$(package_suites "$LAUNCHER_DIR")"

for suite_src in "$TEST_DIR"/suites/suite_*.c; do
    [ -e "$suite_src" ] || continue
    SOURCES="$SOURCES
$suite_src"
done

# The lab shell every lab app hosts its scenes behind (main/lab/).
for f in $(find "$MAIN_DIR/lab" -name '*.c' | sort); do
    SOURCES="$SOURCES
$f"
done

# App-owned sources, discovered rather than listed, so adding or deleting an
# app needs no change here.
#
# The convention: inside main/apps/<name>/, the file named app_*.c is the
# hardware-facing entry point; it talks to gfx, the IMU and the frame loop, so
# it cannot link on a host. A scene_*.c is the same kind of file: one of
# several hardware-facing renderers an app hosts behind its single app_*.c.
# Everything else in the folder is portable logic and is
# compiled in, along with the suite_*.c in its tests/ folder.
#
# That split is not bureaucracy: it is what forces an app's logic to be
# separable from its wiring, which is the only reason a falling-sand automaton
# can be tested on a laptop at all.
#
# Recursive, matching main/CMakeLists.txt's own discovered_apps glob and its
# tools/ exclusion: a screen's drawing code lives one level deeper, in
# apps/<name>/ui/, so a one-level walk would silently drop it from this
# runner while the firmware kept building it. apps/<name>/tools/ (sweep
# scripts, report generators) is excluded the same way CMake excludes it:
# by folder, not depth, so a future two-level-deep non-tools folder is swept
# in rather than silently skipped.
for f in $(find $(app_directories "$TEST_DIR/..") -name '*.c' ! -path '*/tools/*' | sort); do
    [ -e "$f" ] || continue
    case "$(basename "$f")" in
        app_*.c | scene_*.c) continue ;;
    esac
    SOURCES="$SOURCES
$f"
done

# Exit here, before touching a compiler, for a caller that only wants the
# exact file list or flag set this script proves compilable: the clang-tidy
# complexity gate (tools/quality/complexity_gate.py) builds its compile database
# from these instead of keeping its own copy, so the two cannot drift apart
# the way cognitive_complexity.py's own function finder did. -Werror is
# left out of --print-flags: it is this script's own strictness choice, not
# a fact about what compiles, and a warning unrelated to complexity should
# not cost that file its coverage in the gate.
case "${1:-}" in
    --print-sources)
        printf '%s\n' $SOURCES | sed '/^$/d'
        exit 0
        ;;
    --print-flags)
        printf '%s\n' -std=c11 "$POSIX_CFLAGS" -Wall -Wextra -Wno-unused-parameter -g -O1 \
            $(firmware_includes "$LAUNCHER_DIR") \
            -I "$TEST_DIR" $(testkit_includes "$TEST_DIR/..") -I "$TEST_DIR/stubs" \
            -I "$TEST_DIR/../components/microui/include" \
            "$ENGINE_FLAGS" \
            -I "$TEST_DIR/../tools/gen" -I "$TEST_DIR/../tools/r3d" $HEAP_ARENA_DEFINES \
            -include "$TEST_DIR/timing.h"
        exit 0
        ;;
esac

mkdir -p "$BUILD_DIR"
# Absolute from here on: the host binary runs from a folder of this run's own
# (RUN_DIR below), so no path handed to it may lean on the caller's.
BUILD_DIR=$(CDPATH= cd -- "$BUILD_DIR" && pwd)
# shellcheck source=../../scripts/lib/python.sh
. "$TEST_DIR/../../scripts/lib/python.sh"
PYTHON=$(find_python) || exit 1
[ "$VERBOSE" = 1 ] && set -- "$@" --verbose
[ "$SANITIZE" = 1 ] && set -- "$@" --sanitize
[ "$BUILD_ONLY" = 1 ] && set -- "$@" --build-only
[ -n "$JOBS" ] && set -- "$@" --jobs "$JOBS"
set -- "$@" --build-dir "$BUILD_DIR"
# One run at a time in a build dir: two runs there share its binary and its
# logs, so one run's results land in the other's (a test name reported twice).
# The second waits for the first, the plain and --sanitize builds included.
# HOST_TESTS_HOLD names the dir this run holds, so its own children (the
# re-entered run, its inner run) go ahead; any other run in the dir waits.
# Git Bash hands it on through the native Python as C:/..., so it is
# compared as a folder, not as text.
HELD_DIR=""
if [ -n "${HOST_TESTS_HOLD:-}" ]; then
    HELD_DIR=$(CDPATH= cd -- "$HOST_TESTS_HOLD" 2>/dev/null && pwd) || HELD_DIR=""
fi
if [ "$HELD_DIR" != "$BUILD_DIR" ]; then
    exec "$PYTHON" "$TEST_DIR/../tools/build/build_lock.py" "$BUILD_DIR" \
        env HOST_TESTS_HOLD="$BUILD_DIR" sh "$0" "$@"
fi
QUIET_LOG="$BUILD_DIR/run_tests.log"
if [ -z "${QUIET_INNER:-}" ]; then
    # shellcheck source=../../scripts/quiet.sh
    . "$TEST_DIR/../../scripts/quiet.sh"
    quiet_begin "$QUIET_LOG"
    quiet_run host-tests env QUIET_INNER=1 sh "$0" "$@" || true
    QUIET_SUMMARY=$(grep -aE '^[0-9]+ Tests [0-9]+ Failures [0-9]+ Ignored' "$QUIET_LOG" | tail -n 1)
    grep -a '^waiting on lock:' "$QUIET_LOG" || true
    export QUIET_SUMMARY
    QUIET_FAILURES=$(grep -aE ':FAIL|ERROR: (AddressSanitizer|LeakSanitizer)' "$QUIET_LOG" || true)
    if [ -n "$QUIET_FAILURES" ]; then
        printf 'Test and sanitizer failures:\n%s\n' "$QUIET_FAILURES"
        if printf '%s\n' "$QUIET_FAILURES" | grep -q ':FAIL: the process died on signal'; then
            QUIET_SUMMARY='host test process terminated'
            export QUIET_SUMMARY
        fi
    fi
    if [ "$SANITIZE" = 1 ]; then
        QUIET_FINDINGS=$(grep -a 'runtime error:' "$QUIET_LOG" | sed -E 's/:[0-9]+: runtime error:/: runtime error:/' | sort -u || true)
        if [ -n "$QUIET_FINDINGS" ]; then
            printf 'UBSan findings (%s):\n%s\n' "$(printf '%s\n' "$QUIET_FINDINGS" | wc -l | tr -d ' ')" "$QUIET_FINDINGS"
            quiet_end run_tests 1 || exit $?
        fi
    fi
    quiet_end run_tests || exit $?
    exit 0
fi

# The hardware-facing app_*.c files are excluded from SOURCES above because
# they cannot link here, which also meant nothing compiled them at all
# until a full device build. Compile-check them first, so a change that
# does not build is caught here rather than on the board.
if [ "$BUILD_ONLY" != 1 ]; then
    "$TEST_DIR/check_app_sources.sh"
    "$TEST_DIR/check_packages_alone.sh"
    "$TEST_DIR/check_tool_probes.sh"
    "$TEST_DIR/check_inline_owners.sh"
fi

# --- incremental build ------------------------------------------------------
# One object per translation unit, built by GNU make from a Makefile this
# script writes into the build dir: make already does exactly the two things
# this needs (mtime comparison and -MMD depfile tracking) and runs jobs in
# parallel, and it exists on both platforms this repo builds on (make on
# Linux, mingw32-make beside WinLibs' gcc). A sh loop would have to
# re-implement depfile parsing.
#
# Nothing but the compiler's own facts decides staleness: a header edit
# rebuilds its includers through the depfiles, and every flag that shapes
# an object (compiler, flags, defines, includes) is written into a stamp file
# that all objects depend on; a change rebuilds everything, and a sanitizer
# build keeps its objects in a directory of its own so switching does not
# thrash.
#
# unity.c must NOT see the -include timing.h that every other source gets:
# Unity's RUN_TEST is guarded by "#ifndef RUN_TEST", and if timing.h has
# already defined it, Unity assumes a replacement runner exists and compiles
# UnityDefaultTestRun (the one function timing.c calls) out entirely.
#
# components/microui/include is on the path for ui_style.h's sake, which needs
# mu_Rect and mu_Color; microui.c itself is linked for the one suite that
# drives the real widget code.
#
# --wrap routes the suite's own allocations into heap_arena.c's device-sized
# arena, so a fixture that asks for more than the board has fails HERE
# rather than after a flash. Only this runner defines HOST_HEAP_ARENA: any
# other build compiling the same timing.c gets every arena line preprocessed
# out. libc-internal allocations do not route through --wrap (a pointer from
# strdup() reaches __wrap_free never having been seen by __wrap_malloc),
# which is why the arena forwards pointers it does not own.
#
# -lm goes last: GNU ld resolves left to right. Only Linux needs it, but a
# suite using atan2() links clean on Windows and fails only in CI otherwise.
# shellcheck source=../tools/build/host_make.sh
. "$TEST_DIR/../tools/build/host_make.sh"
MAKE_BIN=$(find_make) || exit 1
JOBS=$(host_jobs "$JOBS")

# make reads native paths: on Windows it is a native program, so the MSYS
# path rewriting that shields gcc under sh does not apply to it.
# Collapses "a/../b" so two spellings of one file get one object name.
squash() { sed -e ':a' -e 's|/[^/][^/]*/\.\./|/|' -e 'ta'; }
native() { printf '%s\n' "$1" | to_native | squash; }

case "$(uname -s)" in
    MINGW* | MSYS* | CYGWIN*) EXE=.exe ;;
    *) EXE= ;;
esac
OUT="$BUILD_DIR/host_tests$EXE"
OUT_N=$(native "$OUT")

CONFIG=plain
[ "$SANITIZE" = 1 ] && CONFIG=ubsan
OBJ_DIR="obj/$CONFIG"
SU_DIR="$BUILD_DIR/su"
mkdir -p "$BUILD_DIR/$OBJ_DIR" "$SU_DIR"

CC_MK=$CC_BIN
case "$CC_BIN" in */* | *\\*) CC_MK=$(native "$CC_BIN") ;; esac
TEST_N=$(native "$TEST_DIR")
LAUNCHER_N=$(native "$LAUNCHER_DIR")
BUILD_N=$(native "$BUILD_DIR")
FIRMWARE_INC=""
for include_dir in $(firmware_include_dirs "$LAUNCHER_DIR"); do
    FIRMWARE_INC="$FIRMWARE_INC -I $(native "$include_dir")"
done
ENGINE_FLAGS=$(printf '%s\n' "$ENGINE_FLAGS" | squash | paste -sd ' ' -)
COMMON_INC="$ENGINE_FLAGS $FIRMWARE_INC -I $TEST_N $(testkit_includes "$LAUNCHER_N") -I $TEST_N/stubs"
TEST_INC="$COMMON_INC -I $LAUNCHER_N/components/microui/include -I $LAUNCHER_N/tools/gen -I $LAUNCHER_N/tools/r3d"
LDFLAGS="-Wl,--wrap=malloc -Wl,--wrap=calloc -Wl,--wrap=realloc -Wl,--wrap=free -Wl,--wrap=asset_store_load -Wl,--wrap=asset_store_backend_report -Wl,--wrap=job_try_core1 -Wl,--wrap=job_run_steered -Wl,--wrap=draw_line_ex -pthread -lm"

case "$(uname -s)" in
    MINGW* | MSYS* | CYGWIN*) LDFLAGS="$LDFLAGS -Wl,--wrap=_timespec64_get" ;;
    *) LDFLAGS="$LDFLAGS -Wl,--wrap=timespec_get" ;;
esac

# The source lists, one native path per line. Test code (test/'s own
# drivers, test/suites/*.c and each app's suite_*.c) also gets the
# -fstack-usage pass below.
SRC_LIST="$BUILD_DIR/sources.txt"
printf '%s\n' $SOURCES | sed '/^$/d' | to_native | squash >"$SRC_LIST"
SU_LIST="$BUILD_DIR/su_sources.txt"
SU_SOURCES=""
for f in $SOURCES; do
    case "$f" in
        "$TEST_DIR"/* | "$LAUNCHER_DIR/packages/testkit/harness"/* | */suite_*.c) SU_SOURCES="$SU_SOURCES $f" ;;
    esac
done
printf '%s\n' $SU_SOURCES | sed '/^$/d' | to_native | squash >"$SU_LIST"

# An object's name is its launcher-relative path with the slashes flattened;
# "name source" pairs feed awk, so the whole Makefile costs a handful of
# process launches (each one is expensive under MSYS).
pairs() { # source-list-file
    sed -e "s|^$LAUNCHER_N/||" -e 's|:|_|g' -e 's|/|__|g' -e 's|\.c$||' "$1" | paste -d' ' - "$1"
}
UNITY_OBJECT=$(printf '%s/packages/testkit/unity/unity.c\n' "$LAUNCHER_N" | pairs /dev/stdin | cut -d' ' -f1)
OBJ_PAIRS=$(pairs "$SRC_LIST")
SU_PAIRS=$(pairs "$SU_LIST")

MK="$BUILD_DIR/host.mk"
EXPECT_OBJ="$BUILD_DIR/expected_obj.txt"
EXPECT_SU="$BUILD_DIR/expected_su.txt"
{
    printf 'CC := %s\n' "$CC_MK"
    printf 'CFLAGS := %s\n' "$CFLAGS"
    printf 'BASE_CFLAGS := %s\n' "$BASE_CFLAGS"
    printf 'TEST_FLAGS := %s %s -include %s/timing.h\n' "$HEAP_ARENA_DEFINES" "$TEST_INC" "$TEST_N"
    printf 'OBJ := %s\nSU := su\n' "$OBJ_DIR"
    printf 'UNITY_OBJ := $(OBJ)/%s.o\n' "$UNITY_OBJECT"
    printf 'OBJS :='
    printf '%s\n' "$OBJ_PAIRS" | awk '{ printf " $(OBJ)/%s.o", $1 }'
    printf '\nSUOBJS :='
    printf '%s\n' "$SU_PAIRS" | awk '{ printf " $(SU)/%s.o", $1 }'
    printf '\nall: %s $(SUOBJS)\n' "$OUT_N"
    printf '%s\n' "$OBJ_PAIRS" | awk '{
        printf "$(OBJ)/%s.o: %s $(OBJ)/flags.stamp\n", $1, $2
        printf "\t@echo \"  CC $(notdir $@)\"\n"
        printf "\t@$(CC) $(CFLAGS) $(TEST_FLAGS) -MMD -MP -c $< -o $@\n"
    }'
    printf '$(UNITY_OBJ): %s/packages/testkit/unity/unity.c $(OBJ)/flags.stamp\n' "$LAUNCHER_N"
    printf '\t@echo "  CC unity.o"\n'
    printf '\t@$(CC) $(CFLAGS) %s -MMD -MP -c $< -o $@\n' "$COMMON_INC"
    printf '%s: $(OBJS) $(UNITY_OBJ) $(OBJ)/flags.stamp\n' "$OUT_N"
    printf '\t@echo "  LD host_tests"\n'
    printf '\t@$(CC) $(CFLAGS) $(OBJS) $(UNITY_OBJ) -o $@ %s\n' "$LDFLAGS"
    printf '%s\n' "$SU_PAIRS" | awk '{
        printf "$(SU)/%s.o: %s $(SU)/flags.stamp\n", $1, $2
        printf "\t@echo \"  SU $(notdir $@)\"\n"
        printf "\t@$(CC) $(BASE_CFLAGS) $(TEST_FLAGS) -fstack-usage -MMD -MP -c $< -o $@\n"
    }'
    printf -- '-include $(wildcard $(OBJ)/*.d $(SU)/*.d)\n'
} >"$MK"

# Everything that shapes an object goes in a stamp, rewritten only when it
# differs so an unchanged configuration leaves the objects current.
write_stamp() { # file, content
    if [ "$(cat "$1" 2>/dev/null)" != "$2" ]; then printf '%s\n' "$2" >"$1"; fi
}
CC_ID="$("$CC_BIN" --version 2>&1 | sed -n 1p) $CC_MK"
write_stamp "$BUILD_DIR/$OBJ_DIR/flags.stamp" "$CC_ID
$CFLAGS
$HEAP_ARENA_DEFINES $TEST_INC $LDFLAGS"
write_stamp "$SU_DIR/flags.stamp" "$CC_ID
$BASE_CFLAGS
$HEAP_ARENA_DEFINES $TEST_INC"

# Drop objects, depfiles and .su files whose source is gone, so a deleted
# suite cannot leave a stale .su for the stack gate to read.
prune() { # dir, expected-name-list-file
    (cd "$1" && ls -1) | LC_ALL=C sort | LC_ALL=C comm -23 - "$2" | while IFS= read -r f; do
        rm -f "$1/$f"
    done
}
{
    printf '%s\n' "$OBJ_PAIRS" | awk -v graphs="$CALL_GRAPHS" '{ print $1 ".o"; print $1 ".d"; if (graphs) print $1 ".ci" }'
    printf '%s\n' "$UNITY_OBJECT.o" "$UNITY_OBJECT.d" flags.stamp
    if [ "$CALL_GRAPHS" = 1 ]; then printf '%s\n' "$UNITY_OBJECT.ci"; fi
} | LC_ALL=C sort >"$EXPECT_OBJ"
{
    printf '%s\n' "$SU_PAIRS" | awk '{ print $1 ".o"; print $1 ".d"; print $1 ".su" }'
    printf '%s\n' flags.stamp
} | LC_ALL=C sort >"$EXPECT_SU"
prune "$BUILD_DIR/$OBJ_DIR" "$EXPECT_OBJ"
prune "$SU_DIR" "$EXPECT_SU"

"$MAKE_BIN" -f "$BUILD_N/host.mk" -C "$BUILD_N" -j "$JOBS"

# A gate that quietly checks nothing is worse than no gate: if -fstack-usage
# is not supported (older compiler, unexpected toolchain), no .su files are
# written at all, so fail loudly here rather than let check_stack_usage.py
# report a clean pass over zero functions.
if [ -z "$(find "$SU_DIR" -maxdepth 1 -name '*.su' -print -quit)" ]; then
    echo "no .su stack-usage files were produced by $CC_BIN - it may not" >&2
    echo "support -fstack-usage. This gate exists to catch test fixtures" >&2
    echo "that would panic-loop the device; refusing to silently pass." >&2
    exit 1
fi

"$PYTHON" "$TEST_DIR/check_stack_usage.py" "$SU_DIR"

[ "$BUILD_ONLY" != 1 ] || exit 0

# The asset packs the suites read, one per root asset in the tree. A pack
# whose bakes only lack their lock rows (a re-keyed bake not yet locked) is
# left out, and host_tests skips the suites that name it in SUITE_READS and
# prints them (docs/testing/Writing-a-Test.md, "Adding a suite"). Any other build
# failure fails here.
AUTANA_ASSET_DIR="$BUILD_DIR/assets"
export AUTANA_ASSET_DIR
UNLOCKED="$BUILD_DIR/unlocked_packs.txt"
"$PYTHON" "$TEST_DIR/../tools/r3d/build_pack.py" -o "$AUTANA_ASSET_DIR" --skip-unlocked "$UNLOCKED" "$MAIN_DIR" > /dev/null
# CI also exercises cached consumers with a pack deliberately absent.
for pack in "$AUTANA_ASSET_DIR"/*.apak; do
    [ -f "$pack" ] || continue
    name=${pack##*/}
    name=${name%.apak}
    case ",${AUTANA_PACKS_WAITING:-}," in
        *,"$name",*) rm -f "$pack"; echo "$name" >> "$UNLOCKED" ;;
    esac
done
AUTANA_PACKS_WAITING=$(paste -sd, "$UNLOCKED")
export AUTANA_PACKS_WAITING
AUTANA_SH_PROBES="$TEST_DIR/../tools/tests/data/sh_probes.shpr"
export AUTANA_SH_PROBES
# The test clip suite_anim_tracks.c holds to the Python sampler.
AUTANA_ANIM_PROBE="$BUILD_DIR/anim_probe.bin"
export AUTANA_ANIM_PROBE
"$PYTHON" "$TEST_DIR/../tools/tests/anim_probe.py" -o "$AUTANA_ANIM_PROBE"
AUTANA_SOUND_PROBE="$BUILD_DIR/sound_probe.apak"
export AUTANA_SOUND_PROBE
"$PYTHON" "$TEST_DIR/../tools/tests/sound_probe.py" -o "$BUILD_DIR"
AUTANA_SKIN_PROBE="$BUILD_DIR/skin_probe.bin"
export AUTANA_SKIN_PROBE
"$PYTHON" "$TEST_DIR/../tools/tests/skin_probe.py" -o "$AUTANA_SKIN_PROBE"
# The scene suite_scene.c holds to the scene entry's Python writer.
AUTANA_SCENE_PROBE="$BUILD_DIR/run/keys_blocks.apak"
export AUTANA_SCENE_PROBE
"$PYTHON" "$TEST_DIR/../tools/tests/scene_probe.py" -o "$AUTANA_SCENE_PROBE"

# The binary runs from a folder of this run's own. Suites write their scratch
# packs to "./", so two runs sharing the caller's working directory (each with
# its own --build-dir) overwrote each other's mid-test.
RUN_DIR="$BUILD_DIR/run"
mkdir -p "$RUN_DIR"
host_run() {
    (cd "$RUN_DIR" && "$@")
}

if [ "$SANITIZE" = 1 ] && [ "$(uname -s)" = Linux ]; then
    # Control ids are value addresses and must stay stable across frames, as on the device.
    ASAN_OPTIONS="${ASAN_OPTIONS:+$ASAN_OPTIONS:}detect_stack_use_after_return=0:detect_leaks=1"
    export ASAN_OPTIONS
fi
# The run's output is also kept, so it fails on the same signs a board capture
# fails on, a test name reported twice among them (RUN_TEST_CASE in suites.h).
# shellcheck source=../../scripts/quiet.sh
. "$TEST_DIR/../../scripts/quiet.sh"
SUITE_TEST_CC="$CC_BIN" "$PYTHON" "$TEST_DIR/tests/test_suite_runner.py"
HOST_LOG="$BUILD_DIR/host_run.log"
: >"$HOST_LOG"
quiet_tee "$HOST_LOG" host_run "$OUT"
HOST_STATUS=$QUIET_TEE_STATUS
"$PYTHON" "$TEST_DIR/../../scripts/lib/device_capture.py" "$HOST_LOG" || HOST_STATUS=1
[ "$HOST_STATUS" -eq 0 ] || exit "$HOST_STATUS"

"$PYTHON" "$TEST_DIR/../tools/tests/table_invalid_packs.py" -o "$BUILD_DIR"

EMPTY_ASSETS="$BUILD_DIR/no-packs"
mkdir -p "$EMPTY_ASSETS"
STATUS_NO_PACK_LOG="$BUILD_DIR/status-no-pack.log"
if ! host_run env AUTANA_ASSET_DIR="$EMPTY_ASSETS" "$OUT" --run suite_ui_status_bar_no_pack > "$STATUS_NO_PACK_LOG" 2>&1; then
    tail -12 "$STATUS_NO_PACK_LOG"
    exit 1
fi

FALLBACK_LOG="$BUILD_DIR/ridge-fallback.log"
if ! host_run env AUTANA_ASSET_DIR="$EMPTY_ASSETS" "$OUT" --run suite_ridge_fallback --run suite_ridge_repaint \
    > "$FALLBACK_LOG" 2>&1; then
    grep -E "FAIL:|^ridge repaint" "$FALLBACK_LOG" || tail -12 "$FALLBACK_LOG"
    exit 1
fi
if [ "$(grep -c '^no ridge curve in pack engine .*: the ridge is level$' "$FALLBACK_LOG")" != 1 ]; then
    echo "FAIL: missing curve must log its fallback once" >&2
    exit 1
fi

for INVALID_CASE in frac-bits columns row; do
    INVALID_LOG="$BUILD_DIR/ridge-invalid-$INVALID_CASE.log"
    if ! host_run env AUTANA_ASSET_DIR="$BUILD_DIR/ridge-invalid-$INVALID_CASE" "$OUT" --run suite_ridge_fallback > "$INVALID_LOG" 2>&1; then
        tail -12 "$INVALID_LOG"
        exit 1
    fi
    if [ "$(grep -c '^no ridge curve in pack engine .*: the ridge is level$' "$INVALID_LOG")" != 1 ]; then
        echo "FAIL: invalid curve ($INVALID_CASE) must log its fallback once" >&2
        exit 1
    fi
done

for FIXTURE_LOG in "$STATUS_NO_PACK_LOG" "$FALLBACK_LOG" "$BUILD_DIR"/ridge-invalid-*.log; do
    if grep -E 'runtime error:|ERROR: (AddressSanitizer|LeakSanitizer)' "$FIXTURE_LOG"; then
        exit 1
    fi
    printf 'host fixture (%s): %s\n' "$(basename "$FIXTURE_LOG")" "$(grep -E '^[0-9]+ Tests ' "$FIXTURE_LOG")"
done
