/*
 * r3d_span_screen: the masked fill of a dithered cluster. Kept out of
 * r3d_span.c, as cold code beside its per-triangle set-up moves that set-up's
 * flash placement and so the frame time of every scene.
 */
#include "render/r3d_span.h"
#include "render/r3d_span_internal.h"

#include <stdbool.h>
#include <stdint.h>

#include "math/scalar/mathf.h"
#include "math/scalar/mathi.h"
#include "render/path/r3d_path.h"

R3D_PATH(screen, "span.screen");

/* A float plane through three vertices' values, per subpixel from vertex a. */
typedef struct {
    float at, dx, dy;
} screen_plane_t;

static screen_plane_t
screen_plane(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c, float area2, float va,
             float vb, float vc) {
    const float ux = (float)(b->x - a->x);
    const float uy = (float)(b->y - a->y);
    const float wx = (float)(c->x - a->x);
    const float wy = (float)(c->y - a->y);
    return (screen_plane_t){va, (((vb - va) * wy) - ((vc - va) * uy)) / area2,
                            (((vc - va) * ux) - ((vb - va) * wx)) / area2};
}

static inline float
screen_value(const screen_plane_t* p, float x, float y) {
    return p->at + (p->dx * x) + (p->dy * y);
}

/* The bits of one row of the screen mask's tile. */
#define SCREEN_ROW_BITS ((1U << R3D_SPAN_SCREEN_SIDE) - 1U)

/* One triangle's fill: its planes from vertex a, its depth cap and what it writes. */
typedef struct {
    const r3d_span_vertex_t* a;
    screen_plane_t z, r, g, b;
    uint16_t cap;
    uint32_t face;
    bool writing;
} screen_fill_t;

/* Pixel `x` of `row`, `y`, inside the triangle and the mask. */
static void
screen_pixel(const r3d_span_target_t* target, const screen_fill_t* fill, const r3d_span_row_t* row, int y, int x,
             int32_t cx) {
    const float fx = (float)(cx - fill->a->x);
    const float fy = (float)(row->centre - fill->a->y);
    const uint16_t depth = (uint16_t)mathi_min(
        (int)(mathf_clamp(screen_value(&fill->z, fx, fy), 0.0F, 1.0F) * (float)R3D_DEPTH_NEAREST), fill->cap);
    if (fill->writing) {
        r3d_span_write(target, y, x, x, (int32_t)depth << R3D_DEPTH_SHIFT, 0);
    } else if (depth > row->depth[x]) {
        row->depth[x] = depth;
        row->color[x] = fill->face != R3D_SPAN_FACE_NONE
                            ? (uint16_t)fill->face
                            : r3d_span_pack_rgb(screen_value(&fill->r, fx, fy), screen_value(&fill->g, fx, fy),
                                                screen_value(&fill->b, fx, fy));
    }
}

/* Row `y` of `box`: the pixels whose centres the edges `e` hold and the mask keeps. */
static void
screen_row(const r3d_span_target_t* target, const screen_fill_t* fill, const r3d_span_edge_t e[3], recti_t box, int y,
           uint16_t mask) {
    const r3d_span_row_t row = r3d_span_row(target, y);
    bool entered = false;
    for (int x = box.x, end = recti_right(box); x < end; x++) {
        const int32_t cx = (x << R3D_SUBPIXEL_SHIFT) + R3D_SPAN_HALF_PIXEL;
        const bool inside = (r3d_span_side(&e[0], cx, row.centre) | r3d_span_side(&e[1], cx, row.centre)
                             | r3d_span_side(&e[2], cx, row.centre))
                            >= 0;
        if (!inside && entered) {
            return; /* convex: past its right edge, the row is done */
        }
        entered |= inside;
        if (inside && ((mask >> R3D_SPAN_SCREEN_BIT(x, y)) & 1U) != 0) {
            screen_pixel(target, fill, &row, y, x, cx);
        }
    }
}

/* r3d_span_screen_triangle(): pixel centres tested against the edges as the
 * small fill does, so it covers what the walk would, and each attribute from
 * a float plane. */
void
r3d_span_screen_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                         const r3d_span_vertex_t* c, uint32_t face, uint16_t mask, bool writing) {
    const recti_t box = r3d_span_window_box(target, r3d_span_extent_limits(a, b, c, 0, 0).centres);
    const int32_t area2 = r3d_span_area2(a, b, c);
    if (recti_is_empty(box) || area2 == 0 || r3d_span_stop_after != 0) {
        return;
    }
    if (!writing) {
        R3D_PATH_HIT(screen);
    }
    const bool positive = area2 > 0;
    const r3d_span_vertex_t* p = positive ? b : c;
    const r3d_span_vertex_t* q = positive ? c : b;
    const r3d_span_edge_t e[] = {r3d_span_edge(a, p), r3d_span_edge(p, q), r3d_span_edge(q, a)};
    const float area = (float)area2;
    const screen_plane_t depth = screen_plane(a, b, c, area, a->z, b->z, c->z);
    const float fixed_per_pixel = R3D_SUBPIXEL * (float)R3D_SPAN_DEPTH_MAX;
    uint16_t cap = R3D_DEPTH_NEAREST;
    /* Leave rounding at the exact threshold to the scaled check. */
    if (mathf_abs(depth.dx) + mathf_abs(depth.dy) >= (R3D_SPAN_DEPTH_STEPS_EXACT / fixed_per_pixel) * 0.5F
        && mathf_abs(depth.dx * fixed_per_pixel) + mathf_abs(depth.dy * fixed_per_pixel)
               >= R3D_SPAN_DEPTH_STEPS_EXACT) {
        cap = r3d_span_depth_cap(a, b, c);
    }
    const screen_fill_t fill = {a,
                                depth,
                                screen_plane(a, b, c, area, a->r, b->r, c->r),
                                screen_plane(a, b, c, area, a->g, b->g, c->g),
                                screen_plane(a, b, c, area, a->b, b->b, c->b),
                                cap,
                                face,
                                writing};
    for (int y = box.y; y < recti_bottom(box); y++) {
        /* A row of the tile the mask closes whole draws nothing. */
        if (((mask >> R3D_SPAN_SCREEN_BIT(0, y)) & SCREEN_ROW_BITS) != 0) {
            screen_row(target, &fill, e, box, y, mask);
        }
    }
}
