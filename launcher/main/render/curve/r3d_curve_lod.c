#include "render/curve/r3d_curve_lod.h"

#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    uint16_t first, last;
} knot_span_t;

static double
chord_error(const r3d_curve_knot_t* a, const r3d_curve_knot_t* b, const r3d_curve_knot_t* k) {
    const double dx = b->x - a->x, dy = b->y - a->y, dz = b->z - a->z;
    const double x = k->x - a->x, y = k->y - a->y, z = k->z - a->z;
    const double length2 = (dx * dx) + (dy * dy) + (dz * dz);
    const double dot = (x * dx) + (y * dy) + (z * dz);
    if (dot <= 0.0) {
        return sqrt((x * x) + (y * y) + (z * z)) + abs((int)k->radius - a->radius);
    }
    if (dot >= length2) {
        const double ex = x - dx, ey = y - dy, ez = z - dz;
        return sqrt((ex * ex) + (ey * ey) + (ez * ez)) + abs((int)k->radius - b->radius);
    }
    const double cx = (y * dz) - (z * dy), cy = (z * dx) - (x * dz), cz = (x * dy) - (y * dx);
    const double radius = ((k->radius - a->radius) * length2) - ((b->radius - a->radius) * dot);
    return sqrt(((cx * cx) + (cy * cy) + (cz * cz)) / length2) + fabs(radius) / length2;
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
            const int middle = (span.first + span.last) / 2;
            int split = middle;
            double greatest = 0.0;
            for (int i = span.first + 1; i < span.last; i++) {
                const double error = chord_error(&knots[span.first], &knots[span.last], &knots[i]);
                if (error > greatest || (error == greatest && abs(i - middle) < abs(split - middle))) {
                    greatest = error;
                    split = i;
                }
            }
            const uint16_t a = errors[span.first], b = errors[span.last];
            const uint16_t parent = a < b ? a : b;
            const uint16_t limit = parent == R3D_CURVE_ERROR_KEEP ? R3D_CURVE_ERROR_KEEP - 1U : parent;
            errors[split] = greatest >= limit ? limit : (uint16_t)ceil(greatest);
            if (errors[split] == 0) {
                memset(errors + span.first + 1, 0, (size_t)(span.last - span.first - 1) * sizeof(*errors));
                break;
            }
            const knot_span_t left = {span.first, (uint16_t)split}, right = {(uint16_t)split, span.last};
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
