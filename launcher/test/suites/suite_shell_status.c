#include "suites.h"

#ifndef DEVICE_BUILD
#include <string.h>

#include "app/app.h"
#include "asset/asset_store.h"
#include "core/memory.h"
#include "draw/draw.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "gfx/present/gfx_test.h"
#include "image/pixel/rgb565.h"
#include "shell/shell_frame.h"
#include "ui/ui.h"
#include "ui/ui_internal.h"
#include "unity.h"

static const app_t system_page = {.kind = APP_KIND_SYSTEM};
static const app_t with_bar = {.status_bar = true};
static const app_t full = {.kind = APP_KIND_LAB};
static const ui_status_t charging = {.minute_of_day = 847, .battery_present = true, .percent = 62, .charging = true};
#define BACKDROP_RGB 0x29659A
static gfx_color_t* reference;

static void
release(void) {
    memory_free(reference);
    reference = NULL;
    gfx_reset_for_test();
}

static void
fixture(void) {
    suite_set_test_cleanup(release);
    TEST_ASSERT_TRUE(gfx_init());
    ui_init();
    ui_clear_band_overlay();
    reference = memory_alloc(GFX_FRAMEBUFFER_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(reference);
}

static void
test_status_uses_local_minutes_and_valid_battery_readings(void) {
    const struct tm local = {.tm_hour = 14, .tm_min = 7, .tm_sec = 59};
    power_battery_t battery = {.battery_present = true, .flow = POWER_FLOW_CHARGING, .percent = 12};
    ui_status_t s = shell_frame_status(NULL, &battery);
    TEST_ASSERT_EQUAL_INT(UI_STATUS_TIME_UNSET, s.minute_of_day);
    TEST_ASSERT_FALSE(s.battery_present);
    TEST_ASSERT_FALSE(s.charging);
    battery.valid = true;
    s = shell_frame_status(&local, &battery);
    TEST_ASSERT_EQUAL_INT(charging.minute_of_day, s.minute_of_day);
    TEST_ASSERT_TRUE(s.charging);
    TEST_ASSERT_EQUAL_INT(10, s.low_percent);
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_NEUTRAL, ui_status_battery_band(&s));
    battery.warning_percent = battery.percent;
    battery.flow = POWER_FLOW_STANDBY;
    battery.charge = POWER_CHARGE_DONE;
    s = shell_frame_status(&local, &battery);
    TEST_ASSERT_FALSE(s.charging);
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_LOW, ui_status_battery_band(&s));
    battery.percent++;
    s = shell_frame_status(&local, &battery);
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_FULL, ui_status_battery_band(&s));
    battery.battery_present = false;
    s = shell_frame_status(&local, &battery);
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_NONE, ui_status_battery_band(&s));
}

static void
test_status_layout_follows_the_running_app(void) {
    fixture();
    const app_t app = {0};

    const struct {
        const app_t* page;
        int inset;
    } screens[] = {{NULL, UI_STATUS_BAR_HEIGHT},
                   {&full, 0},
                   {&with_bar, UI_STATUS_BAR_HEIGHT},
                   {&app, 0},
                   {&system_page, UI_STATUS_BAR_HEIGHT}};

    for (size_t i = 0; i < sizeof screens / sizeof screens[0]; i++) {
        const int inset = screens[i].inset;
        shell_frame_select(screens[i].page);
        TEST_ASSERT_EQUAL_INT(inset, ui_top_inset());
        ui_begin(NULL);
        ui_screen();
        const mu_Rect r = mu_get_current_container(ui_context())->rect;
        TEST_ASSERT_EQUAL_INT(inset, r.y);
        TEST_ASSERT_EQUAL_INT(ui_height() - inset, r.h);
        ui_end(UI_BACKGROUND);
    }
}

static void
paint_page(const ui_status_t* reading) {
    ui_prepare_status(reading);
    ui_begin(NULL);
    ui_screen();
    ui_end(BACKDROP_RGB);
    ui_paint_status();
}

static void
test_status_changes_leave_no_previous_digits_fill_or_bolt(void) {
    fixture();
    shell_frame_select(&system_page);
    const ui_status_t states[] = {
        charging,
        {.minute_of_day = 848, .battery_present = true, .percent = 100},
        {.minute_of_day = 849, .battery_present = true, .percent = 8, .low_percent = 10},
        {.minute_of_day = UI_STATUS_TIME_UNSET},
    };
    for (size_t i = 0; i < sizeof states / sizeof states[0]; i++) {
        paint_page(&states[i]);
        TEST_ASSERT_TRUE(gfx_region_dirty(0, 0, GFX_WIDTH, UI_STATUS_BAR_HEIGHT));
        if (i) {
            TEST_ASSERT_FALSE(gfx_region_dirty(0, GFX_HEIGHT / 2, GFX_WIDTH, 1));
        }
        memcpy(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
        draw_clear(RGB565BE(BACKDROP_RGB));
        ui_invalidate();
        paint_page(&states[i]);
        TEST_ASSERT_EQUAL_MEMORY(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
        gfx_present();
        paint_page(&states[i]);
        TEST_ASSERT_FALSE(gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT));
    }
}

static void
test_status_only_repaints_changes_or_damage(void) {
    fixture();
    shell_frame_select(NULL);
    draw_clear(0);
    ui_status_t reading = charging;
    ui_prepare_status(&reading);
    ui_paint_status();
    memcpy(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
    gfx_present();
    reading.low_percent++;
    ui_prepare_status(&reading);
    ui_paint_status();
    TEST_ASSERT_FALSE(gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT));
    draw_rect(0, 0, GFX_WIDTH, UI_STATUS_BAR_HEIGHT, 0);
    ui_paint_status();
    TEST_ASSERT_EQUAL_MEMORY(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
    gfx_present();
    reading.minute_of_day++;
    ui_prepare_status(&reading);
    ui_paint_status();
    TEST_ASSERT_TRUE(gfx_region_dirty(0, 0, GFX_WIDTH, UI_STATUS_BAR_HEIGHT));
    TEST_ASSERT_FALSE(gfx_region_dirty(0, GFX_HEIGHT / 2, GFX_WIDTH, 1));
    TEST_ASSERT_NOT_EQUAL(0, memcmp(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES));
    gfx_present();
    reading.charging = false;
    ui_prepare_status(&reading);
    ui_paint_status();
    TEST_ASSERT_TRUE(gfx_region_dirty(0, 0, GFX_WIDTH, UI_STATUS_BAR_HEIGHT));
    gfx_present();
    shell_frame_select(&full);
    draw_clear(0);
    ui_paint_status();
    memset(reference, 0, GFX_FRAMEBUFFER_BYTES);
    TEST_ASSERT_EQUAL_MEMORY(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
}

static void
draw_band(int row0, int row1, gfx_color_t* target) {
    for (int i = 0; i < (row1 - row0) * GFX_WIDTH; i++) {
        target[i] = RGB565BE(BACKDROP_RGB);
    }
}

static void
assert_panel_matches(void) {
    gfx_color_t row[GFX_WIDTH];
    for (int y = 0; y < GFX_HEIGHT; y++) {
        gfx_read_panel_row(y, row);
        TEST_ASSERT_EQUAL_MEMORY(reference + y * GFX_WIDTH, row, sizeof row);
    }
}

static void
test_status_matches_widget_in_every_orientation_and_layout(void) {
    fixture();
    gfx_set_frame_overlay(shell_frame_replay);
    for (int q = 0; q < 4; q++) {
        ui_set_transform(ui_transform_quarter_turn(q, GFX_WIDTH, GFX_HEIGHT));
        shell_frame_select(&full);
        draw_clear(RGB565BE(BACKDROP_RGB));
        ui_begin(NULL);
        const recti_t bar = {0, 0, ui_width(), UI_STATUS_BAR_HEIGHT};
        ui_window(bar);
        ui_status_bar(bar, &charging);
        ui_end(BACKDROP_RGB);
        memcpy(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
        shell_frame_select(&with_bar);
        ui_prepare_status(&charging);
        draw_clear(RGB565BE(BACKDROP_RGB));
        ui_paint_status();
        TEST_ASSERT_EQUAL_MEMORY(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
        gfx_color_t* half = gfx_half_picture();
        TEST_ASSERT_NOT_NULL(half);
        draw_band(0, GFX_HEIGHT / 4, half);
        gfx_expand_frame(false, &GFX_SCREEN_RECT, 1);
        ui_paint_status();
        assert_panel_matches();
        gfx_present();
        TEST_ASSERT_EQUAL_INT(GFX_LAYOUT_BANDS,
                              gfx_mode_enter(&(gfx_mode_request_t){.layout = GFX_LAYOUT_BANDS})->layout);
        TEST_ASSERT_EQUAL_INT(GFX_READBACK_PENDING, gfx_readback_begin());
        ui_paint_status();
        gfx_band_run(draw_band, shell_frame_replay);
        TEST_ASSERT_EQUAL_INT(GFX_READBACK_READY, gfx_readback_begin());
        assert_panel_matches();
        gfx_readback_end();
        gfx_readback_end();
        gfx_mode_exit();
    }
}

static void
run_shell_status_suite(void) {
    RUN_TEST(test_status_uses_local_minutes_and_valid_battery_readings);
    RUN_TEST(test_status_layout_follows_the_running_app);
    RUN_TEST(test_status_changes_leave_no_previous_digits_fill_or_bolt);
    RUN_TEST(test_status_only_repaints_changes_or_damage);
    RUN_TEST(test_status_matches_widget_in_every_orientation_and_layout);
}

SUITE_READS(run_shell_status_suite, ASSET_ENGINE_PACK);
#endif

SUITE_HOST_ONLY(run_shell_status_suite, "compares status pixels using the host panel simulator");
