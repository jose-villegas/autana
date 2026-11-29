#include "render/curve/r3d_curve_lod.h"

#include <limits.h>
#include <math.h>
#include "image/pixel/rgb565.h"
#include "math/scalar/mathf.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_span.h"
#include "render/r3d_span_internal.h"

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

static void
project_knot(knot_t* knot, const r3d_lens_t* lens) {
    if (knot->point.z >= lens->project.near_z) {
        CURVE_BENCH_COUNT(projection_divisions, 1);
        knot->inverse_z = mathf_recip(knot->point.z);
        knot->x = lens->project.cx + (knot->point.x * knot->inverse_z);
        knot->y = lens->project.cy + (knot->point.y * knot->inverse_z);
    }
}

static knot_t
knot_at(const r3d_curve_knot_t* knot, const r3d_lens_t* lens, const uint16_t* tint) {
    knot_t result = {.point = mat4f_apply(&lens->m, (vec3f_t){knot->x, knot->y, knot->z}),
                     .radius = (float)knot->radius,
                     .color = tint == NULL ? knot->color : *tint};
    project_knot(&result, lens);
    return result;
}

static knot_t
knot_between(knot_t a, knot_t b, const r3d_lens_t* lens) {
    const float near = lens->project.near_z;
    const float t = (near - a.point.z) / (b.point.z - a.point.z);
    a.point = vec3f_add(a.point, vec3f_scale(vec3f_sub(b.point, a.point), t));
    a.point.z = near;
    a.radius += t * (b.radius - a.radius);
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
            next[kept++] = (corner_t){a.x + (t * (b.x - a.x)), a.y + (t * (b.y - a.y)), a.z + (t * (b.z - a.z))};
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

static bool
snap_ribbon(const corner_t* corners, int count, r3d_curve_segment_t* out) {
    int lo_x = INT_MAX;
    int lo_y = INT_MAX;
    int hi_x = 0;
    int hi_y = 0;
    for (int i = 0; i < count; i++) {
        const corner_t c = corners[i];
        const int16_t x = (int16_t)r3d_span_snap(c.x);
        const int16_t y = (int16_t)r3d_span_snap(c.y);
        out->corners[i] = (r3d_span_ribbon_vertex_t){x, y, c.z};
        lo_x = mathi_min(lo_x, x);
        lo_y = mathi_min(lo_y, y);
        hi_x = mathi_max(hi_x, x);
        hi_y = mathi_max(hi_y, y);
    }
    const recti_t box = r3d_span_centres(lo_x, lo_y, hi_x, hi_y);
    if (recti_is_empty(box)) {
        return false;
    }
    out->left = (uint16_t)box.x;
    out->right = (uint16_t)recti_right(box);
    out->first_row = (uint16_t)box.y;
    out->end_row = (uint16_t)recti_bottom(box);
    out->count = (uint8_t)count;
    return true;
}

static __attribute__((noinline)) bool
snap_clipped_ribbon(const corner_t corners[QUAD_CORNERS], const r3d_lens_t* lens, r3d_curve_segment_t* out) {
    corner_t clipped[CLIPPED_CORNERS];
    for (int i = 0; i < QUAD_CORNERS; i++) {
        clipped[i] = corners[i];
    }
    CURVE_BENCH_COUNT(screen_clips, 1);
    const int count = clip_ribbon(clipped, lens);
    return count >= TRIANGLE_CORNERS && snap_ribbon(clipped, count, out);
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
    const float au = ux * ah;
    const float av = uy * ah;
    const float bu = ux * bh;
    const float bv = uy * bh;
    corners[0] = (corner_t){a->x - au - av, a->y - av + au, az};
    corners[1] = (corner_t){a->x - au + av, a->y - av - au, az};
    corners[2] = (corner_t){ex + bu + bv, ey + bv - bu, bz};
    corners[3] = (corner_t){ex + bu - bv, ey + bv + bu, bz};
}

static inline float
projected_length_squared(const knot_t* a, const knot_t* b) {
    const float dx = b->x - a->x;
    const float dy = b->y - a->y;
    return (dx * dx) + (dy * dy);
}

static __attribute__((noinline)) bool
segment(const knot_t* from, const knot_t* to, float length_squared, float radius_scale, const r3d_lens_t* lens,
        r3d_curve_segment_t* out) {
    CURVE_BENCH_COUNT(segments_setup, 1);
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
    const float ah = mathf_max(ar, R3D_CURVE_MIN_WIDTH_PX * CURVE_HALF);
    const float bh = mathf_max(br, R3D_CURVE_MIN_WIDTH_PX * CURVE_HALF);
    const float az = mathf_min(1.0F, lens->depth_near * a.inverse_z);
    const float bz = mathf_min(1.0F, lens->depth_near * b.inverse_z);
    corner_t corners[QUAD_CORNERS];
    ribbon_corners(&a, &b, length_squared, ah, bh, az, bz, corners);
    out->quad = ribbon_inside(corners, lens);
    if (!(out->quad ? snap_ribbon(corners, QUAD_CORNERS, out) : snap_clipped_ribbon(corners, lens, out))) {
        return false;
    }
    out->color = rgb565be_blend(a.color, b.color, RGB565_SCALE_UNIT / 2);
    out->coverage = R3D_SPAN_COVERAGE_OPAQUE;
    if (ar < ah || br < bh) {
        const float coverage = (ar + br) * mathf_recip(ah + bh);
        out->coverage =
            coverage < 1.0F ? (uint16_t)((coverage * R3D_SPAN_COVERAGE_FULL) + CURVE_HALF) : R3D_SPAN_COVERAGE_OPAQUE;
    }
    return true;
}

static r3d_span_vertex_t
span_vertex(r3d_span_ribbon_vertex_t corner) {
    return (r3d_span_vertex_t){.x = corner.x, .y = corner.y, .z = corner.z};
}

void
r3d_curve_draw_segment(const r3d_curve_segment_t* segment, const r3d_span_target_t* target) {
    if (segment->end_row <= target->rows.first_row || segment->first_row >= gfx_target_end_row(&target->rows)) {
        return;
    }
    CURVE_BENCH_COUNT(ribbons, 1);
    const recti_t box = recti_from_edges(segment->left, segment->first_row, segment->right, segment->end_row);
    if (segment->quad && r3d_span_ribbon(target, segment->corners, box, segment->color, segment->coverage)) {
        return;
    }
    const r3d_span_vertex_t first = span_vertex(segment->corners[0]);
    r3d_span_vertex_t previous = span_vertex(segment->corners[1]);
    for (int i = 2; i < segment->count; i++) {
        CURVE_BENCH_COUNT(triangles, 1);
        const r3d_span_vertex_t next = span_vertex(segment->corners[i]);
        if (segment->coverage <= R3D_SPAN_COVERAGE_FULL) {
            r3d_span_triangle_cover(target, &first, &previous, &next, segment->color, segment->coverage);
        } else {
            r3d_span_triangle_solid(target, &first, &previous, &next, segment->color);
        }
        previous = next;
    }
}

float
r3d_curve_radius_scale(const r3d_lens_t* lens) {
    const float* x = lens->m.m[0];
    const float* y = lens->m.m[1];
    return fmaxf(sqrtf((x[0] * x[0]) + (x[1] * x[1]) + (x[2] * x[2])),
                 sqrtf((y[0] * y[0]) + (y[1] * y[1]) + (y[2] * y[2])));
}

#define CURVE_LOD_REDUCED RGB565BE(0xFF4800)
#define CURVE_LOD_FULL    RGB565BE(0x00FFFF)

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

static int
emit_segment(r3d_curve_segment_t* segment, const r3d_span_target_t* target, bool covered) {
    if (target == NULL) {
        return 1;
    }
    if ((segment->coverage <= R3D_SPAN_COVERAGE_FULL) == covered) {
        r3d_curve_draw_segment(segment, target);
    }
    return 0;
}

/* Specialize the immediate draw away when the frame prepares its list. */
static inline __attribute__((always_inline)) int
prepare_curve(r3d_curve_set_t set, int index, const r3d_lens_t* lens, float radius_scale, r3d_curve_segment_t* out,
              int capacity, const uint32_t* state, const r3d_span_target_t* immediate, bool covered, bool tint,
              r3d_curve_segment_t* local) {
    const r3d_curve_t* curve = &set.curves[index];
    if (curve->count < 2) {
        return 0;
    }
    int count = 0;
    const int end = curve->first + curve->count;
    const uint16_t color =
        tint ? rgb565be_mix(CURVE_LOD_REDUCED, CURVE_LOD_FULL,
                            (uint8_t)(r3d_curve_kept_knots(set, index, state) * RGB565_MIX_FULL / curve->count))
             : 0;
    const uint16_t* forced_color = tint ? &color : NULL;
    knot_t a = knot_at(&set.knots[curve->first], lens, forced_color);
    for (int k = curve->first + 1; k < end && capacity > 0; k++) {
        if (skip_knot(set, state, k, end)) {
            continue;
        }
        capacity--;
        knot_t b = knot_at(&set.knots[k], lens, forced_color);
        const float length_squared = segment_length_squared(&a, &b);
        if (coalesce_segment(length_squared, k, end, capacity)) {
            CURVE_BENCH_COUNT(segments_coalesced, 1);
            continue;
        }
        r3d_curve_segment_t* next = local != NULL ? local : &out[count];
        if (segment(&a, &b, length_squared, radius_scale, lens, next)) {
            count += emit_segment(next, immediate, covered);
        } else {
            CURVE_BENCH_COUNT(segments_rejected, 1);
        }
        a = b;
    }
    return count;
}

int
r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_lens_t* lens, float radius_scale, r3d_curve_segment_t* out,
                  int capacity, const uint32_t* state, bool tint) {
    return prepare_curve(set, index, lens, radius_scale, out, capacity, state, NULL, false, tint, NULL);
}

void
r3d_curve_draw(r3d_curve_set_t set, const r3d_lens_t* lens, const r3d_span_target_t* target, bool covered) {
    const float radius_scale = r3d_curve_radius_scale(lens);
    r3d_curve_segment_t local;
    for (int i = 0; i < set.curve_count; i++) {
        (void)prepare_curve(set, i, lens, radius_scale, NULL, set.curves[i].count - 1, NULL, target, covered, false,
                            &local);
    }
}
