/* ui_status_bar: a passive clock and battery readout for a strip along a screen edge. */
#include "ui/ui.h"

#include <stdio.h>

#include "asset/asset_store.h"
#include "math/scalar/mathi.h"
#include "ui/controls/ui_style.h"
#include "ui/controls/ui_widgets.h"

#define STATUS_BATTERY_ENTRY     "status_battery"
#define STATUS_BATTERY_FILL_GAP  2
#define STATUS_BATTERY_BOLT_SIDE 16
#define STATUS_CONTENT_GAP       (UI_MARGIN / 4)
#define STATUS_PERCENT_MAX       100
#define STATUS_MINUTES_PER_HOUR  60
#define STATUS_HOURS_PER_DAY     24

static sprite_t battery_outline;

static void
open_battery_outline(void) {
    static bool attempted;
    if (attempted) {
        return;
    }
    attempted = true;

    const handle_t load = asset_store_load(ASSET_ENGINE_PACK);
    const asset_pack_t* pack = asset_store_loaded(load);
    /* The sprite points into the engine pack, so keep a successful load. */
    if (pack == NULL || draw_sprite_open(pack, STATUS_BATTERY_ENTRY, &battery_outline) != ASSET_OK) {
        asset_store_release(load);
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
    const recti_t bolt = {inner.x + ((inner.w - side) / 2), inner.y + ((inner.h - side) / 2), side, side};
    const image_t* icon = ui_icon_image(UI_ICON_BOLT);
    const char* fallback = ui_icon_text(UI_ICON_BOLT);
    ui_text_pass_t passes[UI_TEXT_MAX_PASSES];
    const int count = ui_text_passes(UI_TEXT_OUTLINED, passes, UI_TEXT_MAX_PASSES);

    /* The knockout matches the unfilled cavity even when ui_text_halo() picks a different shade. */
    ui_color_begin(UI_COLOR_TEXT, UI_BACKGROUND);
    for (int i = 0; i < count - 1; i++) {
        ui_icon((recti_t){bolt.x + passes[i].dx, bolt.y + passes[i].dy, bolt.w, bolt.h}, icon, fallback);
    }
    ui_color_end();
    ui_icon(bolt, icon, fallback);
}

static void
draw_battery(recti_t r, const ui_status_t* s, uint32_t ink) {
    ui_draw_sprite_face(ui_context(), ui_mu_from_recti(r), &battery_outline);
    if (s->battery_present) {
        const sprite_border_t border = battery_outline.border;
        const recti_t inner = {r.x + border.left + STATUS_BATTERY_FILL_GAP, r.y + border.top + STATUS_BATTERY_FILL_GAP,
                               r.w - border.left - border.right - (2 * STATUS_BATTERY_FILL_GAP),
                               r.h - border.top - border.bottom - (2 * STATUS_BATTERY_FILL_GAP)};
        ui_fill((recti_t){inner.x, inner.y, (inner.w * s->percent) / STATUS_PERCENT_MAX, inner.h}, ink);
        if (s->charging) {
            draw_battery_bolt(inner);
        }
    }
}

void
ui_status_bar(recti_t r, const ui_status_t* s) {
    ui_status_t status = *s;
    status.percent = (uint8_t)mathi_min(status.percent, STATUS_PERCENT_MAX);

    open_battery_outline();
    const bool has_outline = battery_outline.color.pixels != NULL;
    const int min_height = has_outline ? battery_outline.color.height : ui_text_height();
    const recti_t content = {r.x + UI_STATUS_BAR_SIDE_INSET, r.y, r.w - (2 * UI_STATUS_BAR_SIDE_INSET), r.h};
    if (content.w <= 0 || content.h < min_height) {
        return;
    }

    const char* clock = "--:--";
    char time[sizeof "--:--"];
    const int minute = status.minute_of_day;
    if (minute >= 0 && minute < (STATUS_HOURS_PER_DAY * STATUS_MINUTES_PER_HOUR)
        && snprintf(time, sizeof time, "%02d:%02d", minute / STATUS_MINUTES_PER_HOUR, minute % STATUS_MINUTES_PER_HOUR)
               == (int)(sizeof time - 1)) {
        clock = time;
    }
    /* Painting the clock sets the font and scale used to measure both labels. */
    ui_text(content, clock);

    const char* charge = "--%";
    char percent[sizeof "100%"];
    if (status.battery_present && snprintf(percent, sizeof percent, "%u%%", (unsigned)status.percent) > 0) {
        charge = percent;
    }
    const int percent_width = ui_measure_text(charge);
    const int battery_width = battery_outline.color.width;
    const int battery_height = battery_outline.color.height;
    const recti_t battery = {recti_right(content) - battery_width, r.y + ((r.h - battery_height) / 2), battery_width,
                             battery_height};
    const int label_right = has_outline ? battery.x - STATUS_CONTENT_GAP : recti_right(content);
    const recti_t label = {label_right - percent_width, r.y, percent_width, r.h};
    if (label.x - content.x < ui_measure_text(clock) + STATUS_CONTENT_GAP) {
        return;
    }

    const ui_battery_band_t band = ui_status_battery_band(&status);
    const bool coloured = band == UI_BATTERY_LOW || band == UI_BATTERY_FULL;
    uint32_t ink = ui_text_rgb();
    if (coloured) {
        ink = band == UI_BATTERY_LOW ? UI_STATUS_FEEDBACK_WARNING_RGB : UI_STATUS_FEEDBACK_SUCCESS_RGB;
        ui_color_begin(UI_COLOR_TEXT, ink);
    }
    ui_text_right(label, charge);
    if (coloured) {
        ui_color_end();
    }
    if (has_outline) {
        draw_battery(battery, &status, ink);
    }
}
