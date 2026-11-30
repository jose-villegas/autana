/* ui_status_bar: a passive clock and battery readout for a shell strip. */
#include "ui/ui.h"

#include <stdio.h>

#include "draw/draw_font_roles.h"
#include "ui/controls/ui_style.h"
#include "ui/controls/ui_widgets.h"

#define STATUS_BATTERY_ENTRY    "status_battery"
#define STATUS_CONTENT_GAP      (UI_MARGIN / 4)
#define STATUS_PERCENT_MAX      100
#define STATUS_MINUTES_PER_HOUR 60
#define STATUS_HOURS_PER_DAY    24

static sprite_t battery_outline;

void
ui_status_bar_init(const asset_pack_t* pack) {
    if (pack != NULL && battery_outline.color.pixels == NULL) {
        (void)draw_sprite_open(pack, STATUS_BATTERY_ENTRY, &battery_outline);
    }
}

ui_battery_band_t
ui_status_battery_band(const ui_status_t* s) {
    if (!s->battery_present) {
        return UI_BATTERY_NONE;
    }
    if (s->percent <= s->low_percent) {
        return UI_BATTERY_LOW;
    }
    if (s->charge_done || s->percent >= UI_STATUS_BATTERY_FULL_PERCENT) {
        return UI_BATTERY_FULL;
    }
    return UI_BATTERY_NEUTRAL;
}

static void
draw_battery_bolt(recti_t inner) {
    const int side = STATUS_BATTERY_BOLT_SIDE;
    const recti_t bolt = {inner.x + (inner.w - side) / 2, inner.y + (inner.h - side) / 2, side, side};
    const image_t* icon = ui_icon_image(UI_ICON_BOLT);
    const char* fallback = ui_icon_text(UI_ICON_BOLT);
    ui_text_pass_t passes[UI_TEXT_MAX_PASSES];
    const int count = ui_text_passes(UI_TEXT_OUTLINED, passes, UI_TEXT_MAX_PASSES);

    ui_color_begin(UI_COLOR_TEXT, UI_BACKGROUND);
    for (int i = 0; i < count - 1; i++) {
        ui_icon((recti_t){bolt.x + passes[i].dx, bolt.y + passes[i].dy, bolt.w, bolt.h}, icon, fallback);
    }
    ui_color_end();
    ui_icon(bolt, icon, fallback);
}

static void
draw_battery(recti_t r, const ui_status_t* s, uint32_t ink) {
    if (battery_outline.color.pixels != NULL) {
        ui_draw_sprite_face(ui_context(), ui_mu_from_recti(r), &battery_outline);
    } else {
        ui_outline(r, UI_SHELL_TEXT);
    }

    if (s->battery_present) {
        const recti_t inner = {r.x + STATUS_BATTERY_INSET, r.y + STATUS_BATTERY_INSET, STATUS_BATTERY_INNER_WIDTH,
                               STATUS_BATTERY_INNER_HEIGHT};
        ui_fill((recti_t){inner.x, inner.y, inner.w * s->percent / STATUS_PERCENT_MAX, inner.h}, ink);
        if (s->charging) {
            draw_battery_bolt(inner);
        }
    }
}

void
ui_status_bar(recti_t r, const ui_status_t* s) {
    const recti_t content = {r.x + UI_STATUS_BAR_SIDE_INSET, r.y, r.w - (2 * UI_STATUS_BAR_SIDE_INSET), r.h};
    if (content.w <= 0 || content.h < STATUS_BATTERY_HEIGHT) {
        return;
    }

    char time[sizeof "--:--"] = "--:--";
    const int minute = s->minute_of_day;
    if (minute >= 0 && minute < STATUS_HOURS_PER_DAY * STATUS_MINUTES_PER_HOUR) {
        snprintf(time, sizeof time, "%02d:%02d", minute / STATUS_MINUTES_PER_HOUR, minute % STATUS_MINUTES_PER_HOUR);
    }
    char percent[sizeof "100%"] = "--%";
    if (s->battery_present) {
        snprintf(percent, sizeof percent, "%u%%", (unsigned)s->percent);
    }

    const ui_mu_theme_t* theme = ui_face_theme();
    const int percent_width = draw_font_text_width(draw_font_ui(), percent, -1, theme->text_scale);
    const recti_t battery = {recti_right(content) - STATUS_BATTERY_WIDTH, r.y + ((r.h - STATUS_BATTERY_HEIGHT) / 2),
                             STATUS_BATTERY_WIDTH, STATUS_BATTERY_HEIGHT};
    const recti_t label = {battery.x - STATUS_CONTENT_GAP - percent_width, r.y, percent_width, r.h};
    if (label.x < content.x) {
        ui_text(content, time);
        return;
    }
    const int time_width = label.x - STATUS_CONTENT_GAP - content.x;
    if (time_width > 0) {
        ui_text((recti_t){content.x, r.y, time_width, r.h}, time);
    }

    const ui_battery_band_t band = ui_status_battery_band(s);
    const bool coloured = band == UI_BATTERY_LOW || band == UI_BATTERY_FULL;
    uint32_t ink = ui_rgb_value(theme->text);
    if (coloured) {
        ink = band == UI_BATTERY_LOW ? UI_STATUS_LOW_RGB : UI_STATUS_FULL_RGB;
        ui_color_begin(UI_COLOR_TEXT, ink);
    }
    ui_text_right(label, percent);
    if (coloured) {
        ui_color_end();
    }
    draw_battery(battery, s, ink);
}
