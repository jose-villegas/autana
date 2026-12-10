/* Frame preparation and drawing of thin-curve ribbons. */
#pragma once

#include "build/build_variant.h"
#include "image/pixel/rgb565.h"
#include "render/curve/r3d_curve.h"
#include "render/r3d_span.h"

#define R3D_CURVE_CLIPPED_CORNERS (R3D_SPAN_RIBBON_CORNERS + 4)

typedef struct {
    uint16_t left, right, first_row, end_row;
    uint16_t color, coverage;
    uint8_t count;
    bool quad;
    uint16_t depth; /* its nearer end's */
    r3d_span_ribbon_vertex_t corners[R3D_SPAN_RIBBON_CORNERS];
    r3d_span_ribbon_vertex_t* extra;
} r3d_curve_segment_t;

typedef struct r3d_curve_draw_list {
    r3d_curve_segment_t* segments;
    uint16_t* order;
    int count;
} r3d_curve_draw_list_t;

float r3d_curve_radius_scale(const r3d_lens_t* lens);

#define R3D_CURVE_CLIP_PAGE_CORNERS 128

typedef struct r3d_curve_clip_page {
    struct r3d_curve_clip_page* next;
    r3d_span_ribbon_vertex_t corners[R3D_CURVE_CLIP_PAGE_CORNERS];
} r3d_curve_clip_page_t;

typedef struct {
    r3d_curve_clip_page_t** next;
    r3d_curve_clip_page_t* page;
    size_t used;
} r3d_curve_clip_t;

typedef struct {
    const r3d_lens_t* lens;
    const uint32_t* state;
    float radius_scale;
    size_t* dropped;
    r3d_curve_clip_t* clip;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    int kept_knots;
    bool tint;
#endif
} r3d_curve_prepare_t;

/* Prepares up to capacity source segments and returns the number with a pixel-centre extent.
 * setup->clip supplies the pool that owns the extra corners. */
int r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_curve_prepare_t* setup, r3d_curve_segment_t* out,
                      int capacity);

void r3d_curve_draw_segment(const r3d_curve_segment_t* segment, const r3d_span_target_t* target);

/* Whether drawn depth hides every pixel of `window` (a target window box) from a curve whose nearest depth code is
 * `depth`: the test each segment's own box takes in r3d_curve_draw_segment(). */
bool r3d_curve_hidden(const r3d_span_target_t* target, uint16_t depth, recti_t window);

/* Orders the list's first `count` segments, opaque ones first. */
void r3d_curve_order(r3d_curve_draw_list_t* list, int count);
void r3d_curve_draw_list(const r3d_curve_draw_list_t* list, const r3d_span_target_t* target);

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
#define R3D_CURVE_LOD_REDUCED RGB565BE(0xFF4800)
#define R3D_CURVE_LOD_FULL    RGB565BE(0x00FFFF)
#define R3D_CURVE_HIDDEN_TINT RGB565BE(0xFF00FF) /* a curve drawn depth hides, shown through it */

/* Makes a prepared segment draw over any depth, opaque, in `color`. */
void r3d_curve_show_through(r3d_curve_segment_t* segment, uint16_t color);
#endif
