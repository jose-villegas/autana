/* mathf_round: scalar rounding to nearest, ties away from zero; finite inputs saturate to the destination type. */
#pragma once

#include <stdint.h>

/* The largest float below 2^31, so a clamped value still converts. */
#define MATH_FLOAT_INT_LIMIT 2147483520.0F

/* Finite ordered bounds; NaN maps to lo and infinities to the corresponding bound. */
static inline float
mathf_clamp_finite(float v, float lo, float hi) {
    return v > lo ? (v < hi ? v : hi) : lo;
}

/* Finite input whose nearest integer is representable as int32. */
static inline int32_t
mathf_round_i32_in_range(float v) {
    const int32_t whole = (int32_t)v;
    const float fraction = v - (float)whole;
    return whole + (fraction >= 0.5F ? 1 : fraction <= -0.5F ? -1 : 0);
}

static inline int32_t
mathf_round_i32(float v) {
    if (v >= MATH_FLOAT_INT_LIMIT) {
        return INT32_MAX;
    }
    if (v <= -MATH_FLOAT_INT_LIMIT) {
        return INT32_MIN;
    }
    return mathf_round_i32_in_range(v);
}

/* NaN maps to INT16_MIN; infinities saturate to the corresponding bound. */
static inline int16_t
mathf_round_i16(float v) {
    return (int16_t)mathf_round_i32_in_range(mathf_clamp_finite(v, (float)INT16_MIN, (float)INT16_MAX));
}

/* One int16 step is scale units. */
static inline int16_t
mathf_round_s(float v, float scale) {
    return mathf_round_i16(v / scale);
}

/* The floor of `v` clamped to [-limit, limit], 0 < limit <= 2^24 so every integer in range is a float, with no
 * library call: truncate, then step down where truncation went up. NaN maps to -limit. */
static inline int32_t
mathf_floor_i32_in(float v, int32_t limit) {
    const float clamped = mathf_clamp_finite(v, (float)-limit, (float)limit);
    const int32_t whole = (int32_t)clamped;
    return whole - ((float)whole > clamped ? 1 : 0);
}

/* The ceiling of `v` clamped to [-limit, limit], as mathf_floor_i32_in() takes `limit`. NaN maps to -limit. */
static inline int32_t
mathf_ceil_i32_in(float v, int32_t limit) {
    const float clamped = mathf_clamp_finite(v, (float)-limit, (float)limit);
    const int32_t whole = (int32_t)clamped;
    return whole + ((float)whole < clamped ? 1 : 0);
}
