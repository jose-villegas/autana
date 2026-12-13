#include "render/settle/render_settle.h"

#include <string.h>

#include "core/memory.h"
#include "math/scalar/mathi.h"
#include "math/signal/smooth.h"

/* The perspective divide every pixel while refining. */
#define RENDER_SETTLE_DIVIDE_PX 1

void
render_settle_forget(render_settle_t* s) {
    const int tiles = s->columns * s->rows;
    if (tiles > 0) {
        memset(s->quiet, 0, (size_t)tiles);
        memset(s->refined, 0, (size_t)tiles * sizeof(*s->refined));
    }
}

void
render_settle_release(render_settle_t* s) {
    memory_free(s->quiet);
    s->quiet = NULL;
    s->refined = NULL;
    s->columns = 0;
    s->rows = 0;
    s->capacity = 0;
}

/* Holds a grid of `columns` x `rows` tiles, forgetting every tile when the grid changes. */
static bool
fit_grid(render_settle_t* s, int columns, int rows) {
    if (columns == s->columns && rows == s->rows) {
        return s->quiet != NULL;
    }
    const int tiles = columns * rows;
    if (tiles > s->capacity) {
        render_settle_release(s);
        uint8_t* block = memory_alloc((size_t)tiles * (sizeof(*s->quiet) + sizeof(*s->refined)), MEMORY_PSRAM);
        if (block == NULL) {
            return false;
        }
        s->quiet = block;
        s->refined = (bool*)(block + tiles);
        s->capacity = tiles;
    }
    s->columns = columns;
    s->rows = rows;
    render_settle_forget(s);
    return true;
}

bool
render_settle_age(render_settle_t* s, int width, int height, const recti_t* live, int count) {
    if (width <= 0 || height <= 0
        || !fit_grid(s, mathi_ceil_div(width, RASTER_TILE), mathi_ceil_div(height, RASTER_TILE))) {
        return false;
    }
    const int tiles = s->columns * s->rows;
    for (int i = 0; i < tiles; i++) {
        s->quiet[i] += s->quiet[i] < RENDER_SETTLE_HOLD_MAX;
    }
    for (int k = 0; k < count; k++) {
        const recti_t rect = recti_intersect(live[k], (recti_t){0, 0, width, height});
        if (recti_is_empty(rect)) {
            continue;
        }
        const int x_end = mathi_ceil_div(recti_right(rect), RASTER_TILE);
        const int y_end = mathi_ceil_div(recti_bottom(rect), RASTER_TILE);
        for (int y = rect.y / RASTER_TILE; y < y_end; y++) {
            for (int x = rect.x / RASTER_TILE; x < x_end; x++) {
                s->quiet[(y * s->columns) + x] = 0;
                s->refined[(y * s->columns) + x] = false;
            }
        }
    }
    return true;
}

static bool
due(const render_settle_t* s, int tile, int hold) {
    return !s->refined[tile] && s->quiet[tile] >= hold;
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

recti_t
render_settle_next(const render_settle_t* s, int width, int height, render_settle_settings_t settings) {
    if (settings.frame_us <= 0 || s->quiet == NULL || s->columns != mathi_ceil_div(width, RASTER_TILE)
        || s->rows != mathi_ceil_div(height, RASTER_TILE)) {
        return recti_empty();
    }
    const int hold = settings.hold_frames;
    const int seed = first_due(s, hold);
    if (seed < 0) {
        return recti_empty();
    }
    const int y = seed / s->columns;
    int x0 = seed % s->columns;
    int x1 = x0 + 1;
    while (x0 > 0 && open(s, (y * s->columns) + x0 - 1, hold)) {
        x0--;
    }
    while (x1 < s->columns && open(s, (y * s->columns) + x1, hold)) {
        x1++;
    }
    while (!due(s, (y * s->columns) + x0, hold)) {
        x0++;
    }
    while (!due(s, (y * s->columns) + x1 - 1, hold)) {
        x1--;
    }
    /* With no cost measured a rect samples it at the least height. */
    const int least_rows = mathi_ceil_div(s->rows, RENDER_SETTLE_RUNS);
    const int64_t budget_tiles =
        s->tile_us == 0 ? 0 : ((int64_t)settings.frame_us << RENDER_SETTLE_COST_FRAC_BITS) / s->tile_us;
    int y0 = y;
    int y1 = y + 1;
    bool grew;
    do {
        grew = false;
        const int above = next_due_row(s, y0 - 1, -1, x0, x1, hold);
        if (above >= 0 && (y1 - above <= least_rows || (int64_t)(y1 - above) * (x1 - x0) <= budget_tiles)) {
            y0 = above;
            grew = true;
        }
        const int below = next_due_row(s, y1, 1, x0, x1, hold);
        if (below >= 0 && (below + 1 - y0 <= least_rows || (int64_t)(below + 1 - y0) * (x1 - x0) <= budget_tiles)) {
            y1 = below + 1;
            grew = true;
        }
    } while (grew);
    return recti_intersect(recti_from_edges(x0 * RASTER_TILE, y0 * RASTER_TILE, x1 * RASTER_TILE, y1 * RASTER_TILE),
                           (recti_t){0, 0, width, height});
}

void
render_settle_done(render_settle_t* s, int width, int height, recti_t rect, int32_t cost_us) {
    if (recti_is_empty(rect) || s->quiet == NULL) {
        return;
    }
    const recti_t picture = {0, 0, width, height};
    int tiles = 0;
    for (int y = rect.y / RASTER_TILE; y < mathi_ceil_div(recti_bottom(rect), RASTER_TILE); y++) {
        for (int x = rect.x / RASTER_TILE; x < mathi_ceil_div(recti_right(rect), RASTER_TILE); x++) {
            const recti_t tile =
                recti_intersect((recti_t){x * RASTER_TILE, y * RASTER_TILE, RASTER_TILE, RASTER_TILE}, picture);
            if (y < s->rows && x < s->columns && recti_area(recti_intersect(rect, tile)) == recti_area(tile)) {
                s->refined[(y * s->columns) + x] = true;
            }
            tiles++;
        }
    }
    const int64_t one_us = INT64_C(1) << RENDER_SETTLE_COST_FRAC_BITS;
    const int64_t measured = (int64_t)mathi_max(cost_us, 0) * one_us / tiles;
    const int64_t sample = measured < one_us ? one_us : measured;
    const int64_t learned = s->tile_us == 0 ? sample : smooth_step_i64(s->tile_us, sample, SMOOTH_RTT_DIVISOR);
    s->tile_us = learned > INT32_MAX ? INT32_MAX : (int32_t)learned;
}

int
render_settle_refined(const render_settle_t* s) {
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
