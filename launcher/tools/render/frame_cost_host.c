/* The shared frame_cost instance of a host build defining FRAME_COST_HOST:
 * profile/frame_cost.c without its counters and tasks. It names each bracket
 * it has no slot for, which the report line only counts. */
#include <stdio.h>

#include "core/timing.h"
#include "profile/frame_cost.h"

#ifndef FRAME_COST_HOST
#error "build this file with FRAME_COST_HOST defined"
#endif

static frame_cost_t shared;

int
frame_cost_begin(void) {
    return frame_cost_enter(&shared, timing_now_us());
}

int64_t
frame_cost_end(int mark, const char* name) {
    const int dropped = shared.dropped;
    const int64_t elapsed_us = frame_cost_leave_counted(&shared, mark, name, timing_now_us(), 0, 0);
    if (shared.dropped > dropped) {
        (void)fprintf(stderr, "FRAME_COST no slot for %s\n", name);
    }
    return elapsed_us;
}

int
frame_cost_take_report(uint32_t frames, char* out, size_t out_size) {
    return frame_cost_report(&shared, frames, out, out_size);
}

void
frame_cost_take_clear(void) {
    (void)frame_cost_report(&shared, 1, NULL, 0);
}