/*
 * r3d_curve_lines: straight lines as an LCRV entry's curve rows with their
 * knots after them, for suites that give a mesh curves inside the test.
 */
#pragma once

#include <stdint.h>
#include <stdlib.h>

#include "render/curve/r3d_curve.h"

typedef struct {
    int16_t x0, y0, x1, y1, z;
    uint16_t radius, color;
} curve_line_t;

static inline int16_t
curve_lines_least(int16_t a, int16_t b) {
    return a < b ? a : b;
}

static inline int16_t
curve_lines_most(int16_t a, int16_t b) {
    return a > b ? a : b;
}

/* `count` lines as curves of two knots, each box just holding its tube, the
 * knots right after the rows as r3d_curve_set_at() reads them; the caller
 * frees the block. NULL when it cannot be allocated. */
static inline r3d_curve_t*
r3d_curve_lines(const curve_line_t* lines, int count) {
    r3d_curve_t* block = malloc((size_t)count * (sizeof(r3d_curve_t) + (2 * sizeof(r3d_curve_knot_t))));
    if (block == NULL) {
        return NULL;
    }
    r3d_curve_knot_t* knots = (r3d_curve_knot_t*)(void*)(block + count);
    for (int i = 0; i < count; i++) {
        const curve_line_t* l = &lines[i];
        knots[2 * i] = (r3d_curve_knot_t){l->x0, l->y0, l->z, l->radius, l->color};
        knots[(2 * i) + 1] = (r3d_curve_knot_t){l->x1, l->y1, l->z, l->radius, l->color};
        const int16_t r = (int16_t)l->radius;
        block[i] = (r3d_curve_t){(uint16_t)(2 * i),
                                 2,
                                 {(int16_t)(curve_lines_least(l->x0, l->x1) - r),
                                  (int16_t)(curve_lines_least(l->y0, l->y1) - r), (int16_t)(l->z - r)},
                                 {(int16_t)(curve_lines_most(l->x0, l->x1) + r),
                                  (int16_t)(curve_lines_most(l->y0, l->y1) + r), (int16_t)(l->z + r)}};
    }
    return block;
}
