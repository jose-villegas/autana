cmake_minimum_required(VERSION 3.21)
set(COMPONENTS main vfs)
set(EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/.." "${CMAKE_CURRENT_LIST_DIR}/../../testkit")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
# Match the launcher's rounding for separate multiplications and additions.
idf_build_set_property(COMPILE_OPTIONS "-ffp-contract=off" APPEND)
project(math_test_app)
