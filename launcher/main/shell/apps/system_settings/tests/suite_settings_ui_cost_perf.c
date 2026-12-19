/*
 * On request, board only: what one changed control costs a framebuffer
 * screen's frame. The real settings list, drawn with stand-in owners, ends
 * with ui_end(UI_BACKGROUND) and is presented, first held still, then with
 * one row's check flipping every frame. Each pass logs the UI's time, the
 * present's time and the bytes the present sent.
 */
#include "suites.h"
#ifdef DEVICE_BUILD
#include "core/timing.h"
#include "esp_log.h"
#include "frame/test_frame.h"
#include "math/stats/statsi.h"
#include "shell/apps/system_settings/ui/settings_layout.h"
#include "shell/apps/system_settings/ui/settings_screen.h"
#include "unity.h"

static const char* TAG = "settings_ui_cost";

#define SETTINGS_COST_FRAMES 120
#define SETTINGS_COST_WARMUP 4
#define SETTINGS_ROW_COUNT   5
/* The row whose check flips in the changing pass: the one alone in its
 * section, so a whole-window repaint is all the other rows' cost. */
#define SETTINGS_FLIPPED_ROW 0

static bool values[SETTINGS_ROW_COUNT];

#define STAND_IN_OWNER(i)                                                                                              \
    static bool get_##i(void) { return values[i]; }                                                                    \
    static void set_##i(bool on) { values[i] = on; }
STAND_IN_OWNER(0)
STAND_IN_OWNER(1)
STAND_IN_OWNER(2)
STAND_IN_OWNER(3)
STAND_IN_OWNER(4)

static const settings_toggle_t DISPLAY_ROWS[] = {
    {settings_panel_clock_label, get_0, set_0},
};
static const settings_toggle_t DEVELOPER_ROWS[] = {
    {settings_overlay_label, get_1, set_1},
    {settings_leaf_label, get_2, set_2},
    {settings_interlace_label, get_3, set_3},
    {settings_send_audit_label, get_4, set_4},
};
static const settings_section_t SECTIONS[] = {
    {settings_display_heading, DISPLAY_ROWS, 1},
    {settings_developer_heading, DEVELOPER_ROWS, SETTINGS_ROW_COUNT - 1},
};
#define SECTION_COUNT ((int)(sizeof SECTIONS / sizeof SECTIONS[0]))

static int32_t ui_us[SETTINGS_COST_FRAMES];
static int32_t present_us[SETTINGS_COST_FRAMES];

/* One frame: the list, its UI end and the present; times each half. */
static void
frame(int i) {
    const input_t idle = {0};
    const int64_t began = timing_now_us();
    ui_prepare_status(&(ui_status_t){.minute_of_day = 847, .battery_present = true, .percent = 62, .charging = true});
    ui_begin(&idle);
    settings_screen_draw(SECTIONS, SECTION_COUNT);
    (void)ui_end(UI_BACKGROUND);
    ui_paint_status();
    const int64_t drawn = timing_now_us();
    test_present();
    if (i >= 0) {
        ui_us[i] = (int32_t)(drawn - began);
        present_us[i] = (int32_t)(timing_now_us() - drawn);
    }
}

static void
pass(const char* name, bool flipping) {
    ui_invalidate();
    for (int i = 0; i < SETTINGS_COST_WARMUP; i++) {
        frame(-1);
    }
    test_send_stats_reset();
    for (int i = 0; i < SETTINGS_COST_FRAMES; i++) {
        if (flipping) {
            values[SETTINGS_FLIPPED_ROW] = !values[SETTINGS_FLIPPED_ROW];
        }
        frame(i);
    }
    const test_send_stats_t sent = test_send_stats();
    ESP_LOGI(TAG, "settings_ui_cost: pass=%s ui_p50_us=%ld present_p50_us=%ld bytes_per_frame=%ld", name,
             (long)statsi_percentile(ui_us, SETTINGS_COST_FRAMES, 50U),
             (long)statsi_percentile(present_us, SETTINGS_COST_FRAMES, 50U), (long)(sent.bytes / SETTINGS_COST_FRAMES));
}

static void
test_one_changed_row_over_a_framebuffer_screen(void) {
    if (!gfx_mode_has_framebuffer(gfx_mode_current()) || gfx_frame_expanded()) {
        TEST_IGNORE_MESSAGE("the shell is not in a framebuffer mode");
    }
    ui_init();
    ui_show_status(true);
    for (int i = 0; i < SETTINGS_ROW_COUNT; i++) {
        values[i] = true;
    }
    pass("held", false);
    pass("one_row_changing", true);
    ui_invalidate();
}
#endif

#ifdef DEVICE_BUILD
void
run_settings_ui_cost_perf_suite(void) {
    RUN_TEST(test_one_changed_row_over_a_framebuffer_screen);
}
#endif

SUITE_DEVICE_ONLY_ON_REQUEST(run_settings_ui_cost_perf_suite, "times one changed settings row on the board");
