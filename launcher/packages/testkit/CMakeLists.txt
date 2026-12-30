set(testkit_test_only TRUE)
set(testkit_requires math)

include("${CMAKE_CURRENT_LIST_DIR}/cmake/Package.cmake")
if(ESP_PLATFORM)
    idf_build_get_property(testkit_arch IDF_TARGET_ARCH)
    set(testkit_idf_requires unity esp_mm esp_timer esp_app_format heap esp_driver_usb_serial_jtag)
    if(testkit_arch STREQUAL "xtensa")
        list(APPEND testkit_idf_requires perfmon)
    endif()
    idf_component_register(SRCS ${testkit_harness} LDFRAGMENTS "linker.lf"
                           INCLUDE_DIRS "include" REQUIRES ${testkit_requires} ${testkit_idf_requires})
    return()
endif()

package_add_requires(${testkit_requires})

add_library(unity STATIC unity/unity.c)
target_include_directories(unity PUBLIC unity)
add_library(testkit STATIC ${testkit_harness})
target_include_directories(testkit PUBLIC include)
target_link_libraries(testkit PUBLIC unity ${testkit_requires})
add_library(testkit_runner OBJECT runner/host_main.c runner/lifecycle.c)
target_link_libraries(testkit_runner PUBLIC testkit)

set_target_properties(testkit testkit_runner unity PROPERTIES
                      C_STANDARD 11 C_STANDARD_REQUIRED YES C_EXTENSIONS NO)
foreach(target testkit testkit_runner)
    target_compile_options(${target} PRIVATE -Wall -Wextra -Werror -Werror=vla
                           -ffp-contract=off -Wno-unused-parameter)
endforeach()
