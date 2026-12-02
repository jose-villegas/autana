/* r3d_curve: thin tubes drawn as camera-facing ribbons with coverage fading. */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "asset/asset_pack.h"
#include "math/geometry/box3s.h"
#include "math/linear/vec_convert.h"
typedef struct r3d_lens r3d_lens_t;

typedef struct {
    int16_t x, y, z;
    uint16_t radius, color;
} r3d_curve_knot_t;

typedef struct {
    uint16_t first, count;
    int16_t lo[3], hi[3];
} r3d_curve_t;

typedef struct {
    const r3d_curve_t* curves;
    const r3d_curve_knot_t* knots;
    int curve_count;
} r3d_curve_set_t;

/* A ribbon segment's share of lod.triangle_budget: the two triangles of its quad. */
#define R3D_CURVE_SEGMENT_TRIANGLES 2
/* Bounds each frame's work and scratch even when many curve boxes are visible. */
#define R3D_CURVE_SEGMENT_CAP       1024
/* Narrower ribbons fade by their true width divided by this drawn width. */
#define R3D_CURVE_MIN_WIDTH_PX      1.0F
#define R3D_CURVE_ASSET             ASSET_TYPE('L', 'C', 'R', 'V')
#define R3D_CURVE_NAME_SUFFIX       ".crv"
#define R3D_CURVE_HEADER_SIZE       8U
#define R3D_CURVE_AT_COUNT          0U /* the curve rows */
#define R3D_CURVE_AT_KNOT_COUNT     2U
#define R3D_CURVE_AT_VERSION        4U
#define R3D_CURVE_AT_RESERVED       6U /* zero */
#define R3D_CURVE_ENTRY_ALIGNMENT   2U
#define R3D_CURVE_VERSION           1

/* A row's box, in the mesh's position ticks. */
static inline box3s_t
r3d_curve_box(const r3d_curve_t* curve) {
    return (box3s_t){vec3s_from_array(curve->lo), vec3s_from_array(curve->hi)};
}

/* An LCRV entry's rows, their knots right after them. */
static inline r3d_curve_set_t
r3d_curve_set_at(const r3d_curve_t* curves, int count) {
    if (count == 0) {
        return (r3d_curve_set_t){0};
    }
    return (r3d_curve_set_t){curves, (const r3d_curve_knot_t*)(const void*)(curves + count), count};
}

/* Checks an LCRV entry, header to last knot, and points `out` into it; `out` is empty on failure. */
asset_status_t r3d_curve_set_from_asset(asset_view_t asset, r3d_curve_set_t* out);
