/*
 * render_context: what a frame is drawn at and how well, apart from what is
 * drawn and from where. A caller hands it instances, a view and a clear
 * colour; the context owns the raster and its scratch block, the render size
 * and the debug view, and upscales into the picture it is given.
 *
 * The size is a fixed scale until a caller opts into dynamic resolution
 * (render/resolution/resolution.h): then each frame draws at a step chosen
 * to hold a budget, and what the draw and upscale cost is fed back.
 *
 * The engine draws its frames through one context, render_context_main(),
 * released when an app exits. A view is perspective only.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "build/build_variant.h"
typedef struct checkpoint checkpoint_t;
#include "core/memory.h"
#include "render/framegen/framegen.h"
#include "render/lod/r3d_lod.h"
#include "render/partial/render_partial.h"
#include "render/r3d_instance.h"
#include "render/raster.h"
#include "render/render_context_frame.h"
#include "render/render_view.h"
#include "render/resolution/resolution.h"
#include "render/settings/render_settings.h"
#include "render/settle/render_settle.h"

/* The share of the destination a frame draws at until set. */
#define RENDER_CONTEXT_DEFAULT_SCALE_PERCENT 50

/* Frame generation starts only once a generated frame costs under
 * (100 - FRAMEGEN_GAIN_PERCENT)% of a drawn one, since it shows the scene less
 * exactly; it then holds while a generated frame costs less than a drawn one,
 * so a cost near the line does not turn it on and off. */
#define FRAMEGEN_GAIN_PERCENT                10
/* Drawn frames in a row after which a frame is generated anyway, to measure
 * its cost again: the view or the drawn size may have changed. */
#define FRAMEGEN_RETRY_DRAWN                 30

typedef struct {
    const char* name;
    size_t state_bytes;
    raster_attachment_t (*attachment)(void* state);
    /* Optional. After each draw: true to draw the same instances again
     * through `out`, from `observer` when not NULL, else its own pose; the
     * stats stay the first draw's. `listed` set: it filled the census list
     * with the clusters to draw; otherwise all are drawn. */
    bool (*second_view)(void* state, const raster_t* raster, const transformf_t* observer, render_view_t* out,
                        bool* listed);
    /* Optional. Over the composed picture, `width` by `height`, with draw/. */
    void (*overlay)(void* state, int width, int height);
    /* True for a view that draws the scene's probe grid; in a scene without one the picture is the shaded one. */
    bool needs_probes;
    /* True for a view of the curves: while it is picked, each frame draws them, whatever render.curves says. */
    bool needs_curves;
} render_debug_view_t;

#define RENDER_DEBUG_VIEW_UNKNOWN -2
#define RENDER_DEBUG_VIEW_SHADED  0
#define RENDER_DEBUG_VIEW_COUNT   11 /* table rows; views run 0 to this */

typedef struct {
    raster_split_t split;
    r3d_lod_steer_t steer; /* the pick's tolerance within lod.triangle_budget */
    raster_t raster;       /* keeps its upscale maps from frame to frame */
    void* scratch;
    size_t scratch_bytes;
    raster_curve_storage_t curve_storage;
    memory_take_fn take; /* where the scratch comes from; NULL is the heap */
    int scale_percent;
    resolution_step_t raster_size;
    render_settings_t settings;       /* the caller's own */
    render_settings_t drawn_settings; /* this frame's: `settings` under the overrides, read through `raster.settings` */

    enum { RENDER_FIXED, RENDER_STEPPED, RENDER_PREDICTED } policy;

    resolution_config_t ladder; /* the steps and thresholds both policies read */
    resolution_control_t control;
    resolution_predict_t predict;
    int64_t chose_at_us;        /* when the predictor last chose; 0 before its first choice */
    resolution_budget_t budget; /* the config's whole-frame target, and what shown frames paid outside draw and
                                   upscale, waits taken out; ladder.budget_us is the scaled part's */
    int64_t shown_at_us;        /* when the last frame's draw began; 0 before one */
    int64_t waited_at_us;       /* gfx_present_waited_us() then */
    bool priced;                /* the last frame was drawn and timed by a policy: its period teaches the cost */
    int debug_view;             /* zero is shaded; table rows start at one */
    void* debug_view_state;
    render_context_frame_t frame;
    /* Frame generation (render/framegen): one generated frame after each
     * drawn one, while it costs less than a drawn one. The raster holds the
     * drawn frame, through kept_view; a generated one is composed from
     * `framegen`. */
    bool generating;
    bool kept;
    bool batches_set;     /* render_context_set_batches() since the last draw; else the next draws none */
    int32_t generated_us; /* the last generated frame's warp, fill and compose; 0 before one */
    int32_t drawn_us;     /* the last drawn frame's draw and compose; 0 before one */
    int drawn_in_row;     /* drawn frames since the last generated one */
    bool paying;          /* the last verdict: a generated frame costs less than a drawn one */
    render_view_t kept_view;
    framegen_target_t framegen;
    render_settle_t settle;
    render_settings_t settle_settings;
    int settle_live_rows;     /* a fixed frame's live rows: the share of a settling compose a held frame is judged on */
    render_partial_t partial; /* render/partial: rows redrawn on a still camera */
    recti_t drawn_rects[RASTER_RECTS_MAX]; /* raster.rects': the rects a partial draw redraws */
    recti_t settle_rect;                   /* raster.rects' while settle refines: its tiles */
    /* Within the frame's rows, the destination rects its compose rewrote; none: every column. */
    recti_t composed_rects[RASTER_RECTS_MAX];
    int composed_rect_count;
    /* Where the last compose upscaled the raster's own picture at the
     * destination size (an unchanged frame too: the raster still holds it);
     * NULL when it composed none there, or the picture went. */
    const uint16_t* composed_again;
    bool fixed_drawn;  /* the last drawn frame took the fixed path: no policy, or a held camera's */
    bool still_judged; /* this frame is a held camera's over a kept picture of its size: its cost is judged */
    bool still_over;   /* a judged frame cost more than the budget: the policy sizes frames until the view changes */
    bool handed_back;  /* this frame is a held camera's at the policy's step: partial and settled */
    /* After every field the draw reads: a field further away costs its frame a spill. */
    raster_attachment_t debug_view_attachment;
    const raster_attachment_t* debug_view_attached[1];
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    /* Whether the last frame's debug view drew a second view, and from where. */
    bool observed;
    transformf_t observed_from;
    /* The last frame's own view, drawn or generated (render/record). */
    render_view_t frame_view;
    /* A checkpoint holds the bytes before `observing` only. What
     * render_context_set_observer() was given is input, like the view pick. */
    bool observing;
    transformf_t observer;
    /* The debug view's second draw's view: here, not on the draw's stack. */
    render_view_t second;
#endif
} render_context_t;

/* A context before any setting: what render_context_release() returns to. A
 * zeroed one draws with every setting off. */
#define RENDER_CONTEXT_DEFAULT                                                                                         \
    ((render_context_t){.scale_percent = RENDER_CONTEXT_DEFAULT_SCALE_PERCENT,                                         \
                        .settings = RENDER_SETTINGS_DEFAULT,                                                           \
                        .frame = {.step = -1}})

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void render_context_checkpoint_capture(checkpoint_t* saved, render_context_t* context);
bool render_context_checkpoint_prepare(checkpoint_t* saved, render_context_t* context);

/* A pose the debug view's second draw is seen from, or NULL for the view's
 * own. Not carried state: a checkpoint neither holds nor restores it. */
void render_context_set_observer(render_context_t* context, const transformf_t* pose);
/* The pose the last frame's second draw was seen from: the observer when one
 * is set, else the view's own to rounding. False when the view drew none. */
bool render_context_observer_pose(const render_context_t* context, transformf_t* out);
#endif

/* The engine's own context, the one the scene manager draws through. */
render_context_t* render_context_main(void);

/* Hands the frame just drawn or generated to frame_record, `dt_ms` after the
 * last; a release build records nothing. */
void render_context_record_frame(const render_context_t* context, uint32_t dt_ms);

/* Drops the scratch block and returns every setting but `take` to its default. */
void render_context_release(render_context_t* context);

/* Takes the scratch from `take` from now on; NULL is the heap. A taken block
 * is only dropped here, never freed: its lender gets it back once
 * render_context_drop_scratch() or render_context_release() has run. */
void render_context_set_take(render_context_t* context, memory_take_fn take);

/* Forgets the scratch block, freeing it when it came from the heap; the next
 * draw takes one again. */
void render_context_drop_scratch(render_context_t* context);

/* Drops feedback after a camera cut. */
void render_context_forget(render_context_t* context);

/* Frames go by undrawn, as under a pause: the gap until the next draw is not
 * a frame, so dynamic resolution does not learn its cost. */
void render_context_skip(render_context_t* context);

/* The share of the destination's size each axis draws at, upscaled on the
 * way out; it holds while dynamic resolution is off. */
void render_context_set_scale(render_context_t* context, int percent);

/* Fixed raster dimensions, already adjusted for presentation. Scale or dynamic
 * resolution selection clears them. */
void render_context_set_raster_size(render_context_t* context, resolution_step_t size);

/* Warps the kept draw to this view; false without a kept frame or warp storage. */
bool render_context_generate(render_context_t* c, const render_view_t* view);

/* Frame generation: after each drawn frame, the next one is warped from it
 * to its own view instead of drawn, while a generated frame costs less than a
 * drawn one (FRAMEGEN_GAIN_PERCENT less to start); otherwise frames are drawn,
 * and one in FRAMEGEN_RETRY_DRAWN is generated to measure it again. A debug
 * view, a camera cut or a new viewport draws the next frame. */
void render_context_set_frame_generation(render_context_t* context, bool on);

/* Partial redraw (render/partial, on with render_settings_t.partial_redraw):
 * the next frame's changed boxes, world units, each where an object was and
 * is now; a negative count changes everything. Each frame sets them anew. */
void render_context_set_changed(render_context_t* context, const box3f_t* boxes, int count);

/* The next draw's `count` batches, drawn after its instances; a draw with
 * none set draws none. */
void render_context_set_batches(render_context_t* context, const r3d_batch_draw_t* batches, int count);

/* Opts in: each frame draws at a step of `config` to hold its budget, chosen
 * by the stepped controller, or by the predictor when `model` is not NULL.
 * `config`'s budget is the whole frame's target; the scaled part's is
 * learned from the frames (resolution_budget_learn()), afresh each call.
 * NULL `config` returns to the fixed scale. */
void render_context_set_dynamic_resolution(render_context_t* context, const resolution_config_t* config,
                                           const resolution_model_t* model, int first_step);

/* Development views, or RENDER_DEBUG_VIEW_SHADED to detach the debug view. */
void render_context_set_debug_view(render_context_t* context, int view);
/* The pixel format of the debug view with the largest pixels, which the
 * scratch always has room for; 0 in a release build. */
image_format_t render_context_debug_view_widest(void);
/* The declared row, or NULL for shaded, an unknown index or a release build. */
const render_debug_view_t* render_context_debug_view(int view);

/* A view's name, "shaded" for RENDER_DEBUG_VIEW_SHADED; NULL for an unknown index or a release build's rows. */
const char* render_context_debug_view_name(int view);
/* A debug view number, RENDER_DEBUG_VIEW_SHADED, or RENDER_DEBUG_VIEW_UNKNOWN for an unknown name. */
int render_context_debug_view_named(const char* name);

/* Comma-separated names, shaded first, followed by the table order. */
void render_context_print_debug_views(FILE* out);

/* App-heap bytes render_context_draw() of the same would still take: scratch
 * it lacks, and frame generation's target while that is on. Call after
 * render_context_set_batches(). */
size_t render_context_draw_takes(render_context_t* context, const r3d_instance_t* instances, int count,
                                 const render_view_t* view);

/* Draws `count` instances through `view`; false when there is no scratch for it. */
bool render_context_draw(render_context_t* context, const r3d_instance_t* instances, int count,
                         const render_view_t* view, uint16_t clear);

/* What the next frame draws with; the context keeps its own copy, and
 * RENDER_SETTINGS_DEFAULT until set. A development override goes on top of
 * them once a frame (render_settings_tuned()), never into them, so
 * render_context_settings() returns them as set. */
void render_context_set_settings(render_context_t* context, const render_settings_t* settings);
const render_settings_t* render_context_settings(const render_context_t* context);

/* How a kept-width upscale fills its rows; UPSCALE_FILTER_NEAREST until set. */
void render_context_set_upscale_filter(render_context_t* context, upscale_filter_t filter);
upscale_filter_t render_context_upscale_filter(const render_context_t* context);

/* With `half`, expands a compatible draw into the half picture and
 * returns true, marking `half_seams` (when not NULL) through the upscale
 * filter; otherwise upscales into `destination` at the view's destination
 * size. Either path feeds its cost to dynamic resolution. A NULL
 * `destination` (no framebuffer) composes nothing, and the next compose
 * writes every row. */
bool render_context_compose(render_context_t* context, uint16_t* destination, uint16_t* half, uint8_t* half_seams);

/* Writes `area` of the last compose again, from the picture it composed, and
 * returns true; false, writing nothing, unless that compose upscaled the
 * raster's own picture into `destination` at its full size (not a half or
 * generated picture). */
bool render_context_compose_again(render_context_t* context, uint16_t* destination, recti_t area);
/* The tail of the scratch: one destination row render_context_compose_again()
 * keeps the pixels beside its area in while it writes the row again. */
#define RENDER_COMPOSE_AGAIN_ROW_BYTES ((size_t)GFX_WIDTH * sizeof(uint16_t))
/* Whether render_context_compose_again() can write into `destination`. */
bool render_context_can_compose_again(const render_context_t* context, const uint16_t* destination);

render_context_frame_t render_context_frame(const render_context_t* context);

/* The destination rows [rows_first, rows_end) the last compose rewrote, as in
 * render_context_frame(), without copying the whole frame onto a deep stack. */
int render_context_rows_first(const render_context_t* context);
int render_context_rows_end(const render_context_t* context);
/* The destination rects the last compose rewrote, within those rows, into
 * `rects`; returns their count, none when it rewrote no row. */
int render_context_rects(const render_context_t* context, recti_t rects[RASTER_RECTS_MAX]);

/* Whether the debug view draws lines over the composed picture: a caller
 * then composes at full size, not into a half picture. */
bool render_context_has_overlay(const render_context_t* context);

/* The debug view's overlay over a composed picture `width` by `height`;
 * nothing when the view has none. */
void render_context_overlay(const render_context_t* context, int width, int height);

/* The debug view's own state, as its row's hooks see it; NULL when shaded. */
const void* render_context_debug_view_state(const render_context_t* context);
