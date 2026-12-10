#include "render/curve/r3d_curve_draw.h"
#include "render/curve/r3d_curve_lod.h"

#include <limits.h>
#include <math.h>
#include <string.h>
#include "core/memory.h"
#include "image/pixel/rgb565.h"
#include "math/scalar/mathf.h"
#include "render/path/r3d_path.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_span.h"
#include "render/r3d_span_internal.h"

R3D_PATH(curve_projection_divisions, "curve.projection_divisions");
R3D_PATH(curve_screen_clips, "curve.screen_clips");
R3D_PATH(curve_segments_setup, "curve.segments_setup");
R3D_PATH(curve_ribbons, "curve.ribbons");
R3D_PATH(curve_lines, "curve.lines");
R3D_PATH(curve_triangles, "curve.triangles");
R3D_PATH(curve_segments_coalesced, "curve.segments_coalesced");
R3D_PATH(curve_segments_rejected, "curve.segments_rejected");
R3D_PATH(curve_segments_hidden, "curve.segments_hidden");

#define QUAD_CORNERS     R3D_SPAN_RIBBON_CORNERS
#define TRIANGLE_CORNERS 3
#define CLIPPED_CORNERS  R3D_CURVE_CLIPPED_CORNERS

enum { SCREEN_LEFT, SCREEN_RIGHT, SCREEN_TOP, SCREEN_BOTTOM, SCREEN_PLANES };

_Static_assert(CLIPPED_CORNERS == QUAD_CORNERS + SCREEN_PLANES, "one extra corner per clipping plane");
_Static_assert(R3D_SPAN_RANGE <= INT16_MAX, "ribbon positions fit signed subpixels");

#define CURVE_SKIP_PX      1.0F
#define CURVE_SKIP_SQUARED (CURVE_SKIP_PX * CURVE_SKIP_PX)
#define CURVE_HALF         0.5F

/* A knot in lens space; its colour stays packed, the ribbon drawing one mean of its two ends. */
typedef struct {
    vec3f_t point;
    float x, y, inverse_z;
    float radius;
    uint16_t color;
} knot_t;

typedef struct {
    float x, y, z;
} corner_t;

/* Keep the reciprocal and fused screen offsets at each knot's projection site. */
static inline __attribute__((always_inline)) void
project_knot(knot_t* knot, const r3d_lens_t* lens) {
    if (knot->point.z >= lens->project.near_z) {
        R3D_PATH_ADD(curve_projection_divisions, 1);
        knot->inverse_z = mathf_recip(knot->point.z);
        knot->x = fmaf(knot->point.x, knot->inverse_z, lens->project.cx);
        knot->y = fmaf(knot->point.y, knot->inverse_z, lens->project.cy);
    }
}

static knot_t
knot_at(const r3d_curve_knot_t* knot, const r3d_lens_t* lens) {
    knot_t result = {.point = mat4f_apply(&lens->m, (vec3f_t){knot->x, knot->y, knot->z}),
                     .radius = (float)knot->radius,
                     .color = knot->color};
    project_knot(&result, lens);
    return result;
}

/* Keep the fused interpolations and projection together when clipping a near-plane crossing. */
static inline __attribute__((always_inline)) knot_t
knot_between(knot_t a, knot_t b, const r3d_lens_t* lens) {
    const float near = lens->project.near_z;
    const float t = (near - a.point.z) / (b.point.z - a.point.z);
    a.point = vec3f_lerp(a.point, b.point, t);
    a.point.z = near;
    a.radius = mathf_lerp(a.radius, b.radius, t);
    project_knot(&a, lens);
    return a;
}

static float
screen_distance(corner_t v, int plane, const r3d_lens_t* lens) {
    switch (plane) {
        case SCREEN_LEFT: return v.x;
        case SCREEN_RIGHT: return (float)lens->width - v.x;
        case SCREEN_TOP: return v.y;
        default: return (float)lens->height - v.y;
    }
}

static int
clip_plane(const corner_t* vertices, int count, corner_t* next, int plane, const r3d_lens_t* lens) {
    int kept = 0;
    corner_t a = vertices[0];
    float da = screen_distance(a, plane, lens);
    for (int i = 1; i <= count; i++) {
        const corner_t b = vertices[i == count ? 0 : i];
        const float db = screen_distance(b, plane, lens);
        if ((da >= 0) != (db >= 0)) {
            const float t = da / (da - db);
            next[kept++] = (corner_t){mathf_lerp(a.x, b.x, t), mathf_lerp(a.y, b.y, t), mathf_lerp(a.z, b.z, t)};
        }
        if (db >= 0) {
            next[kept++] = b;
        }
        a = b;
        da = db;
    }
    return kept;
}

/* Clip before snapping so near-plane projections stay in the span's coordinate range. */
static __attribute__((noinline)) int
clip_ribbon(corner_t vertices[CLIPPED_CORNERS], const r3d_lens_t* lens) {
    corner_t next[CLIPPED_CORNERS];
    int count = QUAD_CORNERS;
    for (int plane = 0; plane < SCREEN_PLANES; plane += 2) {
        count = clip_plane(vertices, count, next, plane, lens);
        if (count < TRIANGLE_CORNERS) {
            return 0;
        }
        count = clip_plane(next, count, vertices, plane + 1, lens);
        if (count < TRIANGLE_CORNERS) {
            return 0;
        }
    }
    return count;
}

static bool
ribbon_inside(const corner_t corners[QUAD_CORNERS], const r3d_lens_t* lens) {
    for (int i = 0; i < QUAD_CORNERS; i++) {
        const corner_t c = corners[i];
        if (c.x < 0.0F || c.x > (float)lens->width || c.y < 0.0F || c.y > (float)lens->height) {
            return false;
        }
    }
    return true;
}

static bool
clip_near(knot_t* a, knot_t* b, const r3d_lens_t* lens) {
    const float near = lens->project.near_z;
    if (a->point.z < near && b->point.z < near) {
        return false;
    }
    if (a->point.z < near) {
        *a = knot_between(*a, *b, lens);
    }
    if (b->point.z < near) {
        *b = knot_between(*b, *a, lens);
    }
    return true;
}

/* Snaps `count` corners into `out` (past QUAD_CORNERS into `extra`) and boxes their pixel centres, each side
 * widened by `pad` subpixels and kept in the picture's first row and column. */
static bool
snap_ribbon(const corner_t* corners, int count, int pad, r3d_curve_segment_t* out, r3d_span_ribbon_vertex_t* extra) {
    int lo_x = INT_MAX;
    int lo_y = INT_MAX;
    int hi_x = 0;
    int hi_y = 0;
    for (int i = 0; i < count; i++) {
        const corner_t c = corners[i];
        const int16_t x = (int16_t)r3d_span_snap(c.x);
        const int16_t y = (int16_t)r3d_span_snap(c.y);
        r3d_span_ribbon_vertex_t* vertex = i < QUAD_CORNERS ? &out->corners[i] : &extra[i - QUAD_CORNERS];
        *vertex = (r3d_span_ribbon_vertex_t){x, y, c.z};
        lo_x = mathi_min(lo_x, x);
        lo_y = mathi_min(lo_y, y);
        hi_x = mathi_max(hi_x, x);
        hi_y = mathi_max(hi_y, y);
    }
    const recti_t box = r3d_span_centres(mathi_max(lo_x - pad, 0), mathi_max(lo_y - pad, 0), hi_x + pad, hi_y + pad);
    if (recti_is_empty(box)) {
        return false;
    }
    out->left = (uint16_t)box.x;
    out->right = (uint16_t)recti_right(box);
    out->first_row = (uint16_t)box.y;
    out->end_row = (uint16_t)recti_bottom(box);
    out->count = (uint8_t)count;
    out->extra = NULL;
    return true;
}

/* A coverage fraction as the span fill's level: past 1, opaque. */
static uint16_t
coverage_level(float coverage) {
    return coverage < 1.0F ? (uint16_t)(fmaf(coverage, R3D_SPAN_COVERAGE_FULL, CURVE_HALF)) : R3D_SPAN_COVERAGE_OPAQUE;
}

static r3d_span_ribbon_vertex_t*
take_clip_corners(r3d_curve_clip_t* clip, size_t count) {
    if (clip->page == NULL || clip->used + count > R3D_CURVE_CLIP_PAGE_CORNERS) {
        if (*clip->next == NULL) {
            /* The scene scratch allocator may run only on the caller core. */
            r3d_curve_clip_page_t* page = memory_alloc(sizeof(*page), MEMORY_PSRAM);
            if (page == NULL) {
                return NULL;
            }
            page->next = NULL;
            *clip->next = page;
        }
        clip->page = *clip->next;
        clip->next = &clip->page->next;
        clip->used = 0;
    }
    r3d_span_ribbon_vertex_t* corners = clip->page->corners + clip->used;
    clip->used += count;
    return corners;
}

static __attribute__((noinline)) bool
snap_clipped_ribbon(const corner_t corners[QUAD_CORNERS], const r3d_lens_t* lens, r3d_curve_segment_t* out,
                    const r3d_curve_prepare_t* setup) {
    corner_t clipped[CLIPPED_CORNERS];
    for (int i = 0; i < QUAD_CORNERS; i++) {
        clipped[i] = corners[i];
    }
    R3D_PATH_ADD(curve_screen_clips, 1);
    const int count = clip_ribbon(clipped, lens);
    r3d_span_ribbon_vertex_t extra[SCREEN_PLANES];
    if (count < TRIANGLE_CORNERS || !snap_ribbon(clipped, count, 0, out, extra)) {
        return false;
    }
    if (count > QUAD_CORNERS) {
        const size_t extra_count = (size_t)(count - QUAD_CORNERS);
        out->extra = take_clip_corners(setup->clip, extra_count);
        if (out->extra == NULL) {
            if (setup->dropped != NULL) {
                (*setup->dropped)++;
            }
            return false;
        }
        memcpy(out->extra, extra, extra_count * sizeof(*extra));
    }
    return true;
}

static void
ribbon_corners(const knot_t* a, const knot_t* b, float length_squared, float ah, float bh, float az, float bz,
               corner_t corners[QUAD_CORNERS]) {
    const bool end_on = length_squared < CURVE_SKIP_SQUARED;
    float ux = 1.0F;
    float uy = 0.0F;
    float ex = a->x;
    float ey = a->y;
    if (end_on) {
        /* Both ends on one pixel: one square as wide as the wider end, at the nearer end's depth. */
        ah = bh = mathf_max(ah, bh);
        az = bz = mathf_max(az, bz);
    } else {
        const float inverse_length = mathf_rsqrt_approx(length_squared);
        ux = (b->x - a->x) * inverse_length;
        uy = (b->y - a->y) * inverse_length;
        ex = b->x;
        ey = b->y;
    }
    const float ax = fmaf(-ux, ah, a->x);
    const float ay = fmaf(-uy, ah, a->y);
    const float bx = fmaf(ux, bh, ex);
    const float by = fmaf(uy, bh, ey);
    corners[0] = (corner_t){fmaf(-uy, ah, ax), fmaf(ux, ah, ay), az};
    corners[1] = (corner_t){fmaf(uy, ah, ax), fmaf(-ux, ah, ay), az};
    corners[2] = (corner_t){fmaf(uy, bh, bx), fmaf(-ux, bh, by), bz};
    corners[3] = (corner_t){fmaf(-uy, bh, bx), fmaf(ux, bh, by), bz};
}

static inline float
projected_length_squared(const knot_t* a, const knot_t* b) {
    const float dx = b->x - a->x;
    const float dy = b->y - a->y;
    return vec2f_dot((vec2f_t){dx, dy}, (vec2f_t){dx, dy});
}

/* The part of a->b inside the picture, as parameters along it (Liang and Barsky 1984); false when none is. */
static bool
clip_line(const knot_t* a, const knot_t* b, const r3d_lens_t* lens, float* t0, float* t1) {
    *t0 = 0.0F;
    *t1 = 1.0F;
    const float width = (float)lens->width;
    const float height = (float)lens->height;
    if (a->x >= 0.0F && a->x <= width && a->y >= 0.0F && a->y <= height && b->x >= 0.0F && b->x <= width && b->y >= 0.0F
        && b->y <= height) {
        return true;
    }
    const float dx = b->x - a->x;
    const float dy = b->y - a->y;
    const float p[SCREEN_PLANES] = {-dx, dx, -dy, dy};
    const float q[SCREEN_PLANES] = {a->x, width - a->x, a->y, height - a->y};
    for (int i = 0; i < SCREEN_PLANES; i++) {
        if (p[i] == 0.0F) {
            if (q[i] < 0.0F) {
                return false;
            }
            continue;
        }
        const float r = q[i] / p[i];
        if (p[i] < 0.0F) {
            *t0 = mathf_max(*t0, r);
        } else {
            *t1 = mathf_min(*t1, r);
        }
    }
    return *t0 <= *t1;
}

/* A segment both of whose ends are at most R3D_CURVE_MIN_WIDTH_PX wide, as the one-pixel line between them: its
 * coverage is the ribbon's times length over height, the ink the ribbon's 1 / cos pixels a row held. */
static bool
line_segment(const knot_t* a, const knot_t* b, float az, float bz, float ink, const r3d_lens_t* lens,
             r3d_curve_segment_t* out) {
    float t0 = 0.0F;
    float t1 = 1.0F;
    if (!clip_line(a, b, lens, &t0, &t1)) {
        return false;
    }
    const float dx = b->x - a->x;
    const float dy = b->y - a->y;
    const float coverage = ink * vec2f_length((vec2f_t){dx, dy}) * mathf_recip(mathf_abs(dy));
    const float ts[R3D_SPAN_LINE_ENDS] = {t0, t1};
    corner_t ends[R3D_SPAN_LINE_ENDS];

    enum { LINE_ENDS = R3D_SPAN_LINE_ENDS };

#pragma GCC unroll LINE_ENDS
    for (int i = 0; i < R3D_SPAN_LINE_ENDS; i++) {
        ends[i] = (corner_t){fmaf(ts[i], dx, a->x), fmaf(ts[i], dy, a->y), mathf_lerp(az, bz, ts[i])};
    }
    /* A line's pixels reach half a pixel past its ends' centres. */
    if (!snap_ribbon(ends, R3D_SPAN_LINE_ENDS, R3D_SUBPIXEL / 2, out, NULL)) {
        return false;
    }
    out->right++; /* a line draws the column its position is in, which its last pixel centre can be short of */
    out->quad = false;
    out->coverage = coverage_level(coverage);
    return true;
}

static __attribute__((noinline)) bool
segment(const knot_t* from, const knot_t* to, float length_squared, const r3d_curve_prepare_t* setup,
        r3d_curve_segment_t* out) {
    const r3d_lens_t* lens = setup->lens;
    const float radius_scale = setup->radius_scale;
    R3D_PATH_ADD(curve_segments_setup, 1);
    knot_t a = *from;
    knot_t b = *to;
    if (!clip_near(&a, &b, lens)) {
        return false;
    }
    if (length_squared < 0.0F) {
        length_squared = projected_length_squared(&a, &b);
    }
    const float ar = a.radius * radius_scale * a.inverse_z;
    const float br = b.radius * radius_scale * b.inverse_z;
    const float least = R3D_CURVE_MIN_WIDTH_PX * CURVE_HALF; /* the half width a segment draws at, at the least */
    const float az = mathf_min(1.0F, lens->depth_near * a.inverse_z);
    const float bz = mathf_min(1.0F, lens->depth_near * b.inverse_z);
    out->color = rgb565be_blend(a.color, b.color, RGB565_SCALE_UNIT / 2);
    out->depth = r3d_span_depth_limit(mathf_max(az, bz));
    /* A line draws no slower than the ribbon only where the segment is taller than wide. */
    const bool steep = mathf_abs(b.y - a.y) > mathf_abs(b.x - a.x);
    if (steep && ar <= least && br <= least && length_squared >= CURVE_SKIP_SQUARED) {
        return line_segment(&a, &b, az, bz, (ar + br) * mathf_recip(least + least), lens, out);
    }
    const float ah = mathf_max(ar, least);
    const float bh = mathf_max(br, least);
    corner_t corners[QUAD_CORNERS];
    ribbon_corners(&a, &b, length_squared, ah, bh, az, bz, corners);
    out->quad = ribbon_inside(corners, lens);
    if (!(out->quad ? snap_ribbon(corners, QUAD_CORNERS, 0, out, NULL)
                    : snap_clipped_ribbon(corners, lens, out, setup))) {
        return false;
    }
    out->coverage = ar < ah || br < bh ? coverage_level((ar + br) * mathf_recip(ah + bh)) : R3D_SPAN_COVERAGE_OPAQUE;
    return true;
}

static r3d_span_vertex_t
span_vertex(r3d_span_ribbon_vertex_t corner) {
    return (r3d_span_vertex_t){.x = corner.x, .y = corner.y, .z = corner.z};
}

/* The box's middle pixel answers first: a ribbon on view mostly shows there, and its corners seldom. */
static bool
segment_hidden(const r3d_span_target_t* target, int32_t bound, recti_t box) {
    return recti_is_empty(box)
           || (gfx_target_depth(&target->rows, box.y + (box.h / 2))[box.x + (box.w / 2)] >= bound
               && r3d_span_hidden(target, bound, box));
}

void
r3d_curve_draw_segment(const r3d_curve_segment_t* segment, const r3d_span_target_t* target) {
    if (segment->end_row <= target->rows.first_row || segment->first_row >= gfx_target_end_row(&target->rows)) {
        return;
    }
    const recti_t box = recti_from_edges(segment->left, segment->first_row, segment->right, segment->end_row);
    if (segment_hidden(target, segment->depth + 1, r3d_span_window_box(target, box))) {
        R3D_PATH_ADD(curve_segments_hidden, 1);
        return;
    }
    if (segment->count == R3D_SPAN_LINE_ENDS) {
        R3D_PATH_ADD(curve_lines, 1);
        r3d_span_line(target, segment->corners, segment->color, segment->coverage);
        return;
    }
    R3D_PATH_ADD(curve_ribbons, 1);
    if (segment->quad && r3d_span_ribbon(target, segment->corners, box, segment->color, segment->coverage)) {
        return;
    }
    const r3d_span_vertex_t first = span_vertex(segment->corners[0]);
    r3d_span_vertex_t previous = span_vertex(segment->corners[1]);
    for (int i = 2; i < segment->count; i++) {
        R3D_PATH_ADD(curve_triangles, 1);
        const r3d_span_ribbon_vertex_t vertex =
            i < QUAD_CORNERS ? segment->corners[i] : segment->extra[i - QUAD_CORNERS];
        const r3d_span_vertex_t next = span_vertex(vertex);
        if (segment->coverage <= R3D_SPAN_COVERAGE_FULL) {
            r3d_span_triangle_cover(target, &first, &previous, &next, segment->color, segment->coverage);
        } else {
            r3d_span_triangle_solid(target, &first, &previous, &next, segment->color);
        }
        previous = next;
    }
}

bool
r3d_curve_hidden(const r3d_span_target_t* target, uint16_t depth, recti_t window) {
    return segment_hidden(target, (int32_t)depth + 1, window);
}

void
r3d_curve_order(r3d_curve_draw_list_t* list, int count) {
    int at = 0;
    for (int covered = 0; covered < 2; covered++) {
        for (int i = 0; i < count; i++) {
            if ((list->segments[i].coverage <= R3D_SPAN_COVERAGE_FULL) == covered) {
                list->order[at++] = (uint16_t)i;
            }
        }
    }
    list->count = at;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void
r3d_curve_show_through(r3d_curve_segment_t* segment, uint16_t color) {
    segment->color = color;
    segment->coverage = R3D_SPAN_COVERAGE_OPAQUE;
    segment->depth = R3D_DEPTH_NEAREST;
    for (int i = 0; i < segment->count; i++) {
        r3d_span_ribbon_vertex_t* corner =
            i < R3D_SPAN_RIBBON_CORNERS ? &segment->corners[i] : &segment->extra[i - R3D_SPAN_RIBBON_CORNERS];
        corner->z = 1.0F;
    }
}
#endif

void
r3d_curve_draw_list(const r3d_curve_draw_list_t* list, const r3d_span_target_t* target) {
    for (int i = 0; i < list->count; i++) {
        r3d_curve_draw_segment(&list->segments[list->order[i]], target);
    }
}

float
r3d_curve_radius_scale(const r3d_lens_t* lens) {
    const float* x = lens->m.m[0];
    const float* y = lens->m.m[1];
    return fmaxf(sqrtf((x[0] * x[0]) + (x[1] * x[1]) + (x[2] * x[2])),
                 sqrtf((y[0] * y[0]) + (y[1] * y[1]) + (y[2] * y[2])));
}

static bool
skip_knot(r3d_curve_set_t set, const uint32_t* state, int k, int end) {
    return state != NULL && k + 1 < end && bits32_get(state, (size_t)set.curve_count + k);
}

static inline float
segment_length_squared(const knot_t* a, const knot_t* b) {
    return a->inverse_z > 0.0F && b->inverse_z > 0.0F ? projected_length_squared(a, b) : -1.0F;
}

static bool
coalesce_segment(float length_squared, int k, int end, int capacity) {
    return k + 1 < end && capacity > 0 && length_squared >= 0.0F && length_squared < CURVE_SKIP_SQUARED;
}

int
r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_curve_prepare_t* setup, r3d_curve_segment_t* out,
                  int capacity) {
    const r3d_lens_t* lens = setup->lens;
    const uint32_t* state = setup->state;
    const r3d_curve_t* curve = &set.curves[index];
    if (curve->count < 2) {
        return 0;
    }
    int count = 0;
    const int end = curve->first + curve->count;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    const uint16_t color = setup->tint ? rgb565be_mix(R3D_CURVE_LOD_REDUCED, R3D_CURVE_LOD_FULL,
                                                      (uint8_t)(setup->kept_knots * RGB565_MIX_FULL / curve->count))
                                       : 0;
#endif
    knot_t a = knot_at(&set.knots[curve->first], lens);
    for (int k = curve->first + 1; k < end && capacity > 0; k++) {
        if (skip_knot(set, state, k, end)) {
            continue;
        }
        capacity--;
        knot_t b = knot_at(&set.knots[k], lens);
        const float length_squared = segment_length_squared(&a, &b);
        if (coalesce_segment(length_squared, k, end, capacity)) {
            R3D_PATH_ADD(curve_segments_coalesced, 1);
            continue;
        }
        if (segment(&a, &b, length_squared, setup, &out[count])) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
            if (setup->tint) {
                out[count].color = color;
            }
#endif
            count++;
        } else {
            R3D_PATH_ADD(curve_segments_rejected, 1);
        }
        a = b;
    }
    return count;
}
