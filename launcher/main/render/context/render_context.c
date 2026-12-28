#include "render/context/render_context.h"
#include "core/checkpoint.h"

#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "build/build_variant.h"
#include "core/memory.h"
#include "core/timing.h"
#include "gfx/present/gfx_present.h"
#include "profile/frame_cost.h"
#include "render/context/render_context_internal.h"
#include "render/record/frame_record.h"

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
#include "render/view/raster_boxes.h"
#include "render/view/raster_copies.h"
#include "render/view/raster_cull_view.h"
#include "render/view/raster_meshlets.h"
#include "render/view/raster_overdraw.h"
#include "render/view/raster_probes.h"
#include "render/view/raster_show.h"
#include "render/view/raster_wireframe.h"

static raster_attachment_t
curve_lod_view(void* state) {
    (void)state;
    return (raster_attachment_t){.curve_lod_tint = true};
}

static const render_debug_view_t views[] = {
    {.name = "depth", .attachment = raster_depth_view},
    {.name = "tiles", .attachment = raster_depth_tiles_view},
    {.name = "meshlets", .state_bytes = sizeof(raster_meshlets_t), .attachment = raster_meshlets_view},
    {.name = "cull",
     .state_bytes = sizeof(raster_cull_t),
     .attachment = raster_cull_view,
     .second_view = raster_cull_second_view,
     .overlay = raster_cull_overlay},
    {.name = "boxes",
     .state_bytes = sizeof(raster_boxes_t),
     .attachment = raster_boxes_view,
     .overlay = raster_boxes_overlay},
    {.name = "probes",
     .state_bytes = sizeof(raster_probes_t),
     .attachment = raster_probes_view,
     .overlay = raster_probes_overlay,
     .needs_probes = true},
    {.name = "overdraw", .state_bytes = sizeof(raster_overdraw_t), .attachment = raster_overdraw_view},
    {.name = "copies", .state_bytes = sizeof(raster_copies_t), .attachment = raster_copies_view},
    {.name = "triangles", .state_bytes = sizeof(raster_meshlets_t), .attachment = raster_triangles_view},
    {.name = "curve-lod", .attachment = curve_lod_view, .needs_curves = true},
    {.name = "wireframe",
     .state_bytes = sizeof(raster_wireframe_t),
     .attachment = raster_wireframe_view,
     .overlay = raster_wireframe_overlay},
};
_Static_assert(RENDER_DEBUG_VIEW_COUNT == sizeof views / sizeof views[0], "view table length");
#endif

const render_debug_view_t*
render_context_debug_view(int view) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    return view > RENDER_DEBUG_VIEW_SHADED && view <= RENDER_DEBUG_VIEW_COUNT ? &views[view - 1] : NULL;
#else
    (void)view;
    return NULL;
#endif
}

const char*
render_context_debug_view_name(int view) {
    if (view == RENDER_DEBUG_VIEW_SHADED) {
        return "shaded";
    }
    const render_debug_view_t* row = render_context_debug_view(view);
    return row == NULL ? NULL : row->name;
}

int
render_context_debug_view_named(const char* name) {
    for (int i = RENDER_DEBUG_VIEW_SHADED; i <= RENDER_DEBUG_VIEW_COUNT; i++) {
        const char* row = render_context_debug_view_name(i);
        if (row != NULL && strcmp(name, row) == 0) {
            return i;
        }
    }
    return RENDER_DEBUG_VIEW_UNKNOWN;
}

void
render_context_print_debug_views(FILE* out) {
    (void)fputs(render_context_debug_view_name(RENDER_DEBUG_VIEW_SHADED), out);
    for (int i = RENDER_DEBUG_VIEW_SHADED + 1; i <= RENDER_DEBUG_VIEW_COUNT; i++) {
        const char* name = render_context_debug_view_name(i);
        if (name != NULL) {
            (void)fprintf(out, ", %s", name);
        }
    }
}

static render_context_t main_context = RENDER_CONTEXT_DEFAULT;

render_context_t*
render_context_main(void) {
    return &main_context;
}

/* The last frame's choices, as frame_record reads them. */
static frame_record_context_t
recorded(const render_context_t* c) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    const render_view_t* view = &c->frame_view;
#else
    const render_view_t* view = NULL;
#endif
    return (frame_record_context_t){view, &c->settings, &c->steer, &c->frame, c->scale_percent};
}

/* Out of line, so the draw's own stack frame does not hold the record context. */
static __attribute__((noinline)) void
record_before_draw(const render_context_t* c, const r3d_instance_t* instances, int count) {
    const frame_record_context_t context = recorded(c);
    frame_record_before_draw(&context, &c->raster, instances, count);
}

void
render_context_record_frame(const render_context_t* context, uint32_t dt_ms) {
    const frame_record_context_t recorded_context = recorded(context);
    frame_record_frame(&recorded_context, &context->raster, dt_ms);
}

void
render_context_drop_scratch(render_context_t* c) {
    if (c->take == NULL) {
        memory_free(c->scratch);
    }
    raster_curve_storage_free(&c->curve_storage);
    c->scratch = NULL;
    c->scratch_bytes = 0;
    c->raster.scratch = NULL;
    render_partial_forget(&c->partial); /* the picture went with it */
    c->composed_again = NULL;
    render_settle_release(&c->settle);
}

static void
free_view_state(render_context_t* c) {
    memory_free(c->debug_view_state);
    c->debug_view_state = NULL;
}

void
render_context_release(render_context_t* c) {
    render_context_drop_scratch(c);
    framegen_target_free(&c->framegen);
    render_settle_release(&c->settle);
    free_view_state(c);
    const memory_take_fn take = c->take;
    *c = RENDER_CONTEXT_DEFAULT;
    c->take = take;
}

void
render_context_set_take(render_context_t* c, memory_take_fn take) {
    render_context_drop_scratch(c);
    c->take = take;
}

/* Frame generation's measurements, gone: the next pair measures them. */
static void
forget_costs(render_context_t* c) {
    c->generated_us = 0;
    c->drawn_in_row = 0;
    c->paying = false;
}

void
render_context_forget(render_context_t* c) {
    render_partial_forget(&c->partial);
    c->composed_again = NULL;
    raster_split_forget(&c->split);
    c->raster.pick_round = 0; /* the first frame picks every instance */
    c->kept = false;
    forget_costs(c); /* a new scene or view measures its own */
}

void
render_context_skip(render_context_t* c) {
    c->priced = false;
}

void
render_context_set_frame_generation(render_context_t* c, bool on) {
    /* A caller may set it every frame: only a change forgets the generated cost. */
    if (on == c->generating) {
        return;
    }
    c->generating = on;
    forget_costs(c);
    if (!on) {
        framegen_target_free(&c->framegen);
    }
}

void
render_context_set_changed(render_context_t* c, const box3f_t* boxes, int count) {
    render_partial_set_changed(&c->partial, boxes, count);
}

void
render_context_set_batches(render_context_t* c, const r3d_batch_draw_t* batches, int count) {
    c->raster.batches = batches; /* the raster keeps them, so its census reads them after the draw */
    c->raster.batch_count = count;
    c->batches_set = true;
}

void
render_context_set_scale(render_context_t* c, int percent) {
    assert(percent > 0 && percent <= 100);
    c->scale_percent = percent;
    c->raster_size = (resolution_step_t){0};
}

void
render_context_set_raster_size(render_context_t* c, resolution_step_t size) {
    assert(size.width > 0 && size.height > 0);
    c->policy = RENDER_FIXED;
    c->raster_size = size;
}

void
render_context_set_dynamic_resolution(render_context_t* c, const resolution_config_t* config,
                                      const resolution_model_t* model, int first_step) {
    c->raster_size = (resolution_step_t){0};
    render_partial_forget(&c->partial); /* the next frame is the new policy's, drawn whole */
    c->still_over = false;
    if (config == NULL) {
        c->policy = RENDER_FIXED;
        return;
    }
    c->ladder = *config;
    c->budget = resolution_budget(config->budget_us);
    c->frame.unscaled_us = 0;
    c->shown_at_us = 0;
    c->priced = false;
    c->chose_at_us = 0;
    c->policy = model == NULL ? RENDER_STEPPED : RENDER_PREDICTED;
    if (c->policy == RENDER_STEPPED) {
        resolution_control_init(&c->control, &c->ladder, first_step);
    } else {
        resolution_predict_init(&c->predict, &c->ladder, model, first_step);
    }
}

void
render_context_set_debug_view(render_context_t* c, int view) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    const render_debug_view_t* row = render_context_debug_view(view);
    if (view != RENDER_DEBUG_VIEW_SHADED && row == NULL) {
        return;
    }
    if (c->debug_view == view && (view == RENDER_DEBUG_VIEW_SHADED || c->raster.attachment_count != 0)) {
        return;
    }
    free_view_state(c);
    c->debug_view = RENDER_DEBUG_VIEW_SHADED;
    c->raster.attachment_count = 0;
    c->raster.attachments = NULL;
    if (row == NULL) {
        return;
    }
    if (row->state_bytes != 0) {
        c->debug_view_state = memory_alloc(row->state_bytes, MEMORY_APP);
        if (c->debug_view_state == NULL) {
            return;
        }
        memset(c->debug_view_state, 0, row->state_bytes);
    }
    c->debug_view_attachment = row->attachment(c->debug_view_state);
    c->debug_view_attached[0] = &c->debug_view_attachment;
    c->raster.attachments = c->debug_view_attached;
    c->raster.attachment_count = 1;
    c->debug_view = view;
#else
    (void)c;
    (void)view;
#endif
}

/* The step the policy last chose, or -1 at the fixed scale. */
static int
current_step(const render_context_t* c) {
    if (c->policy == RENDER_FIXED) {
        return -1;
    }
    return c->policy == RENDER_STEPPED ? c->control.step : c->predict.step;
}

image_format_t
render_context_debug_view_widest(void) {
    image_format_t widest = 0;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    for (size_t i = 0; i < sizeof views / sizeof views[0]; i++) {
        const image_format_t format = views[i].attachment(NULL).format;
        if (IMAGE_PITCH(format, 1) > IMAGE_PITCH(widest, 1)) {
            widest = format;
        }
    }
#endif
    return widest;
}

/* The scratch the raster needs as it stands, and in a build that can show a
 * debug view no less than with the widest view's pixels: showing a view, or
 * another after it, then needs no larger block; one row more at its tail
 * (RENDER_COMPOSE_AGAIN_ROW_BYTES). Keep the attachment
 * locals off the raster draw's stack chain. */
static __attribute__((noinline)) size_t
scratch_bytes_with_view(render_context_t* c) {
    size_t needed = raster_scratch_bytes(&c->raster);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    if (c->raster.attachment_count <= (int)(sizeof c->debug_view_attached / sizeof c->debug_view_attached[0])) {
        const raster_attachment_t widest = {.format = render_context_debug_view_widest()};
        const raster_attachment_t* const attached[] = {&widest};
        const raster_attachment_t* const* shown = c->raster.attachments;
        const int count = c->raster.attachment_count;
        c->raster.attachments = attached;
        c->raster.attachment_count = 1;
        const size_t with_widest = raster_scratch_bytes(&c->raster);
        c->raster.attachment_count = count;
        c->raster.attachments = shown;
        needed = with_widest > needed ? with_widest : needed;
    }
#endif
    return needed + RENDER_COMPOSE_AGAIN_ROW_BYTES;
}

/* The scratch this draw needs. Dynamic resolution needs the finest step's,
 * so a step never allocates. */
static size_t
scratch_needed(render_context_t* c) {
    const int width = c->raster.width;
    const int height = c->raster.height;
    if (c->policy != RENDER_FIXED) {
        c->raster.width = c->ladder.steps[0].width;
        c->raster.height = c->ladder.steps[0].height;
    }
    const size_t needed = scratch_bytes_with_view(c);
    c->raster.width = width;
    c->raster.height = height;
    return needed;
}

/* False when the scratch is too small for this draw and no larger
 * one could be had. */
static bool
fit_scratch(render_context_t* c) {
    const size_t needed = scratch_needed(c);
    if (needed > c->scratch_bytes) {
        /* A taken block cannot grow or be freed: a larger need takes a new
         * one and abandons the old to its lender. The need grows with the
         * instances and the size drawn at, at most to the destination's, so
         * a lender that gives back per scene loses a few blocks at most. A
         * refused take keeps the old block for the draws it still fits. */
        void* grown = NULL;
        if (c->take != NULL) {
            grown = c->take(needed, _Alignof(max_align_t));
        } else {
            render_context_drop_scratch(c); /* the heap may need its bytes for the larger one */
            grown = memory_alloc(needed, MEMORY_APP);
        }
        if (grown == NULL) {
            c->raster.scratch = NULL;
            render_partial_forget(&c->partial); /* this frame's changes go undrawn */
            return false;
        }
        render_context_drop_scratch(c);
        c->scratch = grown;
        c->scratch_bytes = needed;
    }
    c->raster.scratch = c->scratch;
    return true;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Where the frame's second view was drawn from. Not inlined: the pose's
 * maths stay off the draw's frame, under the deepest raster chain. */
static __attribute__((noinline)) void
note_observed(render_context_t* c, const transformf_t* observer, const render_view_t* second) {
    c->observed = true;
    c->observed_from = observer != NULL ? *observer : render_view_pose(second);
}

/* The debug view's second draw, when it asks for one, every cluster kept. */
static void
draw_second_view(render_context_t* c) {
    const render_debug_view_t* row = render_context_debug_view(c->debug_view);
    if (row == NULL || row->second_view == NULL) {
        return;
    }
    /* Its own views and clusters: none may steer the frame's core split, and
     * the hook reads the settings the frame drew with; only its own draw has
     * cull off, set in place, as a copy would cost the draw chain's stack. */
    if (c->frame.settled_rows != 0) {
        c->raster.split = NULL;
        c->raster.picks_levels = false;
        (void)raster_census(&c->raster, &c->frame_view);
        c->raster.picks_levels = true;
        c->raster.split = &c->split;
    }
    const transformf_t* observer = c->observing ? &c->observer : NULL;
    render_view_t* second = &c->second;
    bool listed = false;
    while (row->second_view(c->debug_view_state, &c->raster, observer, second, &listed)) {
        if (!c->observed) {
            note_observed(c, observer, second);
        }
        c->raster.split = NULL;
        c->raster.picks_levels = false;
        if (listed) {
            (void)raster_draw_culled(&c->raster, second);
        } else {
            const bool cull = c->drawn_settings.cull;
            c->drawn_settings.cull = false;
            (void)raster_draw(&c->raster, second);
            c->drawn_settings.cull = cull;
        }
        c->raster.split = &c->split;
        c->raster.picks_levels = true;
        listed = false;
    }
}
#endif

/* Whether the last generated frame cost under (100 - FRAMEGEN_GAIN_PERCENT)%
 * of the last drawn one, or while paying already, under all of it. While the
 * drawn size changes the two were drawn at different sizes; the next pair
 * corrects it. */
static bool
generation_pays(const render_context_t* c) {
    const int share = c->paying ? 100 : 100 - FRAMEGEN_GAIN_PERCENT;
    return c->generating && c->generated_us != 0 && (int64_t)c->generated_us * 100 < (int64_t)c->drawn_us * share;
}

/* Whether this frame is drawn as a held one: a view partial redraw holds
 * (render_partial_still()), at the top step under dynamic resolution or, once
 * handed back (still_over), at the policy's. Such a frame is never generated.
 * Before aim_raster() it reads the raster as the last frame left it; a stale
 * match only draws a frame that could have been warped. */
static bool
drawn_held(const render_context_t* c, const render_view_t* view) {
    return render_partial_still(&c->partial, &c->raster, view);
}

/* Whether this frame can be warped from the kept one: generation on, a drawn
 * frame kept, no debug view, the same viewport, and not drawn held (a warp
 * to a held view shows nothing new); and it pays (the last verdict, kept in
 * `paying`), has not been measured, or is due to be measured again. */
static bool
can_generate(render_context_t* c, const render_view_t* view) {
    const raster_t* r = &c->raster;
    const viewport_t a = c->kept_view.viewport;
    const viewport_t b = view->viewport;
    c->paying = generation_pays(c);
    const bool worth = c->generated_us == 0 || c->drawn_in_row >= FRAMEGEN_RETRY_DRAWN || c->paying;
    if (!c->generating || !worth || !c->kept || r->attachment_count != 0 || a.width != b.width || a.height != b.height
        || a.quarter != b.quarter) {
        return false;
    }
    return !drawn_held(c, view);
}

/* The kept frame warped to `view` into the framegen target, which compose shows. */
bool
render_context_generate(render_context_t* c, const render_view_t* view) {
    render_settle_forget(&c->settle);
    c->frame.settle_us = 0;
    c->frame.settled_rows = 0;
    if (!c->kept) {
        return false;
    }
    if (c->framegen.width != c->raster.width || c->framegen.height != c->raster.height) {
        framegen_target_free(&c->framegen);
        if (!framegen_target_alloc(&c->framegen, c->raster.width, c->raster.height)) {
            return false;
        }
    }
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    c->observed = false;
    c->frame_view = *view;
#endif
    const int64_t began_us = timing_now_us();
    FRAME_COST_BEGIN(warped_from);
    framegen_warp(&c->raster, &c->kept_view, view, &c->framegen);
    FRAME_COST_END(warped_from, FRAMEGEN_STAGE_WARP_NAME);
    FRAME_COST_BEGIN(filled_from);
    (void)framegen_fill(&c->raster, &c->framegen);
    FRAME_COST_END(filled_from, FRAMEGEN_STAGE_FILL_NAME);
    c->frame.draw_us = (int32_t)(timing_now_us() - began_us);
    c->frame.generated = true;
    c->frame.unchanged = false;
    c->raster.first_row = c->raster.end_row = 0;
    c->raster.rect_count = 0;
    c->kept = false; /* FRAMEGEN_SHOWN_PER_DRAWN: the next frame is drawn */
    c->drawn_in_row = 0;
    return true;
}

/* No row changed, but picks are owed (render_partial_picks_owed(), or a
 * steer that moved its tolerance last round and has yet to see it drawn):
 * a census makes them, and true when one changed a cut or the depth scale,
 * the census list then drawn over every row. */
static bool
census_changed(render_context_t* c, const render_view_t* view) {
    raster_t* r = &c->raster;
    const render_lod_settings_t lod = raster_settings(r).lod;
    const bool steering = lod.triangle_budget > 0 && !c->steer.settled;
    if (!steering && !render_partial_picks_owed(&c->partial, lod.pick_every)) {
        return false;
    }
    c->frame.stats = raster_census(r, view);
    if (!raster_census_changed(r)) {
        r->pick_round++; /* the census took this frame's share */
        return false;
    }
    c->frame.stats.segments_dropped = raster_draw_culled(r, view);
    return true;
}

/* The rows partial redraw plans, drawn; false when none changed, so the
 * picture stays as it is. A draw that changed its depth scale or a level
 * pick drew every row. */
static bool
draw_partial(render_context_t* c, const render_view_t* view) {
    raster_t* r = &c->raster;
    int rect_count;
    const render_rows_t rows = render_partial_rows(&c->partial, r, view, c->drawn_rects, &rect_count);
    render_partial_set_changed(&c->partial, NULL, -1);
    if (rows.first == rows.end) {
        c->frame.unchanged = !census_changed(c, view);
        return !c->frame.unchanged;
    }
    /* Rects narrower than the picture keep its other columns, even across every row. */
    const bool every_row = rect_count == 0;
    r->first_row = every_row ? 0 : rows.first;
    r->end_row = every_row ? 0 : rows.end;
    r->rect_count = rect_count;
    c->frame.stats = raster_draw(r, view);
    if (raster_drew_every_row(r)) {
        r->first_row = 0;
        r->end_row = 0;
        r->rect_count = 0;
    }
    return true;
}

/* The frame's bookkeeping as a draw begins: nothing generated, kept or unchanged yet. */
static __attribute__((noinline)) void
begin_draw(render_context_t* c) {
    c->frame.generated = false;
    c->frame.unchanged = false;
    c->frame.settle_us = 0;
    c->frame.settled_rows = 0;
    c->kept = false;
    if (c->drawn_in_row < FRAMEGEN_RETRY_DRAWN) {
        c->drawn_in_row++;
    }
    c->frame.predicted_us = 0;
    c->still_judged = false;
    c->handed_back = false;
}

/* Aims the raster at this frame's instances, size and destination. */
static __attribute__((noinline)) void
aim_raster(render_context_t* c, const r3d_instance_t* instances, int count, const render_view_t* view, uint16_t clear) {
    const int step = current_step(c);
    raster_t* r = &c->raster;
    r->split = &c->split;
    r->rects = c->drawn_rects;
    r->curve_storage = &c->curve_storage;
    r->steer = &c->steer;
    r->picks_levels = true;
    c->drawn_settings = render_settings_tuned(&c->settings);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    /* A view that shows curves draws them, picked when the run opened or mid-run alike. */
    const render_debug_view_t* shown = render_context_debug_view(c->debug_view);
    c->drawn_settings.curves |= shown != NULL && shown->needs_curves;
#endif
    r->settings = &c->drawn_settings;
    r->instances = instances;
    r->instance_count = count;
    r->width = step < 0 ? view->viewport.width * c->scale_percent / 100 : c->ladder.steps[step].width;
    r->height = step < 0 ? view->viewport.height * c->scale_percent / 100 : c->ladder.steps[step].height;
    r->present = view->present;
    if (c->raster_size.width > 0) {
        r->width = c->raster_size.width;
        r->height = c->raster_size.height;
    } else {
        r->height = raster_present_size((resolution_step_t){r->width, r->height}, r->present).height;
    }
    r->clear = clear;
    r->upscaled = true; /* render_context_compose() names the picture */
    r->destination_width = view->viewport.width;
    r->destination_height = view->viewport.height;
}

/* Under dynamic resolution a held camera draws as partial redraw does, at
 * the top step, until one such frame costs more than the budget; then at the
 * policy's step (aim_handed_back()) until the view changes. True when this
 * frame takes the top-step path. */
static bool
aim_still(render_context_t* c, const render_view_t* view, bool held) {
    raster_t* r = &c->raster;
    if (!render_partial_same_view(&c->partial, view)) {
        c->still_over = false;
    }
    if (c->policy == RENDER_FIXED || !held || c->still_over) {
        return false;
    }
    const resolution_step_t top = c->ladder.steps[c->ladder.top];
    r->width = top.width;
    r->height = raster_present_size(top, r->present).height;
    c->still_judged = r->width == c->partial.width && r->height == c->partial.height;
    c->chose_at_us = 0; /* the hold is not time the predictor's choice settled in */
    return true;
}

/* The predictor's step for a frame of `triangles` at `now_us`, the raster sized to it. */
static void
choose_predicted(render_context_t* c, int triangles, int64_t now_us) {
    raster_t* r = &c->raster;
    const int32_t elapsed_us = c->chose_at_us == 0 ? 0 : (int32_t)(now_us - c->chose_at_us);
    c->chose_at_us = now_us;
    const int chosen = resolution_predict_choose(&c->predict, &c->ladder, triangles, elapsed_us);
    c->frame.predicted_us = (int32_t)c->predict.chosen_us;
    r->width = c->ladder.steps[chosen].width;
    r->height = raster_present_size(c->ladder.steps[chosen], r->present).height;
}

/* A held camera handed back to the policy draws at the policy's step: the
 * predictor chooses it from the last frame's triangles, as a held frame takes
 * no census. A partial draw still culls the whole view, so they are a whole
 * frame's. True when this frame takes that path. */
static bool
aim_handed_back(render_context_t* c, bool held) {
    c->handed_back = held && c->policy != RENDER_FIXED && c->still_over;
    if (c->handed_back && c->policy == RENDER_PREDICTED) {
        choose_predicted(c, c->frame.stats.triangles, timing_now_us());
    }
    return c->handed_back;
}

/* The draw the resolution policy times, choosing the size first when it predicts. */
static void
draw_timed(render_context_t* c, const render_view_t* view) {
    raster_t* r = &c->raster;
    render_partial_forget(&c->partial);
    render_settle_forget(&c->settle);
    const int64_t began_us = timing_now_us();
    if (c->policy == RENDER_PREDICTED) {
        /* Culled once: the census prices the frame and the draw reuses its list. */
        c->frame.stats = raster_census(r, view);
        choose_predicted(c, c->frame.stats.triangles, began_us);
        c->frame.width = r->width;
        c->frame.height = r->height;
        c->frame.stats.segments_dropped = raster_draw_culled(r, view);
    } else {
        c->frame.stats = raster_draw(r, view);
    }
    c->frame.draw_us = (int32_t)(timing_now_us() - began_us);
}

/* Selects the tiles to refine, keeping the settings temporary off the draw's
 * stack chain. `live` holds the `count` rects this frame drew live. */
static __attribute__((noinline)) bool
settle_aim(render_context_t* c, bool held, const recti_t* live, int count) {
    raster_t* r = &c->raster;
    if (!held || c->drawn_settings.settle.frame_us <= 0 || !render_settle_refines(&c->drawn_settings)) {
        render_settle_forget(&c->settle);
        return false;
    }
    if (!render_settle_age(&c->settle, r->width, r->height, live, count)) {
        return false;
    }
    const recti_t rect = render_settle_next(&c->settle, r->width, r->height, c->drawn_settings.settle);
    if (recti_is_empty(rect)) {
        return false;
    }
    c->settle_settings = render_settle_quality(&c->drawn_settings);
    r->settings = &c->settle_settings;
    r->picks_levels = false;
    r->finest_levels = true;
    c->settle_rect = rect;
    r->rects = &c->settle_rect;
    r->rect_count = 1;
    r->first_row = rect.y;
    r->end_row = recti_bottom(rect);
    return true;
}

/* Accounts for the refined tiles and restores live settings: the frame's
 * rects are the live ones, still in drawn_rects, and the refined one beside
 * them when it fits; else every column of the rows they span. */
static __attribute__((noinline)) void
settle_finish(render_context_t* c, render_rows_t live, int live_rect_count, bool picks_levels, int32_t cost_us) {
    raster_t* r = &c->raster;
    r->settings = &c->drawn_settings;
    r->picks_levels = picks_levels;
    r->finest_levels = false;
    r->rects = c->drawn_rects;
    const recti_t rect = c->settle_rect;
    render_settle_done(&c->settle, r->width, r->height, rect, cost_us);
    c->frame.settle_us = cost_us;
    c->frame.settled_rows = rect.h;
    const bool beside = live_rect_count < RASTER_RECTS_MAX;
    if (beside) {
        c->drawn_rects[live_rect_count] = rect;
    }
    r->rect_count = beside ? live_rect_count + 1 : 0;
    render_rows_t rows = {rect.y, recti_bottom(rect)};
    if (live.first < live.end) {
        rows.first = mathi_min(rows.first, live.first);
        rows.end = mathi_max(rows.end, live.end);
    }
    r->first_row = rows.first;
    r->end_row = rows.end;
    c->frame.unchanged = false;
}

/* Keep live and refinement costs separate. settle_aim() and settle_finish()
 * bracket the second raster_draw() in the caller's frame. */
static inline __attribute__((always_inline)) bool
draw_fixed_and_settle(render_context_t* c, const render_view_t* view, bool held) {
    raster_t* r = &c->raster;
    const int64_t began_us = timing_now_us();
    const bool partial = raster_settings(r).partial_redraw;
    const bool drawn = !partial || draw_partial(c, view);
    if (!partial) {
        c->frame.stats = raster_draw(r, view);
    }
    c->frame.draw_us = (int32_t)(timing_now_us() - began_us);
    r->pick_round += drawn;
    const bool every_row = drawn && raster_drew_every_row(r);
    const render_rows_t live = !drawn      ? (render_rows_t){0, 0}
                               : every_row ? (render_rows_t){0, r->height}
                                           : (render_rows_t){r->first_row, r->end_row};
    c->settle_live_rows = mathi_max(live.end - live.first, 0);
    const bool picks_levels = r->picks_levels;
    const int live_rect_count = drawn && !every_row ? r->rect_count : 0;
    if (every_row) {
        /* Every tile live: none is due (hold_frames >= RENDER_SETTLE_HOLD_MIN >= 1),
         * so settle_finish() never puts a refined rect beside this one. */
        c->drawn_rects[0] = (recti_t){0, 0, r->width, r->height};
    }
    if (!settle_aim(c, held, c->drawn_rects, every_row ? 1 : live_rect_count)) {
        return drawn;
    }
    const int64_t refine_began_us = timing_now_us();
    (void)raster_draw(r, view);
    settle_finish(c, live, live_rect_count, picks_levels, (int32_t)(timing_now_us() - refine_began_us));
    return true;
}

/* Records the drawn frame so the next one can reuse it. Not inlined: a leaf
 * off the draw's deepest chain, keeping its frame out of the draw's. */
static __attribute__((noinline)) void
keep_frame(render_context_t* c, const render_view_t* view) {
    c->kept = true;
    c->kept_view = *view;
    render_partial_kept(&c->partial, &c->raster, view);
}

/* Not inlined: off the draw's deep chain. */
__attribute__((noinline)) void
render_context_shown(render_context_t* c, int64_t now_us, int64_t waited_us) {
    const int64_t period_us = now_us - c->shown_at_us;
    if (c->priced && c->shown_at_us != 0 && period_us <= INT32_MAX) {
        /* What the frame paid, not what it waited: a frame that finished
         * early and waited for the panel costs no more than one that did not. */
        const int64_t paid_us = period_us - (waited_us - c->waited_at_us) - c->frame.draw_us - c->frame.upscale_us;
        c->ladder.budget_us = resolution_budget_learn(&c->budget, (int32_t)(paid_us < 0 ? 0 : paid_us));
        c->frame.unscaled_us = c->budget.unscaled_us;
    }
    c->shown_at_us = now_us;
    c->waited_at_us = waited_us;
    c->priced = false;
}

size_t
render_context_draw_takes(render_context_t* c, const r3d_instance_t* instances, int count, const render_view_t* view) {
    const raster_t last = c->raster; /* the draw compares its view with the last frame's raster */
    aim_raster(c, instances, count, view, last.clear);
    const size_t needed = scratch_needed(c);
    size_t takes = needed > c->scratch_bytes ? needed : 0;
    if (c->generating && (c->framegen.width != c->raster.width || c->framegen.height != c->raster.height)) {
        takes += framegen_target_bytes(c->raster.width, c->raster.height);
    }
    c->raster = last;
    return takes;
}

bool
render_context_draw(render_context_t* c, const r3d_instance_t* instances, int count, const render_view_t* view,
                    uint16_t clear) {
    render_context_shown(c, timing_now_us(), gfx_present_waited_us());
    if (!c->batches_set) {
        c->raster.batches = NULL; /* none set for this draw */
        c->raster.batch_count = 0;
    }
    c->batches_set = false;
    if (can_generate(c, view) && render_context_generate(c, view)) {
        return true;
    }
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    c->observed = false;
    c->frame_view = *view;
#endif
    if (frame_record_keyframe_due()) {
        /* A keyframe's records redraw it alone: no row kept or refined from a frame before it. */
        render_partial_forget(&c->partial);
        render_settle_forget(&c->settle);
    }
    record_before_draw(c, instances, count);
    begin_draw(c);
    aim_raster(c, instances, count, view, clear);
    const bool held = drawn_held(c, view);
    const bool still = aim_still(c, view, held);
    const bool handed_back = aim_handed_back(c, held);
    if (!fit_scratch(c)) {
        return false;
    }
    raster_t* r = &c->raster;
    c->frame.width = r->width;
    c->frame.height = r->height;
    r->first_row = 0;
    r->end_row = 0;
    r->rect_count = 0;
    /* Generation times its drawn frames, but a held view is not generated. */
    const bool fixed = c->policy == RENDER_FIXED && (!c->generating || held);
    c->fixed_drawn = fixed || still || handed_back;
    if (c->fixed_drawn) {
        if (!draw_fixed_and_settle(c, view, held)) {
            return true;
        }
        c->priced = handed_back;
    } else {
        draw_timed(c, view);
        r->pick_round++;
        c->priced = c->policy != RENDER_FIXED;
    }
    c->frame.step = still ? c->ladder.top : current_step(c);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    if (r->attachment_count != 0) {
        draw_second_view(c);
        raster_show(r);
    }
#endif
    keep_frame(c, view);
    return true;
}

void
render_context_set_settings(render_context_t* c, const render_settings_t* settings) {
    c->settings = *settings;
}

const render_settings_t*
render_context_settings(const render_context_t* c) {
    return &c->settings;
}

void
render_context_set_upscale_filter(render_context_t* c, upscale_filter_t filter) {
    c->raster.upscale.filter = filter;
}

upscale_filter_t
render_context_upscale_filter(const render_context_t* c) {
    return c->raster.upscale.filter;
}

/* The destination rows and rects this compose rewrites, at the view's
 * destination size, from those of a compose of `size`. */
static void
compose_rows(render_context_t* c, resolution_step_t size) {
    const int height = size.height;
    const raster_t* r = &c->raster;
    int first = 0;
    int end = height;
    if (c->frame.unchanged) {
        end = 0;
    } else if (r->first_row < r->end_row) {
        raster_destination_rows(r, height, &first, &end);
    }
    const int per = r->destination_height / height;
    c->frame.rows_first = first * per;
    c->frame.rows_end = end * per;
    const int per_column = r->destination_width / size.width;
    c->composed_rect_count = first < end ? r->rect_count : 0;
    for (int i = 0; i < c->composed_rect_count; i++) {
        const recti_t rect = raster_destination_rect(r, size.width, height, r->rects[i]);
        c->composed_rects[i] = (recti_t){rect.x * per_column, rect.y * per, rect.w * per_column, rect.h * per};
    }
}

/* The compose cost a held frame is judged on: under settle, only the live
 * rows' share of the rows composed, so refining never hands the camera back. */
static int32_t
judged_upscale_us(const render_context_t* c) {
    const raster_t* r = &c->raster;
    const int composed = raster_drew_every_row(r) ? r->height : r->end_row - r->first_row;
    if (c->frame.settled_rows <= 0 || composed <= 0) {
        return c->frame.upscale_us;
    }
    return (int32_t)((int64_t)c->frame.upscale_us * mathi_min(c->settle_live_rows, composed) / composed);
}

/* A fixed-path frame's compose: only the rows it drew. A judged held frame
 * over the budget hands the held camera back to the policy. A handed-back
 * partial frame teaches the stepped controller its live cost, its settled
 * rows' not. A whole one, the first at a new step, says what a full redraw
 * costs, not a held frame, as at the top. The predictor's features are a
 * whole frame's: it chooses for handed-back frames but learns from none. */
static void
compose_fixed(render_context_t* c, uint16_t* destination, uint8_t* seams, resolution_step_t size) {
    compose_rows(c, size);
    const int64_t began_us = timing_now_us();
    if (!c->frame.unchanged) {
        raster_upscale_picture(&c->raster, NULL, destination, seams, size.width, size.height);
    }
    c->frame.upscale_us = (int32_t)(timing_now_us() - began_us);
    if (c->still_judged) {
        c->still_over = c->frame.draw_us + judged_upscale_us(c) > c->ladder.budget_us;
    }
    if (c->handed_back && c->policy == RENDER_STEPPED && !c->frame.unchanged
        && c->settle_live_rows < c->raster.height) {
        (void)resolution_control_update(&c->control, &c->ladder, c->frame.draw_us + judged_upscale_us(c));
    }
}

bool
render_context_compose(render_context_t* c, uint16_t* destination, uint16_t* half, uint8_t* half_seams) {
    const raster_t* r = &c->raster;
    const resolution_step_t size =
        half != NULL ? raster_compose_size(r) : (resolution_step_t){r->destination_width, r->destination_height};
    const bool expanded = half != NULL && size.width != r->destination_width;
    destination = expanded ? half : destination;
    uint8_t* seams = expanded ? half_seams : NULL;
    c->composed_again = expanded || c->frame.generated ? NULL : destination;
    if (destination == NULL) {
        (void)render_partial_composed(&c->partial, NULL);
        return false;
    }
    if (!render_partial_composed(&c->partial, destination)) {
        c->frame.unchanged = false;
        c->raster.first_row = 0;
        c->raster.end_row = 0;
        c->raster.rect_count = 0;
    }
    /* Replay warps with generation disabled, so the recorded frame also selects the compose path. */
    if (c->fixed_drawn && !c->frame.generated) {
        compose_fixed(c, destination, seams, size);
        return expanded;
    }
    if (c->frame.generated) {
        render_partial_forget(&c->partial); /* a generated picture is not the one kept */
    }
    c->frame.rows_first = 0;
    c->frame.rows_end = r->destination_height;
    c->composed_rect_count = 0;
    const int64_t began_us = timing_now_us();
    GFX_TARGET_STORAGE(GFX_ATTACHMENT_FURTHER) generated;
    gfx_target_of_color_depth(&generated.target, c->framegen.colour, c->framegen.depth, c->framegen.width,
                              c->framegen.height, 0);
    const gfx_target_t* picture = c->frame.generated ? &generated.target : NULL;
    raster_upscale_picture(&c->raster, picture, destination, seams, size.width, size.height);
    c->frame.upscale_us = (int32_t)(timing_now_us() - began_us);
    if (c->frame.generated) {
        /* Not priced: its cost only decides whether generation pays. */
        c->generated_us = c->frame.draw_us + c->frame.upscale_us;
        return expanded;
    }
    const int32_t cost_us = c->frame.draw_us + c->frame.upscale_us;
    if (c->policy == RENDER_STEPPED) {
        (void)resolution_control_update(&c->control, &c->ladder, cost_us);
    } else if (c->policy == RENDER_PREDICTED) {
        resolution_predict_measured(&c->predict, &c->ladder, c->frame.stats.triangles, cost_us);
    }
    c->drawn_us = cost_us; /* after pricing: this frame was drawn as the last one decided */
    return expanded;
}

bool
render_context_can_compose_again(const render_context_t* c, const uint16_t* destination) {
    return destination != NULL && destination == c->composed_again;
}

bool
render_context_compose_again(render_context_t* c, uint16_t* destination, recti_t area) {
    if (!render_context_can_compose_again(c, destination)) {
        return false;
    }
    assert(c->scratch_bytes >= RENDER_COMPOSE_AGAIN_ROW_BYTES);
    uint16_t* beside = (uint16_t*)((uint8_t*)c->scratch + c->scratch_bytes - RENDER_COMPOSE_AGAIN_ROW_BYTES);
    raster_upscale_again(&c->raster, destination, area, beside);
    return true;
}

render_context_frame_t
render_context_frame(const render_context_t* c) {
    return c->frame;
}

int
render_context_rows_first(const render_context_t* c) {
    return c->frame.rows_first;
}

int
render_context_rows_end(const render_context_t* c) {
    return c->frame.rows_end;
}

int
render_context_rects(const render_context_t* c, recti_t rects[RASTER_RECTS_MAX]) {
    if (c->frame.rows_first >= c->frame.rows_end) {
        return 0;
    }
    if (c->composed_rect_count == 0) {
        rects[0] =
            (recti_t){0, c->frame.rows_first, c->raster.destination_width, c->frame.rows_end - c->frame.rows_first};
        return 1;
    }
    memcpy(rects, c->composed_rects, sizeof(*rects) * (size_t)c->composed_rect_count);
    return c->composed_rect_count;
}

bool
render_context_has_overlay(const render_context_t* c) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    const render_debug_view_t* row = render_context_debug_view(c->debug_view);
    return row != NULL && row->overlay != NULL && c->debug_view_state != NULL;
#else
    (void)c;
    return false;
#endif
}

void
render_context_overlay(const render_context_t* c, int width, int height) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    if (render_context_has_overlay(c)) {
        render_context_debug_view(c->debug_view)->overlay(c->debug_view_state, width, height);
    }
#else
    (void)c;
    (void)width;
    (void)height;
#endif
}

const void*
render_context_debug_view_state(const render_context_t* c) {
    return c->debug_view_state;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void
render_context_set_observer(render_context_t* c, const transformf_t* pose) {
    c->observing = pose != NULL;
    c->observer = pose != NULL ? *pose : transformf_identity();
}

bool
render_context_observer_pose(const render_context_t* c, transformf_t* out) {
    if (c->observed) {
        *out = c->observed_from;
    }
    return c->observed;
}

/* The context's bytes a checkpoint holds: all but the observer and the
 * second view, which end it. */
#define CARRIED_BYTES offsetof(render_context_t, observing)
_Static_assert(offsetof(render_context_t, second) + sizeof(((render_context_t*)0)->second) + _Alignof(render_context_t)
                   > sizeof(render_context_t),
               "the second view ends render_context_t: a checkpoint holds the bytes before the observer");

void
render_context_checkpoint_capture(checkpoint_t* saved, render_context_t* context) {
    checkpoint_capture(saved, context, CARRIED_BYTES);
    checkpoint_capture(saved, context->scratch, context->scratch_bytes);
    render_settle_checkpoint_capture(saved, &context->settle);
    const render_debug_view_t* row = render_context_debug_view(context->debug_view);
    if (row != NULL) {
        checkpoint_capture(saved, context->debug_view_state, row->state_bytes);
    }
    const size_t bytes = (size_t)context->framegen.width * context->framegen.height * sizeof(uint16_t);
    checkpoint_capture_at(saved, &context->framegen.colour, bytes);
    checkpoint_capture_at(saved, &context->framegen.depth, bytes);
}

static uint16_t*
checkpoint_map(const void* source, void* destination, const uint16_t* map) {
    return map == NULL ? NULL : (uint16_t*)((uint8_t*)destination + ((uintptr_t)map - (uintptr_t)source));
}

bool
render_context_checkpoint_prepare(checkpoint_t* saved, render_context_t* context) {
    checkpoint_block_t* block = checkpoint_find(saved, context);
    if (block == NULL || block->bytes != CARRIED_BYTES) {
        return false;
    }
    memory_take_fn take;
    size_t scratch_bytes;
    CHECKPOINT_FIELD_GET(block, render_context_t, take, take);
    CHECKPOINT_FIELD_GET(block, render_context_t, scratch_bytes, scratch_bytes);
    if (take != context->take) {
        return false;
    }
    /* The view may have changed since, so the captured state goes to memory
     * of its own view's size. Found before any block moves to that address. */
    int debug_view;
    CHECKPOINT_FIELD_GET(block, render_context_t, debug_view, debug_view);
    checkpoint_block_t* view_state =
        checkpoint_find(saved, checkpoint_pointer(block->data + offsetof(render_context_t, debug_view_state)));
    render_context_set_debug_view(context, debug_view);
    if (context->debug_view != debug_view) {
        return false;
    }
    if (view_state != NULL) {
        view_state->destination = context->debug_view_state;
    }
    CHECKPOINT_FIELD_SET(block, render_context_t, debug_view_state, context->debug_view_state);
    CHECKPOINT_FIELD_SET(block, render_context_t, debug_view_attachment, context->debug_view_attachment);
    /* Before the scratch block moves: its new address may be the one the captured tiles had. */
    render_settle_t settle;
    CHECKPOINT_FIELD_GET(block, render_context_t, settle, settle);
    if (!render_settle_checkpoint_prepare(saved, &settle, &context->settle)) {
        return false;
    }
    CHECKPOINT_FIELD_SET(block, render_context_t, settle, settle);
    if (scratch_bytes != 0 && (context->scratch == NULL || context->scratch_bytes < scratch_bytes)) {
        if (context->take != NULL) {
            return false;
        }
        void* scratch = memory_alloc(scratch_bytes, MEMORY_APP);
        if (scratch == NULL) {
            return false;
        }
        memory_free(context->scratch);
        context->scratch = scratch;
        context->scratch_bytes = scratch_bytes;
    }
    /* The checkpoint is byte storage. Only the fields that refer to the
     * scratch block need rewriting when its destination changes. */
    void* source_scratch = checkpoint_pointer(block->data + offsetof(render_context_t, scratch));
    upscale_t upscale;
    CHECKPOINT_FIELD_GET(block, render_context_t, raster.upscale, upscale);
    upscale.columns = checkpoint_map(source_scratch, context->scratch, upscale.columns);
    upscale.rows = checkpoint_map(source_scratch, context->scratch, upscale.rows);
    upscale.blends = checkpoint_map(source_scratch, context->scratch, upscale.blends);
    (void)checkpoint_retarget(saved, source_scratch, context->scratch);
    CHECKPOINT_FIELD_SET(block, render_context_t, raster.upscale, upscale);
    CHECKPOINT_FIELD_SET(block, render_context_t, scratch, context->scratch);
    CHECKPOINT_FIELD_SET(block, render_context_t, scratch_bytes, context->scratch_bytes);
    CHECKPOINT_FIELD_SET(block, render_context_t, raster.scratch, context->scratch);
    CHECKPOINT_FIELD_SET(block, render_context_t, curve_storage, context->curve_storage);
    return true;
}
#endif
