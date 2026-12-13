#include "apps/render_lab/tests/render_lab_test.h"
#ifdef DEVICE_BUILD
#include <stdio.h>
#include "apps/render_lab/render_lab.h"
#include "apps/render_lab/render_lab_dynres.h"
#include "apps/render_lab/render_lab_view.h"
#include "collections/strbuf.h"
#include "core/memory.h"
#include "core/tune.h"
#include "esp_log.h"
#include "frame/test_frame.h"
#include "frame_profile.h"
#include "gfx/gfx.h"
#include "lab/test/lab_perf_quarters.h"
#include "profile/frame_cost.h"
#include "render/context/render_context.h"
#include "render/view/raster_cull_view.h"
#include "scene/animator/animator.h"
#include "scene/director/director.h"
#include "testkit/cleanup.h"
#include "unity.h"

const char*
render_lab_test_step_name(int step) {
    static char name[sizeof "-2147483648x-2147483648"];
    const resolution_step_t size = render_lab_ladder[step];
    (void)snprintf(name, sizeof name, "%dx%d", size.width, size.height);
    return name;
}

void
render_lab_test_show_view(int view) {
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render_lab, view), view));
    render_context_set_debug_view(render_context_main(), view);
    TEST_ASSERT_EQUAL_INT(view, render_context_main()->debug_view);
}

/* A replayed pose's log line parts, too big for the stack its draws run on. */
typedef struct {
    raster_cull_frame_t frame;
    int64_t sums[RENDER_LAB_TEST_COUNTS];
    char counts[RENDER_LAB_TEST_COUNTS_MAX];
    char report[FRAME_COST_REPORT_MAX];
} pose_line_t;

static pose_line_t* pose_line;

static void
release_pose_line(void) {
    memory_free(pose_line);
    pose_line = NULL;
}

static void
add_frame_counts(int64_t sums[RENDER_LAB_TEST_COUNTS], raster_cull_frame_t* f) {
    const raster_t* raster = &render_context_main()->raster;
    raster_cull_frame_compose(f, raster, gfx_half_picture() != NULL);
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, f->counts.nodes_visited, "the cull view did not draw");
    int i = 0;
#define ADD_COUNT(name, member) sums[i++] += f->member;
    RASTER_CULL_FRAME_FIELDS(ADD_COUNT)
}

/* In a frame of its own that is gone before the next draw. */
__attribute__((noinline)) void
render_lab_test_add_cull_counts(int64_t sums[RENDER_LAB_TEST_COUNTS]) {
    const raster_cull_t* cull = render_context_debug_view_state(render_context_main());
    TEST_ASSERT_NOT_NULL(cull);
    raster_cull_frame_t frame;
    raster_cull_frame(cull, &frame);
    add_frame_counts(sums, &frame);
}

void
render_lab_test_write_counts(const int64_t sums[RENDER_LAB_TEST_COUNTS], int frames, char* out, size_t size) {
    TEST_ASSERT_GREATER_THAN_INT(0, frames);
    strbuf_t line = strbuf_make(out, size);
    int i = 0;
#define COUNT_PAIR(name, member)                                                                                       \
    strbuf_appendf(&line, "%s" #name "=%lld", line.length == 0 ? "" : " ",                                             \
                   (long long)((sums[i++] + (frames / 2)) / frames));
    RASTER_CULL_FRAME_FIELDS(COUNT_PAIR)
}

/* The path's struct return slot must leave the stack before the replay draws. */
static __attribute__((noinline)) bool
replay_path_seeks_itself(void) {
    const lab_scene_t* current = lab_current(&render_lab);
    const lab_path_t path = current->path != NULL ? current->path() : (lab_path_t){0};
    return path.seek != NULL;
}

void
render_lab_test_replay_pose(const char* tag, entity_t entity, uint32_t duration_ms, int32_t path_ms, const char* row,
                            const char* quarter, const char* const* stages, int count, int64_t* stage_us,
                            uint32_t dt_ms, int draws, frame_laps_core_t* lap_window) {
#if FRAME_LAPS_ENABLED
    if (lap_window != NULL) {
        memcpy(lap_window, frame_laps_cores, sizeof frame_laps_cores);
    }
#else
    (void)lap_window;
#endif
    TEST_ASSERT_GREATER_THAN_INT(0, draws);
    suite_add_test_cleanup(release_pose_line);
    if (pose_line == NULL) {
        pose_line = memory_alloc(sizeof *pose_line, MEMORY_INTERNAL);
    }
    TEST_ASSERT_NOT_NULL(pose_line);
    pose_line_t* out = pose_line;
    if (replay_path_seeks_itself()) {
        TEST_ASSERT_TRUE(lab_seek_path(&render_lab, (uint32_t)path_ms));
    } else if (director_duration_ms(entity) != 0) {
        director_seek(entity, (uint32_t)path_ms % duration_ms);
    } else {
        TEST_ASSERT_TRUE(animator_seek(entity, ANIMATOR_CURRENT, (uint32_t)path_ms % duration_ms));
    }
    render_lab_test_show_view(render_context_debug_view_named("cull"));
    (void)lab_test_frame_dt(0, false, NULL);
    memset(out->sums, 0, sizeof out->sums);
    const raster_cull_t* cull = render_context_debug_view_state(render_context_main());
    TEST_ASSERT_NOT_NULL(cull);
    raster_cull_frame(cull, &out->frame);
    render_lab_test_show_view(RENDER_DEBUG_VIEW_SHADED);
    (void)lab_test_frame_dt(0, false, NULL);
#if FRAME_LAPS_ENABLED
    if (lap_window != NULL) {
        memcpy(frame_laps_cores, lap_window, sizeof frame_laps_cores);
    }
#endif
    frame_cost_take_clear(); /* forget whatever ran before */
    for (int i = 0; i < draws; i++) {
        (void)lab_test_frame_dt(dt_ms, false, NULL);
    }
    for (int i = 0; stage_us != NULL && i < count; i++) {
        stage_us[i] = frame_cost_take_mean_us(stages[i], draws);
    }
    (void)frame_cost_take_report(draws, out->report, sizeof out->report);
    add_frame_counts(out->sums, &out->frame);
    render_lab_test_write_counts(out->sums, 1, out->counts, sizeof out->counts);
    ESP_LOGI(tag, FRAME_PROFILE_REPLAY LAB_PERF_QUARTER_FORMAT, row, (int)path_ms, out->counts, out->report, quarter);
    release_pose_line();
}

#endif
