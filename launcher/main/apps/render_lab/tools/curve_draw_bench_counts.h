/* curve_draw_bench_counts: draw counters for the opted-in host benchmark build. */
#pragma once

#ifdef ESP_PLATFORM
#error "Curve benchmark counters require a host build"
#endif

#include <stdint.h>

typedef struct {
    uint64_t boxes;
    uint64_t projection_divisions;
    uint64_t segments_setup;
    uint64_t segments_coalesced;
    uint64_t segments_rejected;
    uint64_t screen_clips;
    uint64_t segments_dropped;
    uint64_t ribbons;
    uint64_t ribbon_quads;
    uint64_t triangles;
    uint64_t rows;
    uint64_t columns;
    uint64_t pixels_filled;
    uint64_t pixels_mixed;
} curve_bench_counts_t;

enum { CURVE_BENCH_TOP, CURVE_BENCH_BOTTOM, CURVE_BENCH_FRAME, CURVE_BENCH_SCOPES };

extern curve_bench_counts_t* curve_bench_counts;
extern curve_bench_counts_t* curve_bench_scopes;
#define CURVE_BENCH_SCOPE(scope) (curve_bench_counts = curve_bench_scopes != NULL ? &curve_bench_scopes[scope] : NULL)
#define CURVE_BENCH_END()        (curve_bench_counts = NULL)
#define CURVE_BENCH_COUNT(field, amount)                                                                               \
    do {                                                                                                               \
        if (curve_bench_counts != NULL) {                                                                              \
            curve_bench_counts->field += (uint64_t)(amount);                                                           \
        }                                                                                                              \
    } while (0)
