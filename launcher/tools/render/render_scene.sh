#!/bin/sh
#
# The one build-and-render path behind every host render. Source this and
# call `render_scene_run "$@"`; everything that differs between scenes is a
# variable the caller declares first, so a scene script holds declarations
# and no procedure of its own. The same shape tools/device/device_report.sh uses,
# and for the same reason: a second copy of this procedure is the bug.
#
# An ENGINE scene declares itself in launcher/tools/render/scenes/; an APP's scene
# declares itself in that app's own tools/, so nothing here ever
# names an app. Both are found by tools/render/render_all_scenes.sh.
#
# Declare before sourcing:
#
#   scene_name      output stem, and what the binary reports as its own
#   scene_sources   the firmware translation units to build besides the host core,
#                   which every scene gets, space or newline separated,
#                   relative to launcher/
#   scene_renders   one render per line: <label>|<arguments>|<width>x<height>
#                   with optional flags after it: |nopin for a render
#                   whose pixels are not integer-exact (see scene_pin),
#                   |nopacks for one run with no asset pack, which shows
#                   what the scene draws when a pack is missing, and |crop
#                   for one cut to what the frame drew, plus the scene's
#                   crop_margin (render_host.h).
#                   The declared size is checked against what the binary
#                   says it wrote (a |crop render's must fit inside it), so
#                   a renderer that has quietly stopped
#                   working fails the run rather than leaving a picture
#                   nobody looks at twice. --video (a flag to this script,
#                   not a declaration) also writes each render's frames to
#                   <label>.avi beside its .bmp; it never touches the pinned
#                   hash, which is taken from the .bmp alone.
#                   What the binary wrote to stderr stays in <label>.log
#                   beside the .bmp, for a scene that reports a
#                   measurement with its image.
#                   --build-only compiles the renderer, prints `built <path>`
#                   and renders nothing; tools/render/render_compare.sh uses it.
#                   --no-packs leaves assets to the caller of a --build-only binary.
#                   --deps compiles nothing: it prints `flags` and the compile
#                   flags, then the compiler's -MM list (sources and project
#                   headers; -MM omits system headers).
#   scene_target    OPTIONAL autana target to link: render_host_core (the
#                   default), render_host or scene_provider (CMakeLists.txt).
#   scene_ui        OPTIONAL, 1 links the shared host UI sources.
#   scene_includes  OPTIONAL extra -I directories, relative to launcher/
#   scene_assets    OPTIONAL folders, relative to launcher/, whose asset roots
#                   the scene reads as packs: build_pack.py writes them to
#                   assets/ in the output folder, built in as the default, so a
#                   revision comparison running each build alone finds its
#                   own; AUTANA_ASSET_DIR still overrides it per run.
#   scene_asset_file OPTIONAL runtime root file, overriding scene_assets;
#                   --asset-file PATH sets it when building a viewer.
#   scene_provider  OPTIONAL provider symbol; defaults to ${scene_name}_provider.
#                   Empty builds render_host.c without main, as a library.
#   scene_defines   OPTIONAL extra compiler flags
#   scene_link_options OPTIONAL flags for linking the scene executable
#   scene_out_dir   OPTIONAL; the default is results/render/<name> under the
#                   nearest tools/ folder above the scene script
#   scene_baseline  OPTIONAL; the default is <name>_render_baseline.txt
#                   beside the scene script. Each render's content hash is
#                   checked against it, so a change to the pixels fails the
#                   run instead of passing unseen. Re-pinning is a
#                   deliberate act: --update-baseline, after looking at the
#                   images. A render with no pinned hash yet says so and
#                   passes.
#   scene_pin       OPTIONAL, 1 by default. A scene whose pixels are not
#                   guaranteed identical on every compiler and C library
#                   declares 0 and says why: it is then checked for its
#                   declared size only, since a pin that can fail for a
#                   reason nobody changed teaches the reader to ignore it.
#                   |nopin on one render line does the same for that line.
#
# POSIX sh, like the rest of this directory.


# Empty where the platform has neither, which turns the pinned-hash check
# into a notice rather than a silent pass, see render_scene_run() below.
# The file goes in on stdin: given a name with a backslash in it (a Windows
# temp path), sha256sum escapes its line and the hash starts with one too.
render_scene_sha256() {
    if command -v sha256sum > /dev/null 2>&1; then
        sha256sum < "$1" | cut -d' ' -f1
    elif command -v shasum > /dev/null 2>&1; then
        shasum -a 256 < "$1" | cut -d' ' -f1
    else
        printf ''
    fi
}

render_scene_run() {
    render_scene_build "$@" || return $?
    if [ "$_rs_deps" = 1 ]; then
        return 0
    fi
    if [ "$_rs_build_only" = 1 ]; then
        echo "built $_rs_bin"
        return 0
    fi
    render_scene_render
}

# The packs of scene_assets' roots, and what the build needs to read them.
render_scene_packs() {
    render_scene_source "$_rs_launcher/../scripts/lib/python.sh"
    _rs_python=$(find_python) || return 1
    _rs_assets="$scene_out_dir/assets"
    set --
    if [ -n "$scene_asset_file" ]; then
        set -- "$(to_native "$scene_asset_file")"
    else
        for _rs_folder in $scene_assets; do
            set -- "$@" "$(to_native "$_rs_launcher/$_rs_folder")"
        done
    fi
    "$_rs_python" "$(to_native "$_rs_tools/r3d/build_pack.py")" \
        --host-provenance -o "$(to_native "$_rs_assets")" "$@" > /dev/null || return 1
    if [ -z "$(find "$_rs_assets" -name '*.apak' | head -n 1)" ]; then
        echo "ERROR: scene_assets ($scene_assets) holds no asset roots, so the scene has nothing to read" >&2
        return 1
    fi
    _rs_assets=$(printf '%s\n' "$_rs_assets" | to_native)
}

# Everything before the first render: the declarations checked, the options
# read, the binary compiled to $_rs_bin. Also what a harness self-check calls
# to build a fixture scene it then runs by hand.
render_scene_build() {
    _rs_sourced=
    for _rs_required in scene_name scene_sources scene_renders; do
        eval "_rs_value=\${$_rs_required+set}"
        if [ -z "${_rs_value:-}" ]; then
            echo "ERROR: $_rs_required was never declared - see tools/render/render_scene.sh" >&2
            return 1
        fi
    done
    : "${scene_includes:=}"
    : "${scene_assets:=}"
    : "${scene_asset_file:=}"
    : "${scene_defines:=}"
    : "${scene_link_options:=}"
    : "${scene_pin:=1}"
    scene_provider=${scene_provider-${scene_name}_provider}

    # launcher/, wherever this scene lives: beside tools/render/render_scene.sh, or
    # further down in an app's own tools/. Found by walking up to the folder
    # that holds this file rather than by counting levels, so moving a scene
    # between the two is not a second thing to edit.
    _rs_here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
    _rs_launcher="$_rs_here"
    while [ ! -f "$_rs_launcher/tools/render/render_scene.sh" ] && [ "$_rs_launcher" != "/" ]; do
        _rs_launcher=$(dirname "$_rs_launcher")
    done
    if [ ! -f "$_rs_launcher/tools/render/render_scene.sh" ]; then
        echo "ERROR: no launcher/tools/ above $_rs_here" >&2
        return 1
    fi
    _rs_tools="$_rs_launcher/tools"
    if [ "${scene_ui:-0}" = 1 ]; then
        render_scene_source "$_rs_tools/build/ui_sources.sh"
        scene_sources="$scene_sources $UI_RENDER_HOST_SOURCES"
    fi

    # Results belong to whichever tools/ folder owns the scene (the shared
    # one, or an app's) and both are already gitignored there.
    _rs_owner="$_rs_here"
    while [ "$(basename "$_rs_owner")" != "tools" ] && [ "$_rs_owner" != "/" ]; do
        _rs_owner=$(dirname "$_rs_owner")
    done
    : "${scene_out_dir:=$_rs_owner/results/render/$scene_name}"

    _rs_repin=0
    _rs_video=0
    _rs_build_only=0
    _rs_no_build_packs=0
    _rs_deps=0
    while [ $# -gt 0 ]; do
        case "$1" in
            -o) scene_out_dir="$2"; shift 2 ;;
            --update-baseline) _rs_repin=1; shift ;;
            --video) _rs_video=1; shift ;;
            --build-only) _rs_build_only=1; shift ;;
            --no-packs) _rs_no_build_packs=1; shift ;;
            --deps) _rs_deps=1; shift ;;
            --asset-file)
                [ $# -ge 2 ] || { echo "--asset-file needs a scene file" >&2; return 2; }
                scene_asset_file="$2"; shift 2 ;;
            *) echo "usage: $0 [-o <dir>] [--update-baseline] [--video] [--build-only [--no-packs]|--deps]" >&2; return 2 ;;
        esac
    done
    if [ "$_rs_no_build_packs" = 1 ] && [ "$_rs_build_only" = 0 ]; then
        echo "--no-packs needs --build-only" >&2
        return 2
    fi

    # Beside the scene that owns it, so deleting an app takes its pinned
    # hashes with it.
    : "${scene_baseline:=$_rs_here/${scene_name}_render_baseline.txt}"

    # shellcheck source=../build/find_cc.sh
    render_scene_source "$_rs_tools/build/find_cc.sh"
    if ! _rs_cc=$(find_cc); then
        echo "No C compiler found." >&2
        echo "  Windows: winget install BrechtSanders.WinLibs.POSIX.UCRT" >&2
        echo "  Debian:  sudo apt install build-essential" >&2
        return 1
    fi

    if ! command -v cmake > /dev/null 2>&1; then
        echo "No CMake found." >&2
        echo "  Windows: winget install Kitware.CMake" >&2
        echo "  Debian:  sudo apt install cmake" >&2
        return 1
    fi

    mkdir -p "$scene_out_dir"
    _rs_bin="$scene_out_dir/${scene_name}_render"
    if [ "${OS:-}" = "Windows_NT" ]; then
        _rs_bin="$_rs_bin.exe"
    fi

    render_scene_source "$_rs_launcher/../scripts/lib/native_path.sh"
    _rs_assets=
    if [ "$_rs_deps" = 0 ] && [ "$_rs_no_build_packs" = 0 ] &&
        { [ -n "$scene_assets" ] || [ -n "$scene_asset_file" ]; }; then
        render_scene_packs || return 1
    fi
    _rs_cmake_sources=
    for _rs_src in $scene_sources; do
        _rs_cmake_sources="$_rs_cmake_sources$(to_native "$_rs_launcher/$_rs_src");"
    done
    _rs_cmake_includes=
    for _rs_inc in $scene_includes; do
        _rs_cmake_includes="$_rs_cmake_includes$(to_native "$_rs_launcher/$_rs_inc");"
    done
    _rs_generator="Unix Makefiles"
    if command -v ninja > /dev/null 2>&1; then
        _rs_generator=Ninja
    elif [ "${OS:-}" = "Windows_NT" ]; then
        _rs_generator="MinGW Makefiles"
    fi
    _rs_build="$scene_out_dir/build"
    if [ "$_rs_deps" = 1 ]; then
        _rs_build=$(mktemp -d) || return 1
    fi
    _rs_compiler=$(to_native "$(command -v "$_rs_cc")")
    # CMake's automatic reset on a compiler change drops the scene's -D options.
    if [ -f "$_rs_build/CMakeCache.txt" ] &&
        [ "$(sed -n 's/^CMAKE_C_COMPILER:[^=]*=//p' "$_rs_build/CMakeCache.txt")" != "$_rs_compiler" ]; then
        cmake -E rm -rf "$(to_native "$_rs_build/CMakeCache.txt")" "$(to_native "$_rs_build/CMakeFiles")" || return 1
    fi
    set --
    if [ ! -f "$_rs_build/CMakeCache.txt" ]; then
        set -- -G "$_rs_generator"
    fi
    _rs_configure_log="$_rs_build/cmake.log"
    mkdir -p "$_rs_build"
    # The build lists what it read (scene/dependencies.py), CMake files included: CMake's file API answers this
    # query at configure. Under figures_runner.py the lists go into the folder AUTANA_FIGURES_DEPENDS names
    # (launcher/tools/docs/producer.py owns the name); --deps prints them.
    mkdir -p "$_rs_build/.cmake/api/v1/query"
    : > "$_rs_build/.cmake/api/v1/query/cmakeFiles-v1"
    _rs_depends=
    if [ "$_rs_deps" = 0 ] && [ -n "${AUTANA_FIGURES_DEPENDS:-}" ]; then
        _rs_depends=$AUTANA_FIGURES_DEPENDS
    fi
    if ! cmake -S "$(to_native "$_rs_tools/render/scene")" -B "$(to_native "$_rs_build")" \
        "$@" "-DCMAKE_C_COMPILER=$_rs_compiler" \
        -DCMAKE_BUILD_TYPE= "-DSCENE_NAME=$scene_name" \
        "-DSCENE_OUT_DIR=$(to_native "$(CDPATH= cd -- "$scene_out_dir" && pwd)")" \
        "-DSCENE_SOURCES=$_rs_cmake_sources" "-DSCENE_INCLUDES=$_rs_cmake_includes" \
        "-DSCENE_TARGET=${scene_target:-render_host_core}" "-DSCENE_DEFINES=$scene_defines" "-DSCENE_PROVIDER=$scene_provider" \
        "-DSCENE_LINK_OPTIONS=$scene_link_options" "-DSCENE_ASSET_DIR=${_rs_assets:-}" > "$_rs_configure_log" 2>&1; then
        cat "$_rs_configure_log" >&2
        [ "$_rs_deps" = 0 ] || rm -rf "$_rs_build"
        return 1
    fi
    if [ "$_rs_deps" = 1 ]; then
        _rs_status=0
        render_scene_dependencies || _rs_status=$?
        rm -rf "$_rs_build"
        return "$_rs_status"
    fi
    _rs_build_log="$_rs_build/build.log"
    _rs_status=0
    cmake --build "$(to_native "$_rs_build")" --target render_scene --parallel > "$_rs_build_log" 2>&1 || _rs_status=$?
    awk '!/^\[[[:space:][:digit:]%/]+\]/ && !/^-- / && !/^Consolidate compiler generated dependencies of target / && !/^ninja: / && !/^[[:alnum:]_-]*make(\[[0-9]+\])?:/' "$_rs_build_log" >&2
    if [ "$_rs_status" = 0 ] && [ -n "$_rs_depends" ]; then
        render_scene_dependencies --into "$_rs_depends" || return 1
    fi
    return "$_rs_status"
}

# Source a script the build reads, and remember it for the build's list of what it read.
render_scene_source() {
    . "$1"
    _rs_sourced="$_rs_sourced
$1"
}

# What the configured build read (scene/dependencies.py), with the scripts it sourced: printed, or with
# --into DIR written there as dependency lists.
render_scene_dependencies() {
    render_scene_source "$_rs_launcher/../scripts/lib/python.sh"
    _rs_python=$(find_python) || return 1
    _rs_scripts=$(printf '%s\n' "$0" "$_rs_tools/render/render_scene.sh" "$_rs_sourced" | LC_ALL=C sort -u)
    set -- "$@"
    _rs_ifs=$IFS
    IFS='
'
    for _rs_read in $_rs_scripts; do
        set -- "$@" "$(to_native "$_rs_read")"
    done
    IFS=$_rs_ifs
    "$_rs_python" "$(to_native "$_rs_tools/render/scene/dependencies.py")" "$(to_native "$_rs_build")" "$@"
}

render_scene_render() {
    _rs_log="$scene_out_dir/render.log"
    _rs_new="$scene_out_dir/baseline.new"
    : > "$_rs_new"
    echo "$scene_renders" | {
        while IFS= read -r _rs_line; do
            [ -n "$_rs_line" ] || continue
            _rs_label=${_rs_line%%|*}
            _rs_tail=${_rs_line#*|}
            _rs_args=${_rs_tail%%|*}
            _rs_tail=${_rs_tail#*|}
            _rs_want=${_rs_tail%%|*}
            _rs_pin_this="$scene_pin"
            _rs_no_packs=""
            _rs_crop=""
            _rs_flags=${_rs_tail#"$_rs_want"}
            while [ -n "$_rs_flags" ]; do
                _rs_flags=${_rs_flags#|}
                _rs_flag=${_rs_flags%%|*}
                _rs_flags=${_rs_flags#"$_rs_flag"}
                case "$_rs_flag" in
                    nopin) _rs_pin_this=0 ;;
                    nopacks) _rs_no_packs="$scene_out_dir/no-packs" && mkdir -p "$_rs_no_packs" ;;
                    crop) _rs_crop="--crop" ;;
                    *)
                        echo "FAIL $scene_name/$_rs_label: unknown render flag '$_rs_flag'" >&2
                        exit 1
                        ;;
                esac
            done
            _rs_path="$scene_out_dir/$_rs_label.bmp"
            _rs_video_args=""
            if [ "$_rs_video" = 1 ]; then
                _rs_video_args="--video $scene_out_dir/$_rs_label.avi"
            fi

            # shellcheck disable=SC2086
            if ! (
                [ -z "$_rs_no_packs" ] || export AUTANA_ASSET_DIR="$_rs_no_packs"
                exec "$_rs_bin" $_rs_args $_rs_crop -o "$_rs_path" $_rs_video_args
            ) 2> "$_rs_log"; then
                cat "$_rs_log" >&2
                echo "FAIL $scene_name/$_rs_label: the renderer exited non-zero" >&2
                exit 1
            fi
            cp "$_rs_log" "$scene_out_dir/$_rs_label.log"
            _rs_said=$(sed -n 's/^RENDER [^ ]* \([0-9]*x[0-9]*\).*/\1/p' "$_rs_log")
            if [ -n "$_rs_crop" ] && [ -n "$_rs_said" ] &&
                [ "${_rs_said%x*}" -le "${_rs_want%x*}" ] && [ "${_rs_said#*x}" -le "${_rs_want#*x}" ]; then
                _rs_want=$_rs_said
            fi
            if [ "$_rs_said" != "$_rs_want" ]; then
                echo "FAIL $scene_name/$_rs_label: wrote ${_rs_said:-nothing}, declared $_rs_want" >&2
                exit 1
            fi
            # Every render is judged by the frame watch (render_watch.h);
            # one that says nothing about it was not.
            _rs_judged=$(sed -n 's/^FRAME_WATCH judged \([0-9]*\) frames.*/\1/p' "$_rs_log")
            if [ -z "$_rs_judged" ] || [ "$_rs_judged" -eq 0 ]; then
                echo "FAIL $scene_name/$_rs_label: the frame watch judged no frames" >&2
                exit 1
            fi
            echo "watched $scene_name/$_rs_label: $_rs_judged frames judged, none repeating"
            _rs_hash=$(render_scene_sha256 "$_rs_path")
            if [ "$_rs_pin_this" = 1 ]; then
                printf '%s %s\n' "$_rs_label" "$_rs_hash" >> "$_rs_new"
            fi

            _rs_pinned=""
            if [ "$_rs_pin_this" = 1 ] && [ -f "$scene_baseline" ]; then
                _rs_pinned=$(awk -v l="$_rs_label" '$1 == l { print $2 }' "$scene_baseline")
            fi
            if [ "$_rs_pin_this" != 1 ]; then
                echo "ok $scene_name/$_rs_label $_rs_want -> $_rs_path (size only, not pinned)"
            elif [ -z "$_rs_hash" ]; then
                echo "ok $scene_name/$_rs_label $_rs_want -> $_rs_path (no sha256 tool; not checked)"
            elif [ -z "$_rs_pinned" ]; then
                echo "ok $scene_name/$_rs_label $_rs_want -> $_rs_path (not pinned)"
            elif [ "$_rs_pinned" != "$_rs_hash" ] && [ "$_rs_repin" = 1 ]; then
                echo "ok $scene_name/$_rs_label $_rs_want -> $_rs_path (changed; re-pinning)"
            elif [ "$_rs_pinned" != "$_rs_hash" ]; then
                echo "FAIL $scene_name/$_rs_label: the pixels changed" >&2
                echo "  pinned $_rs_pinned" >&2
                echo "  now    $_rs_hash" >&2
                echo "  Look at $_rs_path. If the change is wanted, re-pin with" >&2
                echo "  $0 --update-baseline" >&2
                exit 1
            else
                echo "ok $scene_name/$_rs_label $_rs_want -> $_rs_path (pinned)"
            fi
        done
    } || { rm -f "$_rs_new"; return 1; }
    rm -f "$_rs_log"

    if [ "$_rs_repin" = 1 ] && [ "$scene_pin" != 1 ]; then
        echo "$scene_name declares scene_pin=0; nothing to re-pin"
    elif [ "$_rs_repin" = 1 ]; then
        # The command as it would be typed from the repository root, not as
        # this machine spells it: an absolute path here would differ per
        # checkout and churn the file.
        _rs_root=$(dirname "$_rs_launcher")
        _rs_self=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/$(basename "$0")
        {
            echo "# What the $scene_name scene's renders hash to, one per line."
            echo "# Re-pinned deliberately, after looking at the images:"
            echo "#     ./${_rs_self#"$_rs_root"/} --update-baseline"
            cat "$_rs_new"
        } > "$scene_baseline"
        echo "re-pinned $scene_baseline"
    fi
    rm -f "$_rs_new"

    # A .png beside each BMP when Python and Pillow happen to be installed.
    # Neither is a dependency, and nothing here installs one.
    # shellcheck source=../../../scripts/lib/python.sh
    . "$_rs_launcher/../scripts/lib/python.sh"
    . "$_rs_launcher/../scripts/lib/native_path.sh"
    if _rs_python=$(find_python 2> /dev/null); then
        "$_rs_python" "$(to_native "$_rs_tools/render/render_png.py")" \
            "$(to_native "$scene_out_dir")" || return 1
    fi
}
