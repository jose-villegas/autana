#include "render/curve/r3d_curve_lod.h"

#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    uint16_t first, last;
} knot_span_t;

static float
chord_error(const r3d_curve_knot_t* a, const r3d_curve_knot_t* b, const r3d_curve_knot_t* k) {
    const int64_t dx = b->x - a->x;
    const int64_t dy = b->y - a->y;
    const int64_t dz = b->z - a->z;
    const int64_t x = k->x - a->x;
    const int64_t y = k->y - a->y;
    const int64_t z = k->z - a->z;
    const int64_t length_squared = (dx * dx) + (dy * dy) + (dz * dz);
    const int64_t dot = (x * dx) + (y * dy) + (z * dz);
    if (dot <= 0) {
        return sqrtf((float)((x * x) + (y * y) + (z * z))) + (float)abs((int)k->radius - a->radius);
    }
    if (dot >= length_squared) {
        const int64_t ex = x - dx;
        const int64_t ey = y - dy;
        const int64_t ez = z - dz;
        return sqrtf((float)((ex * ex) + (ey * ey) + (ez * ez))) + (float)abs((int)k->radius - b->radius);
    }
    /* Exact differences keep collinear coordinates and linearly varying radii at zero error. */
    const float cx = (float)((y * dz) - (z * dy));
    const float cy = (float)((z * dx) - (x * dz));
    const float cz = (float)((x * dy) - (y * dx));
    const int64_t radius = ((k->radius - a->radius) * length_squared) - ((b->radius - a->radius) * dot);
    return sqrtf(((cx * cx) + (cy * cy) + (cz * cz)) / (float)length_squared)
           + (fabsf((float)radius) / (float)length_squared);
}

static int
split_knot(const r3d_curve_knot_t* knots, knot_span_t span, uint16_t* errors) {
    const int middle = (span.first + span.last) / 2;
    int split = middle;
    float greatest = 0.0F;
    for (int i = span.first + 1; i < span.last; i++) {
        const float error = chord_error(&knots[span.first], &knots[span.last], &knots[i]);
        if (error > greatest || (error == greatest && abs(i - middle) < abs(split - middle))) {
            greatest = error;
            split = i;
        }
    }
    const uint16_t a = errors[span.first];
    const uint16_t b = errors[span.last];
    const uint16_t parent = a < b ? a : b;
    const uint16_t limit = parent == R3D_CURVE_ERROR_KEEP ? R3D_CURVE_ERROR_KEEP - 1U : parent;
    errors[split] = greatest >= (float)limit ? limit : (uint16_t)ceilf(greatest);
    return split;
}

/* Visit the smaller child first to bound the deferred spans by the bits in a knot index. */
static void
split_curve(const r3d_curve_knot_t* knots, uint16_t count, uint16_t* errors) {
    knot_span_t pending[sizeof(count) * CHAR_BIT];
    int used = 1;
    pending[0] = (knot_span_t){0, count - 1};
    errors[0] = errors[count - 1] = R3D_CURVE_ERROR_KEEP;
    while (used > 0) {
        knot_span_t span = pending[--used];
        while (span.last - span.first > 1) {
            const int split = split_knot(knots, span, errors);
            if (errors[split] == 0) {
                memset(errors + span.first + 1, 0, (size_t)(span.last - span.first - 1) * sizeof(*errors));
                break;
            }
            const knot_span_t left = {span.first, (uint16_t)split};
            const knot_span_t right = {(uint16_t)split, span.last};
            const bool left_shorter = split - span.first < span.last - split;
            pending[used++] = left_shorter ? right : left;
            span = left_shorter ? left : right;
        }
    }
}

void
r3d_curve_knot_errors(r3d_curve_set_t set, uint16_t* errors) {
    for (int i = 0; i < set.curve_count; i++) {
        const r3d_curve_t* curve = &set.curves[i];
        if (curve->count > 0) {
            split_curve(set.knots + curve->first, curve->count, errors + curve->first);
        }
    }
}

void
r3d_curve_run_boxes(r3d_curve_set_t set, box3s_t* boxes) {
    for (int i = 0; i < set.curve_count; i++) {
        const box3s_t box = r3d_curve_box(&set.curves[i]);
        box3s_t* run = &boxes[i / R3D_CURVE_RUN];
        *run = i % R3D_CURVE_RUN == 0 ? box : box3s_union(*run, box);
    }
}

int
r3d_curve_kept_knots(r3d_curve_set_t set, int index, const uint32_t* state) {
    const r3d_curve_t* curve = &set.curves[index];
    int kept = curve->count;
    if (state != NULL && curve->count > 2) {
        size_t bit = (size_t)set.curve_count + curve->first + 1;
        const size_t end = bit + curve->count - 2;
        while (bit < end) {
            const unsigned offset = bit % BITS32_WORD_BITS;
            const size_t room = BITS32_WORD_BITS - offset;
            const unsigned count = end - bit < room ? (unsigned)(end - bit) : (unsigned)room;
            kept -= __builtin_popcount(state[bit / BITS32_WORD_BITS] & bits32_run(offset, count));
            bit += count;
        }
    }
    return kept;
}
