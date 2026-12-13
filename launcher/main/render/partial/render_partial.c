#include "render/partial/render_partial.h"

#include <math.h>
#include <string.h>

#include "math/scalar/mathf.h"
#include "math/scalar/mathi.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_project.h"
#include "render/raster_internal.h"

/* Pixels each side of a box's own, for a vertex snapped to the next pixel and
 * a small fill's spill past its box. */
#define RENDER_PARTIAL_MARGIN 2

void
render_partial_set_changed(render_partial_t* partial, const box3f_t* boxes, int count) {
    if (count < 0 || count > RENDER_PARTIAL_CHANGES_MAX) {
        partial->changed_count = -1;
        return;
    }
    if (count > 0) { /* none may come as NULL */
        memcpy(partial->changed, boxes, sizeof(*boxes) * (size_t)count);
    }
    partial->changed_count = count;
}

#define SAME_BYTES(field) (memcmp(&a->field, &b->field, sizeof a->field) == 0)

/* Field by field: a view's padding is not part of what it shows. */
static bool
same_view(const render_view_t* a, const render_view_t* b) {
    return SAME_BYTES(position) && SAME_BYTES(screen_x) && SAME_BYTES(screen_y) && SAME_BYTES(forward)
           && SAME_BYTES(lens) && a->viewport.width == b->viewport.width && a->viewport.height == b->viewport.height
           && a->viewport.quarter == b->viewport.quarter && a->present == b->present && a->skip_hidden == b->skip_hidden
           && SAME_BYTES(shift);
}

bool
render_partial_same_view(const render_partial_t* p, const render_view_t* view) {
    return same_view(view, &p->view);
}

bool
render_partial_still(const render_partial_t* p, const raster_t* raster, const render_view_t* view) {
    const render_settings_t settings = raster_settings(raster);
    return settings.partial_redraw && p->kept && p->composed && p->changed_count >= 0 && raster->attachment_count == 0
           && raster->instance_count == p->instance_count && raster->clear == p->clear
           && raster->upscale.filter == p->filter && render_settings_equal(&settings, &p->settings)
           && same_view(view, &p->view);
}

/* Whether the kept picture is this one's but for the changed boxes. */
static bool
can_draw_over(const render_partial_t* p, const raster_t* raster, const render_view_t* view) {
    return render_partial_still(p, raster, view) && raster->width == p->width && raster->height == p->height
           && raster_color(raster) == p->picture;
}

/* The raster pixels `box` covers, its margin included, or false when a
 * corner is at or behind the near plane. */
static bool
box_rect(const r3d_lens_t* lens, box3f_t box, recti_t* out) {
    float left = INFINITY;
    float right = -INFINITY;
    float top = INFINITY;
    float bottom = -INFINITY;
    for (int k = 0; k < BOX3_CORNERS; k++) {
        const vec3f_t l = mat4f_apply(&lens->m, box3f_corner(box, k));
        if (!(l.z > lens->project.near_z)) {
            return false;
        }
        const float x = lens->project.cx + (lens->project.fx * l.x / l.z);
        const float y = lens->project.cy + (lens->project.fy * -l.y / l.z);
        left = mathf_min(left, x);
        right = mathf_max(right, x);
        top = mathf_min(top, y);
        bottom = mathf_max(bottom, y);
    }
    /* Held in an int's range before the cast: a corner near the eye's plane projects far. */
    const int x0 = (int)floorf(mathf_max(left, -R3D_PIXEL_LIMIT)) - RENDER_PARTIAL_MARGIN;
    const int y0 = (int)floorf(mathf_max(top, -R3D_PIXEL_LIMIT)) - RENDER_PARTIAL_MARGIN;
    const int x1 = (int)floorf(mathf_min(right, R3D_PIXEL_LIMIT)) + 1 + RENDER_PARTIAL_MARGIN;
    const int y1 = (int)floorf(mathf_min(bottom, R3D_PIXEL_LIMIT)) + 1 + RENDER_PARTIAL_MARGIN;
    *out = recti_from_edges(x0, y0, x1, y1);
    return true;
}

/* `rect` inside a `width` x `height` picture, grown out to whole RASTER_TILE
 * tiles; the picture's edge may cut the last. */
static recti_t
whole_tiles(recti_t rect, int width, int height) {
    const int x0 = mathi_max(rect.x, 0) / RASTER_TILE * RASTER_TILE;
    const int y0 = mathi_max(rect.y, 0) / RASTER_TILE * RASTER_TILE;
    const int x1 = mathi_min(recti_right(rect), width);
    const int y1 = mathi_min(recti_bottom(rect), height);
    if (x0 >= x1 || y0 >= y1) {
        return recti_empty();
    }
    return recti_from_edges(x0, y0, mathi_min(mathi_ceil_div(x1, RASTER_TILE) * RASTER_TILE, width),
                            mathi_min(mathi_ceil_div(y1, RASTER_TILE) * RASTER_TILE, height));
}

/* Whether a and b overlap or share an edge: drawn as one they cost no more. */
static bool
rects_meet(recti_t a, recti_t b) {
    return a.x <= recti_right(b) && b.x <= recti_right(a) && a.y <= recti_bottom(b) && b.y <= recti_bottom(a);
}

/* `rect` added to `rects`, merged with each it meets; past RASTER_RECTS_MAX
 * the last is merged into it. Returns the count. */
static int
add_rect(recti_t* rects, int count, recti_t rect) {
    for (int i = 0; i < count;) {
        if (rects_meet(rects[i], rect)) {
            rect = recti_union(rect, rects[i]);
            rects[i] = rects[--count];
            i = 0;
        } else {
            i++;
        }
    }
    if (count == RASTER_RECTS_MAX) {
        return add_rect(rects, count - 1, recti_union(rect, rects[count - 1]));
    }
    rects[count] = rect;
    return count + 1;
}

render_rows_t
render_partial_rows(render_partial_t* p, const raster_t* raster, const render_view_t* view, recti_t* rects,
                    int* rect_count) {
    const render_rows_t every = {0, raster->height};
    *rect_count = 0;
    if (!can_draw_over(p, raster, view)) {
        p->still_frames = 0;
        return every;
    }
    r3d_lens_t lens;
    raster_lens(raster, view, 1, &lens);
    int first = raster->height;
    int end = 0;
    for (int i = 0; i < p->changed_count; i++) {
        recti_t box;
        if (!box_rect(&lens, p->changed[i], &box)) {
            *rect_count = 0;
            p->still_frames = 0;
            return every;
        }
        const recti_t tiles = whole_tiles(box, raster->width, raster->height);
        if (!recti_is_empty(tiles)) {
            *rect_count = add_rect(rects, *rect_count, tiles);
            first = mathi_min(first, tiles.y);
            end = mathi_max(end, recti_bottom(tiles));
        }
    }
    if (first < end) {
        p->still_frames = 0;
        return (render_rows_t){first, end};
    }
    p->still_frames++;
    return (render_rows_t){0, 0};
}

bool
render_partial_picks_owed(const render_partial_t* p, int pick_every) {
    return p->still_frames < pick_every;
}

void
render_partial_kept(render_partial_t* p, const raster_t* raster, const render_view_t* view) {
    /* A debug view drew its own colours. */
    p->kept = raster_settings(raster).partial_redraw && raster->attachment_count == 0;
    p->view = *view;
    p->width = raster->width;
    p->height = raster->height;
    p->instance_count = raster->instance_count;
    p->clear = raster->clear;
    p->filter = raster->upscale.filter;
    p->settings = raster_settings(raster);
    p->picture = raster_color(raster);
    p->composed = false;
}

bool
render_partial_composed(render_partial_t* p, const uint16_t* destination) {
    const bool there = destination == p->destination;
    p->destination = destination;
    p->composed = true;
    return there;
}

void
render_partial_forget(render_partial_t* p) {
    p->kept = false;
}
