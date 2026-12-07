/* float_bits: bit-preserving transfers between float and uint32_t. */
#pragma once

#include <float.h>
#include <stdint.h>
#include <string.h>

/* binary32's layout: fraction field width, exponent bias, and the sign, fraction and infinity bit patterns. */
#define MATHF_FRACTION_BITS   (FLT_MANT_DIG - 1)
#define MATHF_EXPONENT_BIAS   (FLT_MAX_EXP - 1)
#define MATHF_SIGNIFICAND_ONE (UINT32_C(1) << MATHF_FRACTION_BITS)
#define MATHF_FRACTION_MASK   (MATHF_SIGNIFICAND_ONE - 1U)
#define MATHF_SIGN_BIT        (UINT32_C(1) << 31)
#define MATHF_INFINITY_BITS   (UINT32_C(0xFF) << MATHF_FRACTION_BITS)

/* Xtensa bit transfers avoid spilling float values through the stack. */
static inline __attribute__((always_inline)) uint32_t
mathf_bits(float value) {
#ifdef __XTENSA__
    uint32_t bits;
    __asm__("rfr %0, %1" : "=a"(bits) : "f"(value));
    return bits;
#else
    uint32_t bits;
    memcpy(&bits, &value, sizeof bits);
    return bits;
#endif
}

static inline __attribute__((always_inline)) float
mathf_from_bits(uint32_t bits) {
#ifdef __XTENSA__
    float value;
    __asm__("wfr %0, %1" : "=f"(value) : "a"(bits));
    return value;
#else
    float value;
    memcpy(&value, &bits, sizeof value);
    return value;
#endif
}

/* For positive normal a, the e with a in [2^(e-1), 2^e): frexpf's exponent,
 * read off the bits without a libm call. */
static inline __attribute__((always_inline)) int
mathf_exponent(float a) {
    return (int)((mathf_bits(a) & ~MATHF_SIGN_BIT) >> MATHF_FRACTION_BITS) - (MATHF_EXPONENT_BIAS - 1);
}
