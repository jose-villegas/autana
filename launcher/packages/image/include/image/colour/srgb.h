/*
 * srgb: the sRGB transfer function of IEC 61966-2-1 between linear light and
 * encoded [0, 1], per channel and as 0xRRGGBB.
 */
#pragma once

#include <math.h>
#include <stdint.h>

#include "math/linear/vec3f.h"

#define SRGB_ENCODED_CUTOFF 0.04045F
#define SRGB_LINEAR_CUTOFF  0.0031308F
#define SRGB_SLOPE          12.92F
#define SRGB_OFFSET         0.055F
#define SRGB_GAMMA          2.4F
#define SRGB_BYTE_MAX       255.0F

static inline float
srgbf_decode(float encoded) {
    return encoded <= SRGB_ENCODED_CUTOFF ? encoded / SRGB_SLOPE
                                          : powf((encoded + SRGB_OFFSET) / (1.0F + SRGB_OFFSET), SRGB_GAMMA);
}

/* Clamped to [0, 1] first; NaN encodes to 0. */
static inline float
srgbf_encode(float linear) {
    if (!(linear > 0.0F)) {
        return 0.0F;
    }
    if (linear >= 1.0F) {
        return 1.0F;
    }
    return linear <= SRGB_LINEAR_CUTOFF ? linear * SRGB_SLOPE
                                        : ((1.0F + SRGB_OFFSET) * powf(linear, 1.0F / SRGB_GAMMA)) - SRGB_OFFSET;
}

static inline float
srgbf_decode_byte(uint8_t encoded) {
    return srgbf_decode((float)encoded / SRGB_BYTE_MAX);
}

static inline uint8_t
srgbf_encode_byte(float linear) {
    return (uint8_t)((srgbf_encode(linear) * SRGB_BYTE_MAX) + 0.5F);
}

/* 0xRRGGBB to linear light, one channel per component. */
static inline vec3f_t
srgbf_decode_rgb888(uint32_t rgb) {
    return (vec3f_t){srgbf_decode_byte((uint8_t)(rgb >> 16)), srgbf_decode_byte((uint8_t)(rgb >> 8)),
                     srgbf_decode_byte((uint8_t)rgb)};
}

/* Linear light to 0xRRGGBB, each channel clamped and rounded as srgbf_encode_byte. */
static inline uint32_t
srgbf_encode_rgb888(vec3f_t linear) {
    return ((uint32_t)srgbf_encode_byte(linear.x) << 16) | ((uint32_t)srgbf_encode_byte(linear.y) << 8)
           | srgbf_encode_byte(linear.z);
}
