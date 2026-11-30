#include "suites.h"
#ifdef DEVICE_BUILD
#include <stdio.h>
#include <string.h>
#include "apps/render_lab/capybara_content.h"
#include "apps/render_lab/render_lab.h"
#include "apps/render_lab/render_lab_view.h"
#include "apps/render_lab/tests/skin_perf_log.h"
#include "core/job.h"
#include "core/memory.h"
#include "core/timing.h"
#include "esp_cpu.h"
#include "esp_log.h"
#include "frame/test_frame.h"
#include "gfx/gfx.h"
#include "lab/lab_scene.h"
#include "lab/test/lab_perf_quarters.h"
#include "lab/test/lab_test.h"
#include "math/scalar/units.h"
#include "perf_budget.h"
#include "render/context/render_context.h"
#include "render/r3d_span_internal.h"
#include "scene/animator/animator.h"
#include "scene/renderer/renderer.h"
#include "scene/scene_internal.h"
#include "testkit/bench.h"
#include "testkit/cleanup.h"
#include "unity.h"

#define PERF_SAMPLES 100

static const char* TAG = "capybara_perf";

typedef struct {
    lab_test_t saved;
    entity_t scene;
    entity_t subject;
    scene_t* columns;        /* the scene's columns, which the stage timings call into */
    scene_row_t subject_row; /* the subject's row in them */
    int32_t elapsed_us[PERF_SAMPLES];
    int32_t render_us[PERF_SAMPLES];
    int32_t cpu_cycles[PERF_SAMPLES];
    void* positions;
    size_t position_bytes;
    char command[ASSET_NAME_MAX];
    bench_stats_t playing_render, paused_render, playing, paused;
    raster_split_t split;
    int64_t stage_means[R3D_SPAN_STOP_AFTER_CARRY + 1];
} fixture_t;

static fixture_t* active;

static void
heap_report(const char* phase) {
    ESP_LOGI(TAG, SKIN_PERF_PREFIX " phase=%s internal_free=%u internal_largest=%u", phase,
             (unsigned)memory_free_bytes(MEMORY_INTERNAL), (unsigned)memory_largest_block(MEMORY_INTERNAL));
}

static void
release_fixture(void) {
    lab_test_exit(&active->saved);
    memory_free(active->positions);
    memory_free(active);
    active = NULL;
}

static fixture_t*
fixture(void) {
    active = memory_alloc(sizeof *active, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(active);
    *active = (fixture_t){0};
    heap_report(SKIN_PERF_PHASE_BEFORE_ENTER);
    lab_test_enter(&active->saved, &render_lab, scene_capybara.key);
    suite_set_test_cleanup(release_fixture);
    active->scene = lab_test_loaded_scene(CAPYBARA_SCENE);
    TEST_ASSERT_FALSE(handle_is_none(active->scene));
    active->subject = entity_find(active->scene, name_hash(CAPYBARA_SUBJECT));
    TEST_ASSERT_FALSE(handle_is_none(active->subject));
    active->columns = scene_entity_row(active->subject, &active->subject_row);
    TEST_ASSERT_NOT_NULL(active->columns);
    const r3d_lit_mesh_t* mesh = renderer_mesh(active->subject);
    TEST_ASSERT_NOT_NULL(mesh);
    TEST_ASSERT_GREATER_THAN_INT(0, mesh->vertex_count);
    heap_report(SKIN_PERF_PHASE_LOADED);
    active->position_bytes = (size_t)mesh->vertex_count * sizeof *mesh->positions;
    active->positions = memory_alloc(active->position_bytes, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(active->positions);
    TEST_ASSERT_NOT_NULL(app_render_lab.console);
    return active;
}

static __attribute__((noinline)) void
assert_skin_changes(fixture_t* f) {
    const r3d_lit_mesh_t* mesh = renderer_mesh(f->subject);
    memcpy(f->positions, mesh->positions, f->position_bytes);
    lab_test_frame(false, NULL);
    TEST_ASSERT_NOT_EQUAL(0, memcmp(f->positions, mesh->positions, f->position_bytes));
}

static void
test_console_gallop_blends_and_skins(void) {
    fixture_t* f = fixture();
    lab_test_frame(false, NULL);
    char command[ASSET_NAME_MAX];
    TEST_ASSERT_TRUE(snprintf(command, sizeof command, CAPYBARA_CLIP_COMMAND, CAPYBARA_CLIP_BLEND_MS) >= 0);
    TEST_ASSERT_TRUE(app_render_lab.console->handle(command));
    const scene_animator_t* a = &f->columns->animators[f->subject_row];
    TEST_ASSERT_EQUAL_UINT32(CAPYBARA_CLIP_BLEND_MS, a->layer.blend_ms);
    TEST_ASSERT_EQUAL_STRING("gallop", animator_clip_name(f->subject, a->layer.current.clip));
    lab_test_frame(false, NULL);
    TEST_ASSERT_EQUAL_UINT32(LAB_TEST_FRAME_MS, a->layer.blended_ms);
    TEST_ASSERT_LESS_THAN_UINT32(CAPYBARA_CLIP_BLEND_MS, a->layer.blended_ms);
    for (int i = 0; i <= CAPYBARA_CLIP_BLEND_MS / LAB_TEST_FRAME_MS; i++) {
        lab_test_frame(false, NULL);
    }
    TEST_ASSERT_EQUAL_UINT32(CAPYBARA_CLIP_BLEND_MS, a->layer.blended_ms);
    TEST_ASSERT_EQUAL_STRING("gallop", animator_clip_name(f->subject, a->layer.current.clip));
    assert_skin_changes(f);
}

typedef struct {
    scene_t* scene;
    int first;
    int count;
} range_t;

static void
skin_slice(void* ctx) {
    const range_t* r = ctx;
    scene_skin_range(r->scene, r->first, r->count);
}

static void
animate_slice(void* ctx) {
    const range_t* r = ctx;
    scene_animate_range(r->scene, r->first, r->count, LAB_TEST_FRAME_MS,
                        &render_context_settings(render_context_main())->anim);
}

static void
step(void* ctx) {
    const range_t* r = ctx;
    scene_animation_step(r->scene, LAB_TEST_FRAME_MS);
}

static __attribute__((noinline)) void
report_stage(fixture_t* f, const char* stage, job_fn_t fn, int count, bool split, const char* cores) {
    const int half = count / 2;
    range_t a = {f->columns, 0, split ? half : count};
    range_t b = {f->columns, half, count - half};
    _Static_assert(sizeof a <= JOB_CTX_MAX, "perf range fits worker context");
    int worker_samples = 0;
    for (int i = -1; i < PERF_SAMPLES; i++) {
        scene_animation_step(f->columns, LAB_TEST_FRAME_MS);
        const int64_t start_us = timing_now_us();
        const uint32_t start_cycles = esp_cpu_get_cycle_count();
        bool dispatched = false;
        if (split && half > 0) {
            dispatched = job_run_split(fn, &a, &b, sizeof a);
        } else {
            fn(&a);
        }
        const uint32_t cycles = esp_cpu_get_cycle_count() - start_cycles;
        const int64_t us = timing_now_us() - start_us;
        if (i >= 0) {
            worker_samples += dispatched;
            f->elapsed_us[i] = (int32_t)us;
            f->cpu_cycles[i] = (int32_t)cycles;
        }
    }
    const bench_stats_t us = bench_stats_compute(f->elapsed_us, PERF_SAMPLES);
    const bench_stats_t cycles = bench_stats_compute(f->cpu_cycles, PERF_SAMPLES);
    const int vertices = renderer_mesh(f->subject)->vertex_count;
    const scene_skinned_renderer_t* skin = &f->columns->skinned_renderers[f->subject_row];
    TEST_ASSERT_GREATER_THAN_INT64(0, us.avg);
    if (strcmp(stage, SKIN_PERF_STAGE_SKIN) == 0) {
        const int64_t goal_us = (int64_t)vertices * SKIN_PERF_BUDGET_NS_PER_VERTEX / MATH_NS_PER_US;
        char name[sizeof("skin " SKIN_PERF_CORES_UNKNOWN " core(s)")];
        const int length = snprintf(name, sizeof name, "skin %s core(s)", cores);
        TEST_ASSERT_TRUE(length > 0 && (size_t)length < sizeof name);
        (void)perf_goal(name, us.avg, goal_us);
    }
    ESP_LOGI(TAG,
             SKIN_PERF_PREFIX " stage=%s cores=%s worker_samples=%d samples=%d vertices=%d" SKIN_PERF_SETUP_FORMAT
                              " mean_us=%lld p95_us=%lld "
                              "us_per_vertex=%.3f "
                              "cycles_per_vertex=%.3f",
             stage, cores, worker_samples, PERF_SAMPLES, vertices,
             f->columns->animators[f->subject_row].skeleton.joint_count, skin->skin.influences, skin->light_mode,
             f->columns->light_count, (long long)us.avg, (long long)us.p95, (double)us.avg / vertices,
             (double)cycles.avg / vertices);
}

static bench_stats_t
frame_cost(fixture_t* f, bool paused, bench_stats_t* render_stats, const char* quarter) {
    const int joints = f->columns->animators[f->subject_row].skeleton.joint_count;
    (void)animator_set_paused(f->subject, ANIMATOR_CURRENT, paused);
    (void)animator_set_paused(f->subject, ANIMATOR_PREVIOUS, paused);
    for (int i = -1; i < PERF_SAMPLES; i++) {
        const int64_t start = timing_now_us();
        const int64_t render_us = lab_test_frame(false, NULL);
        if (i >= 0) {
            f->render_us[i] = (int32_t)render_us;
            f->elapsed_us[i] = (int32_t)(timing_now_us() - start);
        }
    }
    *render_stats = bench_stats_compute(f->render_us, PERF_SAMPLES);
    ESP_LOGI(TAG,
             SKIN_PERF_PREFIX " stage=" SKIN_PERF_STAGE_RENDER
                              " paused=%d samples=%d joints=%d mean_us=%lld p95_us=%lld" LAB_PERF_QUARTER_FORMAT,
             paused, PERF_SAMPLES, joints, (long long)render_stats->avg, (long long)render_stats->p95, quarter);
    const bench_stats_t stats = bench_stats_compute(f->elapsed_us, PERF_SAMPLES);
    TEST_ASSERT_GREATER_THAN_INT64(0, stats.avg);
    ESP_LOGI(TAG,
             SKIN_PERF_PREFIX " stage=" SKIN_PERF_STAGE_FRAME
                              " paused=%d samples=%d joints=%d mean_us=%lld p95_us=%lld" LAB_PERF_QUARTER_FORMAT,
             paused, PERF_SAMPLES, joints, (long long)stats.avg, (long long)stats.p95, quarter);
    return stats;
}

static __attribute__((noinline)) void
sample_stage_split(fixture_t* f, render_context_t* context) {
    for (int i = -1; i < PERF_SAMPLES; i++) {
        context->split = f->split;
        const int64_t us = lab_test_frame(false, NULL);
        if (i >= 0) {
            f->render_us[i] = (int32_t)us;
        }
    }
}

static __attribute__((noinline)) void
log_split_totals(const fixture_t* f, const char* quarter) {
    ESP_LOGI(TAG,
             "stage_split: capybara both cores us/frame to_setup %lld edges %lld carry %lld fill "
             "%lld" LAB_PERF_QUARTER_FORMAT,
             (long long)f->stage_means[1], (long long)(f->stage_means[2] - f->stage_means[1]),
             (long long)(f->stage_means[3] - f->stage_means[2]), (long long)(f->stage_means[0] - f->stage_means[3]),
             quarter);
}

/* The paused frame's render with the span stopped after each stage
 * (r3d_span_stop_after; 0 runs every stage), both cores: the differences
 * are the rows, the attribute carry and the fill; the first stop also
 * holds everything outside the draw. */
static __attribute__((noinline)) void
report_stage_split(fixture_t* f, const char* quarter) {
    static const char* const names[4] = {"whole", "setup", "edges", "carry"};
    (void)animator_set_paused(f->subject, ANIMATOR_CURRENT, true);
    (void)animator_set_paused(f->subject, ANIMATOR_PREVIOUS, true);
    render_context_t* context = render_context_main();
    f->split = context->split;
    for (int stop = 0; stop <= 3; stop++) {
        r3d_span_stop_after = stop;
        sample_stage_split(f, context);
        r3d_span_stop_after = 0;
        f->stage_means[stop] = bench_stats_compute(f->render_us, PERF_SAMPLES).avg;
        ESP_LOGI(TAG, "stage_split: capybara stop=%s render mean_us=%lld" LAB_PERF_QUARTER_FORMAT, names[stop],
                 (long long)f->stage_means[stop], quarter);
    }
    context->split = f->split;
    log_split_totals(f, quarter);
}

static void
test_animation_and_frame_cost(void) {
    fixture_t* f = fixture();
    TEST_ASSERT_TRUE(snprintf(f->command, sizeof f->command, CAPYBARA_CLIP_COMMAND, CAPYBARA_CLIP_CUT_MS) >= 0);
    TEST_ASSERT_TRUE(app_render_lab.console->handle(f->command));
    assert_skin_changes(f);
    heap_report(SKIN_PERF_PHASE_PLAYING);
    const int clusters = renderer_mesh(f->subject)->cluster_count;
    TEST_ASSERT_GREATER_THAN_INT(0, clusters);
    report_stage(f, SKIN_PERF_STAGE_SKIN, skin_slice, clusters, false, SKIN_PERF_CORES_ONE);
    report_stage(f, SKIN_PERF_STAGE_SKIN, skin_slice, clusters, true, SKIN_PERF_CORES_TWO);
    report_stage(f, SKIN_PERF_STAGE_ANIMATE, animate_slice, f->columns->staged_count, false, SKIN_PERF_CORES_ONE);
    report_stage(f, SKIN_PERF_STAGE_ANIMATE, animate_slice, f->columns->staged_count, true, SKIN_PERF_CORES_TWO);
    report_stage(f, SKIN_PERF_STAGE_ANIMATION_STEP, step, 1, false, SKIN_PERF_CORES_UNKNOWN);
    for (size_t q = 0; q < LAB_PERF_QUARTER_COUNT; q++) {
        const lab_perf_quarter_t* quarter = &lab_perf_quarters[q];
        const resolution_step_t size = render_lab_render_size(GFX_WIDTH, GFX_HEIGHT);
        ESP_LOGI(TAG, "raster=%dx%d present=%d" LAB_PERF_QUARTER_FORMAT, size.width, size.height,
                 lab_view_present(&render_lab_view_tunables), quarter->name);
        test_hold_quarter(quarter->quarter);
        f->playing = frame_cost(f, false, &f->playing_render, quarter->name);
        f->paused = frame_cost(f, true, &f->paused_render, quarter->name);
        report_stage_split(f, quarter->name);
        const int joints = f->columns->animators[f->subject_row].skeleton.joint_count;
        ESP_LOGI(TAG,
                 SKIN_PERF_PREFIX " stage=" SKIN_PERF_STAGE_RENDER_DELTA
                                  " joints=%d mean_us=%lld p95_us=%lld" LAB_PERF_QUARTER_FORMAT,
                 joints, (long long)(f->playing_render.avg - f->paused_render.avg),
                 (long long)(f->playing_render.p95 - f->paused_render.p95), quarter->name);
        ESP_LOGI(TAG,
                 SKIN_PERF_PREFIX " stage=" SKIN_PERF_STAGE_FRAME_DELTA
                                  " joints=%d mean_us=%lld p95_us=%lld" LAB_PERF_QUARTER_FORMAT,
                 joints, (long long)(f->playing.avg - f->paused.avg), (long long)(f->playing.p95 - f->paused.p95),
                 quarter->name);
    }
}
#endif

#ifdef DEVICE_BUILD
void
run_capybara_perf_suite(void) {
    RUN_TEST(test_console_gallop_blends_and_skins);
    RUN_TEST(test_animation_and_frame_cost);
}
#endif

SUITE_DEVICE_ONLY(run_capybara_perf_suite, "measures animation and frame time on device");
