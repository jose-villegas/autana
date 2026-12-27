#include "render/view/raster_wireframe.h"

#include <assert.h>
#include <string.h>

#include "core/tune.h"
#include "draw/draw.h"
#include "math/geometry/recti.h"
#include "math/scalar/mathi.h"
#include "render/curve/r3d_curve_draw.h"
#include "render/r3d_span.h"
#include "render/raster_internal.h"

TUNE_OWNER(wireview);
TUNE(wireview, strength, RASTER_WIREFRAME_STRENGTH_DEFAULT, 0, RGB565_SCALE_UNIT);

/* How far the window around a line reaches: it says how wide the triangles are and how bright the ground is. */
#define AROUND_REACH    2
/* A whole window has 20 neighbour pairs along each axis. Those that differ,
 * squared and summed over both, are (20 / width)^2 for triangles `width`
 * raster pixels wide, whichever way they run: lines are whole down to about 3
 * pixels and gone by about 1.3. */
#define CROSSINGS_WHOLE 50
#define CROSSINGS_NONE  225

/* A ground brighter than this, summed as brightness() does, takes dark lines. */
#define BRIGHTNESS_MAX  (RGB565_C5_MAX + RGB565_G6_MAX + RGB565_C5_MAX)
#define BRIGHTNESS_DARK (BRIGHTNESS_MAX * 2 / 5)

#define LIGHT_LINE      RGB565BE(0xFFFFFF)
#define DARK_LINE       RGB565BE(0x000000)

/* The raster's picture as the lines read it. */
typedef struct {
    const gfx_target_t* picture;
    int index; /* the IDs' attachment */
    uint16_t clear;
} drawn_t;

static const uint32_t*
ids_row(const drawn_t* d, int y) {
    return gfx_target_row(d->picture, d->index, y);
}

static gfx_color_t
shown(const drawn_t* d, int x, int y) {
    return gfx_target_shown_pixel(gfx_target_color(d->picture, y), gfx_target_depth(d->picture, y), x, d->clear);
}

static int
brightness(gfx_color_t color) {
    const uint16_t native = rgb565_swap(color);
    return (int)(rgb565_r5(native) + rgb565_g6(native) + rgb565_b5(native));
}

/* The raster pixels around (x, y). */
static recti_t
around(const drawn_t* d, int x, int y) {
    const image_t* map = &d->picture->attachment[d->index];
    return recti_from_edges(mathi_max(x - AROUND_REACH, 0), mathi_max(y - AROUND_REACH, 0),
                            mathi_min(x + AROUND_REACH + 1, map->width), mathi_min(y + AROUND_REACH + 1, map->height));
}

/* The share of a line's colour it takes among the triangles of `window`; 0 where they are too narrow for lines. */
static int
line_share(const drawn_t* d, recti_t window) {
    const int right = recti_right(window) - 1;
    const int bottom = recti_bottom(window) - 1;
    int across = 0;
    int down = 0;
    for (int y = window.y; y <= bottom; y++) {
        const uint32_t* row = ids_row(d, y);
        const uint32_t* below = ids_row(d, mathi_min(y + 1, bottom));
        for (int x = window.x; x <= right; x++) {
            across += row[x] != row[mathi_min(x + 1, right)];
            down += row[x] != below[x];
        }
    }
    const int crossings = mathi_clamp((across * across) + (down * down), CROSSINGS_WHOLE, CROSSINGS_NONE);
    return strength * (CROSSINGS_NONE - crossings) / (CROSSINGS_NONE - CROSSINGS_WHOLE);
}

/* The line colour that reads over the ground in `window`. */
static gfx_color_t
line_color(const drawn_t* d, recti_t window) {
    int bright = 0;
    for (int y = window.y; y < recti_bottom(window); y++) {
        for (int x = window.x; x < recti_right(window); x++) {
            bright += brightness(shown(d, x, y));
        }
    }
    return bright > BRIGHTNESS_DARK * window.w * window.h ? DARK_LINE : LIGHT_LINE;
}

/* Draws `segment` a row at a time, so the depth it changed says which pixels it won; those take `id`. */
static void
draw_with_id(const r3d_curve_segment_t* segment, const r3d_span_target_t* target, int index, uint32_t id,
             uint16_t* before) {
    const int left = mathi_max(segment->left, r3d_span_first_column(target));
    const int right = mathi_min(segment->right, r3d_span_end_column(target));
    const int end = mathi_min(segment->end_row, gfx_target_end_row(&target->rows));
    if (left >= right) {
        return;
    }
    r3d_span_target_t one = *target;
    for (int y = mathi_max(segment->first_row, target->rows.first_row); y < end; y++) {
        const uint16_t* depth = gfx_target_depth(&target->rows, y);
        uint32_t* ids = gfx_target_row(&target->rows, index, y);
        memcpy(before + left, depth + left, sizeof *before * (size_t)(right - left));
        gfx_target_window(&one.rows, &target->rows, y, y + 1);
        r3d_curve_draw_segment(segment, &one);
        for (int x = left; x < right; x++) {
            ids[x] = depth[x] != before[x] ? id : ids[x];
        }
    }
}

/* Draws the curves as r3d_curve_draw_list() does. A segment mixed over its
 * ground is thinner than a pixel: it gets no lines, so it needs no ID. */
static void
curves(const raster_attachment_t* self, const r3d_curve_draw_list_t* list, const r3d_span_target_t* target, int index,
       int slice) {
    raster_wireframe_t* s = self->state;
    for (int i = 0; i < list->count; i++) {
        const r3d_curve_segment_t* segment = &list->segments[list->order[i]];
        if (segment->coverage <= R3D_SPAN_COVERAGE_FULL) {
            r3d_curve_draw_segment(segment, target);
        } else {
            draw_with_id(segment, target, index, RASTER_WIREFRAME_CURVE | list->order[i], s->before[slice]);
        }
    }
}

raster_attachment_t
raster_wireframe_view(void* state) {
    raster_attachment_t view = raster_triangles_view(state);
    view.show = NULL;
    view.curves = curves;
    return view;
}

/* Raster pixel (x, y)'s line over composed pixel (to_x, to_y). */
static void
draw_line_pixel(const drawn_t* d, int x, int y, int to_x, int to_y) {
    const recti_t window = around(d, x, y);
    const int share = line_share(d, window);
    if (share != 0) {
        draw_pixel(to_x, to_y, rgb565be_blend(shown(d, x, y), line_color(d, window), (unsigned)share));
    }
}

void
raster_wireframe_overlay(void* state, int width, int height) {
    const raster_wireframe_t* s = state;
    const raster_t* raster = s->ids.raster;
    if (raster == NULL) {
        return;
    }
    const upscale_t* upscale = &raster->upscale;
    assert(upscale->destination_width == width && upscale->destination_height == height);
    const raster_buffers_t b = raster_carve(raster);
    const drawn_t d = {&b.picture, GFX_ATTACHMENT_FURTHER, raster->clear};
    for (int y = 0; y < height; y++) {
        const int row = upscale->rows[y];
        const uint32_t* ids = ids_row(&d, row);
        const uint32_t* below = ids_row(&d, upscale->rows[mathi_min(y + 1, height - 1)]);
        for (int x = 0; x < width; x++) {
            const int column = upscale->columns[x];
            const int next = upscale->columns[mathi_min(x + 1, width - 1)];
            if (ids[column] != ids[next] || ids[column] != below[column]) {
                draw_line_pixel(&d, column, row, x, y);
            }
        }
    }
}
