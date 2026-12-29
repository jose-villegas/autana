#!/bin/sh
# Source this file and pass the launcher directory to the package queries.
package_list() { cmake "-DPACKAGE_LIST=$1" -P "$2/packages/testkit/cmake/Package.cmake"; }
package_include_dirs() { package_list includes "$1"; }
package_sources() { package_list package_sources "$1"; }
package_suites() { package_list package_suites "$1"; }

board_include_dir() { cmake -P "$1/main/board/board_dir.cmake"; }

firmware_include_dirs() {
    printf '%s\n' "$1/main"
    board_include_dir "$1" || return 1
    package_include_dirs "$1"
}

package_includes() { package_include_dirs "$1" | sed 's/^/-I /'; }
firmware_includes() {
    firmware_dirs=$(firmware_include_dirs "$1") || return 1
    printf '%s\n' "$firmware_dirs" | sed 's/^/-I /'
}

testkit_includes() {
    for testkit_dir in $(package_reachable "$1/packages/testkit"); do
        [ -d "$testkit_dir/include" ] && printf -- '-I %s ' "$testkit_dir/include"
    done
    printf -- '-I %s/packages/testkit/unity ' "$1"
}

package_requires() { # package-dir
    [ -f "$1/CMakeLists.txt" ] || return 0
    awk -v declaration="set(${1##*/}_requires" '$1 == declaration {
        sub(/\).*/, ""); for (i = 2; i <= NF; i++) print $i; exit
    }' "$1/CMakeLists.txt"
}

package_reachable() { # package-dir
    reach_seen=$(CDPATH= cd -- "$1" && pwd)
    set -- "$reach_seen"
    while [ "$#" -gt 0 ]; do
        for reach_name in $(package_requires "$1"); do
            reach_dep=${1%/*}/$reach_name
            [ -d "$reach_dep" ] || continue
            case " $reach_seen " in *" $reach_dep "*) continue ;; esac
            reach_seen="$reach_seen $reach_dep"
            set -- "$@" "$reach_dep"
        done
        shift
    done
    printf '%s\n' $reach_seen
}

app_directories() {
    for app_dir in "$1"/main/apps/*/ "$1"/main/shell/apps/*/; do
        [ -d "$app_dir" ] && printf '%s\n' "$app_dir"
    done
    return 0
}
