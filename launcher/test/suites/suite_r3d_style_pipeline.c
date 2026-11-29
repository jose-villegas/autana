#ifndef DEVICE_BUILD
#define r3d_span_small_fill_resolve    constant_resolve
#define r3d_span_small_fill_default    constant_default
#define r3d_span_triangle              constant_r3d_span_triangle
#define r3d_span_triangle_solid        constant_r3d_span_triangle_solid
#define r3d_span_triangle_mean         constant_r3d_span_triangle_mean
#define r3d_span_triangle_write        constant_r3d_span_triangle_write
#define r3d_span_hidden_counted        constant_r3d_span_hidden_counted
#define r3d_span_plane_bound           constant_r3d_span_plane_bound
#define r3d_span_plane_in_range        constant_r3d_span_plane_in_range
#define r3d_span_uniform               constant_uniform
#define r3d_span_record_capped_walk    constant_record_capped_walk
#define r3d_span_stop_after            constant_r3d_span_stop_after
#define r3d_lens_init                  constant_r3d_lens_init
#define r3d_lens_fit                   constant_r3d_lens_fit
#define r3d_lens_place                 constant_r3d_lens_place
#define r3d_pipeline_work_set_hidden   constant_r3d_pipeline_work_set_hidden
#define r3d_pipeline_work_bytes        constant_r3d_pipeline_work_bytes
#define r3d_pipeline_cull              constant_r3d_pipeline_cull
#define r3d_pipeline_cull_cut          constant_r3d_pipeline_cull_cut
#define r3d_pipeline_cull_blending     constant_r3d_pipeline_cull_blending
#define r3d_pipeline_transform         constant_r3d_pipeline_transform
#define r3d_pipeline_transform_morphed constant_r3d_pipeline_transform_morphed
#define r3d_pipeline_transform_split   constant_r3d_pipeline_transform_split
#define r3d_pipeline_draw_split        constant_r3d_pipeline_draw_split
#define r3d_pipeline_draw              constant_r3d_pipeline_draw
#define r3d_pipeline_draw_blended      constant_r3d_pipeline_draw_blended
#define r3d_pipeline_cluster_hidden    constant_r3d_pipeline_cluster_hidden

#include <float.h>
#include <stdlib.h>
#include <string.h>
#include "asset/asset_pack.h"
#include "hash/crc32.h"
#include "render/r3d_span.h"

/* Fills the pipeline asked for, counted on their way to the real ones. */
typedef struct {
    int plain, solid;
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

/* The pipeline calls the counting fills; the suite's own calls reach the real ones. */
#undef r3d_span_triangle
#undef r3d_span_triangle_solid
#define r3d_span_triangle       counted_triangle
#define r3d_span_triangle_solid counted_triangle_solid
#include "render/r3d_pipeline.c"
#undef r3d_span_triangle
#undef r3d_span_triangle_solid
#define r3d_span_triangle       constant_r3d_span_triangle
#define r3d_span_triangle_solid constant_r3d_span_triangle_solid
#include "r3d_pixel_lens.h"
#include "render/r3d_span.c"
#include "suites.h"
#include "unity.h"

#define TEST_SIDE   8
#define TEST_PIXELS (TEST_SIDE * TEST_SIDE)

static uint16_t* pixels;
static r3d_pipeline_work_t* work;

typedef struct {
    r3d_span_small_fill_t resolved;
    r3d_pipeline_vertex_t transformed[6];
    r3d_span_vertex_t projected[4], front[3];
    r3d_span_target_t expected, actual;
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
    static const r3d_lit_cluster_t cluster = {.vertex_count = 3};
    static const r3d_lit_mesh_t mesh = {.positions = positions, .colors = colours, .clusters = &cluster};
    const r3d_lens_t lens = {.m = mat4f_identity(),
                             .project = {1.0F, -1.0F, 0.0F, 0.0F, 1.0F},
                             .depth_near = 1.0F,
                             .snap_cx = R3D_SNAP_BIAS,
                             .snap_cy = R3D_SNAP_BIAS};
    r3d_pipeline_vertex_t transformed[3];
    r3d_pipeline_transform(&mesh, &lens, &(uint16_t){0}, 1, transformed, NULL, false);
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
        draw_in_front(&mesh, vertices, triangle, R3D_SPAN_FACE_NONE, true, &actual, 0U, 0, 0);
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
    r3d_pipeline_transform(&mesh, &lens, &(uint16_t){0}, 1, transformed, NULL, false);
    build_guard_planes(&lens, work);
    r3d_span_target_t* expected = &clipped->expected;
    r3d_span_target_t* actual = &clipped->actual;
    *expected = r3d_span_target(pixels, pixels + TEST_PIXELS, TEST_SIDE, 0, TEST_SIDE);
    *actual = r3d_span_target(pixels + TEST_PIXELS * 2, pixels + TEST_PIXELS * 3, TEST_SIDE, 0, TEST_SIDE);
    const clip_vertex_t polygon[4] = {{8.75F, 0.75F, 1, 191.25F, 63.75F, 0, 0, 0},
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
            r3d_pipeline_transform(&mesh, &lens, &index, 1, &out, &rows, false);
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
                    r3d_pipeline_transform(&mesh, &lens, &(uint16_t){0}, 1, out, &rows, boxed);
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

#define GATE_SMALL_BOX_SIDE 2
#define GATE_LARGE_BOX_SIDE 64

static void
test_hidden_gate_weighs_saving_against_the_box_scan(void) {
    scene_open();
    const r3d_span_target_t target = scene_target(0, SCENE_H, NULL);
    const r3d_pipeline_rows_t near = {.x1 = GATE_SMALL_BOX_SIDE * R3D_SUBPIXEL,
                                      .y1 = GATE_SMALL_BOX_SIDE * R3D_SUBPIXEL};
    const r3d_pipeline_rows_t wide = {.x1 = GATE_LARGE_BOX_SIDE * R3D_SUBPIXEL,
                                      .y1 = GATE_LARGE_BOX_SIDE * R3D_SUBPIXEL};
    const recti_t small = cluster_window_box(&near, &target);
    const recti_t large = cluster_window_box(&wide, &target);
    const raster_split_hidden_rates_t cold = {0};
    const raster_split_hidden_rates_t profitable = {.net_ns_per_hidden_box_pixel = HIDDEN_SCAN_NS_PER_PIXEL,
                                                    .valid = true};
    const raster_split_hidden_rates_t unprofitable = {.net_ns_per_hidden_box_pixel = INFINITY, .valid = true};
    TEST_ASSERT_TRUE(hidden_test_pays(NULL, (uint32_t)recti_area(large), 1, 1));
    TEST_ASSERT_TRUE(hidden_test_pays(&cold, (uint32_t)recti_area(large), 1, 1));
    TEST_ASSERT_TRUE(hidden_test_pays(&profitable, (uint32_t)recti_area(small), 1, 1));
    TEST_ASSERT_FALSE(hidden_test_pays(&profitable, (uint32_t)recti_area(large), 1, 1));
    const unsigned triangles = 1;
    const float setup = HIDDEN_DRAW_NS_PER_CLUSTER + (triangles * HIDDEN_DRAW_NS_PER_TRIANGLE);
    const raster_split_hidden_rates_t equality = {
        .scan_ns_per_hidden_test = setup / 2, .net_ns_per_hidden_box_pixel = setup / 2, .valid = true};
    const recti_t pixel = {0, 0, 1, 1};
    TEST_ASSERT_FALSE(hidden_test_pays(&equality, (uint32_t)recti_area(pixel), triangles, 1));
    TEST_ASSERT_TRUE(hidden_test_pays(&equality, (uint32_t)recti_area(pixel), triangles + 1, 1));
    for (unsigned i = 0; i < 2 * RASTER_SPLIT_HIDDEN_PROBE_EVERY; i++) {
        TEST_ASSERT_EQUAL(i % RASTER_SPLIT_HIDDEN_PROBE_EVERY == unprofitable.probe_phase,
                          hidden_test_pays(&unprofitable, (uint32_t)recti_area(large), triangles, i));
    }
}

static raster_split_hidden_tally_t
large_hidden_draw(void) {
    const uint32_t pixels = GATE_LARGE_BOX_SIDE * GATE_LARGE_BOX_SIDE;
    const float scan = HIDDEN_SCAN_NS_PER_TEST + (pixels * HIDDEN_SCAN_NS_PER_PIXEL);
    /* Place the draw halfway into the range where the pixel term decides. */
    const float triangle_budget = scan - HIDDEN_DRAW_NS_PER_CLUSTER - (pixels * HIDDEN_DRAW_NS_PER_BOX_PIXEL / 2);
    const uint32_t triangles = (uint32_t)fmaxf(1, roundf(triangle_budget / HIDDEN_DRAW_NS_PER_TRIANGLE));
    return (raster_split_hidden_tally_t){
        .tested = 1, .skipped = 1, .tested_triangles = triangles, .box_pixels = pixels, .pixels_read = pixels};
}

static void
test_hidden_gate_accepts_a_large_hidden_draw(void) {
    const recti_t large = {0, 0, GATE_LARGE_BOX_SIDE, GATE_LARGE_BOX_SIDE};
    const raster_split_hidden_tally_t empty = {0};
    raster_split_t split = {0};
    const raster_split_hidden_tally_t sample = large_hidden_draw();
    raster_split_fold_hidden(&split, &sample, &empty);
    TEST_ASSERT_TRUE(hidden_test_pays(&split.hidden, (uint32_t)recti_area(large), sample.tested_triangles, 2));

    const recti_t tiny = {0, 0, GATE_SMALL_BOX_SIDE, GATE_SMALL_BOX_SIDE};
    const uint32_t tiny_pixels = RASTER_SPLIT_HIDDEN_PROBE_EVERY * (uint32_t)recti_area(tiny);
    const raster_split_hidden_tally_t barely_hidden = {.tested = RASTER_SPLIT_HIDDEN_PROBE_EVERY,
                                                       .skipped = 1,
                                                       .tested_triangles = RASTER_SPLIT_HIDDEN_PROBE_EVERY,
                                                       .box_pixels = tiny_pixels,
                                                       .pixels_read = tiny_pixels};
    raster_split_fold_hidden(&split, &barely_hidden, &empty);
    TEST_ASSERT_FALSE(hidden_test_pays(&split.hidden, (uint32_t)recti_area(tiny), 1, 3));
}

static void
test_hidden_frame_accepts_the_same_large_hidden_draw(void) {
    const raster_split_hidden_tally_t slice = large_hidden_draw();
    raster_split_t split = {0};
    raster_split_fold_hidden(&split, &slice, &slice);
    TEST_ASSERT_FALSE(split.hidden.frame_unprofitable);
    const raster_split_hidden_rates_t* rates = &split.hidden;
    TEST_ASSERT_TRUE(raster_split_hidden_frame(&split, &rates));
}

static void
test_hidden_rates_fold_and_forget(void) {
    raster_split_t split = {0};
    const raster_split_hidden_tally_t top = {.tested = 3, .skipped = 2, .box_pixels = 100, .pixels_read = 80};
    const raster_split_hidden_tally_t bottom = {.tested = 5, .skipped = 1, .box_pixels = 300, .pixels_read = 20};
    const raster_split_hidden_tally_t empty = {0};
    raster_split_fold_hidden(&split, &top, &bottom);
    TEST_ASSERT_TRUE(split.hidden.valid);
    TEST_ASSERT_EQUAL_FLOAT(0.375F, split.hidden.hidden_rate);
    TEST_ASSERT_EQUAL_FLOAT(0.25F, split.hidden.scan_rate);
    TEST_ASSERT_EQUAL_UINT(1, split.hidden.probe_phase);
    raster_split_fold_hidden(&split, &empty, &empty);
    TEST_ASSERT_TRUE(split.hidden.valid);
    TEST_ASSERT_EQUAL_FLOAT(0.375F, split.hidden.hidden_rate);
    TEST_ASSERT_EQUAL_FLOAT(0.25F, split.hidden.scan_rate);
    TEST_ASSERT_EQUAL_UINT(1, split.hidden.probe_phase);
    const raster_split_hidden_tally_t no_pixels = {.tested = 1};
    split.hidden.probe_phase = RASTER_SPLIT_HIDDEN_PROBE_EVERY - 1U;
    raster_split_fold_hidden(&split, &empty, &no_pixels);
    TEST_ASSERT_EQUAL_UINT(RASTER_SPLIT_HIDDEN_PROBE_EVERY - 1U, split.hidden.probe_phase);
    TEST_ASSERT_EQUAL_FLOAT(0.375F, split.hidden.hidden_rate);
    TEST_ASSERT_EQUAL_FLOAT(0.25F, split.hidden.scan_rate);
    raster_split_fold_hidden(&split, &empty, &bottom);
    TEST_ASSERT_EQUAL_FLOAT(0.2F, split.hidden.hidden_rate);
    TEST_ASSERT_EQUAL_FLOAT(20.0F / 300.0F, split.hidden.scan_rate);
    raster_split_forget(&split);
    TEST_ASSERT_FALSE(split.hidden.valid);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, split.hidden.hidden_rate);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, split.hidden.scan_rate);
    TEST_ASSERT_EQUAL_UINT(0, split.hidden.probe_phase);
}

static void
test_hidden_frame_retries_an_empty_probe_and_recovers(void) {
    raster_split_t split = {0};
    const raster_split_hidden_tally_t empty = {0};
    const raster_split_hidden_rates_t* rates = &split.hidden;
    raster_split_hidden_tally_t sample = {.tested = 1, .box_pixels = 1, .pixels_read = 1};
    TEST_ASSERT_TRUE(raster_split_hidden_frame(&split, &rates));
    raster_split_fold_hidden(&split, &sample, &empty);
    TEST_ASSERT_TRUE(split.hidden.frame_unprofitable);
    for (unsigned i = RASTER_SPLIT_HIDDEN_FRAME_PROBE_EVERY - 1U; i > 0; i--) {
        TEST_ASSERT_EQUAL_UINT(i, split.hidden.frames_until_probe);
        TEST_ASSERT_FALSE(raster_split_hidden_frame(&split, &rates));
    }
    TEST_ASSERT_TRUE(raster_split_hidden_frame(&split, &rates));
    TEST_ASSERT_NULL(rates);
    raster_split_fold_hidden(&split, &empty, &empty);
    TEST_ASSERT_TRUE(split.hidden.frame_unprofitable);
    TEST_ASSERT_EQUAL_UINT(0, split.hidden.frames_until_probe);
    TEST_ASSERT_TRUE(raster_split_hidden_frame(&split, &rates));
    /* A fully hidden probe with enough triangles that their draw outweighs one box scan. */
    sample.skipped = sample.tested;
    sample.tested_triangles =
        1U + (uint32_t)((HIDDEN_SCAN_NS_PER_TEST + HIDDEN_SCAN_NS_PER_PIXEL) / HIDDEN_DRAW_NS_PER_TRIANGLE);
    raster_split_fold_hidden(&split, &sample, &empty);
    TEST_ASSERT_FALSE(split.hidden.frame_unprofitable);
    TEST_ASSERT_EQUAL_UINT(0, split.hidden.frames_until_probe);
    TEST_ASSERT_TRUE(raster_split_hidden_frame(&split, &rates));
    TEST_ASSERT_TRUE(raster_split_hidden_frame(&split, &rates));
}

static void
test_hidden_frame_savings_at_the_scan_cost_boundary(void) {
    const raster_split_hidden_tally_t empty = {0};
    raster_split_t split = {0};
    /* Use totals whose float spacing exceeds one pixel's cost, so a whole
     * number of pixels can match the savings even with fractional fit weights. */
    raster_split_hidden_tally_t sample = {
        .tested = 2, .skipped = 1, .tested_triangles = 1U << 24, .box_pixels = 1U << 28};
    const float hidden_rate = (float)sample.skipped / (float)sample.tested;
    const float savings =
        hidden_rate
        * ((sample.tested * HIDDEN_DRAW_NS_PER_CLUSTER) + (sample.tested_triangles * HIDDEN_DRAW_NS_PER_TRIANGLE)
           + (sample.box_pixels * HIDDEN_DRAW_NS_PER_BOX_PIXEL));
    const float fixed = sample.tested * HIDDEN_SCAN_NS_PER_TEST;
    const uint32_t equal = (uint32_t)roundf((savings - fixed) / HIDDEN_SCAN_NS_PER_PIXEL);
    const uint32_t delta = 1U + (uint32_t)(4.0F * (nextafterf(savings, INFINITY) - savings) / HIDDEN_SCAN_NS_PER_PIXEL);
    TEST_ASSERT_TRUE(savings == fixed + equal * HIDDEN_SCAN_NS_PER_PIXEL);
    sample.pixels_read = equal - delta;
    raster_split_fold_hidden(&split, &sample, &empty);
    TEST_ASSERT_FALSE(split.hidden.frame_unprofitable);
    sample.pixels_read = equal;
    raster_split_fold_hidden(&split, &sample, &empty);
    TEST_ASSERT_FALSE(split.hidden.frame_unprofitable);
    sample.pixels_read = equal + delta;
    raster_split_fold_hidden(&split, &sample, &empty);
    TEST_ASSERT_TRUE(split.hidden.frame_unprofitable);
    TEST_ASSERT_EQUAL_FLOAT(hidden_rate, split.hidden.hidden_rate);
    TEST_ASSERT_EQUAL_FLOAT((float)sample.pixels_read / (float)sample.box_pixels, split.hidden.scan_rate);
    TEST_ASSERT_FLOAT_WITHIN(FLT_EPSILON, HIDDEN_SCAN_NS_PER_TEST / hidden_rate, split.hidden.scan_ns_per_hidden_test);
    TEST_ASSERT_FLOAT_WITHIN(
        FLT_EPSILON, (split.hidden.scan_rate * HIDDEN_SCAN_NS_PER_PIXEL / hidden_rate) - HIDDEN_DRAW_NS_PER_BOX_PIXEL,
        split.hidden.net_ns_per_hidden_box_pixel);
    sample.tested = RASTER_SPLIT_HIDDEN_PROBE_EVERY;
    sample.tested_triangles = sample.tested;
    sample.box_pixels = sample.pixels_read;
    raster_split_fold_hidden(&split, &sample, &empty);
    TEST_ASSERT_EQUAL_FLOAT(1.0F / RASTER_SPLIT_HIDDEN_PROBE_EVERY, split.hidden.hidden_rate);
    TEST_ASSERT_TRUE(split.hidden.frame_unprofitable);
}

static void
test_depth_step_limit_caps_at_the_boundary(void) {
    const r3d_span_vertex_t a = {.z = 0.125F}, b = {.x = R3D_SUBPIXEL, .z = 0.25F},
                            c = {.y = R3D_SUBPIXEL, .z = 0.125F};
    const recti_t box = {0, 0, 2, 2};
    const uint16_t limit = r3d_span_depth_limit(b.z);
    const int32_t cap = r3d_span_depth_cap_max(limit);
    for (int offset = -1; offset <= 1; offset++) {
        gradients_t g = {
            .base = {cap + R3D_SPAN_DEPTH_STEPS_EXACT}, .dx = {R3D_SPAN_DEPTH_STEPS_EXACT + offset}, .in_range = true};
        const gradients_t before = g;
        int64_t low;
        int64_t high;
        plane_limits(g.base[0], g.dx[0], g.dy[0], box, &low, &high);
        cap_depth(&a, &b, &c, box, high, &g);
        if (offset < 0) {
            TEST_ASSERT_EQUAL_MEMORY(&before, &g, sizeof g);
        } else {
            TEST_ASSERT_EQUAL_INT32(cap, g.depth_max);
            TEST_ASSERT_FALSE(g.in_range);
        }
    }
}

static void
test_flat_fill_keeps_the_uncapped_walk(void) {
    scene_open();
    r3d_span_target_t target = scene_target(0, SCENE_H, NULL);
    target.skip_hidden = true;
    const r3d_span_vertex_t a = {0, 0, 0.5F, 1, 2, 3};
    const r3d_span_vertex_t b = {R3D_SUBPIXEL, 0, 0.25F, 1, 2, 3};
    const r3d_span_vertex_t c = {0, R3D_SUBPIXEL * flat_max_rows, 0.75F, 1, 2, 3};
    const r3d_span_extent_t extent = r3d_span_extent_limits(&a, &b, &c, flat_max_rows, flat_max_width);
    TEST_ASSERT_TRUE(extent.flat);
    const r3d_span_small_fill_t walk_only = {0};
    target.small_fill = &walk_only;
    const uint64_t before = r3d_path_walk_capped.hits;
    const uint64_t flat_before = r3d_path_walk_flat.hits;
    r3d_span_triangle(&target, &a, &b, &c);
    TEST_ASSERT_GREATER_THAN_UINT64(flat_before, r3d_path_walk_flat.hits);
    TEST_ASSERT_EQUAL_UINT64(before, r3d_path_walk_capped.hits);
}

static void
test_hidden_tally_overflow_keeps_the_cluster_sample(void) {
    scene_open();
    const r3d_span_target_t target = scene_target(0, SCENE_H, NULL);
    const r3d_pipeline_rows_t rows = {.x1 = R3D_SUBPIXEL, .y1 = R3D_SUBPIXEL};
    const r3d_lit_cluster_t cluster = {.triangle_count = 1};
    r3d_hidden_slice_t slice = {.tally = {.box_pixels = UINT32_MAX}};
    r3d_pipeline_work_set_hidden(work, &slice);
    r3d_pipeline_cluster_hidden(&rows, &cluster, 0, &target, work);
    TEST_ASSERT_EQUAL_UINT32(1, slice.tally.tested);
    TEST_ASSERT_EQUAL_UINT32(1, slice.tally.tested_triangles);
    TEST_ASSERT_EQUAL_UINT32(UINT32_MAX, slice.tally.box_pixels);
    TEST_ASSERT_EQUAL_UINT32(0, slice.tally.pixels_read);
}

typedef enum { WALL_READING, WALL_WRITING, WALL_TEXTURED, WALL_BLENDED } wall_draw_t;

static void
scene_draws_alike_with_different_hidden_tests(wall_draw_t path, bool gate) {
    const bool writes = path == WALL_WRITING || path == WALL_BLENDED;
    scene_open();
    build_wall_scene();
    r3d_lit_mesh_t mesh = scene_mesh();
    const r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
    r3d_pipeline_transform(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS, scene->cs, scene->rows, true);
    static const int16_t uvs[SCENE_VERTICES][2];
    static const uint8_t texels[2];
    static const r3d_texture_t texture = {
        .texels = {texels}, .format = R3D_TEXTURE_INDEX4, .size_log2 = R3D_TEXTURE_SIZE_LOG2_MIN, .levels = 1};
    const uint8_t material[SCENE_CLUSTERS][R3D_TEXTURE_CHARTS] = {[WALL] = {R3D_TEXTURE_NONE},
                                                                  [BEHIND_WALL_NEAR] = {R3D_TEXTURE_NONE},
                                                                  [BEHIND_WALL_FAR] = {R3D_TEXTURE_NONE},
                                                                  [PARTLY_BEHIND] = {R3D_TEXTURE_NONE},
                                                                  [CLEAR] = {0, R3D_TEXTURE_NONE}};
    uint8_t codes[(SCENE_TRIANGLES + R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE - 1) / R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE] = {
        0};
    const r3d_lit_cluster_t* clear = &mesh.clusters[CLEAR];
    for (unsigned t = clear->triangle_first; t < clear->triangle_first + clear->triangle_count; t++) {
        const unsigned shift = (t % R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE) * R3D_TEXTURE_UVS_CODE_BITS;
        codes[t / R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE] |= 1U << shift;
    }
    const r3d_mesh_texturing_t texturing = {.uvs = uvs,
                                            .cluster_material = material,
                                            .triangle_code = codes,
                                            .materials = &texture,
                                            .material_count = 1,
                                            .vertex_count = SCENE_VERTICES,
                                            .cluster_count = SCENE_CLUSTERS,
                                            .triangle_count = SCENE_TRIANGLES,
                                            .uv_count = SCENE_VERTICES};
    if (path == WALL_TEXTURED) {
        mesh.texturing = &texturing;
    }
    if (path == WALL_BLENDED) {
        scene->rows[CLEAR].blend = R3D_LOD_DITHER_LEVELS / 2;
    }
    r3d_span_writer_t writers[2];

    enum { NEAR_CANDIDATE = 2 };

    const raster_split_hidden_rates_t unprofitable = {
        .net_ns_per_hidden_box_pixel = INFINITY, .valid = true, .probe_phase = NEAR_CANDIDATE};
    r3d_hidden_slice_t ungated = {0};
    r3d_hidden_slice_t gated = {.rates = &unprofitable};
    for (int run = 0; run < 2; run++) {
        r3d_span_target_t target = scene_target(run, SCENE_H, writes ? &writers[run] : NULL);
        target.skip_hidden = run == 0 || gate;
        r3d_pipeline_work_set_hidden(work, gate ? (run == 0 ? &ungated : &gated) : NULL);
        if (path == WALL_BLENDED) {
            r3d_pipeline_draw_blended(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS, scene->cs, scene->rows, &target,
                                      work, true);
        } else {
            r3d_pipeline_draw(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS, scene->cs, scene->rows, &target, work);
        }
        if (run == 0) {
            r3d_pipeline_work_set_hidden(work, NULL);
            TEST_ASSERT_TRUE(r3d_pipeline_cluster_hidden(scene->rows, mesh.clusters, BEHIND_WALL_NEAR, &target, work));
            TEST_ASSERT_TRUE(r3d_pipeline_cluster_hidden(scene->rows, mesh.clusters, BEHIND_WALL_FAR, &target, work));
            TEST_ASSERT_FALSE(r3d_pipeline_cluster_hidden(scene->rows, mesh.clusters, PARTLY_BEHIND, &target, work));
        }
    }
    if (gate) {
        TEST_ASSERT_EQUAL_UINT32(SCENE_CLUSTERS, ungated.tally.tested);
        TEST_ASSERT_EQUAL_UINT32(2, ungated.tally.skipped);
        TEST_ASSERT_TRUE(ungated.tally.pixels_read < ungated.tally.box_pixels);
        TEST_ASSERT_EQUAL_UINT32(SCENE_CLUSTERS, gated.tally.candidates);
        TEST_ASSERT_EQUAL_UINT32(1, gated.tally.tested);
        TEST_ASSERT_EQUAL_UINT32(1, gated.tally.skipped);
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
    scene_draws_alike_with_different_hidden_tests(WALL_READING, false);
}

static void
test_the_hidden_test_changes_no_pixel_of_a_writing_draw(void) {
    scene_draws_alike_with_different_hidden_tests(WALL_WRITING, false);
}

static void
test_gated_and_ungated_hidden_tests_draw_the_same_pixels(void) {
    scene_draws_alike_with_different_hidden_tests(WALL_WRITING, true);
}

static void
test_partial_gate_preserves_the_reading_draw(void) {
    scene_draws_alike_with_different_hidden_tests(WALL_READING, true);
}

static void
test_partial_gate_preserves_the_textured_draw(void) {
    scene_draws_alike_with_different_hidden_tests(WALL_TEXTURED, true);
}

static void
test_partial_gate_preserves_the_blended_draw(void) {
    scene_draws_alike_with_different_hidden_tests(WALL_BLENDED, true);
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
            r3d_pipeline_transform(&mesh, &lens, BOUNDED_SCENE_ORDER, BOUNDED_SCENE_CLUSTERS, scene->cs, scene->rows,
                                   true);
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
                r3d_pipeline_draw(&mesh, &lens, BOUNDED_SCENE_ORDER, BOUNDED_SCENE_CLUSTERS, scene->cs,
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
    return fills.plain + fills.solid;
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
        r3d_pipeline_transform(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS, scene->cs, scene->rows, true);
        r3d_span_writer_t writer;
        r3d_span_target_t target = scene_target(0, SCENE_H, writes ? &writer : NULL);
        target.skip_hidden = skipping;
        memset(&fills, 0, sizeof fills);
        r3d_pipeline_draw(&mesh, &lens, NEAREST_FIRST, SCENE_CLUSTERS, scene->cs, scene->rows, &target, work);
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

/* One cluster of the bounded scene drawn alone, with no rows so none is
 * skipped. */
static void
draw_one_cluster_counting_fills(int cluster, bool writes, bool skipping) {
    cleanup();
    scene_open();
    build_bounded_scene();
    const r3d_lit_mesh_t mesh = scene_mesh();
    const r3d_lens_t lens = r3d_pixel_lens(SCENE_W, SCENE_H);
    const uint16_t only = (uint16_t)cluster;
    r3d_pipeline_transform(&mesh, &lens, &only, 1, scene->cs, scene->rows, true);
    r3d_span_writer_t writer;
    r3d_span_target_t target = scene_target(0, SCENE_H, writes ? &writer : NULL);
    target.skip_hidden = skipping;
    memset(&fills, 0, sizeof fills);
    r3d_pipeline_draw(&mesh, &lens, &only, 1, scene->cs, NULL, &target, work);
}

/* The front and clipped paths dispatch the same fill in either mode. */
static void
test_skipping_preserves_fill_dispatch_in_front_and_clipped(void) {
    static const int clusters[] = {BOUNDED_QUAD, ACROSS_NEAR, OFF_RANGE};
    for (size_t k = 0; k < sizeof clusters / sizeof clusters[0]; k++) {
        for (int writes = 0; writes <= 1; writes++) {
            draw_one_cluster_counting_fills(clusters[k], writes, true);
            const int with_skipping = fills.plain;
            draw_one_cluster_counting_fills(clusters[k], writes, false);
            TEST_ASSERT_GREATER_THAN(0, fills.plain);
            TEST_ASSERT_EQUAL_INT(with_skipping, fills.plain);
            TEST_ASSERT_EQUAL_INT(fills.plain, fills_total());
        }
    }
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
            r3d_pipeline_transform(&mesh, &lens, &only, 1, scene->cs, scene->rows, true);
            TEST_ASSERT_FALSE(scene->rows[BOUNDED_QUAD].unbounded);
            const r3d_lit_cluster_t* c = &scene->clusters[BOUNDED_QUAD];
            for (int v = c->vertex_first; v < c->vertex_first + c->vertex_count; v++) {
                scene->cs[v].sx = (int16_t)(scene->cs[v].sx + (SHIFT_PIXELS * R3D_SUBPIXEL));
            }
            scene->cs[c->vertex_first].iz = 0.0F;
            r3d_span_target_t target = scene_target(0, SCENE_H, NULL);
            target.skip_hidden = skipping;
            r3d_pipeline_draw(&mesh, &lens, &only, 1, scene->cs, with_rows ? scene->rows : NULL, &target, work);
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
    r3d_pipeline_transform(&mesh, &lens, &only, 1, scene->cs, scene->rows, true);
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
        r3d_pipeline_draw(&mesh, &lens, &only, 1, scene->cs, run == 0 ? scene->rows : NULL, &target, work);
        for (int i = 0; i < SCENE_W * SCENE_H; i++) {
            TEST_ASSERT_EQUAL_UINT16(UNTOUCHED_COLOUR, plane(run, PLANE_COLOUR)[i]);
            TEST_ASSERT_EQUAL_UINT16(R3D_DEPTH_EMPTY, plane(run, PLANE_DEPTH)[i]);
        }
    }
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
            r3d_pipeline_transform(&mesh, &lens, &index, 1, &out, &rows, false);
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
    RUN_TEST(test_transform_fast_range_bits);
    RUN_TEST(test_clipped_and_mixed_clusters_keep_the_target_style);
    RUN_TEST(test_styles_match_pipeline_colours);
    RUN_TEST(test_hidden_gate_accepts_a_large_hidden_draw);
    RUN_TEST(test_hidden_frame_accepts_the_same_large_hidden_draw);
    RUN_TEST(test_hidden_gate_weighs_saving_against_the_box_scan);
    RUN_TEST(test_hidden_rates_fold_and_forget);
    RUN_TEST(test_hidden_frame_retries_an_empty_probe_and_recovers);
    RUN_TEST(test_hidden_frame_savings_at_the_scan_cost_boundary);
    RUN_TEST(test_depth_step_limit_caps_at_the_boundary);
    RUN_TEST(test_flat_fill_keeps_the_uncapped_walk);
    RUN_TEST(test_hidden_tally_overflow_keeps_the_cluster_sample);
    RUN_TEST(test_gated_and_ungated_hidden_tests_draw_the_same_pixels);
    RUN_TEST(test_partial_gate_preserves_the_reading_draw);
    RUN_TEST(test_partial_gate_preserves_the_textured_draw);
    RUN_TEST(test_partial_gate_preserves_the_blended_draw);
    RUN_TEST(test_the_hidden_test_changes_no_pixel_of_a_reading_draw);
    RUN_TEST(test_the_hidden_test_changes_no_pixel_of_a_writing_draw);
    RUN_TEST(test_rows_change_no_pixel_of_a_draw);
    RUN_TEST(test_infinite_depth_bounded_cluster_draws_nothing);
    RUN_TEST(test_a_reading_draw_reaches_no_fill_for_a_hidden_cluster_only_when_skipping);
    RUN_TEST(test_a_writing_draw_reaches_no_fill_for_a_hidden_cluster_only_when_skipping);
    RUN_TEST(test_skipping_preserves_fill_dispatch_in_front_and_clipped);
    RUN_TEST(test_bounded_rows_skip_the_per_triangle_depth_test);
}

SUITE_REGISTER(run_r3d_style_pipeline_suite);
#endif
