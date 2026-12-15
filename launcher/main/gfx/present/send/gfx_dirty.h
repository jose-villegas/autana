/*
 * gfx_dirty: the grid dirty-region tracker behind gfx_present(), as a
 * standalone, ESP-IDF-free module.
 *
 * Header-only functions over one shared instance (gfx_present.c):
 * marking sits on the drawing primitives' hot path (a dithered glyph marks
 * once per set font pixel) and a cross-translation-unit call there costs
 * about 5% of the launcher's frame rate. A host suite drives it directly.
 *
 * Only gfx's own files include this; every other file goes through
 * gfx_present.h's gfx_mark_dirty()/gfx_mark_all_dirty()/gfx_region_dirty(),
 * thin wrappers around the dirty_*() functions here.
 */
#pragma once

#include "math/geometry/recti.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "build/build_variant.h"
#include "collections/bits.h"
#include "gfx/present/gfx_present.h"
#include "math/scalar/mathi.h"

/* The frame is sent in full-width bands. Full width matters: it makes each
 * band a contiguous run inside the framebuffer, so one memcpy moves it into
 * a DMA bounce slot with no packing. 448 / 64 = 7 bands exactly. */
#define STRIP_HEIGHT GFX_DIRTY_STRIP_HEIGHT
#define STRIP_COUNT  (GFX_HEIGHT / STRIP_HEIGHT)

/* The screen as a fixed grid of cells, ROWS tall bands x COLS wide
 * columns. Both dimensions are a fixed partition, not just rows with an
 * adaptive box inside: two separate clusters of activity in the same row
 * but different columns get to skip the gap between them instead of one
 * box being forced to span both. One bit per cell in cell_dirty: set
 * means "this cell changed and must be considered for sending". The
 * panel refreshes from its own GRAM, so anything not sent simply stays
 * on screen. */
#define GRID_COLS    4
#define COL_WIDTH    (GFX_WIDTH / GRID_COLS)
#define CELL_COUNT   (STRIP_COUNT * GRID_COLS)
extern uint32_t cell_dirty;

/* The cells marked whole (mark_band(), dirty_mark_all()), which carry no
 * leaf bits for what they claim. Cleared with the row's boxes once sent;
 * a bit left on a clean cell only ever claims more. */
extern uint32_t cell_banded;

/* Set once dirty_mark_all() has run this frame, cleared alongside
 * cell_dirty by dirty_frame_sent(). Every cell is already claimed at
 * that point, so any further mark_band()/dirty_mark() call this frame
 * can only ever repeat work already done; real for anything that clears
 * then draws many small primitives on top, as microui does. */
extern bool all_dirty;

/* Per cell, the (x0,x1) x (y0,y1) box actually known to be dirty this
 * frame, in absolute panel pixels, not cell-relative. Anything marking a
 * row dirty without knowing which pixels changed (mark_band(), below)
 * has to claim every cell in that row, full width. Only dirty_mark() (
 * callers that DO know a real box) may narrow a cell, and narrowing is
 * always a min/max union, never an overwrite: that is what makes the two
 * ways of marking a cell order-independent within one frame. */
extern int cell_x0[CELL_COUNT];
extern int cell_x1[CELL_COUNT];
extern int cell_y0[CELL_COUNT];
extern int cell_y1[CELL_COUNT];

/* A second, finer level underneath the cell grid above: each cell is
 * also split into a fixed 4x4 grid of LEAF_W x LEAF_H leaves; 23 is
 * prime, so nothing divides evenly, which is why this stops at one
 * extra level. Unlike the cell boxes above, leaf geometry is never
 * stored, only derived; a leaf is already small enough that tracking a
 * tighter box inside one buys nothing. LEAF_COLS is 16, so one row of
 * leaves fits exactly in one uint16_t; no further indexing math is
 * needed. */
#define LEAF_SUB  GFX_DIRTY_LEAF_SUB
#define LEAF_W    (COL_WIDTH / LEAF_SUB)
#define LEAF_H    (STRIP_HEIGHT / LEAF_SUB)
#define LEAF_COLS (GRID_COLS * LEAF_SUB)
extern uint16_t leaf_dirty[STRIP_COUNT * LEAF_SUB];
_Static_assert(STRIP_COUNT* LEAF_SUB == GFX_DIRTY_LEAF_ROWS, "a snapshot holds every leaf row");

/* Whether cell `idx`'s leaf bits hold all its dirt: a cell marked whole
 * (mark_band(), dirty_mark_all()) has none for what it claims. */
static inline bool
cell_leaves_trusted(int idx) {
    return !(cell_banded & (1u << idx));
}

/* Bounds gather_buf, the scratch space gfx_present.c packs one gathered run's box
 * into edge-to-edge before sending it as one esp_lcd_panel_draw_bitmap()
 * call. A run bigger than this is not worth gathering at all, at which
 * point the row is sent whole instead. Also the size budget plan_run()'s
 * leaf-refined splits must respect; see its own comment. */
#define GATHER_MAX_PIXELS (128 * 64)

#define LEAF_REFINE_MAX_RUNS                                                                                           \
    2 /* mirrors the two-far-corners case: a
                                    tunable needing real device measurement,
                                    same status GATHER_MAX_PIXELS had. */

/* Sets exactly the leaf bits an already-narrowed box spans, in every leaf
 * row it touches. No descent, no recursion: one loop bounded by how
 * many leaf rows the box's own height covers. Only ever called from
 * dirty_mark(), never from mark_band(); this is the "optional" half of
 * the tracking: a caller that only knows a whole band never pays for
 * this. See dirty_mark()'s own comment for the correctness invariant
 * this depends on. */
static inline void
mark_leaves(int x0, int y0, int x1, int y1) {
    const int col_first = x0 / LEAF_W;
    const int col_last = (x1 - 1) / LEAF_W;
    const int row_first = y0 / LEAF_H;
    const int row_last = (y1 - 1) / LEAF_H;
    const uint16_t bits = (uint16_t)bits32_run((unsigned)col_first, (unsigned)(col_last - col_first + 1));

    for (int row = row_first; row <= row_last; row++) {
        leaf_dirty[row] |= bits;
    }
}

/* Worst case for one strip row: every leaf column dirty in every leaf row of
 * the row, LEAF_COLS * LEAF_SUB. Callers size their output array from this,
 * not a hand-counted number. */
#define LEAF_RECTS_PER_ROW_MAX (LEAF_COLS * LEAF_SUB)

/* Enumerates strip `row`'s dirty leaves in `leaves` (leaf_dirty or a copy of
 * it) intersecting clip, one rect per leaf. Runs would hide the subdivision
 * the overlay shows. A row marked only by mark_band() has no leaf info and
 * yields no rectangles. */
static inline int
dirty_leaf_rects(const uint16_t* leaves, int row, recti_t clip, recti_t* out, int max_out) {
    int n = 0;

    for (int sub = 0; sub < LEAF_SUB; sub++) {
        const int leaf_row = row * LEAF_SUB + sub;
        const int ly0 = leaf_row * LEAF_H;
        const int ly1 = ly0 + LEAF_H;
        if (ly1 <= clip.y || ly0 >= recti_bottom(clip)) {
            continue;
        }

        const uint16_t bits = leaves[leaf_row];
        for (int col = 0; col < LEAF_COLS; col++) {
            if (!(bits & (1u << col))) {
                continue;
            }
            const int lx0 = col * LEAF_W;
            const int lx1 = lx0 + LEAF_W;
            if (lx1 <= clip.x || lx0 >= recti_right(clip)) {
                continue;
            }
            if (n == max_out) {
                return n;
            }
            out[n++] = recti_intersect((recti_t){lx0, ly0, LEAF_W, LEAF_H}, clip);
        }
    }
    return n;
}

/* Cell `idx`'s full [x0,x1)x[y0,y1) extent from its own (row, col): the
 * inner step mark_band() and dirty_mark_all() share when marking a whole
 * band or the whole grid, as opposed to dirty_mark()'s narrower per-call
 * extent below. */
static inline void
set_cell_full_extent(int idx, int row, int col) {
    cell_x0[idx] = col * COL_WIDTH;
    cell_x1[idx] = (col + 1) * COL_WIDTH;
    cell_y0[idx] = row * STRIP_HEIGHT;
    cell_y1[idx] = (row + 1) * STRIP_HEIGHT;
}

/* Marks every cell spanned by an ALREADY-CLIPPED row range, full width
 * and full strip height: mark_band() gets no x information at all, so
 * every column in the affected rows has to be assumed dirty across its
 * own full width. Unguarded on purpose beyond the all_dirty/empty-range
 * checks; see the file header comment for why this has to stay
 * inlinable. STRIP_HEIGHT is a power of two, so the divisions become
 * shifts. */
static inline void
mark_band(int y0, int y1) {
    if (all_dirty || y0 >= y1) {
        return;
    }
    const int first = y0 / STRIP_HEIGHT;
    const int last = (y1 - 1) / STRIP_HEIGHT;

    for (int row = first; row <= last; row++) {
        for (int col = 0; col < GRID_COLS; col++) {
            const int idx = row * GRID_COLS + col;
            cell_dirty |= (1u << idx);
            cell_banded |= (1u << idx);
            set_cell_full_extent(idx, row, col);
        }
    }
}

/* gfx_mark_all_dirty()'s implementation: named distinctly here only
 * because gfx_present.c must itself export the public gfx_mark_all_dirty symbol as
 * a thin wrapper around this. */
static inline void
dirty_mark_all(void) {
    if (all_dirty) {
        return;
    }
    all_dirty = true;
    cell_dirty = bits32_run(0, CELL_COUNT);
    cell_banded = cell_dirty;
    for (int row = 0; row < STRIP_COUNT; row++) {
        for (int col = 0; col < GRID_COLS; col++) {
            set_cell_full_extent(row * GRID_COLS + col, row, col);
        }
    }
}

/* Unions the part of (x0,x1) that falls within cell idx's own column: the
 * call's x-range may span several columns, or only part of one, so what
 * belongs to this cell is the intersection with its column, not the call's
 * range as a whole. */
static inline void
union_cell_x(int idx, int x0, int x1, int col) {
    const int col_x0 = col * COL_WIDTH;
    const int col_x1 = col_x0 + COL_WIDTH;
    const int part_x0 = (x0 > col_x0) ? x0 : col_x0;
    const int part_x1 = (x1 < col_x1) ? x1 : col_x1;
    if (part_x0 < cell_x0[idx]) {
        cell_x0[idx] = part_x0;
    }
    if (part_x1 > cell_x1[idx]) {
        cell_x1[idx] = part_x1;
    }
}

/* Same as union_cell_x(), for the part of (y0,y1) within cell idx's row. */
static inline void
union_cell_y(int idx, int y0, int y1, int row) {
    const int row_y0 = row * STRIP_HEIGHT;
    const int row_y1 = row_y0 + STRIP_HEIGHT;
    const int part_y0 = (y0 > row_y0) ? y0 : row_y0;
    const int part_y1 = (y1 < row_y1) ? y1 : row_y1;
    if (part_y0 < cell_y0[idx]) {
        cell_y0[idx] = part_y0;
    }
    if (part_y1 > cell_y1[idx]) {
        cell_y1[idx] = part_y1;
    }
}

/* gfx_mark_dirty()'s implementation. Unlike mark_band(), this knows a
 * real box, so gfx_present() may send only what changed. The only place
 * that ever sets leaf_dirty (see mark_leaves()): every pixel it marks sets
 * its leaf, so a cell never marked whole (cell_leaves_trusted()) has leaf
 * bits holding all its dirt. */
static inline void
dirty_mark(int x, int y, int w, int h) {
    if (all_dirty) {
        return;
    }

    int x0 = x;
    int x1 = x + w;
    int y0 = y;
    int y1 = y + h;

    if (x0 < 0) {
        x0 = 0;
    }
    if (x1 > GFX_WIDTH) {
        x1 = GFX_WIDTH;
    }
    if (y0 < 0) {
        y0 = 0;
    }
    if (y1 > GFX_HEIGHT) {
        y1 = GFX_HEIGHT;
    }
    if (x0 >= x1 || y0 >= y1) {
        return;
    }

    const int row_first = y0 / STRIP_HEIGHT;
    const int row_last = (y1 - 1) / STRIP_HEIGHT;
    const int col_first = x0 / COL_WIDTH;
    const int col_last = (x1 - 1) / COL_WIDTH;

    for (int row = row_first; row <= row_last; row++) {
        for (int col = col_first; col <= col_last; col++) {
            const int idx = row * GRID_COLS + col;
            cell_dirty |= (1u << idx);
            union_cell_x(idx, x0, x1, col);
            union_cell_y(idx, y0, y1, row);
        }
    }

    mark_leaves(x0, y0, x1, y1);
}

/* Reports any tracked dirt overlapping the clipped box. A cell marked
 * whole has no leaf bits to query. */
static inline bool
dirty_region_dirty(int x, int y, int w, int h) {
    int x0 = x;
    int x1 = x + w;
    int y0 = y;
    int y1 = y + h;

    if (x0 < 0) {
        x0 = 0;
    }
    if (x1 > GFX_WIDTH) {
        x1 = GFX_WIDTH;
    }
    if (y0 < 0) {
        y0 = 0;
    }
    if (y1 > GFX_HEIGHT) {
        y1 = GFX_HEIGHT;
    }
    if (x0 >= x1 || y0 >= y1) {
        return false;
    }

    const int row_first = y0 / STRIP_HEIGHT;
    const int row_last = (y1 - 1) / STRIP_HEIGHT;
    const int col_first = x0 / COL_WIDTH;
    const int col_last = (x1 - 1) / COL_WIDTH;

    for (int row = row_first; row <= row_last; row++) {
        for (int col = col_first; col <= col_last; col++) {
            const int idx = row * GRID_COLS + col;
            if (!(cell_dirty & (1u << idx))) {
                continue;
            }
            if (cell_x1[idx] <= x0 || cell_x0[idx] >= x1 || cell_y1[idx] <= y0 || cell_y0[idx] >= y1) {
                continue;
            }
            if (!cell_leaves_trusted(idx)) {
                return true;
            }

            const int lx0 = ((x0 > col * COL_WIDTH) ? x0 : col * COL_WIDTH) / LEAF_W;
            const int lx1 = (((x1 < (col + 1) * COL_WIDTH) ? x1 : (col + 1) * COL_WIDTH) - 1) / LEAF_W;
            const uint16_t mask = (uint16_t)bits32_run((unsigned)lx0, (unsigned)(lx1 - lx0 + 1));
            const int ly0 = ((y0 > row * STRIP_HEIGHT) ? y0 : row * STRIP_HEIGHT) / LEAF_H;
            const int ly1 = (((y1 < (row + 1) * STRIP_HEIGHT) ? y1 : (row + 1) * STRIP_HEIGHT) - 1) / LEAF_H;
            for (int leaf_row = ly0; leaf_row <= ly1; leaf_row++) {
                if (leaf_dirty[leaf_row] & mask) {
                    return true;
                }
            }
        }
    }
    return false;
}

/* Leaf row `leaf_row`'s dirty leaves, one bit a leaf column. A cell marked
 * whole counts every leaf; a clean cell counts none. */
static inline uint16_t
dirty_leaf_row(int leaf_row) {
    const int row = leaf_row / LEAF_SUB;
    const uint16_t cell_leaves = (uint16_t)((1u << LEAF_SUB) - 1u);
    uint16_t bits = leaf_dirty[leaf_row];
    for (int col = 0; col < GRID_COLS; col++) {
        const int idx = (row * GRID_COLS) + col;
        const uint16_t leaves = (uint16_t)(cell_leaves << (col * LEAF_SUB));
        if (!(cell_dirty & (1u << idx))) {
            bits &= (uint16_t)~leaves;
        } else if (!cell_leaves_trusted(idx)) {
            bits |= leaves;
        }
    }
    return bits;
}

static inline void
dirty_leaves(gfx_dirty_leaves_t* out) {
    for (int leaf_row = 0; leaf_row < GFX_DIRTY_LEAF_ROWS; leaf_row++) {
        out->rows[leaf_row] = dirty_leaf_row(leaf_row);
    }
}

/* The leaf columns `area`, already on the screen, touches. */
static inline uint16_t
leaf_columns_of(recti_t area) {
    const int first = area.x / LEAF_W;
    const int last = (recti_right(area) - 1) / LEAF_W;
    return (uint16_t)bits32_run((unsigned)first, (unsigned)(last - first + 1));
}

static inline void
dirty_leaves_add(gfx_dirty_leaves_t* to, const gfx_dirty_leaves_t* from, recti_t area) {
    area = recti_intersect(area, GFX_SCREEN_RECT);
    if (recti_is_empty(area)) {
        return;
    }
    const uint16_t columns = leaf_columns_of(area);
    for (int leaf_row = area.y / LEAF_H; leaf_row <= (recti_bottom(area) - 1) / LEAF_H; leaf_row++) {
        to->rows[leaf_row] |= from->rows[leaf_row] & columns;
    }
}

/* The first run of leaves in the top-most leaf row holding any inside
 * `area`, grown down while the rows below hold the whole run. */
static inline bool
dirty_leaves_take(gfx_dirty_leaves_t* left, recti_t area, recti_t* out) {
    area = recti_intersect(area, GFX_SCREEN_RECT);
    if (recti_is_empty(area)) {
        return false;
    }
    const uint16_t columns = leaf_columns_of(area);
    const int last = (recti_bottom(area) - 1) / LEAF_H;
    for (int top = area.y / LEAF_H; top <= last; top++) {
        const uint32_t bits = left->rows[top] & columns;
        if (bits == 0) {
            continue;
        }
        const int first = __builtin_ctz(bits);
        const int count = __builtin_ctz(~(bits >> first));
        const uint16_t run = (uint16_t)bits32_run((unsigned)first, (unsigned)count);
        int bottom = top;
        while (bottom < last && (left->rows[bottom + 1] & run) == run) {
            bottom++;
        }
        for (int leaf_row = top; leaf_row <= bottom; leaf_row++) {
            left->rows[leaf_row] &= (uint16_t)~run;
        }
        *out = recti_intersect(
            recti_from_edges(first * LEAF_W, top * LEAF_H, (first + count) * LEAF_W, (bottom + 1) * LEAF_H), area);
        return true;
    }
    return false;
}

/* True if any cell in `row` is dirty, what gfx_present() checks before
 * bothering to send anything for it at all. */
static inline bool
dirty_row_is_dirty(int row) {
    return (cell_dirty >> (row * GRID_COLS)) & ((1u << GRID_COLS) - 1u);
}

/* Band mode's own "does this row range need touching" query: true if any
 * cell overlapping [y0, y1) is dirty, with out_x0 and out_x1 the union of
 * those cells' own (already-narrowed, see dirty_mark()) x-extents, rounded
 * to even panel-window edges. Unlike dirty_row_is_dirty(), the caller's
 * range need not align to a whole strip: a band ring's own band height
 * (gfx_present.h) is a divisor of STRIP_HEIGHT but is not necessarily equal to it. */
static inline bool
dirty_band_extent(int y0, int y1, int* out_x0, int* out_x1) {
    const int row_first = y0 / STRIP_HEIGHT;
    const int row_last = (y1 - 1) / STRIP_HEIGHT;
    int x0 = GFX_WIDTH;
    int x1 = 0;
    bool any = false;

    for (int row = row_first; row <= row_last; row++) {
        for (int col = 0; col < GRID_COLS; col++) {
            const int idx = row * GRID_COLS + col;
            if (!(cell_dirty & (1u << idx))) {
                continue;
            }
            if (cell_y1[idx] <= y0 || cell_y0[idx] >= y1) {
                continue; /* this cell's own narrowed range misses the band */
            }
            any = true;
            if (cell_x0[idx] < x0) {
                x0 = cell_x0[idx];
            }
            if (cell_x1[idx] > x1) {
                x1 = cell_x1[idx];
            }
        }
    }

    if (!any) {
        return false;
    }

    x0 = mathi_even_floor(x0);
    x1 = mathi_even_ceil(x1);
    *out_x0 = x0 < 0 ? 0 : x0;
    *out_x1 = x1 > GFX_WIDTH ? GFX_WIDTH : x1;
    return true;
}

/* Collects the contiguous set bits of `mask` (bits 0..width-1) into
 * [start,end) ranges, shared by the cell-level and leaf-level run
 * finders below, same shape, different width and mask. Returns how many
 * runs were found, or -1 if there would have been more than `max_runs`;
 * the caller can then tell "fits" from "too fragmented to be worth it"
 * without a second pass. */
static inline int
collect_runs_from_mask(uint32_t mask, int width, int* start, int* end, int max_runs) {
    int n = 0;
    int bit = 0;

    while (bit < width) {
        if (!(mask & (1u << bit))) {
            bit++;
            continue;
        }
        if (n == max_runs) {
            return -1;
        }
        start[n] = bit;
        while (bit < width && (mask & (1u << bit))) {
            bit++;
        }
        end[n] = bit;
        n++;
    }
    return n;
}

/* Collects row's dirty columns into contiguous runs so adjacent cells
 * merge into one transaction instead of paying per-cell overhead, while
 * a genuine gap of clean columns keeps two dirty regions separate rather
 * than gathering a box spanning the untouched middle. GRID_COLS columns
 * bound this at GRID_COLS/2 runs at most: a run needs at least one gap
 * column to separate it from the next, so the -1 "too fragmented" case
 * from collect_runs_from_mask can never trigger here. */
static inline int
collect_dirty_runs(int row, int* run_start, int* run_end) {
    const uint32_t bits = (cell_dirty >> (row * GRID_COLS)) & ((1u << GRID_COLS) - 1u);
    const int n = collect_runs_from_mask(bits, GRID_COLS, run_start, run_end, GRID_COLS);
    return (n < 0) ? 0 : n;
}

/* True only if every cell in [col_first,col_last) of `row` has leaf bits
 * holding all its dirt. Deliberately conservative: one coarse cell
 * in the run disables refinement for the whole run; a run mixing coarse
 * and tight cells is rare, and getting this simple and always-correct
 * matters more than squeezing out that case. */
static inline bool
run_is_leaf_eligible(int row, int col_first, int col_last) {
    for (int col = col_first; col < col_last; col++) {
        if (!cell_leaves_trusted(row * GRID_COLS + col)) {
            return false;
        }
    }
    return true;
}

/* ORs the run's leaf-rows together, masked to the leaf-columns this run's
 * cells actually span; collapses the vertical dimension on purpose. v1
 * only refines x; the run's own tight cell_y0/cell_y1 union is already
 * exact for a caller whose real rows are only a couple pixels tall, which
 * is the case this exists for. */
static inline uint16_t
leaf_mask_for_run(int row, int col_first, int col_last) {
    const int lc0 = col_first * LEAF_SUB;
    const int lc1 = col_last * LEAF_SUB;
    const uint16_t span = (uint16_t)bits32_run((unsigned)lc0, (unsigned)(lc1 - lc0));
    uint16_t mask = 0;

    for (int sub = 0; sub < LEAF_SUB; sub++) {
        mask |= leaf_dirty[row * LEAF_SUB + sub];
    }
    return mask & span;
}

/* Tries to split [col_first,col_last) of `row` into up to
 * LEAF_REFINE_MAX_RUNS tighter x-ranges via the leaf layer. Returns 0:
 * "use the coarse box, there is nothing safe or worthwhile to split on",
 * whenever the run is not leaf-eligible, has no real internal gap, or is
 * too fragmented for the cap. */
static inline int
refine_run(int row, int col_first, int col_last, int* sx0, int* sx1) {
    if (!run_is_leaf_eligible(row, col_first, col_last)) {
        return 0;
    }

    const uint16_t mask = leaf_mask_for_run(row, col_first, col_last);
    int lstart[LEAF_REFINE_MAX_RUNS], lend[LEAF_REFINE_MAX_RUNS];
    const int n = collect_runs_from_mask(mask, LEAF_COLS, lstart, lend, LEAF_REFINE_MAX_RUNS);
    if (n <= 1) {
        return 0;
    }

    for (int i = 0; i < n; i++) {
        sx0[i] = lstart[i] * LEAF_W;
        sx1[i] = lend[i] * LEAF_W;
    }
    return n;
}

/* Wraps refine_run() with the same size budget send_one_row() already
 * enforces for a coarse box. Required, not a nicety: a run with a small
 * gap can still split into pieces each individually bigger than
 * gather_buf's fixed GATHER_MAX_PIXELS allocation: skipping this check
 * risks a buffer overflow into DMA-mapped memory, not a graceful
 * degradation. Falls back to the coarse box (0) if any split fails it. */
static inline int
plan_run(int row, int col_first, int col_last, int y0, int y1, int* sx0, int* sx1) {
    const int n = refine_run(row, col_first, col_last, sx0, sx1);

    for (int i = 0; i < n; i++) {
        const size_t area = (size_t)(sx1[i] - sx0[i]) * (size_t)(y1 - y0);
        if (area > GATHER_MAX_PIXELS) {
            return 0;
        }
    }
    return n;
}

/* The union box across columns [start,end) of row. Only widens, never
 * tests: a clean cell's box is empty (dirty_row_sent() inverts it), so a
 * range spanning clean cells still yields the dirty cells' union. */
static inline void
run_box(int row, int start, int end, int* x0, int* x1, int* y0, int* y1) {
    *x0 = GFX_WIDTH;
    *x1 = 0;
    *y0 = row * STRIP_HEIGHT + STRIP_HEIGHT;
    *y1 = row * STRIP_HEIGHT;

    for (int col = start; col < end; col++) {
        const int idx = row * GRID_COLS + col;
        if (cell_x0[idx] < *x0) {
            *x0 = cell_x0[idx];
        }
        if (cell_x1[idx] > *x1) {
            *x1 = cell_x1[idx];
        }
        if (cell_y0[idx] < *y0) {
            *y0 = cell_y0[idx];
        }
        if (cell_y1[idx] > *y1) {
            *y1 = cell_y1[idx];
        }
    }
}

/* One send of a strip row: a box packed and sent as one window, or, with
 * `rows`, full-width rows sent straight from the frame (just the box's rows
 * when it is full width and shorter than the strip, else the whole strip). */
typedef struct {
    recti_t box;
    int run_start, run_end; /* the cell columns it covers */
    bool refined;           /* split from its run by the leaves */
    bool rows;
} dirty_send_t;

#define DIRTY_SENDS_PER_ROW_MAX (GRID_COLS * LEAF_REFINE_MAX_RUNS)

/* Strip `row`'s sends: its dirty cells merged into runs, each run's union
 * box split by the leaves where that pays (plan_run()). `full_width` (the
 * fast panel clock) and a run past GATHER_MAX_PIXELS send full-width rows
 * instead, as one send for the row. Returns how many. */
static inline int
dirty_row_sends(int row, bool full_width, dirty_send_t* out) {
    int x0;
    int x1;
    int y0;
    int y1;
    if (full_width) {
        run_box(row, 0, GRID_COLS, &x0, &x1, &y0, &y1);
        out[0] = (dirty_send_t){recti_from_edges(0, y0, GFX_WIDTH, y1), 0, GRID_COLS, false, true};
        return 1;
    }
    int run_start[GRID_COLS];
    int run_end[GRID_COLS];
    const int runs = collect_dirty_runs(row, run_start, run_end);
    int n = 0;
    for (int r = 0; r < runs; r++) {
        run_box(row, run_start[r], run_end[r], &x0, &x1, &y0, &y1);
        int split_x0[LEAF_REFINE_MAX_RUNS];
        int split_x1[LEAF_REFINE_MAX_RUNS];
        const int splits = plan_run(row, run_start[r], run_end[r], y0, y1, split_x0, split_x1);
        if (splits == 0 && (size_t)(x1 - x0) * (size_t)(y1 - y0) > GATHER_MAX_PIXELS) {
            /* Full width: the row's only run, its own rows; else the whole strip. */
            const bool own_rows = x0 == 0 && x1 == GFX_WIDTH;
            const recti_t box = own_rows ? recti_from_edges(0, y0, GFX_WIDTH, y1)
                                         : (recti_t){0, row * STRIP_HEIGHT, GFX_WIDTH, STRIP_HEIGHT};
            out[0] = (dirty_send_t){box, run_start[r], run_end[r], false, true};
            return 1;
        }
        if (splits == 0) {
            out[n++] = (dirty_send_t){recti_from_edges(x0, y0, x1, y1), run_start[r], run_end[r], false, false};
        }
        for (int i = 0; i < splits; i++) {
            out[n++] = (dirty_send_t){recti_from_edges(split_x0[i], y0, split_x1[i], y1), run_start[r], run_end[r],
                                      true, false};
        }
    }
    return n;
}

/* Resets one row's cell boxes and leaves to "nothing yet", once
 * gfx_present() has sent it; next frame's marking calls union against
 * this, so each cell has to start from empty rather than keep growing
 * forever. The leaf reset matters just as much: a stale leaf bit from a
 * past frame would make a cell that is genuinely fully dirty this frame
 * look like it has a gap that is not real, silently dropping pixels that
 * do need sending. */
static inline void
dirty_row_sent(int row) {
    for (int col = 0; col < GRID_COLS; col++) {
        const int idx = row * GRID_COLS + col;
        cell_x0[idx] = (col + 1) * COL_WIDTH;
        cell_x1[idx] = col * COL_WIDTH;
        cell_y0[idx] = row * STRIP_HEIGHT + STRIP_HEIGHT;
        cell_y1[idx] = row * STRIP_HEIGHT;
        cell_banded &= ~(1u << idx);
    }
    for (int sub = 0; sub < LEAF_SUB; sub++) {
        leaf_dirty[row * LEAF_SUB + sub] = 0;
    }
}

/* Resets whole-frame state once gfx_present() has finished sending
 * everything it found dirty. */
static inline void
dirty_frame_sent(void) {
    cell_dirty = 0;
    all_dirty = false;
}

/* What a present that sends every row leaves behind. */
static inline void
dirty_all_rows_sent(void) {
    for (int row = 0; row < STRIP_COUNT; row++) {
        dirty_row_sent(row);
    }
    dirty_frame_sent();
}
