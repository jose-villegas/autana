#include "scene/scene_shell.h"

#include <assert.h>
#include "core/checkpoint.h"
#include "scene/scene_internal.h"

#include "display/display.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "render/context/render_context.h"
#include "render/record/frame_record.h"

void
scene_shell_render(uint32_t dt_ms) {
    scene_render(dt_ms, display_quarter_now(), GFX_WIDTH, GFX_HEIGHT);
}

/* Where the frame composes: the framebuffer, and the half picture and its
 * seams unless an overlay or the filter has no use for them. Not inlined: a
 * leaf off the compose chain's deepest frames. */
static __attribute__((noinline)) void
fill_target(scene_target_t* target) {
    gfx_color_t* full = gfx_mode_has_framebuffer(gfx_mode_current()) ? gfx_framebuffer() : NULL;
    const bool overlay = render_context_has_overlay(render_context_main());
    const bool blended = render_context_upscale_filter(render_context_main()) == UPSCALE_FILTER_SURFACE;
    *target = (scene_target_t){full, GFX_WIDTH, GFX_HEIGHT, overlay ? NULL : gfx_half_picture(),
                               overlay || !blended ? NULL : gfx_half_seams()};
}

/* The framebuffer may hold more than the composed picture (the UI paints over
 * it), so the next compose writes every row, unless this frame's UI put the
 * picture back under itself (scene_shell_keep_picture()). */
static bool picture_painted_over;

/* This frame's picture is in the full framebuffer with no debug lines over
 * it, and `composed_rows` the full rows its compose wrote (none when it
 * composed nothing). */
static bool framebuffer_picture;
static recti_t composed_rows;

/* What follows a compose: the rects it rewrote expanded to the screen or, with
 * no expansion but a framebuffer, handed to the UI to paint over. A frame
 * that composed nothing marks nothing. Not inlined, for the same reason. */
static __attribute__((noinline)) void
finish_compose(bool expanded, bool composed, const scene_target_t* target) {
    recti_t rects[RASTER_RECTS_MAX];
    render_context_t* context = render_context_main();
    const int count = composed ? render_context_rects(context, rects) : 0;
    if (expanded) {
        const bool blended = render_context_upscale_filter(context) == UPSCALE_FILTER_SURFACE;
        gfx_expand_frame(blended, rects, count);
    } else if (target->pixels != NULL) {
        for (int i = 0; i < count; i++) {
            gfx_mark_dirty(rects[i].x, rects[i].y, rects[i].w, rects[i].h);
        }
        picture_painted_over = true; /* the UI paints after this, unless it keeps the picture */
        framebuffer_picture = gfx_mode_current()->layout == GFX_LAYOUT_FULL_FB && !render_context_has_overlay(context);
        if (composed) {
            composed_rows =
                recti_from_edges(0, render_context_rows_first(context), GFX_WIDTH, render_context_rows_end(context));
        }
        render_context_overlay(context, GFX_WIDTH, GFX_HEIGHT);
    }
}

/* The whole picture the compose wrote, before any overlay paints on it. */
static void
note_shown(bool expanded, const scene_target_t* target) {
    if (expanded) {
        frame_record_note_shown(target->half_pixels, GFX_WIDTH / 2, GFX_HEIGHT / 2);
    } else {
        frame_record_note_shown(target->pixels, target->width, target->height);
    }
}

static bool
compose_picture(uint32_t dt_ms, bool drawn) {
    framebuffer_picture = false;
    composed_rows = recti_empty();
    if (picture_painted_over) {
        (void)render_context_compose(render_context_main(), NULL, NULL, NULL);
        picture_painted_over = false;
    }
    scene_target_t target;
    fill_target(&target);
    /* Partial redraw rewrites some rows only; otherwise these are all of them. */
    const bool expanded =
        drawn ? render_context_compose(render_context_main(), target.pixels, target.half_pixels, target.half_seams)
              : scene_compose(dt_ms, display_quarter_now(), &target);
    note_shown(expanded, &target);
    finish_compose(expanded, drawn || scene_composed(), &target);
    return expanded;
}

bool
scene_shell_compose_drawn(void) {
    return compose_picture(0, true);
}

/* A frame that composes nothing may still be painted over (a menu over a
 * paused scene): it leaves the next compose to write every row. */
void
scene_shell_compose(uint32_t dt_ms) {
    if (scene_has_active_camera()) {
        (void)compose_picture(dt_ms, false);
    } else {
        framebuffer_picture = false;
        picture_painted_over = true;
    }
}

/* Asked live, so a scene torn down since the compose (its scratch dropped)
 * is never drawn from. */
static bool
backdrop_ready(void) {
    return framebuffer_picture && render_context_can_compose_again(render_context_main(), gfx_framebuffer());
}

bool
scene_shell_backdrop_ready(recti_t* composed) {
    *composed = composed_rows;
    return backdrop_ready();
}

/* Writes `area` of the picture again, marking it drawn. */
static void
compose_again(recti_t area) {
    if (!recti_is_empty(area) && render_context_compose_again(render_context_main(), gfx_framebuffer(), area)) {
        gfx_mark_dirty(area.x, area.y, area.w, area.h);
    }
}

void
scene_shell_backdrop(recti_t area) {
    area = recti_intersect(area, GFX_SCREEN_RECT);
    compose_again(recti_intersect(area, recti_from_edges(0, 0, GFX_WIDTH, composed_rows.y)));
    compose_again(recti_intersect(area, recti_from_edges(0, recti_bottom(composed_rows), GFX_WIDTH, GFX_HEIGHT)));
}

void
scene_shell_keep_picture(void) {
    if (backdrop_ready()) {
        picture_painted_over = false;
    }
}

void
scene_shell_forget_picture(void) {
    picture_painted_over = true;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void
scene_shell_checkpoint_capture(checkpoint_t* saved) {
    scene_draw_checkpoint_capture(saved);
    render_context_checkpoint_capture(saved, render_context_main());
}

bool
scene_shell_checkpoint_prepare(checkpoint_t* saved) {
    return scene_draw_checkpoint_prepare(saved) && render_context_checkpoint_prepare(saved, render_context_main());
}
#endif
