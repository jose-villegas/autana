/*
 * r3d_pipeline: the stages raster_draw() runs to draw a r3d_lit_mesh_t
 * through a view: cluster culling, one transform per vertex, near-plane
 * clipping and r3d_span. Internal: render/ and any suite or host tool
 * include it.
 *
 * Split into stages so two cores can share a frame: r3d_pipeline_transform()
 * writes disjoint vertex ranges for disjoint cluster lists, and
 * r3d_pipeline_draw() only touches the rows of its own target. No
 * allocation and no file-scope state; every buffer is the caller's.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "core/job.h"
#include "display/viewport.h"
#include "math/geometry/planef.h"
#include "math/linear/mat4f.h"
#include "math/projection/projectf.h"
#include "math/scalar/float_bits.h"
#include "math/scalar/mathi.h"
#include "render/r3d_instance.h"
#include "render/r3d_lit_mesh.h"
#include "render/r3d_span.h"
#include "render/raster_attachment.h"
#include "render/raster_split.h"
#include "render/render_view.h"

/* A view made ready for one viewport and one mesh's position scale. */
typedef struct r3d_lens {
    mat4f_t m;          /* position ticks to lens space */
    projectf_t project; /* m already applies the focal lengths and turn, so lens space's pinhole is {1, -1}. */
    int width, height;
    float snap_cx, snap_cy; /* the centre in subpixels, plus R3D_SNAP_BIAS */
    float depth_near;       /* inverse-depth encoding scale */
    float focal_x, focal_y; /* pixels a view unit spans at unit depth, as m's rows apply them */
} r3d_lens_t;

/* Lens space's z is view depth: the plane z = 0, read in mesh ticks. */
static inline planef_t
r3d_lens_depth_plane(const r3d_lens_t* lens) {
    const float* f = lens->m.m[2];
    return (planef_t){{f[0], f[1], f[2]}, f[3]};
}

/* 8 bytes: the screen position is snapped to r3d_span's subpixels once, so
 * every test on it is exact. A triangle with a vertex that has no position
 * here is rebuilt from the mesh, as near clipping needs. */
typedef struct r3d_pipeline_vertex {
    int16_t sx, sy; /* 1/R3D_SUBPIXEL pixels, valid while iz > 0 */
    float iz;       /* depth_near / z; 0 behind the near plane, below 0 in front but too far off screen to snap */
} r3d_pipeline_vertex_t;

/* Scales the frame's ready basis to the mesh's position ticks. Depth is
 * encoded with depth_near = near_z until r3d_lens_set_depth_near(). */
void r3d_lens_init(r3d_lens_t* lens, const render_view_t* view, int position_scale);

/* The inverse-depth encoding's scale: a point at view depth z stores
 * depth_near / z, so depth_near is the nearest depth the 16 bits can tell
 * apart and the steps per unit at z are R3D_DEPTH_NEAREST depth_near / z^2.
 * Every instance of one picture is set from the picture's one value, a
 * backdrop with R3D_BACKDROP_DEPTH_GAIN of it; the clip plane stays near_z. */
static inline void
r3d_lens_set_depth_near(r3d_lens_t* lens, float depth_near) {
    lens->depth_near = depth_near;
}

/* Refits a lens made for one picture size to a render `width` by `height`
 * stretched back to it on the way out, each axis on its own, so a render
 * need not keep the picture's shape. */
void r3d_lens_fit(r3d_lens_t* lens, int width, int height);

/* Carries the mesh into the world first: the lens matrix is composed with the
 * model, so culling, transform and clipping see the mesh where it sits.
 * Call it after r3d_lens_init(), with the position scale of the mesh drawn. */
void r3d_lens_place(r3d_lens_t* lens, const mat4f_t* model, int position_scale);

/* Caller-owned workspace, reusable between culling and drawing. Concurrent
 * draws each need their own block, aligned as malloc provides. */
typedef struct r3d_pipeline_work r3d_pipeline_work_t;
size_t r3d_pipeline_work_bytes(void);

/* The planes of the lens's picture, in mesh ticks: near, then its four sides. */
static inline void
r3d_lens_frustum(const r3d_lens_t* lens, planef_t out[PLANE_FRUSTUM_COUNT]) {
    planef_frustum(&lens->m, &lens->project, rectf_from_edges(0.0F, 0.0F, (float)lens->width, (float)lens->height),
                   out);
}

typedef struct {
    uint32_t key;
    uint16_t entry;
    uint16_t cluster;
} raster_cluster_order_t;

/* The depth scale a picture's kept clusters allow, folded over its meshes:
 * depth_near starts at INFINITY (nothing kept) and only falls. */
typedef struct r3d_depth_fit {
    float near_z;     /* the clip plane, the least scale */
    float depth_near; /* inverse_depth_scale_fit(near_z, the nearest bound so far) */
    raster_cluster_order_t* order;
    uint16_t entry;
    bool backdrop;
} r3d_depth_fit_t;

static inline void
r3d_pipeline_keep(r3d_depth_fit_t* fit, int count, uint16_t cluster, float depth) {
    const uint32_t bits = mathf_bits(depth == 0 ? 0.0F : depth);
    const uint32_t key = bits ^ ((bits & MATHF_SIGN_BIT) ? UINT32_MAX : MATHF_SIGN_BIT);
    fit->order[count] = (raster_cluster_order_t){fit->backdrop ? UINT32_MAX : key, fit->entry, cluster};
}

/* The coarse clusters of the cut `lod_coarse` picks, for a mesh whose levels
 * are laid out apart (lod_finest_root set): those simplified from each coarse
 * group that belong to a fine group, or to none, written to `out` from
 * `count` where `planes` keep them, lowering `fit` as r3d_pipeline_cull()
 * does. Returns the new count and adds the clusters it box-tested to
 * `tested`. r3d_pipeline_cull() calls it after walking level 0. With
 * `blending` not NULL, those simplified from each blending group too. */
int r3d_pipeline_cull_cut(const r3d_lit_mesh_t* mesh, const uint32_t* lod_coarse, const uint32_t* blending,
                          const planef_t* planes, planef_t depth, uint16_t* out, int count, r3d_depth_fit_t* fit,
                          int* tested);

/* Walks the node tree and writes the clusters any part of which may be on
 * screen, roughly nearest first, returning how many. `out` holds
 * mesh->cluster_count entries. A `fit` not NULL is lowered to the scale of a
 * bound on the view depth of every kept cluster's box where the frustum keeps
 * it (box3f_plane_distance_min_inside() per plane the box crosses); a box
 * reaching the near plane gives near_z. Levels: what r3d_lod_drawn() draws
 * under `lod_coarse`, the finest when NULL. */
int r3d_pipeline_cull(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint32_t* lod_coarse, uint16_t* out,
                      r3d_pipeline_work_t* work, r3d_depth_fit_t* fit);

typedef struct {
    uint16_t index;
    uint16_t segments;
} r3d_pipeline_curve_row_t;

/* Lists the curves the lens keeps, adds their source segments, and lowers the optional depth fit. */
int r3d_pipeline_fit_curves(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, r3d_pipeline_work_t* work,
                            r3d_depth_fit_t* fit, float row_padding, r3d_pipeline_curve_row_t* visible,
                            size_t* segments, uint32_t* curve_state, int first, int end);

/* Marks the runs of `mesh`'s curves the lens keeps, for the pick and r3d_pipeline_fit_curves(). */
void r3d_pipeline_mark_curve_runs(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, r3d_pipeline_work_t* work,
                                  float row_padding, uint32_t* curve_state);
/* r3d_pipeline_cull() keeping what r3d_lod_drawn_blending() draws: both
 * levels of each group blending in `blending`, for the dither. */
int r3d_pipeline_cull_blending(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint32_t* lod_coarse,
                               const uint32_t* blending, uint16_t* out, r3d_pipeline_work_t* work,
                               r3d_depth_fit_t* fit);

/* The screen box a cluster's vertices span and the nearest depth its fill
 * can write, for a caller drawing only some rows, or over depth already
 * drawn, to skip it whole. A cluster with a vertex behind the near plane or
 * too far off screen to snap is unbounded, and never skipped. */
typedef struct {
    int16_t x0, y0, x1, y1; /* 1/R3D_SUBPIXEL pixels */
    uint16_t depth;         /* no depth its fill writes is nearer */
    bool unbounded;
    /* 0 drawn plain; else in a blend: its dither band (r3d_lod_dither_band()) where
     * the instance dithers, else the weight it was transformed with toward its
     * morph targets, up to R3D_LOD_MORPH_ONE. */
    uint8_t blend;
} r3d_pipeline_rows_t;

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
struct r3d_hidden_slice {
    raster_hidden_report_t report;
    void* report_state;
    int entry;
    unsigned slice;
};
#endif

/* True when every pixel of `target` under a cluster's box already holds
 * depth nearer than any its fill writes, so drawing it would change nothing,
 * attachments included. False for an unbounded cluster. */
bool r3d_pipeline_cluster_hidden(const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target);

/* `rows`, when not NULL, holds mesh->cluster_count entries and is filled for
 * each cluster transformed: its rows, and when `boxed` its columns and
 * depth, which only a target that skips hidden clusters reads. */
void r3d_pipeline_transform(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                            r3d_pipeline_vertex_t* cs, r3d_pipeline_rows_t* rows, bool boxed);

/* r3d_pipeline_transform() with each cluster blended toward its morph
 * targets by r3d_lod_morph_weight() (render/lod/r3d_lod.h); NULL blends none. */
struct r3d_lod_morph;
void r3d_pipeline_transform_morphed(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens,
                                    const struct r3d_lod_morph* morph, const uint16_t* clusters, int count,
                                    r3d_pipeline_vertex_t* cs, r3d_pipeline_rows_t* rows, bool boxed);

/* Packed buffers store a run's rows in list order and its vertices at the
 * supplied offsets into cs. The cluster IDs still belong to mesh. */
void r3d_pipeline_transform_packed(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens,
                                   const struct r3d_lod_morph* morph, const uint16_t* clusters, int count,
                                   const uint16_t* offsets, r3d_pipeline_vertex_t* cs, r3d_pipeline_rows_t* rows,
                                   bool boxed);

/* `rows` as r3d_pipeline_transform() filled it, boxed when
 * target->skip_hidden, or NULL to test every triangle. */
void r3d_pipeline_draw(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                       const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows,
                       const r3d_span_target_t* target, r3d_pipeline_work_t* work);

/* r3d_pipeline_draw() for an instance in a blend: the clusters whose `rows`
 * carry a dither band, with `dither`, or else a weight toward their morph
 * targets are drawn so. A mesh's MASK1 charts draw textured, whole; its
 * INDEX4 ones plain. Kept apart, so the plain draw tests no blend. */
void r3d_pipeline_draw_blended(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* clusters, int count,
                               const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows,
                               const r3d_span_target_t* target, r3d_pipeline_work_t* work, bool dither);

/* The ordered counterpart of the draw calls above, over packed buffers. */
void r3d_pipeline_draw_packed(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const struct r3d_lod_morph* morph,
                              const uint16_t* clusters, int count, const uint16_t* offsets,
                              const r3d_pipeline_vertex_t* cs, const r3d_pipeline_rows_t* rows,
                              const r3d_span_target_t* target, r3d_pipeline_work_t* work);

/* One mesh's visible clusters as the splits weigh them; several parts are
 * drawn as one, their clusters in part order. `rows` as transformed, or NULL
 * where only the transform split reads the part. */
typedef struct {
    const r3d_lit_mesh_t* mesh;
    const uint16_t* clusters;
    int count;
    const r3d_pipeline_rows_t* rows;
    const uint16_t* offsets; /* NULL for mesh order, otherwise packed rows and offsets into cs */
} r3d_pipeline_part_t;

/* Core-0 time each visible vertex saves when the transform splits: a fit of
 * the forked transform over the stress rows gives 25.6–26.1 us per batch plus
 * 190–215 ns per visible vertex (R² = 0.996). */
#define R3D_TRANSFORM_SPLIT_VERTEX_NS 200

int r3d_pipeline_vertex_count(const r3d_pipeline_part_t* parts, int part_count);

/* The length of the shortest prefix of the parts' clusters, counted across
 * them in order, holding at least first_permille / JOB_SHARE_PERMILLE of their
 * vertices; 0 when there are none. */
int r3d_pipeline_transform_split(const r3d_pipeline_part_t* parts, int part_count, int total, int first_permille);

/* Core-0 time each triangle-row saves when the draw splits: timed forked
 * against one core drawing every row, batches break even near 183
 * triangle-rows (a triangle-row is one triangle times one row it spans). */
#define R3D_DRAW_SPLIT_WEIGHT_NS 125
/* The least draw weight whose fork pays. */
#define R3D_DRAW_FORK_WEIGHT     ((JOB_FORK_JOIN_NS + R3D_DRAW_SPLIT_WEIGHT_NS - 1) / R3D_DRAW_SPLIT_WEIGHT_NS)

typedef struct r3d_curve_draw_list r3d_curve_draw_list_t;

/* A row assigning top_permille / JOB_SHARE_PERMILLE of estimated work to the
 * top slice, or the middle row with no work. The histogram weighs triangles
 * and ribbons per bucket. out_weight, when set, counts the clusters'
 * triangle-rows. */
int r3d_pipeline_draw_split(const r3d_pipeline_part_t* parts, int part_count, const r3d_curve_draw_list_t* curves,
                            int height, int top_permille, int* out_weight);

/* Pointer-bearing state needs host alignment without widening the board's
 * four-byte carve. */
#define R3D_PIPELINE_WORK_ALIGNMENT _Alignof(r3d_span_target_t)
