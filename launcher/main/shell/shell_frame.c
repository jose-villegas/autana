/* shell_frame: the shell chrome drawn into a framebuffer or replayed over expanded strips. */
#include "shell/shell_frame.h"

#include <stdio.h>

#include "app/app.h"
#include "build/build_variant.h"
#include "display/display.h"
#include "draw/draw.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "image/pixel/rgb565.h"
#include "math/scalar/units.h"
#include "services/build_id.h"
#include "ui/layout/ui_anchor.h"

#define DEFAULT_LOW_PERCENT 10

void
shell_frame_select(const app_t* app) {
    ui_show_status(app == NULL || app->kind == APP_KIND_SYSTEM || app->status_bar);
}

ui_status_t
shell_frame_status(const struct tm* local, const power_battery_t* battery) {
    const bool present = battery->valid && battery->battery_present;
    return (ui_status_t){
        .minute_of_day = local ? (local->tm_hour * (int)MATH_MIN_PER_HOUR) + local->tm_min : UI_STATUS_TIME_UNSET,
        .battery_present = present,
        .percent = present ? battery->percent : 0,
        .low_percent = battery->warning_percent ? battery->warning_percent : DEFAULT_LOW_PERCENT,
        .charging = present && battery->flow == POWER_FLOW_CHARGING,
        .charge_done = present && battery->charge == POWER_CHARGE_DONE,
    };
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
#define BUILD_MARK_GLYPH        8
#define BUILD_MARK_CHARS        (1 + BUILD_ID_SHORT_CHARS)
#define BUILD_MARK_SIZE         (BUILD_MARK_GLYPH * BUILD_MARK_CHARS)
#define BUILD_MARK_RGB          0x384054
/* The panel's rounded corners hide more than UI_MARGIN clears along an edge. */
#define BUILD_MARK_CORNER_SHIFT 32

static char build_mark_text[BUILD_MARK_CHARS + 1];

static void
draw_build_mark(void) {
    const int quarter = display_quarter_now();
    const int screen_w = (quarter % 2 == 0) ? GFX_WIDTH : GFX_HEIGHT;
    const int screen_h = (quarter % 2 == 0) ? GFX_HEIGHT : GFX_WIDTH;
    const recti_t upright =
        ui_anchor_rect((recti_t){0, 0, screen_w, screen_h}, UI_ANCHOR_BOTTOM_RIGHT, UI_ANCHOR_BOTTOM_RIGHT,
                       -UI_MARGIN - BUILD_MARK_CORNER_SHIFT, -UI_MARGIN, BUILD_MARK_SIZE, BUILD_MARK_GLYPH);
    const recti_t box = ui_transform_rect(ui_transform_quarter_turn(quarter, GFX_WIDTH, GFX_HEIGHT), upright);

    if (gfx_region_dirty(box.x, box.y, box.w, box.h)) {
        const vec2i_t origin = ui_text_glyph0_origin(draw_font_ui(), box, quarter, 1);
        draw_text_turned(origin.x, origin.y, build_mark_text, RGB565BE(BUILD_MARK_RGB), 1, quarter);
    }
}
#endif

void
shell_frame_init(const char* short_id) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    const int length = snprintf(build_mark_text, sizeof(build_mark_text), "D%s", short_id);
    if (length < 0 || (size_t)length >= sizeof(build_mark_text)) {
        build_mark_text[0] = '\0';
    }
#else
    (void)short_id;
#endif
}

void
shell_frame_replay(int row0, int row1) {
    const recti_t clip = gfx_clip();
    ui_replay_band(row0, row1);
    gfx_set_clip(clip);
    ui_replay_status(row0, row1);
}

void
shell_frame_overlay(int row0, int row1) {
    shell_frame_replay(row0, row1);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    draw_build_mark();
#endif
}

void
shell_frame_extras(void) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    if (gfx_mode_has_framebuffer(gfx_mode_current()) && !gfx_frame_expanded()) {
        draw_build_mark();
    }
#endif
}
