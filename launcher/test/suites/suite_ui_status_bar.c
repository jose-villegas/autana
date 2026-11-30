#ifndef DEVICE_BUILD
#include "asset/asset_store.h"
#include "draw/draw.h"
#include "suites.h"
#include "ui/controls/ui_icons.h"
#include "ui/controls/ui_style.h"
#include "ui/ui.h"
#include "ui/ui_internal.h"
#include "ui_probe.h"
#include "unity.h"

#define CLOCK_MINUTE  (14 * 60 + 7)
#define LOW_THRESHOLD 15
#define MID_PERCENT   62
#define PERCENT_MAX   100
#define TEST_INK      0xABCDEF

static void
fixture(void) {
    ui_init();
}

static void
test_status_battery_bands(void) {
    ui_status_t status = {.battery_present = true, .low_percent = LOW_THRESHOLD, .percent = LOW_THRESHOLD};
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_LOW, ui_status_battery_band(&status));
    status.percent++;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_NEUTRAL, ui_status_battery_band(&status));
    status.percent = UI_STATUS_BATTERY_FULL_PERCENT - 1;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_NEUTRAL, ui_status_battery_band(&status));
    status.percent++;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_FULL, ui_status_battery_band(&status));
    status.low_percent = ++status.percent;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_LOW, ui_status_battery_band(&status));
}

static void
test_status_charge_done_and_absent(void) {
    ui_status_t status = {
        .battery_present = true, .low_percent = LOW_THRESHOLD, .percent = LOW_THRESHOLD, .charge_done = true};
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_LOW, ui_status_battery_band(&status));
    status.percent = MID_PERCENT;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_FULL, ui_status_battery_band(&status));
    status.battery_present = false;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_NONE, ui_status_battery_band(&status));
}

static void
draw_status(const ui_status_t* status) {
    ui_begin(NULL);
    ui_screen();
    ui_color_begin(UI_COLOR_TEXT, TEST_INK);
    ui_status_bar((recti_t){0, 0, ui_width(), UI_STATUS_BAR_HEIGHT}, status);
    ui_color_end();
    ui_probe_end_frame();
}

static void
assert_in_strip(recti_t r) {
    TEST_ASSERT_GREATER_OR_EQUAL_INT(UI_STATUS_BAR_SIDE_INSET, r.x);
    TEST_ASSERT_LESS_OR_EQUAL_INT(ui_width() - UI_STATUS_BAR_SIDE_INSET, recti_right(r));
    TEST_ASSERT_GREATER_OR_EQUAL_INT(0, r.y);
    TEST_ASSERT_LESS_OR_EQUAL_INT(UI_STATUS_BAR_HEIGHT, r.y + r.h);
}

static recti_t
assert_status_text(const char* text, uint32_t ink) {
    recti_t box;
    uint32_t rgb;
    TEST_ASSERT_TRUE_MESSAGE(ui_probe_text(text, &box), text);
    TEST_ASSERT_TRUE(ui_probe_text_rgb(text, &rgb));
    TEST_ASSERT_EQUAL_HEX32(ink, rgb);
    TEST_ASSERT_EQUAL_INT(draw_font_height(draw_font_ui(), DRAW_GLYPH_SCALE), box.h);
    TEST_ASSERT_GREATER_OR_EQUAL_INT(UI_MARGIN / 2, box.y);
    TEST_ASSERT_GREATER_OR_EQUAL_INT(UI_MARGIN / 2, UI_STATUS_BAR_HEIGHT - box.y - box.h);
    assert_in_strip(box);
    return box;
}

typedef struct {
    recti_t fill, outline, bolt;
    uint32_t fill_rgb, bolt_rgb;
    int fills, outlines, bolts;
} status_commands_t;

static status_commands_t
status_commands(void) {
    status_commands_t out = {0};
    mu_Command* cmd = NULL;
    while (mu_next_command(ui_context(), &cmd)) {
        switch (cmd->type) {
            case MU_COMMAND_RECT:
                out.fill = ui_recti_from_mu(cmd->rect.rect);
                out.fill_rgb = ui_rgb_value(cmd->rect.color);
                out.fills++;
                break;
            case UI_COMMAND_SPRITE:
                out.outline = ui_recti_from_mu(((const ui_sprite_command_t*)cmd)->rect);
                out.outlines++;
                break;
            case UI_COMMAND_IMAGE: {
                const ui_image_command_t* image = (const ui_image_command_t*)cmd;
                TEST_ASSERT_EQUAL_PTR(ui_icon_image(UI_ICON_BOLT), image->image);
                out.bolt = ui_recti_from_mu(image->rect);
                out.bolt_rgb = ui_rgb_value(image->color);
                out.bolts++;
                break;
            }
        }
    }
    return out;
}

static void
test_status_bar_draws_each_state(void) {
    fixture();

    static const struct {
        ui_status_t status;
        const char* time;
        const char* percent;
        uint32_t ink;
    } cases[] = {
        {{CLOCK_MINUTE, true, MID_PERCENT, LOW_THRESHOLD, false, false}, "14:07", "62%", TEST_INK},
        {{CLOCK_MINUTE, true, UI_STATUS_BATTERY_FULL_PERCENT, LOW_THRESHOLD, false, false},
         "14:07",
         "95%",
         UI_STATUS_FULL_RGB},
        {{CLOCK_MINUTE, true, LOW_THRESHOLD, LOW_THRESHOLD, false, false}, "14:07", "15%", UI_STATUS_LOW_RGB},
        {{CLOCK_MINUTE, true, MID_PERCENT, LOW_THRESHOLD, true, false}, "14:07", "62%", TEST_INK},
        {{CLOCK_MINUTE, false, MID_PERCENT, LOW_THRESHOLD, true, true}, "14:07", "--%", TEST_INK},
        {{UI_STATUS_TIME_UNSET, true, MID_PERCENT, LOW_THRESHOLD, false, false}, "--:--", "62%", TEST_INK},
        {{CLOCK_MINUTE, true, MID_PERCENT, LOW_THRESHOLD, true, true}, "14:07", "62%", UI_STATUS_FULL_RGB},
    };

    draw_status(&(ui_status_t){.battery_present = true, .percent = PERCENT_MAX});
    const status_commands_t maximum = status_commands();
    TEST_ASSERT_EQUAL_INT(1, maximum.fills);
    TEST_ASSERT_EQUAL_INT(1, maximum.outlines);
    TEST_ASSERT_GREATER_THAN_INT(0, maximum.fill.w);
    assert_in_strip(maximum.fill);
    TEST_ASSERT_GREATER_THAN_INT(maximum.outline.x, maximum.fill.x);
    TEST_ASSERT_LESS_THAN_INT(recti_right(maximum.outline), recti_right(maximum.fill));

    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        const ui_status_t* status = &cases[i].status;
        draw_status(status);
        const recti_t clock = assert_status_text(cases[i].time, TEST_INK);
        const recti_t percent = assert_status_text(cases[i].percent, cases[i].ink);
        const status_commands_t commands = status_commands();
        TEST_ASSERT_EQUAL_INT(UI_STATUS_BAR_SIDE_INSET, clock.x);
        TEST_ASSERT_EQUAL_INT(1, commands.outlines);
        assert_in_strip(commands.outline);
        TEST_ASSERT_EQUAL_INT(ui_width() - UI_STATUS_BAR_SIDE_INSET, recti_right(commands.outline));
        TEST_ASSERT_LESS_THAN_INT(commands.outline.x, recti_right(percent));
        TEST_ASSERT_EQUAL_INT(status->battery_present, commands.fills);
        if (status->battery_present) {
            assert_in_strip(commands.fill);
            TEST_ASSERT_EQUAL_INT(maximum.fill.x, commands.fill.x);
            TEST_ASSERT_EQUAL_INT(maximum.fill.w * status->percent / PERCENT_MAX, commands.fill.w);
            TEST_ASSERT_EQUAL_HEX32(cases[i].ink, commands.fill_rgb);
        }
        const bool charging = status->battery_present && status->charging;
        TEST_ASSERT_EQUAL_INT(charging, commands.bolts);
        if (charging) {
            assert_in_strip(commands.bolt);
            TEST_ASSERT_LESS_THAN_INT(percent.x, recti_right(commands.bolt));
            TEST_ASSERT_EQUAL_HEX32(cases[i].ink, commands.bolt_rgb);
        }
    }
}

static void
run_ui_status_bar_suite(void) {
    RUN_TEST(test_status_battery_bands);
    RUN_TEST(test_status_charge_done_and_absent);
    RUN_TEST(test_status_bar_draws_each_state);
}

SUITE_REGISTER(run_ui_status_bar_suite);
SUITE_READS(run_ui_status_bar_suite, ASSET_ENGINE_PACK);
#endif
