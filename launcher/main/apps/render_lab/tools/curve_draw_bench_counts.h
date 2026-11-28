/* curve_draw_bench_counts: draw counters for the opted-in host benchmark build. */
#pragma once

#ifdef ESP_PLATFORM
#error "Curve benchmark counters require a host build"
#endif

#include <stdint.h>

typedef struct {
    uint64_t boxes;
    uint64_t segments_setup;
    uint64_t segments_coalesced;
    uint64_t segments_rejected;
    uint64_t triangles;
    uint64_t rows;
    uint64_t pixels_filled;
    uint64_t pixels_mixed;
} curve_bench_counts_t;

extern curve_bench_counts_t* curve_bench_counts;
#define CURVE_BENCH_COUNT(field, amount)                                                                               \
    do {                                                                                                               \
        if (curve_bench_counts != NULL) {                                                                              \
            curve_bench_counts->field += (uint64_t)(amount);                                                           \
        }                                                                                                              \
    } while (0)
