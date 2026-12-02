/* Curve simplification errors in mesh position ticks. */
#pragma once

#include "collections/bits.h"
#include "render/curve/r3d_curve.h"

#define R3D_CURVE_ERROR_KEEP        UINT16_MAX
/* A ribbon segment's share of lod.triangle_budget: the two triangles of its quad. */
#define R3D_CURVE_SEGMENT_TRIANGLES 2

void r3d_curve_knot_errors(r3d_curve_set_t set, uint16_t* errors);

/* Valid curve sets have contiguous knot ranges in row order. */
static inline size_t
r3d_curve_knot_count(r3d_curve_set_t set) {
    if (set.curve_count == 0) {
        return 0;
    }
    const r3d_curve_t last = set.curves[set.curve_count - 1];
    return (size_t)last.first + last.count;
}

/* The segments a set's curves draw at their finest. */
static inline int
r3d_curve_segment_count(r3d_curve_set_t set) {
    int segments = 0;
    for (int i = 0; i < set.curve_count; i++) {
        segments += set.curves[i].count > 1 ? set.curves[i].count - 1 : 0;
    }
    return segments;
}

/* Drop flags precede the skipped-knot flags in the same bit array. */
int r3d_curve_kept_knots(r3d_curve_set_t set, int index, const uint32_t* state);
