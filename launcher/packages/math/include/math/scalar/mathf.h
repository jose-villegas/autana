/*
 * mathf: single-precision float's scalar operations for the math templates
 * (docs/math/Scalar.md). The FPU has no double, so one stray promotion costs an
 * order of magnitude; main and every package refuse the promotion in their
 * CMakeLists.txt. Angles are radians. Needs libm for sqrtf,
 * sinf and cosf. A `w` operation is the one a dot product sums with.
 */
#pragma once

#include <assert.h>
#include <float.h>
#include <math.h>
#include <stdint.h>

#include "math/scalar/float_bits.h"

#ifdef __XTENSA__
#include "sdkconfig.h"
#endif

static inline float
mathf_zero(void) {
    return 0.0F;
}

static inline float
mathf_one(void) {
    return 1.0F;
}

static inline float
mathf_half(void) {
    return 0.5F;
}

static inline float
mathf_abs(float a) {
    return fabsf(a);
}

static inline float
mathf_two(void) {
    return 2.0F;
}

static inline float
mathf_four(void) {
    return 4.0F;
}

static inline float
mathf_clamp(float v, float lo, float hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

static inline float
mathf_add(float a, float b) {
    return a + b;
}

static inline float
mathf_sub(float a, float b) {
    return a - b;
}

static inline float
mathf_neg(float a) {
    return -a;
}

static inline float
mathf_mul(float a, float b) {
    return a * b;
}

/* Equal products of finite inputs cancel to exactly +0 when the rounded product is finite. The correction takes
 * about four FPU operations against two for a difference using one fmaf. */
/* source: Jeannerod et al. 2013 */
static inline float
mathf_diff_products(float a, float b, float c, float d) {
    const float cd = c * d;
    const float residual = fmaf(-c, d, cd);
    return fmaf(a, b, -cd) + residual;
}

static inline float
mathf_div(float a, float b) {
    return a / b;
}

#if !defined(__XTENSA__)
/* The board's recip0.s and rsqrt0.s, read off it input by input: each seed is the leading mantissa bits' table entry,
 * a 7-bit mantissa, under an exponent derived from the input's. */
#define MATHF_SEED_INDEX_BITS     7
#define MATHF_SEED_INDEX_SHIFT    (MATHF_FRACTION_BITS - MATHF_SEED_INDEX_BITS)
/* What rsqrt0.s gives for a negative input: a NaN. */
#define MATHF_RSQRT_SEED_NEGATIVE UINT32_C(0xFFFF0000)

/* recip0.s mantissas by the input's leading 7 mantissa bits. */
static const uint8_t mathf_recip_seed_mantissas[1U << MATHF_SEED_INDEX_BITS] = {
    0x7f, 0x7d, 0x7b, 0x79, 0x77, 0x75, 0x74, 0x72, 0x70, 0x6e, 0x6d, 0x6b, 0x69, 0x68, 0x66, 0x64, 0x63, 0x61, 0x60,
    0x5e, 0x5d, 0x5b, 0x5a, 0x58, 0x57, 0x55, 0x54, 0x53, 0x51, 0x50, 0x4f, 0x4d, 0x4c, 0x4b, 0x4a, 0x48, 0x47, 0x46,
    0x45, 0x44, 0x42, 0x41, 0x40, 0x3f, 0x3e, 0x3d, 0x3c, 0x3b, 0x3a, 0x39, 0x38, 0x37, 0x36, 0x35, 0x34, 0x33, 0x32,
    0x31, 0x30, 0x2f, 0x2e, 0x2d, 0x2c, 0x2b, 0x2a, 0x29, 0x28, 0x28, 0x27, 0x26, 0x25, 0x24, 0x23, 0x23, 0x22, 0x21,
    0x20, 0x1f, 0x1f, 0x1e, 0x1d, 0x1c, 0x1c, 0x1b, 0x1a, 0x19, 0x19, 0x18, 0x17, 0x17, 0x16, 0x15, 0x15, 0x14, 0x13,
    0x13, 0x12, 0x11, 0x11, 0x10, 0x0f, 0x0f, 0x0e, 0x0e, 0x0d, 0x0c, 0x0c, 0x0b, 0x0b, 0x0a, 0x09, 0x09, 0x08, 0x08,
    0x07, 0x07, 0x06, 0x05, 0x05, 0x04, 0x04, 0x03, 0x03, 0x02, 0x02, 0x01, 0x01, 0x01,
};

/* rsqrt0.s mantissas: odd biased exponents ([1,2)) then even ([2,4)), each by the input's leading 6 mantissa bits. */
static const uint8_t mathf_rsqrt_seed_mantissas[1U << MATHF_SEED_INDEX_BITS] = {
    0x7f, 0x7d, 0x7b, 0x79, 0x77, 0x76, 0x74, 0x72, 0x71, 0x6f, 0x6d, 0x6c, 0x6a, 0x69, 0x67, 0x66, 0x64, 0x63, 0x61,
    0x60, 0x5f, 0x5d, 0x5c, 0x5b, 0x5a, 0x58, 0x57, 0x56, 0x55, 0x54, 0x53, 0x52, 0x50, 0x4f, 0x4e, 0x4d, 0x4c, 0x4b,
    0x4a, 0x49, 0x48, 0x47, 0x46, 0x46, 0x45, 0x44, 0x43, 0x42, 0x41, 0x40, 0x3f, 0x3f, 0x3e, 0x3d, 0x3c, 0x3b, 0x3b,
    0x3a, 0x39, 0x38, 0x38, 0x37, 0x36, 0x35, 0x34, 0x33, 0x32, 0x30, 0x2f, 0x2e, 0x2c, 0x2b, 0x2a, 0x29, 0x28, 0x27,
    0x26, 0x25, 0x23, 0x22, 0x21, 0x20, 0x1f, 0x1e, 0x1e, 0x1d, 0x1c, 0x1b, 0x1a, 0x19, 0x18, 0x17, 0x17, 0x16, 0x15,
    0x14, 0x13, 0x13, 0x12, 0x11, 0x10, 0x10, 0x0f, 0x0e, 0x0e, 0x0d, 0x0c, 0x0c, 0x0b, 0x0a, 0x0a, 0x09, 0x09, 0x08,
    0x07, 0x07, 0x06, 0x06, 0x05, 0x04, 0x04, 0x03, 0x03, 0x02, 0x02, 0x01, 0x01, 0x00,
};

/* For a nonzero finite magnitude, its fraction bits with the leading one dropped, and its biased exponent; a
 * subnormal is normalised, so its exponent is below one. */
static inline uint32_t
mathf_seed_fraction(uint32_t magnitude, int* exponent) {
    const uint32_t fraction = magnitude & MATHF_FRACTION_MASK;
    *exponent = (int)(magnitude >> MATHF_FRACTION_BITS);
    if (*exponent != 0) {
        return fraction;
    }
    const int shift = __builtin_clz(fraction) - (31 - MATHF_FRACTION_BITS);
    *exponent = 1 - shift;
    return (fraction << shift) & MATHF_FRACTION_MASK;
}
#endif

/* recip0.s: on the board the instruction, elsewhere its bit-exact emulation (NaN inputs give a NaN). */
static inline __attribute__((always_inline)) float
mathf_recip_seed(float a) {
#if defined(__XTENSA__)
    float y;
    __asm__("recip0.s %0, %1" : "=f"(y) : "f"(a));
    return y;
#else
    const uint32_t bits = mathf_bits(a);
    const uint32_t sign = bits & MATHF_SIGN_BIT;
    const uint32_t magnitude = bits & ~MATHF_SIGN_BIT;
    if (magnitude > MATHF_INFINITY_BITS) {
        return a;
    }
    if (magnitude == 0) {
        return mathf_from_bits(sign | MATHF_INFINITY_BITS);
    }
    if (magnitude == MATHF_INFINITY_BITS) {
        return mathf_from_bits(sign);
    }
    int exponent;
    const uint32_t mantissa =
        mathf_recip_seed_mantissas[mathf_seed_fraction(magnitude, &exponent) >> MATHF_SEED_INDEX_SHIFT];
    /* 1/a's exponent: the seed for [1,2) lies in [1/2,1). */
    const int result = (2 * MATHF_EXPONENT_BIAS - 1) - exponent;
    if (result >= (int)(MATHF_INFINITY_BITS >> MATHF_FRACTION_BITS)) {
        return mathf_from_bits(sign | MATHF_INFINITY_BITS);
    }
    if (result > 0) {
        return mathf_from_bits(sign | ((uint32_t)result << MATHF_FRACTION_BITS) | (mantissa << MATHF_SEED_INDEX_SHIFT));
    }
    /* A subnormal seed: the significand, leading one included, shifted down; its low bits are zero, so it is exact. */
    const uint32_t significand = (UINT32_C(1) << MATHF_SEED_INDEX_BITS) | mantissa;
    return mathf_from_bits(sign | (significand << (MATHF_SEED_INDEX_SHIFT - 1 + result)));
#endif
}

/* rsqrt0.s: on the board the instruction, elsewhere its bit-exact emulation (NaN inputs give a NaN). */
static inline __attribute__((always_inline)) float
mathf_rsqrt_seed(float value) {
#if defined(__XTENSA__)
    float seed;
    __asm__("rsqrt0.s %0, %1" : "=f"(seed) : "f"(value));
    return seed;
#else
    const uint32_t bits = mathf_bits(value);
    const uint32_t magnitude = bits & ~MATHF_SIGN_BIT;
    if (magnitude > MATHF_INFINITY_BITS) {
        return value;
    }
    if (magnitude == 0) {
        return mathf_from_bits(bits | MATHF_INFINITY_BITS);
    }
    if (bits & MATHF_SIGN_BIT) {
        return mathf_from_bits(MATHF_RSQRT_SEED_NEGATIVE);
    }
    if (magnitude == MATHF_INFINITY_BITS) {
        return 0.0F;
    }
    int exponent;
    const uint32_t fraction = mathf_seed_fraction(magnitude, &exponent);
    const uint32_t odd = (uint32_t)exponent & 1U;
    const uint32_t mantissa = mathf_rsqrt_seed_mantissas[((odd ^ 1U) << (MATHF_SEED_INDEX_BITS - 1))
                                                         | (fraction >> (MATHF_SEED_INDEX_SHIFT + 1))];
    /* 1/sqrt(v)'s exponent, rounded so the seed for [1,4) lies in [1/2,1): 126 - floor((e - 127) / 2). */
    const uint32_t result = (uint32_t)(3 * MATHF_EXPONENT_BIAS - 1 - exponent) / 2U;
    return mathf_from_bits((result << MATHF_FRACTION_BITS) | (mantissa << MATHF_SEED_INDEX_SHIFT));
#endif
}

/* Each Newton correction is one step function spelled with fmaf: the board runs it as madd.s/msub.s and the
 * host rounds it the same way, so both compute the same bits. Espressif QEMU, lacking the seeds and a fused
 * madd, divides. */
#if !defined(__XTENSA__) || CONFIG_MATH_FPU_RECIP
/* y + y(1 - ay): one correction of reciprocal estimate y of a. */
static inline __attribute__((always_inline)) float
mathf_recip_step(float a, float y) {
    return fmaf(y, fmaf(-a, y, 1.0F), y);
}

/* y + (y/2)(1 - vy^2): one correction of reciprocal-root estimate y of v. */
static inline __attribute__((always_inline)) float
mathf_rsqrt_step(float value, float y) {
    return fmaf(0.5F * y, fmaf(-(value * y), y, 1.0F), y);
}

/* y(3/2 - (v/2)y^2): the single correction mathf_rsqrt_approx makes. */
static inline __attribute__((always_inline)) float
mathf_rsqrt_approx_step(float value, float y) {
    return fmaf(-(0.5F * value * y), y, 1.5F) * y;
}
#endif

/* Nonzero inputs away from float range limits; CONFIG_MATH_FPU_RECIP enables the seed. */
/* For nonzero input a, reciprocal seed y with two Newton corrections. | y = y + y(1 - ay) | signed magnitudes and power-of-two edges */

/* source: Muller et al. 2018 */
/* exact: y = 1/a */
/* FAST_PATH(mathf_recip_f, div_recip_f, MATHF_RECIP_ULP_LIMIT) */

static inline __attribute__((always_inline)) float
mathf_recip(float a) {
#if !defined(__XTENSA__) || CONFIG_MATH_FPU_RECIP
    const float y = mathf_recip_seed(a);
    return mathf_recip_step(a, mathf_recip_step(a, y));
#else
    return 1.0F / a;
#endif
}

/* Nonzero normal inputs of either sign with normal reciprocals, away from float range limits. */
/* For nonzero input a, reciprocal seed y with one Newton correction. | y = y + y(1 - ay) | all mantissas in [1,2), both signs, normal exponent strides and edges */

/* source: Muller et al. 2018 */
/* exact: y = 1/a */
/* FAST_PATH(mathf_recip_approx_f, div_recip_f, MATHF_RECIP_APPROX_RELATIVE_LIMIT) */

static inline __attribute__((always_inline)) float
mathf_recip_approx(float a) {
#if !defined(__XTENSA__) || CONFIG_MATH_FPU_RECIP
    return mathf_recip_step(a, mathf_recip_seed(a));
#else
    return 1.0F / a;
#endif
}

/* The board proof's maximum rounded up to a power of two: the approximation keeps this many bits. */
#define MATHF_RECIP_APPROX_BITS           14
#define MATHF_RECIP_APPROX_RELATIVE_LIMIT (1.0F / (float)(1UL << MATHF_RECIP_APPROX_BITS))
/* One seed correction trades accuracy for throughput; the suite proves this bound. */
#define MATHF_RSQRT_APPROX_RELATIVE_LIMIT 0.0001F
/* Two seed corrections must stay close to the correctly rounded reciprocal root. */
#define MATHF_RSQRT_ULP_LIMIT             1
/* The reciprocal sweep guards the two-correction path against division. */
#define MATHF_RECIP_ULP_LIMIT             1
/* Vector component sweeps bound the error introduced by reciprocal-length scaling. */
#define MATHF_NORMALIZE_ULP_LIMIT         1
/* Quaternion interpolation compounds reciprocal-length scaling and blend rounding. */
#define MATHF_NLERP_ULP_LIMIT             2

/* One correction serves callers that accept the relative error limit for positive normal inputs. */
/* For positive input v, reciprocal-root seed y with one Newton correction. | y = y(3/2 - (v/2)y^2) | all mantissas in [1,4), normal exponent strides and edges */

/* source: Muller et al. 2018 */
/* exact: y = 1/\sqrt{v} */
/* FAST_PATH(mathf_rsqrt_approx_f, div_rsqrt_f, MATHF_RSQRT_APPROX_RELATIVE_LIMIT) */

static inline __attribute__((always_inline)) float
mathf_rsqrt_approx(float value) {
#if !defined(__XTENSA__) || CONFIG_MATH_FPU_RECIP
    return mathf_rsqrt_approx_step(value, mathf_rsqrt_seed(value));
#else
    return 1.0F / sqrtf(value);
#endif
}

#if !defined(__XTENSA__) || CONFIG_MATH_FPU_RECIP
/* Positive normal inputs need no subnormal fallback. */
static inline __attribute__((always_inline)) float
mathf_rsqrt_normal(float value) {
    const float seed = mathf_rsqrt_seed(value);
    return mathf_rsqrt_step(value, mathf_rsqrt_step(value, seed));
}
#endif

/* Subnormal squared lengths retain the 1 / sqrtf path. On the board +inf gives NaN, outside normalize's domain. */
/* For positive input v, reciprocal-root seed y with two Newton corrections. | y = y + (y/2)(1 - vy^2) | all mantissas in [1,4), normal exponent strides and edges */

/* source: Muller et al. 2018 */
/* exact: y = 1/\sqrt{v} */
/* FAST_PATH(mathf_rsqrt_f, div_rsqrt_f, MATHF_RSQRT_ULP_LIMIT) */

static inline __attribute__((always_inline)) float
mathf_rsqrt(float value) {
#if !defined(__XTENSA__) || CONFIG_MATH_FPU_RECIP
    if (value < FLT_MIN) {
        return 1.0F / sqrtf(value);
    }
    return mathf_rsqrt_normal(value);
#else
    return 1.0F / sqrtf(value);
#endif
}

static inline float
mathf_sqrt(float a) {
    return sqrtf(a);
}

static inline float
mathf_half_sin(float angle) {
    return sinf(angle * 0.5F);
}

static inline float
mathf_half_cos(float angle) {
    return cosf(angle * 0.5F);
}

/* a0 * b0 + a1 * b1 + c: each product added to c with one rounding (fmaf), first product first. */
static inline float
mathf_dot2c(float a0, float b0, float a1, float b1, float c) {
    return fmaf(a1, b1, fmaf(a0, b0, c));
}

/* a0 * b0 + a1 * b1 + a2 * b2 + c: each product added to c with one rounding (fmaf), first product first. */
static inline float
mathf_dot3c(float a0, float b0, float a1, float b1, float a2, float b2, float c) {
    return fmaf(a2, b2, fmaf(a1, b1, fmaf(a0, b0, c)));
}

/* a * b + c with one rounding: C's fmaf, which the board runs as madd.s. */
static inline float
mathf_fma(float a, float b, float c) {
    return fmaf(a, b, c);
}

/* The templates' widening operations (docs/math/Conventions.md#templates), not for callers. */
static inline float
_mathf_wmul(float a, float b) {
    return a * b;
}

static inline float
_mathf_wmadd(float a, float b, float acc) {
    return mathf_fma(a, b, acc);
}

static inline float
_mathf_wmsub(float a, float b, float acc) {
    return mathf_fma(-a, b, acc);
}

static inline float
mathf_lerp(float a, float b, float t) {
    return fmaf(b - a, t, a);
}

static inline float
mathf_min(float a, float b) {
    return a < b ? a : b;
}

static inline float
mathf_max(float a, float b) {
    return a < b ? b : a;
}

/* Reciprocal and product rounding must leave the floor within one integer. */
#define MATHF_REPEAT_FAST_QUOTIENT 0x1p22F
_Static_assert((MATHF_RECIP_ULP_LIMIT + 0.5F) * MATHF_REPEAT_FAST_QUOTIENT * FLT_EPSILON < 1.0F,
               "repeat quotient guard exceeds the reciprocal error bound");

/* For input v and positive period len, reciprocal quotient and fused remainder r, with range fallback. | r = fma(-floor(v/len), len, v) | signed float bit patterns, quotient guard and endpoint edges */

/* Exactness for the floor quotient follows from 0 <= r < len. */
/* source: Muller et al. 2018 */
/* exact: r = v - \lfloor v/len \rfloor len */
/* FAST_PATH(wrap_f, wrap_fmodf_f, MATHF_WRAP_ULP_LIMIT=0 ulp) */

static inline float
mathf_repeat(float v, float len) {
    assert(len > 0.0F);
    if (v >= 0.0F && v < len) {
        return v;
    }
    /* QEMU's msub.s rounds the product, so the fused remainder is not exact there. */
#if !defined(__XTENSA__) || CONFIG_MATH_FPU_FUSED_MADD
    const float reciprocal = mathf_recip(len);
    const float quotient = v * reciprocal;
    if (fabsf(quotient) < MATHF_REPEAT_FAST_QUOTIENT && len <= FLT_MAX) {
        float q = (float)(int32_t)quotient;
        if (q > quotient) {
            q -= 1.0F;
        }
        /* For the correct floor, fmaf rounds v - q*len once: the exact fmodf
         * remainder for v >= 0, or the same rounding as len - |fmodf| for v < 0. */
        float rem = fmaf(-q, len, v);
        if (rem < 0.0F) {
            rem = fmaf(-(q - 1.0F), len, v);
        } else if (rem >= len) {
            rem = fmaf(-(q + 1.0F), len, v);
            /* A negative correction means the remainder rounded onto the excluded endpoint. */
            if (rem < 0.0F) {
                return 0.0F;
            }
        }
        /* fmodf preserves the dividend's sign on exact multiples. */
        if (rem == 0.0F) {
            return copysignf(0.0F, v);
        }
        return rem < len ? rem : 0.0F;
    }
#endif
    float r = fmodf(v, len);
    if (r < 0.0F) {
        r += len;
    }
    /* A tiny negative input can round the remainder up to the excluded endpoint. */
    return r < len ? r : 0.0F;
}

static inline float
mathf_wrap(float v, float lo, float hi) {
    assert(lo < hi);
    const float wrapped = lo + mathf_repeat(v - lo, hi - lo);
    return wrapped < hi ? wrapped : lo;
}
