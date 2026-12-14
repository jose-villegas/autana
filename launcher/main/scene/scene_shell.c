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
 * it), so the next compose writes every row; scene_shell_keep_picture() says
 * it holds the picture still. */
static bool picture_painted_over;

/* This frame's picture is in the framebuffer, unlined: scene_shell_backdrop()
 * can put it back. */
static bool backdrop_ready;

/* What follows a compose: the rects it rewrote expanded to the screen or, with
 * no expansion but a framebuffer, handed to the UI to paint over. Not
 * inlined, for the same reason. */
static __attribute__((noinline)) void
finish_compose(bool expanded, const scene_target_t* target) {
    recti_t rects[RASTER_RECTS_MAX];
    const int count = render_context_rects(render_context_main(), rects);
    if (expanded) {
        const bool blended = render_context_upscale_filter(render_context_main()) == UPSCALE_FILTER_SURFACE;
        gfx_expand_frame(blended, rects, count);
    } else if (target->pixels != NULL) {
        for (int i = 0; i < count; i++) {
            gfx_mark_dirty(rects[i].x, rects[i].y, rects[i].w, rects[i].h);
        }
        backdrop_ready = !render_context_has_overlay(render_context_main());
        render_context_overlay(render_context_main(), GFX_WIDTH, GFX_HEIGHT);
        picture_painted_over = true;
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
    backdrop_ready = false;
    if (picture_painted_over) {
        picture_painted_over = false;
        (void)render_context_compose(render_context_main(), NULL, NULL, NULL);
    }
    scene_target_t target;
    fill_target(&target);
    /* Partial redraw rewrites some rows only; otherwise these are all of them. */
    const bool expanded =
        drawn ? render_context_compose(render_context_main(), target.pixels, target.half_pixels, target.half_seams)
              : scene_compose(dt_ms, display_quarter_now(), &target);
    note_shown(expanded, &target);
    finish_compose(expanded, &target);
    return expanded;
}

bool
scene_shell_compose_drawn(void) {
    return compose_picture(0, true);
}

void
scene_shell_compose(uint32_t dt_ms) {
    backdrop_ready = false;
    if (scene_has_active_camera()) {
        (void)compose_picture(dt_ms, false);
    }
}

bool
scene_shell_backdrop_ready(void) {
    return backdrop_ready;
}

int
scene_shell_composed_rects(recti_t rects[RASTER_RECTS_MAX]) {
    return backdrop_ready ? render_context_rects(render_context_main(), rects) : 0;
}

void
scene_shell_backdrop(recti_t area) {
    assert(backdrop_ready);
    area = recti_intersect(area, GFX_SCREEN_RECT);
    const bool again = render_context_compose_again(render_context_main(), gfx_framebuffer(), area);
    assert(again);
    (void)again;
    gfx_mark_dirty(area.x, area.y, area.w, area.h);
}

void
scene_shell_keep_picture(void) {
    picture_painted_over = false;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void
scene_shell_checkpoint_capture(checkpoint_t* saved) {
    scene_draw_checkpoint_capture(saved);
    render_context_checkpoint_capture(saved, render_context_main());
}

bool
scene_shell_checkpoint_prepare(checkpoint_t* saved) {
    return render_context_checkpoint_prepare(saved, render_context_main());
}
#endif
