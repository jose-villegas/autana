#include "render/curve/r3d_curve.h"

#include <limits.h>
#include <math.h>
#include "asset/asset_bytes.h"
#include "asset/asset_entry.h"
#include "image/pixel/rgb565.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_span.h"
#include "render/r3d_span_internal.h"

#define QUAD_CORNERS     R3D_SPAN_RIBBON_CORNERS
#define TRIANGLE_CORNERS 3
#define CLIPPED_CORNERS  R3D_CURVE_CLIPPED_CORNERS

enum { SCREEN_LEFT, SCREEN_RIGHT, SCREEN_TOP, SCREEN_BOTTOM, SCREEN_PLANES };

_Static_assert(CLIPPED_CORNERS == QUAD_CORNERS + SCREEN_PLANES, "one extra corner per clipping plane");
_Static_assert(R3D_SPAN_RANGE <= INT16_MAX, "ribbon positions fit signed subpixels");

#define CURVE_SKIP_PX 1.0F
#define CURVE_HALF    0.5F

_Static_assert(sizeof(r3d_curve_t) == 16, "LCRV curve row layout");
_Static_assert(sizeof(r3d_curve_knot_t) == 10, "LCRV knot row layout");

/* A knot in lens space; its colour stays packed, the ribbon drawing one mean of its two ends. */
typedef struct {
    vec3f_t point;
    float x, y;
    float radius;
    uint16_t color;
} knot_t;

typedef struct {
    float x, y, z;
} corner_t;

static void
project_knot(knot_t* knot, const r3d_lens_t* lens) {
    if (knot->point.z >= lens->project.near_z) {
        const float inverse_z = 1.0F / knot->point.z;
        knot->x = lens->project.cx + (knot->point.x * inverse_z);
        knot->y = lens->project.cy + (knot->point.y * inverse_z);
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

/* Clip before snapping so near-plane projections stay in the span's coordinate range. */
static __attribute__((noinline)) int
clip_ribbon(corner_t vertices[CLIPPED_CORNERS], const r3d_lens_t* lens) {
    corner_t next[CLIPPED_CORNERS];
    int count = QUAD_CORNERS;
    for (int plane = 0; plane < SCREEN_PLANES && count > 0; plane++) {
        int kept = 0;
        for (int i = 0; i < count; i++) {
            const corner_t a = vertices[i];
            const corner_t b = vertices[(i + 1) % count];
            const float da = screen_distance(a, plane, lens);
            const float db = screen_distance(b, plane, lens);
            if ((da >= 0) != (db >= 0)) {
                const float t = da / (da - db);
                next[kept++] = (corner_t){a.x + (t * (b.x - a.x)), a.y + (t * (b.y - a.y)), a.z + (t * (b.z - a.z))};
            }
            if (db >= 0) {
                next[kept++] = b;
            }
        }
        count = kept;
        for (int i = 0; i < count; i++) {
            vertices[i] = next[i];
        }
    }
    return count;
}

static bool
ribbon_inside(const corner_t corners[QUAD_CORNERS], const r3d_lens_t* lens) {
    for (int i = 0; i < QUAD_CORNERS; i++) {
        const corner_t c = corners[i];
        if (c.x < 0.0F || c.x > lens->width || c.y < 0.0F || c.y > lens->height) {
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

static __attribute__((noinline)) bool
segment(const knot_t* from, const knot_t* to, float length, float radius_scale, const r3d_lens_t* lens,
        r3d_curve_segment_t* out) {
    CURVE_BENCH_COUNT(segments_setup, 1);
    knot_t a = *from;
    knot_t b = *to;
    if (!clip_near(&a, &b, lens)) {
        return false;
    }
    const float ax = a.x;
    const float ay = a.y;
    const float bx = b.x;
    const float by = b.y;
    const float dx = bx - ax;
    const float dy = by - ay;
    if (length < 0.0F) {
        length = hypotf(dx, dy);
    }
    const float ar = a.radius * radius_scale / a.point.z;
    const float br = b.radius * radius_scale / b.point.z;
    float ah = fmaxf(ar, R3D_CURVE_MIN_WIDTH_PX * CURVE_HALF);
    float bh = fmaxf(br, R3D_CURVE_MIN_WIDTH_PX * CURVE_HALF);
    const float coverage = fminf(1.0F, (ar + br) / (ah + bh));
    float az = fminf(1.0F, lens->depth_near / a.point.z);
    float bz = fminf(1.0F, lens->depth_near / b.point.z);
    const bool end_on = length < CURVE_SKIP_PX;
    if (end_on) {
        /* Both ends on one pixel: one square as wide as the wider end, at the nearer end's depth. */
        ah = bh = fmaxf(ah, bh);
        az = bz = fmaxf(az, bz);
    }
    const float ux = end_on ? 1.0F : dx / length;
    const float uy = end_on ? 0.0F : dy / length;
    const float ex = end_on ? ax : bx;
    const float ey = end_on ? ay : by;
    corner_t corners[CLIPPED_CORNERS] = {
        {ax - (ux * ah) - (uy * ah), ay - (uy * ah) + (ux * ah), az},
        {ax - (ux * ah) + (uy * ah), ay - (uy * ah) - (ux * ah), az},
        {ex + (ux * bh) + (uy * bh), ey + (uy * bh) - (ux * bh), bz},
        {ex + (ux * bh) - (uy * bh), ey + (uy * bh) + (ux * bh), bz},
    };
    const bool inside = ribbon_inside(corners, lens);
    int count = QUAD_CORNERS;
    if (!inside) {
        CURVE_BENCH_COUNT(screen_clips, 1);
        count = clip_ribbon(corners, lens);
        if (count < TRIANGLE_CORNERS) {
            return false;
        }
    }
    int lo_x = INT_MAX, lo_y = INT_MAX, hi_x = 0, hi_y = 0;
    for (int i = 0; i < count; i++) {
        const corner_t c = corners[i];
        const int16_t x = (int16_t)lroundf(c.x * R3D_SUBPIXEL);
        const int16_t y = (int16_t)lroundf(c.y * R3D_SUBPIXEL);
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
    out->color = rgb565be_blend(a.color, b.color, RGB565_SCALE_UNIT / 2);
    out->coverage = coverage < 1.0F ? (uint16_t)lroundf(coverage * R3D_SPAN_COVERAGE_FULL) : R3D_SPAN_COVERAGE_OPAQUE;
    out->count = (uint8_t)count;
    out->quad = inside;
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

/* Each curve's knots follow the last curve's, at least two, every knot's tube inside the curve's box. */
static bool
curves_are_inside(r3d_curve_set_t set, unsigned knots) {
    unsigned end = 0;
    for (int i = 0; i < set.curve_count; i++) {
        const r3d_curve_t* row = &set.curves[i];
        if (row->first != end || row->count < 2 || (unsigned)row->first + row->count > knots) {
            return false;
        }
        end = (unsigned)row->first + row->count;
        for (unsigned k = row->first; k < end; k++) {
            const r3d_curve_knot_t* knot = &set.knots[k];
            const int16_t position[3] = {knot->x, knot->y, knot->z};
            for (int axis = 0; axis < 3; axis++) {
                if ((int)position[axis] - knot->radius < row->lo[axis]
                    || (int)position[axis] + knot->radius > row->hi[axis]) {
                    return false;
                }
            }
        }
    }
    return end == knots;
}

asset_status_t
r3d_curve_set_from_asset(asset_view_t asset, r3d_curve_set_t* out) {
    *out = (r3d_curve_set_t){0};
    asset_status_t status = asset_entry_validate(asset, R3D_CURVE_VERSION, R3D_CURVE_AT_VERSION, R3D_CURVE_HEADER_SIZE,
                                                 R3D_CURVE_ENTRY_ALIGNMENT);
    if (status != ASSET_OK) {
        return status;
    }
    if (asset_read_u16(asset.data + R3D_CURVE_AT_RESERVED) != 0) {
        return ASSET_ERR_FORMAT;
    }
    const unsigned count = asset_read_u16(asset.data + R3D_CURVE_AT_COUNT);
    const unsigned knots = asset_read_u16(asset.data + R3D_CURVE_AT_KNOT_COUNT);
    const size_t at = R3D_CURVE_HEADER_SIZE + (count * sizeof(r3d_curve_t));
    if (at + (knots * sizeof(r3d_curve_knot_t)) != asset.size) {
        return ASSET_ERR_BOUNDS;
    }
    const r3d_curve_set_t set =
        r3d_curve_set_at((const r3d_curve_t*)(const void*)(asset.data + R3D_CURVE_HEADER_SIZE), (int)count);
    if (!curves_are_inside(set, knots)) {
        return ASSET_ERR_BOUNDS;
    }
    *out = set;
    return ASSET_OK;
}

float
r3d_curve_radius_scale(const r3d_lens_t* lens) {
    const float* x = lens->m.m[0];
    const float* y = lens->m.m[1];
    return fmaxf(sqrtf((x[0] * x[0]) + (x[1] * x[1]) + (x[2] * x[2])),
                 sqrtf((y[0] * y[0]) + (y[1] * y[1]) + (y[2] * y[2])));
}

static int
prepare_curve(r3d_curve_set_t set, int index, const r3d_lens_t* lens, float radius_scale, r3d_curve_segment_t* out,
              int capacity, const r3d_span_target_t* immediate, bool covered) {
    const r3d_curve_t* curve = &set.curves[index];
    if (curve->count < 2) {
        return 0;
    }
    knot_t a = knot_at(&set.knots[curve->first], lens);
    int count = 0;
    const int end = mathi_min(curve->count, capacity + 1);
    for (int k = 1; k < end; k++) {
        const knot_t b = knot_at(&set.knots[curve->first + k], lens);
        const float length = a.point.z >= lens->project.near_z && b.point.z >= lens->project.near_z
                                 ? hypotf(b.x - a.x, b.y - a.y)
                                 : -1.0F;
        if (k + 1 < end && length >= 0.0F && length < CURVE_SKIP_PX) {
            CURVE_BENCH_COUNT(segments_coalesced, 1);
            continue;
        }
        r3d_curve_segment_t local;
        if (segment(&a, &b, length, radius_scale, lens, immediate == NULL ? &out[count] : &local)) {
            if (immediate == NULL) {
                count++;
            } else if ((local.coverage <= R3D_SPAN_COVERAGE_FULL) == covered) {
                r3d_curve_draw_segment(&local, immediate);
            }
        } else {
            CURVE_BENCH_COUNT(segments_rejected, 1);
        }
        a = b;
    }
    return count;
}

int
r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_lens_t* lens, float radius_scale, r3d_curve_segment_t* out,
                  int capacity) {
    return prepare_curve(set, index, lens, radius_scale, out, capacity, NULL, false);
}

void
r3d_curve_draw(r3d_curve_set_t set, const r3d_lens_t* lens, const r3d_span_target_t* target, bool covered) {
    const float radius_scale = r3d_curve_radius_scale(lens);
    for (int i = 0; i < set.curve_count; i++) {
        (void)prepare_curve(set, i, lens, radius_scale, NULL, set.curves[i].count - 1, target, covered);
    }
}
