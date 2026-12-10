/*
 * draw_palette_gen, host-only build-time helpers for GFX_LAYOUT_INDEXED: the
 * tables derived from a finished palette (the reverse RGB565 -> index map and the
 * per-(index, Bayer phase) dither tables gfx_indexed.h reads). Choosing the
 * palette's colours is the generator's own work and stays out of this file;
 * nearest entries are found in OKLab so two entries close together do not
 * fight over which colour "belongs" to which by RGB distance alone.
 *
 * Never included from device code: it links libm and runs only on a host.
 */
#pragma once

#include <stdint.h>

#include "gfx/target/gfx_color.h"
#include "image/colour/oklab.h"
#include "image/palette/palette.h"
#include "image/pixel/bayer.h"

/* A dither of a palette's entries for one target colour: `lo` and `hi`
 * alternated, `level` of `levels` steps of the way to `hi` (0: `lo` alone). */
typedef struct {
    uint8_t lo, hi, level;
    double error; /* OKLab distance from the target to the pattern's linear-light average */
    double grain; /* OKLab distance between lo and hi, 0 for a solid entry */
} draw_palette_dither_t;

/* The single nearest of `count` entries, never a blend. */
draw_palette_dither_t draw_palette_gen_nearest(const oklabf_t* lab, int count, oklabf_t target);

/* The cheapest dither of `count` entries (linear light `lin`, OKLab `lab`)
 * for `target` (`target_lin` in linear light), by error + grain_charge *
 * grain: the nearest entry, or for each pair the level nearest the target's
 * least-squares projection onto their segment and one on each side. */
draw_palette_dither_t draw_palette_gen_choose_dither(const vec3f_t* lin, const oklabf_t* lab, int count, int levels,
                                                     double grain_charge, oklabf_t target, vec3f_t target_lin);

/* Nearest-OKLab index of every one of the 65536 possible native RGB565
 * keys among `palette->entries[first_index .. palette->count)`, a plain
 * flat search with no notion of per-material budgets or groups, the right
 * shape for a standard palette with no such structure of its own. Slow by
 * design (65536 * up to 256 OKLab distances): a generator's own one-time
 * cost, never paid on the device. */
void draw_palette_gen_build_index_map(const palette_t* palette, int first_index, uint8_t out_map[65536]);

/* Bakes `palette256`'s own colours against `palette16`'s ordered dither
 * (bayer_covers(), bayer.h) into a flat GFX_INDEXED_PALETTE_SIZE *
 * GFX_INDEXED_DITHER16_PHASES table, see gfx_indexed.h's own comment on
 * what that table means and gfx_indexed_expand_row_dither16() on how it is
 * read. `palette16` need not be the palette a 256-colour index map was
 * built from; the two are independent finished palettes here. */
void draw_palette_gen_build_dither16(const palette_t* palette256, const palette_t* palette16,
                                     gfx_color_t out_table[PALETTE_MAX_ENTRIES * 16]);

/* GFX_DITHER_NONE's own table: a flat 256-entry LUT of each palette256
 * entry's single nearest palette16 colour, never a blend; the same shape
 * gfx_indexed_expand_row() already reads for the 256-colour path. */
void draw_palette_gen_build_lut_nearest(const palette_t* palette256, const palette_t* palette16,
                                        gfx_color_t out_lut[PALETTE_MAX_ENTRIES]);

/* GFX_DITHER_CELL_CHECKER (`bayer2` false, 2 phases) or
 * GFX_DITHER_CELL_BAYER2's (`bayer2` true, 4) own table;
 * gfx_indexed_expand_row_dither_cell() reads it, one lookup per cell.
 * `out_table` needs PALETTE_MAX_ENTRIES * (bayer2 ? 4 : 2) entries. */
void draw_palette_gen_build_dither_cell(const palette_t* palette256, const palette_t* palette16, bool bayer2,
                                        gfx_color_t* out_table);

/* GFX_DITHER_PIXEL_CHECKER2's own table;
 * gfx_indexed_expand_row_dither_checker2() reads it, the same shape as
 * draw_palette_gen_build_dither16() at a 2-pixel period instead of 4x4. */
void draw_palette_gen_build_dither_checker2(const palette_t* palette256, const palette_t* palette16,
                                            gfx_color_t out_table[PALETTE_MAX_ENTRIES * 2 * 2]);
