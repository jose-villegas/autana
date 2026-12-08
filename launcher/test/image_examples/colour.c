/* Lighten a 24-bit sRGB colour in OKLab, where a lightness step looks even. */
#include "image/colour/oklab.h"
#include "image/colour/srgb.h"

uint32_t
colour_example_lighten(uint32_t rgb, float step) {
    oklabf_t lab = oklabf_from_linear(srgbf_decode_rgb888(rgb));
    lab.l += step;
    return srgbf_encode_rgb888(oklabf_to_linear(lab)); /* may leave [0, 1]; encode clamps */
}
