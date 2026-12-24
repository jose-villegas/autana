/*
 * The frame-time profile of each fitted Sponza, Bistro and capybara scenario, on the
 * board only: every screen quarter against its pegged budget, and on request
 * every scenario, and Water's tour, at every dynamic-resolution ladder step.
 */

#include "suites.h"
#ifdef DEVICE_BUILD
#include <stdarg.h>
#include <stdio.h>
#include "apps/render_lab/baked_families.h"
#include "apps/render_lab/capybara_content.h"
#include "apps/render_lab/render_lab.h"
#include "apps/render_lab/render_lab_dynres.h"
#include "apps/render_lab/render_lab_view.h"
#include "apps/render_lab/scene_baked.h"
#include "apps/render_lab/scene_water.h"
#include "apps/render_lab/sponza_content.h"
#include "apps/render_lab/tests/render_lab_test.h"
#include "collections/strbuf.h"
#include "core/memory.h"
#include "core/timing.h"
#include "core/tune.h"
#include "esp_log.h"
#include "frame/test_frame.h"
#include "frame_profile.h"
#include "lab/lab_scene.h"
#include "lab/test/lab_perf_quarters.h"
#include "lab/test/lab_test.h"
#include "perf_budget.h"
#include "profile/frame_cost.h"
#include "render/context/render_context.h"
#include "render/view/raster_cull_view.h"
#include "scene/animator/animator.h"
#include "scene/director/director.h"
#include "testkit/cleanup.h"
#include "unity.h"

/* A capybara row: its take's name under the scene's, the view it is seen
 * from and how the gallop comes in. A cut times one gallop cycle; a blend
 * times only the blend, so every timed frame samples and mixes two clips. */
typedef struct {
    const char* row;
    const char* name;
    const char* view;
    int blend_ms;
} capybara_take_t;

typedef struct {
    const lab_scene_t* scene;
    const char* pack;
    const char* entity;
    const capybara_take_t* take;
    bool textured; /* render_lab.textures on: its row and take read TEXTURED_TAKE */
    perf_budget_t quarters[LAB_PERF_QUARTER_COUNT];
} profile_scenario_t;

static const capybara_take_t capybara_home = {CAPYBARA_SCENE, CAPYBARA_VIEW_HOME, CAPYBARA_VIEW_HOME,
                                              CAPYBARA_CLIP_CUT_MS};
static const capybara_take_t capybara_close = {"capybara-close", CAPYBARA_VIEW_CLOSE, CAPYBARA_VIEW_CLOSE,
                                               CAPYBARA_CLIP_CUT_MS};
static const capybara_take_t capybara_blend = {"capybara-blend", "blend", CAPYBARA_VIEW_HOME, CAPYBARA_CLIP_BLEND_MS};

/* A capybara scenario: its take and budgets. */
#define CAPYBARA_ROW(take, ...) {&scene_capybara, CAPYBARA_SCENE, CAPYBARA_SUBJECT, &(take), false, __VA_ARGS__}

/* Worst of a perf-scoped 5-seed capture on A308, 20E8 and 2124, + 1%; per
 * quarter, portrait then landscape. Bistro's p95 ceilings are from a capture
 * with render_lab.curves on, on 2124 and 20E8. Textured Sponza is not pegged
 * yet (0: measured, never failed). The table's order is the docs' row order. */
static const profile_scenario_t profile_scenarios[] = {
    {.scene = &scene_sponza, .quarters = {{48826, 60160}, {46066, 56159}}},
    {.scene = &scene_sponza, .textured = true, .quarters = {{0, 0}, {0, 0}}},
    CAPYBARA_ROW(capybara_home, {{20845, 21185}, {21592, 22018}}),
    CAPYBARA_ROW(capybara_close, {{22561, 23064}, {23551, 23948}}),
    CAPYBARA_ROW(capybara_blend, {{21149, 22049}, {21812, 22708}}),
    {&scene_bistro, BISTRO_SCENE, BISTRO_CAMERA, NULL, false, {{36375, 57719}, {38062, 56503}}},
    {&scene_bistro, BISTRO_SCENE, BISTRO_CAMERA, NULL, true, {{39282, 61236}, {41835, 60529}}},
};

/* Water's scripted tour, for the steps capture alone: its simulation cannot
 * seek, so it has no poses for the frame profile to replay. */
static const profile_scenario_t water_scenario = {.scene = &scene_water};

static const char* TAG = "render_lab_profile";

/* The row suffix and take of a scenario drawn with render_lab.textures on, as its baselines name them. */
#define TEXTURED_TAKE            "textures"

/* The steps capture: a line per FRAME_PROFILE_LINE_FRAMES frames of one
 * scenario at one ladder step, then each frame's whole:draw:upscale us and
 * triangles. Denser than real time would be on the slowest steps, so a
 * replay sees the load change at least as fast as a live frame would. */
#define DYNRES_STEPS_FRAME_DT_MS 50
#define DYNRES_STEPS_LINE        "dynres_steps: %s step=%d %dx%d dt=%dms first=%d n=%d"
#define DYNRES_STEPS_FRAME       " %d:%d:%d:%d"
/* The line's head with the longest key and numbers, and one frame's widest fields. */
#define DYNRES_STEPS_LINE_BYTES  (sizeof DYNRES_STEPS_LINE + 64)
#define DYNRES_STEPS_FRAME_BYTES sizeof(" -2147483648:-2147483648:-2147483648:-2147483648")

static lab_test_t saved;
static frame_profile_trace_t played; /* the row playing now, freed with the fixture */

/* The scenario and quarter the next test plays: one test each, so a row over its
 * ceiling does not stop the rows after it. */
static const profile_scenario_t* scenario;
static size_t quarter_index;

/* One console line, formatted, for the showing scene. */
static void
send(const char* format, ...) {
    char command[ASSET_NAME_MAX];
    va_list args;
    va_start(args, format);
    const int length = vsnprintf(command, sizeof command, format, args);
    va_end(args);
    TEST_ASSERT_TRUE(length > 0 && (size_t)length < sizeof command);
    TEST_ASSERT_TRUE(app_render_lab.console->handle(command));
}

static void
release_fixture(void) {
    frame_profile_trace_free(&played);
    render_lab_test_show_view(RENDER_DEBUG_VIEW_SHADED);
    TEST_ASSERT_TRUE(render_lab_textures_set_on(false));
    lab_test_exit(&saved);
}

/* The row the scenario reports as. */
static const char*
scenario_row(void) {
    static char textured_row[ASSET_NAME_MAX];
    if (scenario->take != NULL) {
        return scenario->take->row;
    }
    if (!scenario->textured) {
        return scenario->scene->key;
    }
    (void)snprintf(textured_row, sizeof textured_row, "%s-%s", scenario->scene->key, TEXTURED_TAKE);
    return textured_row;
}

static const char*
scenario_take(void) {
    return scenario->take != NULL ? scenario->take->name : scenario->textured ? TEXTURED_TAKE : NULL;
}

/* The scenario's path as the render lab shows it, in the current quarter, its clip from the start. */
typedef struct {
    entity_t scene;
    entity_t entity;
    uint32_t duration_ms;
} scenario_path_t;

/* The test's scenario, its playback and its played profile, freed by the
 * cleanup: on the heap, so the frames under the played and replayed draws
 * stay small. */
typedef struct {
    scenario_path_t path;
    frame_profile_scenario_t playback;
    frame_profile_t profile;
    int64_t remainder_us;
} profile_run_t;

/* report_path()'s heap, freed after a failed assertion too. */
static frame_profile_peak_t* peaks;

static void
release_report(void) {
    memory_free(peaks);
    peaks = NULL;
}

/* The played profile, its traced frames and peaks, then each replayed pose:
 * evenly along the path for the counts' curves, then every peak's. A frame
 * of its own, so the test's stays small under the played frames. */
static __attribute__((noinline)) void
report_path(const profile_run_t* state) {
    const scenario_path_t* path = &state->path;
    const frame_profile_t* p = &state->profile;
    const char* row = scenario_row();
    const char* quarter = lab_perf_quarters[quarter_index].name;
    frame_profile_log(TAG, row, p, quarter);
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, p->frames, "frame profile failed");
    /* The harness can repeat a case to check for leaks. */
    const int count = frame_profile_peaks(&played, NULL, 0);
    suite_add_test_cleanup(release_report);
    peaks = memory_alloc((size_t)count * sizeof *peaks, MEMORY_APP);
    TEST_ASSERT_NOT_NULL_MESSAGE(peaks, "frame peak allocation failed");
    TEST_ASSERT_EQUAL_INT(count, frame_profile_peaks(&played, peaks, count));
    frame_profile_log_trace(TAG, row, &played, peaks, count, quarter);
    for (int i = 0; i < FRAME_PROFILE_PATH_POSES; i++) {
        render_lab_test_replay_pose(TAG, path->entity, path->duration_ms,
                                    (int32_t)((int64_t)path->duration_ms * i / FRAME_PROFILE_PATH_POSES), row, quarter,
                                    NULL, 0, NULL, 0, FRAME_PROFILE_REPLAY_DRAWS, NULL);
    }
    for (int rank = 0; rank < count; rank++) {
        render_lab_test_replay_pose(TAG, path->entity, path->duration_ms, played.frame[peaks[rank].frame].path_ms, row,
                                    quarter, NULL, 0, NULL, 0, FRAME_PROFILE_REPLAY_DRAWS, NULL);
    }
    release_report();
}

/* Restarts the tour; its next frame refills the tank, so a capture's untimed
 * warm-up takes the refill. */
static scenario_path_t
start_water_tour(void) {
    const entity_t scene = lab_test_loaded_scene(scene_water.key);
    TEST_ASSERT_FALSE(handle_is_none(scene));
    send("water tour");
    return (scenario_path_t){scene, ENTITY_NONE, scene_water_tour_length_ms()};
}

static scenario_path_t
enter_scenario(void) {
    lab_test_enter(&saved, &render_lab, scenario->scene->key);
    suite_set_test_cleanup(release_fixture);
    test_hold_quarter(lab_perf_quarters[quarter_index].quarter);
    if (scenario == &water_scenario) {
        return start_water_tour();
    }
    entity_t scene = lab_test_loaded_scene(scenario->pack == NULL ? SPONZA_SCENE : scenario->pack);
    TEST_ASSERT_FALSE(handle_is_none(scene));
    const entity_t entity =
        entity_find(scene, name_hash(scenario->entity == NULL ? sponza_cameras[0] : scenario->entity));
    TEST_ASSERT_FALSE(handle_is_none(entity));
    if (scenario->textured) {
        TEST_ASSERT_TRUE(render_lab_textures_set_on(true));
        lab_test_frame(false, NULL); /* the frame that opens them, before any timed */
    }
    const capybara_take_t* take = scenario->take;
    if (take != NULL) {
        send(CAPYBARA_VIEW_COMMAND, take->view);
        TEST_ASSERT_TRUE(animator_seek(entity, ANIMATOR_CURRENT, 0));
        send(CAPYBARA_CLIP_COMMAND, take->blend_ms);
    }
    uint32_t duration_ms = director_duration_ms(entity);
    if (duration_ms != 0) {
        director_seek(entity, 0);
    } else {
        TEST_ASSERT_TRUE(animator_seek(entity, ANIMATOR_CURRENT, 0));
        const int clip = animator_current_clip(entity);
        duration_ms =
            take != NULL && take->blend_ms > 0 ? (uint32_t)take->blend_ms : animator_clip_duration_ms(entity, clip);
    }
    TEST_ASSERT_GREATER_THAN_UINT32(0, duration_ms);
    return (scenario_path_t){scene, entity, duration_ms};
}

/* The played profile against its budget, in a frame of its own for the same reason. */
static __attribute__((noinline)) void
judge_profile(const frame_profile_t* p) {
    lab_perf_budget(scenario_row(), &lab_perf_quarters[quarter_index], p->frame_us.avg, p->frame_us.p95,
                    &scenario->quarters[quarter_index], true);
}

static profile_run_t* run;

static void
release_run(void) {
    memory_free(run);
    run = NULL;
}

static void
test_real_time_frame_profile(void) {
    {
        const scenario_path_t path = enter_scenario(); /* it sets the cleanups afresh */
        suite_add_test_cleanup(release_run);
        run = memory_alloc(sizeof *run, MEMORY_INTERNAL);
        TEST_ASSERT_NOT_NULL(run);
        *run = (profile_run_t){.path = path, .playback = {scenario_row(), (int64_t)path.duration_ms * MATH_US_PER_MS}};
    }
    run->profile = frame_profile_play(&run->playback, lab_test_profile_frame, &run->remainder_us, &played);
    frame_profile_log_laps(TAG, scenario_row(), &run->profile, lab_perf_quarters[quarter_index].name);
    /* The peaks first: a row over its budget is the one they explain. */
    report_path(run);
    judge_profile(&run->profile);
    release_run();
    release_fixture();
    suite_clear_test_cleanup();
}

/* The ladder step the next steps test pins. */
static int ladder_step;

/* One frame of a pinned step: the whole frame, the scaled part's draw and
 * upscale as the context timed them, and the triangles culling kept. */
typedef struct {
    int32_t whole_us, draw_us, upscale_us, triangles;
} step_frame_t;

static __attribute__((noinline)) void
log_step_frames(const step_frame_t* frames, int count, resolution_step_t size) {
    /* Too big for the frame task's stack. */
    const size_t line_size = DYNRES_STEPS_LINE_BYTES + (FRAME_PROFILE_LINE_FRAMES * DYNRES_STEPS_FRAME_BYTES);
    char* line = memory_alloc(line_size, MEMORY_INTERNAL);
    TEST_ASSERT_NOT_NULL(line);
    for (int first = 0; first < count; first += FRAME_PROFILE_LINE_FRAMES) {
        strbuf_t text = strbuf_make(line, line_size);
        const int n = count - first < FRAME_PROFILE_LINE_FRAMES ? count - first : FRAME_PROFILE_LINE_FRAMES;
        strbuf_appendf(&text, DYNRES_STEPS_LINE, scenario_row(), ladder_step, size.width, size.height,
                       DYNRES_STEPS_FRAME_DT_MS, first, n);
        for (int i = first; i < first + n; i++) {
            const step_frame_t* f = &frames[i];
            strbuf_appendf(&text, DYNRES_STEPS_FRAME, (int)f->whole_us, (int)f->draw_us, (int)f->upscale_us,
                           (int)f->triangles);
        }
        ESP_LOGI(TAG, "%s" LAB_PERF_QUARTER_FORMAT, line, lab_perf_quarters[quarter_index].name);
    }
    memory_free(line);
}

/* The last frame's record, read off the frame call's stack chain. */
static __attribute__((noinline)) step_frame_t
pinned_step_frame(int32_t whole_us) {
    const render_context_frame_t f = render_context_frame(render_context_main());
    TEST_ASSERT_EQUAL_INT(0, f.step);
    return (step_frame_t){whole_us, f.draw_us, f.upscale_us, f.stats.triangles};
}

/* The path at one ladder step held for every frame, at a fixed frame step so
 * every step draws the same poses: what dynamic resolution would pay for
 * each frame at each step, for launcher/tools/r3d/dynres_replay.py. */
static void
test_dynres_steps(void) {
    const scenario_path_t path = enter_scenario();
    const int frames = (int)((path.duration_ms + DYNRES_STEPS_FRAME_DT_MS - 1) / DYNRES_STEPS_FRAME_DT_MS);
    step_frame_t* records = memory_alloc(sizeof(*records) * (size_t)frames, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(records);
    /* One step and no recovery: the stepped policy holds it and times it. */
    const resolution_step_t size = render_lab_ladder[ladder_step];
    const resolution_config_t pinned = resolution_config(&size, 1, 1, RENDER_LAB_BUDGET_MAX_MS * MATH_US_PER_MS);
    render_context_set_dynamic_resolution(render_context_main(), &pinned, NULL, 0);
    (void)lab_test_frame_dt(0, false, NULL); /* warm-up, not sampled */
    for (int i = 0; i < frames; i++) {
        const int64_t start = timing_now_us();
        (void)lab_test_frame_dt(DYNRES_STEPS_FRAME_DT_MS, false, NULL);
        records[i] = pinned_step_frame((int32_t)(timing_now_us() - start));
    }
    log_step_frames(records, frames, size);
    memory_free(records);
    release_fixture();
    suite_clear_test_cleanup();
}
#endif

#ifdef DEVICE_BUILD
void
run_render_lab_frame_profile_suite(void) {
    for (size_t i = 0; i < sizeof profile_scenarios / sizeof profile_scenarios[0]; i++) {
        for (quarter_index = 0; quarter_index < LAB_PERF_QUARTER_COUNT; quarter_index++) {
            scenario = &profile_scenarios[i];
            RUN_TEST_CASE(test_real_time_frame_profile, scenario->scene->key, scenario_take(),
                          lab_perf_quarters[quarter_index].name);
        }
    }
}
#endif

SUITE_DEVICE_ONLY(run_render_lab_frame_profile_suite, "profiles device frame cost and dynamic resolution");

/* On request: every scenario and Water's tour at every ladder step, portrait only. */
#ifdef DEVICE_BUILD
void
run_render_lab_dynres_steps_suite(void) {
    const size_t profiled = sizeof profile_scenarios / sizeof profile_scenarios[0];
    quarter_index = 0;
    for (size_t i = 0; i <= profiled; i++) {
        scenario = i < profiled ? &profile_scenarios[i] : &water_scenario;
        for (ladder_step = 0; ladder_step < RENDER_LAB_LADDER_STEPS; ladder_step++) {
            RUN_TEST_CASE(test_dynres_steps, scenario->scene->key, scenario_take(),
                          render_lab_test_step_name(ladder_step));
        }
    }
}
#endif

SUITE_DEVICE_ONLY_ON_REQUEST(run_render_lab_dynres_steps_suite, "profiles device frame cost and dynamic resolution");
