/* shell_clock: the whole milliseconds the frame loop hands an app each pass. */
#pragma once

#include <stdint.h>

#include "math/scalar/units.h"

/* A stall must not reach an app as one long step. */
#define FRAME_DT_MAX_MS 250

/* Whole milliseconds since `previous_us`, moved on by them: what is left over
 * counts in the next step, so an app's time keeps up at any frame rate. */
static inline uint32_t
shell_clock_step(int64_t* previous_us, int64_t now_us) {
    const int64_t elapsed_us = now_us - *previous_us;
    *previous_us = now_us - (elapsed_us % MATH_US_PER_MS);
    const int64_t dt_ms = elapsed_us / MATH_US_PER_MS;
    return dt_ms > FRAME_DT_MAX_MS ? FRAME_DT_MAX_MS : (uint32_t)dt_ms;
}
