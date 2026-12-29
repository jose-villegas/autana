#!/bin/sh
#
# Compile every package's headers and sources with nothing on the include
# path but the include/ roots of the package and of the packages it declares
# in its CMakeLists.txt, theirs in turn (package_reachable, tools/build/packages.sh).
#
# A package sits under every layer of the firmware, so it may include only
# itself, its declared packages, the C library and the build config. The
# style audit's PACKAGE-INCLUDE rule names a reach into the firmware's own
# folders or an undeclared package; this catches the reaches a resolver
# cannot see: a stub, a vendored component, an ESP-IDF header. PACKAGE-CONFIG
# requires package-prefixed settings and Kconfig entries, ignoring comments.
# Each header compiles on its own, as C and, inside extern "C", as C++20: a
# C++ program includes the packages (docs/c-style/Cpp.md). Headers are found by
# globbing, so a new one is checked with no change here. Tests and benchmarks
# also get testkit and Unity, plus their own folder for local headers. Syntax
# only: nothing is linked and nothing runs.
#
# Usage: check_packages_alone.sh [<launcher dir>]

set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# The launcher to check: this one unless another is named, as a test's fixture is.
LAUNCHER_DIR=$(CDPATH= cd -- "${1:-$HERE/..}" && pwd)
# shellcheck source=../tools/build/find_cc.sh
. "$HERE/../tools/build/find_cc.sh"
# shellcheck source=../tools/build/packages.sh
. "$HERE/../tools/build/packages.sh"

if ! CC_BIN=$(find_cc); then
    echo "check_packages_alone: no C compiler found" >&2
    exit 1
fi
if ! CXX_BIN=$(find_cxx); then
    echo "check_packages_alone: no C++ compiler found; set CXX" >&2
    exit 1
fi

CFLAGS="-std=c11 -Wall -Wextra -Werror -fsyntax-only"
CXXFLAGS="-std=c++20 -fsyntax-only"
ALONE="needs more than its package and its declared packages on the include path"

status=0
found=0
check() { # package-dir, file, what a failure means, compile command...
    found=$((found + 1))
    package=$(basename "$1")
    file=$2
    fault=$3
    shift 3
    if ! "$@"; then
        echo "  FAIL $package: $file $fault"
        status=1
    fi
}

UNIT_DIR=$(mktemp -d)
trap 'rm -rf "$UNIT_DIR"' EXIT
for include_dir in $(package_include_dirs "$LAUNCHER_DIR"); do
    package_dir=$(dirname "$include_dir")
    roots=""
    for reached in $(package_reachable "$package_dir"); do
        [ -d "$reached/include" ] && roots="$roots -I $reached/include"
    done
    if grep -q "^set($(basename "$package_dir")_test_only TRUE)" "$package_dir/CMakeLists.txt"; then
        roots="$roots $(testkit_includes "$LAUNCHER_DIR")"
    fi
    # A header goes in through a one-line unit, spelled as its includers spell it.
    for header in $(cd "$include_dir" && find . -name '*.h' | sed 's|^\./||' | sort); do
        printf '#include "%s"\n' "$header" >"$UNIT_DIR/unit.c"
        # shellcheck disable=SC2086
        check "$package_dir" "$header" "$ALONE" "$CC_BIN" $CFLAGS $roots "$UNIT_DIR/unit.c"
        # C11 spells C++'s static_assert _Static_assert.
        printf '#define _Static_assert static_assert\nextern "C" {\n#include "%s"\n}\n' "$header" >"$UNIT_DIR/unit.cpp"
        if [ "$header" = kinematics/fly/fly_motion.h ]; then
            echo 'constexpr fly_motion_tuning_t tuning = FLY_MOTION_TUNING_DEFAULT_INIT;' >>"$UNIT_DIR/unit.cpp"
        fi
        # shellcheck disable=SC2086
        check "$package_dir" "$header" "does not compile as C++" "$CXX_BIN" $CXXFLAGS $roots "$UNIT_DIR/unit.cpp"
    done
    for source in $(find "$package_dir/src" -name '*.c' 2>/dev/null | sort); do
        # shellcheck disable=SC2086
        check "$package_dir" "${source#"$package_dir"/}" "$ALONE" "$CC_BIN" $CFLAGS $roots "$source"
    done
    # Tests and benchmarks get testkit with what testkit itself declares.
    test_roots="$roots $(testkit_includes "$LAUNCHER_DIR")"
    for reached in $(package_reachable "$LAUNCHER_DIR/packages/testkit"); do
        [ -d "$reached/include" ] && test_roots="$test_roots -I $reached/include"
    done
    for folder in tests bench; do
        [ -d "$package_dir/$folder" ] || continue
        for source in $(find "$package_dir/$folder" -name '*.c' | sort); do
            # shellcheck disable=SC2086
            check "$package_dir" "${source#"$package_dir"/}" "$ALONE" "$CC_BIN" $CFLAGS $test_roots \
                -I "$package_dir/$folder" "$source"
        done
    done
done

if [ "$found" -eq 0 ]; then
    echo "check_packages_alone: found no package to check" >&2
    exit 1
fi
[ "$status" -eq 0 ] && echo "check_packages_alone: $found compile(s) of package files pass, each on its own"
exit "$status"
