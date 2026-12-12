#include "render/r3d_pipeline.h"
#include "render/curve/r3d_curve_draw.h"
#include "render/curve/r3d_curve_lod.h"
#include "render/texture/r3d_span_textured_internal.h"

#include "render/path/r3d_path.h"
#include "render/r3d_span_internal.h"

#include <assert.h>
#include <float.h>
#include <limits.h>
#include <math.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>

#include "collections/sort.h"
#include "core/job.h"
#include "display/viewport.h"
#include "image/pixel/bayer.h"
#include "math/geometry/box3f.h"
#include "math/geometry/planef.h"
#include "math/linear/mat3f.h"
#include "math/projection/inverse_depth.h"
#include "math/scalar/float_bits.h"
#include "math/scalar/mathf.h"
#include "math/scalar/mathi.h"
#include "profile/frame_laps.h"
#include "render/code_layout.h"
#include "render/lmor_format.h"
#include "render/lod/r3d_lod.h"
#include "render/r3d_triangle_tests.h"

R3D_PATH(curve_boxes, "curve.boxes");

RENDER_IRAM_ATTR __attribute__((noinline)) void
r3d_lens_init(r3d_lens_t* lens, const render_view_t* view, int position_scale) {
    /* Library call: one position scale divide, once per lens setup. */
    const float ticks_to_units = 1.0F / (float)position_scale;
    const mat4f_t camera = mat4f_view_from_axes(view->screen_x, view->screen_y, view->forward, view->position);
    /* Library call: one matrix copy for row scaling, once per lens setup. */
    const mat4f_t pixels = mat4f_scale_rows(camera, (vec3f_t){view->lens.fx, view->lens.fy, 1.0F});
    /* Library call: one matrix copy for column scaling, once per lens setup. */
    lens->m = mat4f_scale_columns(pixels, (vec3f_t){ticks_to_units, ticks_to_units, ticks_to_units});
    lens->focal_x = view->lens.fx;
    lens->focal_y = view->lens.fy;
    lens->project = (projectf_t){1.0F, -1.0F, view->lens.cx, view->lens.cy, view->lens.near_z};
    r3d_lens_set_depth_near(lens, view->lens.near_z);
    lens->snap_cx = (lens->project.cx * (float)R3D_SUBPIXEL) + R3D_SNAP_BIAS;
    lens->snap_cy = (lens->project.cy * (float)R3D_SUBPIXEL) + R3D_SNAP_BIAS;
    lens->width = view->viewport.width;
    lens->height = view->viewport.height;
}

/* A lens refit runs outside the vertex loops. */
__attribute__((noinline)) void
r3d_lens_fit(r3d_lens_t* lens, int width, int height) {
    const float scale_x = (float)width / (float)lens->width;
    const float scale_y = (float)height / (float)lens->height;
    lens->m = mat4f_scale_rows(lens->m, (vec3f_t){scale_x, scale_y, 1.0F});
    lens->focal_x *= scale_x;
    lens->focal_y *= scale_y;
    /* The same picture at another size: the optical centre scales with it,
     * so a shifted lens stays shifted. */
    lens->project.cx *= scale_x;
    lens->project.cy *= scale_y;
    lens->snap_cx = (lens->project.cx * (float)R3D_SUBPIXEL) + R3D_SNAP_BIAS;
    lens->snap_cy = (lens->project.cy * (float)R3D_SUBPIXEL) + R3D_SNAP_BIAS;
    lens->width = width;
    lens->height = height;
}

void
r3d_lens_place(r3d_lens_t* lens, const mat4f_t* model, int position_scale) {
    mat4f_t placed = *model;
    for (int row = 0; row < MAT3F_AXES; row++) {
        placed.m[row][MAT3F_AXES] *= (float)position_scale;
    }
    mat4f_post_mul_affine(&lens->m, &placed);
}

typedef struct {
    uint16_t node;
    uint8_t mask;
} walk_entry_t;

#define CLIP_VERTEX_MAX (3 + PLANE_FRUSTUM_COUNT)

typedef struct {
    float x, y, z, r, g, b;
    float u, v; /* a textured triangle's UV; 0 in a plain one */
} clip_vertex_t;

struct r3d_pipeline_work {
    union {
        struct {
            planef_t planes[PLANE_FRUSTUM_COUNT];
            walk_entry_t stack[R3D_LIT_WALK_STACK_MAX];
        } cull;

        struct {
            clip_vertex_t poly[CLIP_VERTEX_MAX], other[CLIP_VERTEX_MAX];
            r3d_span_vertex_t projected[CLIP_VERTEX_MAX];
            planef_t planes[PLANE_FRUSTUM_COUNT];
            planef_t draw_window[PLANE_FRUSTUM_COUNT];
            const gfx_target_t* pending_draw_window;
            const int* packed_offsets;
            vec3f_t corners[R3D_SPAN_CORNERS];
            r3d_span_texture_setup_t texture;
            vec2f_t uv[R3D_SPAN_CORNERS];

            /* The cluster a blended draw is on: its index, its morph weight and its
             * dither screen, held here so they take no registers across the draw. */
            struct {
                int cluster, weight;
                uint16_t screen;
            } blend;

            /* A draw with writers: the target it fills, retagged per cluster
             * or triangle. Here, not on the draw's stack; the target last, as
             * its rows end in a flexible array. */
            r3d_span_writer_t writers[GFX_ATTACHMENTS_FURTHER_MAX];
            r3d_span_target_t writing;
        } clip;
    };
};

_Static_assert(_Alignof(r3d_pipeline_work_t) <= R3D_PIPELINE_WORK_ALIGNMENT, "pipeline work alignment");

size_t
r3d_pipeline_work_bytes(void) {
    return mathi_size_ceil(sizeof(r3d_pipeline_work_t), R3D_PIPELINE_WORK_ALIGNMENT);
}

typedef struct {
    float depth;
    uint32_t node;
} child_depth_t;

static inline bool
farther(child_depth_t a, child_depth_t b) {
    return a.depth > b.depth;
}

SORT_DEFINE_INSERTION(children, child_depth_t, farther)

/* Children go on the stack farthest first, so the nearest pops first and
 * the walk visits leaves roughly front to back. Inlined into each walk: the
 * blending copy made GCC call it from the plain one. */
static inline __attribute__((always_inline)) int
push_children(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const r3d_lit_node_t* node, unsigned mask,
              walk_entry_t* stack, int top) {
    child_depth_t order[R3D_LIT_NODE_CHILDREN_MAX];
    const planef_t depth = r3d_lens_depth_plane(lens);
    const int n = node->count;
    assert(n <= R3D_LIT_NODE_CHILDREN_MAX);
    for (int i = 0; i < n; i++) {
        const uint16_t child = (uint16_t)(node->first + i);
        /* The lens maps ticks, so the bounds scale is one. */
        const float d = planef_distance(depth, box3f_centre(box3f_from_box3s(mesh->nodes[child].bounds, 1.0F)));
        children_insert(order, (size_t)i, (child_depth_t){d, child});
    }
    assert(top + n <= R3D_LIT_WALK_STACK_MAX);
    for (int i = 0; i < n; i++) {
        stack[top++] = (walk_entry_t){(uint16_t)order[i].node, (uint8_t)mask};
    }
    return top;
}

/* Lowers `fit` to the scale of the least view depth of the part of `box`
 * inside the planes it crosses (`crossing`, a mask of `planes`): a box
 * reaching behind the eye is drawn only where the frustum keeps it. A NULL
 * fit, or one already at near_z, needs nothing. A bound at or past
 * fit->depth_near cannot lower the scale, so the planes are tried only until
 * it gets there. */
static void
fit_inside(box3f_t box, const planef_t* planes, unsigned crossing, planef_t depth, r3d_depth_fit_t* fit) {
    if (fit == NULL || !(fit->depth_near > fit->near_z)) {
        return;
    }
    float least = box3f_plane_distance_min(box, depth);
    for (int p = 0; p < PLANE_FRUSTUM_COUNT && least < fit->depth_near; p++) {
        if (crossing & (1U << p)) {
            least = mathf_max(least, box3f_plane_distance_min_inside(box, depth, planes[p]));
        }
    }
    if (least < fit->depth_near) {
        fit->depth_near = mathf_min(fit->depth_near, inverse_depth_scale_fit(fit->near_z, least));
    }
}

/* Writes cluster `c` to `out` at `count` when the planes in `mask` keep it,
 * lowering `fit`, and returns the new count. Always inlined: the blending
 * walk's copy would otherwise make GCC call it from the plain one. */
static inline __attribute__((always_inline)) int
cull_cluster(const r3d_lit_mesh_t* mesh, int c, unsigned mask, const planef_t* planes, planef_t depth, uint16_t* out,
             int count, r3d_depth_fit_t* fit) {
    const box3f_t box = box3f_from_box3s(mesh->clusters[c].bounds, 1.0F);
    if (mask == 0 || !box3f_outside_planes(box, planes, PLANE_FRUSTUM_COUNT, &mask)) {
        out[count++] = (uint16_t)c;
        fit_inside(box, planes, mask, depth, fit);
    }
    return count;
}

/* The clusters of a leaf the planes in `mask` keep, as cull_cluster(): all
 * of them when `every`, else those r3d_lod_drawn() draws under `lod_coarse`. */
static inline __attribute__((always_inline)) int
cull_leaf(const r3d_lit_mesh_t* mesh, const uint32_t* lod_coarse, const uint32_t* blending, bool every,
          const r3d_lit_node_t* leaf, unsigned mask, const planef_t* planes, planef_t depth, uint16_t* out, int count,
          r3d_depth_fit_t* fit) {
    for (int i = 0; i < leaf->count; i++) {
        const int c = leaf->first + i;
        if (every || r3d_lod_drawn_blending(mesh, c, lod_coarse, blending)) {
            count = cull_cluster(mesh, c, mask, planes, depth, out, count, fit);
        }
    }
    return count;
}

/* The first cluster from `lo` whose own group is at least `g`: the coarse
 * clusters run in the order of their own group. */
static int
group_run(const r3d_lit_mesh_t* mesh, int lo, uint16_t g) {
    int hi = mesh->cluster_count;
    while (lo < hi) {
        const int mid = lo + ((hi - lo) / 2);
        if (mesh->cluster_lod[mid].own < g) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    return lo;
}

/* Groups come in rising order, so each search starts where the last run
 * ended. Inlined into one copy per caller, so a literal NULL `blending`
 * leaves no blend test in the cut. */
static inline __attribute__((always_inline)) int
cull_cut(const r3d_lit_mesh_t* mesh, const uint32_t* lod_coarse, const uint32_t* blending, const planef_t* planes,
         planef_t depth, uint16_t* out, int count, r3d_depth_fit_t* fit, int* tested) {
    int from = mesh->lod_coarse_first;
    for (int w = 0; w < (int)BITS32_WORDS(mesh->lod_group_count); w++) {
        for (uint32_t bits = lod_coarse[w] | (blending != NULL ? blending[w] : 0U); bits != 0; bits &= bits - 1U) {
            const uint16_t g = (uint16_t)((w * BITS32_WORD_BITS) + __builtin_ctz(bits));
            int c = group_run(mesh, from, g);
            for (; c < mesh->cluster_count && mesh->cluster_lod[c].own == g; c++) {
                const uint16_t parent = mesh->cluster_lod[c].parent;
                if (parent == R3D_LOD_NONE || !bits32_get(lod_coarse, parent)) {
                    *tested += 1;
                    count = cull_cluster(mesh, c, PLANE_FRUSTUM_ALL, planes, depth, out, count, fit);
                }
            }
            from = c;
        }
    }
    return count;
}

/* The lens's frustum, its top and bottom moved out by `padding` pixels' worth at each depth: a ribbon is drawn no
 * narrower than a pixel, so it can reach the first or last row from outside. */
static void
curve_frustum(const r3d_lens_t* lens, float padding, planef_t planes[PLANE_FRUSTUM_COUNT]) {
    r3d_lens_frustum(lens, planes);
    const planef_t depth = r3d_lens_depth_plane(lens);
    for (int p = PLANE_FRUSTUM_TOP; p <= PLANE_FRUSTUM_BOTTOM; p++) {
        planes[p].normal = vec3f_madd(depth.normal, padding, planes[p].normal);
        planes[p].d = fmaf(padding, depth.d, planes[p].d);
    }
}

void
r3d_pipeline_mark_curve_runs(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, r3d_pipeline_work_t* work,
                             float row_padding, uint32_t* curve_state) {
    uint32_t* runs = r3d_lod_curve_runs(mesh, curve_state);
    if (runs == NULL) {
        return;
    }
    planef_t* planes = work->cull.planes;
    curve_frustum(lens, row_padding, planes);
    for (int i = 0; i < R3D_CURVE_RUNS(mesh->curve_count); i++) {
        const box3f_t box = box3f_from_box3s(mesh->curve_runs[i], 1.0F);
        unsigned mask = PLANE_FRUSTUM_ALL;
        (void)bits32_put(runs, i, !box3f_outside_planes(box, planes, PLANE_FRUSTUM_COUNT, &mask));
    }
}

int
r3d_pipeline_fit_curves(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, r3d_pipeline_work_t* work,
                        r3d_depth_fit_t* fit, float row_padding, r3d_pipeline_curve_row_t* visible, size_t* segments,
                        uint32_t* curve_state, int first, int end) {
    const r3d_curve_set_t set = r3d_lit_mesh_curves(mesh);
    const uint32_t* runs = r3d_lod_curve_runs(mesh, curve_state);
    planef_t* planes = work->cull.planes;
    curve_frustum(lens, row_padding, planes);
    const planef_t depth = r3d_lens_depth_plane(lens);
    int count = 0;
    int run = -1;
    unsigned crossing = PLANE_FRUSTUM_ALL; /* the planes the run's box crosses, all its curves can */
    for (int i = first; i < end; i++) {
        if (!r3d_lod_curve_in_view(runs, &i)) {
            continue;
        }
        if (runs != NULL && i / R3D_CURVE_RUN != run) {
            run = i / R3D_CURVE_RUN;
            crossing = PLANE_FRUSTUM_ALL;
            (void)box3f_outside_planes(box3f_from_box3s(mesh->curve_runs[run], 1.0F), planes, PLANE_FRUSTUM_COUNT,
                                       &crossing);
        }
        if (set.curves[i].count < 2 || (curve_state != NULL && bits32_get(curve_state, i))) {
            continue;
        }
        R3D_PATH_ADD(curve_boxes, 1);
        const box3f_t box = box3f_from_box3s(r3d_curve_box(&set.curves[i]), 1.0F);
        unsigned mask = crossing;
        if (!box3f_outside_planes(box, planes, PLANE_FRUSTUM_COUNT, &mask)) {
            const uint16_t kept = (uint16_t)(r3d_curve_kept_knots(set, i, curve_state) - 1);
            visible[count++] = (r3d_pipeline_curve_row_t){(uint16_t)i, kept};
            *segments += kept;
            fit_inside(box, planes, mask, depth, fit);
        }
    }
    return count;
}

int
r3d_pipeline_cull_cut(const r3d_lit_mesh_t* mesh, const uint32_t* lod_coarse, const uint32_t* blending,
                      const planef_t* planes, planef_t depth, uint16_t* out, int count, r3d_depth_fit_t* fit,
                      int* tested) {
    return blending == NULL ? cull_cut(mesh, lod_coarse, NULL, planes, depth, out, count, fit, tested)
                            : cull_cut(mesh, lod_coarse, blending, planes, depth, out, count, fit, tested);
}

/* The walk, inlined into one copy per caller as cull_cut() is. */
static inline __attribute__((always_inline)) int
cull_walk(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint32_t* lod_coarse, const uint32_t* blending,
          uint16_t* out, r3d_pipeline_work_t* work, r3d_depth_fit_t* fit) {
    planef_t* planes = work->cull.planes;
    r3d_lens_frustum(lens, planes);
    const planef_t depth = r3d_lens_depth_plane(lens);

    walk_entry_t* stack = work->cull.stack;
    int top = 0;
    /* With the levels laid out apart, the walk covers level 0 and the cut's
     * coarse clusters come from their groups. */
    const int start = mesh->lod_finest_root;
    /* Nothing coarse: level 0's tree, like a mesh without levels, holds only
     * what is drawn, so the walk tests no level and there is no cut. */
    const bool cut = lod_coarse != NULL
                     && (r3d_lod_any(lod_coarse, mesh->lod_group_count)
                         || (blending != NULL && r3d_lod_any(blending, mesh->lod_group_count)));
    const bool every = r3d_lod_finest_untested(mesh, cut);
    stack[top++] = (walk_entry_t){(uint16_t)start, PLANE_FRUSTUM_ALL};
    int count = 0;
    while (top > 0) {
        const walk_entry_t entry = stack[--top];
        const r3d_lit_node_t* node = &mesh->nodes[entry.node];
        unsigned mask = entry.mask;
        if (mask != 0
            && box3f_outside_planes(box3f_from_box3s(node->bounds, 1.0F), planes, PLANE_FRUSTUM_COUNT, &mask)) {
            continue;
        }
        if (!node->leaf) {
            top = push_children(mesh, lens, node, mask, stack, top);
            continue;
        }
        count = cull_leaf(mesh, lod_coarse, blending, every, node, mask, planes, depth, out, count, fit);
    }
    if (start != 0 && cut) {
        int tested = 0;
        count = cull_cut(mesh, lod_coarse, blending, planes, depth, out, count, fit, &tested);
    }
    return count;
}

int
r3d_pipeline_cull(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint32_t* lod_coarse, uint16_t* out,
                  r3d_pipeline_work_t* work, r3d_depth_fit_t* fit) {
    return cull_walk(mesh, lens, lod_coarse, NULL, out, work, fit);
}

/* The dither's walk, kept out of the plain one's code. */
static __attribute__((noinline, cold)) int
cull_walk_blending(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint32_t* lod_coarse,
                   const uint32_t* blending, uint16_t* out, r3d_pipeline_work_t* work, r3d_depth_fit_t* fit) {
    return cull_walk(mesh, lens, lod_coarse, blending, out, work, fit);
}

int
r3d_pipeline_cull_blending(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint32_t* lod_coarse,
                           const uint32_t* blending, uint16_t* out, r3d_pipeline_work_t* work, r3d_depth_fit_t* fit) {
    return blending == NULL ? r3d_pipeline_cull(mesh, lens, lod_coarse, out, work, fit)
                            : cull_walk_blending(mesh, lens, lod_coarse, blending, out, work, fit);
}

/* The rebuilt path clips to GUARD_PIXELS from the origin, inside what
 * r3d_span takes; the fast path keeps vertices within FAST_PIXELS, inside
 * the guard, so a clip never cuts an edge that a fast triangle shares. */
#define RANGE_PIXELS (R3D_SPAN_RANGE >> R3D_SUBPIXEL_SHIFT)
#define GUARD_PIXELS (RANGE_PIXELS - 16)
#define FAST_PIXELS  (GUARD_PIXELS - 16)
#define FAST_LO      (R3D_SNAP_BIAS - (float)(FAST_PIXELS * R3D_SUBPIXEL))
#define FAST_HI      (R3D_SNAP_BIAS + (float)(FAST_PIXELS * R3D_SUBPIXEL))

_Static_assert(R3D_SPAN_RANGE > FAST_PIXELS * R3D_SUBPIXEL, "FAST bit range test requires positive FAST_LO");

/* Positive floats order like their bits; negatives and NaNs fall outside the span. */
static inline bool
biased_inside_fast(uint32_t bits, uint32_t lo_bits, uint32_t hi_bits) {
    return (uint32_t)(bits - lo_bits - 1U) < hi_bits - lo_bits - 1U;
}

typedef struct {
    float x, y; /* subpixels plus R3D_SNAP_BIAS */
} biased_t;

/* The one place a position becomes a biased screen position, so both paths
 * snap alike. x and y are in subpixels; r is 1/z. */
static inline __attribute__((always_inline)) biased_t
biased_screen(const r3d_lens_t* lens, float x, float y, float r) {
    return (biased_t){fmaf(x, r, lens->snap_cx), fmaf(y, r, lens->snap_cy)};
}

static inline __attribute__((always_inline)) vec3f_t
transform_position(const mat4f_t* screen, const int16_t p[3]) {
    return mat4f_apply(screen, (vec3f_t){(float)p[0], (float)p[1], (float)p[2]});
}

/* The reciprocal seed's Newton correction can turn +infinity into NaN. */
static __attribute__((noinline, cold, const)) bool
recover_projection(float z, float x, float y) {
    return mathf_bits(z) == mathf_bits(INFINITY) && isfinite(x) && isfinite(y);
}

static inline __attribute__((always_inline)) void
transform_store(const r3d_lens_t* lens, r3d_pipeline_vertex_t* out, vec3f_t l, biased_t b, bool inside_x, bool inside_y,
                float iz, int* y0, int* y1, bool* unbounded, bool boxed, int* x0, int* x1, float* nearest,
                bool recover) {
    if (l.z <= lens->project.near_z) {
        out->iz = 0.0F;
        *unbounded = true;
        return;
    }
    if (!(inside_x && inside_y)) {
        if (!recover || !recover_projection(l.z, l.x, l.y)) {
            out->iz = -1.0F;
            *unbounded = true;
            return;
        }
        b = (biased_t){lens->snap_cx, lens->snap_cy};
        iz = 0.0F;
    }
    out->sx = (int16_t)r3d_span_unbias(b.x);
    out->sy = (int16_t)r3d_span_unbias(b.y);
    out->iz = iz;
    *y0 = mathi_min(out->sy, *y0);
    *y1 = mathi_max(out->sy, *y1);
    if (boxed) {
        *x0 = mathi_min(out->sx, *x0);
        *x1 = mathi_max(out->sx, *x1);
        *nearest = mathf_max(out->iz, *nearest);
    }
}

typedef struct {
    biased_t b;
    bool inside_x, inside_y;
    float iz;
} transform_projection_t;

static inline __attribute__((always_inline)) transform_projection_t
transform_project(const r3d_lens_t* lens, vec3f_t l, float r, uint32_t lo_bits, uint32_t hi_bits) {
    const biased_t b = biased_screen(lens, l.x, l.y, r);
    return (transform_projection_t){b, biased_inside_fast(mathf_bits(b.x), lo_bits, hi_bits),
                                    biased_inside_fast(mathf_bits(b.y), lo_bits, hi_bits), lens->depth_near * r};
}

/* Vertex `l`, in screen space, projected and stored at `out`, widening the
 * cluster's rows, columns and depth. */
static inline __attribute__((always_inline)) void
transform_vertex(const r3d_lens_t* lens, r3d_pipeline_vertex_t* out, vec3f_t l, uint32_t lo_bits, uint32_t hi_bits,
                 bool boxed, int* x0, int* x1, int* y0, int* y1, float* iz, bool* unbounded, bool recover) {
    const transform_projection_t p = transform_project(lens, l, mathf_recip(l.z), lo_bits, hi_bits);
    transform_store(lens, out, l, p.b, p.inside_x, p.inside_y, p.iz, y0, y1, unbounded, boxed, x0, x1, iz, recover);
}

static inline __attribute__((always_inline)) r3d_pipeline_rows_t
transform_cluster(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const mat4f_t* screen, const r3d_lit_cluster_t* c,
                  r3d_pipeline_vertex_t* cs, uint32_t lo_bits, uint32_t hi_bits, bool boxed, bool recover) {
    const int end = c->vertex_first + c->vertex_count;
    int x0 = INT16_MAX;
    int x1 = INT16_MIN;
    int y0 = INT16_MAX;
    int y1 = INT16_MIN;
    float iz = 0.0F;
    bool unbounded = false;
    int v = c->vertex_first;
    for (; v + 1 < end; v += 2) {
        FRAME_LAP("r3d.transform.apply");
        const vec3f_t l0 = transform_position(screen, mesh->positions[v]);
        const vec3f_t l1 = transform_position(screen, mesh->positions[v + 1]);
        FRAME_LAP("r3d.transform.project");
        const float r0 = mathf_recip(l0.z);
        const float r1 = mathf_recip(l1.z);
        const transform_projection_t p0 = transform_project(lens, l0, r0, lo_bits, hi_bits);
        const transform_projection_t p1 = transform_project(lens, l1, r1, lo_bits, hi_bits);
        transform_store(lens, &cs[v - c->vertex_first], l0, p0.b, p0.inside_x, p0.inside_y, p0.iz, &y0, &y1, &unbounded,
                        boxed, &x0, &x1, &iz, recover);
        transform_store(lens, &cs[v + 1 - c->vertex_first], l1, p1.b, p1.inside_x, p1.inside_y, p1.iz, &y0, &y1,
                        &unbounded, boxed, &x0, &x1, &iz, recover);
    }
    for (; v < end; v++) {
        FRAME_LAP("r3d.transform.apply");
        const vec3f_t l = transform_position(screen, mesh->positions[v]);
        FRAME_LAP("r3d.transform.project");
        transform_vertex(lens, &cs[v - c->vertex_first], l, lo_bits, hi_bits, boxed, &x0, &x1, &y0, &y1, &iz,
                         &unbounded, recover);
    }
    FRAME_LAP("r3d.transform.cluster");
    return (r3d_pipeline_rows_t){
        (int16_t)x0, (int16_t)y0, (int16_t)x1, (int16_t)y1, boxed ? r3d_span_depth_limit(iz) : 0, unbounded, 0};
}

/* Cluster `cluster`'s step toward its morph targets at `weight`, in
 * R3D_LOD_MORPH_ONEths of a delta tick: the weight times its 1 << shift. */
static inline int32_t
morph_step(const r3d_lit_mesh_t* mesh, int cluster, int weight) {
    return (int32_t)weight << mesh->morph_shift[cluster];
}

/* A position `step` of the way to its morph target, in fixed point:
 * R3D_LOD_MORPH_ONE units to a tick, so the lerp is integer. */
static inline __attribute__((always_inline)) vec3f_t
morphed_position(const int16_t p[3], const int8_t d[3], int32_t step) {
    return (vec3f_t){(float)((p[0] * R3D_LOD_MORPH_ONE) + (d[0] * step)),
                     (float)((p[1] * R3D_LOD_MORPH_ONE) + (d[1] * step)),
                     (float)((p[2] * R3D_LOD_MORPH_ONE) + (d[2] * step))};
}

/* transform_cluster() for a cluster blending toward its parent's coarse
 * surface: the rarer case, one vertex at a time. */
static __attribute__((noinline)) r3d_pipeline_rows_t
transform_morphed(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const mat4f_t* screen, int cluster, int weight,
                  r3d_pipeline_vertex_t* cs, uint32_t lo_bits, uint32_t hi_bits, bool boxed) {
    const r3d_lit_cluster_t* c = &mesh->clusters[cluster];
    const int32_t step = morph_step(mesh, cluster, weight);
    const float unit = 1.0F / (float)R3D_LOD_MORPH_ONE;
    const mat4f_t fixed = mat4f_scale_columns(*screen, (vec3f_t){unit, unit, unit});
    int x0 = INT16_MAX;
    int x1 = INT16_MIN;
    int y0 = INT16_MAX;
    int y1 = INT16_MIN;
    float iz = 0.0F;
    bool unbounded = false;
    for (int v = c->vertex_first; v < c->vertex_first + c->vertex_count; v++) {
        const vec3f_t l = mat4f_apply(&fixed, morphed_position(mesh->positions[v], mesh->morph_delta[v], step));
        transform_vertex(lens, &cs[v - c->vertex_first], l, lo_bits, hi_bits, boxed, &x0, &x1, &y0, &y1, &iz,
                         &unbounded, true);
    }
    return (r3d_pipeline_rows_t){
        (int16_t)x0, (int16_t)y0,    (int16_t)x1, (int16_t)y1, boxed ? r3d_span_depth_limit(iz) : 0,
        unbounded,   (uint8_t)weight};
}

/* Rows that bound nothing: a cluster whose dither band draws no level. */
#define ROWS_NONE ((r3d_pipeline_rows_t){INT16_MAX, INT16_MAX, INT16_MIN, INT16_MIN, 0, false, 0})
_Static_assert(R3D_LOD_MORPH_ONE <= UINT8_MAX, "a weight fits r3d_pipeline_rows_t.blend");

/* Cluster `c`, which takes part in the blend: morphed by its weight, or
 * transformed and marked with its dither band. A band that draws nothing
 * skips the transform where rows are kept. Returns false to leave the
 * cluster to the plain transform: weight none, or no rows to mark. */
static __attribute__((noinline)) bool
blend_cluster(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const mat4f_t* screen, const r3d_lod_morph_t* morph,
              int c, r3d_pipeline_vertex_t* cs, r3d_pipeline_rows_t* row, uint32_t lo_bits, uint32_t hi_bits,
              bool boxed) {
    if (!morph->dither) {
        const int weight = r3d_lod_morph_weight(morph, mesh, c);
        if (weight == 0) {
            return false;
        }
        const r3d_pipeline_rows_t r = transform_morphed(mesh, lens, screen, c, weight, cs, lo_bits, hi_bits, boxed);
        if (row != NULL) {
            *row = r;
        }
        return true;
    }
    if (row == NULL) {
        return false;
    }
    const uint8_t band = r3d_lod_dither_band(morph, mesh, c);
    if (band != 0 && r3d_lod_dither_empty(band)) {
        *row = ROWS_NONE;
        row->blend = band;
        return true;
    }
    *row = transform_cluster(mesh, lens, screen, &mesh->clusters[c], cs, lo_bits, hi_bits, boxed, true);
    row->blend = band;
    return true;
}

static inline __attribute__((always_inline)) void
transform_clusters(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const mat4f_t* screen,
                   const r3d_lod_morph_t* morph, const uint16_t* clusters, int count, r3d_pipeline_vertex_t* cs,
                   r3d_pipeline_rows_t* rows, const int* offsets, bool boxed, bool recover) {
    const uint32_t lo_bits = mathf_bits(FAST_LO);
    const uint32_t hi_bits = mathf_bits(FAST_HI);
    for (int i = 0; i < count; i++) {
        const int c = clusters[i];
        const r3d_lit_cluster_t* cluster = &mesh->clusters[c];
        r3d_pipeline_vertex_t* vertices = cs + (offsets != NULL ? offsets[i] : cluster->vertex_first);
        r3d_pipeline_rows_t* row = rows == NULL ? NULL : &rows[offsets != NULL ? i : c];
        if (morph != NULL && r3d_lod_cluster_blends(morph, mesh, c)
            && blend_cluster(mesh, lens, screen, morph, c, vertices, row, lo_bits, hi_bits, boxed)) {
            continue;
        }
        const r3d_pipeline_rows_t r =
            transform_cluster(mesh, lens, screen, cluster, vertices, lo_bits, hi_bits, boxed, recover);
        if (row != NULL) {
            *row = r;
        }
    }
}

/* The transform of a view that skips hidden clusters, boxing each one. */
static RENDER_SKIP_ATTR __attribute__((noinline)) void
transform_boxed(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const mat4f_t* screen, const uint16_t* clusters,
                int count, r3d_pipeline_vertex_t* cs, r3d_pipeline_rows_t* rows) {
    transform_clusters(mesh, lens, screen, NULL, clusters, count, cs, rows, NULL, true, false);
}

/* Keep the plain recovery stack independent of the morph stack. */
static __attribute__((noinline, cold)) void
transform_nonfinite(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const mat4f_t* screen, const uint16_t* clusters,
                    int count, r3d_pipeline_vertex_t* cs, r3d_pipeline_rows_t* rows, bool boxed) {
    transform_clusters(mesh, lens, screen, NULL, clusters, count, cs, rows, NULL, boxed, true);
}

/* The transform of an instance in a blend, kept out of the plain one's code. */
static __attribute__((noinline, cold)) void
transform_blending(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const r3d_lod_morph_t* morph,
                   const uint16_t* clusters, int count, r3d_pipeline_vertex_t* cs, r3d_pipeline_rows_t* rows,
                   bool boxed) {
    const mat4f_t screen = mat4f_scale_rows(lens->m, (vec3f_t){R3D_SUBPIXEL, R3D_SUBPIXEL, 1});
    transform_clusters(mesh, lens, &screen, morph, clusters, count, cs, rows, NULL, boxed, true);
}

/* Bound the absolute depth terms over the signed position ticks, leaving
 * room for rounding so the ordinary vertex loops can omit recovery. */
static __attribute__((noinline)) bool
prepare_transform_screen(mat4f_t* screen, const r3d_lens_t* lens) {
    *screen = mat4f_scale_rows(lens->m, (vec3f_t){R3D_SUBPIXEL, R3D_SUBPIXEL, 1});
    const float limit = (FLT_MAX / 2.0F) / ((float)(MAT3F_AXES + 1) * -(float)INT16_MIN);
    const float* depth = screen->m[MAT3F_AXES - 1];
    return fabsf(depth[0]) <= limit && fabsf(depth[1]) <= limit && fabsf(depth[2]) <= limit
           && fabsf(depth[MAT3F_AXES]) <= limit;
}

void RENDER_IRAM_ATTR
r3d_pipeline_transform(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                       r3d_pipeline_vertex_t* cs, r3d_pipeline_rows_t* rows, bool boxed) {
    mat4f_t screen;
    if (!prepare_transform_screen(&screen, lens)) {
        transform_nonfinite(mesh, lens, &screen, clusters, count, cs, rows, boxed);
    } else if (boxed) {
        transform_boxed(mesh, lens, &screen, clusters, count, cs, rows);
    } else {
        transform_clusters(mesh, lens, &screen, NULL, clusters, count, cs, rows, NULL, false, false);
    }
}

void
r3d_pipeline_transform_morphed(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const r3d_lod_morph_t* morph,
                               const uint16_t* clusters, int count, r3d_pipeline_vertex_t* cs,
                               r3d_pipeline_rows_t* rows, bool boxed) {
    if (morph == NULL || !morph->enabled) {
        r3d_pipeline_transform(mesh, lens, clusters, count, cs, rows, boxed);
    } else {
        transform_blending(mesh, lens, morph, clusters, count, cs, rows, boxed);
    }
}

void
r3d_pipeline_transform_packed(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const r3d_lod_morph_t* morph,
                              const uint16_t* clusters, int count, const int* offsets, r3d_pipeline_vertex_t* cs,
                              r3d_pipeline_rows_t* rows, bool boxed) {
    mat4f_t screen;
    const bool finite = prepare_transform_screen(&screen, lens);
    transform_clusters(mesh, lens, &screen, morph, clusters, count, cs, rows, offsets, boxed, !finite || morph != NULL);
}

int
r3d_pipeline_vertex_count(const r3d_pipeline_part_t* parts, int part_count) {
    int total = 0;
    for (int p = 0; p < part_count; p++) {
        for (int i = 0; i < parts[p].count; i++) {
            total += parts[p].mesh->clusters[parts[p].clusters[i]].vertex_count;
        }
    }
    return total;
}

int
r3d_pipeline_transform_split(const r3d_pipeline_part_t* parts, int part_count, int total, int first_permille) {
    int prefix = 0;
    int position = 0;
    for (int p = 0; p < part_count; p++) {
        for (int i = 0; i < parts[p].count; i++) {
            prefix += parts[p].mesh->clusters[parts[p].clusters[i]].vertex_count;
            position++;
            if ((int64_t)prefix * JOB_SHARE_PERMILLE >= (int64_t)total * first_permille) {
                return position;
            }
        }
    }
    return position;
}

#define DRAW_SPLIT_BUCKETS 64

static void
draw_split_add(int* weight, int height, int first, int last, int cost) {
    const int bucket_first = first * DRAW_SPLIT_BUCKETS / height;
    const int bucket_last = last * DRAW_SPLIT_BUCKETS / height;
    weight[bucket_first] += cost;
    weight[bucket_last + 1] -= cost;
}

static int64_t
draw_split_histogram(int* weight, const r3d_pipeline_part_t* part, int height, bool packed) {
    const r3d_lit_mesh_t* mesh = part->mesh;
    const uint16_t* clusters = part->clusters;
    int64_t triangle_rows = 0;
    for (int i = 0; i < part->count; i++) {
        const r3d_pipeline_rows_t* r = &part->rows[packed ? i : clusters[i]];
        const int first = mathi_clamp(r->unbounded ? 0 : r->y0 / R3D_SUBPIXEL, 0, height - 1);
        const int last = mathi_clamp(r->unbounded ? height - 1 : r->y1 / R3D_SUBPIXEL, 0, height - 1);
        const int cost = mesh->clusters[clusters[i]].triangle_count;
        draw_split_add(weight, height, first, last, cost);
        triangle_rows += (int64_t)cost * (last - first + 1);
    }
    return triangle_rows;
}

static int
draw_split_row(const int* weight, int height, int top_permille) {
    int total = 0;
    int current = 0;
    for (int bucket = 0; bucket < DRAW_SPLIT_BUCKETS; bucket++) {
        current += weight[bucket];
        total += current;
    }
    if (total == 0) {
        return height / 2;
    }
    const int64_t target = (int64_t)total * top_permille;
    current = 0;
    int prefix = 0;
    for (int bucket = 0; bucket < DRAW_SPLIT_BUCKETS; bucket++) {
        current += weight[bucket];
        if (current > 0 && (int64_t)(prefix + current) * JOB_SHARE_PERMILLE >= target) {
            const int64_t bucket_weight = (int64_t)current * JOB_SHARE_PERMILLE;
            const int64_t position = ((bucket * bucket_weight) + target) - ((int64_t)prefix * JOB_SHARE_PERMILLE);
            return mathi_clamp((int)(position * height / (bucket_weight * DRAW_SPLIT_BUCKETS)), 1, height - 1);
        }
        prefix += current;
    }
    return height / 2;
}

static int
draw_split(const r3d_pipeline_part_t* parts, int part_count, const r3d_curve_draw_list_t* curves, int height,
           int top_permille, int* out_weight, bool packed) {
    assert(top_permille >= 0 && top_permille <= JOB_SHARE_PERMILLE);
    int weight[DRAW_SPLIT_BUCKETS + 1] = {0};
    int64_t triangle_rows = 0;
    for (int p = 0; p < part_count; p++) {
        triangle_rows += draw_split_histogram(weight, &parts[p], height, packed);
    }
    if (curves != NULL) {
        for (int i = 0; i < curves->count; i++) {
            const r3d_curve_segment_t* segment = &curves->segments[curves->order[i]];
            draw_split_add(weight, height, segment->first_row, segment->end_row - 1, 1);
        }
    }
    if (out_weight != NULL) {
        *out_weight = triangle_rows > INT_MAX ? INT_MAX : (int)triangle_rows;
    }
    return draw_split_row(weight, height, top_permille);
}

int
r3d_pipeline_draw_split(const r3d_pipeline_part_t* parts, int part_count, const r3d_curve_draw_list_t* curves,
                        int height, int top_permille, int* out_weight) {
    return draw_split(parts, part_count, curves, height, top_permille, out_weight, false);
}

int
r3d_pipeline_draw_split_packed(const r3d_pipeline_part_t* parts, int part_count, const r3d_curve_draw_list_t* curves,
                               int height, int top_permille, int* out_weight) {
    return draw_split(parts, part_count, curves, height, top_permille, out_weight, true);
}

static r3d_span_vertex_t
project(const r3d_lens_t* lens, const clip_vertex_t* v) {
    /* Scaling by 16 is exact: (16*x)*r == x*(16*r), and (d/16)*(16*r) == d*r,
     * so lens-space clip vertices and the screen rows snap and encode depth alike. */
    const float r = mathf_recip(v->z);
    const biased_t b = biased_screen(lens, v->x * R3D_SUBPIXEL, v->y * R3D_SUBPIXEL, r);
    return (r3d_span_vertex_t){r3d_span_unbias(b.x), r3d_span_unbias(b.y), lens->depth_near * r, v->r, v->g, v->b};
}

/* One Sutherland-Hodgman pass (Sutherland and Hodgman 1974): the polygon's part on the plane's inside. */
static int
clip_to_plane(const planef_t* p, const clip_vertex_t* in, int n, clip_vertex_t* out) {
    int m = 0;
    for (int i = 0; i < n; i++) {
        const clip_vertex_t* a = &in[i];
        const clip_vertex_t* b = &in[(i + 1) % n];
        const float da = planef_distance(*p, (vec3f_t){a->x, a->y, a->z});
        const float db = planef_distance(*p, (vec3f_t){b->x, b->y, b->z});
        if (da >= 0.0F) {
            out[m++] = *a;
        }
        if ((da >= 0.0F) != (db >= 0.0F)) {
            const float t = da / (da - db);
            out[m++] = (clip_vertex_t){mathf_lerp(a->x, b->x, t), mathf_lerp(a->y, b->y, t), mathf_lerp(a->z, b->z, t),
                                       mathf_lerp(a->r, b->r, t), mathf_lerp(a->g, b->g, t), mathf_lerp(a->b, b->b, t),
                                       mathf_lerp(a->u, b->u, t), mathf_lerp(a->v, b->v, t)};
        }
    }
    return m;
}

/* Guard planes are evaluated in lens space. */
static const mat4f_t LENS_SPACE = MAT4F_IDENTITY;

/* The near plane, then the screen's guard band: every corner left projects
 * inside what r3d_span takes. */
static int
clip_to_guard(r3d_pipeline_work_t* work, int n) {
    clip_vertex_t* poly = work->clip.poly;
    const planef_t* planes = work->clip.planes;
    clip_vertex_t* other = work->clip.other;
    for (int p = 0; p < PLANE_FRUSTUM_COUNT && n >= 3; p++) {
        n = clip_to_plane(&planes[p], poly, n, other);
        memcpy(poly, other, sizeof(clip_vertex_t) * (size_t)n);
    }
    return n;
}

/* How one cluster's triangles draw. A bit a copy never sets, or always
 * sets, folds away in that copy; DRAW_BOUNDED is chosen per cluster. */
enum {
    DRAW_BOUNDED = 1U << 0,  /* every vertex passed the near and range tests: no iz tests */
    DRAW_WRITES = 1U << 1,   /* the target's writers follow each fill */
    DRAW_SKIPPING = 1U << 2, /* clusters behind drawn depth are skipped; fills cap depth */
    DRAW_TEXTURED = 1U << 3, /* the mesh's marked triangles of a cluster with a material draw textured */
};

typedef unsigned draw_mode_t;

/* One triangle, then the target's writers over it with DRAW_WRITES; through
 * `screen` (r3d_span_screen_triangle()) unless 0. Every fast caller passes a
 * literal 0, so its copy tests no mask. */
static inline __attribute__((always_inline)) void
fill_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
              const r3d_span_vertex_t* c, uint32_t face, draw_mode_t mode, uint16_t screen) {
    FRAME_LAP("r3d.draw.set_up");
    if (screen != 0) {
        r3d_span_screen_triangle(target, a, b, c, face, screen, false);
        if ((mode & DRAW_WRITES) != 0) {
            r3d_span_screen_triangle(target, a, b, c, face, screen, true);
        }
        return;
    }
    if ((mode & DRAW_SKIPPING) != 0) {
        r3d_span_capped_triangle(target, a, b, c, face);
    } else if (face == R3D_SPAN_FACE_NONE) {
        r3d_span_triangle(target, a, b, c);
    } else {
        r3d_span_triangle_solid(target, a, b, c, (uint16_t)face);
    }
    FRAME_LAP("r3d.draw.cluster");
    if ((mode & DRAW_WRITES) != 0) {
        r3d_span_triangle_write(target, a, b, c, face != R3D_SPAN_FACE_NONE);
    }
}

/* The clip polygon cut to the guard planes and projected into
 * work->clip.projected: its corner count, 0 when nothing is left or it faces
 * away; `back` says whether it is seen from behind. */
static inline __attribute__((always_inline)) int
projected_polygon(const r3d_lens_t* lens, bool double_sided, r3d_pipeline_work_t* work, bool* back) {
    const clip_vertex_t* poly = work->clip.poly;
    const int n = clip_to_guard(work, 3);
    if (n < 3) {
        return 0;
    }
    r3d_span_vertex_t* s = work->clip.projected;
    int64_t area2 = 0;
    for (int i = 0; i < n; i++) {
        s[i] = project(lens, &poly[i]);
    }
    for (int i = 1; i + 1 < n; i++) {
        area2 += signed_area2(s[0].x, s[0].y, s[i].x, s[i].y, s[i + 1].x, s[i + 1].y);
    }
    *back = area2 >= 0;
    return !double_sided && area2 >= 0 ? 0 : n;
}

static inline __attribute__((always_inline)) bool
rows_miss_target(const r3d_pipeline_rows_t* r, const r3d_span_target_t* target) {
    return !r->unbounded
           && (r->y1 < target->rows.first_row * R3D_SUBPIXEL
               || r->y0 > gfx_target_end_row(&target->rows) * R3D_SUBPIXEL);
}

/* Drawn nearest first, a cluster behind what is already drawn is skipped
 * before any of its triangles is tested. Its box holds every centre its
 * triangles cover, as r3d_span_extent() finds them. Out of line, so its box
 * stays off the stack of the draw it guards while that draw fills, and in
 * flash: once a cluster, it costs too little to earn IRAM. */
__attribute__((noinline)) bool
r3d_pipeline_cluster_hidden(const r3d_pipeline_rows_t* r, const r3d_span_target_t* target) {
    if (r->unbounded) {
        return false;
    }
    /* + 1: a tag writer also writes where the fill's depth equals what is there. */
    return r3d_span_hidden(target, (int32_t)r->depth + 1,
                           r3d_span_window_box(target, r3d_span_centres(r->x0, r->y0, r->x1, r->y1)));
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
static __attribute__((noinline)) void
report_hidden_skip(const r3d_pipeline_rows_t* rows, unsigned cluster, const r3d_span_target_t* target,
                   const r3d_hidden_slice_t* slice) {
    const recti_t box = r3d_span_window_box(target, r3d_span_centres(rows->x0, rows->y0, rows->x1, rows->y1));
    if (!recti_is_empty(box)) {
        slice->report(slice->report_state, slice->entry, (int)cluster, slice->slice);
    }
}
#endif

/* Rows outside the target's skip a cluster always; with DRAW_SKIPPING, so
 * does depth already drawn over its box. */
static inline __attribute__((always_inline)) bool
cluster_skipped(const r3d_pipeline_rows_t* r, unsigned cluster, const r3d_span_target_t* target, draw_mode_t mode) {
    if (rows_miss_target(r, target)) {
        return true;
    }
    const bool hidden = (mode & DRAW_SKIPPING) != 0 && r3d_pipeline_cluster_hidden(r, target);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    if (hidden && target->hidden != NULL) {
        report_hidden_skip(r, cluster, target, target->hidden);
    }
#endif
    return hidden;
}

/* Whether the triangles of cluster `c` seen from behind show its back colours
 * (docs/assets/formats/LMSH.md): it is double-sided and the mesh has them. */
static inline __attribute__((always_inline)) bool
shows_back(const r3d_lit_mesh_t* mesh, const r3d_lit_cluster_t* c) {
    return c->double_sided && (mesh->back_colors != NULL || mesh->back_face_colors != NULL);
}

/* Vertex `v`'s colour on the side `back` names: its back colour in cluster
 * `back`, or with NULL its front one. */
static inline __attribute__((always_inline)) const uint8_t*
side_colour(const r3d_lit_mesh_t* mesh, const r3d_lit_cluster_t* back, int v) {
    return back == NULL ? mesh->colors[v] : mesh->back_colors[back->back_first + v - back->vertex_first];
}

/* Triangle `t`'s face colour on the side `back` names, as side_colour(). */
static inline __attribute__((always_inline)) uint32_t
side_face(const r3d_lit_mesh_t* mesh, const r3d_lit_cluster_t* back, int t, uint32_t face) {
    return back == NULL || face == R3D_SPAN_FACE_NONE
               ? face
               : mesh->back_face_colors[back->back_first + t - back->triangle_first];
}

/* The cluster holding triangle `t`: the clusters tile the triangles in
 * order (r3d_lit_mesh_from_asset() checks it), so a binary search finds it. */
static __attribute__((noinline, cold)) const r3d_lit_cluster_t*
cluster_of_triangle(const r3d_lit_mesh_t* mesh, int t) {
    int lo = 0;
    int hi = mesh->cluster_count - 1;
    while (lo < hi) {
        const int mid = (lo + hi + 1) / 2;
        if (mesh->clusters[mid].triangle_first <= t) {
            lo = mid;
        } else {
            hi = mid - 1;
        }
    }
    return &mesh->clusters[lo];
}

/* Vertex `v`'s colour on the selected side, blended toward its coarse
 * landing by `weight` / R3D_LOD_MORPH_ONE. Its own frame keeps the blend's
 * scratch space off the stack before fill. */
static __attribute__((noinline)) void
morphed_colour(const r3d_lit_mesh_t* mesh, const r3d_lit_cluster_t* back, int v, int weight, uint8_t out[3]) {
    const uint8_t* from = side_colour(mesh, back, v);
    if (weight == 0 || mesh->morph_landing == NULL) {
        out[0] = from[0];
        out[1] = from[1];
        out[2] = from[2];
        return;
    }
    const r3d_lit_landing_t at = mesh->morph_landing[v];
    const uint16_t* corner = mesh->triangles[at.triangle];
    const r3d_lit_cluster_t* landing = back == NULL ? NULL : cluster_of_triangle(mesh, at.triangle);
    const r3d_lit_cluster_t* side = landing != NULL && landing->double_sided ? landing : NULL;
    const uint8_t* to_corner[3] = {side_colour(mesh, side, corner[0]), side_colour(mesh, side, corner[1]),
                                   side_colour(mesh, side, corner[2])};
    const int w[3] = {at.weight[0], at.weight[1], (int)LMOR_WEIGHT_WHOLE - at.weight[0] - at.weight[1]};
    for (int k = 0; k < 3; k++) {
        const int to = ((w[0] * to_corner[0][k]) + (w[1] * to_corner[1][k]) + (w[2] * to_corner[2][k])
                        + ((int)LMOR_WEIGHT_WHOLE / 2))
                       / (int)LMOR_WEIGHT_WHOLE;
        out[k] = (uint8_t)(from[k] + (((to - from[k]) * weight) / R3D_LOD_MORPH_ONE));
    }
}

/* Only rebuilds need these planes. Keep their setup in flash to preserve
 * the hot-path IRAM budget. */
static __attribute__((noinline, cold)) void
build_rebuild_planes(const r3d_lens_t* lens, r3d_pipeline_work_t* work) {
    const gfx_target_t* target = work->clip.pending_draw_window;
    const float g = (float)GUARD_PIXELS;
    const rectf_t window = rectf_from_edges(0.0F, (float)target->first_row, (float)target->attachment[0].width,
                                            (float)gfx_target_end_row(target));
    planef_frustum(&LENS_SPACE, &lens->project, rectf_from_edges(-g, -g, g, g), work->clip.planes);
    planef_frustum(&LENS_SPACE, &lens->project, window, work->clip.draw_window);
    work->clip.pending_draw_window = NULL;
}

/* Transform the three corners, morphed by `weight`, into lens space.
 * Return whether any part of the triangle can lie in the draw's window. */
static __attribute__((noinline, cold)) bool
rebuild_in_draw_window(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* tri,
                       r3d_pipeline_work_t* work, int cluster, int weight) {
    if (work->clip.pending_draw_window != NULL) {
        build_rebuild_planes(lens, work);
    }
    vec3f_t* corners = work->clip.corners;
    const int32_t step = weight != 0 ? morph_step(mesh, cluster, weight) : 0;
    const float unit = 1.0F / (float)R3D_LOD_MORPH_ONE;
    for (int k = 0; k < R3D_SPAN_CORNERS; k++) {
        const int16_t* at = mesh->positions[tri[k]];
        const vec3f_t p = weight != 0 ? vec3f_scale(morphed_position(at, mesh->morph_delta[tri[k]], step), unit)
                                      : (vec3f_t){(float)at[0], (float)at[1], (float)at[2]};
        corners[k] = mat4f_apply(&lens->m, p);
    }
    for (int p = 0; p < PLANE_FRUSTUM_COUNT; p++) {
        const planef_t plane = work->clip.draw_window[p];
        if (planef_distance(plane, corners[0]) < 0.0F && planef_distance(plane, corners[1]) < 0.0F
            && planef_distance(plane, corners[2]) < 0.0F) {
            return false;
        }
    }
    return true;
}

/* The chart side_corners() takes for an untextured triangle. */
#define UNTEXTURED (-1)

/* Rebuild the corners into the clip polygon with the colours of the side
 * `back` names, morphed by `weight`, and UVs in `chart` unless UNTEXTURED. */
static inline __attribute__((always_inline)) void
side_corners(const r3d_lit_mesh_t* mesh, const uint16_t* tri, uint32_t face, r3d_pipeline_work_t* work, int cluster,
             int weight, int chart, const r3d_lit_cluster_t* back) {
    for (int k = 0; k < R3D_SPAN_CORNERS; k++) {
        uint8_t blended[3];
        if (weight != 0 && face == R3D_SPAN_FACE_NONE) {
            morphed_colour(mesh, back, tri[k], weight, blended);
        }
        const uint8_t* rgb = face != R3D_SPAN_FACE_NONE ? (const uint8_t[3]){0, 0, 0}
                             : weight != 0              ? blended
                                                        : side_colour(mesh, back, tri[k]);
        const vec3f_t p = work->clip.corners[k];
        const vec2f_t uv = chart == UNTEXTURED ? vec2f_zero() : r3d_texture_uv(mesh->texturing, cluster, chart, tri[k]);
        work->clip.poly[k] = (clip_vertex_t){p.x, p.y, p.z, rgb[0], rgb[1], rgb[2], uv.x, uv.y};
    }
}

/* Rebuild a triangle that needs clipping, then return its projected
 * corner count, or 0 when clipped away or culled. Projection determines
 * its facing. A back with separate colours is rebuilt with its own vertex
 * colours or selects its own flat colour. */
static inline __attribute__((always_inline)) int
rebuilt_polygon(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, int t, uint32_t* face, const r3d_lit_cluster_t* c,
                r3d_pipeline_work_t* work, int cluster, int weight, int chart) {
    const uint16_t* tri = mesh->triangles[t];
    if (!rebuild_in_draw_window(mesh, lens, tri, work, cluster, weight)) {
        return 0;
    }
    side_corners(mesh, tri, *face, work, cluster, weight, chart, NULL);
    bool back = false;
    const int n = projected_polygon(lens, c->double_sided, work, &back);
    if (n == 0 || !back || !shows_back(mesh, c)) {
        return n;
    }
    if (*face != R3D_SPAN_FACE_NONE) {
        /* A flat triangle draws its face colour alone: the polygon stands. */
        *face = side_face(mesh, c, t, *face);
        return n;
    }
    side_corners(mesh, tri, *face, work, cluster, weight, chart, c);
    return projected_polygon(lens, true, work, &back);
}

static inline __attribute__((always_inline)) void
draw_clipped(int n, uint32_t face, const r3d_span_target_t* target, r3d_pipeline_work_t* work, uint16_t screen) {
    const r3d_span_vertex_t* s = work->clip.projected;
    for (int i = 1; i + 1 < n; i++) {
        fill_triangle(target, &s[0], &s[i], &s[i + 1], face,
                      (target->writer_count != 0 ? DRAW_WRITES : 0U) | (target->skip_hidden ? DRAW_SKIPPING : 0U),
                      screen);
    }
}

/* Flattened: the blended copy shares its clip and projection, and a cold
 * function would otherwise call them rather than take them inline. */
static __attribute__((noinline, cold, flatten)) void
draw_rebuilt(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, int t, uint32_t face, const r3d_lit_cluster_t* c,
             const r3d_span_target_t* target, r3d_pipeline_work_t* work) {
    FRAME_LAP("r3d.draw.clip");
    const int n = rebuilt_polygon(mesh, lens, t, &face, c, work, 0, 0, UNTEXTURED);
    draw_clipped(n, face, target, work, 0U);
    FRAME_LAP("r3d.draw.cluster");
}

/* Its own frame, so the morph maths is off the stack before the fill. */
static __attribute__((noinline, cold)) int
morphed_polygon(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, int t, uint32_t* face, const r3d_lit_cluster_t* c,
                r3d_pipeline_work_t* work, int cluster, int weight) {
    return rebuilt_polygon(mesh, lens, t, face, c, work, cluster, weight, UNTEXTURED);
}

/* draw_rebuilt() of a cluster in a blend: moved its work->clip.blend weight
 * toward its morph targets and drawn through its screen. */
static __attribute__((noinline, cold)) void
draw_rebuilt_blended(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, int t, uint32_t face,
                     const r3d_lit_cluster_t* c, const r3d_span_target_t* target, r3d_pipeline_work_t* work) {
    FRAME_LAP("r3d.draw.clip");
    const int n = morphed_polygon(mesh, lens, t, &face, c, work, work->clip.blend.cluster, work->clip.blend.weight);
    draw_clipped(n, face, target, work, work->clip.blend.screen);
    FRAME_LAP("r3d.draw.cluster");
}

/* A triangle's corners `v`, sources `tri`, as span vertices with the colours
 * of the side `back` names moved `weight` toward their morph targets; its own
 * frame, kept off the fill's. */
static __attribute__((noinline, cold)) void
morphed_vertices(const r3d_lit_mesh_t* mesh, const r3d_lit_cluster_t* back, const r3d_pipeline_vertex_t* const v[3],
                 const uint16_t* tri, int weight, r3d_span_vertex_t out[3]) {
    for (int k = 0; k < 3; k++) {
        uint8_t rgb[3];
        morphed_colour(mesh, back, tri[k], weight, rgb);
        out[k] = span_corner(v[k], rgb);
    }
}

/* Triangle `t`'s corners and fill, coloured by the side `back` names
 * (side_colour()). */
static inline __attribute__((always_inline)) void
fill_side(const r3d_lit_mesh_t* mesh, const r3d_pipeline_vertex_t* const v[3], int t, uint32_t face,
          const r3d_lit_cluster_t* back, const r3d_span_target_t* target, draw_mode_t mode, int weight,
          uint16_t screen) {
    const uint16_t* tri = mesh->triangles[t];
    r3d_span_vertex_t s[3];
    if (weight != 0 && face == R3D_SPAN_FACE_NONE) {
        morphed_vertices(mesh, back, v, tri, weight, s);
    } else {
        for (int k = 0; k < 3; k++) {
            const uint8_t* rgb =
                face == R3D_SPAN_FACE_NONE ? side_colour(mesh, back, tri[k]) : (const uint8_t[3]){0, 0, 0};
            s[k] = span_corner(v[k], rgb);
        }
    }
    fill_triangle(target, &s[0], &s[1], &s[2], side_face(mesh, back, t, face), mode, screen);
}

/* A triangle of double-sided cluster `c` seen from behind, in its back
 * colours: kept out of the draws' IRAM, whose front faces stay as tight. */
static __attribute__((noinline)) void
fill_back(const r3d_lit_mesh_t* mesh, const r3d_pipeline_vertex_t* const v[3], int t, uint32_t face,
          const r3d_lit_cluster_t* c, const r3d_span_target_t* target, draw_mode_t mode, int weight, uint16_t screen) {
    fill_side(mesh, v, t, face, c, target, mode, weight, screen);
}

/* fill_back() for the read-only plain draws, in six arguments: their
 * fill's mode is fixed, so the call from the draws' IRAM passes all in
 * registers. */
static __attribute__((noinline)) void
fill_back_reading(const r3d_lit_mesh_t* mesh, const r3d_pipeline_vertex_t* const v[3], int t, uint32_t face,
                  const r3d_lit_cluster_t* c, const r3d_span_target_t* target) {
    fill_side(mesh, v, t, face, c, target, 0U, 0, 0U);
}

static __attribute__((noinline)) void
fill_back_skipping(const r3d_lit_mesh_t* mesh, const r3d_pipeline_vertex_t* const v[3], int t, uint32_t face,
                   const r3d_lit_cluster_t* c, const r3d_span_target_t* target) {
    fill_side(mesh, v, t, face, c, target, DRAW_SKIPPING, 0, 0U);
}

/* Triangle `t` of cluster `c`, wholly in front of the near plane: seen from
 * behind, a double-sided one shows its back colours when the mesh has them,
 * picked here once a triangle by the winding, the side a fragment shader
 * reads as gl_FrontFacing or SV_IsFrontFace (docs/assets/formats/LMSH.md). */
static inline __attribute__((always_inline)) void
draw_in_front(const r3d_lit_mesh_t* mesh, const r3d_pipeline_vertex_t* const v[3], int t, uint32_t face,
              const r3d_lit_cluster_t* c, const r3d_span_target_t* target, draw_mode_t mode, int weight,
              uint16_t screen) {
    FRAME_LAP("r3d.draw.tests");
    /* The writing draw takes the test inline, which keeps its frame at its
     * stack chain's budget; the reading draws leave it to the compiler, whose
     * choice keeps their triangle loop as tight. */
    if ((mode & DRAW_WRITES) != 0 ? misses_every_centre_inlined(v[0], v[1], v[2], target)
                                  : misses_every_centre(v[0], v[1], v[2], target)) {
        FRAME_LAP("r3d.draw.cluster");
        return;
    }
    const int32_t area2 = signed_area2(v[0]->sx, v[0]->sy, v[1]->sx, v[1]->sy, v[2]->sx, v[2]->sy);
    if (facing_away(area2, c->double_sided)) {
        FRAME_LAP("r3d.draw.cluster");
        return;
    }
    FRAME_LAP("r3d.draw.vertices");
    /* Past facing_away(), a triangle seen from behind is double-sided, and
     * a mesh has back colours (back_count) only for such clusters. */
    if (area2 >= 0 && mesh->back_count != 0) {
        if (weight != 0 || screen != 0 || (mode & DRAW_WRITES) != 0) {
            fill_back(mesh, v, t, face, c, target, mode, weight, screen);
        } else if ((mode & DRAW_SKIPPING) != 0) {
            fill_back_skipping(mesh, v, t, face, c, target);
        } else {
            fill_back_reading(mesh, v, t, face, c, target);
        }
        return;
    }
    fill_side(mesh, v, t, face, NULL, target, mode, weight, screen);
}

/* A triangle wholly in front of the near plane; `blends` is a literal, so
 * the plain copy passes no weight and no screen. */
static inline __attribute__((always_inline)) void
draw_whole(const r3d_lit_mesh_t* mesh, const r3d_pipeline_vertex_t* const v[3], int t, uint32_t face,
           const r3d_lit_cluster_t* c, const r3d_span_target_t* target, draw_mode_t mode,
           const r3d_pipeline_work_t* work, bool blends) {
    draw_in_front(mesh, v, t, face, c, target, mode, blends ? work->clip.blend.weight : 0,
                  blends ? work->clip.blend.screen : 0U);
}

/* A triangle the near plane cuts, rebuilt; `blends` is a literal, so each
 * copy calls one rebuild, the blended one reading work->clip.blend. */
static inline __attribute__((always_inline)) void
draw_cut_by_near(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, int t, uint32_t face, const r3d_lit_cluster_t* c,
                 const r3d_span_target_t* target, r3d_pipeline_work_t* work, bool blends) {
    if (!blends) {
        draw_rebuilt(mesh, lens, t, face, c, target, work);
    } else {
        draw_rebuilt_blended(mesh, lens, t, face, c, target, work);
    }
}

/* Triangle `t`, wholly in front of the near plane, textured with chart
 * `chart` of its cluster `c`: one texture both ways (as glTF doubleSided),
 * lit by the colours of the side seen. */
static __attribute__((noinline)) void
draw_textured_whole(const r3d_lit_mesh_t* mesh, const r3d_pipeline_vertex_t* const v[3], int t,
                    const r3d_lit_cluster_t* c, int chart, const r3d_span_target_t* target, r3d_pipeline_work_t* work) {
    if (misses_every_centre(v[0], v[1], v[2], target)) {
        return;
    }
    const int32_t area2 = signed_area2(v[0]->sx, v[0]->sy, v[1]->sx, v[1]->sy, v[2]->sx, v[2]->sy);
    if (facing_away(area2, c->double_sided)) {
        return;
    }
    const int cluster = (int)(c - mesh->clusters);
    const r3d_lit_cluster_t* back = area2 >= 0 && shows_back(mesh, c) ? c : NULL;
    const uint16_t* tri = mesh->triangles[t];
    const r3d_texture_t* texture = r3d_texture_chart_material(mesh->texturing, cluster, chart);
    r3d_span_vertex_t* const s = work->clip.projected;
    vec2f_t* const uv = work->clip.uv;
    for (int k = 0; k < 3; k++) {
        s[k] = span_corner(v[k], side_colour(mesh, back, tri[k]));
        uv[k] = r3d_texture_uv(mesh->texturing, cluster, chart, tri[k]);
    }
    FRAME_LAP("r3d.draw.set_up");
    r3d_span_textured_triangle_with(target, &s[0], &s[1], &s[2], uv, texture, &work->clip.texture);
    FRAME_LAP("r3d.draw.cluster");
}

/* A textured triangle the near plane cuts, rebuilt and clipped as a plain
 * one is, its UVs cut with it. */
static __attribute__((noinline, cold)) void
draw_textured_cut(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, int t, const r3d_lit_cluster_t* c, int chart,
                  const r3d_span_target_t* target, r3d_pipeline_work_t* work) {
    const int cluster = (int)(c - mesh->clusters);
    uint32_t face = R3D_SPAN_FACE_NONE;
    const int n = rebuilt_polygon(mesh, lens, t, &face, c, work, cluster, 0, chart);
    if (n < R3D_SPAN_CORNERS) {
        return;
    }
    const r3d_texture_t* texture = r3d_texture_chart_material(mesh->texturing, cluster, chart);
    const clip_vertex_t* poly = work->clip.poly;
    const r3d_span_vertex_t* s = work->clip.projected;
    for (int i = 1; i + 1 < n; i++) {
        vec2f_t* const uv = work->clip.uv;
        uv[0] = (vec2f_t){poly[0].u, poly[0].v};
        uv[1] = (vec2f_t){poly[i].u, poly[i].v};
        uv[2] = (vec2f_t){poly[i + 1].u, poly[i + 1].v};
        FRAME_LAP("r3d.draw.set_up");
        r3d_span_textured_triangle_with(target, &s[0], &s[i], &s[i + 1], uv, texture, &work->clip.texture);
        FRAME_LAP("r3d.draw.cluster");
    }
}

/* A textured triangle of chart `chart`: whole, cut by the near plane, or
 * nothing when it lies behind it. Out of line, so the plain loop holds one
 * call for it. */
static __attribute__((noinline)) void
draw_textured(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const r3d_pipeline_vertex_t* const v[3], int t,
              const r3d_lit_cluster_t* c, int chart, bool bounded, const r3d_span_target_t* target,
              r3d_pipeline_work_t* work) {
    if (bounded || (v[0]->iz > 0.0F && v[1]->iz > 0.0F && v[2]->iz > 0.0F)) {
        draw_textured_whole(mesh, v, t, c, chart, target, work);
    } else if (v[0]->iz != 0.0F || v[1]->iz != 0.0F || v[2]->iz != 0.0F) {
        draw_textured_cut(mesh, lens, t, c, chart, target, work);
    }
}

/* Triangle `t`'s code with DRAW_TEXTURED, else R3D_TEXTURE_PLAIN. Under
 * the target's writers, and in a blend (`blends`), only a MASK1 chart draws
 * textured: an INDEX4 one draws plain there. A cut is coverage, so a MASK1
 * chart never draws plain; in a blend it draws whole, without the dither band
 * or the morph's colours. */
static inline __attribute__((always_inline)) unsigned
texture_code(const r3d_lit_mesh_t* mesh, int cluster, int t, draw_mode_t mode, bool blends) {
    if ((mode & DRAW_TEXTURED) == 0) {
        return R3D_TEXTURE_PLAIN;
    }
    const unsigned code = r3d_texture_triangle_code(mesh->texturing, t);
    return code != R3D_TEXTURE_PLAIN && ((mode & DRAW_WRITES) != 0 || blends)
                   && r3d_texture_chart_material(mesh->texturing, cluster, (int)code - 1)->format != R3D_TEXTURE_MASK1
               ? R3D_TEXTURE_PLAIN
               : code;
}

/* Triangles first to end - 1 of one cluster; with DRAW_TEXTURED, those
 * whose code names a chart textured with it. */
static inline __attribute__((always_inline)) void
draw_triangles(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const r3d_lit_cluster_t* c, int first, int end,
               const r3d_pipeline_vertex_t* cs, const r3d_span_target_t* target, draw_mode_t mode,
               r3d_pipeline_work_t* work, bool blends) {
    for (int t = first; t < end; t++) {
        const uint16_t* tri = mesh->triangles[t];
        const uint32_t face = mesh->face_colors == NULL ? R3D_SPAN_FACE_NONE : mesh->face_colors[t];
        const r3d_pipeline_vertex_t* const v[3] = {&cs[tri[0] - c->vertex_first], &cs[tri[1] - c->vertex_first],
                                                   &cs[tri[2] - c->vertex_first]};
        const unsigned code = texture_code(mesh, (int)(c - mesh->clusters), t, mode, blends);
        if (code != R3D_TEXTURE_PLAIN) {
            draw_textured(mesh, lens, v, t, c, (int)code - 1, (mode & DRAW_BOUNDED) != 0, target, work);
            continue;
        }
        /* Cluster-owned vertices all passed near and range tests with DRAW_BOUNDED. */
        if ((mode & DRAW_BOUNDED) != 0 || (v[0]->iz > 0.0F && v[1]->iz > 0.0F && v[2]->iz > 0.0F)) {
            draw_whole(mesh, v, t, face, c, target, mode, work, blends);
        } else if (v[0]->iz != 0.0F || v[1]->iz != 0.0F || v[2]->iz != 0.0F) {
            draw_cut_by_near(mesh, lens, t, face, c, target, work, blends);
        }
    }
}

/* How a draw treats a cluster whose rows carry a nonzero `blend`: the plain
 * draw never looks, the blended one reads it as a dither band or a weight. */
typedef enum { BLEND_NONE, BLEND_MORPH, BLEND_DITHER } blend_t;

/* The screen mask of a dither band: every pixel whose 4x4 threshold is inside it. */
static __attribute__((noinline, cold)) uint16_t
band_mask(uint8_t band) {
    const int lo = r3d_lod_dither_lo(band);
    const int hi = r3d_lod_dither_hi(band);
    uint16_t mask = 0;
    for (int y = 0; y < R3D_SPAN_SCREEN_SIDE; y++) {
        for (int x = 0; x < R3D_SPAN_SCREEN_SIDE; x++) {
            const int level = bayer4x4[y][x];
            if (level >= lo && level < hi) {
                mask |= (uint16_t)(1U << R3D_SPAN_SCREEN_BIT(x, y));
            }
        }
    }
    return mask;
}

/* Triangles [first, end) of a cluster in a blend: through its dither band's
 * screen door, nothing when the band draws no pixel, or moved toward its morph
 * targets, colours included. Inlined only into the blended draw copies,
 * the plain draw's copies passing BLEND_NONE, so it adds no frame to the
 * draw's stack chain. */
static inline __attribute__((always_inline)) void
draw_blended(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, int cluster, const r3d_pipeline_vertex_t* cs,
             const r3d_pipeline_rows_t* r, const r3d_span_target_t* target, draw_mode_t mode, r3d_pipeline_work_t* work,
             int first, int end, bool dither) {
    /* A zero `blend` draws plain here too, so the blended copies hold no plain one. */
    const bool banded = dither && r->blend != 0;
    const uint16_t screen = banded ? band_mask(r->blend) : 0U;
    if (banded && screen == 0) {
        return;
    }
    work->clip.blend.cluster = cluster;
    work->clip.blend.weight = dither ? 0 : r->blend;
    work->clip.blend.screen = screen;
    draw_triangles(mesh, lens, &mesh->clusters[cluster], first, end, cs, target, mode, work, true);
}

/* Each writer's value for this cluster and triangle, by its step. */
static void
retag(r3d_span_writer_t* writers, const r3d_span_writer_t* given, int count, uint32_t cluster, uint32_t triangle) {
    for (int k = 0; k < count; k++) {
        const uint32_t step = writers[k].step == R3D_SPAN_STEP_CLUSTER    ? cluster
                              : writers[k].step == R3D_SPAN_STEP_TRIANGLE ? triangle
                                                                          : 0U;
        writers[k].value = given[k].value + step;
    }
}

/* DRAW_TEXTURED when `mode` has it and cluster `cluster` draws plain: it has
 * no material, or the mesh no vertex colours to light one. A draw clears
 * what this returns from its mode. */
static inline __attribute__((always_inline)) draw_mode_t
untextured(const r3d_lit_mesh_t* mesh, int cluster, draw_mode_t mode) {
    return (mode & DRAW_TEXTURED) != 0
                   && (mesh->colors == NULL || mesh->texturing->cluster_material[cluster][0] == R3D_TEXTURE_NONE)
               ? DRAW_TEXTURED
               : 0U;
}

/* The draw for a target with writers, kept out of the hot one's code. */
static inline __attribute__((always_inline)) void
draw_writing_of(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
                draw_mode_t mode, r3d_pipeline_work_t* work, blend_t blend) {
    assert(target->writer_count <= GFX_ATTACHMENTS_FURTHER_MAX);
    r3d_span_writer_t* writers = work->clip.writers;
    r3d_span_target_t* writing = &work->clip.writing;
    *writing = *target;
    writing->writers = writers;
    bool per_triangle = false;
    for (int k = 0; k < target->writer_count; k++) {
        writers[k] = target->writers[k];
        per_triangle = per_triangle || writers[k].step == R3D_SPAN_STEP_TRIANGLE;
    }
    for (int i = 0; i < count; i++) {
        const r3d_lit_cluster_t* c = &mesh->clusters[clusters[i]];
        const int* offsets = work->clip.packed_offsets;
        const r3d_pipeline_rows_t* row = rows == NULL ? NULL : &rows[offsets != NULL ? i : clusters[i]];
        if (row != NULL && cluster_skipped(row, clusters[i], target, mode)) {
            continue;
        }
        const r3d_pipeline_vertex_t* vertices = cs + (offsets != NULL ? offsets[i] : c->vertex_first);
        /* Whole clusters, or one triangle at a time when a writer steps per
         * triangle, so it is retagged here and the cluster draw stays the
         * hot one's. */
        const int end = c->triangle_first + c->triangle_count;
        const int step = per_triangle ? 1 : c->triangle_count;
        for (int t = c->triangle_first; t < end; t += step) {
            retag(writers, target->writers, target->writer_count, clusters[i], (uint32_t)t);
            if (blend != BLEND_NONE) {
                draw_blended(mesh, lens, clusters[i], vertices, row, writing,
                             mode & ~untextured(mesh, clusters[i], mode), work, t, t + step, blend == BLEND_DITHER);
                continue;
            }
            /* No DRAW_BOUNDED: one more live value puts this frame over stack_chain_gate. */
            draw_triangles(mesh, lens, c, t, t + step, vertices, writing, mode & ~untextured(mesh, clusters[i], mode),
                           work, false);
        }
    }
}

static __attribute__((noinline, cold)) void
draw_writing(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
             const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
             r3d_pipeline_work_t* work) {
    draw_writing_of(mesh, lens, clusters, count, cs, rows, target,
                    DRAW_WRITES | (target->skip_hidden ? DRAW_SKIPPING : 0U)
                        | (mesh->texturing != NULL ? DRAW_TEXTURED : 0U),
                    work, BLEND_NONE);
}

static inline __attribute__((always_inline)) void
draw_reading_of(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
                draw_mode_t mode, r3d_pipeline_work_t* work, blend_t blend) {
    for (int i = 0; i < count; i++) {
        const int* offsets = work->clip.packed_offsets;
        const r3d_pipeline_rows_t* row = rows == NULL ? NULL : &rows[offsets != NULL ? i : clusters[i]];
        if (row != NULL && cluster_skipped(row, clusters[i], target, mode)) {
            continue;
        }
        const r3d_lit_cluster_t* c = &mesh->clusters[clusters[i]];
        const r3d_pipeline_vertex_t* vertices = cs + (offsets != NULL ? offsets[i] : c->vertex_first);
        const draw_mode_t bounded = row != NULL && !row->unbounded ? DRAW_BOUNDED : 0U;
        const draw_mode_t plain = untextured(mesh, clusters[i], mode);
        if (blend != BLEND_NONE) {
            draw_blended(mesh, lens, clusters[i], vertices, row, target, (mode | bounded) & ~plain, work,
                         c->triangle_first, c->triangle_first + c->triangle_count, blend == BLEND_DITHER);
            continue;
        }
        draw_triangles(mesh, lens, c, c->triangle_first, c->triangle_first + c->triangle_count, vertices, target,
                       (mode | bounded) & ~plain, work, false);
    }
}

static RENDER_IRAM_ATTR __attribute__((noinline)) void
draw_reading(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
             const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
             r3d_pipeline_work_t* work) {
    draw_reading_of(mesh, lens, clusters, count, cs, rows, target, 0U, work, BLEND_NONE);
}

/* The read-only draw of a view that skips hidden clusters. */
static RENDER_SKIP_ATTR __attribute__((noinline)) void
draw_reading_skipping(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                      const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
                      r3d_pipeline_work_t* work) {
    draw_reading_of(mesh, lens, clusters, count, cs, rows, target, DRAW_SKIPPING, work, BLEND_NONE);
}

/* The read-only draw of a textured mesh, out of the plain draws' code;
 * `skipping` is DRAW_SKIPPING or 0. */
static __attribute__((noinline, cold)) void
draw_reading_textured(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                      const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
                      r3d_pipeline_work_t* work) {
    const draw_mode_t skipping = target->skip_hidden ? DRAW_SKIPPING : 0U;
    draw_reading_of(mesh, lens, clusters, count, cs, rows, target, DRAW_TEXTURED | skipping, work, BLEND_NONE);
}

/* Chooses once per draw whether the target's writers follow each fill,
 * whether clusters behind drawn depth are skipped, and whether the mesh's
 * textures are drawn: under writers, only its MASK1 ones (texture_code()). */
static void
draw_clusters(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
              const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
              r3d_pipeline_work_t* work) {
    work->clip.pending_draw_window = &target->rows;
    if (target->writer_count != 0) {
        draw_writing(mesh, lens, clusters, count, cs, rows, target, work);
        return;
    }
    if (mesh->texturing != NULL) {
        draw_reading_textured(mesh, lens, clusters, count, cs, rows, target, work);
        return;
    }
    if (target->skip_hidden) {
        draw_reading_skipping(mesh, lens, clusters, count, cs, rows, target, work);
        return;
    }
    draw_reading(mesh, lens, clusters, count, cs, rows, target, work);
}

static __attribute__((noinline, cold)) void
draw_writing_blended(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                     const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
                     r3d_pipeline_work_t* work, blend_t blend) {
    draw_writing_of(mesh, lens, clusters, count, cs, rows, target,
                    DRAW_WRITES | (target->skip_hidden ? DRAW_SKIPPING : 0U)
                        | (mesh->texturing != NULL ? DRAW_TEXTURED : 0U),
                    work, blend);
}

static __attribute__((noinline, cold)) void
draw_reading_blended(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                     const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
                     r3d_pipeline_work_t* work, blend_t blend) {
    draw_reading_of(mesh, lens, clusters, count, cs, rows, target,
                    (target->skip_hidden ? DRAW_SKIPPING : 0U) | (mesh->texturing != NULL ? DRAW_TEXTURED : 0U), work,
                    blend);
}

/* The draw of an instance in a blend, kept out of the plain
 * draw's code and split as it is, so its stack chain is no deeper. */
static __attribute__((noinline, cold)) void
draw_clusters_blended(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                      const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
                      r3d_pipeline_work_t* work, bool dither) {
    assert(rows != NULL);
    work->clip.pending_draw_window = &target->rows;
    const blend_t blend = dither ? BLEND_DITHER : BLEND_MORPH;
    if (target->writer_count != 0) {
        draw_writing_blended(mesh, lens, clusters, count, cs, rows, target, work, blend);
    } else {
        draw_reading_blended(mesh, lens, clusters, count, cs, rows, target, work, blend);
    }
}

void
r3d_pipeline_draw(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                  const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target,
                  r3d_pipeline_work_t* work) {
    work->clip.packed_offsets = NULL;
    draw_clusters(mesh, lens, clusters, count, cs, rows, target, work);
}

void
r3d_pipeline_draw_blended(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                          const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows,
                          const r3d_span_target_t* target, r3d_pipeline_work_t* work, bool dither) {
    work->clip.packed_offsets = NULL;
    draw_clusters_blended(mesh, lens, clusters, count, cs, rows, target, work, dither);
}

void
r3d_pipeline_draw_packed(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const r3d_lod_morph_t* morph,
                         const uint16_t* clusters, int count, const int* offsets, const r3d_pipeline_vertex_t* cs,
                         const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target, r3d_pipeline_work_t* work) {
    int first = 0;
    while (first < count) {
        const bool blended = morph != NULL && r3d_lod_cluster_blends(morph, mesh, clusters[first]);
        int end = count;
        if (morph != NULL) {
            end = first + 1;
            while (end < count && r3d_lod_cluster_blends(morph, mesh, clusters[end]) == blended) {
                end++;
            }
        }
        work->clip.packed_offsets = offsets + first;
        if (blended) {
            draw_clusters_blended(mesh, lens, clusters + first, end - first, cs, rows + first, target, work,
                                  morph->dither);
        } else {
            draw_clusters(mesh, lens, clusters + first, end - first, cs, rows + first, target, work);
        }
        first = end;
    }
}
