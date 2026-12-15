/*
 * On request, board only: what the lab's UI costs a frame over a scene held
 * still and one moving. Each pass plays Capybara in Sponza, from the held end
 * of its run or from its start, at a fixed frame step with partial redraw
 * on, at full render size (the scene composes
 * into the framebuffer) and at half (it expands from the half picture): the
 * HUD off, the HUD on, then the BOOT menu open over the paused scene. Each
 * pass logs its whole-frame time, the bytes the present sent and the panel
 * rows the scene recomposed.
 */
#include "suites.h"
#ifdef DEVICE_BUILD
#include "apps/render_lab/capybara_sponza/scene_capybara_sponza.h"
#include "apps/render_lab/render_lab.h"
#include "core/memory.h"
#include "core/timing.h"
#include "core/tune.h"
#include "esp_log.h"
#include "gfx/present/gfx_debug.h"
#include "gfx/present/gfx_mode.h"
#include "input/input.h"
#include "lab/lab_scene.h"
#include "lab/lab_view.h"
#include "lab/test/lab_test.h"
#include "math/stats/statsi.h"
#include "render/context/render_context.h"
#include "testkit/cleanup.h"
#include "unity.h"

static const char* TAG = "ui_cost_perf";

#define UI_COST_FRAMES      120
#define UI_COST_WARMUP      8
#define UI_COST_FRAME_DT_MS 33

/* render_lab.scale at full render size, and at half. */
static const int32_t scales[] = {LAB_SCALE_UNIT, LAB_SCALE_DEFAULT};

typedef struct {
    lab_test_t saved;
    int32_t frame_us[UI_COST_FRAMES];
} fixture_t;

static fixture_t* active;

static void
release_fixture(void) {
    (void)tune_reset(tune_shared(), TUNE_NAME(render, partial_redraw));
    (void)tune_reset(tune_shared(), TUNE_NAME(render_lab, scale));
    lab_test_exit(&active->saved);
    memory_free(active);
    active = NULL;
}

/* Where a pass starts: the end of the run, the camera held while the runners
 * idle, or its start, the camera following the runners. */
typedef struct {
    const char* name;
    bool held;
} ui_cost_start_t;

static const ui_cost_start_t starts[] = {{"held", true}, {"moving", false}};

static void
start_run(const ui_cost_start_t* start) {
    const lab_path_t path = scene_capybara_sponza.path();
    TEST_ASSERT_GREATER_THAN_UINT32(0, path.duration_ms);
    TEST_ASSERT_TRUE(path.seek(start->held ? path.duration_ms : 0));
    path.play();
}

typedef enum { UI_COST_SCENE, UI_COST_HUD, UI_COST_MENU, UI_COST_SHOWN_COUNT } ui_cost_shown_t;

static const char* const shown_names[UI_COST_SHOWN_COUNT] = {"scene", "hud", "menu"};

/* The BOOT press that opens or closes the lab menu, as one frame. */
static void
press_boot(void) {
    const input_t press = {.boot = {.pressed = true}};
    (void)lab_test_frame_dt(UI_COST_FRAME_DT_MS, false, &press);
}

/* One pass from `start`, at `scale`, showing `shown` over the scene. */
static void
play(fixture_t* f, const ui_cost_start_t* start, int32_t scale, ui_cost_shown_t shown) {
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render_lab, scale), scale));
    render_lab.show_hud = shown == UI_COST_HUD;
    start_run(start);
    render_context_forget(render_context_main());
    if (shown == UI_COST_MENU) {
        press_boot();
    }
    for (int i = 0; i < UI_COST_WARMUP; i++) {
        (void)lab_test_frame_dt(UI_COST_FRAME_DT_MS, false, NULL);
    }
    int64_t rows = 0;
    gfx_reset_strip_send_counts();
    for (int i = 0; i < UI_COST_FRAMES; i++) {
        const int64_t began = timing_now_us();
        (void)lab_test_frame_dt(UI_COST_FRAME_DT_MS, false, NULL);
        f->frame_us[i] = (int32_t)(timing_now_us() - began);
        const render_context_frame_t r = render_context_frame(render_context_main());
        rows += r.unchanged ? 0 : r.rows_end - r.rows_first;
    }
    const int64_t bytes = gfx_get_bytes_sent();
    const int32_t p50 = statsi_percentile(f->frame_us, UI_COST_FRAMES, 50U);
    ESP_LOGI(
        TAG,
        "ui_cost_perf: start=%s scale=%ld shown=%s expanded=%d frame_p50_us=%ld bytes_per_frame=%ld rows_per_frame=%ld",
        start->name, (long)scale, shown_names[shown], gfx_frame_expanded(), (long)p50, (long)(bytes / UI_COST_FRAMES),
        (long)(rows / UI_COST_FRAMES));
    if (shown == UI_COST_MENU) {
        press_boot();
    }
}

static void
test_ui_cost_over_a_held_and_a_moving_scene(void) {
    active = memory_alloc(sizeof *active, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(active);
    *active = (fixture_t){0};
    lab_test_enter(&active->saved, &render_lab, scene_capybara_sponza.key);
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, partial_redraw), 1));
    for (size_t k = 0; k < sizeof starts / sizeof starts[0]; k++) {
        for (size_t s = 0; s < sizeof scales / sizeof scales[0]; s++) {
            for (int shown = 0; shown < UI_COST_SHOWN_COUNT; shown++) {
                play(active, &starts[k], scales[s], (ui_cost_shown_t)shown);
            }
        }
    }
    release_fixture();
    suite_clear_test_cleanup();
}
#endif

#ifdef DEVICE_BUILD
void
run_ui_cost_perf_suite(void) {
    RUN_TEST(test_ui_cost_over_a_held_and_a_moving_scene);
}
#endif

SUITE_DEVICE_ONLY_ON_REQUEST(run_ui_cost_perf_suite, "times the lab HUD over a still scene on the board");
