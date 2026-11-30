/* ui_status_bar: a passive clock and battery readout for a strip along a screen edge. */
#include "ui/ui.h"

#include <stdio.h>

#include "asset/asset_store.h"
#include "math/scalar/mathi.h"
#include "ui/controls/ui_style.h"
#include "ui/controls/ui_widgets.h"
#include "ui/layout/ui_anchor.h"

#define STATUS_BATTERY_ENTRY    "status_battery"
#define STATUS_CONTENT_GAP      (UI_MARGIN / 4)
#define STATUS_PERCENT_MAX      100
#define STATUS_MINUTES_PER_HOUR 60
#define STATUS_HOURS_PER_DAY    24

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

static uint8_t
status_clamped_percent(uint8_t percent) {
    return (uint8_t)mathi_min(percent, STATUS_PERCENT_MAX);
}

ui_battery_band_t
ui_status_battery_band(const ui_status_t* s) {
    if (!s->battery_present) {
        return UI_BATTERY_NONE;
    }
    const uint8_t percent = status_clamped_percent(s->percent);
    if (percent <= s->low_percent) {
        return UI_BATTERY_LOW;
    }
    if (s->charge_done || percent >= UI_STATUS_BATTERY_FULL_PERCENT) {
        return UI_BATTERY_FULL;
    }
    return UI_BATTERY_NEUTRAL;
}

static void
draw_battery_bolt(recti_t inner) {
    const image_t* icon = ui_icon_image(UI_ICON_BOLT);
    if (icon == NULL || icon->width > inner.w || icon->height > inner.h) {
        return;
    }
    const recti_t bolt = {inner.x + ((inner.w - icon->width) / 2), inner.y + ((inner.h - icon->height) / 2),
                          icon->width, icon->height};
    ui_text_pass_t passes[UI_TEXT_MAX_PASSES];
    const int count = ui_text_passes(UI_TEXT_OUTLINED, passes, UI_TEXT_MAX_PASSES);

    mu_Context* ctx = ui_context();
    mu_push_clip_rect(ctx, ui_mu_from_recti(inner));
    /* The knockout matches the unfilled cavity even when ui_text_halo() picks a different shade. */
    ui_color_begin(UI_COLOR_TEXT, UI_BACKGROUND);
    for (int i = 0; i < count - 1; i++) {
        ui_icon((recti_t){bolt.x + passes[i].dx, bolt.y + passes[i].dy, bolt.w, bolt.h}, icon, NULL);
    }
    ui_color_end();
    ui_icon(bolt, icon, NULL);
    mu_pop_clip_rect(ctx);
}

static void
draw_battery(recti_t r, const ui_status_t* s, uint32_t ink) {
    ui_draw_sprite_face(ui_context(), ui_mu_from_recti(r), &battery_outline);
    if (s->battery_present) {
        const sprite_border_t border = battery_outline.border;
        const recti_t inner = ui_rect_inset(r, border.left, border.top, border.right, border.bottom);
        ui_fill((recti_t){inner.x, inner.y, (inner.w * s->percent) / STATUS_PERCENT_MAX, inner.h}, ink);
        if (s->charging) {
            draw_battery_bolt(inner);
        }
    }
}

void
ui_status_bar(recti_t r, const ui_status_t* s) {
    ui_status_t status = *s;
    status.percent = status_clamped_percent(status.percent);

    open_battery_outline();
    const bool has_outline = battery_outline.color.pixels != NULL;
    const int min_height = mathi_max(battery_outline.color.height, ui_text_height());
    const recti_t content = ui_rect_inset(r, UI_STATUS_BAR_SIDE_INSET, 0, UI_STATUS_BAR_SIDE_INSET, 0);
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
        ink = band == UI_BATTERY_LOW ? UI_BAD_RGB : UI_GOOD_RGB;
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
