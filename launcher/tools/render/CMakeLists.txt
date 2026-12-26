cmake_minimum_required(VERSION 3.21...3.31)
project(autana_render_host LANGUAGES C)

include("${CMAKE_CURRENT_LIST_DIR}/engine_sources.cmake")

# The engine with no main() and no hooks: what a host build of the firmware
# drawing code links. render_host_panel.c is the panel and its capture hooks,
# which a host program has none of; the host tests, which read the source list
# rather than link this target, define their own.
add_library(render_engine INTERFACE)
add_library(autana::render_engine ALIAS render_engine)
target_sources(render_engine INTERFACE ${render_engine_sources} "${CMAKE_CURRENT_LIST_DIR}/render_host_panel.c")
target_include_directories(render_engine INTERFACE
    "${launcher}/../third_party/tlsf" "${launcher}/../third_party/tlsf/include"
    "${launcher}/main" "${board_include_dir}" "${launcher}/components/microui/include"
    "${launcher}/test" "${launcher}/test/stubs")
set(host_profile "$ENV{DEVICE_PROFILE}")
if(NOT host_profile)
    set(host_profile esp32s3)
endif()
file(STRINGS "${launcher}/tools/device/device_profiles/${host_profile}.sh" host_psram REGEX "^DP_PSRAM_BYTES=")
string(REPLACE "DP_PSRAM_BYTES=" "" host_psram "${host_psram}")
target_compile_definitions(render_engine INTERFACE APP_ARENA_HOST_PSRAM_BYTES=${host_psram})
target_compile_options(render_engine INTERFACE -ffp-contract=off)
if(NOT WIN32)
    target_link_libraries(render_engine INTERFACE m)
endif()

add_library(render_host_core INTERFACE)
add_library(autana::render_host_core ALIAS render_host_core)
target_sources(render_host_core INTERFACE
    "${CMAKE_CURRENT_LIST_DIR}/render_host.c"
    "${CMAKE_CURRENT_LIST_DIR}/../anim/camera_poses.c"
    "${CMAKE_CURRENT_LIST_DIR}/render_video.c"
    "${CMAKE_CURRENT_LIST_DIR}/render_watch.c")
target_include_directories(render_host_core INTERFACE "${CMAKE_CURRENT_LIST_DIR}")
target_link_libraries(render_host_core INTERFACE autana::render_engine)
foreach(allocation malloc calloc realloc free)
    target_link_options(render_host_core INTERFACE "-Wl,--wrap=${allocation}")
endforeach()

add_compile_options(-ffp-contract=off)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
file(GLOB package_lists CONFIGURE_DEPENDS "${launcher}/packages/*/CMakeLists.txt")
set(launcher_packages "")
foreach(package_list IN LISTS package_lists)
    get_filename_component(package_dir "${package_list}" DIRECTORY)
    get_filename_component(package "${package_dir}" NAME)
    if(NOT TARGET ${package})
        add_subdirectory("${package_dir}" "${CMAKE_BINARY_DIR}/packages/${package}")
    endif()
    get_directory_property(package_test_only DIRECTORY "${package_dir}" DEFINITION ${package}_test_only)
    if(NOT package_test_only)
        list(APPEND launcher_packages ${package})
    endif()
endforeach()
target_link_libraries(render_engine INTERFACE ${launcher_packages})

# The renderer and its scene shell, which asks display_quarter_now (display/display.h):
# render_host_quarter.c answers with the run's quarter. A render_host_core consumer
# defines its own.
add_library(render_host INTERFACE)
add_library(autana::render_host ALIAS render_host)
target_sources(render_host INTERFACE ${renderer_sources} "${CMAKE_CURRENT_LIST_DIR}/render_counts.c"
    "${CMAKE_CURRENT_LIST_DIR}/render_host_settings.c" "${CMAKE_CURRENT_LIST_DIR}/render_host_quarter.c"
    "${CMAKE_CURRENT_LIST_DIR}/edit/director_edit.c")
target_link_libraries(render_host INTERFACE autana::render_host_core)

# The scene-file provider, scene_provider (scene_viewer.c), for a consumer
# drawing a .scene.toml; tunables stay settable while it runs.
add_library(scene_provider INTERFACE)
add_library(autana::scene_provider ALIAS scene_provider)
target_sources(scene_provider INTERFACE "${CMAKE_CURRENT_LIST_DIR}/scene_viewer.c")
target_compile_definitions(scene_provider INTERFACE TUNE_HOT_LIVE=1)
target_link_libraries(scene_provider INTERFACE autana::render_host)

add_library(stream_provider INTERFACE)
add_library(autana::stream_provider ALIAS stream_provider)
target_sources(stream_provider INTERFACE "${CMAKE_CURRENT_LIST_DIR}/stream/stream_provider.c")
target_compile_definitions(stream_provider INTERFACE TUNE_HOT_LIVE=1)
target_link_libraries(stream_provider INTERFACE autana::render_host)

# Keep the frame watch's allocator wrapping within the host library.
add_library(autana_render SHARED EXCLUDE_FROM_ALL render_library.c)
target_link_libraries(autana_render PRIVATE autana::scene_provider autana::stream_provider)
target_compile_options(autana_render PRIVATE -Werror=incompatible-pointer-types)
target_include_directories(autana_render PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
set_target_properties(autana_render PROPERTIES PREFIX "" C_VISIBILITY_PRESET hidden)
if(WIN32)
    target_link_options(autana_render PRIVATE -static)
else()
    target_link_options(autana_render PRIVATE "-Wl,--exclude-libs,ALL")
endif()

file(GLOB_RECURSE format_headers CONFIGURE_DEPENDS "${launcher}/main/*.h")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${format_headers})
set(rows "")
foreach(header IN LISTS format_headers)
    file(STRINGS "${header}" defines REGEX "^#define[ \t]+[A-Z0-9_]+_VERSION[ \t]+[0-9]+U?([ \t]|$)")
    foreach(define IN LISTS defines)
        string(REGEX MATCH "^#define[ \t]+([A-Z0-9_]+_VERSION)[ \t]+([0-9]+)" match "${define}")
        set(name "${CMAKE_MATCH_1}")
        set(version "${CMAKE_MATCH_2}")
        if(NOT name MATCHES "_AT_VERSION$|^ASSET_DIRECTORY_HEADER_VERSION$")
            string(APPEND rows "{\"${name}\", ${version}},\n")
        endif()
    endforeach()
endforeach()
file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/render_formats.inc" CONTENT "${rows}" @ONLY)

if(PROJECT_IS_TOP_LEVEL)
    add_executable(stream_render)
    target_compile_definitions(stream_render PRIVATE RENDER_HOST_PROVIDER=stream_provider)
    target_link_libraries(stream_render PRIVATE autana::stream_provider)
    add_library(render_host_check OBJECT)
    target_link_libraries(render_host_check PRIVATE autana::scene_provider)
    # A C++ consumer includes these headers inside extern "C".
    enable_language(CXX)
    add_library(render_host_cxx_check OBJECT "${CMAKE_CURRENT_LIST_DIR}/tests/render_host_cxx_check.cpp")
    target_include_directories(render_host_cxx_check SYSTEM PRIVATE
        $<TARGET_PROPERTY:autana::scene_provider,INTERFACE_INCLUDE_DIRECTORIES>)
    set_target_properties(render_host_cxx_check PROPERTIES CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON)
    enable_testing()
    add_executable(render_library_test tests/render_library_test.c)
    target_link_libraries(render_library_test PRIVATE autana_render)
    target_include_directories(render_library_test SYSTEM PRIVATE $<TARGET_PROPERTY:autana_render,INCLUDE_DIRECTORIES>)
    add_test(NAME render_library COMMAND render_library_test)
endif()
