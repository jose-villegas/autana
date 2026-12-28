#include "render/r3d_span.h"
#include "render/r3d_span_internal.h"

#include <limits.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "core/tune.h"
#include "gfx/gfx.h"
#include "image/pixel/bayer.h"
#include "image/pixel/rgb565.h"
#include "math/scalar/fixed.h"
#include "math/scalar/mathf.h"
#include "math/scalar/mathi.h"
#include "profile/frame_laps.h"
#include "render/code_layout.h"
#include "render/path/r3d_path.h"

R3D_PATH(curve_pixels_filled, "curve.pixels_filled");
R3D_PATH(curve_pixels_mixed, "curve.pixels_mixed");
R3D_PATH(curve_rows, "curve.rows");
R3D_PATH(curve_ribbon_quads, "curve.ribbon_quads");
R3D_PATH(curve_ribbon_rows, "curve.ribbon_rows");
R3D_PATH(curve_ribbon_pixels, "curve.ribbon_pixels");
R3D_PATH(curve_line_pixels, "curve.line_pixels");

/* Attributes run in fixed point: depth as 16.8, colour channels as 8.8, whose
 * steepest real step (255 levels in one pixel) is far below the clamp. Only a
 * sliver's depth step can reach 2^22; with that bound and at most a screen of
 * steps from the triangle's corner, every sum stays inside int32. A vertex
 * past the screen's edge may store more than R3D_SPAN_DEPTH_MAX, as depth is scaled to
 * the nearest thing on screen; the plane's base, taken on screen, comes back
 * in range at the cost of a code or two of float rounding. */
#define ATTRIBUTES  4
#define DEPTH_SCALE ((float)R3D_SPAN_DEPTH_MAX)
#define STEP_MAX    4194304.0f

_Static_assert(((int64_t)R3D_DEPTH_NEAREST << R3D_DEPTH_SHIFT) <= INT32_MAX, "16.8 depth fits int32");

static const int32_t value_max[ATTRIBUTES] = {R3D_SPAN_DEPTH_MAX, 65280, 65280, 65280};

#define SMALL_MAX_SIDE         R3D_SPAN_SMALL_MAX_SIDE
#define SMALL_SPREAD_OFF       ((int)RGB565_G6_MAX + 1)
#define SMALL_DITHER_SIDE      (sizeof bayer4x4 / sizeof bayer4x4[0])
#define SMALL_DITHER_MASK      (SMALL_DITHER_SIDE - 1)
#define SMALL_DITHER_SHIFT     (1 + 2 * __builtin_ctz((unsigned)SMALL_DITHER_SIDE))
#define SMALL_GRAIN_PAIR       2
#define SMALL_GRAIN_GREEN_STEP 2
#define SMALL_GRAIN_RB_MAX     ((int)RGB565_G6_MAX >> 1)
#define SMALL_GRAIN_MIDPOINT   (((2 * SMALL_GRAIN_GREEN_STEP * SMALL_GRAIN_RB_MAX) + (int)RGB565_G6_MAX + 1) / 2)
#define SMALL_FILL_WALK        (-1)

TUNE_OWNER(r3d_span);
TUNE_HOT(r3d_span, flat_max_rows, R3D_SPAN_FLAT_MAX_ROWS, 0, 8);
TUNE_HOT(r3d_span, flat_max_width, R3D_SPAN_FLAT_MAX_WIDTH, 0, 8 * R3D_SUBPIXEL);

int r3d_span_stop_after;

R3D_PATH(small_flat, "span.small.flat");
R3D_PATH(small_grain, "span.small.grain");
R3D_PATH(small_dither, "span.small.dither");
R3D_PATH(walk_flat, "span.walk.flat");
R3D_PATH(walk_face, "span.walk.face");
R3D_PATH(walk_gouraud, "span.walk.gouraud");
R3D_PATH(walk_gouraud_clipped, "span.walk.gouraud_clipped");
R3D_PATH(walk_checked, "span.walk.checked");
R3D_PATH(cut_left, "span.cut_left");

typedef struct {
    int32_t base[ATTRIBUTES]; /* plane origins during setup, then attributes carried at the left edge */
    int32_t dx[ATTRIBUTES];
    int32_t dy[ATTRIBUTES];
    int x_origin;
    bool in_range;      /* every plane stays inside its range across the whole box, and depth under its cap */
    uint16_t depth_cap; /* nonzero, from cap_steep_depth() or uncut_box(): walk_checked_rows() clamps depth to it */
} gradients_t;

static inline int32_t
to_step(float step) {
    return (int32_t)mathf_clamp(step, -STEP_MAX, STEP_MAX);
}

static inline __attribute__((always_inline)) void
gradient(const r3d_span_frame_t* p, float va, float vb, float vc, float scale, int k, gradients_t* out) {
    const r3d_span_plane_t q = r3d_span_plane_scaled(p, va, vb, vc, scale);
    out->dx[k] = to_step(q.dx);
    out->dy[k] = to_step(q.dy);
    out->base[k] = (int32_t)mathf_clamp(q.base, -2.0e9F, 2.0e9F);
}

/* The colour planes, left until the depth plane has shown the triangle is
 * not hidden. */
static void
colour_gradients(const r3d_span_frame_t* p, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                 const r3d_span_vertex_t* c, gradients_t* out) {
    gradient(p, a->r, b->r, c->r, R3D_SPAN_COLOR_SCALE, 1, out);
    gradient(p, a->g, b->g, c->g, R3D_SPAN_COLOR_SCALE, 2, out);
    gradient(p, a->b, b->b, c->b, R3D_SPAN_COLOR_SCALE, 3, out);
}

static inline __attribute__((always_inline)) void
plane_limits(int32_t top, int32_t dx, int32_t dy, recti_t box, int64_t* low, int64_t* high) {
    const int64_t across = (int64_t)dx * (box.w - 1);
    const int64_t bottom = top + ((int64_t)dy * (box.h - 1));
    *low = (top < bottom ? top : bottom) + (across < 0 ? across : 0);
    *high = (top > bottom ? top : bottom) + (across > 0 ? across : 0);
}

/* The depth plane at a vertex, rounded up; `base` holds it at the box's
 * first centre. */
static inline int64_t
depth_at(const gradients_t* g, recti_t box, const r3d_span_vertex_t* v) {
    const int64_t x = (int64_t)v->x - ((box.x * R3D_SUBPIXEL) + (R3D_SUBPIXEL / 2));
    const int64_t y = (int64_t)v->y - ((box.y * R3D_SUBPIXEL) + (R3D_SUBPIXEL / 2));
    return g->base[0] + ((((int64_t)g->dx[0] * x) + ((int64_t)g->dy[0] * y) + R3D_SUBPIXEL - 1) >> R3D_SUBPIXEL_SHIFT);
}

/* A saturated step can tilt a sliver's plane past its vertices. A plane
 * within their depth limit needs no clamp in the row walk. */
static __attribute__((noinline)) void
cap_steep_depth(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c, recti_t box,
                gradients_t* g) {
    const uint16_t limit = r3d_span_depth_cap(a, b, c);
    if (limit < R3D_DEPTH_NEAREST) {
        int64_t low;
        int64_t high;
        plane_limits(g->base[0], g->dx[0], g->dy[0], box, &low, &high);
        const int32_t max = r3d_span_depth_cap_max(limit);
        if (high > max && (depth_at(g, box, a) > max || depth_at(g, box, b) > max || depth_at(g, box, c) > max)) {
            g->depth_cap = limit;
            g->in_range = false;
        }
    }
}

static inline void
cap_depth(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c, recti_t box,
          gradients_t* g) {
    if (r3d_span_depth_is_steep(mathi_abs(g->dx[0]) + mathi_abs(g->dy[0]))) {
        cap_steep_depth(a, b, c, box, g);
    }
}

/* Indexing the table, not passing its value, keeps the IRAM walk's frame
 * at its size. */
static inline void
clamp_span(int k, int count, int32_t* value, int32_t* step) {
    const int32_t start = mathi_clamp(*value, 0, value_max[k]);
    const int32_t end = start + (*step * count);
    *value = start;
    if (count > 0 && (end < 0 || end > value_max[k])) {
        *step = (mathi_clamp(end, 0, value_max[k]) - start) / count;
    }
}

static inline void
span_start(const gradients_t* g, uint32_t carried, int k, int skip, int count, int32_t* value, int32_t* step,
           bool capped) {
    *step = g->dx[k];
    *value = (int32_t)carried;
    if (skip > 0) {
        *value = (int32_t)(carried + ((uint32_t)*step * (uint32_t)skip));
    }
    if (!g->in_range) {
        /* `capped` is a constant wherever this is inlined. */
        if (capped && k == 0) {
            r3d_span_clamp_to(r3d_span_depth_cap_max(g->depth_cap), count, value, step);
        } else {
            clamp_span(k, count, value, step);
        }
    }
}

typedef enum { FILL_FLAT, FILL_FACE, FILL_GOURAUD } shading_t;

typedef struct {
    shading_t shading;
    uint16_t flat_z;
    uint16_t flat_color;
    gradients_t* g;
    int last_column;
} fill_t;

typedef struct {
    int first, last;
    uint16_t *depth, *color;
} row_span_t;

static inline __attribute__((always_inline)) bool
clip_row(const r3d_span_target_t* target, const fill_t* f, size_t offset, const r3d_span_walk_edge_t* left,
         const r3d_span_walk_edge_t* right, bool cut_left, row_span_t* span) {
    /* `cut_left` is a constant wherever this is inlined. */
    span->first = mathi_max(left->q, cut_left ? r3d_span_first_column(target) : 0);
    span->last = mathi_min(right->q - 1, f->last_column);
    if (span->first > span->last || r3d_span_stop_after == 3) {
        return false;
    }
    span->depth = (uint16_t*)((char*)target->rows.attachment[GFX_ATTACHMENT_DEPTH].pixels + offset) + span->first;
    span->color = (uint16_t*)((char*)target->rows.attachment[GFX_ATTACHMENT_COLOR].pixels + offset) + span->first;
    return true;
}

/* The columns of a row starting at `column` that `span` leaves out on the left. An uncut
 * walk only ever loses those left of the screen, a test against zero. */
static inline __attribute__((always_inline)) int
columns_skipped(int column, const row_span_t* span, bool cut_left) {
    return cut_left ? span->first - column : (column < 0 ? -column : 0);
}

static inline __attribute__((always_inline)) void
solid_pixel(uint16_t* depth, uint16_t* color, uint16_t z, uint16_t face) {
    if (z > *depth) {
        *depth = z;
        *color = face;
        R3D_PATH_ADD_IN_CURVES(curve_pixels_filled, 1);
    }
}

/* Separate register windows keep the row walk's edges out of the pixel loops. */
static RENDER_IRAM_ATTR __attribute__((noinline)) void
fill_flat(uint16_t* depth, uint16_t* color, int count, uint16_t z, uint16_t face) {
    for (int i = 0; i < count; i++) {
        solid_pixel(&depth[i], &color[i], z, face);
    }
}

static RENDER_IRAM_ATTR __attribute__((noinline)) void
fill_solid(uint16_t* depth, uint16_t* color, int count, int32_t z, int32_t dz, uint16_t face) {
    for (int i = 0; i < count; i++) {
        const uint16_t zq = (uint16_t)(z >> R3D_DEPTH_SHIFT);
        solid_pixel(&depth[i], &color[i], zq, face);
        z += dz;
    }
}

/* A covered pixel mixes over what is behind it and keeps its depth; over empty depth, nothing is behind but the
 * clear colour, and the pixel takes the depth so that it is shown. */
static inline __attribute__((always_inline)) void
mixed_pixel(uint16_t* depth, uint16_t* color, uint16_t z, const rgb565_mix_toward_t* mix, uint16_t over_clear) {
    if (*depth == R3D_DEPTH_EMPTY) {
        *color = over_clear;
        *depth = z;
        R3D_PATH_ADD_IN_CURVES(curve_pixels_mixed, 1);
    } else if (z > *depth) {
        *color = rgb565be_mix_onto(*color, mix);
        R3D_PATH_ADD_IN_CURVES(curve_pixels_mixed, 1);
    }
}

static void
fill_cover(uint16_t* depth, uint16_t* color, int count, int32_t z, int32_t dz, uint16_t face, unsigned coverage,
           uint16_t clear) {
    const rgb565_mix_toward_t mix = rgb565be_mix_toward(face, (uint8_t)coverage);
    const uint16_t over_clear = rgb565be_mix_onto(clear, &mix);
    for (int i = 0; i < count; i++, z += dz) {
        mixed_pixel(&depth[i], &color[i], (uint16_t)(z >> R3D_DEPTH_SHIFT), &mix, over_clear);
    }
}

typedef struct {
    int first, end;
    int16_t x0, y0, x1, y1;
    bool left;
} ribbon_edge_t;

static void
ribbon_edges(const r3d_span_ribbon_vertex_t corners[R3D_SPAN_RIBBON_CORNERS],
             ribbon_edge_t edges[R3D_SPAN_RIBBON_CORNERS]) {
    for (int i = 0; i < R3D_SPAN_RIBBON_CORNERS; i++) {
        const r3d_span_ribbon_vertex_t* a = &corners[i];
        const r3d_span_ribbon_vertex_t* b = &corners[(i + 1) % R3D_SPAN_RIBBON_CORNERS];
        const bool left = a->y > b->y;
        const r3d_span_ribbon_vertex_t* top = left ? b : a;
        const r3d_span_ribbon_vertex_t* bottom = left ? a : b;
        edges[i] = (ribbon_edge_t){r3d_span_first_centre(top->y),
                                   r3d_span_first_centre(bottom->y),
                                   top->x,
                                   top->y,
                                   bottom->x,
                                   bottom->y,
                                   left};
    }
}

typedef struct {
    int32_t origin, dx, dy;
} ribbon_depth_t;

/* The inverse-depth plane follows the line between the two cap centres. */
static bool
ribbon_depth(const r3d_span_ribbon_vertex_t c[R3D_SPAN_RIBBON_CORNERS], recti_t box, ribbon_depth_t* out) {
    const float z = c[0].z * DEPTH_SCALE;
    if (c[0].z == c[2].z) {
        *out = (ribbon_depth_t){(int32_t)z, 0, 0};
        return true;
    }
    const float ax = r3d_span_pixels(c[0].x + c[1].x) * 0.5F;
    const float ay = r3d_span_pixels(c[0].y + c[1].y) * 0.5F;
    const float dx = fmaf(r3d_span_pixels(c[2].x + c[3].x), 0.5F, -ax);
    const float dy = fmaf(r3d_span_pixels(c[2].y + c[3].y), 0.5F, -ay);
    const float length_squared = vec2f_dot((vec2f_t){dx, dy}, (vec2f_t){dx, dy});
    if (length_squared == 0.0F) {
        return false;
    }
    const float step = ((c[2].z - c[0].z) * DEPTH_SCALE) / length_squared;
    const float zx = step * dx;
    const float zy = step * dy;
    const float base = mathf_dot2c(zx, (float)box.x + 0.5F - ax, zy, (float)box.y + 0.5F - ay, z);
    const float reach = fmaf(fabsf(zy), (float)box.h, fabsf(zx) * (float)box.w);
    if (!(fabsf(base) + reach < (float)INT32_MAX && fabsf(zx) <= STEP_MAX && fabsf(zy) <= STEP_MAX)) {
        return false;
    }
    *out = (ribbon_depth_t){(int32_t)base, to_step(zx), to_step(zy)};
    return true;
}

static bool
ribbon_convex(const r3d_span_ribbon_vertex_t corners[R3D_SPAN_RIBBON_CORNERS]) {
    for (int i = 0; i < R3D_SPAN_RIBBON_CORNERS; i++) {
        const r3d_span_ribbon_vertex_t a = corners[i];
        const r3d_span_ribbon_vertex_t b = corners[(i + 1) % R3D_SPAN_RIBBON_CORNERS];
        const r3d_span_ribbon_vertex_t c = corners[(i + 2) % R3D_SPAN_RIBBON_CORNERS];
        if (((b.x - a.x) * (c.y - b.y)) < ((b.y - a.y) * (c.x - b.x))) {
            return false;
        }
    }
    return true;
}

static r3d_span_walk_edge_t
ribbon_edge_at(const ribbon_edge_t* edge, int row) {
    const r3d_span_vertex_t top = {.x = edge->x0, .y = edge->y0};
    const r3d_span_vertex_t bottom = {.x = edge->x1, .y = edge->y1};
    return r3d_span_walk_edge_at(&top, &bottom, row);
}

static inline __attribute__((always_inline)) void
ribbon_pixels(uint16_t* depth, uint16_t* color, int count, uint32_t z, int32_t step, uint16_t face,
              const rgb565_mix_toward_t* mix, uint16_t over_clear) {
    for (int i = 0; i < count; i++, z += (uint32_t)step) {
        const uint16_t incoming = (uint16_t)(z >> R3D_DEPTH_SHIFT);
        if (mix == NULL) {
            solid_pixel(&depth[i], &color[i], incoming, face);
        } else {
            mixed_pixel(&depth[i], &color[i], incoming, mix, over_clear);
        }
    }
}

static inline __attribute__((always_inline)) void
ribbon_row(uint16_t* zrow, uint16_t* crow, int start, int stop, int left, uint32_t z, int32_t step, uint16_t face,
           const rgb565_mix_toward_t* mix, uint16_t over_clear, bool clip, bool clamp) {
    R3D_PATH_ADD_IN_CURVES(curve_ribbon_pixels, stop - start);
    if (clip) {
        z += (uint32_t)step * (uint32_t)(start - left);
    }
    if (clamp) {
        int32_t clipped_z = (int32_t)z;
        clamp_span(0, stop - start - 1, &clipped_z, &step);
        z = (uint32_t)clipped_z;
    }
    ribbon_pixels(zrow + start, crow + start, stop - start, z, step, face, mix, over_clear);
}

static inline __attribute__((always_inline)) void
ribbon_rows(r3d_span_walk_edge_t left, r3d_span_walk_edge_t right, int rows, recti_t window, uint32_t first_z,
            ribbon_depth_t depth, const r3d_span_target_t* target, uint16_t face, const rgb565_mix_toward_t* mix,
            bool clip, bool clamp) {
    const size_t pitch = target->rows.attachment[GFX_ATTACHMENT_COLOR].pitch / sizeof(uint16_t);
    const r3d_span_row_t first = r3d_span_row(target, window.y);
    const uint16_t over_clear = mix != NULL ? rgb565be_mix_onto(target->clear, mix) : 0;
    uint16_t* zrow = first.depth;
    uint16_t* crow = first.color;
    uint32_t carried = first_z + ((uint32_t)depth.dx * (uint32_t)left.q);
    const uint32_t row_step = (uint32_t)depth.dy + ((uint32_t)depth.dx * (uint32_t)left.qs);
    const int hi = recti_right(window);
    for (int row = 0; row < rows; row++, zrow += pitch, crow += pitch) {
        const int start = clip ? mathi_max(window.x, left.q) : left.q;
        const int stop = clip ? mathi_min(hi, right.q) : right.q;
        if (start < stop) {
            ribbon_row(zrow, crow, start, stop, left.q, carried, depth.dx, face, mix, over_clear, clip, clamp);
        }
        carried += row_step;
        if (r3d_span_walk_edge_step(&left)) {
            carried += (uint32_t)depth.dx;
        }
        (void)r3d_span_walk_edge_step(&right);
    }
}

static void
ribbon_run(const r3d_span_target_t* target, const ribbon_edge_t* const sides[2], int first, int end, recti_t box,
           recti_t window, ribbon_depth_t depth, uint16_t color, const rgb565_mix_toward_t* mix, bool clip,
           bool clamp) {
    const r3d_span_walk_edge_t left = ribbon_edge_at(sides[0], first);
    const r3d_span_walk_edge_t right = ribbon_edge_at(sides[1], first);
    const uint32_t first_z = (uint32_t)depth.origin + ((uint32_t)depth.dy * (uint32_t)(first - box.y))
                             - ((uint32_t)depth.dx * (uint32_t)box.x);
    window.y = first;
    R3D_PATH_ADD_IN_CURVES(curve_rows, end - first);
    R3D_PATH_ADD_IN_CURVES(curve_ribbon_rows, end - first);
    if (clip || clamp) {
        ribbon_rows(left, right, end - first, window, first_z, depth, target, color, mix, clip, clamp);
    } else if (mix != NULL) {
        ribbon_rows(left, right, end - first, window, first_z, depth, target, color, mix, false, false);
    } else {
        ribbon_rows(left, right, end - first, window, first_z, depth, target, color, NULL, false, false);
    }
}

/* Find the two edges for this row and the next row where either edge changes. */
static int
ribbon_sides(const ribbon_edge_t edges[R3D_SPAN_RIBBON_CORNERS], int first, int end, const ribbon_edge_t* sides[2]) {
    for (int i = 0; i < R3D_SPAN_RIBBON_CORNERS; i++) {
        const ribbon_edge_t* e = &edges[i];
        if (first < e->first) {
            end = mathi_min(end, e->first);
        } else if (first < e->end) {
            end = mathi_min(end, e->end);
            sides[!e->left] = e;
        }
    }
    return end;
}

bool
r3d_span_ribbon(const r3d_span_target_t* target, const r3d_span_ribbon_vertex_t corners[R3D_SPAN_RIBBON_CORNERS],
                recti_t box, uint16_t color, unsigned coverage) {
    if (r3d_span_stop_after != 0) {
        return true;
    }
    /* Tiny tapered ribbons retain the triangle fill's flat-depth selection. */
    if (corners[0].z != corners[2].z
        && (mathi_max(box.w, box.h) <= target->small_fill->ceiling
            || r3d_span_takes_flat_depth(box.h, (box.w - 1) * R3D_SUBPIXEL, flat_max_rows, flat_max_width))) {
        return false;
    }
    ribbon_depth_t depth;
    if (!ribbon_convex(corners) || !ribbon_depth(corners, box, &depth)) {
        return false;
    }
    R3D_PATH_ADD(curve_ribbon_quads, 1);
    const recti_t window = r3d_span_window_box(target, box);
    const bool clip = window.x != box.x || window.w != box.w;
    const bool clamp = (depth.dx != 0 || depth.dy != 0)
                       && !r3d_span_plane_in_range(depth.origin, depth.dx, depth.dy, R3D_SPAN_DEPTH_MAX, box);
    const rgb565_mix_toward_t blend = rgb565be_mix_toward(color, (uint8_t)coverage);
    const rgb565_mix_toward_t* mix = coverage <= R3D_SPAN_COVERAGE_FULL ? &blend : NULL;
    const int end = recti_bottom(window);
    int first = window.y;
    ribbon_edge_t edges[R3D_SPAN_RIBBON_CORNERS];
    ribbon_edges(corners, edges);
    while (first < end) {
        const ribbon_edge_t* sides[2] = {NULL, NULL};
        const int next = ribbon_sides(edges, first, end, sides);
        if (sides[0] != NULL && sides[1] != NULL) {
            ribbon_run(target, sides, first, next, box, window, depth, color, mix, clip, clamp);
        }
        first = next;
    }
    return true;
}

#if defined(__XTENSA__) && __has_attribute(optimize)
#define FILL_GOURAUD_ATTR __attribute__((optimize("no-schedule-insns")))
#else
#define FILL_GOURAUD_ATTR
#endif

/* Packing after the depth test bounds live temporaries to the register window.
 * On Xtensa, disabling scheduling saves 2.267 million instructions per pose
 * at 368x448 under QEMU --icount and keeps the filler spill-free. */
static RENDER_IRAM_ATTR __attribute__((noinline)) FILL_GOURAUD_ATTR void
fill_gouraud(uint16_t* depth, uint16_t* color, int count, const uint32_t value[ATTRIBUTES],
             const int32_t step[ATTRIBUTES]) {
    int32_t z = (int32_t)value[0];
    int32_t r = (int32_t)value[1];
    int32_t g = (int32_t)value[2];
    int32_t b = (int32_t)value[3];
    const int32_t dz = step[0];
    const int32_t dr = step[1];
    const int32_t dg = step[2];
    const int32_t db = step[3];
    for (int i = 0; i < count; i++) {
        const uint16_t zq = (uint16_t)(z >> R3D_DEPTH_SHIFT);
        if (zq > depth[i]) {
            depth[i] = zq;
            color[i] = r3d_span_pack(r, g, b);
        }
        z += dz;
        r += dr;
        g += dg;
        b += db;
    }
}

static inline __attribute__((always_inline)) void
fill_clipped_gouraud(const gradients_t* g, const uint32_t row[ATTRIBUTES], int column, const row_span_t* span,
                     bool capped, bool cut_left) {
    uint32_t value[ATTRIBUTES];
    int32_t step[ATTRIBUTES];
    for (int k = 0; k < ATTRIBUTES; k++) {
        int32_t start;
        span_start(g, row[k], k, columns_skipped(column, span, cut_left), span->last - span->first, &start, &step[k],
                   capped);
        value[k] = (uint32_t)start;
    }
    fill_gouraud(span->depth, span->color, span->last - span->first + 1, value, step);
}

static void write_span(const r3d_span_target_t* target, int y, int x_first, int x_last, int32_t z, int32_t dz);

static inline __attribute__((always_inline)) void
flat_rows(const r3d_span_target_t* target, const fill_t* f, int y0, int y1, r3d_span_walk_edge_t* left,
          r3d_span_walk_edge_t* right, bool writing, bool cut_left, unsigned coverage) {
    const size_t pitch = target->rows.attachment[GFX_ATTACHMENT_COLOR].pitch;
    size_t offset = (size_t)(y0 - target->rows.first_row) * pitch;
    R3D_PATH_ADD_IN_CURVES(curve_rows, y1 - y0);
    for (int remaining = y1 - y0; remaining > 0; remaining--) {
        row_span_t span;
        if (clip_row(target, f, offset, left, right, cut_left, &span)) {
            if (writing) {
                write_span(target, y1 - remaining, span.first, span.last, (int32_t)f->flat_z << R3D_DEPTH_SHIFT, 0);
            } else {
                if (coverage <= R3D_SPAN_COVERAGE_FULL) {
                    fill_cover(span.depth, span.color, span.last - span.first + 1,
                               (int32_t)f->flat_z << R3D_DEPTH_SHIFT, 0, f->flat_color, coverage, target->clear);
                } else {
                    fill_flat(span.depth, span.color, span.last - span.first + 1, f->flat_z, f->flat_color);
                }
            }
        }
        r3d_span_walk_edge_step(left);
        r3d_span_walk_edge_step(right);
        offset += pitch;
    }
}

static inline __attribute__((always_inline)) void
fill_carried_span(const r3d_span_target_t* target, const fill_t* f, const uint32_t row[ATTRIBUTES], int y, int column,
                  const row_span_t* span, int n, bool writing, bool capped, bool cut_left, unsigned coverage) {
    const gradients_t* g = f->g;
    if (n == 1) {
        int32_t z;
        int32_t dz;
        span_start(g, row[0], 0, columns_skipped(column, span, cut_left), span->last - span->first, &z, &dz, capped);
        if (writing) {
            write_span(target, y, span->first, span->last, z, dz);
        } else {
            if (coverage <= R3D_SPAN_COVERAGE_FULL) {
                fill_cover(span->depth, span->color, span->last - span->first + 1, z, dz, f->flat_color, coverage,
                           target->clear);
            } else {
                fill_solid(span->depth, span->color, span->last - span->first + 1, z, dz, f->flat_color);
            }
        }
    } else if (g->in_range && (cut_left ? column == span->first : column >= 0)) {
        R3D_PATH_HIT(walk_gouraud);
        fill_gouraud(span->depth, span->color, span->last - span->first + 1, row, g->dx);
    } else {
        R3D_PATH_HIT(walk_gouraud_clipped);
        fill_clipped_gouraud(g, row, column, span, capped, cut_left);
    }
}

static inline __attribute__((always_inline)) void
carried_rows(const r3d_span_target_t* target, const fill_t* f, uint32_t row[ATTRIBUTES], int y0, int y1,
             r3d_span_walk_edge_t* left, r3d_span_walk_edge_t* right, int n, bool writing, bool capped, bool cut_left,
             unsigned coverage) {
    const gradients_t* g = f->g;
    uint32_t increment[ATTRIBUTES];
    uint32_t extra_increment[ATTRIBUTES];
    for (int k = 0; k < n; k++) {
        increment[k] = (uint32_t)g->dy[k] + ((uint32_t)g->dx[k] * (uint32_t)left->qs);
        extra_increment[k] = increment[k] + (uint32_t)g->dx[k];
    }
    const size_t pitch = target->rows.attachment[GFX_ATTACHMENT_COLOR].pitch;
    size_t offset = (size_t)(y0 - target->rows.first_row) * pitch;
    R3D_PATH_ADD_IN_CURVES(curve_rows, y1 - y0);
    for (int remaining = y1 - y0; remaining > 0; remaining--) {
        const int y = y1 - remaining;
        row_span_t span;
        if (clip_row(target, f, offset, left, right, cut_left, &span)) {
            fill_carried_span(target, f, row, y, left->q, &span, n, writing, capped, cut_left, coverage);
        }
        const uint32_t* advance = increment;
        if (r3d_span_walk_edge_step(left)) {
            advance = extra_increment;
        }
        /* n is 1 or ATTRIBUTES. Written-out adds avoid a hardware loop
         * that recomputes its trip count every row. */
        row[0] += advance[0];
        if (n == ATTRIBUTES) {
            row[1] += advance[1];
            row[2] += advance[2];
            row[3] += advance[3];
        }
        r3d_span_walk_edge_step(right);
        offset += pitch;
    }
}

/* Unsigned carries preserve extrapolated planes until a visible start. */
static inline __attribute__((always_inline)) void
walk_rows_of(const r3d_span_target_t* target, const fill_t* f, uint32_t row[ATTRIBUTES], int y0, int y1,
             r3d_span_walk_edge_t* left_edge, r3d_span_walk_edge_t* right_edge, bool capped, bool cut_left,
             unsigned coverage) {
    r3d_span_walk_edge_t left = *left_edge;
    r3d_span_walk_edge_t right = *right_edge;
    if (r3d_span_stop_after == 2) {
        for (int y = y0; y < y1; y++) {
            r3d_span_walk_edge_step(&left);
            r3d_span_walk_edge_step(&right);
        }
    } else if (f->shading == FILL_FLAT) {
        R3D_PATH_HIT(walk_flat);
        flat_rows(target, f, y0, y1, &left, &right, false, cut_left, coverage);
    } else if (f->shading == FILL_FACE) {
        R3D_PATH_HIT(walk_face);
        carried_rows(target, f, row, y0, y1, &left, &right, 1, false, capped, cut_left, coverage);
    } else {
        carried_rows(target, f, row, y0, y1, &left, &right, ATTRIBUTES, false, capped, cut_left,
                     R3D_SPAN_COVERAGE_OPAQUE);
    }
    *left_edge = left;
    *right_edge = right;
}

static RENDER_IRAM_ATTR void
walk_rows(const r3d_span_target_t* target, const fill_t* f, uint32_t row[ATTRIBUTES], int y0, int y1,
          r3d_span_walk_edge_t* left_edge, r3d_span_walk_edge_t* right_edge) {
    walk_rows_of(target, f, row, y0, y1, left_edge, right_edge, false, false, R3D_SPAN_COVERAGE_OPAQUE);
}

/* The walk of a triangle with a depth_cap: a steep one in a view that skips
 * hidden clusters, or one a narrowed window cuts on the left (uncut_box()).
 * Rare, so in flash. */
static __attribute__((noinline)) void
walk_checked_rows(const r3d_span_target_t* target, const fill_t* f, uint32_t row[ATTRIBUTES], int y0, int y1,
                  r3d_span_walk_edge_t* left_edge, r3d_span_walk_edge_t* right_edge) {
    R3D_PATH_HIT(walk_checked);
    walk_rows_of(target, f, row, y0, y1, left_edge, right_edge, true, true, R3D_SPAN_COVERAGE_OPAQUE);
}

/* The walk of a coverage-mixed fill: off the draw path's IRAM, so the opaque walks carry no coverage test. */
static void
walk_covered_rows(const r3d_span_target_t* target, const fill_t* f, uint32_t row[ATTRIBUTES], int y0, int y1,
                  r3d_span_walk_edge_t* left_edge, r3d_span_walk_edge_t* right_edge, unsigned coverage) {
    walk_rows_of(target, f, row, y0, y1, left_edge, right_edge, false, true, coverage);
}

/* Every writer of the target over one span. */
static void
write_span(const r3d_span_target_t* target, int y, int x_first, int x_last, int32_t z, int32_t dz) {
    r3d_span_write(target, y, x_first, x_last, z, dz);
}

/* The target's writers over the spans walk_rows() just filled, from the same
 * edges and depth plane, so they see each pixel's depth as it was tested. */
static __attribute__((noinline)) void
writer_rows(const r3d_span_target_t* target, const fill_t* f, uint32_t row[ATTRIBUTES], int y0, int y1,
            r3d_span_walk_edge_t* left, r3d_span_walk_edge_t* right, bool capped) {
    if (f->shading == FILL_FLAT) {
        flat_rows(target, f, y0, y1, left, right, true, true, R3D_SPAN_COVERAGE_OPAQUE);
    } else {
        carried_rows(target, f, row, y0, y1, left, right, 1, true, capped, true, R3D_SPAN_COVERAGE_OPAQUE);
    }
}

typedef struct {
    const r3d_span_vertex_t *v0, *v1, *v2; /* by y */
    int y_first, split, y_end;
    bool long_on_left;
} walk_t;

/* One stretch of rows between two edges, filled, or walked for the
 * target's writers when `writing`. */
static inline __attribute__((always_inline)) void
rows_between(const r3d_span_target_t* target, const fill_t* f, uint32_t row[ATTRIBUTES], int y0, int y1,
             r3d_span_walk_edge_t* long_edge, r3d_span_walk_edge_t* short_edge, bool writing, bool long_on_left,
             bool capped, unsigned coverage) {
    r3d_span_walk_edge_t* left = long_on_left ? long_edge : short_edge;
    r3d_span_walk_edge_t* right = long_on_left ? short_edge : long_edge;
    if (writing) {
        writer_rows(target, f, row, y0, y1, left, right, capped);
    } else if (coverage <= R3D_SPAN_COVERAGE_FULL) {
        walk_covered_rows(target, f, row, y0, y1, left, right, coverage);
    } else if (capped) {
        walk_checked_rows(target, f, row, y0, y1, left, right);
    } else {
        walk_rows(target, f, row, y0, y1, left, right);
    }
}

static inline __attribute__((always_inline)) int
carried_attributes(const fill_t* f, bool writing) {
    if (f->shading == FILL_FLAT || (!writing && r3d_span_stop_after == 2)) {
        return 0;
    }
    return writing || f->shading == FILL_FACE ? 1 : ATTRIBUTES;
}

static inline __attribute__((always_inline)) void
shift_carry(const fill_t* f, uint32_t carry[ATTRIBUTES], int attributes, int columns) {
    for (int k = 0; k < attributes; k++) {
        carry[k] += (uint32_t)f->g->dx[k] * (uint32_t)columns;
    }
}

/* The long edge v0-v2 runs the whole height on one side; the short side is
 * v0-v1 above the split and v1-v2 below it. */
static inline __attribute__((always_inline)) void
walk(const r3d_span_target_t* target, const fill_t* f, const walk_t* w, bool writing, unsigned coverage) {
    const bool capped = f->g->depth_cap != 0;
    r3d_span_walk_edge_t long_edge = r3d_span_walk_edge_at(w->v0, w->v2, w->y_first);
    uint32_t* carry = (uint32_t*)f->g->base;
    const int attributes = carried_attributes(f, writing);
    r3d_span_walk_edge_t short_edge = w->y_first < w->split ? r3d_span_walk_edge_at(w->v0, w->v1, w->y_first)
                                                            : r3d_span_walk_edge_at(w->v1, w->v2, w->y_first);
    int carry_column = w->long_on_left ? long_edge.q : short_edge.q;
    shift_carry(f, carry, attributes, carry_column - f->g->x_origin);
    if (w->y_first < w->split) {
        rows_between(target, f, carry, w->y_first, w->split, &long_edge, &short_edge, writing, w->long_on_left, capped,
                     coverage);
        if (w->split == w->y_end) {
            return;
        }
        carry_column = w->long_on_left ? long_edge.q : short_edge.q;
        short_edge = r3d_span_walk_edge_at(w->v1, w->v2, w->split);
        const int lower_column = w->long_on_left ? long_edge.q : short_edge.q;
        shift_carry(f, carry, attributes, lower_column - carry_column);
    }
    rows_between(target, f, carry, w->split, w->y_end, &long_edge, &short_edge, writing, w->long_on_left, capped,
                 coverage);
}

static inline void
set_flat(fill_t* f, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c) {
    const float third = 1.0F / (float)R3D_SPAN_CORNERS;
    f->flat_z = (uint16_t)(mathf_clamp((a->z + b->z + c->z) * third, 0.0F, 1.0F) * (float)R3D_DEPTH_NEAREST);
    f->flat_color = r3d_span_mean_rgb(a, b, c);
}

static inline int32_t
first_row_value(const gradients_t* g, int k, int y_first, int y_anchor) {
    return (int32_t)(g->base[k] + ((int64_t)(y_first - y_anchor) * g->dy[k]));
}

static inline bool
channel_within_spread(int32_t a, int32_t b, int32_t c, int limit) {
    return r3d_span_max3(a, b, c) - r3d_span_min3(a, b, c) <= limit;
}

static inline bool
colours_within_spread(uint16_t a, uint16_t b, uint16_t c, int limit) {
    a = rgb565_swap(a);
    b = rgb565_swap(b);
    c = rgb565_swap(c);
    return channel_within_spread((int32_t)rgb565_r5(a), (int32_t)rgb565_r5(b), (int32_t)rgb565_r5(c), limit)
           && channel_within_spread((int32_t)rgb565_g6(a), (int32_t)rgb565_g6(b), (int32_t)rgb565_g6(c), limit)
           && channel_within_spread((int32_t)rgb565_b5(a), (int32_t)rgb565_b5(b), (int32_t)rgb565_b5(c), limit);
}

const r3d_span_small_fill_t r3d_span_small_fill_default = {
    .ceiling = SMALL_FILL_CEILING_SMOOTH,
    .style = SMALL_FILL_FLAT,
};

void
r3d_span_small_fill_resolve(r3d_span_small_fill_t* resolved, render_small_fill_settings_t fill) {
    fill.ceiling = mathi_clamp(fill.ceiling, 0, SMALL_FILL_CEILING_MAX);
    fill.gate = mathi_clamp(fill.gate, 0, SMALL_FILL_GATE_MAX);
    resolved->ceiling = (uint8_t)fill.ceiling;
    resolved->style = (uint8_t)mathi_clamp(fill.style, 0, SMALL_FILL_STYLE_COUNT - 1);
    const int intervals = fill.ceiling - (SMALL_MAX_SIDE + 1);
    for (int side = SMALL_MAX_SIDE + 1; side <= fill.ceiling; side++) {
        const int offset = side - (SMALL_MAX_SIDE + 1);
        const int spread = fill.gate == 0 ? SMALL_SPREAD_OFF
                           : intervals == 0
                               ? fill.gate
                               : SMALL_SPREAD_OFF + (((fill.gate - SMALL_SPREAD_OFF) * offset) / intervals);
        resolved->spread[side] = (uint8_t)spread;
    }
}

/* Colour conversion stays in flash; the side and gate checks stay on the draw path. */
static __attribute__((noinline)) bool
small_colours_within_spread(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c,
                            int spread) {
    return colours_within_spread(r3d_span_pack_rgb(a->r, a->g, a->b), r3d_span_pack_rgb(b->r, b->g, b->b),
                                 r3d_span_pack_rgb(c->r, c->g, c->b), spread);
}

/* Negative selects plane shading; otherwise the result names a style kernel. */
static inline __attribute__((always_inline)) int
select_small(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c, recti_t centres,
             bool solid, const r3d_span_small_fill_t* small_fill) {
    const int side = mathi_max(centres.w, centres.h);
    if (side > small_fill->ceiling) {
        return SMALL_FILL_WALK;
    }
    if (solid) {
        return SMALL_FILL_FLAT;
    }
    if (side <= SMALL_MAX_SIDE) {
        return SMALL_FILL_FLAT;
    }
    const int spread = small_fill->spread[side];
    if (spread != SMALL_SPREAD_OFF && !small_colours_within_spread(a, b, c, spread)) {
        return SMALL_FILL_WALK;
    }
    return small_fill->style;
}

static inline __attribute__((always_inline)) bool
small_visible(const r3d_span_edge_t edges[R3D_SPAN_CORNERS], const r3d_span_row_t* row, int x, uint16_t depth) {
    const int32_t cx = (x << R3D_SUBPIXEL_SHIFT) + R3D_SPAN_HALF_PIXEL;
    return (r3d_span_side(&edges[0], cx, row->centre) | r3d_span_side(&edges[1], cx, row->centre)
            | r3d_span_side(&edges[2], cx, row->centre))
               >= 0
           && depth > row->depth[x];
}

/* Pineda 1988 [32]: test pixel centres against three edge functions. */
static inline __attribute__((always_inline)) void
fill_small_rows(const r3d_span_target_t* target, const r3d_span_edge_t edges[R3D_SPAN_CORNERS], recti_t box, uint16_t z,
                uint16_t color, const rgb565_mix_toward_t* mix, uint16_t over_clear) {
    R3D_PATH_ADD_IN_CURVES(curve_rows, box.h);
    for (int y = box.y; y < recti_bottom(box); y++) {
        const r3d_span_row_t row = r3d_span_row(target, y);
        for (int x = box.x, end = recti_right(box); x < end; x++) {
            if (small_visible(edges, &row, x, z)) {
                if (mix != NULL) {
                    mixed_pixel(&row.depth[x], &row.color[x], z, mix, over_clear);
                } else {
                    solid_pixel(&row.depth[x], &row.color[x], z, color);
                }
            }
        }
    }
}

/* Keep small-triangle temporaries off the row-walk call chain. */
static inline __attribute__((always_inline)) void
fill_small_of(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
              const r3d_span_vertex_t* c, bool positive, recti_t box, uint32_t face, unsigned coverage) {
    fill_t f;
    set_flat(&f, a, b, c);
    if (face != R3D_SPAN_FACE_NONE) {
        f.flat_color = (uint16_t)face;
    }
    if (r3d_span_stop_after != 0) {
        return;
    }
    const r3d_span_vertex_t* p = positive ? b : c;
    const r3d_span_vertex_t* q = positive ? c : b;
    const r3d_span_edge_t e[R3D_SPAN_CORNERS] = {r3d_span_edge(a, p), r3d_span_edge(p, q), r3d_span_edge(q, a)};
    const bool covered = coverage <= R3D_SPAN_COVERAGE_FULL;
    const rgb565_mix_toward_t mix =
        covered ? rgb565be_mix_toward(f.flat_color, (uint8_t)coverage) : (rgb565_mix_toward_t){0};
    const uint16_t over_clear = covered ? rgb565be_mix_onto(target->clear, &mix) : 0;
    fill_small_rows(target, e, box, f.flat_z, f.flat_color, covered ? &mix : NULL, over_clear);
}

static __attribute__((noinline)) void
fill_small(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
           const r3d_span_vertex_t* c, bool positive, recti_t box, uint32_t face) {
    R3D_PATH_HIT(small_flat);
    fill_small_of(target, a, b, c, positive, box, face, R3D_SPAN_COVERAGE_OPAQUE);
}

static __attribute__((noinline)) void
fill_small_covered(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                   const r3d_span_vertex_t* c, bool positive, recti_t box, uint32_t face, unsigned coverage) {
    fill_small_of(target, a, b, c, positive, box, face, coverage);
}

/* A shared channel step preserves hue; mixed endpoints may have no safe step. */
static inline uint16_t
small_grain_shade(uint16_t color) {
    const uint16_t native = rgb565_swap(color);
    const int r = (int)rgb565_r5(native);
    const int g = (int)rgb565_g6(native);
    const int b = (int)rgb565_b5(native);
    const bool lighter =
        r < SMALL_GRAIN_RB_MAX && g <= (int)RGB565_G6_MAX - SMALL_GRAIN_GREEN_STEP && b < SMALL_GRAIN_RB_MAX;
    const bool darker = r > 0 && g >= SMALL_GRAIN_GREEN_STEP && b > 0;
    const bool dark_half = ((SMALL_GRAIN_GREEN_STEP * (r + b)) + g) < SMALL_GRAIN_MIDPOINT;
    const int step = dark_half ? (lighter ? 1 : darker ? -1 : 0) : (darker ? -1 : lighter ? 1 : 0);
    return rgb565be_pack((uint8_t)(r + step), (uint8_t)(g + (SMALL_GRAIN_GREEN_STEP * step)), (uint8_t)(b + step));
}

static inline __attribute__((always_inline)) void
small_store(const r3d_span_edge_t edges[R3D_SPAN_CORNERS], const r3d_span_row_t* row, int x, uint16_t depth,
            uint16_t color) {
    if (small_visible(edges, row, x, depth)) {
        row->depth[x] = depth;
        row->color[x] = color;
    }
}

static __attribute__((noinline)) void
fill_small_grain(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                 const r3d_span_vertex_t* c, bool positive, recti_t box) {
    R3D_PATH_HIT(small_grain);
    fill_t f;
    set_flat(&f, a, b, c);
    const uint16_t shade = small_grain_shade(f.flat_color);
    if (r3d_span_stop_after != 0) {
        return;
    }
    const r3d_span_edge_t edges[R3D_SPAN_CORNERS] = {r3d_span_edge(a, positive ? b : c),
                                                     r3d_span_edge(positive ? b : c, positive ? c : b),
                                                     r3d_span_edge(positive ? c : b, a)};
    for (int y = box.y; y < recti_bottom(box); y++) {
        const r3d_span_row_t row = r3d_span_row(target, y);
        const uint16_t first = ((box.x ^ y) & 1) == 0 ? f.flat_color : shade;
        const uint16_t second = ((box.x ^ y) & 1) == 0 ? shade : f.flat_color;
        int x = box.x;
        const int end = recti_right(box);
        for (; x + 1 < end; x += SMALL_GRAIN_PAIR) {
            small_store(edges, &row, x, f.flat_z, first);
            small_store(edges, &row, x + 1, f.flat_z, second);
        }
        if (x < end) {
            small_store(edges, &row, x, f.flat_z, first);
        }
    }
}

static inline __attribute__((always_inline)) uint16_t
small_dither_pick(const uint16_t colors[R3D_SPAN_CORNERS], uint16_t flat, int32_t threshold, int32_t s0, int32_t s1,
                  int32_t s2) {
    if (s0 == s1 && s1 == s2) {
        return flat;
    }
    return colors[threshold < s0 ? 0 : threshold < s0 + s1 ? 1 : 2];
}

/* Barycentric ordered picks share the screen-anchored graphics pattern. */
static __attribute__((noinline)) bool
fill_small_dither(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                  const r3d_span_vertex_t* c, bool positive, recti_t box) {
    const uint16_t colors[R3D_SPAN_CORNERS] = {r3d_span_pack_rgb(a->r, a->g, a->b), r3d_span_pack_rgb(b->r, b->g, b->b),
                                               r3d_span_pack_rgb(c->r, c->g, c->b)};
    if (colors[0] == colors[1] && colors[1] == colors[2]) {
        return true;
    }
    R3D_PATH_HIT(small_dither);
    const r3d_span_vertex_t* p = positive ? b : c;
    const r3d_span_vertex_t* q = positive ? c : b;
    const r3d_span_edge_t edges[R3D_SPAN_CORNERS] = {r3d_span_edge(a, p), r3d_span_edge(p, q), r3d_span_edge(q, a)};
    const uint16_t picks[R3D_SPAN_CORNERS] = {colors[positive ? 2 : 1], colors[0], colors[positive ? 1 : 2]};
    const int32_t total = r3d_span_side(&edges[0], a->x, a->y) + r3d_span_side(&edges[1], a->x, a->y)
                          + r3d_span_side(&edges[2], a->x, a->y);
    fill_t f;
    set_flat(&f, a, b, c);
    if (r3d_span_stop_after != 0) {
        return false;
    }
    for (int y = box.y; y < recti_bottom(box); y++) {
        const r3d_span_row_t row = r3d_span_row(target, y);
        const uint8_t* pattern = bayer4x4[y & SMALL_DITHER_MASK];
        for (int x = box.x; x < recti_right(box); x++) {
            const int32_t cx = (x << R3D_SUBPIXEL_SHIFT) + R3D_SPAN_HALF_PIXEL;
            const int32_t s0 = r3d_span_side(&edges[0], cx, row.centre);
            const int32_t s1 = r3d_span_side(&edges[1], cx, row.centre);
            const int32_t s2 = r3d_span_side(&edges[2], cx, row.centre);
            if ((s0 | s1 | s2) >= 0 && f.flat_z > row.depth[x]) {
                const int32_t threshold = (total * (2 * pattern[x & SMALL_DITHER_MASK] + 1)) >> SMALL_DITHER_SHIFT;
                row.depth[x] = f.flat_z;
                row.color[x] = small_dither_pick(picks, f.flat_color, threshold, s0, s1, s2);
            }
        }
    }
    return false;
}

static __attribute__((noinline)) void
fill_small_styled(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                  const r3d_span_vertex_t* c, bool positive, recti_t box, int style) {
    if (style == SMALL_FILL_GRAIN) {
        fill_small_grain(target, a, b, c, positive, box);
    } else if (fill_small_dither(target, a, b, c, positive, box)) {
        fill_small(target, a, b, c, positive, box, R3D_SPAN_FACE_NONE);
    }
}

/* A span runs from its clamped start to its end, both values of the plane
 * at centres in `box`, so the largest corner bounds it; a start clamped up
 * from below zero lifts the span by at most the lowest corner's shortfall.
 * The corners lie past where the walk steps, so the sums need 64 bits. */
int32_t
r3d_span_plane_bound(int32_t top, int32_t dx, int32_t dy, recti_t box) {
    int64_t low;
    int64_t high;
    plane_limits(top, dx, dy, box, &low, &high);
    const int64_t lifted = high - (low < 0 ? low : 0);
    return (int32_t)((lifted < value_max[0] ? lifted : value_max[0]) >> R3D_DEPTH_SHIFT);
}

bool
r3d_span_plane_in_range(int32_t top, int32_t dx, int32_t dy, int32_t max, recti_t box) {
    int64_t low;
    int64_t high;
    plane_limits(top, dx, dy, box, &low, &high);
    return low >= 0 && high <= max;
}

RENDER_IRAM_ATTR bool
r3d_span_hidden(const r3d_span_target_t* target, int32_t bound, recti_t box) {
    for (int y = box.y; y < recti_bottom(box); y++) {
        const uint16_t* depth = gfx_target_depth(&target->rows, y);
        for (int x = box.x, end = recti_right(box); x < end; x++) {
            if (depth[x] < bound) {
                return false;
            }
        }
    }
    return true;
}

static bool
colour_steps_zero(const gradients_t* g) {
    return (g->dx[1] | g->dy[1] | g->dx[2] | g->dy[2] | g->dx[3] | g->dy[3]) == 0;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
bool
r3d_span_uniform(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c) {
    const r3d_span_extent_t e = r3d_span_extent_limits(a, b, c, flat_max_rows, flat_max_width);
    r3d_span_frame_t p;
    gradients_t g = {0};
    if (!r3d_span_frame_of(a, b, c, e.centres.x, e.centres.y, &p)) {
        return true;
    }
    colour_gradients(&p, a, b, c, &g);
    return colour_steps_zero(&g);
}
#endif

/* The colour planes, unless a face colour stands in for them, and whether
 * every plane stays in range across the box so spans need no clamp. */
static void
set_up_planes(fill_t* f, const r3d_span_vertex_t* const v[R3D_SPAN_CORNERS], const r3d_span_frame_t* p, recti_t box,
              int y_anchor, gradients_t* g) {
    g->in_range = r3d_span_plane_in_range(g->base[0], g->dx[0], g->dy[0], value_max[0], box);
    if (f->shading == FILL_FACE) {
        return;
    }
    colour_gradients(p, v[0], v[1], v[2], g);
    /* Zero colour steps give every filled pixel the same base value. */
    if (colour_steps_zero(g)) {
        f->shading = FILL_FACE;
        f->flat_color =
            r3d_span_pack(mathi_clamp(g->base[1], 0, value_max[1]), mathi_clamp(g->base[2], 0, value_max[2]),
                          mathi_clamp(g->base[3], 0, value_max[3]));
        return;
    }
    for (int k = 1; k < ATTRIBUTES; k++) {
        g->base[k] = first_row_value(g, k, box.y, y_anchor);
        g->in_range = g->in_range && r3d_span_plane_in_range(g->base[k], g->dx[k], g->dy[k], value_max[k], box);
    }
}

/* The depth plane first, then the colour planes only for a triangle not
 * already hidden; false when it would write nothing. Setup temporaries
 * must leave the stack before the row walk. */
static __attribute__((noinline)) bool
set_up_fill(const r3d_span_target_t* target, const r3d_span_vertex_t* const v[R3D_SPAN_CORNERS], recti_t box,
            int y_anchor, uint32_t face, fill_t* f, gradients_t* g) {
    r3d_span_frame_t p;
    g->x_origin = box.x;
    if (f->shading == FILL_FLAT) {
        p = (r3d_span_frame_t){0};
        set_flat(f, v[0], v[1], v[2]);
    } else if (r3d_span_frame_of(v[0], v[1], v[2], box.x, y_anchor, &p)) {
        gradient(&p, v[0]->z, v[1]->z, v[2]->z, DEPTH_SCALE, 0, g);
        g->base[0] = first_row_value(g, 0, box.y, y_anchor);
    } else {
        return false;
    }
    if (face != R3D_SPAN_FACE_NONE) {
        f->flat_color = (uint16_t)face;
    }
    const int32_t bound =
        f->shading == FILL_FLAT ? f->flat_z : r3d_span_plane_bound(g->base[0], g->dx[0], g->dy[0], box);
    if (r3d_span_hidden(target, bound, box)) {
        return false;
    }
    if (f->shading != FILL_FLAT) {
        set_up_planes(f, v, &p, box, y_anchor, g);
    }
    return true;
}

/* Keep vertex-limit work outside the ordinary fill setup. */
static RENDER_SKIP_ATTR bool
set_up_capped_fill(const r3d_span_target_t* target, const r3d_span_vertex_t* const v[R3D_SPAN_CORNERS], recti_t box,
                   int y_anchor, uint32_t face, fill_t* f, gradients_t* g) {
    if (!set_up_fill(target, v, box, y_anchor, face, f, g)) {
        return false;
    }
    if (f->shading != FILL_FLAT) {
        cap_depth(v[0], v[1], v[2], box, g);
    }
    return true;
}

/* `box` with its left side as a whole draw has it. A triangle a narrowed window cuts on the left
 * is set up over all its columns, so its planes round as they do uncut, and
 * takes the walk that starts at the window. */
static inline __attribute__((always_inline)) recti_t
uncut_box(recti_t box, recti_t centres, gradients_t* g) {
    const int left = mathi_max(centres.x, 0);
    if (box.x != left) {
        R3D_PATH_HIT(cut_left);
        g->depth_cap = R3D_DEPTH_NEAREST;
        return (recti_t){left, box.y, recti_right(box) - left, box.h};
    }
    return box;
}

static inline __attribute__((always_inline)) void
triangle_of(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
            const r3d_span_vertex_t* c, uint32_t face, bool capped, unsigned coverage) {
    const r3d_span_extent_t e = r3d_span_extent_limits(a, b, c, flat_max_rows, flat_max_width);
    recti_t box = r3d_span_window_box(target, e.centres);
    if (recti_is_empty(box)) {
        return; /* no pixel centre inside this window */
    }
    const int32_t area2 = r3d_span_area2(a, b, c);
    if (area2 == 0) {
        return;
    }

    const int style = select_small(a, b, c, e.centres, face != R3D_SPAN_FACE_NONE, target->small_fill);
    if (style != SMALL_FILL_WALK) {
        FRAME_LAP_UNLESS("r3d.draw.fill", R3D_CURVE_FILL_LAP);
        if (style == SMALL_FILL_GRAIN || style == SMALL_FILL_DITHER) {
            fill_small_styled(target, a, b, c, area2 > 0, box, style);
        } else if (coverage <= R3D_SPAN_COVERAGE_FULL) {
            fill_small_covered(target, a, b, c, area2 > 0, box, face, coverage);
        } else {
            fill_small(target, a, b, c, area2 > 0, box, face);
        }
        return;
    }

    fill_t f = {e.flat                       ? FILL_FLAT
                : face != R3D_SPAN_FACE_NONE ? FILL_FACE
                                             : FILL_GOURAUD,
                0, 0, NULL, r3d_span_end_column(target) - 1};
    /* Float rounding must be independent of the window's edges. */
    const int y_anchor = r3d_span_plane_anchor(e.centres.y, gfx_target_end_row(&target->rows));
    gradients_t g = {0};
    f.g = &g;
    box = uncut_box(box, e.centres, &g);
    if (!(capped ? set_up_capped_fill : set_up_fill)(
            target, (const r3d_span_vertex_t* const[R3D_SPAN_CORNERS]){a, b, c}, box, y_anchor, face, &f, &g)) {
        return;
    }
    if (r3d_span_stop_after == 1) {
        return;
    }
    const r3d_span_vertex_t* v0 = a;
    const r3d_span_vertex_t* v1 = b;
    const r3d_span_vertex_t* v2 = c;
    const bool odd = r3d_span_sort_by_y(&v0, &v1, &v2);
    /* v1 lies right of the long edge v0-v2 when v0-v1-v2 winds positive. */
    const walk_t w = {v0,
                      v1,
                      v2,
                      box.y,
                      mathi_clamp(r3d_span_first_centre(v1->y), box.y, recti_bottom(box)),
                      recti_bottom(box),
                      (area2 > 0) != odd};
    FRAME_LAP_UNLESS("r3d.draw.fill", R3D_CURVE_FILL_LAP);
    walk(target, &f, &w, false, coverage);
}

static RENDER_IRAM_ATTR void
r3d_span_triangle_impl(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                       const r3d_span_vertex_t* c, uint32_t face) {
    triangle_of(target, a, b, c, face, false, R3D_SPAN_COVERAGE_OPAQUE);
}

/* The fill of a view that skips hidden clusters, its depth capped. Noinline:
 * an inlined copy would land in its flash wrapper r3d_span_capped_triangle,
 * outside IRAM. */
static RENDER_SKIP_ATTR __attribute__((noinline)) void
r3d_span_capped_triangle_impl(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                              const r3d_span_vertex_t* c, uint32_t face) {
    triangle_of(target, a, b, c, face, true, R3D_SPAN_COVERAGE_OPAQUE);
}

/* The fill's own setup, depth plane only: the same path, box, plane and
 * edges, so each writer sees the depth each pixel was tested with. Not
 * skipped when hidden: the fill has already written its depth. */
static inline __attribute__((always_inline)) void
triangle_write_of(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                  const r3d_span_vertex_t* c, bool solid, bool capped) {
    const r3d_span_vertex_t* v0 = a;
    const r3d_span_vertex_t* v1 = b;
    const r3d_span_vertex_t* v2 = c;
    const bool odd = r3d_span_sort_by_y(&v0, &v1, &v2);
    const r3d_span_extent_t e = r3d_span_extent_limits(a, b, c, flat_max_rows, flat_max_width);
    recti_t box = r3d_span_window_box(target, e.centres);
    const int32_t area2 = r3d_span_area2(a, b, c);
    if (recti_is_empty(box) || area2 == 0) {
        return;
    }
    /* FILL_FACE selects a depth carry here; writers do not read face colour. */
    fill_t f = {e.flat ? FILL_FLAT : FILL_FACE, 0, 0, NULL, r3d_span_end_column(target) - 1};
    if (select_small(a, b, c, e.centres, solid, target->small_fill) != SMALL_FILL_WALK) {
        set_flat(&f, a, b, c);
        for (int y = box.y; y < recti_bottom(box); y++) {
            write_span(target, y, box.x, recti_right(box) - 1, (int32_t)f.flat_z << R3D_DEPTH_SHIFT, 0);
        }
        return;
    }
    const int y_anchor = r3d_span_plane_anchor(e.centres.y, gfx_target_end_row(&target->rows));
    gradients_t g = {0};
    r3d_span_frame_t p;
    f.g = &g;
    box = uncut_box(box, e.centres, &g);
    g.x_origin = box.x;
    if (f.shading == FILL_FLAT) {
        set_flat(&f, a, b, c);
    } else if (r3d_span_frame_of(a, b, c, box.x, y_anchor, &p)) {
        gradient(&p, a->z, b->z, c->z, DEPTH_SCALE, 0, &g);
        g.base[0] = first_row_value(&g, 0, box.y, y_anchor);
        g.in_range = r3d_span_plane_in_range(g.base[0], g.dx[0], g.dy[0], value_max[0], box);
        if (capped) {
            cap_depth(a, b, c, box, &g);
        }
    } else {
        return;
    }
    const walk_t w = {v0,
                      v1,
                      v2,
                      box.y,
                      mathi_clamp(r3d_span_first_centre(v1->y), box.y, recti_bottom(box)),
                      recti_bottom(box),
                      (area2 > 0) != odd};
    walk(target, &f, &w, true, R3D_SPAN_COVERAGE_OPAQUE);
}

void
r3d_span_triangle_write(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                        const r3d_span_vertex_t* c, bool solid) {
    if (target->skip_hidden) {
        triangle_write_of(target, a, b, c, solid, true);
    } else {
        triangle_write_of(target, a, b, c, solid, false);
    }
}

void
r3d_span_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                  const r3d_span_vertex_t* c) {
    r3d_span_triangle_impl(target, a, b, c, R3D_SPAN_FACE_NONE);
}

void
r3d_span_triangle_solid(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                        const r3d_span_vertex_t* c, uint16_t color) {
    r3d_span_triangle_impl(target, a, b, c, color);
}

void
r3d_span_capped_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                         const r3d_span_vertex_t* c, uint32_t face) {
    r3d_span_capped_triangle_impl(target, a, b, c, face);
}

void
r3d_span_triangle_mean(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                       const r3d_span_vertex_t* c) {
    const uint16_t face = r3d_span_mean_rgb(a, b, c);
    if (target->skip_hidden) {
        r3d_span_capped_triangle_impl(target, a, b, c, face);
    } else {
        r3d_span_triangle_impl(target, a, b, c, face);
    }
    if (target->writer_count != 0) {
        r3d_span_triangle_write(target, a, b, c, true);
    }
}

void
r3d_span_triangle_cover(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                        const r3d_span_vertex_t* c, uint16_t color, unsigned coverage) {
    if (coverage > R3D_SPAN_COVERAGE_FULL) {
        coverage = R3D_SPAN_COVERAGE_FULL;
    }
    triangle_of(target, a, b, c, color, false, coverage);
}

/* The fraction bits of a line's minor axis, in subpixels: a 1/65536-subpixel step keeps a picture-long line within a
 * pixel of its end. */
#define LINE_FRACTION_BITS 16
#define LINE_PIXEL_SHIFT   (LINE_FRACTION_BITS + R3D_SUBPIXEL_SHIFT)
/* A landscape picture is as wide as the panel is tall. */
_Static_assert(((int64_t)GFX_HEIGHT + 1) << LINE_PIXEL_SHIFT <= INT32_MAX, "a line's fixed-point position fits int32");

static inline __attribute__((always_inline)) void
line_pixel(r3d_span_row_t* row, int width, ptrdiff_t pitch, int* previous_y, int32_t minor, int32_t depth,
           uint16_t color, const rgb565_mix_toward_t* mix, uint16_t over_clear, bool columns) {
    const int pixel = minor >> LINE_PIXEL_SHIFT;
    R3D_PATH_ADD_IN_CURVES(curve_line_pixels, 1);
    int x = pixel;
    if (columns) {
        const ptrdiff_t offset = (pixel - *previous_y) * pitch;
        row->depth += offset;
        row->color += offset;
        *previous_y = pixel;
        x = 0;
    } else if ((unsigned)x >= (unsigned)width) {
        return;
    }
    const uint16_t z = (uint16_t)(depth >> R3D_DEPTH_SHIFT);
    if (mix != NULL) {
        mixed_pixel(&row->depth[x], &row->color[x], z, mix, over_clear);
    } else {
        solid_pixel(&row->depth[x], &row->color[x], z, color);
    }
}

/* First column at or beyond an edge in the direction of the walk. A falling line crosses below the edge. */
static inline __attribute__((always_inline)) int
line_column_cut(int first, int end, int32_t start, int32_t length, int32_t base, int32_t slope, int band_edge) {
    const int32_t edge = band_edge << LINE_PIXEL_SHIFT;
    const int32_t distance = slope < 0 ? base - (edge - 1) : edge - base;
    const int32_t step = slope < 0 ? -slope : slope;
    if (distance <= 0) {
        return first;
    }
    if (distance > step * length) {
        return end;
    }
    const int32_t t = 1 + ((distance - 1) / step);
    return mathi_clamp(r3d_span_first_centre(start + t), first, end);
}

static inline __attribute__((always_inline)) void
line_fill(const r3d_span_target_t* target, int first, int last, int32_t start, int32_t length, int32_t base,
          int32_t slope, int32_t z0, int32_t z_slope, uint16_t color, const rgb565_mix_toward_t* mix, bool columns) {
    const ptrdiff_t pitch = (ptrdiff_t)(target->rows.attachment[GFX_ATTACHMENT_COLOR].pitch / sizeof(uint16_t));
    const ptrdiff_t advance = columns ? 1 : pitch;
    const int left = r3d_span_first_column(target);
    const int width = r3d_span_end_column(target) - left;
    const uint16_t over_clear = mix != NULL ? rgb565be_mix_onto(target->clear, mix) : 0;
    int32_t t = (first * R3D_SUBPIXEL) + R3D_SPAN_HALF_PIXEL - start;
    const int32_t last_t = mathi_clamp(t + ((last - first) * R3D_SUBPIXEL), 0, length);
    int y = columns ? (base + (slope * mathi_clamp(t, 0, length))) >> LINE_PIXEL_SHIFT : first;
    r3d_span_row_t row = r3d_span_row(target, y);
    const int origin = columns ? first : left;
    row.depth += origin;
    row.color += origin;
    if (!columns) {
        base -= left << LINE_PIXEL_SHIFT;
    }

    /* Only the two endpoint centres can lie outside the segment. */
    if (t < 0 && first < last) {
        line_pixel(&row, width, pitch, &y, base, z0, color, mix, over_clear, columns);
        first++;
        row.depth += advance;
        row.color += advance;
        t += R3D_SUBPIXEL;
    }
    if (first < last) {
        uint32_t minor = (uint32_t)(base + (slope * t));
        uint32_t depth = (uint32_t)(z0 + (z_slope * t));
        const uint32_t dminor = (uint32_t)slope * R3D_SUBPIXEL;
        const uint32_t dz = (uint32_t)z_slope * R3D_SUBPIXEL;
        for (int major = first; major < last; major++) {
            line_pixel(&row, width, pitch, &y, (int32_t)minor, (int32_t)depth, color, mix, over_clear, columns);
            row.depth += advance;
            row.color += advance;
            minor += dminor;
            depth += dz;
        }
    }
    line_pixel(&row, width, pitch, &y, base + (slope * last_t), z0 + (z_slope * last_t), color, mix, over_clear,
               columns);
}

static inline __attribute__((always_inline)) int32_t
line_axis(const r3d_span_ribbon_vertex_t* vertex, bool x_axis) {
    return x_axis ? vertex->x : vertex->y;
}

static inline __attribute__((always_inline)) int32_t
line_depth_slope(const r3d_span_ribbon_vertex_t* end, int32_t z0, int32_t length) {
    return length > 0 ? ((int32_t)(end->z * DEPTH_SCALE) - z0) / length : 0;
}

static inline __attribute__((always_inline)) void
line_walk(const r3d_span_target_t* target, const r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS], uint16_t color,
          unsigned coverage, bool columns) {
    const bool forward = line_axis(&ends[0], columns) <= line_axis(&ends[1], columns);
    const r3d_span_ribbon_vertex_t* a = &ends[forward ? 0 : 1];
    const r3d_span_ribbon_vertex_t* b = &ends[forward ? 1 : 0];
    const int32_t start = line_axis(a, columns);
    const int32_t stop = line_axis(b, columns);
    const int top = target->rows.first_row;
    const int bottom = gfx_target_end_row(&target->rows);
    int first =
        mathi_max(r3d_span_first_centre(start - R3D_SPAN_HALF_PIXEL), columns ? r3d_span_first_column(target) : top);
    int end =
        mathi_min(r3d_span_first_centre(stop + R3D_SPAN_HALF_PIXEL), columns ? r3d_span_end_column(target) : bottom);
    if (first >= end) {
        return;
    }

    const int32_t length = stop - start;
    const int32_t minor_start = line_axis(a, !columns);
    const int32_t minor_stop = line_axis(b, !columns);
    const int32_t base = minor_start * (1 << LINE_FRACTION_BITS);
    const int32_t slope = length > 0 ? ((minor_stop - minor_start) * (1 << LINE_FRACTION_BITS)) / length : 0;
    if (columns) {
        const int low = slope < 0 ? bottom : top;
        const int high = slope < 0 ? top : bottom;
        first = line_column_cut(first, end, start, length, base, slope, low);
        end = line_column_cut(first, end, start, length, base, slope, high);
        if (first >= end) {
            return;
        }
    }

    const int32_t z0 = (int32_t)(a->z * DEPTH_SCALE);
    const int32_t z_slope = line_depth_slope(b, z0, length);
    if (coverage <= R3D_SPAN_COVERAGE_FULL) {
        const rgb565_mix_toward_t mix = rgb565be_mix_toward(color, (uint8_t)coverage);
        line_fill(target, first, end - 1, start, length, base, slope, z0, z_slope, color, &mix, columns);
    } else {
        line_fill(target, first, end - 1, start, length, base, slope, z0, z_slope, color, NULL, columns);
    }
}

void
r3d_span_line(const r3d_span_target_t* target, const r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS], uint16_t color,
              unsigned coverage, bool columns) {
    if (r3d_span_stop_after != 0) {
        return;
    }
    if (columns) {
        line_walk(target, ends, color, coverage, true);
    } else {
        line_walk(target, ends, color, coverage, false);
    }
}
