cmake_minimum_required(VERSION 3.21)
project(stream_feed_tests LANGUAGES C)
# Every target under AddressSanitizer, where its realloc always moves: a read
# of stream bytes a later feed moved stops the probe.
option(STREAM_FEED_ASAN "Build the probe and its libraries with AddressSanitizer" OFF)
if(STREAM_FEED_ASAN)
    add_compile_options(-fsanitize=address -fno-omit-frame-pointer)
    add_link_options(-fsanitize=address)
endif()
add_subdirectory(../.. render)
add_executable(stream_feed_probe feed_probe.c)
# Both providers link into one program, as a host tool that opens scenes and streams does.
target_link_libraries(stream_feed_probe PRIVATE autana::stream_provider autana::scene_provider)
