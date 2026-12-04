#include "render/curve/r3d_curve_draw.h"
#include "render/curve/r3d_curve_lod.h"

#include <limits.h>
#include <math.h>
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

typedef r3d_curve_end_t end_t;

enum { SCREEN_LEFT, SCREEN_RIGHT, SCREEN_TOP, SCREEN_BOTTOM, SCREEN_PLANES };

_Static_assert(CLIPPED_CORNERS == QUAD_CORNERS + SCREEN_PLANES, "one extra corner per clipping plane");
_Static_assert(R3D_SPAN_RANGE <= INT16_MAX, "ribbon positions fit signed subpixels");

#define CURVE_SKIP_PX      1.0F
#define CURVE_SKIP_SQUARED (CURVE_SKIP_PX * CURVE_SKIP_PX)
#define CURVE_HALF         0.5F
/* How far a ribbon's square end reaches past its knot, in half widths, and the snap's share of a pixel. */
#define CURVE_END_REACH    1.4142136F
#define CURVE_SNAP_PX      (1.0F / (float)R3D_SUBPIXEL)
/* Half the width a segment draws at, at the least. */
#define CURVE_LEAST_HALF   (R3D_CURVE_MIN_WIDTH_PX * CURVE_HALF)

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
        R3D_PATH_ADD(curve_projection_divisions, 1);
        knot->inverse_z = mathf_recip(knot->point.z);
        knot->x = lens->project.cx + (knot->point.x * knot->inverse_z);
        knot->y = lens->project.cy + (knot->point.y * knot->inverse_z);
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
screen_distance(corner_t v, int plane, r3d_curve_picture_t picture) {
    switch (plane) {
        case SCREEN_LEFT: return v.x;
        case SCREEN_RIGHT: return (float)picture.width - v.x;
        case SCREEN_TOP: return v.y;
        default: return (float)picture.height - v.y;
    }
}

static int
clip_plane(const corner_t* vertices, int count, corner_t* next, int plane, r3d_curve_picture_t picture) {
    int kept = 0;
    corner_t a = vertices[0];
    float da = screen_distance(a, plane, picture);
    for (int i = 1; i <= count; i++) {
        const corner_t b = vertices[i == count ? 0 : i];
        const float db = screen_distance(b, plane, picture);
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
clip_ribbon(corner_t vertices[CLIPPED_CORNERS], r3d_curve_picture_t picture) {
    corner_t next[CLIPPED_CORNERS];
    int count = QUAD_CORNERS;
    for (int plane = 0; plane < SCREEN_PLANES; plane += 2) {
        count = clip_plane(vertices, count, next, plane, picture);
        if (count < TRIANGLE_CORNERS) {
            return 0;
        }
        count = clip_plane(next, count, vertices, plane + 1, picture);
        if (count < TRIANGLE_CORNERS) {
            return 0;
        }
    }
    return count;
}

static bool
ribbon_inside(const corner_t corners[QUAD_CORNERS], r3d_curve_picture_t picture) {
    for (int i = 0; i < QUAD_CORNERS; i++) {
        const corner_t c = corners[i];
        if (c.x < 0.0F || c.x > (float)picture.width || c.y < 0.0F || c.y > (float)picture.height) {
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

/* Snaps `count` corners into `out` and boxes their pixel centres, each side widened by `pad` subpixels and kept in
 * the picture's first row and column. */
static bool
snap_ribbon(const corner_t* corners, int count, int pad, r3d_curve_ribbon_t* out) {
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
    out->box = r3d_span_centres(mathi_max(lo_x - pad, 0), mathi_max(lo_y - pad, 0), hi_x + pad, hi_y + pad);
    out->count = (uint8_t)count;
    return !recti_is_empty(out->box);
}

/* A coverage fraction as the span fill's level: past 1, opaque. */
static uint16_t
coverage_level(float coverage) {
    return coverage < 1.0F ? (uint16_t)((coverage * R3D_SPAN_COVERAGE_FULL) + CURVE_HALF) : R3D_SPAN_COVERAGE_OPAQUE;
}

static __attribute__((noinline)) bool
snap_clipped_ribbon(const corner_t corners[QUAD_CORNERS], r3d_curve_picture_t picture, r3d_curve_ribbon_t* out) {
    corner_t clipped[CLIPPED_CORNERS];
    for (int i = 0; i < QUAD_CORNERS; i++) {
        clipped[i] = corners[i];
    }
    R3D_PATH_ADD(curve_screen_clips, 1);
    const int count = clip_ribbon(clipped, picture);
    return count >= TRIANGLE_CORNERS && snap_ribbon(clipped, count, 0, out);
}

static void
ribbon_corners(const end_t* a, const end_t* b, corner_t corners[QUAD_CORNERS]) {
    const float dx = b->x - a->x;
    const float dy = b->y - a->y;
    const float length_squared = (dx * dx) + (dy * dy);
    const bool end_on = length_squared < CURVE_SKIP_SQUARED;
    float ah = mathf_max(a->half, CURVE_LEAST_HALF);
    float bh = mathf_max(b->half, CURVE_LEAST_HALF);
    float az = a->z;
    float bz = b->z;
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
        ux = dx * inverse_length;
        uy = dy * inverse_length;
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

/* The part of a->b inside the picture, as parameters along it (Liang and Barsky 1984); false when none is. */
static bool
clip_line(const end_t* a, const end_t* b, r3d_curve_picture_t picture, float* t0, float* t1) {
    *t0 = 0.0F;
    *t1 = 1.0F;
    const float width = (float)picture.width;
    const float height = (float)picture.height;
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

/* How much of a pixel the sub-pixel segment's width fills. */
static float
line_ink(float a_half, float b_half) {
    return (a_half + b_half) * (CURVE_HALF / CURVE_LEAST_HALF);
}

/* A segment both of whose ends are at most R3D_CURVE_MIN_WIDTH_PX wide, as the one-pixel line between them: its
 * coverage is the ribbon's times length over height, the ink the ribbon's 1 / cos pixels a row held. */
static bool
line_of(const end_t* a, const end_t* b, r3d_curve_picture_t picture, r3d_curve_ribbon_t* out) {
    float t0 = 0.0F;
    float t1 = 1.0F;
    if (!clip_line(a, b, picture, &t0, &t1)) {
        return false;
    }
    const float dx = b->x - a->x;
    const float dy = b->y - a->y;
    const float ts[R3D_SPAN_LINE_ENDS] = {t0, t1};
    corner_t ends[R3D_SPAN_LINE_ENDS];
    for (int i = 0; i < R3D_SPAN_LINE_ENDS; i++) {
        ends[i] = (corner_t){a->x + (ts[i] * dx), a->y + (ts[i] * dy), a->z + (ts[i] * (b->z - a->z))};
    }
    out->quad = false;
    out->coverage =
        coverage_level(line_ink(a->half, b->half) * mathf_sqrt((dx * dx) + (dy * dy)) * mathf_recip(mathf_abs(dy)));
    /* A line's pixels reach half a pixel past its ends' centres. */
    return snap_ribbon(ends, R3D_SPAN_LINE_ENDS, R3D_SUBPIXEL / 2, out);
}

bool
r3d_curve_ribbon(const r3d_curve_segment_t* segment, r3d_curve_picture_t picture, r3d_curve_ribbon_t* out) {
    const end_t* a = &segment->ends[0];
    const end_t* b = &segment->ends[1];
    out->color = segment->color;
    if (segment->line) {
        return line_of(a, b, picture, out);
    }
    corner_t corners[QUAD_CORNERS];
    ribbon_corners(a, b, corners);
    out->quad = ribbon_inside(corners, picture);
    const float drawn = mathf_max(a->half, CURVE_LEAST_HALF) + mathf_max(b->half, CURVE_LEAST_HALF);
    out->coverage =
        segment->faded ? coverage_level((a->half + b->half) * mathf_recip(drawn)) : R3D_SPAN_COVERAGE_OPAQUE;
    return out->quad ? snap_ribbon(corners, QUAD_CORNERS, 0, out) : snap_clipped_ribbon(corners, picture, out);
}

/* The pixels a ribbon between the ends can reach; false when none is in the picture. */
static bool
segment_box(r3d_curve_picture_t picture, r3d_curve_segment_t* out) {
    const end_t* a = &out->ends[0];
    const end_t* b = &out->ends[1];
    const float half = mathf_max(mathf_max(a->half, b->half), CURVE_LEAST_HALF);
    const float reach = (half * CURVE_END_REACH) + CURVE_SNAP_PX;
    const float lo_x = mathf_max(mathf_min(a->x, b->x) - reach, 0.0F);
    const float lo_y = mathf_max(mathf_min(a->y, b->y) - reach, 0.0F);
    const float hi_x = mathf_min(mathf_max(a->x, b->x) + reach, (float)picture.width);
    const float hi_y = mathf_min(mathf_max(a->y, b->y) + reach, (float)picture.height);
    if (lo_x >= hi_x || lo_y >= hi_y) {
        return false;
    }
    out->left = (uint16_t)(lo_x + CURVE_HALF);
    out->right = (uint16_t)(hi_x + CURVE_HALF);
    out->first_row = (uint16_t)(lo_y + CURVE_HALF);
    out->end_row = (uint16_t)(hi_y + CURVE_HALF);
    return out->left < out->right && out->first_row < out->end_row;
}

static end_t
end_of(const knot_t* knot, const r3d_curve_prepare_t* setup) {
    return (end_t){knot->x, knot->y, mathf_min(1.0F, setup->lens->depth_near * knot->inverse_z),
                   knot->radius * setup->radius_scale * knot->inverse_z};
}

static __attribute__((noinline)) bool
segment(const knot_t* from, const knot_t* to, const r3d_curve_prepare_t* setup, r3d_curve_segment_t* out) {
    R3D_PATH_ADD(curve_segments_setup, 1);
    knot_t a = *from;
    knot_t b = *to;
    if (!clip_near(&a, &b, setup->lens)) {
        return false;
    }
    out->ends[0] = end_of(&a, setup);
    out->ends[1] = end_of(&b, setup);
    if (!segment_box((r3d_curve_picture_t){setup->lens->width, setup->lens->height}, out)) {
        return false;
    }
    const float a_half = out->ends[0].half;
    const float b_half = out->ends[1].half;
    const float dx = b.x - a.x;
    const float dy = b.y - a.y;
    const float length_squared = (dx * dx) + (dy * dy);
    /* A line draws no slower than the ribbon only where the segment is taller than wide. */
    out->line = mathf_abs(dy) > mathf_abs(dx) && a_half <= CURVE_LEAST_HALF && b_half <= CURVE_LEAST_HALF
                && length_squared >= CURVE_SKIP_SQUARED;
    const float ink = line_ink(a_half, b_half);
    out->faded =
        out->line ? ink * ink * length_squared < dy * dy : a_half < CURVE_LEAST_HALF || b_half < CURVE_LEAST_HALF;
    out->color = rgb565be_blend(a.color, b.color, RGB565_SCALE_UNIT / 2);
    out->depth = r3d_span_depth_limit(mathf_max(out->ends[0].z, out->ends[1].z));
    return true;
}

static r3d_span_vertex_t
span_vertex(r3d_span_ribbon_vertex_t corner) {
    return (r3d_span_vertex_t){.x = corner.x, .y = corner.y, .z = corner.z};
}

void
r3d_curve_draw_ribbon(const r3d_curve_ribbon_t* ribbon, const r3d_span_target_t* target) {
    if (ribbon->count == R3D_SPAN_LINE_ENDS) {
        R3D_PATH_ADD(curve_lines, 1);
        r3d_span_line(target, ribbon->corners, ribbon->color, ribbon->coverage);
        return;
    }
    R3D_PATH_ADD(curve_ribbons, 1);
    if (ribbon->quad && r3d_span_ribbon(target, ribbon->corners, ribbon->box, ribbon->color, ribbon->coverage)) {
        return;
    }
    const r3d_span_vertex_t first = span_vertex(ribbon->corners[0]);
    r3d_span_vertex_t previous = span_vertex(ribbon->corners[1]);
    for (int i = 2; i < ribbon->count; i++) {
        R3D_PATH_ADD(curve_triangles, 1);
        const r3d_span_vertex_t next = span_vertex(ribbon->corners[i]);
        if (ribbon->coverage <= R3D_SPAN_COVERAGE_FULL) {
            r3d_span_triangle_cover(target, &first, &previous, &next, ribbon->color, ribbon->coverage);
        } else {
            r3d_span_triangle_solid(target, &first, &previous, &next, ribbon->color);
        }
        previous = next;
    }
}

void
r3d_curve_draw_segment(const r3d_curve_segment_t* segment, r3d_curve_picture_t picture,
                       const r3d_span_target_t* target) {
    if (segment->end_row <= target->rows.first_row || segment->first_row >= gfx_target_end_row(&target->rows)) {
        return;
    }
    const recti_t box = recti_from_edges(segment->left, segment->first_row, segment->right, segment->end_row);
    if (r3d_span_hidden(target, segment->depth + 1, r3d_span_window_box(target, box))) {
        R3D_PATH_ADD(curve_segments_hidden, 1);
        return;
    }
    r3d_curve_ribbon_t ribbon;
    if (r3d_curve_ribbon(segment, picture, &ribbon) && !recti_is_empty(r3d_span_window_box(target, ribbon.box))) {
        r3d_curve_draw_ribbon(&ribbon, target);
    }
}

void
r3d_curve_order(r3d_curve_draw_list_t* list, const int starts[2], const int counts[2]) {
    int count = 0;
    for (int faded = 0; faded < 2; faded++) {
        for (int half = 0; half < 2; half++) {
            const int first = starts[half];
            const int end = first + counts[half];
            for (int i = first; i < end; i++) {
                if (list->segments[i].faded == faded) {
                    list->order[count++] = (uint16_t)i;
                }
            }
        }
    }
    list->count = count;
}

void
r3d_curve_draw_list(const r3d_curve_draw_list_t* list, r3d_curve_picture_t picture, const r3d_span_target_t* target) {
    for (int i = 0; i < list->count; i++) {
        r3d_curve_draw_segment(&list->segments[list->order[i]], picture, target);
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
        if (segment(&a, &b, setup, &out[count])) {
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
