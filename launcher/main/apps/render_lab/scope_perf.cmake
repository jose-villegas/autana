# Appended to perf_scope_srcs: every source a perf-scoped image links.
list(APPEND perf_scope_srcs
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_sponza_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_capybara_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_render_lab_frame_profile.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_raster_scale_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_layout_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_cull_cost.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_water_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_herd_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_partial_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_ui_cost_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_stress_perf.c"
    "${CMAKE_CURRENT_LIST_DIR}/tests/suite_framegen_perf.c"
)
