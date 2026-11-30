/* ui_status_bar: a passive clock and battery readout for a shell strip. */
#include "ui/ui.h"

#include <stdio.h>

#include "draw/draw_font_roles.h"
#include "ui/controls/ui_style.h"
#include "ui/controls/ui_widgets.h"

#define STATUS_BATTERY_ENTRY          "status_battery"
#define STATUS_BATTERY_WIDTH          34
#define STATUS_BATTERY_HEIGHT         16
#define STATUS_BATTERY_TERMINAL_WIDTH 4
#define STATUS_FILL_INSET             3
#define STATUS_CONTENT_GAP            (UI_MARGIN / 4)
#define STATUS_PERCENT_MAX            100
#define STATUS_MINUTES_PER_HOUR       60
#define STATUS_HOURS_PER_DAY          24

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
draw_battery(recti_t r, const ui_status_t* s, uint32_t ink) {
    if (battery_outline.color.pixels != NULL) {
        ui_draw_sprite_face(ui_context(), ui_mu_from_recti(r), &battery_outline);
    } else {
        ui_outline(r, UI_SHELL_TEXT);
    }

    if (s->battery_present) {
        const int inner_width = r.w - (2 * STATUS_FILL_INSET) - STATUS_BATTERY_TERMINAL_WIDTH;
        const recti_t fill = {r.x + STATUS_FILL_INSET, r.y + STATUS_FILL_INSET,
                              inner_width * s->percent / STATUS_PERCENT_MAX, r.h - (2 * STATUS_FILL_INSET)};
        ui_fill(fill, ink);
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
    const bool charging = s->battery_present && s->charging;
    const int bolt_width = charging ? UI_SHELL_ICON_SIDE : 0;
    const recti_t battery = {recti_right(content) - STATUS_BATTERY_WIDTH, r.y + ((r.h - STATUS_BATTERY_HEIGHT) / 2),
                             STATUS_BATTERY_WIDTH, STATUS_BATTERY_HEIGHT};
    const recti_t label = {battery.x - STATUS_CONTENT_GAP - percent_width, r.y, percent_width, r.h};
    const recti_t bolt = {label.x - (charging ? STATUS_CONTENT_GAP : 0) - bolt_width, r.y, bolt_width, r.h};
    if (bolt.x < content.x) {
        ui_text(content, time);
        return;
    }
    const int time_width = bolt.x - STATUS_CONTENT_GAP - content.x;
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
    if (charging) {
        ui_icon(bolt, ui_icon_image(UI_ICON_BOLT), ui_icon_text(UI_ICON_BOLT));
    }
    if (coloured) {
        ui_color_end();
    }
    draw_battery(battery, s, ink);
}
