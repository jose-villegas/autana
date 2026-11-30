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

#define CLOCK_MINUTE           (14 * 60 + 7)
#define LOW_THRESHOLD          15
#define MID_PERCENT            62
#define PERCENT_MAX            100
#define TEST_INK               0xABCDEF
#define CHARGING_LOW           8
#define CHARGING_LOW_THRESHOLD 10
#define CHARGING_FULL          97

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
    recti_t fill, outline;
    uint32_t fill_rgb;

    struct {
        recti_t rect;
        uint32_t rgb;
    } bolt[UI_TEXT_MAX_PASSES];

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
            case UI_COMMAND_SPRITE: {
                const ui_sprite_command_t* outline = (const ui_sprite_command_t*)cmd;
                const sprite_t* sprite = outline->sprite;
                TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_RIM, sprite->border.left);
                TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_RIM, sprite->border.top);
                TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_RIM + STATUS_BATTERY_TERMINAL_WIDTH, sprite->border.right);
                TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_RIM, sprite->border.bottom);
                TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_WIDTH, sprite->color.width);
                TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_HEIGHT, sprite->color.height);
                out.outline = ui_recti_from_mu(outline->rect);
                out.outlines++;
                break;
            }
            case UI_COMMAND_IMAGE: {
                const ui_image_command_t* image = (const ui_image_command_t*)cmd;
                TEST_ASSERT_EQUAL_PTR(ui_icon_image(UI_ICON_BOLT), image->image);
                TEST_ASSERT_EQUAL_INT(1, out.outlines);
                TEST_ASSERT_EQUAL_INT(1, out.fills);
                TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_BOLT_SIDE, image->image->width);
                TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_BOLT_SIDE, image->image->height);
                TEST_ASSERT_LESS_THAN_INT(UI_TEXT_MAX_PASSES, out.bolts);
                out.bolt[out.bolts].rect = ui_recti_from_mu(image->rect);
                out.bolt[out.bolts].rgb = ui_rgb_value(image->color);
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
        {{CLOCK_MINUTE, true, CHARGING_LOW, CHARGING_LOW_THRESHOLD, true, false}, "14:07", "8%", UI_STATUS_LOW_RGB},
        {{CLOCK_MINUTE, true, MID_PERCENT, LOW_THRESHOLD, true, false}, "14:07", "62%", TEST_INK},
        {{CLOCK_MINUTE, true, CHARGING_FULL, LOW_THRESHOLD, true, false}, "14:07", "97%", UI_STATUS_FULL_RGB},
        {{CLOCK_MINUTE, false, MID_PERCENT, LOW_THRESHOLD, true, true}, "14:07", "--%", TEST_INK},
        {{UI_STATUS_TIME_UNSET, true, MID_PERCENT, LOW_THRESHOLD, false, false}, "--:--", "62%", TEST_INK},
        {{CLOCK_MINUTE, true, MID_PERCENT, LOW_THRESHOLD, true, true}, "14:07", "62%", UI_STATUS_FULL_RGB},
    };

    draw_status(&(ui_status_t){.battery_present = true, .percent = PERCENT_MAX, .charge_done = true});
    const status_commands_t maximum = status_commands();
    TEST_ASSERT_EQUAL_INT(1, maximum.fills);
    TEST_ASSERT_EQUAL_INT(1, maximum.outlines);
    TEST_ASSERT_EQUAL_INT(0, maximum.bolts);
    TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_WIDTH, maximum.outline.w);
    TEST_ASSERT_EQUAL_INT(STATUS_BATTERY_HEIGHT, maximum.outline.h);
    const recti_t inner = {maximum.outline.x + STATUS_BATTERY_INSET, maximum.outline.y + STATUS_BATTERY_INSET,
                           STATUS_BATTERY_INNER_WIDTH, STATUS_BATTERY_INNER_HEIGHT};
    TEST_ASSERT_EQUAL_MEMORY(&inner, &maximum.fill, sizeof inner);
    const recti_t maximum_percent = assert_status_text("100%", UI_STATUS_FULL_RGB);
    ui_text_pass_t passes[UI_TEXT_MAX_PASSES];
    const int pass_count = ui_text_passes(UI_TEXT_OUTLINED, passes, UI_TEXT_MAX_PASSES);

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
        TEST_ASSERT_EQUAL_INT(recti_right(maximum_percent), recti_right(percent));
        TEST_ASSERT_EQUAL_INT(status->battery_present, commands.fills);
        if (status->battery_present) {
            assert_in_strip(commands.fill);
            const recti_t fill = {inner.x, inner.y, inner.w * status->percent / PERCENT_MAX, inner.h};
            TEST_ASSERT_EQUAL_MEMORY(&fill, &commands.fill, sizeof fill);
            TEST_ASSERT_EQUAL_HEX32(cases[i].ink, commands.fill_rgb);
        }
        const bool charging = status->battery_present && status->charging;
        TEST_ASSERT_EQUAL_INT(charging ? pass_count : 0, commands.bolts);
        const int side = STATUS_BATTERY_BOLT_SIDE;
        for (int j = 0; j < commands.bolts; j++) {
            const recti_t bolt = {inner.x + (inner.w - side) / 2 + passes[j].dx,
                                  inner.y + (inner.h - side) / 2 + passes[j].dy, side, side};
            TEST_ASSERT_EQUAL_MEMORY(&bolt, &commands.bolt[j].rect, sizeof bolt);
            TEST_ASSERT_EQUAL_HEX32(passes[j].ink ? TEST_INK : UI_BACKGROUND, commands.bolt[j].rgb);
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
