#include "draw_palette_gen.h"

#include <math.h>
#include <stdbool.h>

#include "gfx/present/modes/indexed/gfx_indexed.h"
#include "image/colour/oklab.h"
#include "image/colour/srgb.h"
#include "image/palette/palette.h"
#include "image/pixel/bayer.h"
#include "image/pixel/rgb565.h"

static oklabf_t
lab_of_rgb888(uint32_t rgb888) {
    return oklabf_from_linear(srgbf_decode_rgb888(rgb888));
}

static oklabf_t
rgb565_native_to_lab(uint16_t native) {
    return lab_of_rgb888(rgb565be_to_rgb888(rgb565_swap(native)));
}

void
draw_palette_gen_build_index_map(const palette_t* palette, int first_index, uint8_t out_map[65536]) {
    oklabf_t entry_lab[PALETTE_MAX_ENTRIES];
    for (int i = first_index; i < palette->count; i++) {
        entry_lab[i] = rgb565_native_to_lab(rgb565_swap(palette->entries[i]));
    }

    for (int k = 0; k < 65536; k++) {
        const oklabf_t target = rgb565_native_to_lab((uint16_t)k);
        float d;
        out_map[k] =
            (uint8_t)(first_index + oklabf_nearest(entry_lab + first_index, palette->count - first_index, target, &d));
    }
}

draw_palette_dither_t
draw_palette_gen_nearest(const oklabf_t* lab, int count, oklabf_t target) {
    float d;
    const int i = oklabf_nearest(lab, count, target, &d);
    return (draw_palette_dither_t){(uint8_t)i, (uint8_t)i, 0, sqrt(d), 0.0};
}

/* Between entries i and j, the level nearest the target's projection onto
 * their segment and one on each side, keeping *best and *best_cost if one wins. */
static void
try_dither_pair(const vec3f_t* lin, const oklabf_t* lab, int i, int j, int levels, double grain_charge, oklabf_t target,
                vec3f_t target_lin, double* best_cost, draw_palette_dither_t* best) {
    const vec3f_t d = vec3f_sub(lin[j], lin[i]);
    const double den = vec3f_dot(d, d);
    if (den <= 0.0) {
        return;
    }
    const double t = vec3f_dot(vec3f_sub(target_lin, lin[i]), d) / den;
    const int centre = (int)lround(t * levels);
    const double grain = sqrt(oklabf_distance_squared(lab[i], lab[j]));
    for (int level = centre - 1; level <= centre + 1; level++) {
        if (level < 1 || level >= levels) {
            continue;
        }
        const vec3f_t mix = vec3f_madd(d, (float)level / (float)levels, lin[i]);
        const double e = sqrt(oklabf_distance_squared(target, oklabf_from_linear(mix)));
        const double cost = e + (grain_charge * grain);
        if (cost < *best_cost) {
            *best_cost = cost;
            *best = (draw_palette_dither_t){(uint8_t)i, (uint8_t)j, (uint8_t)level, e, grain};
        }
    }
}

draw_palette_dither_t
draw_palette_gen_choose_dither(const vec3f_t* lin, const oklabf_t* lab, int count, int levels, double grain_charge,
                               oklabf_t target, vec3f_t target_lin) {
    draw_palette_dither_t best = draw_palette_gen_nearest(lab, count, target);
    double best_cost = best.error;
    for (int i = 0; i < count; i++) {
        for (int j = i + 1; j < count; j++) {
            try_dither_pair(lin, lab, i, j, levels, grain_charge, target, target_lin, &best_cost, &best);
        }
    }
    return best;
}

static void
lin_lab_of_palette16(const palette_t* palette16, vec3f_t out_lin[16], oklabf_t out_lab[16]) {
    for (int i = 0; i < palette16->count; i++) {
        const uint32_t rgb888 = rgb565be_to_rgb888(palette16->entries[i]);
        out_lin[i] = srgbf_decode_rgb888(rgb888);
        out_lab[i] = oklabf_from_linear(out_lin[i]);
    }
}

/* palette256 entry `i`'s own dither choice against palette16, the one
 * step every build function below shares; only how each lays lo/hi/level
 * onto pixels or cells differs. */
static draw_palette_dither_t
dither_choice_of_entry(const palette_t* palette256, int i, const vec3f_t* lin16, const oklabf_t* lab16, int count16) {
    const uint32_t rgb888 = rgb565be_to_rgb888(palette256->entries[i]);
    const vec3f_t target_lin = srgbf_decode_rgb888(rgb888);
    const oklabf_t target_lab = oklabf_from_linear(target_lin);
    return draw_palette_gen_choose_dither(lin16, lab16, count16, BAYER4_LEVELS, 0.0, target_lab, target_lin);
}

/* palette256 entry `i`'s own NEAREST palette16 entry, never a blend:
 * GFX_DITHER_NONE's own choice. */
static uint8_t
nearest_index_of_entry(const palette_t* palette256, int i, const oklabf_t* lab16, int count16) {
    const uint32_t rgb888 = rgb565be_to_rgb888(palette256->entries[i]);
    const oklabf_t target_lab = lab_of_rgb888(rgb888);
    return draw_palette_gen_nearest(lab16, count16, target_lab).lo;
}

void
draw_palette_gen_build_dither16(const palette_t* palette256, const palette_t* palette16,
                                gfx_color_t out_table[PALETTE_MAX_ENTRIES * 16]) {
    vec3f_t lin16[16];
    oklabf_t lab16[16];
    lin_lab_of_palette16(palette16, lin16, lab16);

    for (int i = 0; i < palette256->count; i++) {
        const draw_palette_dither_t ch = dither_choice_of_entry(palette256, i, lin16, lab16, palette16->count);
        const uint8_t alpha = ch.level == 0 ? 0u : (uint8_t)(ch.level * 16u);

        for (int py = 0; py < 4; py++) {
            for (int px = 0; px < 4; px++) {
                const bool hi = bayer_covers(px, py, alpha);
                out_table[i * GFX_INDEXED_DITHER16_PHASES + py * 4 + px] =
                    hi ? palette16->entries[ch.hi] : palette16->entries[ch.lo];
            }
        }
    }
}

void
draw_palette_gen_build_lut_nearest(const palette_t* palette256, const palette_t* palette16,
                                   gfx_color_t out_lut[PALETTE_MAX_ENTRIES]) {
    oklabf_t lab16[16];
    for (int i = 0; i < palette16->count; i++) {
        lab16[i] = lab_of_rgb888(rgb565be_to_rgb888(palette16->entries[i]));
    }

    for (int i = 0; i < palette256->count; i++) {
        out_lut[i] = palette16->entries[nearest_index_of_entry(palette256, i, lab16, palette16->count)];
    }
}

void
draw_palette_gen_build_dither_cell(const palette_t* palette256, const palette_t* palette16, bool bayer2,
                                   gfx_color_t* out_table) {
    vec3f_t lin16[16];
    oklabf_t lab16[16];
    lin_lab_of_palette16(palette16, lin16, lab16);
    /* bayer4x4 (bayer.h) at order 2: the same recursive Bayer
     * construction, its four taps spread over `level`'s own 0-16 domain. */
    static const uint8_t bayer2x2[4] = {0, 8, 12, 4};

    for (int i = 0; i < palette256->count; i++) {
        const draw_palette_dither_t ch = dither_choice_of_entry(palette256, i, lin16, lab16, palette16->count);
        if (!bayer2) {
            /* checker: solid when the search found no worthwhile blend,
             * else alternating; matches
             * gfx_indexed_expand_row_dither_cell()'s own (gx + cy) & 1 phase
             * order. */
            out_table[i * 2 + 0] = palette16->entries[ch.lo];
            out_table[i * 2 + 1] = palette16->entries[ch.level == 0 ? ch.lo : ch.hi];
            continue;
        }
        for (int p = 0; p < 4; p++) {
            const bool hi = ch.level > bayer2x2[p];
            out_table[i * 4 + p] = palette16->entries[hi ? ch.hi : ch.lo];
        }
    }
}

void
draw_palette_gen_build_dither_checker2(const palette_t* palette256, const palette_t* palette16,
                                       gfx_color_t out_table[PALETTE_MAX_ENTRIES * 2 * 2]) {
    vec3f_t lin16[16];
    oklabf_t lab16[16];
    lin_lab_of_palette16(palette16, lin16, lab16);

    for (int i = 0; i < palette256->count; i++) {
        const draw_palette_dither_t ch = dither_choice_of_entry(palette256, i, lin16, lab16, palette16->count);
        for (int py = 0; py < 2; py++) {
            for (int px = 0; px < 2; px++) {
                const bool hi = ch.level != 0 && ((px + py) & 1) != 0;
                out_table[(i * 2 + py) * 2 + px] = palette16->entries[hi ? ch.hi : ch.lo];
            }
        }
    }
}
