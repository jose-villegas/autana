#define RENDER_PRIVATE_COPY

#define r3d_span_small_fill_resolve   constant_resolve
#define r3d_span_small_fill_default   constant_default
#define r3d_span_triangle             constant_r3d_span_triangle
#define r3d_span_ribbon               constant_r3d_span_ribbon
#define r3d_span_line                 constant_r3d_span_line
#define r3d_span_triangle_solid       constant_r3d_span_triangle_solid
#define r3d_span_triangle_mean        constant_r3d_span_triangle_mean

#define r3d_span_triangle_cover       constant_r3d_span_triangle_cover
#define r3d_span_triangle_write       constant_r3d_span_triangle_write
#define r3d_span_capped_triangle      constant_r3d_span_capped_triangle
#define r3d_span_hidden               constant_r3d_span_hidden
#define r3d_span_plane_bound          constant_r3d_span_plane_bound
#define r3d_span_plane_in_range       constant_r3d_span_plane_in_range
#define r3d_span_uniform              constant_uniform
#define r3d_span_stop_after           constant_r3d_span_stop_after
#define r3d_lens_init                 constant_r3d_lens_init
#define r3d_lens_fit                  constant_r3d_lens_fit
#define r3d_lens_place                constant_r3d_lens_place
#define r3d_pipeline_work_bytes       constant_r3d_pipeline_work_bytes
#define r3d_pipeline_cull             constant_r3d_pipeline_cull
#define r3d_pipeline_cull_cut         constant_r3d_pipeline_cull_cut
#define r3d_pipeline_cull_blending    constant_r3d_pipeline_cull_blending
#define r3d_pipeline_fit_curves       constant_r3d_pipeline_fit_curves
#define r3d_pipeline_mark_curve_runs  constant_r3d_pipeline_mark_curve_runs
#define r3d_pipeline_vertex_count     constant_r3d_pipeline_vertex_count
#define r3d_pipeline_transform_split  constant_r3d_pipeline_transform_split
#define r3d_pipeline_draw_split       constant_r3d_pipeline_draw_split
#define r3d_pipeline_draw             constant_r3d_pipeline_draw
#define r3d_pipeline_draw_blended     constant_r3d_pipeline_draw_blended
#define r3d_pipeline_transform_packed constant_r3d_pipeline_transform_packed
#define r3d_pipeline_draw_packed      constant_r3d_pipeline_draw_packed
#define r3d_pipeline_cluster_hidden   constant_r3d_pipeline_cluster_hidden

#include <float.h>
#include <stdlib.h>
#include <string.h>
#include "asset/asset_pack.h"
#include "hash/crc32.h"
#include "render/r3d_span.h"

#include "render/code_layout.h"

/* Fills the pipeline asked for, counted on their way to the real ones. */
typedef struct {
    int plain, solid, capped;
} fill_counts_t;

static fill_counts_t fills;

static void
counted_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                 const r3d_span_vertex_t* c) {
    fills.plain++;
    constant_r3d_span_triangle(target, a, b, c);
}

static void
counted_triangle_solid(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                       const r3d_span_vertex_t* c, uint16_t color) {
    fills.solid++;
    constant_r3d_span_triangle_solid(target, a, b, c, color);
}

static void
counted_capped_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                        const r3d_span_vertex_t* c, uint32_t face) {
    fills.capped++;
    constant_r3d_span_capped_triangle(target, a, b, c, face);
}

/* The pipeline calls the counting fills; the suite's own calls reach the real ones. */
#undef r3d_span_triangle
#undef r3d_span_triangle_solid
#undef r3d_span_capped_triangle
#define r3d_span_triangle        counted_triangle
#define r3d_span_triangle_solid  counted_triangle_solid
#define r3d_span_capped_triangle counted_capped_triangle
#include "render/r3d_pipeline.c"
#undef r3d_span_triangle
#undef r3d_span_triangle_solid
#undef r3d_span_capped_triangle
#define r3d_span_triangle        constant_r3d_span_triangle
#define r3d_span_triangle_solid  constant_r3d_span_triangle_solid
#define r3d_span_capped_triangle constant_r3d_span_capped_triangle
/* Give the private inline ranges distinct names for the IRAM placement gate. */
#define r3d_span_triangle_impl   constant_r3d_span_triangle_impl
#define set_up_capped_fill       constant_set_up_capped_fill
#define walk_rows                constant_walk_rows
#include "r3d_pixel_lens.h"
#include "render/r3d_span.c"
#include "suites.h"
#include "testkit/cleanup.h"
#include "unity.h"

#define TEST_SIDE   8
#define TEST_PIXELS (TEST_SIDE * TEST_SIDE)

static uint16_t* pixels;
static r3d_pipeline_work_t* work;

typedef struct {
    r3d_span_small_fill_t resolved;
    r3d_pipeline_vertex_t transformed[6];
    r3d_span_vertex_t projected[4], front[3];
} clipped_fixture_t;

static clipped_fixture_t* clipped;

/* Meshes of flat triangles seen at their own pixels, drawn through the
 * pipeline. */
#define SCENE_W         64
#define SCENE_H         48
#define SCENE_CLUSTERS  5
#define SCENE_VERTICES  17
#define SCENE_TRIANGLES 7
#define SCENE_DRAWS     2

typedef struct {
    int16_t positions[SCENE_VERTICES][3];
    uint8_t colors[SCENE_VERTICES][3];
    uint16_t triangles[SCENE_TRIANGLES][3];
    r3d_lit_cluster_t clusters[SCENE_CLUSTERS];
    r3d_pipeline_vertex_t cs[SCENE_VERTICES];
    r3d_pipeline_rows_t rows[SCENE_CLUSTERS];
    uint16_t offsets[SCENE_CLUSTERS];
    int vertices, triangles_made, clusters_made;
} scene_t;

/* Colour, depth and tag: 16-bit planes of SCENE_W by SCENE_H each, per draw. */
#define PLANES_PER_DRAW 3

static scene_t* scene;
static uint16_t* planes;

static void
cleanup(void) {
    free(scene);
    scene = NULL;
    free(planes);
    planes = NULL;
    free(clipped);
    clipped = NULL;
    free(work);
    work = NULL;
    free(pixels);
    pixels = NULL;
}

static void
test_styles_match_pipeline_colours(void) {
    pixels = calloc(TEST_PIXELS * 4, sizeof(*pixels));
    suite_set_test_cleanup(cleanup);
    TEST_ASSERT_NOT_NULL(pixels);
    work = calloc(1, r3d_pipeline_work_bytes());
    TEST_ASSERT_NOT_NULL(work);
    TEST_ASSERT_EQUAL_UINT(8, sizeof(r3d_pipeline_vertex_t));
    static const int16_t positions[3][3] = {{0, 0, 2}, {1, 0, 2}, {0, 1, 2}};
    static const uint8_t colours[3][3] = {{255, 0, 0}, {0, 255, 0}, {0, 0, 255}};
    static const uint16_t triangle[3] = {0, 1, 2};
    static const r3d_lit_cluster_t cluster = {.vertex_count = 3, .double_sided = true};
    static const r3d_lit_mesh_t mesh = {
        .positions = positions, .colors = colours, .triangles = &triangle, .clusters = &cluster};
    const r3d_lens_t lens = {.m = mat4f_identity(),
                             .project = {1.0F, -1.0F, 0.0F, 0.0F, 1.0F},
                             .depth_near = 1.0F,
                             .snap_cx = R3D_SNAP_BIAS,
                             .snap_cy = R3D_SNAP_BIAS};
    r3d_pipeline_vertex_t transformed[3];
    uint16_t mesh_offsets[1];
    r3d_pipeline_mesh_offsets(&mesh, &(uint16_t){0}, 1, mesh_offsets);
    r3d_pipeline_transform_packed(&mesh, &lens, NULL, &(uint16_t){0}, 1, mesh_offsets, transformed, NULL, false);
    r3d_span_vertex_t reference[3];
    for (int k = 0; k < 3; k++) {
        transformed[k].sx = k == 1 ? TEST_SIDE * R3D_SUBPIXEL : 0;
        transformed[k].sy = k == 2 ? TEST_SIDE * R3D_SUBPIXEL : 0;
        reference[k] = (r3d_span_vertex_t){transformed[k].sx, transformed[k].sy, transformed[k].iz,
                                           colours[k][0],     colours[k][1],     colours[k][2]};
    }
    r3d_span_target_t expected = r3d_span_target(pixels, pixels + TEST_PIXELS, TEST_SIDE, 0, TEST_SIDE);
    r3d_span_target_t actual =
        r3d_span_target(pixels + TEST_PIXELS * 2, pixels + TEST_PIXELS * 3, TEST_SIDE, 0, TEST_SIDE);
    const r3d_pipeline_vertex_t* vertices[3] = {transformed, transformed + 1, transformed + 2};
    for (small_fill_style_t style = SMALL_FILL_FLAT; style < SMALL_FILL_STYLE_COUNT; style++) {
        r3d_span_small_fill_t resolved;
        r3d_span_small_fill_resolve(&resolved, (render_small_fill_settings_t){TEST_SIDE, 0, style});
        expected.small_fill = actual.small_fill = &resolved;
        memset(pixels, 0, TEST_PIXELS * 4 * sizeof(*pixels));
        r3d_span_triangle(&expected, reference, reference + 1, reference + 2);
        draw_in_front(&mesh, vertices, 0, R3D_SPAN_FACE_NONE, &cluster, &actual, 0U, 0, 0);
        TEST_ASSERT_EQUAL_MEMORY(pixels, pixels + TEST_PIXELS * 2, TEST_PIXELS * 2 * sizeof(*pixels));
        int coloured = 0;
        for (int i = 0; i < TEST_PIXELS; i++) {
            coloured += pixels[i] != 0;
        }
        TEST_ASSERT_GREATER_THAN(0, coloured);
    }
}

static void
test_clipped_and_mixed_clusters_keep_the_target_style(void) {
    pixels = calloc(TEST_PIXELS * 4, sizeof(*pixels));
    suite_set_test_cleanup(cleanup);
    TEST_ASSERT_NOT_NULL(pixels);
    work = calloc(1, r3d_pipeline_work_bytes());
    TEST_ASSERT_NOT_NULL(work);
    static const int16_t positions[6][3] = {{1, 1, 0}, {32, 0, 4}, {0, 32, 4}, {0, 0, 4}, {24, 0, 4}, {0, 24, 4}};
    static const uint8_t colors[6][3] = {{255, 0, 0},  {0, 255, 0},    {0, 0, 255},
                                         {32, 80, 96}, {128, 112, 48}, {224, 160, 144}};
    static const uint16_t triangles[2][3] = {{0, 1, 2}, {3, 4, 5}};
    const r3d_lit_cluster_t cluster = {.vertex_count = 6, .triangle_count = 2, .double_sided = true};
    const r3d_lit_mesh_t mesh = {
        .positions = positions, .colors = colors, .triangles = triangles, .clusters = &cluster};
    const r3d_lens_t lens = {.m = mat4f_identity(),
                             .project = {1.0F, -1.0F, 0.0F, 0.0F, 1.0F},
                             .depth_near = 1.0F,
                             .snap_cx = R3D_SNAP_BIAS,
                             .snap_cy = R3D_SNAP_BIAS};
    clipped = malloc(sizeof(*clipped));
    TEST_ASSERT_NOT_NULL(clipped);
    r3d_pipeline_vertex_t* transformed = clipped->transformed;
    uint16_t mesh_offsets[1];
    r3d_pipeline_mesh_offsets(&mesh, &(uint16_t){0}, 1, mesh_offsets);
    r3d_pipeline_transform_packed(&mesh, &lens, NULL, &(uint16_t){0}, 1, mesh_offsets, transformed, NULL, false);
    r3d_span_target_t* expected = suite_test_calloc(1, sizeof(*expected));
    r3d_span_target_t* actual = suite_test_calloc(1, sizeof(*actual));
    *expected = r3d_span_target(pixels, pixels + TEST_PIXELS, TEST_SIDE, 0, TEST_SIDE);
    *actual = r3d_span_target(pixels + TEST_PIXELS * 2, pixels + TEST_PIXELS * 3, TEST_SIDE, 0, TEST_SIDE);
    static const clip_vertex_t polygon[4] = {{8.75F, 0.75F, 1, 191.25F, 63.75F, 0, 0, 0},
                                             {32, 0, 4, 0, 255, 0, 0, 0},
                                             {0, 32, 4, 0, 0, 255, 0, 0},
                                             {0.75F, 8.75F, 1, 191.25F, 0, 63.75F, 0, 0}};
    uint32_t checksums[SMALL_FILL_STYLE_COUNT];
    for (small_fill_style_t style = SMALL_FILL_FLAT; style < SMALL_FILL_STYLE_COUNT; style++) {
        r3d_span_small_fill_t* resolved = &clipped->resolved;
        r3d_span_small_fill_resolve(resolved, (render_small_fill_settings_t){SMALL_FILL_CEILING_FAST, 0, style});
        expected->small_fill = actual->small_fill = resolved;
        for (int mixed = 0; mixed < 2; mixed++) {
            memset(pixels, 0, TEST_PIXELS * 4 * sizeof(*pixels));
            r3d_span_vertex_t* projected = clipped->projected;
            for (int k = 0; k < 4; k++) {
                projected[k] = project(&lens, &polygon[k]);
            }
            r3d_span_triangle(expected, projected, projected + 1, projected + 2);
            r3d_span_triangle(expected, projected, projected + 2, projected + 3);
            if (mixed) {
                r3d_span_vertex_t* front = clipped->front;
                for (int k = 0; k < 3; k++) {
                    const r3d_pipeline_vertex_t* v = transformed + k + 3;
                    front[k] =
                        (r3d_span_vertex_t){v->sx, v->sy, v->iz, colors[k + 3][0], colors[k + 3][1], colors[k + 3][2]};
                }
                r3d_span_triangle(expected, front, front + 1, front + 2);
            }
            work->clip.pending_draw_window = &actual->rows;
            draw_triangles(&mesh, &lens, &cluster, cluster.triangle_first, cluster.triangle_first + (mixed ? 2 : 1),
                           transformed, actual, 0U, work, false);
            TEST_ASSERT_EQUAL_MEMORY(pixels, pixels + TEST_PIXELS * 2, TEST_PIXELS * 2 * sizeof(*pixels));
            int covered = 0;
            for (int i = 0; i < TEST_PIXELS; i++) {
                covered += pixels[TEST_PIXELS + i] != R3D_DEPTH_EMPTY;
            }
            TEST_ASSERT_GREATER_THAN(0, covered);
        }
        checksums[style] = crc32_update(0, pixels, TEST_PIXELS * sizeof(*pixels));
        for (int previous = SMALL_FILL_FLAT; previous < (int)style; previous++) {
            TEST_ASSERT_NOT_EQUAL(checksums[previous], checksums[style]);
        }
    }
}

/* One cluster: a fan over `count` pixel corners at `z` ticks, all one colour. */
static void
scene_add(const float (*corners)[2], int count, int z, const uint8_t rgb[3]) {
    r3d_lit_cluster_t* c = &scene->clusters[scene->clusters_made++];
    *c = (r3d_lit_cluster_t){.vertex_first = (uint16_t)scene->vertices,
                             .vertex_count = (uint16_t)count,
                             .triangle_first = (uint16_t)scene->triangles_made,
                             .triangle_count = (uint16_t)(count - 2),
                             .double_sided = true};
    for (int k = 0; k < count; k++) {
        const int v = scene->vertices++;
        scene->positions[v][0] = (int16_t)(corners[k][0] * R3D_SUBPIXEL * (float)z);
        scene->positions[v][1] = (int16_t)(corners[k][1] * R3D_SUBPIXEL * (float)z);
        scene->positions[v][2] = (int16_t)z;
        memcpy(scene->colors[v], rgb, 3);
    }
    for (int k = 1; k + 1 < count; k++) {
        uint16_t* t = scene->triangles[scene->triangles_made++];
        t[0] = c->vertex_first;
        t[1] = (uint16_t)(c->vertex_first + k);
        t[2] = (uint16_t)(c->vertex_first + k + 1);
    }
}

static r3d_lit_mesh_t
scene_mesh(void) {
    return (r3d_lit_mesh_t){.positions = scene->positions,
                            .colors = scene->colors,
                            .triangles = scene->triangles,
                            .clusters = scene->clusters,
                            .vertex_count = scene->vertices,
                            .triangle_count = scene->triangles_made,
                            .cluster_count = scene->clusters_made,
                            .position_scale = 1};
}

static void
scene_transform(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const uint16_t* order, int count) {
    r3d_pipeline_mesh_offsets(mesh, order, count, scene->offsets);
    r3d_pipeline_transform_packed(mesh, lens, NULL, order, count, scene->offsets, scene->cs, scene->rows, true);
}

static void
scene_open(void) {
    suite_set_test_cleanup(cleanup);
    scene = calloc(1, sizeof(*scene));
    planes = calloc((size_t)PLANES_PER_DRAW * SCENE_DRAWS * SCENE_W * SCENE_H, sizeof(*planes));
    work = calloc(1, r3d_pipeline_work_bytes());
    TEST_ASSERT_NOT_NULL(scene);
    TEST_ASSERT_NOT_NULL(planes);
    TEST_ASSERT_NOT_NULL(work);
}

enum { PLANE_COLOUR, PLANE_DEPTH, PLANE_TAG };

/* The colour, depth or tag plane of draw `run`. */
static uint16_t*
plane(int run, int kind) {
    return planes + ((size_t)((run * PLANES_PER_DRAW) + kind) * SCENE_W * SCENE_H);
}

/* Writes its value where the fill's depth is the one in the depth plane. */
static void
tag_where_won(const r3d_span_writer_t* writer, const gfx_target_t* rows, int y, int x_first, int x_last, int32_t z,
              int32_t dz) {
    const image_t* attachment = &rows->attachment[writer->attachment];
    const uint16_t* depth = gfx_target_depth(rows, y);
    uint16_t* tag = (uint16_t*)((char*)attachment->pixels + ((size_t)(y - rows->first_row) * attachment->pitch));
    for (int x = x_first; x <= x_last; x++, z += dz) {
        if ((uint16_t)(z >> R3D_DEPTH_SHIFT) == depth[x]) {
            tag[x] = (uint16_t)writer->value;
        }
    }
}

#define TRANSFORM_REFERENCE_STEPS 257

static void
test_transform_matches_lens_projection_bits(void) {
    static const float scales[] = {0.03125F, 0.7F, 19.3F};
    const r3d_lit_cluster_t cluster = {.vertex_count = 1};
    const uint16_t index = 0;
    for (size_t scale = 0; scale < sizeof scales / sizeof scales[0]; scale++) {
        r3d_lens_t lens = {.m = mat4f_identity(),
                           .project.near_z = 1.0F,
                           .snap_cx = R3D_SNAP_BIAS + 0.75F,
                           .snap_cy = R3D_SNAP_BIAS - 0.25F};
        lens.m = mat4f_scale_rows(lens.m, (vec3f_t){scales[scale], -scales[scale], 1.0F});
        lens.m.m[0][1] = scales[scale];
        lens.m.m[1][0] = -scales[scale];
        r3d_lens_set_depth_near(&lens, scales[scale]);
        for (int i = 0; i < TRANSFORM_REFERENCE_STEPS; i++) {
            const int16_t positions[1][3] = {
                {(int16_t)(i - TRANSFORM_REFERENCE_STEPS / 2),
                 (int16_t)(TRANSFORM_REFERENCE_STEPS / 2 - i * i % TRANSFORM_REFERENCE_STEPS), (int16_t)i}};
            const r3d_lit_mesh_t mesh = {.positions = positions, .clusters = &cluster};
            r3d_pipeline_vertex_t out = {.sx = INT16_MIN, .sy = INT16_MIN};
            r3d_pipeline_rows_t rows;
            uint16_t mesh_offsets[1];
            r3d_pipeline_mesh_offsets(&mesh, &index, 1, mesh_offsets);
            r3d_pipeline_transform_packed(&mesh, &lens, NULL, &index, 1, mesh_offsets, &out, &rows, false);
            const vec3f_t l = mat4f_apply(&lens.m, (vec3f_t){positions[0][0], positions[0][1], positions[0][2]});
            if (l.z <= lens.project.near_z) {
                TEST_ASSERT_EQUAL_FLOAT(0.0F, out.iz);
                TEST_ASSERT_TRUE(rows.unbounded);
                continue;
            }
            const float inv = (float)R3D_SUBPIXEL * mathf_recip(l.z);
            const float bx = lens.snap_cx + l.x * inv;
            const float by = lens.snap_cy + l.y * inv;
            const bool fast = bx > FAST_LO && bx < FAST_HI && by > FAST_LO && by < FAST_HI;
            TEST_ASSERT_EQUAL(!fast, rows.unbounded);
            if (fast) {
                const float iz = (lens.depth_near / (float)R3D_SUBPIXEL) * inv;
                TEST_ASSERT_EQUAL_MEMORY(&iz, &out.iz, sizeof iz);
                TEST_ASSERT_EQUAL_INT16(r3d_span_unbias(bx), out.sx);
                TEST_ASSERT_EQUAL_INT16(r3d_span_unbias(by), out.sy);
                const clip_vertex_t v = {.x = l.x, .y = l.y, .z = l.z};
                const r3d_span_vertex_t clipped = project(&lens, &v);
                TEST_ASSERT_EQUAL_INT16(out.sx, clipped.x);
                TEST_ASSERT_EQUAL_INT16(out.sy, clipped.y);
                TEST_ASSERT_EQUAL_MEMORY(&out.iz, &clipped.z, sizeof out.iz);
            } else {
                TEST_ASSERT_EQUAL_FLOAT(-1.0F, out.iz);
            }
        }
    }
}

#define TRANSFORM_PAIR_VERTICES 8

static void
test_transform_pairs_and_odd_tail(void) {
    static const int16_t positions[TRANSFORM_PAIR_VERTICES][3] = {{1, -3, 4}, {2, 7, 5},    {-4, 2, 6},  {3, -8, 7},
                                                                  {5, 9, 8},  {-6, -11, 9}, {7, 13, 10}, {-8, -15, 11}};
    const r3d_lens_t lens = {.m = mat4f_identity(),
                             .project.near_z = 1.0F,
                             .depth_near = 1.0F,
                             .snap_cx = R3D_SNAP_BIAS + 0.75F,
                             .snap_cy = R3D_SNAP_BIAS - 0.25F};
    const int16_t near_depths[] = {-1, 0, (int16_t)lens.project.near_z};
    for (int boxed = 0; boxed <= 1; boxed++) {
        for (int count = TRANSFORM_PAIR_VERTICES - 1; count <= TRANSFORM_PAIR_VERTICES; count++) {
            for (size_t depth = 0; depth < sizeof near_depths / sizeof near_depths[0]; depth++) {
                for (int slot = -1; slot < 3; slot++) {
                    int16_t input[TRANSFORM_PAIR_VERTICES][3];
                    memcpy(input, positions, sizeof input);
                    if (slot >= 0) {
                        const int near_vertex = slot < 2 ? slot : count - 1;
                        input[near_vertex][2] = near_depths[depth];
                        input[2 + slot][0] = INT16_MAX;
                    }
                    const r3d_lit_cluster_t cluster = {.vertex_count = count};
                    const r3d_lit_mesh_t mesh = {.positions = (const int16_t (*)[3])input, .clusters = &cluster};
                    r3d_pipeline_vertex_t out[TRANSFORM_PAIR_VERTICES];
                    r3d_pipeline_rows_t rows;
                    for (int v = 0; v < TRANSFORM_PAIR_VERTICES; v++) {
                        out[v] = (r3d_pipeline_vertex_t){.sx = INT16_MIN, .sy = INT16_MIN, .iz = -1.0F};
                    }
                    uint16_t mesh_offsets[1];
                    r3d_pipeline_mesh_offsets(&mesh, &(uint16_t){0}, 1, mesh_offsets);
                    r3d_pipeline_transform_packed(&mesh, &lens, NULL, &(uint16_t){0}, 1, mesh_offsets, out, &rows,
                                                  boxed);
                    int x0 = INT16_MAX;
                    int x1 = INT16_MIN;
                    float iz = 0.0F;
                    int y0 = INT16_MAX;
                    int y1 = INT16_MIN;
                    bool unbounded = false;
                    for (int v = 0; v < count; v++) {
                        const vec3f_t l = mat4f_apply(&lens.m, (vec3f_t){input[v][0], input[v][1], input[v][2]});
                        r3d_pipeline_vertex_t expected = {.sx = INT16_MIN, .sy = INT16_MIN, .iz = 0.0F};
                        if (l.z <= lens.project.near_z) {
                            unbounded = true;
                        } else {
                            const float inv = (float)R3D_SUBPIXEL * mathf_recip(l.z);
                            const float bx = lens.snap_cx + l.x * inv;
                            const float by = lens.snap_cy + l.y * inv;
                            if (bx > FAST_LO && bx < FAST_HI && by > FAST_LO && by < FAST_HI) {
                                const clip_vertex_t vertex = {.x = l.x, .y = l.y, .z = l.z};
                                const r3d_span_vertex_t projected = project(&lens, &vertex);
                                expected = (r3d_pipeline_vertex_t){projected.x, projected.y, projected.z};
                                y0 = mathi_min(expected.sy, y0);
                                y1 = mathi_max(expected.sy, y1);
                                if (boxed) {
                                    x0 = mathi_min(expected.sx, x0);
                                    x1 = mathi_max(expected.sx, x1);
                                    iz = mathf_max(expected.iz, iz);
                                }
                            } else {
                                expected.iz = -1.0F;
                                unbounded = true;
                            }
                        }
                        TEST_ASSERT_EQUAL_MEMORY(&expected, &out[v], sizeof expected);
                    }
                    TEST_ASSERT_EQUAL_INT16(y0, rows.y0);
                    TEST_ASSERT_EQUAL_INT16(y1, rows.y1);
                    TEST_ASSERT_EQUAL_INT16(x0, rows.x0);
                    TEST_ASSERT_EQUAL_INT16(x1, rows.x1);
                    TEST_ASSERT_EQUAL_UINT16(boxed ? r3d_span_depth_limit(iz) : 0, rows.depth);
                    TEST_ASSERT_EQUAL(unbounded, rows.unbounded);
                }
            }
        }
    }
}

#define TAG_BASE 1000

/* Rows [0, rows) of draw `run`'s planes, with a tag attachment when `writer` is given. */
static r3d_span_target_t
scene_target(int run, int rows, r3d_span_writer_t* writer) {
    r3d_span_target_t target = r3d_span_target(plane(run, PLANE_COLOUR), plane(run, PLANE_DEPTH), SCENE_W, 0, rows);
    if (writer != NULL) {
        *writer = (r3d_span_writer_t){.span = tag_where_won,
                                      .attachment = GFX_ATTACHMENT_FURTHER,
                                      .step = R3D_SPAN_STEP_CLUSTER,
                                      .value = TAG_BASE};
        target.rows.attachment[GFX_ATTACHMENT_FURTHER] =
            (image_t){plane(run, PLANE_TAG), IMAGE_U16, SCENE_W, rows, IMAGE_PITCH(IMAGE_U16, SCENE_W)};
        target.rows.count = GFX_ATTACHMENT_FURTHER + 1;
        target.writers = writer;
        target.writer_count = 1;
    }
    return target;
}

/* Five clusters, drawn nearest first. The wall is a quad; two lie wholly
 * behind it, one only partly, and one behind nothing. */
enum { WALL, BEHIND_WALL_NEAR, BEHIND_WALL_FAR, PARTLY_BEHIND, CLEAR };

static const uint16_t NEAREST_FIRST[SCENE_CLUSTERS] = {WALL, CLEAR, BEHIND_WALL_NEAR, BEHIND_WALL_FAR, PARTLY_BEHIND};

static void
build_wall_scene(void) {
    static const float wall[4][2] = {{2, 2}, {40, 2}, {40, 30}, {2, 30}};
    static const float near_behind[3][2] = {{4, 4}, {36, 4}, {4, 28}};
    static const float far_behind[3][2] = {{10, 8}, {30, 8}, {20, 24}};
    static const float partly[3][2] = {{30, 10}, {60, 10}, {45, 28}};
    static const float clear[4][2] = {{44, 34}, {62, 34}, {62, 46}, {44, 46}};
    static const uint8_t red[3] = {255, 0, 0}, white[3] = {255, 255, 255}, blue[3] = {0, 0, 255},
                         green[3] = {0, 255, 0}, yellow[3] = {255, 255, 0};
    scene_add(wall, 4, 2, red);
    scene_add(near_behind, 3, 3, white);
    scene_add(far_behind, 3, 4, blue);
    scene_add(partly, 3, 4, green);
    scene_add(clear, 4, 3, yellow);
}

/* A pixel of the partly covered cluster outside the wall, and pixels inside
 * the wall where each cluster behind it would have drawn. */
#define PARTLY_OPEN_X 50
#define PARTLY_OPEN_Y 15
#define BEHIND_FAR_X  20
#define BEHIND_FAR_Y  12
#define BEHIND_NEAR_X 10
#define BEHIND_NEAR_Y 10

static int
pixel_index(int x, int y) {
    return (y * SCENE_W) + x;
}

static void
test_depth_step_limit_caps_at_the_boundary(void) {
    const r3d_span_vertex_t a = {.z = 0.125F}, b = {.x = R3D_SUBPIXEL, .z = 0.25F},
                            c = {.y = R3D_SUBPIXEL, .z = 0.125F};
    const recti_t box = {0, 0, 2, 2};
    const uint16_t limit = r3d_span_depth_limit(b.z);
    const int32_t cap = r3d_span_depth_cap_max(limit);
    const int32_t threshold = R3D_SPAN_DEPTH_STEPS_EXACT;
    for (int sign = -1; sign <= 1; sign += 2) {
        for (int offset = -1; offset <= 1; offset++) {
            const int32_t step = sign * (threshold + offset);
            TEST_ASSERT_EQUAL(offset >= 0, r3d_span_depth_is_steep(mathi_abs(step)));
            TEST_ASSERT_EQUAL(offset >= 0, r3d_span_depth_is_steep(mathi_abs(step / 2) + mathi_abs(step / 2 - step)));
        }
    }
    for (int over = 0; over <= 1; over++) {
        const int32_t step = threshold + 1;
        const int32_t below = cap - ((step + 1) / 2);
        gradients_t g = {.base = {over ? cap + threshold : below}, .dx = {step}, .in_range = true};
        int64_t low, high;
        plane_limits(g.base[0], g.dx[0], g.dy[0], box, &low, &high);
        TEST_ASSERT_GREATER_THAN_INT64(cap, high);
        TEST_ASSERT_EQUAL(over, depth_at(&g, box, &b) > cap);
        cap_depth(&a, &b, &c, box, &g);
        TEST_ASSERT_EQUAL_UINT16(over ? limit : 0, g.depth_cap);
        TEST_ASSERT_EQUAL(!over, g.in_range);
    }
}

static void
test_flat_fill_keeps_the_uncapped_walk(void) {
    scene_open();
    r3d_span_target_t target = scene_target(0, SCENE_H, NULL);
    const r3d_span_vertex_t a = {0, 0, 0.5F, 1, 2, 3};
    const r3d_span_vertex_t b = {R3D_SUBPIXEL, 0, 0.25F, 1, 2, 3};
    const r3d_span_vertex_t c = {0, R3D_SUBPIXEL * flat_max_rows, 0.75F, 1, 2, 3};
    const r3d_span_extent_t extent = r3d_span_extent_limits(&a, &b, &c, flat_max_rows, flat_max_width);
    TEST_ASSERT_TRUE(extent.flat);
    const r3d_span_small_fill_t walk_only = {0};
    target.small_fill = &walk_only;
#if R3D_PATHS
    const uint64_t before = r3d_path_walk_capped.hits;
    const uint64_t flat_before = r3d_path_walk_flat.hits;
#endif
    r3d_span_capped_triangle(&target, &a, &b, &c, R3D_SPAN_FACE_NONE);
#if R3D_PATHS
    TEST_ASSERT_GREATER_THAN_UINT64(flat_before, r3d_path_walk_flat.hits);
    TEST_ASSERT_EQUAL_UINT64(before, r3d_path_walk_capped.hits);
#endif
    /* The constant depth is the mean of the corners, under their maximum. */
    const uint16_t limit = r3d_span_depth_cap(&a, &b, &c);
    int covered = 0;
    for (int i = 0; i < SCENE_W * SCENE_H; i++) {
        const uint16_t z = plane(0, PLANE_DEPTH)[i];
        TEST_ASSERT_LESS_OR_EQUAL_UINT16(limit, z);
        covered += z != R3D_DEPTH_EMPTY;
    }
    TEST_ASSERT_GREATER_THAN_INT(0, covered);
}

static void
scene_draws_alike_with_the_hidden_test_on_and_off(bool writes) {
    scene_open();
    build_wall_scene();
    const r3d_lit_mesh_t mesh = scene_mesh();
    const r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
    scene_transform(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS);
    r3d_span_writer_t writers[2];
    for (int run = 0; run < 2; run++) {
        r3d_span_target_t target = scene_target(run, SCENE_H, writes ? &writers[run] : NULL);
        target.skip_hidden = run == 0;
        r3d_pipeline_draw(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS, scene->offsets, scene->cs, scene->rows, &target,
                          work);
        if (run == 0) {
            for (int i = 0; i < SCENE_CLUSTERS; i++) {
                const int c = NEAREST_FIRST[i];
                if (c == BEHIND_WALL_NEAR || c == BEHIND_WALL_FAR || c == PARTLY_BEHIND) {
                    TEST_ASSERT_EQUAL(c != PARTLY_BEHIND, cluster_skipped(&scene->rows[i], c, &target, DRAW_SKIPPING));
                }
            }
        }
    }
    const size_t bytes = (size_t)SCENE_W * SCENE_H * sizeof(uint16_t);
    for (int kind = PLANE_COLOUR; kind <= (writes ? PLANE_TAG : PLANE_DEPTH); kind++) {
        TEST_ASSERT_EQUAL_MEMORY(plane(0, kind), plane(1, kind), bytes);
    }
    const int open = pixel_index(PARTLY_OPEN_X, PARTLY_OPEN_Y);
    TEST_ASSERT_NOT_EQUAL_UINT16(R3D_DEPTH_EMPTY, plane(0, PLANE_DEPTH)[open]);
    TEST_ASSERT_NOT_EQUAL_UINT16(0, plane(0, PLANE_COLOUR)[open]);
    if (writes) {
        TEST_ASSERT_EQUAL_UINT16(TAG_BASE + PARTLY_BEHIND, plane(0, PLANE_TAG)[open]);
        TEST_ASSERT_EQUAL_UINT16(TAG_BASE + WALL, plane(0, PLANE_TAG)[pixel_index(BEHIND_FAR_X, BEHIND_FAR_Y)]);
        TEST_ASSERT_EQUAL_UINT16(TAG_BASE + WALL, plane(0, PLANE_TAG)[pixel_index(BEHIND_NEAR_X, BEHIND_NEAR_Y)]);
    }
}

static void
test_the_hidden_test_changes_no_pixel_of_a_reading_draw(void) {
    scene_draws_alike_with_the_hidden_test_on_and_off(false);
}

static void
test_the_hidden_test_changes_no_pixel_of_a_writing_draw(void) {
    scene_draws_alike_with_the_hidden_test_on_and_off(true);
}

/* Three clusters: a quad wholly in range, a triangle with one vertex behind
 * the near plane, and one with a vertex far outside the fast range. */
enum { BOUNDED_QUAD, ACROSS_NEAR, OFF_RANGE, BOUNDED_SCENE_CLUSTERS };

/* The vertex behind the near plane, raw: lens-space x and y are these over
 * R3D_SUBPIXEL, so the clip leaves a wide polygon on screen. */
#define BEHIND_NEAR_RAW_X 700
#define BEHIND_NEAR_RAW_Y 400
#define OFF_RANGE_PIXEL   1500
#define OFF_RANGE_Z       1
/* Pixels of each cluster that no other one covers. */
#define QUAD_PROBE_X      10
#define QUAD_PROBE_Y      10
#define ACROSS_PROBE_X    35
#define ACROSS_PROBE_Y    12
#define OFF_RANGE_PROBE_X 31
#define OFF_RANGE_PROBE_Y 38
#define UNTOUCHED_COLOUR  0x1234

static void
build_bounded_scene(void) {
    static const float quad[4][2] = {{2, 2}, {20, 2}, {20, 30}, {2, 30}};
    static const float across[3][2] = {{0, 0}, {26, 10}, {44, 10}};
    static const float off_range[3][2] = {{30, 36}, {OFF_RANGE_PIXEL, 36}, {30, 46}};
    static const uint8_t red[3] = {255, 0, 0}, green[3] = {0, 255, 0}, blue[3] = {0, 0, 255};
    scene_add(quad, 4, 2, red);
    scene_add(across, 3, 4, green);
    scene->positions[scene->clusters[ACROSS_NEAR].vertex_first][0] = BEHIND_NEAR_RAW_X;
    scene->positions[scene->clusters[ACROSS_NEAR].vertex_first][1] = BEHIND_NEAR_RAW_Y;
    scene->positions[scene->clusters[ACROSS_NEAR].vertex_first][2] = 0;
    scene_add(off_range, 3, OFF_RANGE_Z, blue);
}

static const uint16_t BOUNDED_SCENE_ORDER[BOUNDED_SCENE_CLUSTERS] = {BOUNDED_QUAD, ACROSS_NEAR, OFF_RANGE};

/* Drawn with the rows the transform made, and again without them, every
 * plane ends the same: a bounded cluster may skip the per-triangle tests,
 * the others may not. */
static void
test_rows_change_no_pixel_of_a_draw(void) {
    for (int writes = 0; writes <= 1; writes++) {
        for (int skipping = 0; skipping <= 1; skipping++) {
            cleanup();
            scene_open();
            build_bounded_scene();
            const r3d_lit_mesh_t mesh = scene_mesh();
            const r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
            scene_transform(&mesh, &lens, BOUNDED_SCENE_ORDER, BOUNDED_SCENE_CLUSTERS);
            TEST_ASSERT_FALSE(scene->rows[BOUNDED_QUAD].unbounded);
            TEST_ASSERT_TRUE(scene->rows[ACROSS_NEAR].unbounded);
            TEST_ASSERT_TRUE(scene->rows[OFF_RANGE].unbounded);
            r3d_span_writer_t writers[2];
            for (int run = 0; run < 2; run++) {
                for (int i = 0; i < SCENE_W * SCENE_H; i++) {
                    plane(run, PLANE_DEPTH)[i] = R3D_DEPTH_EMPTY;
                }
                r3d_span_target_t target = scene_target(run, SCENE_H, writes ? &writers[run] : NULL);
                target.skip_hidden = skipping;
                r3d_pipeline_draw(&mesh, &lens, BOUNDED_SCENE_ORDER, BOUNDED_SCENE_CLUSTERS, scene->offsets, scene->cs,
                                  run == 0 ? scene->rows : NULL, &target, work);
            }
            const size_t bytes = (size_t)SCENE_W * SCENE_H * sizeof(uint16_t);
            for (int kind = PLANE_COLOUR; kind <= (writes ? PLANE_TAG : PLANE_DEPTH); kind++) {
                TEST_ASSERT_EQUAL_MEMORY(plane(1, kind), plane(0, kind), bytes);
            }
            const int probes[BOUNDED_SCENE_CLUSTERS] = {pixel_index(QUAD_PROBE_X, QUAD_PROBE_Y),
                                                        pixel_index(ACROSS_PROBE_X, ACROSS_PROBE_Y),
                                                        pixel_index(OFF_RANGE_PROBE_X, OFF_RANGE_PROBE_Y)};
            for (int c = 0; c < BOUNDED_SCENE_CLUSTERS; c++) {
                TEST_ASSERT_NOT_EQUAL_UINT16(R3D_DEPTH_EMPTY, plane(0, PLANE_DEPTH)[probes[c]]);
                if (writes) {
                    TEST_ASSERT_EQUAL_UINT16(TAG_BASE + c, plane(0, PLANE_TAG)[probes[c]]);
                }
            }
        }
    }
}

/* Every fill the draw asked for, whichever kind. */
static int
fills_total(void) {
    return fills.plain + fills.solid + fills.capped;
}

static void
test_near_cut_triangles_respect_the_draw_window(void) {
    enum { OUTSIDE, EDGE, LOWER, SPLIT_ROW = SCENE_H / 2, FRONT_Z = 2, LOWER_X = 24, LOWER_Y = SPLIT_ROW + 12 };

    static const float outside[3][2] = {{SCENE_W, 2}, {SCENE_W + 4, 8}, {SCENE_W + 6, 18}};
    static const float edge[3][2] = {{-4, 2}, {12, 8}, {10, 18}};
    static const float lower[3][2] = {{4, 8}, {16, SPLIT_ROW + 8}, {30, SPLIT_ROW + 9}};
    static const uint8_t white[3] = {255, 255, 255};
    static const uint16_t order[] = {OUTSIDE, EDGE, LOWER};
    const int count = (int)(sizeof order / sizeof order[0]);
    scene_open();
    scene_add(outside, R3D_SPAN_CORNERS, FRONT_Z, white);
    scene_add(edge, R3D_SPAN_CORNERS, FRONT_Z, white);
    scene_add(lower, R3D_SPAN_CORNERS, FRONT_Z, white);
    for (int c = 0; c < count; c++) {
        scene->positions[scene->clusters[c].vertex_first][2] = 0;
    }

    const r3d_lit_mesh_t mesh = scene_mesh();
    const r3d_lens_t lens = r3d_pixel_lens(SCENE_W * 2, SCENE_H);
    scene_transform(&mesh, &lens, order, count);
    for (int run = 0; run < SCENE_DRAWS; run++) {
        for (int i = 0; i < SCENE_W * SCENE_H; i++) {
            plane(run, PLANE_COLOUR)[i] = UNTOUCHED_COLOUR;
        }
    }
    r3d_span_target_t full = scene_target(0, SCENE_H, NULL);
    r3d_pipeline_draw(&mesh, &lens, order, count, scene->offsets, scene->cs, scene->rows, &full, work);
    TEST_ASSERT_NOT_EQUAL_UINT16(R3D_DEPTH_EMPTY, plane(0, PLANE_DEPTH)[pixel_index(0, 16)]);
    const int lower_probe = pixel_index(LOWER_X, LOWER_Y);
    TEST_ASSERT_NOT_EQUAL_UINT16(R3D_DEPTH_EMPTY, plane(0, PLANE_DEPTH)[lower_probe]);

    full = scene_target(1, SCENE_H, NULL);
    fills = (fill_counts_t){0};
    r3d_pipeline_draw(&mesh, &lens, &order[OUTSIDE], 1, scene->offsets, scene->cs, scene->rows, &full, work);
    r3d_span_target_t slice = full;
    gfx_target_window(&slice.rows, &full.rows, 0, SPLIT_ROW);
    r3d_pipeline_draw(&mesh, &lens, &order[LOWER], 1, scene->offsets + LOWER, scene->cs, scene->rows + LOWER, &slice,
                      work);
    TEST_ASSERT_EQUAL_INT(0, fills_total());
    for (int i = 0; i < SCENE_W * SCENE_H; i++) {
        TEST_ASSERT_EQUAL_UINT16(UNTOUCHED_COLOUR, plane(1, PLANE_COLOUR)[i]);
        TEST_ASSERT_EQUAL_UINT16(R3D_DEPTH_EMPTY, plane(1, PLANE_DEPTH)[i]);
    }

    r3d_pipeline_draw(&mesh, &lens, order, count, scene->offsets, scene->cs, scene->rows, &slice, work);
    gfx_target_window(&slice.rows, &full.rows, SPLIT_ROW, SCENE_H);
    r3d_pipeline_draw_blended(&mesh, &lens, order, count, scene->offsets, scene->cs, scene->rows, &slice, work, false);
    TEST_ASSERT_EQUAL_UINT16_MESSAGE(plane(0, PLANE_DEPTH)[lower_probe], plane(1, PLANE_DEPTH)[lower_probe],
                                     "The second slice must draw the triangle outside the first slice");
    for (int kind = PLANE_COLOUR; kind <= PLANE_DEPTH; kind++) {
        TEST_ASSERT_EQUAL_MEMORY(plane(0, kind), plane(1, kind), SCENE_W * SCENE_H * sizeof(uint16_t));
    }
}

/* The wall scene's triangles: the wall has two, the clear cluster two, the
 * other three clusters one each. Skipping drops the two wholly behind it. */
#define WALL_SCENE_FILLS        7
#define WALL_SCENE_HIDDEN_FILLS 2

/* With the hidden test on, a draw never reaches a fill for a cluster wholly
 * behind the wall. */
static void
hidden_clusters_reach_no_fill(bool writes) {
    for (int skipping = 0; skipping <= 1; skipping++) {
        cleanup();
        scene_open();
        build_wall_scene();
        const r3d_lit_mesh_t mesh = scene_mesh();
        const r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
        scene_transform(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS);
        r3d_span_writer_t writer;
        r3d_span_target_t target = scene_target(0, SCENE_H, writes ? &writer : NULL);
        target.skip_hidden = skipping;
        memset(&fills, 0, sizeof fills);
        r3d_pipeline_draw(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS, scene->offsets, scene->cs, scene->rows, &target,
                          work);
        if (skipping) {
            TEST_ASSERT_EQUAL_INT(WALL_SCENE_FILLS - WALL_SCENE_HIDDEN_FILLS, fills_total());
        } else {
            TEST_ASSERT_EQUAL_INT(WALL_SCENE_FILLS, fills_total());
        }
    }
}

static void
test_a_reading_draw_reaches_no_fill_for_a_hidden_cluster_only_when_skipping(void) {
    hidden_clusters_reach_no_fill(false);
}

static void
test_a_writing_draw_reaches_no_fill_for_a_hidden_cluster_only_when_skipping(void) {
    hidden_clusters_reach_no_fill(true);
}

/* Projected corners of a sliver at frame 44 of Bistro's camera path,
 * placed outside the wall so its depth is visible. */
static const r3d_pipeline_vertex_t SLIVER[R3D_SPAN_CORNERS] = {
    {.sx = 253 + (32 * R3D_SUBPIXEL), .sy = 1752 - (100 * R3D_SUBPIXEL), .iz = 0x1.604ae6p-2F},
    {.sx = 635 + (32 * R3D_SUBPIXEL), .sy = 1783 - (100 * R3D_SUBPIXEL), .iz = 0x1.914de6p-2F},
    {.sx = 207 + (32 * R3D_SUBPIXEL), .sy = 1743 - (100 * R3D_SUBPIXEL), .iz = 0x1.cae93ep-2F},
};

static void
check_sliver_depth_skip(int steep, uint16_t limit, bool writes) {
    const int clipped_probe = pixel_index(ACROSS_PROBE_X, ACROSS_PROBE_Y);
    TEST_ASSERT_NOT_EQUAL_UINT16(R3D_DEPTH_EMPTY, plane(0, PLANE_DEPTH)[clipped_probe]);
    int clamped = 0;
    for (int i = 0; i < SCENE_W * SCENE_H; i++) {
        TEST_ASSERT_EQUAL_HEX16(plane(0, PLANE_COLOUR)[i], plane(1, PLANE_COLOUR)[i]);
        TEST_ASSERT_EQUAL_UINT16(plane(0, PLANE_TAG)[i], plane(1, PLANE_TAG)[i]);
        const uint16_t off = plane(0, PLANE_DEPTH)[i], on = plane(1, PLANE_DEPTH)[i];
        if (off != on) {
            TEST_ASSERT_GREATER_THAN_UINT16(limit, off);
            TEST_ASSERT_EQUAL_UINT16(limit, on);
            if (writes) {
                TEST_ASSERT_EQUAL_UINT16(TAG_BASE + steep, plane(1, PLANE_TAG)[i]);
            }
            clamped++;
        }
    }
    TEST_ASSERT_GREATER_THAN_INT(0, clamped);
    if (writes) {
        TEST_ASSERT_EQUAL_UINT16(TAG_BASE + ACROSS_NEAR, plane(0, PLANE_TAG)[clipped_probe]);
    }
}

static void
test_only_the_capped_sliver_changes_after_a_depth_skip(void) {
    enum { HIDDEN = BOUNDED_SCENE_CLUSTERS, STEEP, CLUSTERS, SLIVER_ROW = 2, NEAR_ROW };

    static const uint16_t order[CLUSTERS] = {BOUNDED_QUAD, HIDDEN, [SLIVER_ROW] = STEEP, [NEAR_ROW] = ACROSS_NEAR,
                                             OFF_RANGE};
    static const float hidden[3][2] = {{4, 4}, {16, 4}, {4, 28}};
    static const uint8_t white[3] = {255, 255, 255};
    scene_open();
    build_bounded_scene();
    scene_add(hidden, 3, 4, white);
    scene_add(hidden, 3, 4, white);
    const r3d_lit_mesh_t mesh = scene_mesh();
    const r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
    scene_transform(&mesh, &lens, order, CLUSTERS);
    memcpy(scene->cs + scene->clusters[STEEP].vertex_first, SLIVER, sizeof SLIVER);
    scene->rows[SLIVER_ROW] = (r3d_pipeline_rows_t){.x0 = SLIVER[2].sx,
                                                    .x1 = SLIVER[1].sx,
                                                    .y0 = SLIVER[2].sy,
                                                    .y1 = SLIVER[1].sy,
                                                    .depth = r3d_span_depth_limit(SLIVER[2].iz)};
    TEST_ASSERT_TRUE(scene->rows[NEAR_ROW].unbounded);

    for (int writes = 0; writes <= 1; writes++) {
        memset(planes, 0, SCENE_DRAWS * PLANES_PER_DRAW * SCENE_W * SCENE_H * sizeof(*planes));
        int fill_count[SCENE_DRAWS];
        for (int skip = 0; skip < SCENE_DRAWS; skip++) {
            r3d_span_writer_t writer;
            r3d_span_target_t target = scene_target(skip, SCENE_H, writes ? &writer : NULL);
            target.skip_hidden = skip != 0;
            fills = (fill_counts_t){0};
            r3d_pipeline_draw(&mesh, &lens, order, CLUSTERS, scene->offsets, scene->cs, scene->rows, &target, work);
            fill_count[skip] = fills_total();
        }
        TEST_ASSERT_EQUAL_INT(fill_count[0] - 1, fill_count[1]);
        check_sliver_depth_skip(STEEP, scene->rows[SLIVER_ROW].depth, writes);
    }
}

static void
test_a_clipped_sliver_fan_keeps_its_face_colour_and_depth_limit(void) {
    scene_open();
    r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
    const float clipped_inverse_depth = 0.44F;
    lens.depth_near = lens.project.near_z * clipped_inverse_depth;
    r3d_span_writer_t writer;
    r3d_span_target_t target = scene_target(0, SCENE_H, &writer);
    work->clip.pending_draw_window = &target.rows;
    build_rebuild_planes(&lens, work);
    clip_vertex_t raw[R3D_SPAN_CORNERS];
    for (int i = 0; i < R3D_SPAN_CORNERS; i++) {
        const float z = lens.depth_near / SLIVER[i].iz;
        raw[i] =
            (clip_vertex_t){.x = r3d_span_pixels(SLIVER[i].sx) * z, .y = r3d_span_pixels(SLIVER[i].sy) * z, .z = z};
    }
    memcpy(work->clip.poly, raw, sizeof raw);
    bool back;
    const int corners = projected_polygon(&lens, true, work, &back);
    TEST_ASSERT_EQUAL_INT(R3D_SPAN_CORNERS + 1, corners);
    const r3d_span_vertex_t* v = work->clip.projected;
    bool steep = false;
    for (int i = 1; i + 1 < corners; i++) {
        r3d_span_frame_t frame;
        if (r3d_span_frame_of(v, v + i, v + i + 1, 0, 0, &frame)) {
            const r3d_span_plane_t z =
                r3d_span_plane_of(&frame, v[0].z * DEPTH_SCALE, v[i].z * DEPTH_SCALE, v[i + 1].z * DEPTH_SCALE);
            steep |= mathf_abs(z.dx) + mathf_abs(z.dy) >= (float)R3D_SPAN_DEPTH_STEPS_EXACT;
        }
    }
    TEST_ASSERT_TRUE(steep);

    const uint16_t colour = RGB565BE(0xa04020);
    const uint16_t limit = r3d_span_depth_limit(lens.depth_near / lens.project.near_z);
    target.skip_hidden = true;
    draw_clipped(corners, colour, &target, work, 0U);
    int drawn = 0;
    for (int i = 0; i < SCENE_W * SCENE_H; i++) {
        const uint16_t z = plane(0, PLANE_DEPTH)[i];
        TEST_ASSERT_LESS_OR_EQUAL_UINT16(limit, z);
        TEST_ASSERT_EQUAL_HEX16(z == R3D_DEPTH_EMPTY ? 0 : colour, plane(0, PLANE_COLOUR)[i]);
        TEST_ASSERT_EQUAL_UINT16(z == R3D_DEPTH_EMPTY ? 0 : TAG_BASE, plane(0, PLANE_TAG)[i]);
        drawn += z != R3D_DEPTH_EMPTY;
    }
    TEST_ASSERT_GREATER_THAN_INT(0, drawn);
}

/* A cluster the rows call bounded is drawn from its vertices as given, so a
 * vertex hand-set to inverse depth 0 does not send it to the clip; without
 * rows the same vertices send it there, and it is drawn from the mesh. The
 * vertices are also moved right, so the two ends are told apart. */
#define SHIFT_PIXELS    30
#define SHIFTED_PROBE_X (QUAD_PROBE_X + SHIFT_PIXELS)

static void
test_bounded_rows_skip_the_per_triangle_depth_test(void) {
    for (int skipping = 0; skipping <= 1; skipping++) {
        for (int with_rows = 0; with_rows <= 1; with_rows++) {
            cleanup();
            scene_open();
            build_bounded_scene();
            const r3d_lit_mesh_t mesh = scene_mesh();
            const r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
            const uint16_t only = BOUNDED_QUAD;
            scene_transform(&mesh, &lens, &only, 1);
            TEST_ASSERT_FALSE(scene->rows[BOUNDED_QUAD].unbounded);
            const r3d_lit_cluster_t* c = &scene->clusters[BOUNDED_QUAD];
            for (int v = c->vertex_first; v < c->vertex_first + c->vertex_count; v++) {
                scene->cs[v].sx = (int16_t)(scene->cs[v].sx + (SHIFT_PIXELS * R3D_SUBPIXEL));
            }
            scene->cs[c->vertex_first].iz = 0.0F;
            r3d_span_target_t target = scene_target(0, SCENE_H, NULL);
            target.skip_hidden = skipping;
            r3d_pipeline_draw(&mesh, &lens, &only, 1, scene->offsets, scene->cs, with_rows ? scene->rows : NULL,
                              &target, work);
            const uint16_t* colour = plane(0, PLANE_COLOUR);
            TEST_ASSERT_EQUAL(!with_rows, colour[pixel_index(QUAD_PROBE_X, QUAD_PROBE_Y)] != 0);
            TEST_ASSERT_EQUAL(with_rows, colour[pixel_index(SHIFTED_PROBE_X, QUAD_PROBE_Y)] != 0);
        }
    }
}

/* Infinite depth leaves every vertex at inverse depth 0 yet the cluster
 * bounded; its triangles must draw nothing, with the rows and without. */
static void
test_infinite_depth_bounded_cluster_draws_nothing(void) {
    scene_open();
    static const float triangle[3][2] = {{10, 10}, {30, 10}, {10, 30}};
    static const uint8_t white[3] = {255, 255, 255};
    scene_add(triangle, 3, 2, white);
    const r3d_lit_mesh_t mesh = scene_mesh();
    r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
    lens.m.m[2][MAT3F_AXES] = INFINITY;
    const uint16_t only = 0;
    scene_transform(&mesh, &lens, &only, 1);
    TEST_ASSERT_FALSE(scene->rows[0].unbounded);
    for (int v = 0; v < 3; v++) {
        TEST_ASSERT_EQUAL_FLOAT(0.0F, scene->cs[v].iz);
    }
    for (int run = 0; run < 2; run++) {
        for (int i = 0; i < SCENE_W * SCENE_H; i++) {
            plane(run, PLANE_COLOUR)[i] = UNTOUCHED_COLOUR;
            plane(run, PLANE_DEPTH)[i] = R3D_DEPTH_EMPTY;
        }
        r3d_span_target_t target = scene_target(run, SCENE_H, NULL);
        r3d_pipeline_draw(&mesh, &lens, &only, 1, scene->offsets, scene->cs, run == 0 ? scene->rows : NULL, &target,
                          work);
        for (int i = 0; i < SCENE_W * SCENE_H; i++) {
            TEST_ASSERT_EQUAL_UINT16(UNTOUCHED_COLOUR, plane(run, PLANE_COLOUR)[i]);
            TEST_ASSERT_EQUAL_UINT16(R3D_DEPTH_EMPTY, plane(run, PLANE_DEPTH)[i]);
        }
    }
}

static void
test_infinite_depth_with_an_invalid_reciprocal_seed(void) {
    const r3d_lens_t lens = {.project.near_z = 1.0F, .snap_cx = R3D_SNAP_BIAS, .snap_cy = R3D_SNAP_BIAS};
    const vec3f_t point = {1.0F, 1.0F, INFINITY};
    const transform_projection_t projected =
        transform_project(&lens, point, NAN, mathf_bits(FAST_LO), mathf_bits(FAST_HI));
    r3d_pipeline_vertex_t out = {.sx = INT16_MIN, .sy = INT16_MIN};
    int x0 = INT16_MAX;
    int x1 = INT16_MIN;
    int y0 = INT16_MAX;
    int y1 = INT16_MIN;
    float nearest = 0.0F;
    bool unbounded = false;
    transform_store(&lens, &out, point, projected.b, projected.inside_x, projected.inside_y, projected.iz, &y0, &y1,
                    &unbounded, true, &x0, &x1, &nearest, true);
    TEST_ASSERT_FALSE(unbounded);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.iz);
    TEST_ASSERT_EQUAL_INT16(0, out.sx);
    TEST_ASSERT_EQUAL_INT16(0, out.sy);
}

static void
test_transform_nonfinite_paths(void) {
    static const int16_t positions[1][3] = {{1, 1, 2}};
    static const float nonfinite[] = {INFINITY, -INFINITY, NAN};
    const r3d_lit_cluster_t cluster = {.vertex_count = 1};
    const r3d_lit_mesh_t mesh = {.positions = positions, .clusters = &cluster};
    const uint16_t index = 0;
    for (int axis = 0; axis < MAT3F_AXES; axis++) {
        for (size_t i = 0; i < sizeof nonfinite / sizeof nonfinite[0]; i++) {
            r3d_lens_t lens = {
                .m = mat4f_identity(), .project.near_z = 1.0F, .snap_cx = R3D_SNAP_BIAS, .snap_cy = R3D_SNAP_BIAS};
            r3d_lens_set_depth_near(&lens, lens.project.near_z);
            lens.m.m[axis][MAT3F_AXES] = nonfinite[i];
            r3d_pipeline_vertex_t out = {.sx = INT16_MIN, .sy = INT16_MIN};
            r3d_pipeline_rows_t rows;
            uint16_t mesh_offsets[1];
            r3d_pipeline_mesh_offsets(&mesh, &index, 1, mesh_offsets);
            r3d_pipeline_transform_packed(&mesh, &lens, NULL, &index, 1, mesh_offsets, &out, &rows, false);
            const bool infinite_depth = axis == 2 && nonfinite[i] == INFINITY;
            const bool behind = axis == 2 && nonfinite[i] == -INFINITY;
            TEST_ASSERT_EQUAL_FLOAT(behind || infinite_depth ? 0.0F : -1.0F, out.iz);
            TEST_ASSERT_EQUAL(!infinite_depth, rows.unbounded);
            /* Finite x/y at +inf depth project to the centre with zero inverse depth. */
            TEST_ASSERT_EQUAL_INT16(infinite_depth ? 0 : INT16_MIN, out.sx);
            TEST_ASSERT_EQUAL_INT16(infinite_depth ? 0 : INT16_MIN, out.sy);
        }
    }
}

#define TEST_FAST_ULP_RADIUS   4096U
#define TEST_FLOAT_BITS_STRIDE UINT32_C(65537)

static void
check_fast_bits(uint32_t bits) {
    const float biased = mathf_from_bits(bits);
    TEST_ASSERT_EQUAL(biased > FAST_LO && biased < FAST_HI,
                      biased_inside_fast(bits, mathf_bits(FAST_LO), mathf_bits(FAST_HI)));
}

static void
test_transform_fast_range_bits(void) {
    const uint32_t edges[] = {mathf_bits(FAST_LO), mathf_bits(FAST_HI)};
    for (size_t edge = 0; edge < sizeof edges / sizeof edges[0]; edge++) {
        for (uint32_t bits = edges[edge] - TEST_FAST_ULP_RADIUS; bits <= edges[edge] + TEST_FAST_ULP_RADIUS; bits++) {
            check_fast_bits(bits);
        }
    }
    static const float special[] = {0.0F,    -0.0F,    INFINITY,     -INFINITY,     NAN,     -NAN,
                                    FLT_MAX, -FLT_MAX, FLT_TRUE_MIN, -FLT_TRUE_MIN, -FAST_LO};
    for (size_t i = 0; i < sizeof special / sizeof special[0]; i++) {
        check_fast_bits(mathf_bits(special[i]));
    }
    for (uint64_t bits = 0; bits <= UINT32_MAX; bits += TEST_FLOAT_BITS_STRIDE) {
        check_fast_bits((uint32_t)bits);
    }
}

void
run_r3d_style_pipeline_suite(void) {
    RUN_TEST(test_transform_matches_lens_projection_bits);
    RUN_TEST(test_transform_pairs_and_odd_tail);
    RUN_TEST(test_transform_nonfinite_paths);
    RUN_TEST(test_infinite_depth_with_an_invalid_reciprocal_seed);
    RUN_TEST(test_transform_fast_range_bits);
    RUN_TEST(test_clipped_and_mixed_clusters_keep_the_target_style);
    RUN_TEST(test_styles_match_pipeline_colours);
    RUN_TEST(test_depth_step_limit_caps_at_the_boundary);
    RUN_TEST(test_flat_fill_keeps_the_uncapped_walk);
    RUN_TEST(test_the_hidden_test_changes_no_pixel_of_a_reading_draw);
    RUN_TEST(test_the_hidden_test_changes_no_pixel_of_a_writing_draw);
    RUN_TEST(test_rows_change_no_pixel_of_a_draw);
    RUN_TEST(test_near_cut_triangles_respect_the_draw_window);
    RUN_TEST(test_infinite_depth_bounded_cluster_draws_nothing);
    RUN_TEST(test_a_reading_draw_reaches_no_fill_for_a_hidden_cluster_only_when_skipping);
    RUN_TEST(test_a_writing_draw_reaches_no_fill_for_a_hidden_cluster_only_when_skipping);
    RUN_TEST(test_only_the_capped_sliver_changes_after_a_depth_skip);
    RUN_TEST(test_a_clipped_sliver_fan_keeps_its_face_colour_and_depth_limit);
    RUN_TEST(test_bounded_rows_skip_the_per_triangle_depth_test);
}

SUITE_REGISTER(run_r3d_style_pipeline_suite);
