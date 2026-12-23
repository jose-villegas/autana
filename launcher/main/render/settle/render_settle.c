#include "render/settle/render_settle.h"

#include <string.h>

#include "core/checkpoint.h"
#include "core/memory.h"
#include "math/scalar/mathi.h"
#include "math/signal/smooth.h"

/* The perspective divide every pixel while refining. */
#define RENDER_SETTLE_DIVIDE_PX 1

void
render_settle_forget(render_settle_t* s) {
    s->blank = true;
}

void
render_settle_release(render_settle_t* s) {
    memory_free(s->live_at);
    s->live_at = NULL;
    s->refined = NULL;
    s->columns = 0;
    s->rows = 0;
    s->capacity = 0;
}

/* An allocation for `tiles` tiles, their state lost when it grows. */
static bool
reserve(render_settle_t* s, int tiles) {
    if (tiles <= s->capacity) {
        return true;
    }
    render_settle_release(s);
    uint8_t* block = memory_alloc((size_t)tiles * (sizeof(*s->live_at) + sizeof(*s->refined)), MEMORY_PSRAM);
    if (block == NULL) {
        return false;
    }
    s->live_at = (uint16_t*)block;
    s->refined = (bool*)(block + ((size_t)tiles * sizeof(*s->live_at)));
    s->capacity = tiles;
    return true;
}

/* Holds a grid of `columns` x `rows` tiles, blank when the grid changes. */
static bool
fit_grid(render_settle_t* s, int columns, int rows) {
    if (columns == s->columns && rows == s->rows) {
        return s->live_at != NULL;
    }
    if (!reserve(s, columns * rows)) {
        return false;
    }
    s->columns = columns;
    s->rows = rows;
    s->blank = true;
    return true;
}

/* Marks the tiles of `tiles` (tile columns and rows) live this frame. */
static void
touch(render_settle_t* s, recti_t tiles) {
    for (int y = tiles.y; y < recti_bottom(tiles); y++) {
        for (int x = tiles.x; x < recti_right(tiles); x++) {
            s->live_at[(y * s->columns) + x] = s->frame;
            s->refined[(y * s->columns) + x] = false;
        }
    }
}

bool
render_settle_age(render_settle_t* s, int width, int height, const recti_t* live, int count) {
    if (width <= 0 || height <= 0
        || !fit_grid(s, mathi_ceil_div(width, RASTER_TILE), mathi_ceil_div(height, RASTER_TILE))) {
        return false;
    }
    if (s->blank) { /* as if live the frame before: this one is their first quiet frame */
        s->blank = false;
        touch(s, (recti_t){0, 0, s->columns, s->rows});
    }
    s->frame++;
    for (int k = 0; k < count; k++) {
        touch(s, raster_tiles_touched(live[k], width, height));
    }
    return true;
}

int
render_settle_quiet(const render_settle_t* s, int tile) {
    return mathi_min((uint16_t)(s->frame - s->live_at[tile]), RENDER_SETTLE_HOLD_MAX);
}

static bool
due(const render_settle_t* s, int tile, int hold) {
    return !s->refined[tile] && render_settle_quiet(s, tile) >= hold;
}

/* A refined tile may be drawn again to join due ones in one rect. */
static bool
open(const render_settle_t* s, int tile, int hold) {
    return s->refined[tile] || due(s, tile, hold);
}

/* Tile row `y` across columns [x0, x1): -1 when a tile there is live, 1 when
 * every tile is open and one is due, 0 when every tile is refined. */
static int
row_state(const render_settle_t* s, int y, int x0, int x1, int hold) {
    int state = 0;
    for (int x = x0; x < x1; x++) {
        const int tile = (y * s->columns) + x;
        if (!open(s, tile, hold)) {
            return -1;
        }
        state |= due(s, tile, hold);
    }
    return state;
}

/* The first due tile, rows middle out and each row left to right; -1 when none. */
static int
first_due(const render_settle_t* s, int hold) {
    for (int i = 0; i < s->rows; i++) {
        const int y = (s->rows / 2) + (i % 2 == 0 ? i / 2 : -(i + 1) / 2);
        for (int x = 0; x < s->columns; x++) {
            if (due(s, (y * s->columns) + x, hold)) {
                return (y * s->columns) + x;
            }
        }
    }
    return -1;
}

/* The next row past `edge` going `direction` that holds a due tile across
 * [x0, x1), crossing refined rows; -1 when a live tile or the grid's edge
 * comes first. */
static int
next_due_row(const render_settle_t* s, int edge, int direction, int x0, int x1, int hold) {
    for (int y = edge; y >= 0 && y < s->rows; y += direction) {
        const int state = row_state(s, y, x0, x1, hold);
        if (state != 0) {
            return state > 0 ? y : -1;
        }
    }
    return -1;
}

/* The columns of row `y` around `seed` to refine: its open run, trimmed to
 * due tiles at each end. */
static void
row_span(const render_settle_t* s, int y, int seed, int hold, int* x0, int* x1) {
    const int row = y * s->columns;
    *x0 = seed;
    *x1 = seed + 1;
    while (*x0 > 0 && open(s, row + *x0 - 1, hold)) {
        (*x0)--;
    }
    while (*x1 < s->columns && open(s, row + *x1, hold)) {
        (*x1)++;
    }
    while (!due(s, row + *x0, hold)) {
        (*x0)++;
    }
    while (!due(s, row + *x1 - 1, hold)) {
        (*x1)--;
    }
}

/* Whether rows y0..y1 across `columns` fit: the least height, or the budget. */
static bool
fits(int y0, int y1, int columns, int least_rows, int64_t budget_tiles) {
    return y1 - y0 <= least_rows || (int64_t)(y1 - y0) * columns <= budget_tiles;
}

recti_t
render_settle_next(const render_settle_t* s, int width, int height, render_settle_settings_t settings) {
    if (settings.frame_us <= 0 || s->live_at == NULL || s->blank || s->columns != mathi_ceil_div(width, RASTER_TILE)
        || s->rows != mathi_ceil_div(height, RASTER_TILE)) {
        return recti_empty();
    }
    const int hold = settings.hold_frames;
    const int seed = first_due(s, hold);
    if (seed < 0) {
        return recti_empty();
    }
    int x0;
    int x1;
    row_span(s, seed / s->columns, seed % s->columns, hold, &x0, &x1);
    /* With no cost measured a rect samples it at the least height. */
    const int least_rows = mathi_ceil_div(s->rows, RENDER_SETTLE_RUNS);
    const int64_t budget_tiles =
        s->tile_us == 0 ? 0 : ((int64_t)settings.frame_us << RENDER_SETTLE_COST_FRAC_BITS) / s->tile_us;
    int y0 = seed / s->columns;
    int y1 = y0 + 1;
    for (bool grew = true; grew;) {
        const int above = next_due_row(s, y0 - 1, -1, x0, x1, hold);
        const int below = next_due_row(s, y1, 1, x0, x1, hold);
        const bool up = above >= 0 && fits(above, y1, x1 - x0, least_rows, budget_tiles);
        y0 = up ? above : y0;
        const bool down = below >= 0 && fits(y0, below + 1, x1 - x0, least_rows, budget_tiles);
        y1 = down ? below + 1 : y1;
        grew = up || down;
    }
    return recti_intersect(recti_from_edges(x0 * RASTER_TILE, y0 * RASTER_TILE, x1 * RASTER_TILE, y1 * RASTER_TILE),
                           (recti_t){0, 0, width, height});
}

void
render_settle_done(render_settle_t* s, int width, int height, recti_t rect, int32_t cost_us) {
    const recti_t tiles = raster_tiles_touched(rect, width, height);
    if (recti_is_empty(tiles) || s->live_at == NULL) {
        return;
    }
    const recti_t picture = {0, 0, width, height};
    for (int y = tiles.y; y < recti_bottom(tiles); y++) {
        for (int x = tiles.x; x < recti_right(tiles); x++) {
            const recti_t tile =
                recti_intersect((recti_t){x * RASTER_TILE, y * RASTER_TILE, RASTER_TILE, RASTER_TILE}, picture);
            s->refined[(y * s->columns) + x] |= recti_area(recti_intersect(rect, tile)) == recti_area(tile);
        }
    }
    const int64_t one_us = INT64_C(1) << RENDER_SETTLE_COST_FRAC_BITS;
    const int64_t measured = (int64_t)mathi_max(cost_us, 0) * one_us / recti_area(tiles);
    const int64_t sample = measured < one_us ? one_us : measured;
    const int64_t learned = s->tile_us == 0 ? sample : smooth_step_i64(s->tile_us, sample, SMOOTH_RTT_DIVISOR);
    s->tile_us = learned > INT32_MAX ? INT32_MAX : (int32_t)learned;
}

int
render_settle_refined(const render_settle_t* s) {
    if (s->blank) {
        return 0;
    }
    int refined = 0;
    for (int i = 0; i < s->columns * s->rows; i++) {
        refined += s->refined[i];
    }
    return refined;
}

#define SETTLE_QUALITY_FIELDS(X)                                                                                       \
    X(texture.divide_px, RENDER_SETTLE_DIVIDE_PX)                                                                      \
    X(texture.affine_bend, 0.0F)                                                                                       \
    X(texture.far_level, 0)                                                                                            \
    X(small_fill.ceiling, SMALL_FILL_CEILING_OFF)                                                                      \
    X(lod.tolerance_px, 0.0F)                                                                                          \
    X(lod.triangle_budget, 0)                                                                                          \
    X(lod.blend, RENDER_LOD_BLEND_SWITCH)

#define SETTLE_SET_FIELD(field, value) quality.field = (value);

render_settings_t
render_settle_quality(const render_settings_t* live) {
    render_settings_t quality = *live;
    SETTLE_QUALITY_FIELDS(SETTLE_SET_FIELD)
    return quality;
}

#define SETTLE_DIFFERS(field, value) || live->field != quality.field

bool
render_settle_refines(const render_settings_t* live) {
    const render_settings_t quality = render_settle_quality(live);
    return false SETTLE_QUALITY_FIELDS(SETTLE_DIFFERS);
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void
render_settle_checkpoint_capture(checkpoint_t* saved, const render_settle_t* s) {
    const size_t tiles = (size_t)s->columns * (size_t)s->rows;
    checkpoint_capture(saved, s->live_at, tiles * sizeof(*s->live_at));
    checkpoint_capture(saved, s->refined, tiles * sizeof(*s->refined));
}

bool
render_settle_checkpoint_prepare(checkpoint_t* saved, render_settle_t* restored, render_settle_t* s) {
    /* The blocks tell whether tiles were captured: an earlier restore left its own allocation in `restored`. */
    checkpoint_block_t* live_at = checkpoint_find(saved, restored->live_at);
    checkpoint_block_t* refined = checkpoint_find(saved, restored->refined);
    if (live_at == NULL || refined == NULL) {
        restored->columns = s->columns;
        restored->rows = s->rows;
        restored->blank = restored->blank || s->live_at != NULL;
    } else {
        if (!reserve(s, restored->columns * restored->rows)) {
            return false;
        }
        live_at->destination = s->live_at;
        refined->destination = s->refined;
    }
    restored->live_at = s->live_at;
    restored->refined = s->refined;
    restored->capacity = s->capacity;
    return true;
}
#endif
