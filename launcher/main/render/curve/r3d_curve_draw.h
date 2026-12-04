/* Frame preparation and drawing of thin-curve ribbons. */
#pragma once

#include "build/build_variant.h"
#include "image/pixel/rgb565.h"
#include "render/curve/r3d_curve.h"
#include "render/r3d_span.h"

#define R3D_CURVE_CLIPPED_CORNERS (R3D_SPAN_RIBBON_CORNERS + 4)

/* A projected end: depth as the fill takes it, and half the width it projects to. */
typedef struct {
    float x, y, z, half;
} r3d_curve_end_t;

/* What setup keeps of a segment, for the draw to build its ribbon only where it may show. */
typedef struct {
    uint16_t left, right, first_row, end_row; /* every pixel the ribbon can reach */
    uint16_t color;
    uint16_t depth; /* the nearest its pixels write */
    bool line;      /* drawn as a one-pixel line */
    bool faded;     /* mixes over what is behind it, so it draws after the opaque ones */
    r3d_curve_end_t ends[2];
} r3d_curve_segment_t;

/* The picture's whole size, which the ribbons clip to; a target holds some of its rows. */
typedef struct {
    int width, height;
} r3d_curve_picture_t;

typedef struct {
    recti_t box;
    uint16_t color, coverage;
    uint8_t count;
    bool quad;
    r3d_span_ribbon_vertex_t corners[R3D_CURVE_CLIPPED_CORNERS];
} r3d_curve_ribbon_t;

typedef struct r3d_curve_draw_list {
    r3d_curve_segment_t* segments;
    uint16_t* order;
    int count;
} r3d_curve_draw_list_t;

float r3d_curve_radius_scale(const r3d_lens_t* lens);

typedef struct {
    const r3d_lens_t* lens;
    const uint32_t* state;
    float radius_scale;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    int kept_knots;
    bool tint;
#endif
} r3d_curve_prepare_t;

/* Projects up to capacity source segments and returns how many reach into the picture. */
int r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_curve_prepare_t* setup, r3d_curve_segment_t* out,
                      int capacity);

/* The segment's ribbon or line, clipped to the picture; false when it covers no pixel centre. */
bool r3d_curve_ribbon(const r3d_curve_segment_t* segment, r3d_curve_picture_t picture, r3d_curve_ribbon_t* out);
void r3d_curve_draw_ribbon(const r3d_curve_ribbon_t* ribbon, const r3d_span_target_t* target);

/* Draws the segment unless all its box is behind nearer depth. */
void r3d_curve_draw_segment(const r3d_curve_segment_t* segment, r3d_curve_picture_t picture,
                            const r3d_span_target_t* target);

/* Orders prepared ranges from both workers, with opaque segments first. */
void r3d_curve_order(r3d_curve_draw_list_t* list, const int starts[2], const int counts[2]);
void r3d_curve_draw_list(const r3d_curve_draw_list_t* list, r3d_curve_picture_t picture,
                         const r3d_span_target_t* target);

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
#define R3D_CURVE_LOD_REDUCED RGB565BE(0xFF4800)
#define R3D_CURVE_LOD_FULL    RGB565BE(0x00FFFF)
#endif
