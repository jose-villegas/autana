#include "suites.h"

#ifndef DEVICE_BUILD
#include "asset/asset_store.h"
#include "draw/draw.h"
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
#define OVER_PERCENT           150
#define TALL_TEXT_SCALE        (2 * DRAW_GLYPH_SCALE)
#define TEST_INK               0xABCDEF
#define CHARGING_LOW           8
#define CHARGING_LOW_THRESHOLD 10
#define CHARGING_FULL          97

#define KNOCKOUT_RADIUS        1

static const ui_theme_t STATUS_THEME = {.text = TEST_INK, .text_scale = DRAW_GLYPH_SCALE};

static void
fixture(void) {
    ui_init();
}

static void
open_battery_sprite(sprite_t* battery) {
    const handle_t load = asset_store_load(ASSET_ENGINE_PACK);
    const asset_pack_t* pack = asset_store_loaded(load);
    const asset_status_t status =
        pack == NULL ? ASSET_ERR_NOT_FOUND : draw_sprite_open(pack, STATUS_BATTERY_ENTRY, battery);
    asset_store_release(load);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, status);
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
test_status_overcharge_is_low_at_max_threshold(void) {
    fixture();
    const ui_status_t status = {.battery_present = true, .percent = OVER_PERCENT, .low_percent = PERCENT_MAX};
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_LOW, ui_status_battery_band(&status));
}

static void
test_status_charge_done_and_absent(void) {
    ui_status_t status = {
        .battery_present = true, .low_percent = LOW_THRESHOLD, .percent = LOW_THRESHOLD, .charge_done = true};
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_LOW, ui_status_battery_band(&status));
    status.percent = MID_PERCENT;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_FULL, ui_status_battery_band(&status));
    status.percent = 0;
    status.low_percent = 0;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_LOW, ui_status_battery_band(&status));
    status.battery_present = false;
    TEST_ASSERT_EQUAL_INT(UI_BATTERY_NONE, ui_status_battery_band(&status));
}

static void
draw_status(recti_t strip, const ui_status_t* status) {
    ui_begin(NULL);
    ui_screen();
    ui_theme(&STATUS_THEME);
    ui_status_bar(strip, status);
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
                sprite_t battery;
                open_battery_sprite(&battery);
                TEST_ASSERT_EQUAL_INT(battery.border.left, sprite->border.left);
                TEST_ASSERT_EQUAL_INT(battery.border.top, sprite->border.top);
                TEST_ASSERT_EQUAL_INT(battery.border.right, sprite->border.right);
                TEST_ASSERT_EQUAL_INT(battery.border.bottom, sprite->border.bottom);
                TEST_ASSERT_EQUAL_INT(battery.color.width, sprite->color.width);
                TEST_ASSERT_EQUAL_INT(battery.color.height, sprite->color.height);
                out.outline = ui_recti_from_mu(outline->rect);
                out.outlines++;
                break;
            }
            case UI_COMMAND_IMAGE: {
                const ui_image_command_t* image = (const ui_image_command_t*)cmd;
                TEST_ASSERT_EQUAL_PTR(ui_icon_image(UI_ICON_BOLT), image->image);
                TEST_ASSERT_EQUAL_INT(1, out.outlines);
                TEST_ASSERT_EQUAL_INT(1, out.fills);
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
         UI_GOOD_RGB},
        {{CLOCK_MINUTE, true, OVER_PERCENT, PERCENT_MAX, false, false}, "14:07", "100%", UI_BAD_RGB},
        {{CLOCK_MINUTE, true, LOW_THRESHOLD, LOW_THRESHOLD, false, false}, "14:07", "15%", UI_BAD_RGB},
        {{CLOCK_MINUTE, true, CHARGING_LOW, CHARGING_LOW_THRESHOLD, true, false}, "14:07", "8%", UI_BAD_RGB},
        {{CLOCK_MINUTE, true, MID_PERCENT, LOW_THRESHOLD, true, false}, "14:07", "62%", TEST_INK},
        {{CLOCK_MINUTE, true, CHARGING_FULL, LOW_THRESHOLD, true, false}, "14:07", "97%", UI_GOOD_RGB},
        {{CLOCK_MINUTE, false, MID_PERCENT, LOW_THRESHOLD, true, true}, "14:07", "--%", TEST_INK},
        {{UI_STATUS_TIME_UNSET, true, MID_PERCENT, LOW_THRESHOLD, false, false}, "--:--", "62%", TEST_INK},
        {{CLOCK_MINUTE, true, MID_PERCENT, LOW_THRESHOLD, true, true}, "14:07", "62%", UI_GOOD_RGB},
    };

    const recti_t strip = {0, 0, ui_width(), UI_STATUS_BAR_HEIGHT};
    int percent_right = 0;

    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        const ui_status_t* status = &cases[i].status;
        draw_status(strip, status);
        const recti_t clock = assert_status_text(cases[i].time, TEST_INK);
        const recti_t percent = assert_status_text(cases[i].percent, cases[i].ink);
        const status_commands_t commands = status_commands();
        TEST_ASSERT_EQUAL_INT(UI_STATUS_BAR_SIDE_INSET, clock.x);
        TEST_ASSERT_EQUAL_INT(1, commands.outlines);
        assert_in_strip(commands.outline);
        TEST_ASSERT_EQUAL_INT(ui_width() - UI_STATUS_BAR_SIDE_INSET, recti_right(commands.outline));
        TEST_ASSERT_LESS_THAN_INT(commands.outline.x, recti_right(percent));
        if (i == 0) {
            percent_right = recti_right(percent);
        }
        TEST_ASSERT_EQUAL_INT(percent_right, recti_right(percent));
        TEST_ASSERT_EQUAL_INT(status->battery_present, commands.fills);
        if (status->battery_present) {
            assert_in_strip(commands.fill);
            TEST_ASSERT_EQUAL_HEX32(cases[i].ink, commands.fill_rgb);
        }
        TEST_ASSERT_EQUAL_INT(status->battery_present && status->charging, commands.bolts > 0);
    }
}

static void
test_status_fill_widths(void) {
    fixture();

    sprite_t battery;
    open_battery_sprite(&battery);
    const sprite_border_t border = battery.border;
    const int full_width = battery.color.width - border.left - border.right;
    const int fill_height = battery.color.height - border.top - border.bottom;

    const struct {
        uint8_t percent;
        int width;
        const char* label;
    } cases[] = {
        {0, 0, "0%"},
        {50, full_width / 2, "50%"},
        {PERCENT_MAX, full_width, "100%"},
        {OVER_PERCENT, full_width, "100%"},
    };

    const recti_t strip = {0, 0, ui_width(), UI_STATUS_BAR_HEIGHT};
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        draw_status(strip, &(ui_status_t){.battery_present = true, .percent = cases[i].percent});
        const status_commands_t commands = status_commands();
        TEST_ASSERT_EQUAL_INT(1, commands.outlines);
        TEST_ASSERT_EQUAL_INT(cases[i].width > 0, commands.fills);
        TEST_ASSERT_EQUAL_INT(cases[i].width, commands.fill.w);
        if (commands.fills) {
            const recti_t fill = {commands.outline.x + border.left, commands.outline.y + border.top, cases[i].width,
                                  fill_height};
            TEST_ASSERT_EQUAL_MEMORY(&fill, &commands.fill, sizeof fill);
        }
        TEST_ASSERT_EQUAL_INT(1, ui_probe_text_count(cases[i].label));
    }
}

static void
test_status_clock_limits(void) {
    fixture();

    static const struct {
        int minute;
        const char* clock;
    } cases[] = {{0, "00:00"}, {545, "09:05"}, {1439, "23:59"}, {1440, "--:--"}, {-5, "--:--"}};

    const recti_t strip = {0, 0, ui_width(), UI_STATUS_BAR_HEIGHT};
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        draw_status(strip, &(ui_status_t){.minute_of_day = cases[i].minute});
        assert_status_text(cases[i].clock, TEST_INK);
    }
}

static void
test_status_small_strips(void) {
    fixture();
    const ui_status_t status = {.battery_present = true, .percent = PERCENT_MAX, .charging = true};
    sprite_t battery;
    open_battery_sprite(&battery);
    const int outline_width = battery.color.width;
    const recti_t strip = {0, 0, 2 * UI_STATUS_BAR_SIDE_INSET + 3 * outline_width, UI_STATUS_BAR_HEIGHT};
    draw_status(strip, &status);
    const recti_t clock = assert_status_text("00:00", TEST_INK);
    TEST_ASSERT_LESS_OR_EQUAL_INT(recti_right(strip) - UI_STATUS_BAR_SIDE_INSET, recti_right(clock));
    TEST_ASSERT_EQUAL_INT(0, ui_probe_text_count("100%"));
    status_commands_t commands = status_commands();
    TEST_ASSERT_EQUAL_INT(0, commands.outlines);
    TEST_ASSERT_EQUAL_INT(0, commands.fills);
    TEST_ASSERT_EQUAL_INT(0, commands.bolts);

    draw_status((recti_t){0, 0, 2 * UI_STATUS_BAR_SIDE_INSET + outline_width - 1, strip.h}, &status);
    recti_t clip;
    TEST_ASSERT_TRUE(ui_probe_text_clip("00:00", &clip));
    TEST_ASSERT_EQUAL_INT(UI_STATUS_BAR_SIDE_INSET, clip.x);
    TEST_ASSERT_EQUAL_INT(outline_width - 1, clip.w);
    TEST_ASSERT_EQUAL_INT(0, ui_probe_text_count("100%"));
    commands = status_commands();
    TEST_ASSERT_EQUAL_INT(0, commands.outlines);
    TEST_ASSERT_EQUAL_INT(0, commands.fills);
    TEST_ASSERT_EQUAL_INT(0, commands.bolts);

    draw_status((recti_t){0, 0, ui_width(), battery.color.height - 1}, &status);
    TEST_ASSERT_EQUAL_INT(0, ui_probe_text_count("00:00"));
    TEST_ASSERT_EQUAL_INT(0, ui_probe_text_count("100%"));
    commands = status_commands();
    TEST_ASSERT_EQUAL_INT(0, commands.outlines);
    TEST_ASSERT_EQUAL_INT(0, commands.fills);
    TEST_ASSERT_EQUAL_INT(0, commands.bolts);
}

static void
test_status_strip_shorter_than_text(void) {
    fixture();
    const ui_status_t status = {.battery_present = true, .percent = PERCENT_MAX, .charging = true};
    const ui_theme_t theme = {.text = TEST_INK, .text_scale = TALL_TEXT_SCALE};
    const recti_t strip = {0, 0, ui_width(), UI_STATUS_BAR_HEIGHT - 1};
    ui_begin(NULL);
    ui_screen();
    ui_theme(&theme);
    TEST_ASSERT_GREATER_THAN_INT(strip.h, ui_text_height());
    ui_status_bar(strip, &status);
    ui_probe_end_frame();

    TEST_ASSERT_EQUAL_INT(0, ui_probe_text_count("00:00"));
    TEST_ASSERT_EQUAL_INT(0, ui_probe_text_count("100%"));
    const status_commands_t commands = status_commands();
    TEST_ASSERT_EQUAL_INT(0, commands.outlines);
    TEST_ASSERT_EQUAL_INT(0, commands.fills);
    TEST_ASSERT_EQUAL_INT(0, commands.bolts);
}

static bool
bolt_pixel(const image_t* icon, int x, int y) {
    return x >= 0 && x < icon->width && y >= 0 && y < icon->height && image_mono1_ink(image_row(icon, y), x);
}

static void
test_status_bolt_knockout(void) {
    fixture();
    draw_status((recti_t){0, 0, ui_width(), UI_STATUS_BAR_HEIGHT},
                &(ui_status_t){.battery_present = true, .percent = PERCENT_MAX, .charging = true});
    const status_commands_t commands = status_commands();
    TEST_ASSERT_GREATER_THAN_INT(1, commands.bolts);
    const image_t* icon = ui_icon_image(UI_ICON_BOLT);
    const recti_t ink = commands.bolt[commands.bolts - 1].rect;
    TEST_ASSERT_EQUAL_HEX32(TEST_INK, commands.bolt[commands.bolts - 1].rgb);
    TEST_ASSERT_EQUAL_INT(commands.fill.x + (commands.fill.w - icon->width) / 2, ink.x);
    TEST_ASSERT_EQUAL_INT(commands.fill.y + (commands.fill.h - icon->height) / 2, ink.y);
    TEST_ASSERT_EQUAL_INT(icon->width, ink.w);
    TEST_ASSERT_EQUAL_INT(icon->height, ink.h);
    for (int i = 0; i < commands.bolts - 1; i++) {
        TEST_ASSERT_EQUAL_HEX32(UI_BACKGROUND, commands.bolt[i].rgb);
        TEST_ASSERT_INT_WITHIN(KNOCKOUT_RADIUS, ink.x, commands.bolt[i].rect.x);
        TEST_ASSERT_INT_WITHIN(KNOCKOUT_RADIUS, ink.y, commands.bolt[i].rect.y);
        TEST_ASSERT_EQUAL_INT(icon->width, commands.bolt[i].rect.w);
        TEST_ASSERT_EQUAL_INT(icon->height, commands.bolt[i].rect.h);
    }

    for (int y = -KNOCKOUT_RADIUS; y < ink.h + KNOCKOUT_RADIUS; y++) {
        for (int x = -KNOCKOUT_RADIUS; x < ink.w + KNOCKOUT_RADIUS; x++) {
            const bool painted = bolt_pixel(icon, x, y);
            bool ring = false;
            for (int dy = -KNOCKOUT_RADIUS; dy <= KNOCKOUT_RADIUS; dy++) {
                for (int dx = -KNOCKOUT_RADIUS; dx <= KNOCKOUT_RADIUS; dx++) {
                    ring |= bolt_pixel(icon, x + dx, y + dy);
                }
            }
            bool knockout = false;
            for (int i = 0; i < commands.bolts - 1; i++) {
                const recti_t pass = commands.bolt[i].rect;
                knockout |= bolt_pixel(icon, x + ink.x - pass.x, y + ink.y - pass.y);
            }
            if (painted || knockout) {
                TEST_ASSERT_TRUE(recti_contains(commands.fill, ink.x + x, ink.y + y));
            }
            if (!painted) {
                TEST_ASSERT_EQUAL_INT(ring, knockout);
            }
        }
    }
}

static void
test_status_no_pack_keeps_text(void) {
    fixture();
    TEST_ASSERT_EQUAL_INT(0, asset_store_mounted());
    draw_status((recti_t){0, 0, ui_width(), UI_STATUS_BAR_HEIGHT},
                &(ui_status_t){.battery_present = true, .percent = MID_PERCENT, .charging = true});
    assert_status_text("00:00", TEST_INK);
    assert_status_text("62%", TEST_INK);
    TEST_ASSERT_EQUAL_INT(0, ui_probe_text_count(ui_icon_text(UI_ICON_BOLT)));
    const status_commands_t commands = status_commands();
    TEST_ASSERT_EQUAL_INT(0, commands.outlines);
    TEST_ASSERT_EQUAL_INT(0, commands.fills);
    TEST_ASSERT_EQUAL_INT(0, commands.bolts);
}

static void
run_ui_status_bar_suite(void) {
    RUN_TEST(test_status_battery_bands);
    RUN_TEST(test_status_overcharge_is_low_at_max_threshold);
    RUN_TEST(test_status_charge_done_and_absent);
    RUN_TEST(test_status_bar_draws_each_state);
    RUN_TEST(test_status_fill_widths);
    RUN_TEST(test_status_clock_limits);
    RUN_TEST(test_status_small_strips);
    RUN_TEST(test_status_strip_shorter_than_text);
    RUN_TEST(test_status_bolt_knockout);
}

static void
suite_ui_status_bar_no_pack(void) {
    RUN_TEST(test_status_no_pack_keeps_text);
    RUN_TEST(test_status_strip_shorter_than_text);
}

SUITE_READS(run_ui_status_bar_suite, ASSET_ENGINE_PACK);
SUITE_READS(suite_ui_status_bar_no_pack, ASSET_ENGINE_PACK);
#endif

SUITE_HOST_ONLY(run_ui_status_bar_suite, "draws the status bar through the host UI and engine pack");
SUITE_HOST_ONLY_ON_REQUEST(suite_ui_status_bar_no_pack, "runs against an empty host asset folder");
