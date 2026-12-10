/*
 * Portable suite: a raster drawing several mesh instances, each at its own
 * baked model, into one picture. Each instance is one unit quad facing the
 * camera, so where a transform put it is read straight off the picture:
 * a pixel is the quad's colour, or the clear colour.
 */

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "box3f_expect.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "unity.h"

#include "core/memory.h"
#include "image/pixel/rgb565.h"
#include "math/geometry/box3f.h"
#include "math/linear/mat3f.h"
#include "math/linear/transformf.h"
#include "r3d_quad_mesh.h"
#include "render/lod/r3d_lod.h"
#include "render/r3d_lit_mesh.h"
#include "render/r3d_pipeline.h"
#include "render/raster.h"
#include "render/raster_internal.h"
#include "render/view/raster_cull_view.h"
#include "testkit/cleanup.h"

#define SIZE   64
#define CLEAR  0x1234
#define CENTER (SIZE / 2)

typedef struct {
    int16_t positions[4][3];
    uint8_t colors[4][3];
    uint16_t triangles[2][3];
    r3d_lit_cluster_t cluster;
    r3d_lit_node_t node;
    r3d_lit_mesh_t mesh;
} quad_t;

/* A unit-sided quad in the plane z = 0, centred on (cx, 0, 0), two-sided so
 * a turn that shows its back still draws. Counter-clockwise from +z. */
static void
make_quad(quad_t* q, uint8_t red, uint8_t green, uint8_t blue, int16_t cx) {
    const int16_t xs[4] = {(int16_t)(cx - 1), (int16_t)(cx + 1), (int16_t)(cx + 1), (int16_t)(cx - 1)};
    const int16_t ys[4] = {-1, -1, 1, 1};
    for (int i = 0; i < 4; i++) {
        q->positions[i][0] = xs[i];
        q->positions[i][1] = ys[i];
        q->positions[i][2] = 0;
        q->colors[i][0] = red;
        q->colors[i][1] = green;
        q->colors[i][2] = blue;
    }
    q->triangles[0][0] = 0;
    q->triangles[0][1] = 1;
    q->triangles[0][2] = 2;
    q->triangles[1][0] = 0;
    q->triangles[1][1] = 2;
    q->triangles[1][2] = 3;
    q->cluster = (r3d_lit_cluster_t){0, 4, 0, 2, {{(int16_t)(cx - 1), -1, 0}, {(int16_t)(cx + 1), 1, 0}}, true, 0, 0};
    q->node = (r3d_lit_node_t){{{(int16_t)(cx - 1), -1, 0}, {(int16_t)(cx + 1), 1, 0}}, 0, 1, true};
    q->mesh = (r3d_lit_mesh_t){.positions = q->positions,
                               .colors = q->colors,
                               .triangles = q->triangles,
                               .clusters = &q->cluster,
                               .nodes = &q->node,
                               .vertex_count = 4,
                               .triangle_count = 2,
                               .cluster_count = 1,
                               .node_count = 1,
                               .position_scale = 1};
}

static const fixture_camera_t CAMERA = {{0.0F, 0.0F, -10.0F}, {0.0F, 0.0F, 1.0F}, 1.0F, 1.0F};

typedef struct {
    uint16_t* color;
    uint16_t* depth;
    raster_stats_t stats;
    int drawn_count; /* raster_drawn_count()'s */
    void* scratch;   /* the caller frees it */
} drawn_t;

/* `count` instances, then `batch_count` batches, drawn with `settings` (NULL: the default). */
static drawn_t
draw_set(const r3d_instance_t* instances, int count, const r3d_batch_draw_t* batches, int batch_count,
         const render_settings_t* settings) {
    raster_t* const raster = malloc(sizeof *raster);
    TEST_ASSERT_NOT_NULL(raster);
    *raster = (raster_t){.instances = instances,
                         .instance_count = count,
                         .batches = batches,
                         .batch_count = batch_count,
                         .width = SIZE,
                         .height = SIZE,
                         .clear = CLEAR,
                         .settings = settings};
    drawn_t out = {.scratch = malloc(raster_scratch_bytes(raster))};
    TEST_ASSERT_NOT_NULL(out.scratch);
    raster->scratch = out.scratch;
    const render_view_t frame_view = render_view_fixture(&CAMERA, raster, 0);
    out.stats = raster_draw(raster, &frame_view);
    out.color = raster_color(raster);
    out.depth = raster_depth(raster);
    out.drawn_count = raster_drawn_count(raster);
    free(raster);
    return out;
}

static drawn_t
draw_with(const r3d_instance_t* instances, int count, const r3d_batch_draw_t* batches, int batch_count) {
    return draw_set(instances, count, batches, batch_count, NULL);
}

static drawn_t
draw(const r3d_instance_t* instances, int count) {
    return draw_with(instances, count, NULL, 0);
}

/* A model that scales every axis by `scale` and moves by (x, 0, z). */
static mat4f_t
placed(float x, float z, float scale) {
    transformf_t pose = transformf_identity();
    transformf_set_position(&pose, (vec3f_t){x, 0, z});
    transformf_set_scale(&pose, (vec3f_t){scale, scale, scale});
    return transformf_compute_matrix(&pose);
}

/* The quad is 3.2 pixels from its centre in each direction at depth 10 and
 * a half field of view of 1, and a unit's x steps 3.2 pixels along the row. */
static uint16_t
pixel(const uint16_t* color, float units_from_center) {
    return color[(CENTER * SIZE) + CENTER + (int)(units_from_center * 3.2F)];
}

static void
test_a_mesh_with_no_model_draws_where_it_is(void) {
    quad_t red;
    make_quad(&red, 255, 0, 0, 0);
    const r3d_instance_t one = {&red.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const drawn_t drawn = draw(&one, 1);
    TEST_ASSERT_NOT_EQUAL_HEX16(CLEAR, pixel(drawn.color, 0.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(drawn.color, 3.0F));
    free(drawn.scratch);
}

static void
test_two_instances_appear_at_their_own_models(void) {
    struct {
        quad_t red;
        quad_t green;
        mat4f_t left;
        mat4f_t right;
    }* const work = malloc(sizeof *work);

    TEST_ASSERT_NOT_NULL(work);

    make_quad(&work->red, 255, 0, 0, 0);
    make_quad(&work->green, 0, 255, 0, 0);
    const r3d_instance_t red_alone = {&work->red.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const r3d_instance_t green_alone = {&work->green.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    drawn_t alone = draw(&red_alone, 1);
    const uint16_t red_pixel = pixel(alone.color, 0.0F);
    free(alone.scratch);
    alone = draw(&green_alone, 1);
    const uint16_t green_pixel = pixel(alone.color, 0.0F);
    free(alone.scratch);
    TEST_ASSERT_NOT_EQUAL_HEX16(red_pixel, green_pixel);

    work->left = placed(-3.0F, 0.0F, 1.0F);
    work->right = placed(3.0F, 0.0F, 1.0F);
    const r3d_instance_t both[] = {{&work->red.mesh, &work->left, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS},
                                   {&work->green.mesh, &work->right, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS}};
    const drawn_t drawn = draw(both, 2);
    TEST_ASSERT_EQUAL_HEX16(red_pixel, pixel(drawn.color, -3.0F));
    TEST_ASSERT_EQUAL_HEX16(green_pixel, pixel(drawn.color, 3.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(drawn.color, 0.0F));
    free(drawn.scratch);
    free(work);
}

static void
test_position_ticks_keep_a_placed_instance_in_model_units(void) {
    enum { POSITION_SCALE = 8 };

    struct {
        quad_t unit;
        quad_t ticks;
    }* const work = malloc(sizeof *work);

    TEST_ASSERT_NOT_NULL(work);
    make_quad(&work->unit, 255, 0, 0, 0);
    make_quad(&work->ticks, 255, 0, 0, 0);
    for (int i = 0; i < 4; i++) {
        for (int axis = 0; axis < 3; axis++) {
            work->ticks.positions[i][axis] *= POSITION_SCALE;
        }
    }
    work->ticks.cluster.bounds.lo = vec3s_scale(work->ticks.cluster.bounds.lo, POSITION_SCALE);
    work->ticks.cluster.bounds.hi = vec3s_scale(work->ticks.cluster.bounds.hi, POSITION_SCALE);
    work->ticks.node.bounds = work->ticks.cluster.bounds;
    work->ticks.mesh.position_scale = POSITION_SCALE;
    const mat4f_t model = placed(3.0F, 0.0F, 1.0F);
    const r3d_instance_t reference = {&work->unit.mesh, &model, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS},
                         scaled = {&work->ticks.mesh, &model, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const drawn_t expected = draw(&reference, 1);
    const drawn_t actual = draw(&scaled, 1);
    TEST_ASSERT_NOT_EQUAL_HEX16(CLEAR, pixel(actual.color, 3.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(actual.color, 0.0F));
    TEST_ASSERT_EQUAL_HEX16_ARRAY(expected.color, actual.color, SIZE * SIZE);
    free(expected.scratch);
    free(actual.scratch);
    free(work);
}

static void
test_every_lens_operation_keeps_the_affine_bottom_row(void) {
    const mat4f_t model = placed(3.0F, -2.0F, 0.5F);
    for (int quarter = 0; quarter < 4; quarter++) {
        r3d_lens_t lens;
        memset(&lens, 0x5a, sizeof lens);
        const render_view_t frame_view = render_view_fixture_at(&CAMERA, (viewport_t){SIZE, SIZE, quarter});
        r3d_lens_init(&lens, &frame_view, 8);
        for (int operation = 0; operation < 3; operation++) {
            if (operation == 1) {
                r3d_lens_fit(&lens, SIZE / 2, SIZE);
            } else if (operation == 2) {
                r3d_lens_place(&lens, &model, 8);
            }
            for (int c = 0; c < 4; c++) {
                TEST_ASSERT_EQUAL_FLOAT(c == 3 ? 1.0F : 0.0F, lens.m.m[3][c]);
            }
        }
    }
}

static void
test_a_scale_widens_an_instance_about_its_position(void) {
    quad_t red;
    make_quad(&red, 255, 0, 0, 0);
    /* 1.5 units from the centre is outside the unit quad and inside a scale of 2. */
    const mat4f_t doubled_at = placed(0.0F, 0.0F, 2.0F);
    const r3d_instance_t plain = {&red.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const r3d_instance_t doubled = {&red.mesh, &doubled_at, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    drawn_t drawn = draw(&plain, 1);
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(drawn.color, 1.5F));
    free(drawn.scratch);
    drawn = draw(&doubled, 1);
    TEST_ASSERT_NOT_EQUAL_HEX16(CLEAR, pixel(drawn.color, 1.5F));
    free(drawn.scratch);
}

static void
test_a_rotation_turns_an_instance_about_its_position(void) {
    quad_t offset; /* centred 3 units to the right in its own space */
    make_quad(&offset, 0, 0, 255, 3);
    /* A half turn about y, baked: x and z negated. */
    transformf_t pose = transformf_identity();
    transformf_set_rotation(&pose, (quatf_t){0, 1, 0, 0});
    const mat4f_t half_turn = transformf_compute_matrix(&pose);
    const r3d_instance_t as_built = {&offset.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const r3d_instance_t turned = {&offset.mesh, &half_turn, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    drawn_t drawn = draw(&as_built, 1);
    TEST_ASSERT_NOT_EQUAL_HEX16(CLEAR, pixel(drawn.color, 3.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(drawn.color, -3.0F));
    free(drawn.scratch);
    drawn = draw(&turned, 1);
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(drawn.color, 3.0F));
    TEST_ASSERT_NOT_EQUAL_HEX16(CLEAR, pixel(drawn.color, -3.0F));
    free(drawn.scratch);
}

static void
test_a_nearer_instance_covers_a_farther_one_whichever_is_drawn_first(void) {
    struct {
        quad_t red;
    }* const work = malloc(sizeof *work);

    TEST_ASSERT_NOT_NULL(work);
    quad_t green;
    make_quad(&work->red, 255, 0, 0, 0);
    make_quad(&green, 0, 255, 0, 0);
    const mat4f_t nearer = placed(0.0F, -2.0F, 1.0F);
    const r3d_instance_t near_first[] = {{&green.mesh, &nearer, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS},
                                         {&work->red.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS}};
    const r3d_instance_t far_first[] = {{&work->red.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS},
                                        {&green.mesh, &nearer, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS}};
    drawn_t drawn = draw(near_first, 2);
    const uint16_t first = pixel(drawn.color, 0.0F);
    free(drawn.scratch);
    drawn = draw(far_first, 2);
    const uint16_t second = pixel(drawn.color, 0.0F);
    free(drawn.scratch);
    TEST_ASSERT_EQUAL_HEX16(first, second);
    TEST_ASSERT_NOT_EQUAL_HEX16(CLEAR, first);
    free(work);
}

/* Copies at many poses: off screen, behind the camera, crossing each edge,
 * turned and scaled, in units and in ticks. */
enum { COPIES_PER_ROW = 9, COPY_ROWS = 6, COPIES = COPIES_PER_ROW * COPY_ROWS, TICKS = 8 };

static void
pose_copies(mat4f_t models[COPIES]) {
    for (int i = 0; i < COPIES; i++) {
        const int column = i % COPIES_PER_ROW, row = i / COPIES_PER_ROW;
        transformf_t pose = transformf_identity();
        transformf_set_position(&pose, (vec3f_t){(float)(column - (COPIES_PER_ROW / 2)) * 2.7F, (float)(row % 3) - 1.0F,
                                                 (float)row * 5.5F - 13.0F});
        const float half_angle = (float)i * 0.37F;
        transformf_set_rotation(&pose, (quatf_t){0.0F, sinf(half_angle), 0.0F, cosf(half_angle)});
        const float scale = 0.5F + (float)(i % 4) * 0.5F;
        transformf_set_scale(&pose, (vec3f_t){scale, scale, scale});
        models[i] = transformf_compute_matrix(&pose);
    }
}

static void
test_world_boxes_keep_every_copy_s_pixels_depth_and_clusters(void) {
    quad_t* unit = malloc(sizeof *unit);
    quad_t* ticks = malloc(sizeof *ticks);
    mat4f_t* models = malloc(COPIES * sizeof *models);
    box3f_t* boxes = malloc(COPIES * sizeof *boxes);
    r3d_instance_t* tested = malloc(COPIES * sizeof *tested);
    r3d_instance_t* boxed = malloc(COPIES * sizeof *boxed);
    TEST_ASSERT_TRUE(unit != NULL && ticks != NULL && models != NULL && boxes != NULL && tested != NULL
                     && boxed != NULL);
    make_quad(unit, 255, 0, 0, 0);
    make_quad(ticks, 0, 0, 255, 1);
    for (int i = 0; i < 4; i++) {
        for (int axis = 0; axis < 3; axis++) {
            ticks->positions[i][axis] *= TICKS;
        }
    }
    ticks->cluster.bounds.lo = vec3s_scale(ticks->cluster.bounds.lo, TICKS);
    ticks->cluster.bounds.hi = vec3s_scale(ticks->cluster.bounds.hi, TICKS);
    ticks->node.bounds = ticks->cluster.bounds;
    ticks->mesh.position_scale = TICKS;
    pose_copies(models);
    for (int i = 0; i < COPIES; i++) {
        const r3d_lit_mesh_t* mesh = i % 2 == 0 ? &unit->mesh : &ticks->mesh;
        boxes[i] = r3d_lit_mesh_world_bounds(mesh, &models[i]);
        tested[i] = (r3d_instance_t){mesh, &models[i], NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
        boxed[i] = (r3d_instance_t){mesh, &models[i], &boxes[i], NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    }
    const drawn_t expected = draw(tested, COPIES);
    const drawn_t actual = draw(boxed, COPIES);
    TEST_ASSERT_GREATER_THAN_INT(0, expected.stats.clusters);
    TEST_ASSERT_LESS_THAN_INT(COPIES, expected.stats.clusters); /* some copies are off screen */
    TEST_ASSERT_EQUAL_INT(expected.stats.clusters, actual.stats.clusters);
    TEST_ASSERT_EQUAL_INT(expected.stats.triangles, actual.stats.triangles);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(expected.color, actual.color, SIZE * SIZE);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(expected.depth, actual.depth, SIZE * SIZE);
    free(expected.scratch);
    free(actual.scratch);
    free(boxed);
    free(tested);
    free(boxes);
    free(models);
    free(ticks);
    free(unit);
}

static void
expect_world_box_at_centre(const r3d_lit_mesh_t* mesh, const box3f_t* box, bool visible) {
    const r3d_instance_t boxed = {mesh, NULL, box, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const drawn_t drawn = draw(&boxed, 1);
    TEST_ASSERT_EQUAL_INT(visible, drawn.stats.clusters);
    TEST_ASSERT_EQUAL_INT(visible, pixel(drawn.color, 0.0F) != CLEAR);
    free(drawn.scratch);
}

static void
test_an_instance_whose_world_box_is_off_screen_is_skipped(void) {
    quad_t red;
    make_quad(&red, 255, 0, 0, 0);
    const box3f_t behind = {{-1.0F, -1.0F, -30.0F}, {1.0F, 1.0F, -20.0F}};
    expect_world_box_at_centre(&red.mesh, &behind, false);
}

/* The camera at z = -10 sees x and y within the depth from it, so at z = 0 a
 * box is outside past 10; its near plane is z = -9. Each box lies about a quad
 * that is in plain view, so only the box can skip it. */
static const struct {
    const char* side;
    box3f_t box;
} OUTSIDE[] = {
    {"right", {{11.5F, -1.0F, -1.0F}, {12.5F, 1.0F, 1.0F}}},
    {"left", {{-12.5F, -1.0F, -1.0F}, {-11.5F, 1.0F, 1.0F}}},
    {"top", {{-1.0F, 11.5F, -1.0F}, {1.0F, 12.5F, 1.0F}}},
    {"bottom", {{-1.0F, -12.5F, -1.0F}, {1.0F, -11.5F, 1.0F}}},
    {"behind the eye", {{-1.0F, -1.0F, -20.0F}, {1.0F, 1.0F, -12.0F}}},
    {"before the near plane", {{-0.1F, -0.1F, -9.6F}, {0.1F, 0.1F, -9.2F}}},
};

static void
test_a_world_box_wholly_outside_one_plane_skips_its_instance(void) {
    quad_t red;
    make_quad(&red, 255, 0, 0, 0);
    const r3d_instance_t plain = {&red.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const drawn_t seen = draw(&plain, 1);
    TEST_ASSERT_EQUAL_INT(1, seen.stats.clusters);
    free(seen.scratch);
    for (size_t i = 0; i < sizeof OUTSIDE / sizeof OUTSIDE[0]; i++) {
        const r3d_instance_t boxed = {&red.mesh, NULL, &OUTSIDE[i].box, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
        const drawn_t drawn = draw(&boxed, 1);
        TEST_ASSERT_EQUAL_INT_MESSAGE(0, drawn.stats.clusters, OUTSIDE[i].side);
        TEST_ASSERT_EQUAL_INT_MESSAGE(0, drawn.stats.triangles, OUTSIDE[i].side);
        TEST_ASSERT_EQUAL_HEX16_MESSAGE(CLEAR, pixel(drawn.color, 0.0F), OUTSIDE[i].side);
        free(drawn.scratch);
    }
}

/* A unit quad turned into each side's edge keeps its box straddling that
 * plane, and a box crossing the near plane is kept too. */
static void
test_a_world_box_straddling_a_plane_keeps_the_instance_and_its_pixels(void) {
    quad_t red;
    make_quad(&red, 255, 0, 0, 0);

    static const struct {
        const char* side;
        float x, y;
    } EDGES[] = {{"right", 10.0F, 0.0F}, {"left", -10.0F, 0.0F}, {"top", 0.0F, 10.0F}, {"bottom", 0.0F, -10.0F}};

    for (size_t i = 0; i < sizeof EDGES / sizeof EDGES[0]; i++) {
        transformf_t pose = transformf_identity();
        transformf_set_position(&pose, (vec3f_t){EDGES[i].x, EDGES[i].y, 0.0F});
        const mat4f_t model = transformf_compute_matrix(&pose);
        const box3f_t box = r3d_lit_mesh_world_bounds(&red.mesh, &model);
        const r3d_instance_t unboxed = {&red.mesh, &model, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS},
                             boxed = {&red.mesh, &model, &box, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
        const drawn_t expected = draw(&unboxed, 1);
        const drawn_t actual = draw(&boxed, 1);
        TEST_ASSERT_EQUAL_INT_MESSAGE(1, expected.stats.clusters, EDGES[i].side);
        TEST_ASSERT_EQUAL_INT_MESSAGE(1, actual.stats.clusters, EDGES[i].side);
        TEST_ASSERT_EQUAL_INT_MESSAGE(expected.stats.triangles, actual.stats.triangles, EDGES[i].side);
        TEST_ASSERT_EQUAL_HEX16_ARRAY(expected.color, actual.color, SIZE * SIZE);
        TEST_ASSERT_EQUAL_HEX16_ARRAY(expected.depth, actual.depth, SIZE * SIZE);
        free(expected.scratch);
        free(actual.scratch);
    }
    const box3f_t across_near = {{-0.1F, -0.1F, -9.5F}, {0.1F, 0.1F, -8.5F}};
    expect_world_box_at_centre(&red.mesh, &across_near, true);
}

static void
test_with_culling_off_an_off_screen_world_box_does_not_skip(void) {
    quad_t red;
    make_quad(&red, 255, 0, 0, 0);
    const r3d_instance_t boxed = {&red.mesh, NULL, &OUTSIDE[0].box, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const drawn_t on = draw(&boxed, 1);
    TEST_ASSERT_EQUAL_INT(0, on.stats.clusters);
    free(on.scratch);
    render_settings_t cull_off = RENDER_SETTINGS_DEFAULT;
    cull_off.cull = false;
    const drawn_t off = draw_set(&boxed, 1, NULL, 0, &cull_off);
    TEST_ASSERT_EQUAL_INT(1, off.stats.clusters);
    TEST_ASSERT_NOT_EQUAL_HEX16(CLEAR, pixel(off.color, 0.0F));
    free(off.scratch);
}

static void
test_a_world_box_with_no_model_is_the_root_box_in_model_units(void) {
    quad_t q;
    make_quad(&q, 255, 0, 0, 3); /* x from 2 to 4, y from -1 to 1 */
    q.mesh.position_scale = 2;
    const box3f_t want = {{1.0F, -0.5F, 0.0F}, {2.0F, 0.5F, 0.0F}};
    box3f_expect_within(0.0F, want, r3d_lit_mesh_world_bounds(&q.mesh, NULL));
}

/* The model that doubles, turns by twice `half_angle` about z and moves by (5, 6, 7). */
static mat4f_t
doubled_turned_moved(float half_angle) {
    transformf_t pose = transformf_identity();
    transformf_set_rotation(&pose, (quatf_t){0.0F, 0.0F, sinf(half_angle), cosf(half_angle)});
    transformf_set_scale(&pose, (vec3f_t){2.0F, 2.0F, 2.0F});
    transformf_set_position(&pose, (vec3f_t){5.0F, 6.0F, 7.0F});
    return transformf_compute_matrix(&pose);
}

/* An eighth of a turn about z, doubled and moved: the quad's corners land on
 * a diamond, and the box holds all four, not only the corners of its own box. */
static void
test_a_world_box_through_a_model_holds_every_transformed_corner(void) {
    quad_t q;
    make_quad(&q, 255, 0, 0, 3);
    const mat4f_t model = doubled_turned_moved(0.39269908F /* an eighth of pi */);
    const float root_half = sqrtf(0.5F); /* x - y and x + y over both, from 1 to 5 */
    const box3f_t want = {{2.0F * root_half + 5.0F, 2.0F * root_half + 6.0F, 7.0F},
                          {10.0F * root_half + 5.0F, 10.0F * root_half + 6.0F, 7.0F}};
    box3f_expect_within(1e-4F, want, r3d_lit_mesh_world_bounds(&q.mesh, &model));
}

static void
test_a_mesh_s_bounding_sphere_is_centred_on_its_box_and_reaches_its_furthest_vertex(void) {
    static const int16_t corners[4][3] = {{0, 0, 0}, {8, 0, 0}, {8, 4, 0}, {0, 2, 0}};
    static const r3d_lit_cluster_t cluster = {0, 4, 0, 2, {{0, 0, 0}, {8, 4, 0}}, false, 0, 0};
    static const r3d_lit_node_t node = {{{0, 0, 0}, {8, 4, 0}}, 0, 1, true};
    r3d_lit_mesh_t mesh = r3d_quad_mesh(corners, NULL, NULL, &cluster, &node);
    mesh.position_scale = 2; /* ticks per unit: the box is 4 by 2 units */
    const spheref_t sphere = r3d_lit_mesh_bounding_sphere(&mesh);
    TEST_ASSERT_TRUE(vec3f_equal((vec3f_t){2.0F, 1.0F, 0.0F}, sphere.centre));
    TEST_ASSERT_FLOAT_WITHIN(1.0E-6F, sqrtf(5.0F), sphere.radius); /* corner (4, 2) or (0, 0): 2 by 1 from the centre */
}

/* A mesh at two ticks a unit whose one curve box reaches out of the root box on every axis it can: x and y below it,
 * z above it, the root being flat. */
enum { CURVE_BOX_TICKS = 2 };

static const int16_t BOXED_CORNERS[4][3] = {{0, 0, 0}, {8, 0, 0}, {8, 4, 0}, {0, 2, 0}};
static const r3d_lit_cluster_t BOXED_CLUSTER = {0, 4, 0, 2, {{0, 0, 0}, {8, 4, 0}}, false, 0, 0};
static const r3d_lit_node_t BOXED_NODE = {{{0, 0, 0}, {8, 4, 0}}, 0, 1, true};
static const r3d_curve_t BOXED_CURVE = {0, 2, {-10, -3, -4}, {-2, 3, 4}};

static r3d_lit_mesh_t
mesh_with_a_curve_box(void) {
    r3d_lit_mesh_t mesh = r3d_quad_mesh(BOXED_CORNERS, NULL, NULL, &BOXED_CLUSTER, &BOXED_NODE);
    mesh.position_scale = CURVE_BOX_TICKS;
    mesh.curves = &BOXED_CURVE;
    mesh.curve_count = 1;
    return mesh;
}

/* Corner `k` of the curve box in model units. */
static vec3f_t
curve_corner(int k) {
    const float units = 1.0F / (float)CURVE_BOX_TICKS;
    return (vec3f_t){(float)BOXED_CURVE.lo[0] * units
                         + (float)(k & 1) * (float)(BOXED_CURVE.hi[0] - BOXED_CURVE.lo[0]) * units,
                     (float)BOXED_CURVE.lo[1] * units
                         + (float)((k >> 1) & 1) * (float)(BOXED_CURVE.hi[1] - BOXED_CURVE.lo[1]) * units,
                     (float)BOXED_CURVE.lo[2] * units
                         + (float)((k >> 2) & 1) * (float)(BOXED_CURVE.hi[2] - BOXED_CURVE.lo[2]) * units};
}

static void
test_a_world_box_holds_a_curve_box_outside_the_root_box(void) {
    const r3d_lit_mesh_t mesh = mesh_with_a_curve_box();
    const box3f_t box = r3d_lit_mesh_world_bounds(&mesh, NULL);
    for (int k = 0; k < BOX3_CORNERS; k++) {
        TEST_ASSERT_TRUE(box3f_contains_point(box, curve_corner(k)));
    }
    for (int k = 0; k < 4; k++) {
        TEST_ASSERT_TRUE(
            box3f_contains_point(box, vec3f_scale(vec3f_from_vec3s(vec3s_from_array(BOXED_CORNERS[k]), 1.0F),
                                                  1.0F / (float)CURVE_BOX_TICKS)));
    }
}

/* Doubled, turned a quarter about z and moved: every corner of the curve box lands inside the box through the model. */
static void
test_a_world_box_through_a_model_holds_a_curve_box_outside_the_root_box(void) {
    const r3d_lit_mesh_t mesh = mesh_with_a_curve_box();
    const mat4f_t model = doubled_turned_moved(0.78539816F /* a quarter of pi */);
    const box3f_t box = r3d_lit_mesh_world_bounds(&mesh, &model);
    const float slack = 1e-4F;
    for (int k = 0; k < BOX3_CORNERS; k++) {
        const vec3f_t corner = mat4f_apply(&model, curve_corner(k));
        TEST_ASSERT_TRUE(corner.x >= box.lo.x - slack && corner.x <= box.hi.x + slack);
        TEST_ASSERT_TRUE(corner.y >= box.lo.y - slack && corner.y <= box.hi.y + slack);
        TEST_ASSERT_TRUE(corner.z >= box.lo.z - slack && corner.z <= box.hi.z + slack);
    }
}

/* The furthest point of the curve box from the sphere's centre is further than any vertex, so the sphere is
 * as big as the box makes it, and its centre is that of the box holding both. */
static void
test_a_bounding_sphere_holds_a_curve_box_outside_the_root_box(void) {
    const r3d_lit_mesh_t mesh = mesh_with_a_curve_box();
    const spheref_t sphere = r3d_lit_mesh_bounding_sphere(&mesh);
    const box3f_t both = r3d_lit_mesh_world_bounds(&mesh, NULL);
    vec3f_expect_within(1e-6F, box3f_centre(both), sphere.centre);
    float furthest = 0.0F;
    for (int k = 0; k < BOX3_CORNERS; k++) {
        const vec3f_t d = vec3f_sub(curve_corner(k), sphere.centre);
        furthest = fmaxf(furthest, vec3f_length(d));
    }
    for (int v = 0; v < mesh.vertex_count; v++) {
        const vec3f_t d = vec3f_sub(
            vec3f_scale(vec3f_from_vec3s(vec3s_from_array(mesh.positions[v]), 1.0F), 1.0F / (float)CURVE_BOX_TICKS),
            sphere.centre);
        TEST_ASSERT_TRUE_MESSAGE(vec3f_length(d) < furthest, "a curve corner is the furthest point");
    }
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, furthest, sphere.radius);
}

/* Batches: copies of one quad from packed rows, each drawn as the instance
 * its placement makes. */
enum { BATCH_SETS = 2, CHUNK_REACH = 4 };

/* A turn row about z by `half_angle`: x and y zero, w the largest. */
static r3d_copy_turn_t
turn_about_z(float half_angle) {
    const float step = R3D_COPY_TURN_RANGE / (float)R3D_COPY_STEPS;
    return (r3d_copy_turn_t){{0, 0, (int16_t)lroundf(sinf(half_angle) / step)}, 3};
}

/* A place row `x` units along the chunk's row from its centre, in colour set `set`. */
static r3d_copy_place_t
place_at(float x, uint16_t set) {
    return (r3d_copy_place_t){{(int16_t)lroundf(x / CHUNK_REACH * (float)R3D_COPY_STEPS), 0, 0}, set};
}

/* `q`'s colours as BATCH_SETS sets, red then green, the mesh's view at set 0. */
static void
two_colour_sets(quad_t* q, uint8_t (*colours)[3]) {
    for (int v = 0; v < 4; v++) {
        memcpy(colours[v], (const uint8_t[3]){255, 0, 0}, 3);
        memcpy(colours[4 + v], (const uint8_t[3]){0, 255, 0}, 3);
    }
    q->mesh.colors = (const uint8_t (*)[3])colours;
}

static r3d_batch_t
batch_of(const quad_t* q, const r3d_copy_chunk_t* chunks, const r3d_copy_place_t* places, const r3d_copy_turn_t* turns,
         int copies) {
    return (r3d_batch_t){.chunks = chunks,
                         .places = places,
                         .turns = turns,
                         .colour_stride = (uint32_t)q->mesh.vertex_count,
                         .copy_radius = r3d_batch_copy_radius(&q->mesh),
                         .copy_count = (uint16_t)copies,
                         .chunk_count = (uint16_t)r3d_batch_chunks(copies)};
}

/* What a batch test draws from, on the heap: the device stack is small. */
typedef struct {
    quad_t q;
    uint8_t colours[4 * BATCH_SETS][3];
    r3d_copy_place_t places[R3D_BATCH_CHUNK_COPIES + 1];
    r3d_copy_turn_t turns[R3D_BATCH_CHUNK_COPIES + 1];
    mat4f_t models[R3D_BATCH_CHUNK_COPIES + 1];
    r3d_lit_mesh_t views[R3D_BATCH_CHUNK_COPIES + 1];
    r3d_instance_t one_each[R3D_BATCH_CHUNK_COPIES + 1];
} batch_rig_t;

static batch_rig_t*
batch_rig(void) {
    batch_rig_t* rig = calloc(1, sizeof *rig);
    TEST_ASSERT_NOT_NULL(rig);
    make_quad(&rig->q, 255, 0, 0, 0);
    return rig;
}

/* The batch drawn whole, into `got`, and its copies drawn one by one as
 * instances, into `want`, each with `backdrop`. */
static void
draw_batch_and_each(batch_rig_t* rig, const r3d_batch_t* batch, int copies, bool backdrop, drawn_t* got,
                    drawn_t* want) {
    const r3d_batch_draw_t batched = {
        {&rig->q.mesh, NULL, NULL, NULL, backdrop, R3D_INSTANCE_ALL_CLUSTERS}, batch, 0, 0, 0.0F};
    *got = draw_with(NULL, 0, &batched, 1);
    for (int i = 0; i < copies; i++) {
        rig->models[i] = r3d_batch_copy_model(batch, i);
        r3d_batch_copy_mesh(batch, &rig->q.mesh, i, &rig->views[i]);
        rig->one_each[i] =
            (r3d_instance_t){&rig->views[i], &rig->models[i], NULL, NULL, backdrop, R3D_INSTANCE_ALL_CLUSTERS};
    }
    *want = draw(rig->one_each, copies);
}

static void
test_a_batch_draws_each_copy_as_the_instance_its_rows_place(void) {
    batch_rig_t* rig = batch_rig();
    two_colour_sets(&rig->q, rig->colours);
    const float eighth = 0.39269908F; /* half of a quarter turn */
    static const r3d_copy_chunk_t chunk = {{0.0F, 0.0F, 0.0F}, CHUNK_REACH};

    enum { COPIES = 3 };

    rig->places[0] = place_at(-3.0F, 0);
    rig->places[1] = place_at(0.0F, 1);
    rig->places[2] = place_at(3.0F, 0);
    rig->turns[0] = turn_about_z(0.0F);
    rig->turns[1] = turn_about_z(eighth);
    rig->turns[2] = turn_about_z(eighth / 2.0F);
    const r3d_batch_t batch = batch_of(&rig->q, &chunk, rig->places, rig->turns, COPIES);
    drawn_t got;
    drawn_t want;
    draw_batch_and_each(rig, &batch, COPIES, false, &got, &want);
    TEST_ASSERT_EQUAL_INT(COPIES, got.drawn_count);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want.color, got.color, SIZE * SIZE);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want.depth, got.depth, SIZE * SIZE);
    /* The rows decode to the placements they were made from. */
    TEST_ASSERT_FLOAT_WITHIN(1e-3F, 3.0F, rig->models[2].m[0][MAT3F_AXES]);
    TEST_ASSERT_FLOAT_WITHIN(1e-4F, cosf(2.0F * eighth), rig->models[1].m[0][0]);
    TEST_ASSERT_FLOAT_WITHIN(1e-4F, sinf(2.0F * eighth), rig->models[1].m[1][0]);
    /* The middle copy is in its own set: green, where the others are red. */
    TEST_ASSERT_NOT_EQUAL_HEX16(pixel(got.color, -3.0F), pixel(got.color, 0.0F));
    TEST_ASSERT_EQUAL_HEX16(pixel(got.color, -3.0F), pixel(got.color, 3.0F));
    free(want.scratch);
    free(got.scratch);
    free(rig);
}

/* A backdrop batch's copies draw as backdrops: as the same copies drawn one
 * by one with the flag, each storing half the depth it would without it. */
static void
test_a_backdrop_batch_draws_each_copy_as_a_backdrop(void) {
    enum { COPIES = 2 };

    static const r3d_copy_chunk_t centre = {{0.0F, 0.0F, 0.0F}, CHUNK_REACH};
    batch_rig_t* rig = batch_rig();
    for (int i = 0; i < COPIES; i++) { /* unturned, at x = -3 and 3 */
        rig->places[i] = place_at(6.0F * (float)i - 3.0F, 0);
        rig->turns[i] = turn_about_z(0.0F);
    }
    const r3d_batch_t batch = batch_of(&rig->q, &centre, rig->places, rig->turns, COPIES);
    drawn_t got;
    drawn_t want;
    draw_batch_and_each(rig, &batch, COPIES, true, &got, &want);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want.depth, got.depth, SIZE * SIZE);
    rig->one_each[0].backdrop = false;
    const drawn_t plain = draw(rig->one_each, 1);
    const uint16_t stored = pixel(got.depth, -3.0F);
    TEST_ASSERT_NOT_EQUAL_UINT16(R3D_DEPTH_EMPTY, stored);
    TEST_ASSERT_UINT16_WITHIN(1, pixel(plain.depth, -3.0F) / 2, stored);
    free(want.scratch);
    free(got.scratch);
    free(plain.scratch);
    free(rig);
}

static void
test_copy_impostor_switch_holds_both_ways_and_draws_set_zero(void) {
    enum { NEAR, FAR, COPIES };

    batch_rig_t* rig = batch_rig();
    two_colour_sets(&rig->q, rig->colours);
    quad_t far;
    make_quad(&far, 255, 0, 0, 0);
    static const uint16_t faces[] = {RGB565BE(0x0000FF), RGB565BE(0x0000FF)};
    r3d_lit_cluster_t clusters[] = {far.cluster, far.cluster};
    clusters[0].triangle_count = 1;
    clusters[1].triangle_count = 1;
    clusters[1].triangle_first = 1;
    far.node.count = 2;
    far.mesh.clusters = clusters;
    far.mesh.cluster_count = 2;
    far.mesh.colors = NULL;
    far.mesh.face_colors = faces;
    const r3d_copy_chunk_t chunk = {{0.0F, 0.0F, 0.0F}, CHUNK_REACH};
    rig->places[NEAR] = place_at(-3.0F, 0);
    rig->places[FAR] = place_at(3.0F, 1);
    rig->places[NEAR].offset.z = -(int16_t)(R3D_COPY_STEPS / 2);
    rig->places[FAR].offset.z = (int16_t)(R3D_COPY_STEPS / 2);
    rig->turns[NEAR] = turn_about_z(0.0F);
    rig->turns[FAR] = turn_about_z(0.0F);
    uint32_t rungs = 0;
    r3d_batch_t batch = batch_of(&rig->q, &chunk, rig->places, rig->turns, COPIES);
    const r3d_far_t level = {&far.mesh, 0.5F, r3d_batch_copy_radius(&far.mesh), R3D_FAR_CARDS, 0, 0};
    batch.fars = &level;
    batch.far_count = 1;
    batch.rungs = &rungs;
    const r3d_batch_draw_t batched = {
        {&rig->q.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS}, &batch, 0, 0, 0.0F};
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    settings.lod.tolerance_px = 2.0F;
    settings.lod.hysteresis_px = 0.25F;
    raster_t* raster = calloc(1, sizeof *raster);
    TEST_ASSERT_NOT_NULL(raster);
    *raster = (raster_t){.batches = &batched,
                         .batch_count = 1,
                         .width = SIZE,
                         .height = SIZE,
                         .clear = CLEAR,
                         .picks_levels = true,
                         .settings = &settings};
    raster->scratch = malloc(raster_scratch_bytes(raster));
    TEST_ASSERT_NOT_NULL(raster->scratch);

    static const struct {
        float eye_z;
        bool picks;
        bool far;
    } poses[] = {{-10.0F, true, true}, {-6.5F, true, true},    {-10.0F, true, true}, {-5.75F, true, false},
                 {-8.0F, true, false}, {-10.0F, false, false}, {-10.0F, true, true}};

    for (size_t i = 0; i < sizeof poses / sizeof poses[0]; i++) {
        fixture_camera_t camera = CAMERA;
        camera.eye.z = poses[i].eye_z;
        raster->picks_levels = poses[i].picks;
        const render_view_t view = render_view_fixture(&camera, raster, 0);
        raster_draw(raster, &view);
        TEST_ASSERT_EQUAL_INT(COPIES, raster_drawn_count(raster));
        TEST_ASSERT_EQUAL_PTR(&rig->q.mesh, raster_drawn_copy(raster, NEAR)->instance.mesh);
        TEST_ASSERT_EQUAL_PTR(poses[i].far ? &far.mesh : &rig->q.mesh, raster_drawn_copy(raster, FAR)->instance.mesh);
        if (poses[i].far) {
            const float depth = r3d_batch_copy_position(&batch, FAR).z - camera.eye.z;
            const int column = CENTER + (int)(3.0F * CENTER / depth);
            TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), raster_color(raster)[CENTER * SIZE + column]);
        }
    }
    free(raster->scratch);
    free(raster);
    free(rig);
}

/* Two copies of a quad and the impostor they switch to, as the cull picks
 * them: a copy draws the impostor while its far error, projected at its
 * sphere, is under the LOD limit its own rung bit holds it to. On the heap:
 * the device stack is small. */
enum {
    PICK_COPIES = 2,
    PICK_ALL = (1 << PICK_COPIES) - 1,
    PICK_REACH = 40,
    PICK_RIGS_MAX = 2,
    PICK_NEAREST_DEPTH = 3,
    PICK_FARTHEST_DEPTH = 40
};

typedef struct {
    float x[PICK_COPIES], z[PICK_COPIES]; /* each copy's place, the batch's frame */
    float scale;                          /* the batch's uniform model scale, 0 for no model */
    float far_radius;                     /* the impostor's sphere, 0 for its mesh's own */
} pick_spec_t;

typedef struct {
    quad_t near, far;
    r3d_far_t levels[R3D_BATCH_FARS_MAX];
    r3d_copy_chunk_t chunk;
    r3d_copy_place_t places[PICK_COPIES];
    r3d_copy_turn_t turns[PICK_COPIES];
    uint32_t rungs;
    r3d_batch_t batch;
    mat4f_t model;
    r3d_batch_draw_t draw;
    render_settings_t settings;
    raster_t raster;
    void* extra_mesh_storage;
    raster_cull_t* cull_view;
    raster_attachment_t cull_attachment;
    const raster_attachment_t* attachments[1];
    float scale; /* what the model scales by: 1 without one */
} pick_rig_t;

static r3d_copy_place_t
place_in(float x, float z) {
    const float step = (float)PICK_REACH / (float)R3D_COPY_STEPS;
    return (r3d_copy_place_t){{(int16_t)lroundf(x / step), 0, (int16_t)lroundf(z / step)}, 0};
}

static pick_rig_t* live_rigs[PICK_RIGS_MAX];

static void
pick_rig_free(pick_rig_t* r) {
    for (int i = 0; i < PICK_RIGS_MAX; i++) {
        live_rigs[i] = live_rigs[i] == r ? NULL : live_rigs[i];
    }
    memory_free(r->cull_view);
    free(r->raster.scratch);
    free(r->extra_mesh_storage);
    free(r);
}

/* Frees the rigs a failed test left, so one failure does not starve the next test's. */
static void
release_pick_rigs(void) {
    for (int i = 0; i < PICK_RIGS_MAX; i++) {
        if (live_rigs[i] != NULL) {
            pick_rig_free(live_rigs[i]);
        }
    }
}

static pick_rig_t*
pick_rig(const pick_spec_t* spec) {
    pick_rig_t* r = calloc(1, sizeof *r);
    TEST_ASSERT_NOT_NULL(r);
    suite_set_test_cleanup(release_pick_rigs);
    int slot = 0;
    while (slot < PICK_RIGS_MAX && live_rigs[slot] != NULL) {
        slot++;
    }
    TEST_ASSERT_LESS_THAN_INT(PICK_RIGS_MAX, slot);
    live_rigs[slot] = r;
    make_quad(&r->near, 255, 0, 0, 0);
    make_quad(&r->far, 0, 0, 255, 0);
    r->chunk = (r3d_copy_chunk_t){{0.0F, 0.0F, 0.0F}, PICK_REACH};
    for (int c = 0; c < PICK_COPIES; c++) {
        r->places[c] = place_in(spec->x[c], spec->z[c]);
        r->turns[c] = turn_about_z(0.0F);
    }
    r->batch = batch_of(&r->near, &r->chunk, r->places, r->turns, PICK_COPIES);
    const float radius = spec->far_radius > 0.0F ? spec->far_radius : r3d_batch_copy_radius(&r->far.mesh);
    r->levels[0] = (r3d_far_t){&r->far.mesh, 0.5F, radius, R3D_FAR_CARDS, 0, 0};
    r->batch.fars = r->levels;
    r->batch.far_count = 1;
    r->batch.rungs = &r->rungs;
    r->scale = spec->scale > 0.0F ? spec->scale : 1.0F;
    r->draw =
        (r3d_batch_draw_t){{&r->near.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS}, &r->batch, 0, 0, 0.0F};
    if (spec->scale > 0.0F) {
        r->model = mat4f_identity();
        r->model.m[0][0] = r->model.m[1][1] = r->model.m[2][2] = spec->scale;
        r->draw.instance.model = &r->model;
    }
    r->settings = RENDER_SETTINGS_DEFAULT;
    r->settings.lod.tolerance_px = 2.0F;
    r->settings.lod.hysteresis_px = 0.25F;
    r->raster = (raster_t){.batches = &r->draw,
                           .batch_count = 1,
                           .width = SIZE,
                           .height = SIZE,
                           .clear = CLEAR,
                           .picks_levels = true,
                           .settings = &r->settings};
    r->raster.scratch = calloc(1, raster_scratch_bytes(&r->raster));
    TEST_ASSERT_NOT_NULL(r->raster.scratch);
    return r;
}

static void
pick_resize(pick_rig_t* r) {
    void* scratch = realloc(r->raster.scratch, raster_scratch_bytes(&r->raster));
    TEST_ASSERT_NOT_NULL(scratch);
    r->raster.scratch = scratch;
}

static raster_cull_t*
pick_attach_cull_view(pick_rig_t* r) {
    r->cull_view = memory_alloc(sizeof *r->cull_view, MEMORY_PSRAM);
    TEST_ASSERT_NOT_NULL(r->cull_view);
    memset(r->cull_view, 0, sizeof *r->cull_view);
    r->cull_attachment = raster_cull_view(r->cull_view);
    r->attachments[0] = &r->cull_attachment;
    r->raster.attachments = r->attachments;
    r->raster.attachment_count = sizeof r->attachments / sizeof r->attachments[0];
    pick_resize(r);
    return r->cull_view;
}

static render_view_t
pick_view(pick_rig_t* r, float eye_z) {
    fixture_camera_t camera = CAMERA;
    camera.eye.z = eye_z;
    return render_view_fixture(&camera, &r->raster, 0);
}

static void
pick_seed(pick_rig_t* r, uint32_t far) {
    for (int c = 0; c < PICK_COPIES; c++) {
        bits32_field_put(&r->rungs, c, R3D_BATCH_RUNG_BITS, (far >> c) & 1U);
    }
}

static uint32_t
pick_bits(const pick_rig_t* r) {
    uint32_t far = 0;
    for (int c = 0; c < PICK_COPIES; c++) {
        far |= (bits32_field_get(&r->rungs, c, R3D_BATCH_RUNG_BITS) != 0 ? 1U : 0U) << c;
    }
    return far;
}

/* Which copies the census kept draw the impostor, as bits, with the rung
 * bits `was` standing before it and the eye at z = `eye_z`. */
static uint32_t
pick_census(pick_rig_t* r, float eye_z, uint32_t was) {
    pick_seed(r, was);
    const render_view_t view = pick_view(r, eye_z);
    (void)raster_census(&r->raster, &view);
    uint32_t far = 0;
    for (int i = 0; i < raster_drawn_count(&r->raster); i++) {
        const r3d_batch_draw_t* kept = raster_drawn_copy(&r->raster, i);
        if (kept != NULL && raster_drawn_at(&r->raster, i)->mesh == &r->far.mesh) {
            far |= 1U << kept->copy;
        }
    }
    return far;
}

/* Draws at `eye_z` with the rung bits `was`, so the raster holds that census as drawn. */
static void
pick_draw(pick_rig_t* r, float eye_z, uint32_t was) {
    pick_seed(r, was);
    const render_view_t view = pick_view(r, eye_z);
    (void)raster_draw(&r->raster, &view);
}

/* The eye z at which copy `copy` stops being nearer than the impostor's
 * band, starting from near (`was_far` false) or from far: bisected from
 * a pose it draws the impostor from to one it does not. */
static float
pick_threshold(pick_rig_t* r, int copy, bool was_far) {
    const uint32_t bit = 1U << copy;
    const uint32_t was = was_far ? bit : 0U;
    const float z = r3d_batch_copy_position(&r->batch, copy).z * r->scale;
    float far_eye = z - PICK_FARTHEST_DEPTH * r->scale;
    float near_eye = z - PICK_NEAREST_DEPTH * r->scale;
    TEST_ASSERT_EQUAL_UINT32(bit, pick_census(r, far_eye, was) & bit);
    TEST_ASSERT_EQUAL_UINT32(0, pick_census(r, near_eye, was) & bit);
    for (int i = 0; i < 48; i++) {
        const float mid = 0.5F * (far_eye + near_eye);
        if ((pick_census(r, mid, was) & bit) != 0) {
            far_eye = mid;
        } else {
            near_eye = mid;
        }
    }
    return 0.5F * (far_eye + near_eye);
}

static const pick_spec_t PICK_DEFAULT = {{-3.0F, 3.0F}, {-2.0F, 2.0F}, 0.0F, 0.0F};

static void
test_disabling_far_draws_the_batch_mesh_without_picking_a_rung(void) {
    enum { FAR_COPIES = 1, FAR_COPY = PICK_COPIES - FAR_COPIES };

    pick_rig_t* r = pick_rig(&PICK_DEFAULT);
    raster_cull_t* state = pick_attach_cull_view(r);
    const render_view_t view = render_view_fixture(&CAMERA, &r->raster, 0);
    render_view_t second;
    bool listed = false;
    static const bool options[] = {true, false};
    for (size_t i = 0; i < sizeof options / sizeof options[0]; i++) {
        const bool far = options[i];
        const uint32_t held = far ? 0U : r->rungs;
        r->settings.lod.far = far;
        (void)raster_draw(&r->raster, &view);
        TEST_ASSERT_EQUAL_INT(PICK_COPIES, raster_drawn_count(&r->raster));
        TEST_ASSERT_EQUAL_PTR(far ? &r->far.mesh : &r->near.mesh,
                              raster_drawn_copy(&r->raster, FAR_COPY)->instance.mesh);
        (void)raster_cull_second_view(state, &r->raster, NULL, &second, &listed);
        TEST_ASSERT_EQUAL_INT(far ? FAR_COPIES : 0, state->frame.copies_far);
        if (!far) {
            TEST_ASSERT_EQUAL_UINT32_MESSAGE(held, r->rungs, "with lod.far off no rung bit is written");
        }
    }
    pick_rig_free(r);
}

static void
test_each_copy_holds_its_own_rung_bit(void) {
    const pick_spec_t swapped = {{-3.0F, 3.0F}, {2.0F, -2.0F}, 0.0F, 0.0F};
    pick_rig_t* r = pick_rig(&PICK_DEFAULT);
    /* The farther copy flips and the nearer stays near, whichever it is. */
    TEST_ASSERT_EQUAL_UINT32(2U, pick_census(r, -10.0F, 0U));
    TEST_ASSERT_EQUAL_UINT32(2U, pick_bits(r));
    pick_rig_free(r);
    r = pick_rig(&swapped);
    TEST_ASSERT_EQUAL_UINT32(1U, pick_census(r, -10.0F, 0U));
    TEST_ASSERT_EQUAL_UINT32(1U, pick_bits(r));
    /* A copy held far by its own bit, the other held near by its own. */
    TEST_ASSERT_EQUAL_UINT32(1U, pick_census(r, -10.0F, 1U));
    TEST_ASSERT_EQUAL_UINT32(1U, pick_bits(r));
    pick_rig_free(r);
}

static void
test_with_picks_off_a_copy_keeps_the_side_its_rung_bit_holds(void) {
    pick_rig_t* r = pick_rig(&PICK_DEFAULT);
    const float enter = pick_threshold(r, 1, false);
    const float leave = pick_threshold(r, 1, true);
    TEST_ASSERT_TRUE(leave > enter);
    const float far_pose = enter - 3.0F;
    const float near_pose = leave + 3.0F;
    /* With picks on a far copy comes back to near, with them off it stays. */
    TEST_ASSERT_EQUAL_UINT32(0U, pick_census(r, near_pose, 2U));
    r->raster.picks_levels = false;
    TEST_ASSERT_EQUAL_UINT32(2U, pick_census(r, near_pose, 2U));
    TEST_ASSERT_EQUAL_UINT32(2U, pick_bits(r));
    /* And a near one stays near where picks would send it far. */
    TEST_ASSERT_EQUAL_UINT32(0U, pick_census(r, far_pose, 0U));
    TEST_ASSERT_EQUAL_UINT32(0U, pick_bits(r));
    r->raster.picks_levels = true;
    TEST_ASSERT_EQUAL_UINT32(2U, pick_census(r, far_pose, 0U));
    pick_rig_free(r);
}

static void
test_a_census_reports_a_level_change_only_when_a_rung_flips(void) {
    enum { LOOSE_PX = 1000 };

    pick_rig_t* r = pick_rig(&PICK_DEFAULT);
    const float tolerance = r->settings.lod.tolerance_px;
    const float pose = pick_threshold(r, 1, true) + 3.0F;
    pick_draw(r, pose, 0U);
    pick_draw(r, pose, pick_bits(r));
    TEST_ASSERT_FALSE(raster_census_changed(&r->raster));
    TEST_ASSERT_EQUAL_UINT32(0U, pick_census(r, pose, pick_bits(r)));
    TEST_ASSERT_FALSE(raster_census_changed(&r->raster));
    r->settings.lod.tolerance_px = LOOSE_PX;
    TEST_ASSERT_EQUAL_UINT32(PICK_ALL, pick_census(r, pose, pick_bits(r)));
    TEST_ASSERT_TRUE(raster_census_changed(&r->raster));
    pick_draw(r, pose, pick_bits(r));
    TEST_ASSERT_FALSE(raster_census_changed(&r->raster));
    r->settings.lod.tolerance_px = tolerance;
    TEST_ASSERT_EQUAL_UINT32(0U, pick_census(r, pose, pick_bits(r)));
    TEST_ASSERT_TRUE(raster_census_changed(&r->raster));
    pick_rig_free(r);
}

/* A finest cut draws every copy's geometry, and leaves the rungs for the next live frame. */
static void
test_a_finest_cut_draws_geometry_and_keeps_the_rungs(void) {
    pick_rig_t* r = pick_rig(&PICK_DEFAULT);
    const float far_pose = pick_threshold(r, 1, false) - 3.0F;
    TEST_ASSERT_EQUAL_UINT32(2U, pick_census(r, far_pose, 0U));
    r->raster.finest_levels = true;
    TEST_ASSERT_EQUAL_UINT32(0U, pick_census(r, far_pose, 2U));
    TEST_ASSERT_EQUAL_UINT32(2U, pick_bits(r));
    TEST_ASSERT_EQUAL_UINT32(0U, pick_census(r, far_pose, 0U));
    TEST_ASSERT_EQUAL_UINT32(0U, pick_bits(r));
    r->raster.finest_levels = false;
    TEST_ASSERT_EQUAL_UINT32(2U, pick_census(r, far_pose, 2U));
    pick_rig_free(r);
}

/* The batch drawn under a uniform scale is the same batch drawn at the
 * scaled distance: the copies' spheres and the impostor's error scale with it. */
static void
test_a_uniform_scale_moves_the_pick_distance_with_it(void) {
    enum { SCALE = 2 };

    const pick_spec_t scaled = {{-3.0F, 3.0F}, {-2.0F, 2.0F}, SCALE, 0.0F};
    pick_rig_t* plain = pick_rig(&PICK_DEFAULT);
    pick_rig_t* big = pick_rig(&scaled);
    for (int copy = 0; copy < PICK_COPIES; copy++) {
        TEST_ASSERT_FLOAT_WITHIN(0.05F, SCALE * pick_threshold(plain, copy, false), pick_threshold(big, copy, false));
        TEST_ASSERT_FLOAT_WITHIN(0.05F, SCALE * pick_threshold(plain, copy, true), pick_threshold(big, copy, true));
    }
    pick_rig_free(big);
    pick_rig_free(plain);
}

/* The impostor's own sphere keeps a copy from being culled while it
 * draws it; the pick still measures the copy's, which is what it stands for. */
static void
test_a_wider_impostor_widens_the_cull_but_not_the_pick(void) {
    enum { WIDE = 25 };

    const pick_spec_t wide = {{-3.0F, 3.0F}, {-2.0F, 2.0F}, 0.0F, WIDE};
    pick_rig_t* plain = pick_rig(&PICK_DEFAULT);
    pick_rig_t* big = pick_rig(&wide);
    for (int copy = 0; copy < PICK_COPIES; copy++) {
        for (int was = 0; was < 2; was++) {
            TEST_ASSERT_FLOAT_WITHIN(1e-3F, pick_threshold(plain, copy, was != 0), pick_threshold(big, copy, was != 0));
        }
    }
    pick_rig_free(big);
    pick_rig_free(plain);

    /* A copy beside the picture, past its own sphere: kept by the impostor's, only. */
    const pick_spec_t aside = {{-3.0F, 30.0F}, {-2.0F, 2.0F}, 0.0F, 0.0F};
    const pick_spec_t aside_wide = {{-3.0F, 30.0F}, {-2.0F, 2.0F}, 0.0F, WIDE};
    pick_rig_t* narrow = pick_rig(&aside);
    (void)pick_census(narrow, -10.0F, 0U);
    TEST_ASSERT_EQUAL_INT(1, raster_drawn_count(&narrow->raster));
    pick_rig_free(narrow);
    pick_rig_t* widened = pick_rig(&aside_wide);
    (void)pick_census(widened, -10.0F, 0U);
    TEST_ASSERT_EQUAL_INT(2, raster_drawn_count(&widened->raster));
    pick_rig_free(widened);
    /* An impostor smaller than its copy's sphere narrows nothing. */
    const pick_spec_t edge = {{-3.0F, 12.5F}, {-2.0F, 2.0F}, 0.0F, 0.1F};
    pick_rig_t* small = pick_rig(&edge);
    (void)pick_census(small, -10.0F, 0U);
    TEST_ASSERT_EQUAL_INT(2, raster_drawn_count(&small->raster));
    pick_rig_free(small);
}

/* A copy turns to the impostor at the tolerance less the hysteresis and back
 * at the tolerance plus it: with the same error, the nearest distances at
 * which it does are in the ratio of the two limits. */
static void
test_the_impostor_band_is_the_tolerance_less_and_plus_the_hysteresis(void) {
    pick_rig_t* r = pick_rig(&PICK_DEFAULT);
    const float turn = r3d_lod_limit_px(&r->settings.lod, false);
    const float hold = r3d_lod_limit_px(&r->settings.lod, true);
    TEST_ASSERT_TRUE(hold > turn);
    for (int copy = 0; copy < PICK_COPIES; copy++) {
        const vec3f_t at = r3d_batch_copy_position(&r->batch, copy);
        const float enter = pick_threshold(r, copy, false);
        const float leave = pick_threshold(r, copy, true);
        const float enter_nearest = sqrtf(at.x * at.x + (at.z - enter) * (at.z - enter)) - r->batch.copy_radius;
        const float leave_nearest = sqrtf(at.x * at.x + (at.z - leave) * (at.z - leave)) - r->batch.copy_radius;
        TEST_ASSERT_FLOAT_WITHIN(1e-3F * hold / turn, hold / turn, enter_nearest / leave_nearest);
    }
    pick_rig_free(r);
}

static void
test_a_far_chain_steps_once_and_holds_every_boundary(void) {
    pick_rig_t* r = pick_rig(&(const pick_spec_t){0});
    r->batch.far_count = R3D_BATCH_FARS_MAX;
    r3d_lit_mesh_t other_meshes[R3D_BATCH_FARS_MAX - 1];
    for (int k = 1; k < R3D_BATCH_FARS_MAX; k++) {
        r->levels[k] = r->levels[0];
        other_meshes[k - 1] = r->far.mesh;
        r->levels[k].mesh = &other_meshes[k - 1];
        r->levels[k].error = r->levels[k - 1].error * 2.0F;
    }
    raster_cull_t* state = pick_attach_cull_view(r);

    const render_view_t distant = pick_view(r, -100.0F), near = pick_view(r, -4.0F);
    const float focal = distant.lens.fx;
    render_view_t second;
    bool listed = false;
    for (int rung = 1; rung <= r->batch.far_count; rung++) {
        (void)raster_draw(&r->raster, &distant);
        TEST_ASSERT_EQUAL_INT(rung, raster_drawn_copy(&r->raster, 0)->rung);
        TEST_ASSERT_EQUAL_PTR(r->levels[rung - 1].mesh, raster_drawn_at(&r->raster, 0)->mesh);
        TEST_ASSERT_EQUAL_INT(rung, bits32_field_get(&r->rungs, 1, R3D_BATCH_RUNG_BITS));
        (void)raster_cull_second_view(state, &r->raster, NULL, &second, &listed);
        TEST_ASSERT_EQUAL_INT(PICK_COPIES, state->frame.copies_far);

        const float band = -r->batch.copy_radius - r->levels[rung - 1].error * focal / r->settings.lod.tolerance_px;
        const render_view_t between = pick_view(r, band);
        (void)raster_census(&r->raster, &between);
        TEST_ASSERT_EQUAL_INT(rung, raster_drawn_copy(&r->raster, 0)->rung);
        bits32_field_put(&r->rungs, 0, R3D_BATCH_RUNG_BITS, (uint32_t)(rung - 1));
        (void)raster_census(&r->raster, &between);
        TEST_ASSERT_EQUAL_INT(rung - 1, raster_drawn_copy(&r->raster, 0)->rung);
        bits32_field_put(&r->rungs, 0, R3D_BATCH_RUNG_BITS, (uint32_t)rung);
    }

    r->settings.lod.far = false;
    const uint32_t held = r->rungs;
    (void)raster_census(&r->raster, &near);
    TEST_ASSERT_EQUAL_PTR(&r->near.mesh, raster_drawn_at(&r->raster, 0)->mesh);
    TEST_ASSERT_EQUAL_UINT32(held, r->rungs);
    r->settings.lod.far = true;
    for (int rung = r->batch.far_count - 1; rung >= 0; rung--) {
        (void)raster_census(&r->raster, &near);
        TEST_ASSERT_EQUAL_INT(rung, raster_drawn_copy(&r->raster, 0)->rung);
    }
    pick_rig_free(r);
}

static void
test_view_mapping_matches_the_python_hemisphere_grid_and_strip(void) {
    enum { SIDE = 4 };

    /* Generated by view_index(hemi=True) and strip_row in r3d/cards/views.py. */
    static const struct {
        vec3f_t direction;
        int cell, row;
    } cases[] = {
        {{1.0F, 0.0F, 0.0F}, 15, 0},  {{-1.0F, 0.0F, 0.0F}, 0, 0},  {{0.0F, 0.0F, 1.0F}, 3, 0},
        {{0.0F, 0.0F, -1.0F}, 12, 0}, {{0.0F, 1.0F, 0.0F}, 10, 3},  {{1.0F, -3.0F, 1.0F}, 11, 0},
        {{2.0F, 1.0F, -1.0F}, 14, 1}, {{-1.0F, 2.0F, -3.0F}, 8, 1}, {{-3.0F, 4.0F, 1.0F}, 5, 2},
        {{1.0F, 3.0F, 2.0F}, 7, 2},   {{4.0F, 9.0F, -2.0F}, 10, 2}, {{0.5F, 4.0F, 0.5F}, 10, 3},
    };

    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        TEST_ASSERT_EQUAL_INT(cases[i].cell, r3d_batch_view_cluster(cases[i].direction, SIDE, false));
        TEST_ASSERT_EQUAL_INT(cases[i].row, r3d_batch_view_cluster(cases[i].direction, SIDE, true));
    }
}

static void
test_an_axial_copy_faces_the_eye_about_its_own_up(void) {
    pick_rig_t* r = pick_rig(&(const pick_spec_t){0});
    r->levels[0].kind = R3D_FAR_AXIAL;
    r->turns[0] = turn_about_z(0.5F);
    fixture_camera_t camera = CAMERA;
    camera.eye = (vec3f_t){3.0F, 4.0F, -30.0F};
    const render_view_t view = render_view_fixture(&camera, &r->raster, 0);
    (void)raster_census(&r->raster, &view);
    TEST_ASSERT_EQUAL_INT(1, raster_drawn_copy(&r->raster, 0)->rung);
    r3d_lens_t lens;
    r3d_lens_init(&lens, &view, 1);
    const mat4f_t world_from_lens = mat4f_invert_affine(lens.m);
    raster_drawn_place(&r->raster, 0, &lens);
    mat4f_pre_mul_affine(&world_from_lens, &lens.m);

    const mat4f_t original = r3d_batch_copy_model(&r->batch, 0);
    const vec3f_t up = mat4f_apply(&original, vec3f_unit_y());
    const vec3f_t eye = view.position;
    const vec3f_t horizontal = vec3f_sub(eye, vec3f_scale(up, vec3f_dot(eye, up)));
    const vec3f_t normal = mat4f_apply(&lens.m, vec3f_unit_z());
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, 1.0F, vec3f_dot(normal, vec3f_normalize(horizontal)));
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, 1.0F, vec3f_dot(up, mat4f_apply(&lens.m, vec3f_unit_y())));
    pick_rig_free(r);
}

static void
test_zero_error_views_draw_only_the_selected_cluster_on_the_first_frame(void) {
    enum { SIDE = 2, CLUSTERS = SIDE * SIDE, BACK_CELL = 2, VERTICES = 4, TRIANGLES = 2 };

    pick_rig_t* r = pick_rig(&(const pick_spec_t){0});

    struct {
        r3d_lit_cluster_t clusters[CLUSTERS];
        int16_t positions[CLUSTERS * VERTICES][3];
        uint8_t colours[CLUSTERS * VERTICES][3];
        uint16_t triangles[CLUSTERS * TRIANGLES][3];
    }* mesh_data = malloc(sizeof *mesh_data);

    TEST_ASSERT_NOT_NULL(mesh_data);
    r->extra_mesh_storage = mesh_data;
    for (int i = 0; i < CLUSTERS; i++) {
        r3d_lit_cluster_t* cluster = &mesh_data->clusters[i];
        *cluster = r->far.cluster;
        cluster->vertex_first = (uint16_t)(i * VERTICES);
        cluster->triangle_first = (uint16_t)(i * TRIANGLES);
        memcpy(mesh_data->positions + cluster->vertex_first, r->far.positions, sizeof r->far.positions);
        memcpy(mesh_data->colours + cluster->vertex_first, r->far.colors, sizeof r->far.colors);
        for (int t = 0; t < TRIANGLES; t++) {
            for (int v = 0; v < 3; v++) {
                mesh_data->triangles[cluster->triangle_first + t][v] = r->far.triangles[t][v] + cluster->vertex_first;
            }
        }
    }
    r->far.mesh.positions = mesh_data->positions;
    r->far.mesh.colors = mesh_data->colours;
    r->far.mesh.triangles = mesh_data->triangles;
    r->far.mesh.vertex_count = CLUSTERS * VERTICES;
    r->far.mesh.triangle_count = CLUSTERS * TRIANGLES;
    r->far.mesh.clusters = mesh_data->clusters;
    r->far.mesh.cluster_count = CLUSTERS;
    r->far.node.count = CLUSTERS;
    r->levels[0].kind = R3D_FAR_VIEWS;
    r->levels[0].views = SIDE;
    r->levels[0].error = 0.0F;
    r->settings.lod.far = false;
    raster_cull_t* state = pick_attach_cull_view(r);
    const render_view_t view = pick_view(r, -30.0F);
    (void)raster_draw(&r->raster, &view);
    const uint16_t* kept = raster_carve(&r->raster).culled;
    TEST_ASSERT_EQUAL_UINT16(1, kept[0]);
    TEST_ASSERT_EQUAL_UINT16(BACK_CELL, kept[1]);
    TEST_ASSERT_EQUAL_INT(BACK_CELL, raster_drawn_at(&r->raster, 0)->cluster);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, raster_drawn_copy(&r->raster, 0)->yaw);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), raster_color(&r->raster)[CENTER * SIZE + CENTER]);

    render_view_t second;
    bool listed = false;
    (void)raster_cull_second_view(state, &r->raster, NULL, &second, &listed);
    TEST_ASSERT_EQUAL_INT(PICK_COPIES, state->clusters);
    TEST_ASSERT_EQUAL_INT(PICK_COPIES, state->frame.counts.clusters_tested);
    TEST_ASSERT_EQUAL_INT(PICK_COPIES, state->frame.counts.clusters_kept);

    mesh_data->clusters[BACK_CELL].bounds = (box3s_t){{100, 100, 0}, {102, 102, 0}};
    (void)raster_census(&r->raster, &view);
    TEST_ASSERT_EQUAL_UINT16(0, kept[0]);
    pick_rig_free(r);
}

static void
test_a_copy_in_a_later_set_reads_that_set_s_front_and_back_colours(void) {
    /* Two sets of a mesh with two vertices and one back colour: each set its
     * front colours, then its back ones, colour_stride elements apart. */
    enum { VERTICES = 2, BACKS = 1, STRIDE = VERTICES + BACKS, SETS = 2 };

    static const uint8_t colours[SETS * STRIDE][3] = {{1, 0, 0}, {2, 0, 0}, {3, 0, 0}, {4, 0, 0}, {5, 0, 0}, {6, 0, 0}};
    static const uint16_t faces[SETS * STRIDE] = {10, 20, 30, 40, 50, 60};
    static const r3d_copy_place_t places[] = {{{0, 0, 0}, 0}, {{0, 0, 0}, 1}};
    const r3d_batch_t batch = {.places = places, .colour_stride = STRIDE, .copy_count = SETS};
    const r3d_lit_mesh_t mesh = {.colors = colours,
                                 .back_colors = colours + VERTICES,
                                 .face_colors = faces,
                                 .back_face_colors = faces + VERTICES,
                                 .back_count = BACKS};
    r3d_lit_mesh_t copy;
    r3d_batch_copy_mesh(&batch, &mesh, 1, &copy);
    TEST_ASSERT_EQUAL_UINT8(4, copy.colors[0][0]);
    TEST_ASSERT_EQUAL_UINT8(6, copy.back_colors[0][0]);
    TEST_ASSERT_EQUAL_UINT16(40, copy.face_colors[0]);
    TEST_ASSERT_EQUAL_UINT16(60, copy.back_face_colors[0]);
    r3d_batch_copy_mesh(&batch, &mesh, 0, &copy);
    TEST_ASSERT_EQUAL_UINT8(3, copy.back_colors[0][0]);
}

static void
test_a_chunk_off_screen_draws_none_of_its_copies(void) {
    batch_rig_t* rig = batch_rig();
    /* One chunk far to the side, a full one, then one copy in view. */
    const r3d_copy_chunk_t chunks[] = {{{1000.0F, 0.0F, 0.0F}, CHUNK_REACH}, {{0.0F, 0.0F, 0.0F}, CHUNK_REACH}};
    for (int i = 0; i <= R3D_BATCH_CHUNK_COPIES; i++) {
        rig->places[i] = place_at(0.0F, 0);
        rig->turns[i] = turn_about_z(0.0F);
    }
    const r3d_batch_t batch = batch_of(&rig->q, chunks, rig->places, rig->turns, R3D_BATCH_CHUNK_COPIES + 1);
    const r3d_batch_draw_t batched = {
        {&rig->q.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS}, &batch, 0, 0, 0.0F};
    const drawn_t got = draw_with(NULL, 0, &batched, 1);
    TEST_ASSERT_EQUAL_INT(1, got.drawn_count);
    const r3d_instance_t alone = {&rig->q.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS};
    const drawn_t want = draw(&alone, 1);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want.color, got.color, SIZE * SIZE);
    free(want.scratch);
    free(got.scratch);

    /* Every copy away: nothing drawn, and the picture still clears. */
    const r3d_batch_t away = batch_of(&rig->q, chunks, rig->places, rig->turns, R3D_BATCH_CHUNK_COPIES);
    const r3d_batch_draw_t gone = {
        {&rig->q.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS}, &away, 0, 0, 0.0F};
    const drawn_t none = draw_with(NULL, 0, &gone, 1);
    TEST_ASSERT_EQUAL_INT(0, none.drawn_count);
    for (int p = 0; p < SIZE * SIZE; p++) {
        TEST_ASSERT_EQUAL_HEX16(CLEAR, none.color[p]);
    }
    free(none.scratch);
    free(rig);
}

static void
test_a_copy_off_screen_in_a_kept_chunk_is_skipped(void) {
    quad_t q;
    make_quad(&q, 255, 0, 0, 0);

    /* A chunk reaching from the picture to far beside it: the chunk is kept, its far copy is not. */
    enum { WIDE = 400 };

    const r3d_copy_chunk_t chunk = {{0.0F, 0.0F, 0.0F}, WIDE};
    const float unit = (float)R3D_COPY_STEPS / WIDE;
    const r3d_copy_place_t places[] = {{{0, 0, 0}, 0}, {{(int16_t)lroundf(WIDE * unit), 0, 0}, 0}};
    const r3d_copy_turn_t turns[] = {turn_about_z(0.0F), turn_about_z(0.0F)};
    const r3d_batch_t batch = batch_of(&q, &chunk, places, turns, 2);
    const r3d_batch_draw_t batched = {
        {&q.mesh, NULL, NULL, NULL, false, R3D_INSTANCE_ALL_CLUSTERS}, &batch, 0, 0, 0.0F};
    const drawn_t got = draw_with(NULL, 0, &batched, 1);
    TEST_ASSERT_EQUAL_INT(1, got.drawn_count);
    free(got.scratch);
}

void
suite_r3d_instance(void) {
    RUN_TEST(test_a_mesh_with_no_model_draws_where_it_is);
    RUN_TEST(test_two_instances_appear_at_their_own_models);
    RUN_TEST(test_position_ticks_keep_a_placed_instance_in_model_units);
    RUN_TEST(test_every_lens_operation_keeps_the_affine_bottom_row);
    RUN_TEST(test_a_scale_widens_an_instance_about_its_position);
    RUN_TEST(test_a_rotation_turns_an_instance_about_its_position);
    RUN_TEST(test_a_nearer_instance_covers_a_farther_one_whichever_is_drawn_first);
    RUN_TEST(test_world_boxes_keep_every_copy_s_pixels_depth_and_clusters);
    RUN_TEST(test_an_instance_whose_world_box_is_off_screen_is_skipped);
    RUN_TEST(test_a_world_box_wholly_outside_one_plane_skips_its_instance);
    RUN_TEST(test_a_world_box_straddling_a_plane_keeps_the_instance_and_its_pixels);
    RUN_TEST(test_with_culling_off_an_off_screen_world_box_does_not_skip);
    RUN_TEST(test_a_world_box_with_no_model_is_the_root_box_in_model_units);
    RUN_TEST(test_a_world_box_through_a_model_holds_every_transformed_corner);
    RUN_TEST(test_a_mesh_s_bounding_sphere_is_centred_on_its_box_and_reaches_its_furthest_vertex);
    RUN_TEST(test_a_world_box_holds_a_curve_box_outside_the_root_box);
    RUN_TEST(test_a_world_box_through_a_model_holds_a_curve_box_outside_the_root_box);
    RUN_TEST(test_a_bounding_sphere_holds_a_curve_box_outside_the_root_box);
    RUN_TEST(test_a_batch_draws_each_copy_as_the_instance_its_rows_place);
    RUN_TEST(test_copy_impostor_switch_holds_both_ways_and_draws_set_zero);
    RUN_TEST(test_disabling_far_draws_the_batch_mesh_without_picking_a_rung);
    RUN_TEST(test_each_copy_holds_its_own_rung_bit);
    RUN_TEST(test_with_picks_off_a_copy_keeps_the_side_its_rung_bit_holds);
    RUN_TEST(test_a_census_reports_a_level_change_only_when_a_rung_flips);
    RUN_TEST(test_a_finest_cut_draws_geometry_and_keeps_the_rungs);
    RUN_TEST(test_a_uniform_scale_moves_the_pick_distance_with_it);
    RUN_TEST(test_a_wider_impostor_widens_the_cull_but_not_the_pick);
    RUN_TEST(test_the_impostor_band_is_the_tolerance_less_and_plus_the_hysteresis);
    RUN_TEST(test_a_backdrop_batch_draws_each_copy_as_a_backdrop);
    RUN_TEST(test_a_far_chain_steps_once_and_holds_every_boundary);
    RUN_TEST(test_view_mapping_matches_the_python_hemisphere_grid_and_strip);
    RUN_TEST(test_an_axial_copy_faces_the_eye_about_its_own_up);
    RUN_TEST(test_zero_error_views_draw_only_the_selected_cluster_on_the_first_frame);
    RUN_TEST(test_a_copy_in_a_later_set_reads_that_set_s_front_and_back_colours);
    RUN_TEST(test_a_chunk_off_screen_draws_none_of_its_copies);
    RUN_TEST(test_a_copy_off_screen_in_a_kept_chunk_is_skipped);
}

SUITE_REGISTER(suite_r3d_instance);
