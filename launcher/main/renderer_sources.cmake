# The renderer's sources: every .c below these folders of main/, so a file
# added to one is built everywhere the renderer is. Included by
# CMakeLists.txt and, for host builds, tools/render/engine_sources.cmake.
# Sets renderer_sources and defines launcher_glob.

include("${CMAKE_CURRENT_LIST_DIR}/../packages/testkit/cmake/Package.cmake")

set(renderer_sources "")
foreach(renderer_folder render scene anim)
    launcher_glob(renderer_folder_sources "${CMAKE_CURRENT_LIST_DIR}/${renderer_folder}/*.c")
    list(APPEND renderer_sources ${renderer_folder_sources})
endforeach()
list(SORT renderer_sources)
