/*
 * ui: paints one microui frame into the real framebuffer. See ui.h for what
 * and why, and ui_build.c for the other half of this module: building the
 * frame this file paints, split out specifically because it needs none of
 * gfx and so can run on a host; see ui_build.c's own top comment.
 *
 * THE CANVAS MODEL
 *
 * A retained-mode engine knows what changed because changing it is an explicit
 * act: you mutate a node, the node marks itself dirty, and only its canvas is
 * rebuilt. Immediate mode throws that signal away by construction; the UI is
 * rebuilt from scratch every frame, so "was it modified?" has no answer.
 *
 * The signal is recoverable from the other end. microui's command list is a
 * complete description of the output, so two frames that hash the same ARE the
 * same picture. Comparing output where an engine compares intent gets to the
 * same place by a different route.
 *
 * The canvas split comes free with it. microui already groups commands by root
 * container, each with its own rect, so ONE WINDOW IS ONE CANVAS: hashed on its
 * own, repainted on its own, and marking only its own bands dirty. A live
 * readout in one window therefore does not force a static toolbar in another to
 * repaint, which is the whole point of splitting canvases in the first place.
 *
 * The one rule that has to be respected is painter's order. Windows are drawn
 * back to front, so repainting one means repainting anything above it that
 * overlaps; otherwise the repaint erases what was on top.
 */

#include "ui/ui.h"
#include "profile/frame_cost.h"

#include <assert.h>
#include <limits.h>
#include <string.h>

#include "esp_log.h"

#include "build/build_variant.h"
#include "core/memory.h"
#include "core/timing.h"
#include "core/tune.h"
#include "draw/draw.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "gfx/target/gfx_target.h"
#include "hash/name_hash64.h"
#include "image/pixel/rgb565.h"
#include "math/geometry/rect_overlap.h"
#include "math/scalar/mathi.h"
#include "ui/controls/ui_icons.h"
#include "ui/input/ui_bridge.h"
#include "ui/ui_internal.h"

static uint32_t ui_band_fallbacks;

/* The leaves the last ui_end_over() paint's commands covered, while that
 * paint is what the framebuffer holds (ink_known): where a changed UI has
 * ink to take away. */
static gfx_dirty_leaves_t ink_last;
static bool ink_known;

#if CONFIG_LAUNCHER_DEVELOPMENT
static const char* TAG = "ui";

static int command_list_high_water;

static void
report_command_list_high_water(int used) {
    if (used > command_list_high_water) {
        command_list_high_water = used;
        ESP_LOGI(TAG, "command list high water: %d / %d bytes", used, MU_COMMANDLIST_SIZE);
    }
}
#endif

#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
TUNE_OWNER(ui);
TUNE(ui, band_stats_frames, 0, 0, 600);
static int64_t ui_band_cost_us;
static bool ui_band_stats_pending;
#endif

#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
static void
report_band_stats(uint32_t fallbacks, int64_t cost_us) {
    ESP_LOGI(TAG, "band stats: fallbacks=%lu ui_us=%lld commands=%d roots=%d", (unsigned long)fallbacks,
             (long long)cost_us, ui_ctx.command_list.idx, ui_ctx.root_list.idx);
    band_stats_frames--;
}

static void
finish_band_stats(void) {
    if (ui_band_stats_pending && band_stats_frames > 0) {
        report_band_stats(ui_band_fallbacks, ui_band_cost_us);
    }
    ui_band_stats_pending = false;
}
#endif

/*
 * Painting
 *
 * Every command's geometry is mapped through the transform in force before
 * it reaches gfx; see ui_transform.h for what that buys, and ui_build.c's
 * ui_set_transform() for why an invalid one renders as identity rather than
 * being rejected at the point it was set.
 */

typedef struct {
    gfx_color_t color;
} icon_fill_ctx_t;

static void
icon_fill_emit(void* ctx_, recti_t rect) {
    const icon_fill_ctx_t* fc = ctx_;
    draw_rect(rect.x, rect.y, rect.w, rect.h, fc->color);
}

/* microui colour to the panel's own, alpha dropped; a style works in
 * microui's colour space and never sees a panel pixel; this is the one
 * place a command's colour crosses into gfx's. */
static gfx_color_t
mu_color_to_gfx(mu_Color c) {
    return RGB565BE(ui_rgb_value(c));
}

/* Rotate the logical text box so a quarter turn keeps the glyph run in its bounds. */
static __attribute__((noinline)) vec2i_t
text_origin(const mu_Command* cmd, const affine2x_t* t, const draw_font_t* font, int scale, int quarter) {
    const int tw = draw_font_text_width(font, cmd->text.str, -1, scale);
    const int th = draw_font_height(font, scale);
    const mu_Rect box = ui_transform_mu_rect(*t, (mu_Rect){cmd->text.pos.x, cmd->text.pos.y, tw, th});
    return ui_text_glyph0_origin(font, ui_recti_from_mu(box), quarter, scale);
}

static __attribute__((noinline)) void
draw_text_command(const mu_Command* cmd, const affine2x_t* t) {
    const mu_Color ink = cmd->text.color;
    const mu_Color halo = ui_text_halo(ink);
    const ui_font_scaled_t fs = ui_resolve_font_scaled(cmd->text.font);
    const draw_font_t* font = fs.font;
    const int scale = fs.scale;
    const int quarter = ui_transform_quarter(*t);
    const vec2i_t origin = text_origin(cmd, t, font, scale, quarter);

    /* A text colour's alpha is dithered coverage. No halo has a
     * dithered form, so a fading string is drawn as ink alone. */
    if (ink.a < 255) {
        if (ink.a > 0) {
            draw_text_font_dither(origin.x, origin.y, cmd->text.str, mu_color_to_gfx(ink), scale, quarter, font, ink.a);
        }
        return;
    }

    if (ui_text_style == UI_TEXT_OUTLINED) {
        /* Ink follows the halo so the outline does not cover glyphs. */
        const gfx_color_t halo_color = mu_color_to_gfx(halo);
        const gfx_color_t ink_color = mu_color_to_gfx(ink);
        draw_text_font_halo(origin.x, origin.y, cmd->text.str, halo_color, scale, quarter, font);
        draw_text_font(origin.x, origin.y, cmd->text.str, ink_color, scale, quarter, font);
        return;
    }

    ui_text_pass_t passes[UI_TEXT_SHADOW_PASSES];
    const int n = ui_text_passes(ui_text_style, passes, UI_TEXT_SHADOW_PASSES);
    for (int i = 0; i < n; i++) {
        const mu_Color c = passes[i].ink ? ink : halo;
        const gfx_color_t color = mu_color_to_gfx(c);

        /* THE HALO OFFSET IS ADDED AFTER THE MAPPING, NOT BEFORE.
         * passes[i].dx/dy is a SCREEN-SPACE offset; see ui_style.h's
         * OUTLINED/SHADOWED passes, which sit a halo a fixed pixel
         * count from the glyph on the panel. origin already IS a
         * screen position. Transforming (dx, dy) itself would instead
         * rotate the halo with the glyph: a shadow meant to fall
         * down-and-right on screen would fall down-and-right in
         * LOGICAL space instead, a different physical direction once
         * turn is nonzero. */
        draw_text_font(origin.x + passes[i].dx, origin.y + passes[i].dy, cmd->text.str, color, scale, quarter, font);
    }
}

static __attribute__((noinline)) void
draw_rect_command(const mu_Command* cmd, affine2x_t t) {
    const mu_Color c = cmd->rect.color;
    /* Fully transparent rects are microui's way of drawing nothing; we
     * have no blending, so skip them rather than paint black. */
    if (c.a == 0) {
        return;
    }
    const mu_Rect r = ui_transform_mu_rect(t, cmd->rect.rect);
    draw_rect(r.x, r.y, r.w, r.h, mu_color_to_gfx(c));
}

static __attribute__((noinline)) void
draw_image_command(const mu_Command* cmd, affine2x_t t) {
    const ui_image_command_t* image = (const ui_image_command_t*)cmd;
    if (image->color.a != 0) {
        icon_fill_ctx_t fc = {.color = mu_color_to_gfx(image->color)};
        ui_transform_icon_blocks(t, image->image, ui_recti_from_mu(image->rect), icon_fill_emit, &fc);
    }
}

typedef struct {
    recti_t rect;
    int quarter, scale;
} sprite_placement_t;

/* An integer UI scale scales the border with the face. */
static __attribute__((noinline)) void
sprite_placement(sprite_placement_t* placement, const affine2x_t* t, mu_Rect rect) {
    placement->rect = ui_recti_from_mu(ui_transform_mu_rect(*t, rect));
    placement->quarter = ui_transform_quarter(*t);
    placement->scale = ui_transform_scale(*t);
}

static __attribute__((noinline)) void
draw_sprite_command(const mu_Command* cmd, const affine2x_t* t) {
    const ui_sprite_command_t* face = (const ui_sprite_command_t*)cmd;
    sprite_placement_t placement;
    sprite_placement(&placement, t, face->rect);
    draw_sprite_scaled(face->sprite, placement.rect, placement.quarter, placement.scale);
}

static __attribute__((noinline)) void
draw_swatches_command(const mu_Command* cmd, affine2x_t t) {
    const ui_swatch_command_t* grid = (const ui_swatch_command_t*)cmd;
    for (int row = 0; row < grid->rows; row++) {
        for (int col = 0; col < grid->cols; col++) {
            const mu_Rect cell = ui_transform_mu_rect(t, ui_swatch_cell_rect(grid, col, row));
            draw_rect(cell.x, cell.y, cell.w, cell.h, mu_color_to_gfx(ui_rgb(grid->rgb[(row * grid->cols) + col])));
        }
    }
}

/* microui's icons are close/check/collapsed/expanded. MU_ICON_CHECK is the
 * system check icon because two callers need it: a checkbox toggle, and a
 * per-tile selection badge. The other three, and the check without the
 * engine pack, are a small centred square: nothing in this shell closes a
 * window or collapses a tree yet to ask for them. */
static __attribute__((noinline)) void
draw_icon_command(const mu_Command* cmd, affine2x_t t) {
    const gfx_color_t color = mu_color_to_gfx(cmd->icon.color);
    const image_t* check = cmd->icon.id == MU_ICON_CHECK ? ui_icon_image(UI_ICON_CHECK) : NULL;
    if (check != NULL) {
        icon_fill_ctx_t fc = {.color = color};
        ui_transform_icon_blocks(t, check, ui_recti_from_mu(cmd->icon.rect), icon_fill_emit, &fc);
        return;
    }
    const mu_Rect r = ui_transform_mu_rect(t, cmd->icon.rect);
    draw_rect(r.x + (r.w / 3), r.y + (r.h / 3), r.w / 3, r.h / 3, color);
}

/* A clip command's panel rect. */
static recti_t
command_clip(const mu_Command* cmd) {
    return recti_intersect(ui_transform_rect(ui_effective_transform(), ui_recti_from_mu(cmd->clip.rect)),
                           GFX_SCREEN_RECT);
}

/* Each command's drawer stays out of line (noinline): inlined, this
 * frame would hold the largest drawer's locals under every other drawer,
 * and a UI paint's stack carries it. */
static void
draw_command(const mu_Command* cmd) {
    const affine2x_t* t = ui_effective_transform_ref();

    switch (cmd->type) {
        case MU_COMMAND_RECT: draw_rect_command(cmd, *t); break;
        case UI_COMMAND_IMAGE: draw_image_command(cmd, *t); break;
        case UI_COMMAND_SPRITE: draw_sprite_command(cmd, t); break;
        case UI_COMMAND_SWATCHES: draw_swatches_command(cmd, *t); break;
        case MU_COMMAND_TEXT: draw_text_command(cmd, t); break;
        case MU_COMMAND_ICON: draw_icon_command(cmd, *t); break;
        case MU_COMMAND_CLIP: {
            const recti_t r = command_clip(cmd);
            draw_set_clip(r.x, r.y, r.w, r.h);
            break;
        }
        default: break;
    }
}

/* Nested heads skip their canvas. Stop at this root's tail before its
 * painter-order jump: mu_next_command() continues into other roots. */
static bool
next_canvas_command(const mu_Container* cnt, mu_Command** cmd) {
    if (*cmd == NULL) {
        *cmd = cnt->head;
    }
    assert((*cmd)->base.size > 0);
    *cmd = (mu_Command*)((char*)*cmd + (*cmd)->base.size);
    while ((const char*)*cmd < (const char*)cnt->tail) {
        if ((*cmd)->type != MU_COMMAND_JUMP) {
            return true;
        }
        assert((const char*)(*cmd)->jump.dst > (const char*)*cmd);
        *cmd = (*cmd)->jump.dst;
    }
    return false;
}

#ifndef ESP_PLATFORM
void (*ui_canvas_painted_for_test)(const mu_Container*);
#endif

static bool command_rect(const mu_Command* cmd, mu_Rect* out);

/* next_canvas_command(), `clip` (the screen to start) following the
 * canvas's clip commands. */
static bool
next_clipped_command(const mu_Container* cnt, mu_Command** cmd, recti_t* clip) {
    if (!next_canvas_command(cnt, cmd)) {
        return false;
    }
    if ((*cmd)->type == MU_COMMAND_CLIP) {
        *clip = command_clip(*cmd);
    }
    return true;
}

void
ui_fresh_clear(ui_fresh_t* fresh) {
    fresh->count = 0;
    fresh->overflow = false;
}

/* Whether any two of `r` overlap, swept along the axis they are thinner on. */
static bool
rects_overlap_any(recti_t* r, int count) {
    int widths = 0;
    int heights = 0;
    for (int i = 0; i < count; i++) {
        widths += r[i].w;
        heights += r[i].h;
    }
    int j;
    return recti_overlapping_pair(r, count, widths <= heights, &j) >= 0;
}

void
ui_fresh_add_all(ui_fresh_t* fresh, const recti_t* rects, int count) {
    int at = fresh->count;
    for (int i = 0; i < count && !fresh->overflow; i++) {
        if (recti_is_empty(rects[i])) {
            continue;
        }
        fresh->overflow = at == UI_FRESH_MAX;
        if (!fresh->overflow) {
            fresh->rects[at++] = rects[i];
        }
    }
    if (fresh->overflow || rects_overlap_any(fresh->rects, at)) {
        fresh->overflow = true;
        return;
    }
    fresh->count = at;
}

void
ui_fresh_add(ui_fresh_t* fresh, recti_t rect) {
    ui_fresh_add_all(fresh, &rect, 1);
}

void
ui_fresh_whole(ui_fresh_t* fresh) {
    ui_fresh_clear(fresh);
    ui_fresh_add(fresh, GFX_SCREEN_RECT);
}

/* Where a replay draws: a backdrop's fresh places when it gave them, else
 * the dirt the frame had when the replay began. `left` is the dirt a
 * command has yet to be drawn over, kept here so no frame under the
 * command walk holds a copy. */
typedef struct {
    const recti_t* fresh;
    int fresh_count;
    gfx_dirty_leaves_t dirt;
    gfx_dirty_leaves_t left;
} replay_area_t;

/* ui_end_over_places()'s area, off the main task's stack: the UI ends on
 * that task alone, one frame at a time. */
static replay_area_t over_area;
/* Its leaf sets, off the stack the same way: this frame's ink, every leaf,
 * and the leaves the backdrop goes back over. */
static gfx_dirty_leaves_t over_ink;
static gfx_dirty_leaves_t over_every;
static gfx_dirty_leaves_t over_under;

/* In a replay, a command is drawn again only over the replay's area.
 * Anywhere else its last paint still stands, and a translucent one drawn
 * there again would blend over itself. */
static void
replay_command(const mu_Command* cmd, recti_t clip, replay_area_t* area) {
    mu_Rect r;
    if (!command_rect(cmd, &r)) {
        return;
    }
    const recti_t drawn = recti_intersect(clip, ui_recti_from_mu(r));
    recti_t under;
    if (area->fresh != NULL) {
        for (int i = 0; i < area->fresh_count; i++) {
            under = recti_intersect(drawn, area->fresh[i]);
            if (!recti_is_empty(under)) {
                draw_set_clip(under.x, under.y, under.w, under.h);
                draw_command(cmd);
            }
        }
        return;
    }
    area->left = area->dirt;
    while (gfx_dirty_leaves_take(&area->left, drawn, &under)) {
        draw_set_clip(under.x, under.y, under.w, under.h);
        draw_command(cmd);
    }
}

static __attribute__((noinline)) void
paint_canvas_area(const mu_Container* cnt, replay_area_t* area) {
    recti_t clip = GFX_SCREEN_RECT;
    mu_Command* cmd = NULL;
    while (next_clipped_command(cnt, &cmd, &clip)) {
        if (cmd->type == MU_COMMAND_CLIP) {
            draw_command(cmd);
        } else {
            replay_command(cmd, clip, area);
        }
    }
}

/* `area` NULL paints the whole canvas; otherwise it is replayed there. */
static void
paint_canvas(const mu_Container* cnt, replay_area_t* area) {
    if (area == NULL) {
        mu_Command* cmd = NULL;
        while (next_canvas_command(cnt, &cmd)) {
            draw_command(cmd);
        }
    } else {
        paint_canvas_area(cnt, area);
    }
    draw_clear_clip();
#ifndef ESP_PLATFORM
    if (ui_canvas_painted_for_test != NULL) {
        ui_canvas_painted_for_test(cnt);
    }
#endif
}

static uint64_t
hash_canvas(const mu_Container* cnt) {
    uint64_t h = NAME_HASH64_OFFSET_BASIS;
    mu_Command* cmd = NULL;
    while (next_canvas_command(cnt, &cmd)) {
        h = name_hash64_n(h, cmd, (size_t)cmd->base.size);
    }
    return h;
}

static bool
rects_overlap(mu_Rect a, mu_Rect b) {
    return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

/* cnt->rect is LOGICAL (ui_begin_screen() seeds it from
 * ui_width()/ui_height()) but every use below needs the PHYSICAL
 * footprint, same as draw_command() gets via ui_transform_rect(). Under
 * an odd quarter (GFX_WIDTH != GFX_HEIGHT) the rects differ in shape: an
 * unrotated (0,0,448,368) clipped onto a 368x448 framebuffer covers only
 * 368 of 448 rows, leaving 80 rows out of the background clear. Reported
 * on hardware as previous-frame pieces stuck after rotating Portrait to
 * Landscape. */
static mu_Rect
canvas_physical_rect(const mu_Container* cnt) {
    return ui_transform_mu_rect(ui_effective_transform(), cnt->rect);
}

/* Whether any of the replay's area lies over the canvas: one that it misses
 * keeps its pixels and is not walked. */
static bool
canvas_in_area(const mu_Container* cnt, const replay_area_t* area) {
    const recti_t phys = ui_recti_from_mu(canvas_physical_rect(cnt));
    if (area->fresh != NULL) {
        for (int i = 0; i < area->fresh_count; i++) {
            if (!recti_is_empty(recti_intersect(phys, area->fresh[i]))) {
                return true;
            }
        }
        return false;
    }
    gfx_dirty_leaves_t left = area->dirt;
    recti_t under;
    return gfx_dirty_leaves_take(&left, phys, &under);
}

static bool
canvas_itself_changed(const mu_Container* cnt) {
    const int slot = (int)(cnt - ui_ctx.containers);
    return ui_invalidated || slot < 0 || slot >= MU_CONTAINERPOOL_SIZE || hash_canvas(cnt) != ui_canvas_hash[slot];
}

/* Whether the canvas changed, or something drew underneath it this frame, so
 * its pixels are gone however unchanged its own description is. */
static bool
canvas_needs_paint(const mu_Container* cnt) {
    const mu_Rect phys = canvas_physical_rect(cnt);
    return canvas_itself_changed(cnt) || gfx_region_dirty(phys.x, phys.y, phys.w, phys.h);
}

/* This and propagate_repaint_over_overlaps() stay out of line: ui_end() is
 * their one caller, and inlined, their frames ride under every paint. */
static __attribute__((noinline)) void
mark_changed_canvases(int n, bool* repaint) {
    for (int i = 0; i < n && i < MU_ROOTLIST_SIZE; i++) {
        repaint[i] = canvas_needs_paint(ui_ctx.root_list.items[i]);
    }
}

/* Painter's order: repainting a canvas erases whatever was drawn on top of
 * it, so everything above it that overlaps has to go again too. root_list is
 * sorted back to front by mu_end(). */
static __attribute__((noinline)) void
propagate_repaint_over_overlaps(int n, bool* repaint) {
    for (int i = 0; i < n && i < MU_ROOTLIST_SIZE; i++) {
        if (!repaint[i]) {
            continue;
        }
        for (int j = i + 1; j < n && j < MU_ROOTLIST_SIZE; j++) {
            if (!repaint[j]
                && rects_overlap(canvas_physical_rect(ui_ctx.root_list.items[i]),
                                 canvas_physical_rect(ui_ctx.root_list.items[j]))) {
                repaint[j] = true;
            }
        }
    }
}

/* The rects of every window painted before but not drawn this frame, each
 * reported once. Nothing else repaints them: see ui_canvas_marks.h. */
static int
take_vanished_canvases(mu_Rect* out) {
    bool present[MU_CONTAINERPOOL_SIZE] = {false};
    for (int i = 0; i < ui_ctx.root_list.idx && i < MU_ROOTLIST_SIZE; i++) {
        const int slot = (int)(ui_ctx.root_list.items[i] - ui_ctx.containers);
        if (slot >= 0 && slot < MU_CONTAINERPOOL_SIZE) {
            present[slot] = true;
        }
    }
    return ui_canvas_marks_take_vanished(&ui_canvas_marks, present, out, MU_CONTAINERPOOL_SIZE);
}

/* Clearing a vanished rect marks it dirty, so whatever overlaps it repaints
 * in mark_changed_canvases(). With no background to clear to, the app
 * underneath is asked for a full redraw instead. */
static void
clear_vanished_canvases(uint32_t background_rgb) {
    mu_Rect vanished[MU_CONTAINERPOOL_SIZE];
    const int n = take_vanished_canvases(vanished);
    for (int i = 0; i < n; i++) {
        if (background_rgb != UI_NO_BACKGROUND) {
            draw_rect(vanished[i].x, vanished[i].y, vanished[i].w, vanished[i].h, RGB565BE(background_rgb));
        } else {
            gfx_request_full_redraw();
        }
    }
}

static bool
repaint_marked_canvases(int n, const bool* repaint, uint32_t background_rgb, replay_area_t* area) {
    bool drew = false;

    for (int i = 0; i < n && i < MU_ROOTLIST_SIZE; i++) {
        if (!repaint[i]) {
            continue;
        }
        const mu_Container* cnt = ui_ctx.root_list.items[i];

        /* Clear only this canvas's rect, not the screen. Everything gfx draws
         * marks its own bands, so nothing else needs marking here. */
        if (background_rgb != UI_NO_BACKGROUND) {
            const mu_Rect phys = canvas_physical_rect(cnt);
            draw_rect(phys.x, phys.y, phys.w, phys.h, RGB565BE(background_rgb));
        }

        paint_canvas(cnt, area);

        const int slot = (int)(cnt - ui_ctx.containers);
        if (slot >= 0 && slot < MU_CONTAINERPOOL_SIZE) {
            ui_canvas_hash[slot] = hash_canvas(cnt);
        }
        ui_canvas_marks_painted(&ui_canvas_marks, slot, canvas_physical_rect(cnt));
        drew = true;
    }
    return drew;
}

void
ui_end_commands(void) {
    UI_FACE_COST_BEGIN(backend_from);
    ui_face_end();
    mu_end(&ui_ctx);
    ui_end_pointer_frame();
    UI_FACE_COST_END(backend_from, "ui.backend");

#if CONFIG_LAUNCHER_DEVELOPMENT
    report_command_list_high_water(ui_ctx.command_list.idx);
#endif
}

bool
ui_end_if_unsettled(void) {
    if (ui_face_settle()) {
        return false;
    }
    ui_end_commands();
    return true;
}

/* Whether any canvas holds a face that lets what is under it show: with no
 * background to clear to, ui_end() would blend it over its own last paint
 * (ui_end_over() puts a backdrop back first). Out of line, so its walk
 * stays off ui_end()'s frame. */
#ifndef NDEBUG
static __attribute__((noinline)) bool
any_translucent_face(int n) {
    for (int i = 0; i < n && i < MU_ROOTLIST_SIZE; i++) {
        mu_Command* cmd = NULL;
        while (next_canvas_command(ui_ctx.root_list.items[i], &cmd)) {
            if (cmd->type == UI_COMMAND_SPRITE && ((const ui_sprite_command_t*)cmd)->sprite->alpha.pixels != NULL) {
                return true;
            }
        }
    }
    return false;
}
#endif

bool
ui_end(uint32_t background_rgb) {
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    finish_band_stats();
#endif
    ink_known = false; /* this paint's ink is not tracked */
    ui_band_fallbacks = 0;
    /* No framebuffer to paint: the bands replay it as gfx sends them. */
    if (gfx_frame_expanded() || gfx_mode_current()->layout == GFX_LAYOUT_BANDS) {
        ui_end_for_bands(background_rgb);
        return true;
    }
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    const int64_t began_us = band_stats_frames > 0 ? timing_now_us() : 0;
#endif
    ui_end_commands();
    FRAME_COST_BEGIN(paint_from);

    const int n = ui_ctx.root_list.idx;
    bool repaint[MU_ROOTLIST_SIZE] = {false};

    clear_vanished_canvases(background_rgb);
    mark_changed_canvases(n, repaint);
    assert(background_rgb != UI_NO_BACKGROUND || !any_translucent_face(n));
    propagate_repaint_over_overlaps(n, repaint);
    const bool drew = repaint_marked_canvases(n, repaint, background_rgb, NULL);

    ui_invalidated = false;
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    if (began_us != 0) {
        report_band_stats(0, timing_now_us() - began_us);
    }
#endif
    FRAME_COST_END(paint_from, "ui.paint");
    return drew;
}

/* The leaves within `within` that the frame's commands cover, clipped as
 * they draw; an opaque rect only with `opaque_rects`. */
static void
ui_ink(int n, const gfx_dirty_leaves_t* within, bool opaque_rects, gfx_dirty_leaves_t* out) {
    *out = (gfx_dirty_leaves_t){0};
    for (int i = 0; i < n && i < MU_ROOTLIST_SIZE; i++) {
        recti_t clip = GFX_SCREEN_RECT;
        mu_Command* cmd = NULL;
        mu_Rect r;
        while (next_clipped_command(ui_ctx.root_list.items[i], &cmd, &clip)) {
            if (cmd->type != MU_COMMAND_CLIP && (opaque_rects || cmd->type != MU_COMMAND_RECT)
                && command_rect(cmd, &r)) {
                gfx_dirty_leaves_add(out, within, recti_intersect(clip, ui_recti_from_mu(r)));
            }
        }
    }
}

/* Puts the backdrop back over every run of `leaves`, taking them. Inline:
 * its pointer call stays its caller's. */
static inline __attribute__((always_inline)) void
backdrop_over(ui_backdrop_fn paint_backdrop, gfx_dirty_leaves_t* leaves) {
    recti_t area;
    while (gfx_dirty_leaves_take(leaves, GFX_SCREEN_RECT, &area)) {
        paint_backdrop(area);
    }
}

/* Where the replay's area needs it, the backdrop back first: the whole
 * screen, a changed UI's old ink and new (outside them there is no UI to
 * wipe or redraw), or under every command over the dirt but an opaque rect,
 * so each blends over the backdrop alone. Inline: its pointer calls stay
 * its caller's. */
static inline __attribute__((always_inline)) void
put_back_backdrop(int n, ui_backdrop_fn paint_backdrop, bool changed, bool whole, replay_area_t* area) {
    if (whole) {
        paint_backdrop(GFX_SCREEN_RECT);
    } else if (changed) {
        area->fresh = NULL;
        area->dirt = ink_last;
        gfx_dirty_leaves_add(&area->dirt, &over_ink, GFX_SCREEN_RECT);
        over_under = area->dirt;
        backdrop_over(paint_backdrop, &over_under);
    } else if (area->fresh == NULL) {
        gfx_dirty_leaves(&area->dirt);
        ui_ink(n, &area->dirt, false, &over_under);
        backdrop_over(paint_backdrop, &over_under);
    }
}

/* A UI that is unchanged and only drawn under (the backdrop animating) is
 * replayed over just the places the backdrop painted fresh, or, without
 * them, over the dirt that left, the backdrop first put back under it. Once
 * the UI itself has changed, the backdrop goes back over its old ink and its
 * new, and the UI is replayed there; with no last paint to go by it is
 * painted whole and every canvas goes over it. */
bool
ui_end_over(ui_backdrop_fn paint_backdrop, const ui_fresh_t* fresh) {
    const bool given = fresh != NULL && !fresh->overflow;
    return ui_end_over_places(paint_backdrop, given ? fresh->rects : NULL, given ? fresh->count : 0);
}

bool
ui_end_over_places(ui_backdrop_fn paint_backdrop, const recti_t* fresh, int count) {
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    finish_band_stats();
#endif
    ui_band_fallbacks = 0;
    assert(gfx_mode_has_framebuffer(gfx_mode_current()) && !gfx_frame_expanded());
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    const int64_t began_us = band_stats_frames > 0 ? timing_now_us() : 0;
#endif
    ui_end_commands();
    FRAME_COST_BEGIN(paint_from);

    const int n = ui_ctx.root_list.idx;
    bool repaint[MU_ROOTLIST_SIZE] = {false};
    bool changed = take_vanished_canvases(NULL) > 0;
    for (int i = 0; i < n && i < MU_ROOTLIST_SIZE; i++) {
        changed = changed || canvas_itself_changed(ui_ctx.root_list.items[i]);
    }
    /* A replay draws nothing outside its area, so a canvas goes again only
     * where the area reaches it; above it, a canvas the area misses keeps
     * its pixels. */
    replay_area_t* area = &over_area;
    memset(area, 0, sizeof *area);
    area->fresh = fresh;
    area->fresh_count = count;
    /* Unchanged commands ink what they inked last frame. */
    if (changed || !ink_known) {
        memset(&over_every, UINT8_MAX, sizeof over_every);
        ui_ink(n, &over_every, true, &over_ink);
    }
    const bool whole = changed && (ui_invalidated || !ink_known);
    put_back_backdrop(n, paint_backdrop, changed, whole, area);
    for (int i = 0; i < n && i < MU_ROOTLIST_SIZE; i++) {
        repaint[i] = whole || canvas_in_area(ui_ctx.root_list.items[i], area);
    }
    const bool drew = repaint_marked_canvases(n, repaint, UI_NO_BACKGROUND, whole ? NULL : area);
    ink_last = over_ink;
    ink_known = true;

    ui_invalidated = false;
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    if (began_us != 0) {
        report_band_stats(0, timing_now_us() - began_us);
    }
#endif
    FRAME_COST_END(paint_from, "ui.paint");
    return drew;
}

/*
 * Band mode replay
 *
 * Band mode has no framebuffer to hash against, so ui_end()'s whole
 * changed/unchanged question does not apply; every band redraws every
 * frame regardless. What DOES matter is not walking or drawing a command
 * for a band it never reaches, the same reason a software rasterizer bins
 * shapes by row range instead of re-rasterizing the whole scene per band.
 */

typedef enum {
    UI_BAND_ENTRY_COMMAND,    /* replay via draw_command() */
    UI_BAND_ENTRY_FILL_RECT,  /* an opaque rect with no mu_Command behind it:
                                 a canvas's own background, or a queued
                                 overlay (ui_queue_band_overlay_rect()) */
    UI_BAND_ENTRY_CLIP_RESET, /* paint_canvas()'s own trailing draw_clear_clip(),
                                  replayed at the same point in the stream */
} ui_band_entry_kind_t;

typedef struct {
    union {
        const mu_Command* cmd;

        struct {
            mu_Rect rect;
            mu_Color color;
        };
    };

    ui_band_entry_kind_t kind;
    int y0, y1;  /* this entry's own row range, ignored when always is true */
    bool always; /* replay regardless of a band's own range: UI_BAND_ENTRY_CLIP_RESET,
                                and any command type command_rect() does not
                                recognise (currently just MU_COMMAND_CLIP, whose
                                effect is state for what follows, not pixels of
                                its own) */
} ui_band_entry_t;

#define UI_EXTRA_RECT_MAX 4

static ui_band_entry_t* ui_band_bin;
static bool ui_band_bin_initialized;

void
ui_band_init(void) {
    if (!ui_band_bin_initialized) {
        ui_band_bin_initialized = true;
        ui_band_bin = memory_alloc(UI_BAND_BIN_MAX * sizeof *ui_band_bin, MEMORY_PSRAM);
    }
}

static int ui_band_bin_count;
static uint32_t ui_band_overflow;
static uint32_t ui_band_background;
static bool ui_band_active;

typedef struct {
    recti_t rect;
    uint32_t rgb;
} ui_extra_rect_t;

static ui_extra_rect_t extra_rects[UI_EXTRA_RECT_MAX];
static int extra_rect_count;
static int replay_rect_count;

void
ui_queue_band_overlay_rect(int x, int y, int w, int h, uint32_t rgb) {
    if (extra_rect_count < UI_EXTRA_RECT_MAX) {
        extra_rects[extra_rect_count++] = (ui_extra_rect_t){{x, y, w, h}, rgb};
    }
}

/* The physical rect `cmd`'s own drawing would touch, after the transform:
 * geometry only, no colour or font-pass work. False means "no extent of its
 * own" (MU_COMMAND_CLIP), which callers take to mean "always replay". */
static bool
command_rect(const mu_Command* cmd, mu_Rect* out) {
    const affine2x_t t = ui_effective_transform();

    switch (cmd->type) {
        case MU_COMMAND_RECT: *out = ui_transform_mu_rect(t, cmd->rect.rect); return true;
        case UI_COMMAND_IMAGE: *out = ui_transform_mu_rect(t, ((const ui_image_command_t*)cmd)->rect); return true;
        case UI_COMMAND_SWATCHES: *out = ui_transform_mu_rect(t, ((const ui_swatch_command_t*)cmd)->rect); return true;
        case UI_COMMAND_SPRITE: *out = ui_transform_mu_rect(t, ((const ui_sprite_command_t*)cmd)->rect); return true;
        case MU_COMMAND_ICON: *out = ui_transform_mu_rect(t, cmd->icon.rect); return true;
        case MU_COMMAND_TEXT: {
            const ui_font_scaled_t fs = ui_resolve_font_scaled(cmd->text.font);
            const int tw = draw_font_text_width(fs.font, cmd->text.str, -1, fs.scale);
            const int th = draw_font_height(fs.font, fs.scale);
            const mu_Rect box = ui_transform_mu_rect(t, (mu_Rect){cmd->text.pos.x, cmd->text.pos.y, tw, th});
            int x0 = box.x;
            int y0 = box.y;
            int x1 = box.x + box.w;
            int y1 = box.y + box.h;
            if (cmd->text.color.a == 255) {
                ui_text_pass_t passes[UI_TEXT_MAX_PASSES];
                const int n = ui_text_passes(ui_text_style, passes, UI_TEXT_MAX_PASSES);
                for (int i = 0; i < n; i++) {
                    x0 = mathi_min(x0, box.x + passes[i].dx);
                    y0 = mathi_min(y0, box.y + passes[i].dy);
                    x1 = mathi_max(x1, box.x + box.w + passes[i].dx);
                    y1 = mathi_max(y1, box.y + box.h + passes[i].dy);
                }
            }
            *out = (mu_Rect){x0, y0, x1 - x0, y1 - y0};
            return true;
        }
        default: return false;
    }
}

/* Omitted clip commands carry state, but only omitted drawing can change
 * pixels beyond the retained prefix. Those bands replay the complete stream. */
static ui_band_entry_t*
bin_entry(const ui_band_entry_t* entry) {
    if (ui_band_bin != NULL && ui_band_bin_count < UI_BAND_BIN_MAX) {
        ui_band_entry_t* stored = &ui_band_bin[ui_band_bin_count++];
        *stored = *entry;
        return stored;
    }
    if (!entry->always) {
        for (int b = 0; b < GFX_HEIGHT / GFX_BAND_HEIGHT; b++) {
            const int row0 = b * GFX_BAND_HEIGHT;
            if (entry->y0 < row0 + GFX_BAND_HEIGHT && entry->y1 > row0) {
                ui_band_overflow |= UINT32_C(1) << b;
            }
        }
    }
    return NULL;
}

static void
bin_fill_rect(mu_Rect rect, mu_Color color) {
    const ui_band_entry_t entry = {
        .kind = UI_BAND_ENTRY_FILL_RECT, .rect = rect, .color = color, .y0 = rect.y, .y1 = rect.y + rect.h};
    (void)bin_entry(&entry);
}

/* Overflowed bands cannot hash omitted content, so remain dirty until their
 * complete stream fits the bin again. Other bands retain their hashes. */
#define UI_BAND_HASH_MAX (GFX_HEIGHT / GFX_BAND_HEIGHT)
_Static_assert(UI_BAND_HASH_MAX <= sizeof(uint32_t) * CHAR_BIT, "overflow mask holds every band");
static uint64_t ui_band_hash[UI_BAND_HASH_MAX];

/* Hashes whichever bound entries overlap [row0, row1): a COMMAND entry by
 * its own bytes (cmd->base.size is trustworthy: paint_canvas() already
 * relies on it the same way), a UI_BAND_ENTRY_FILL_RECT by its rect and
 * colour. Two
 * frames whose relevant entries hash the same drew the identical picture
 * in this band, mu_Command byte layout and all. */
static uint64_t
hash_band_entries(int row0, int row1) {
    uint64_t h = NAME_HASH64_OFFSET_BASIS;

    for (int i = 0; i < ui_band_bin_count; i++) {
        const ui_band_entry_t* e = &ui_band_bin[i];
        if (!e->always && !(e->y0 < row1 && e->y1 > row0)) {
            continue;
        }
        h = name_hash64_n(h, &e->kind, sizeof e->kind);
        switch (e->kind) {
            case UI_BAND_ENTRY_COMMAND: h = name_hash64_n(h, e->cmd, (size_t)e->cmd->base.size); break;
            case UI_BAND_ENTRY_FILL_RECT:
                h = name_hash64_n(h, &e->rect, sizeof e->rect);
                h = name_hash64_n(h, &e->color, sizeof e->color);
                break;
            case UI_BAND_ENTRY_CLIP_RESET: break;
        }
    }
    return h;
}

/* The UI's own half of the per-band dirty decision in band mode and in an
 * expanded frame, whose picture may leave most rows clean: marks a band
 * dirty (gfx_mark_dirty(), gfx_present.c) exactly when what would replay into it
 * changed since last frame, at that band's own full width: an entry's own
 * rect narrower than the band is not tracked per-entry here, only per-band. */
static void
mark_changed_ui_bands(void) {
    const gfx_mode_t* const mode = gfx_mode_current();
    const bool bands = mode->layout == GFX_LAYOUT_BANDS;
    if (!bands && !gfx_frame_expanded()) {
        return;
    }
    const int band_height = bands ? mode->band_height : GFX_BAND_HEIGHT;
    const int band_count = mode->height / band_height;

    for (int b = 0; b < band_count && b < UI_BAND_HASH_MAX; b++) {
        const int row0 = b * band_height;
        const uint64_t h = hash_band_entries(row0, row0 + band_height);
        const bool overflow = (ui_band_overflow & (UINT32_C(1) << b)) != 0;
        if (overflow || h != ui_band_hash[b]) {
            gfx_mark_dirty(0, row0, mode->width, band_height);
            ui_band_hash[b] = overflow ? 0 : h;
        }
    }
}

void
ui_clear_band_overlay(void) {
    ui_band_bin_count = 0;
    extra_rect_count = 0;
    ui_band_active = false;
    ui_band_overflow = 0;
}

void
ui_end_for_bands(uint32_t background_rgb) {
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    finish_band_stats();
    const int64_t began_us = band_stats_frames > 0 ? timing_now_us() : 0;
#endif
    ui_band_active = true;
    ui_band_overflow = 0;
    ui_band_fallbacks = 0;
    ui_band_background = background_rgb;
    ui_end_commands();
    FRAME_COST_BEGIN(paint_from);

    ui_band_bin_count = 0;
    const int n = ui_ctx.root_list.idx;

    for (int i = 0; i < n && i < MU_ROOTLIST_SIZE; i++) {
        const mu_Container* cnt = ui_ctx.root_list.items[i];

        if (background_rgb != UI_NO_BACKGROUND) {
            bin_fill_rect(canvas_physical_rect(cnt), ui_rgb(background_rgb));
        }

        mu_Command* cmd = NULL;
        while (next_canvas_command(cnt, &cmd)) {
            ui_band_entry_t entry = {.kind = UI_BAND_ENTRY_COMMAND, .cmd = cmd};
            mu_Rect rect = {0};
            entry.always = !command_rect(cmd, &rect);
            entry.y0 = rect.y;
            entry.y1 = rect.y + rect.h;
            (void)bin_entry(&entry);
        }

        const ui_band_entry_t reset = {.kind = UI_BAND_ENTRY_CLIP_RESET, .cmd = cnt->tail, .always = true};
        (void)bin_entry(&reset);
    }

    for (int i = 0; i < extra_rect_count; i++) {
        const ui_extra_rect_t* r = &extra_rects[i];
        bin_fill_rect(ui_mu_from_recti(r->rect), ui_rgb(r->rgb));
    }
    replay_rect_count = extra_rect_count;
    extra_rect_count = 0;
    mark_changed_ui_bands();
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    ui_band_cost_us = began_us != 0 ? timing_now_us() - began_us : 0;
    ui_band_stats_pending = began_us != 0;
#endif
    FRAME_COST_END(paint_from, "ui.paint");
}

static bool
band_overflows(int row0, int row1) {
    for (int b = 0; b < UI_BAND_HASH_MAX; b++) {
        if (b * GFX_BAND_HEIGHT < row1 && (b + 1) * GFX_BAND_HEIGHT > row0
            && (ui_band_overflow & (UINT32_C(1) << b)) != 0) {
            return true;
        }
    }
    return false;
}

static void
replay_full_band(void) {
    for (int i = 0; i < ui_ctx.root_list.idx; i++) {
        const mu_Container* cnt = ui_ctx.root_list.items[i];
        if (ui_band_background != UI_NO_BACKGROUND) {
            const mu_Rect r = canvas_physical_rect(cnt);
            draw_rect(r.x, r.y, r.w, r.h, RGB565BE(ui_band_background));
        }
        paint_canvas(cnt, NULL);
    }
    for (int i = 0; i < replay_rect_count; i++) {
        const ui_extra_rect_t* r = &extra_rects[i];
        draw_rect(r->rect.x, r->rect.y, r->rect.w, r->rect.h, RGB565BE(r->rgb));
    }
}

static void
replay_binned_band(int row0, int row1) {
    for (int i = 0; i < ui_band_bin_count; i++) {
        const ui_band_entry_t* e = &ui_band_bin[i];
        if (!e->always && !(e->y0 < row1 && e->y1 > row0)) {
            continue;
        }
        switch (e->kind) {
            case UI_BAND_ENTRY_COMMAND: draw_command(e->cmd); break;
            case UI_BAND_ENTRY_FILL_RECT:
                draw_rect(e->rect.x, e->rect.y, e->rect.w, e->rect.h, mu_color_to_gfx(e->color));
                break;
            case UI_BAND_ENTRY_CLIP_RESET: draw_clear_clip();
#ifndef ESP_PLATFORM
                if (ui_canvas_painted_for_test != NULL) {
                    for (int root = 0; root < ui_ctx.root_list.idx; root++) {
                        const mu_Container* cnt = ui_ctx.root_list.items[root];
                        if (cnt->tail == e->cmd) {
                            ui_canvas_painted_for_test(cnt);
                        }
                    }
                }
#endif
                break;
        }
    }
    draw_clear_clip();
}

void
ui_replay_band(int row0, int row1) {
    if (!ui_band_active) {
        return;
    }
#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    const int64_t began_us = ui_band_stats_pending && band_stats_frames > 0 ? timing_now_us() : 0;
#endif
    if (band_overflows(row0, row1)) {
        ui_band_fallbacks++;
        replay_full_band();
    } else {
        replay_binned_band(row0, row1);
    }

#if defined(ESP_PLATFORM) && CONFIG_LAUNCHER_DEVELOPMENT
    if (began_us != 0) {
        ui_band_cost_us += timing_now_us() - began_us;
    }
#endif
}

uint32_t
ui_band_fallback_count(void) {
    return ui_band_fallbacks;
}
