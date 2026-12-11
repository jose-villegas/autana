/*
 * Portable suite: the curves of a lit mesh drawn through raster_draw(), as a frame draws them: a wall behind a thin
 * line and a card before it show what batches, depth, models, the depth fit and the upscale do to a curve.
 */

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifndef DEVICE_BUILD
#include "clock_fake.h"
#endif
#include "core/job.h"
#include "core/memory.h"
#include "image/pixel/rgb565.h"
#include "r3d_quad_mesh.h"
#include "render/curve/r3d_curve_draw.h"
#include "render/curve/r3d_curve_lod.h"
#include "render/lod/r3d_lod.h"
#include "render/path/r3d_path.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_span.h"
#include "render/raster.h"
#include "render/raster_internal.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "unity.h"

#define SIZE           64
#define PIXELS         (SIZE * SIZE)

#define CLEAR          RGB565BE(0x102030)
#define WALL           RGB565BE(0x008000)
#define CARD           RGB565BE(0x0000FF)
#define RED            RGB565BE(0xFF0000)
#define FADED          RGB565BE(0xFFFF00)

#define NEAR_Z         1.0F
#define HALF_FOV_TAN   0.5F
#define CAMERA_BACK    300 /* the eye stands this far in front of the wall's plane, z = 0 */

#define WALL_HALF      400
#define CARD_HALF      80
#define CARD_Z         (-100)
#define LINE_Z         (-50)
#define LINE_HALF      60
#define THICK          10 /* a ribbon this wide at the line's depth is several pixels: drawn opaque */
#define THIN           1  /* and this one is under a pixel: faded */
#define WALL_AWAY      (10 * WALL_HALF)
#define STUB_SIDE      2000 /* a mesh's own quad this far off to the side is outside every view here */
#define STUB_HALF      8

#define NEAR_LINE_Z    (-250) /* 50 from the eye, nearer than the wall or the card */
#define NEAR_LINE_HALF 20
#define NEAR_THICK     5
#define BEHIND_Z       200 /* behind the wall */
#define NEAR_FADED_Z   (-150)

/* The eye's distance to a plane at z. */
#define EYE_TO(z)      (CAMERA_BACK + (z))

static const fixture_camera_t CAMERA = {{0.0F, 0.0F, -(float)CAMERA_BACK}, {0.0F, 0.0F, 1.0F}, HALF_FOV_TAN, NEAR_Z};

typedef struct {
    int16_t corners[4][3];
    uint16_t faces[2];
    r3d_quad_t quad;
    r3d_curve_t* curves; /* an LCRV entry's rows and, right after them, its knots; or NULL */
} part_t;

/* A two-knot curve: a line from (x0, y0) to (x1, y1) in the plane z. */
typedef struct {
    int16_t x0, y0, x1, y1, z;
    uint16_t radius, color;
} line_t;

#define PARTS 5

typedef struct {
    part_t wall, card;
    part_t curve[PARTS];
    mat4f_t model[2];
    r3d_instance_t instance[3];
    raster_t raster;
    render_view_t view;
    uint16_t* destination;
} scene_t;

static scene_t* scene;
static void* test_block; /* one test's own buffers */

static void
release(void) {
    free(test_block);
    test_block = NULL;
    if (scene != NULL) {
        for (int i = 0; i < PARTS; i++) {
            free(scene->curve[i].curves);
        }
        memory_free(scene->raster.scratch);
        free(scene->destination);
        free(scene);
        scene = NULL;
    }
}

/* A square of half side `half` centred on (cx, 0) in the plane z, one colour. */
static void
part_square(part_t* p, int16_t cx, int16_t half, int16_t z, uint16_t color) {
    const int16_t xs[4] = {(int16_t)(cx - half), (int16_t)(cx + half), (int16_t)(cx + half), (int16_t)(cx - half)};
    const int16_t ys[4] = {(int16_t)-half, (int16_t)-half, half, half};
    for (int i = 0; i < 4; i++) {
        p->corners[i][0] = xs[i];
        p->corners[i][1] = ys[i];
        p->corners[i][2] = z;
    }
    p->faces[0] = p->faces[1] = color;
    r3d_quad_init(&p->quad, p->corners);
    p->quad.mesh.colors = NULL;
    p->quad.mesh.face_colors = p->faces;
}

static int16_t
least(int16_t a, int16_t b) {
    return a < b ? a : b;
}

static int16_t
most(int16_t a, int16_t b) {
    return a > b ? a : b;
}

/* Gives the part its `count` lines as curves, each box just holding its tube. */
static void
part_lines(part_t* p, const line_t* lines, int count) {
    free(p->curves);
    r3d_curve_t* block = malloc((size_t)count * (sizeof(r3d_curve_t) + (2 * sizeof(r3d_curve_knot_t))));
    TEST_ASSERT_NOT_NULL(block);
    r3d_curve_knot_t* knots = (r3d_curve_knot_t*)(void*)(block + count);
    for (int i = 0; i < count; i++) {
        const line_t* l = &lines[i];
        knots[2 * i] = (r3d_curve_knot_t){l->x0, l->y0, l->z, l->radius, l->color};
        knots[(2 * i) + 1] = (r3d_curve_knot_t){l->x1, l->y1, l->z, l->radius, l->color};
        const int16_t r = (int16_t)l->radius;
        block[i] =
            (r3d_curve_t){(uint16_t)(2 * i),
                          2,
                          {(int16_t)(least(l->x0, l->x1) - r), (int16_t)(least(l->y0, l->y1) - r), (int16_t)(l->z - r)},
                          {(int16_t)(most(l->x0, l->x1) + r), (int16_t)(most(l->y0, l->y1) + r), (int16_t)(l->z + r)}};
    }
    p->curves = block;
    p->quad.mesh.curves = block;
    p->quad.mesh.curve_count = (uint16_t)count;
}

/* A wall behind everything, a card in front of the lines, and PARTS meshes that carry curves on a quad of their
 * own out of every view: it draws nothing, so what shows is the curves. */
static scene_t*
scene_open(void) {
    scene = calloc(1, sizeof(*scene));
    TEST_ASSERT_NOT_NULL(scene);
    suite_set_test_cleanup(release);
    part_square(&scene->wall, 0, WALL_HALF, 0, WALL);
    part_square(&scene->card, 0, CARD_HALF, CARD_Z, CARD);
    for (int i = 0; i < PARTS; i++) {
        part_square(&scene->curve[i], STUB_SIDE, STUB_HALF, 0, WALL);
    }
    for (int i = 0; i < 2; i++) {
        scene->model[i] = mat4f_identity();
    }
    return scene;
}

static void
place(scene_t* s, int slot, const part_t* part, const mat4f_t* model) {
    s->instance[slot] = (r3d_instance_t){&part->quad.mesh, model, NULL, NULL, false};
}

/* The raster over the first `count` instances, `width` by `height`; a destination size upscales into it. */
static void
scene_raster_shaped(scene_t* s, int count, int width, int height, int destination_width, int destination_height) {
    memory_free(s->raster.scratch);
    s->raster = (raster_t){.instances = s->instance,
                           .instance_count = count,
                           .width = width,
                           .height = height,
                           .clear = CLEAR,
                           .upscaled = destination_width > 0,
                           .destination_width = destination_width,
                           .destination_height = destination_height};
    s->raster.scratch = memory_alloc(raster_scratch_bytes(&s->raster), MEMORY_APP);
    TEST_ASSERT_NOT_NULL(s->raster.scratch);
    const raster_buffers_t buffers = raster_carve(&s->raster);
    raster_census_place(&s->raster, &buffers);
}

/* The raster over the first `count` instances; `upscaled` for a same-size upscale into `destination`. */
static void
scene_raster(scene_t* s, int count, bool upscaled) {
    scene_raster_shaped(s, count, SIZE, SIZE, upscaled ? SIZE : 0, upscaled ? SIZE : 0);
}

static void
draw_with_curves(scene_t* s, bool curves) {
    s->view = render_view_fixture(&CAMERA, &s->raster, 0);
    const render_settings_t* original = s->raster.settings;
    render_settings_t settings = raster_settings(&s->raster);
    settings.curves = curves;
    s->raster.settings = &settings;
    (void)raster_draw(&s->raster, &s->view);
    s->raster.settings = original;
}

static void
draw(scene_t* s) {
    draw_with_curves(s, true);
}

static int
count_of_in(const gfx_color_t* picture, int pixels, gfx_color_t color) {
    int count = 0;
    for (int i = 0; i < pixels; i++) {
        count += picture[i] == color;
    }
    return count;
}

static int
count_of(const gfx_color_t* picture, gfx_color_t color) {
    return count_of_in(picture, PIXELS, color);
}

/* Every pixel is one of `allowed`'s two colours. */
static void
expect_only(const gfx_color_t* picture, gfx_color_t a, gfx_color_t b) {
    for (int i = 0; i < PIXELS; i++) {
        TEST_ASSERT_TRUE_MESSAGE(picture[i] == a || picture[i] == b, "a pixel of neither colour");
    }
}

/* The scene's picture holds only `a` and `b`, and shows `b`. */
static void
expect_shows(const scene_t* s, gfx_color_t a, gfx_color_t b) {
    expect_only(raster_color(&s->raster), a, b);
    TEST_ASSERT_GREATER_THAN_INT(0, count_of(raster_color(&s->raster), b));
}

/* A scene with the wall as instance 0 and one straight line, `width` wide in `color`, as instance 1. */
static scene_t*
line_over_wall(int width, gfx_color_t color) {
    scene_t* s = scene_open();
    const line_t line = {-LINE_HALF, 0, LINE_HALF, 0, LINE_Z, width, color};
    part_lines(&s->curve[0], &line, 1);
    place(s, 0, &s->wall, NULL);
    place(s, 1, &s->curve[0], NULL);
    return s;
}

/* The share of a ribbon's colour that mixes in over what is behind it: its true width over the least one drawn. */
static uint8_t
faded_share(const scene_t* s, int radius, int distance) {
    r3d_lens_t lens;
    raster_lens(&s->raster, &s->view, 1, &lens);
    const float coverage = 2.0F * (float)radius * lens.focal_x / (float)distance / R3D_CURVE_MIN_WIDTH_PX;
    TEST_ASSERT_TRUE(coverage > 0.0F && coverage < 1.0F);
    return (uint8_t)lroundf(coverage * R3D_SPAN_COVERAGE_FULL);
}

static void
test_a_faded_curve_mixes_once_over_a_wall_however_many_batches_draw(void) {
    scene_t* s = line_over_wall(THIN, FADED);
    place(s, 2, &s->curve[1], NULL);
    scene_raster(s, 3, false);
    TEST_ASSERT_TRUE_MESSAGE(raster_batch_end(&s->raster, 0) < 3, "the instances draw in one batch");
    draw(s);
    const gfx_color_t mixed = rgb565be_mix(WALL, FADED, faded_share(s, THIN, EYE_TO(LINE_Z)));
    TEST_ASSERT_TRUE(mixed != WALL && mixed != FADED);
    expect_shows(s, WALL, mixed);
}

static void
test_a_curve_behind_a_nearer_cluster_is_hidden(void) {
    scene_t* s = line_over_wall(THICK, RED);
    place(s, 2, &s->card, NULL);
    scene_raster(s, 3, false);
    draw(s);
    expect_shows(s, WALL, CARD);
}

static void
test_a_curve_in_front_of_a_farther_cluster_shows(void) {
    scene_t* s = line_over_wall(THICK, RED);
    scene_raster(s, 2, false);
    draw(s);
    expect_shows(s, WALL, RED);
}

typedef struct {
    int left, right, top, bottom;
} extent_t;

/* The columns and rows `color` fills, or an inverted extent when it fills none. */
static extent_t
extent_of(const gfx_color_t* picture, gfx_color_t color) {
    extent_t e = {SIZE, -1, SIZE, -1};
    for (int i = 0; i < PIXELS; i++) {
        if (picture[i] == color) {
            e.left = i % SIZE < e.left ? i % SIZE : e.left;
            e.right = i % SIZE > e.right ? i % SIZE : e.right;
            e.top = i / SIZE < e.top ? i / SIZE : e.top;
            e.bottom = i / SIZE > e.bottom ? i / SIZE : e.bottom;
        }
    }
    return e;
}

static void
expect_extents_within(int tolerance, extent_t want, extent_t got) {
    TEST_ASSERT_INT_WITHIN(tolerance, want.left, got.left);
    TEST_ASSERT_INT_WITHIN(tolerance, want.right, got.right);
    TEST_ASSERT_INT_WITHIN(tolerance, want.top, got.top);
    TEST_ASSERT_INT_WITHIN(tolerance, want.bottom, got.bottom);
}

/* A model that doubles and moves an instance puts its curves where the same curves, written already doubled and
 * moved, stand without one, and as wide. */
static void
test_a_model_places_and_sizes_an_instance_s_curves_like_its_transformed_geometry(void) {
    enum { SCALE = 2, MOVE_X = 30, MOVE_Y = -20, RADIUS = 5, HALF = 30, TILT = 10 };

    scene_t* s = scene_open();
    const line_t own = {-HALF, -TILT, HALF, TILT, LINE_Z / SCALE, RADIUS, RED};
    const line_t baked = {(int16_t)((SCALE * own.x0) + MOVE_X),
                          (int16_t)((SCALE * own.y0) + MOVE_Y),
                          (int16_t)((SCALE * own.x1) + MOVE_X),
                          (int16_t)((SCALE * own.y1) + MOVE_Y),
                          (int16_t)(SCALE * own.z),
                          (uint16_t)(SCALE * own.radius),
                          RED};
    part_lines(&s->curve[0], &own, 1);
    part_lines(&s->curve[1], &baked, 1);
    mat4f_t* model = &s->model[0];
    model->m[0][0] = model->m[1][1] = model->m[2][2] = SCALE;
    model->m[0][3] = MOVE_X;
    model->m[1][3] = MOVE_Y;
    place(s, 0, &s->wall, NULL);
    place(s, 1, &s->curve[1], NULL);
    scene_raster(s, 2, false);
    draw(s);
    const extent_t want = extent_of(raster_color(&s->raster), RED);
    TEST_ASSERT_GREATER_THAN_INT(0, want.right - want.left);

    place(s, 1, &s->curve[0], model);
    draw(s);
    expect_extents_within(1, want, extent_of(raster_color(&s->raster), RED));

    place(s, 1, &s->curve[0], NULL);
    draw(s);
    const extent_t unplaced = extent_of(raster_color(&s->raster), RED);
    TEST_ASSERT_GREATER_THAN_INT(1, abs(unplaced.right - want.right));
}

/* The raster draws a picture's rows in two slices, one per core; a draw of the curves alone over the whole
 * picture is the picture they make together, the lens from the view the way the raster composes it. */
static void
test_the_two_slice_draw_equals_a_whole_picture_draw(void) {
    scene_t* s = scene_open();
    const line_t lines[] = {{-LINE_HALF, -LINE_HALF, LINE_HALF, LINE_HALF, LINE_Z, THICK, RED},
                            {-LINE_HALF, LINE_HALF, LINE_HALF, -LINE_HALF, LINE_Z, THIN, FADED},
                            {0, -LINE_HALF, 0, LINE_HALF, LINE_Z, THIN, CARD}};
    part_lines(&s->curve[0], lines, 3);
    place(s, 0, &s->curve[0], NULL);
    scene_raster(s, 1, false);
    draw(s);

    gfx_color_t* color = malloc(PIXELS * sizeof(*color));
    uint16_t* depth = malloc(PIXELS * sizeof(*depth));
    TEST_ASSERT_NOT_NULL(color);
    TEST_ASSERT_NOT_NULL(depth);
    for (int i = 0; i < PIXELS; i++) {
        color[i] = CLEAR;
        depth[i] = R3D_DEPTH_EMPTY;
    }
    r3d_span_target_t target = r3d_span_target(color, depth, SIZE, 0, SIZE);
    target.clear = CLEAR;
    r3d_lens_t lens;
    raster_lens(&s->raster, &s->view, s->curve[0].quad.mesh.position_scale, &lens);
    r3d_lens_set_depth_near(&lens, raster_depth_near(&s->raster));
    const r3d_curve_set_t set = r3d_lit_mesh_curves(&s->curve[0].quad.mesh);
    r3d_curve_segment_t segments[sizeof(lines) / sizeof(lines[0])];
    raster_curve_storage_t storage = {0};
    r3d_curve_clip_t clip = {.next = &storage.clipped[0]};
    const r3d_curve_prepare_t setup = {.lens = &lens, .radius_scale = r3d_curve_radius_scale(&lens), .clip = &clip};
    for (int i = 0; i < set.curve_count; i++) {
        TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare(set, i, &setup, &segments[i], 1));
        r3d_curve_draw_segment(&segments[i], &target);
    }
    raster_curve_storage_free(&storage);

    TEST_ASSERT_GREATER_THAN_INT(0, count_of(color, RED));
    TEST_ASSERT_GREATER_THAN_INT(0, count_of(color, rgb565be_mix(CLEAR, CARD, faded_share(s, THIN, EYE_TO(LINE_Z)))));
    TEST_ASSERT_EQUAL_HEX16_ARRAY(color, raster_color(&s->raster), PIXELS);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(depth, raster_depth(&s->raster), PIXELS);
    free(color);
    free(depth);
}

/* With an upscale the raster leaves the colour of a picture as the last frame had it and the upscale supplies the
 * clear colour where depth is empty. A faded ribbon over nothing mixes with the clear colour, not that old pixel,
 * and takes its depth so the upscale shows it. */
static void
test_a_faded_curve_over_empty_depth_shows_through_the_upscale_and_keeps_no_old_pixel(void) {
    scene_t* s = scene_open();
    const line_t line = {-LINE_HALF, 0, LINE_HALF, 0, LINE_Z, THIN, FADED};
    part_lines(&s->curve[0], &line, 1);
    place(s, 0, &s->wall, &s->model[0]);
    place(s, 1, &s->curve[0], NULL);
    scene_raster(s, 2, true);
    s->destination = malloc(PIXELS * sizeof(*s->destination));
    TEST_ASSERT_NOT_NULL(s->destination);

    draw(s);
    s->model[0].m[0][3] = WALL_AWAY; /* the wall leaves the view: this frame holds the curve and nothing else */
    draw(s);
    TEST_ASSERT_EQUAL_HEX16_MESSAGE(WALL, raster_color(&s->raster)[0], "the last frame's pixels are not left in place");
    raster_upscale(&s->raster, s->destination, SIZE, SIZE);

    const gfx_color_t mixed = rgb565be_mix(CLEAR, FADED, faded_share(s, THIN, EYE_TO(LINE_Z)));
    TEST_ASSERT_TRUE(mixed != CLEAR && mixed != WALL);
    int shown = 0;
    for (int i = 0; i < PIXELS; i++) {
        TEST_ASSERT_TRUE_MESSAGE(s->destination[i] == CLEAR || s->destination[i] == mixed, "a pixel of neither colour");
        shown += s->destination[i] == mixed;
    }
    TEST_ASSERT_GREATER_THAN_INT(0, shown);
}

/* A thin, near ribbon mixes over a thick, far one that is declared after it as over one declared before it. */
static const line_t FAR_OPAQUE = {-LINE_HALF, 0, LINE_HALF, 0, 0, THICK, RED};
static const line_t NEAR_FADED = {-LINE_HALF / 2, 0, LINE_HALF / 2, 0, NEAR_FADED_Z, THIN, FADED};

static void
expect_ribbon_over_ribbon(const scene_t* s, const gfx_color_t* picture) {
    TEST_ASSERT_GREATER_THAN_INT(
        0, count_of(picture, rgb565be_mix(RED, FADED, faded_share(s, THIN, EYE_TO(NEAR_FADED_Z)))));
}

/* Draws the scene, checks the near faded ribbon mixes over the far opaque one, and keeps a copy of the picture. */
static gfx_color_t*
ribbon_over_ribbon(scene_t* s) {
    draw(s);
    gfx_color_t* before = malloc(PIXELS * sizeof(*before));
    TEST_ASSERT_NOT_NULL(before);
    memcpy(before, raster_color(&s->raster), PIXELS * sizeof(*before));
    expect_ribbon_over_ribbon(s, before);
    return before;
}

/* Draws the scene again and checks it gives `before`, which it frees. */
static void
expect_drawn_again(scene_t* s, gfx_color_t* before) {
    draw(s);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(before, raster_color(&s->raster), PIXELS);
    free(before);
}

static void
test_opaque_and_faded_curves_of_one_mesh_draw_the_same_in_either_declaration_order(void) {
    scene_t* s = scene_open();
    const line_t opaque_first[] = {FAR_OPAQUE, NEAR_FADED};
    const line_t faded_first[] = {NEAR_FADED, FAR_OPAQUE};
    part_lines(&s->curve[0], opaque_first, 2);
    part_lines(&s->curve[1], faded_first, 2);
    place(s, 0, &s->curve[0], NULL);
    scene_raster(s, 1, false);
    gfx_color_t* before = ribbon_over_ribbon(s);

    place(s, 0, &s->curve[1], NULL);
    expect_drawn_again(s, before);
}

static void
test_opaque_and_faded_curves_of_two_instances_draw_the_same_in_either_order(void) {
    scene_t* s = scene_open();
    part_lines(&s->curve[0], &FAR_OPAQUE, 1);
    part_lines(&s->curve[1], &NEAR_FADED, 1);
    place(s, 0, &s->curve[0], NULL);
    place(s, 1, &s->curve[1], NULL);
    scene_raster(s, 2, false);
    gfx_color_t* before = ribbon_over_ribbon(s);

    place(s, 0, &s->curve[1], NULL);
    place(s, 1, &s->curve[0], NULL);
    expect_drawn_again(s, before);
}

/* The depth scale the picture was drawn with after a wall alone. */
static float
wall_alone_depth_near(scene_t* s) {
    place(s, 0, &s->wall, NULL);
    scene_raster(s, 1, false);
    draw(s);
    return raster_depth_near(&s->raster);
}

static void
test_a_curve_behind_the_wall_leaves_the_depth_fit_where_the_clusters_put_it(void) {
    scene_t* s = scene_open();
    const float alone = wall_alone_depth_near(s);
    TEST_ASSERT_TRUE(alone > NEAR_Z);
    const line_t line = {-LINE_HALF, 0, LINE_HALF, 0, BEHIND_Z, THICK, RED};
    part_lines(&s->curve[0], &line, 1);
    place(s, 1, &s->curve[0], NULL);
    scene_raster(s, 2, false);
    draw(s);
    TEST_ASSERT_EQUAL_FLOAT(alone, raster_depth_near(&s->raster));
}

static void
test_a_curve_nearer_than_every_cluster_lowers_the_depth_fit(void) {
    scene_t* s = scene_open();
    const float alone = wall_alone_depth_near(s);
    const line_t line = {-NEAR_LINE_HALF, 0, NEAR_LINE_HALF, 0, NEAR_LINE_Z, NEAR_THICK, RED};
    part_lines(&s->curve[0], &line, 1);
    place(s, 1, &s->curve[0], NULL);
    scene_raster(s, 2, false);
    draw(s);
    const float fitted = raster_depth_near(&s->raster);
    TEST_ASSERT_TRUE(fitted < alone);
    TEST_ASSERT_TRUE(fitted >= NEAR_Z);
    /* Drawn at the fitted scale it is in front of the wall, whole, and short of the depth ceiling. */
    TEST_ASSERT_GREATER_THAN_INT(0, count_of(raster_color(&s->raster), RED));
    expect_only(raster_color(&s->raster), WALL, RED);
    for (int i = 0; i < PIXELS; i++) {
        TEST_ASSERT_TRUE(raster_depth(&s->raster)[i] <= R3D_DEPTH_NEAREST);
    }
}

#define ACROSS_EYE_DIST 64 /* a power of two: the depth scale steps by them */
#define ACROSS_Z        (ACROSS_EYE_DIST - CAMERA_BACK)

/* The half width of the view at the plane z: the eye's distance to it times the lens's tangent. */
#define VIEW_HALF_AT(z) ((int)(EYE_TO(z) * HALF_FOV_TAN))

/* The depth scale of a wall and, over it, the near line's ribbon centred on x = cx in the plane z. */
static float
depth_fit_with_near_line_at(scene_t* s, int cx, int z) {
    const line_t line = {
        (int16_t)(cx - NEAR_LINE_HALF), 0, (int16_t)(cx + NEAR_LINE_HALF), 0, (int16_t)z, NEAR_THICK, RED};
    part_lines(&s->curve[0], &line, 1);
    place(s, 0, &s->wall, NULL);
    place(s, 1, &s->curve[0], NULL);
    scene_raster(s, 2, false);
    draw(s);
    return raster_depth_near(&s->raster);
}

static void
test_a_curve_box_outside_the_view_leaves_the_depth_fit_to_the_clusters(void) {
    scene_t* s = scene_open();
    const float alone = wall_alone_depth_near(s);
    /* The whole box, near face and far face alike, is past the side plane. */
    const int aside = (2 * VIEW_HALF_AT(NEAR_LINE_Z)) + NEAR_LINE_HALF + NEAR_THICK;
    TEST_ASSERT_EQUAL_FLOAT(alone, depth_fit_with_near_line_at(s, aside, NEAR_LINE_Z));
    TEST_ASSERT_TRUE(depth_fit_with_near_line_at(s, 0, NEAR_LINE_Z) < alone);
}

static void
test_a_curve_box_across_a_side_plane_lowers_the_fit_only_as_far_as_its_visible_part(void) {
    scene_t* s = scene_open();
    const float alone = wall_alone_depth_near(s);
    const float whole = depth_fit_with_near_line_at(s, 0, ACROSS_Z);
    /* The box's side face lies one past the side plane's reach at the line's own depth: its near edge is outside the
     * view, so the nearest part in view is where the plane meets the box's far face, past the next scale step. */
    const int across = VIEW_HALF_AT(ACROSS_Z) + 1 + NEAR_LINE_HALF + NEAR_THICK;
    const float cut = depth_fit_with_near_line_at(s, across, ACROSS_Z);
    TEST_ASSERT_TRUE(cut < alone);
    TEST_ASSERT_TRUE_MESSAGE(cut > whole, "what is outside the view does not count");
}

static void
test_with_the_depth_fit_off_a_nearer_curve_leaves_the_unfitted_scale(void) {
    scene_t* s = scene_open();
    const float fitted = depth_fit_with_near_line_at(s, 0, NEAR_LINE_Z);
    TEST_ASSERT_TRUE(fitted > NEAR_Z);
    render_settings_t off = RENDER_SETTINGS_DEFAULT;
    off.depth_fit = false;
    s->raster.settings = &off;
    draw(s);
    TEST_ASSERT_EQUAL_FLOAT(NEAR_Z, raster_depth_near(&s->raster));
}

static void
test_with_curves_off_a_nearer_curve_draws_nothing_and_leaves_the_depth_fit(void) {
    scene_t* s = scene_open();
    const float alone = wall_alone_depth_near(s);
    TEST_ASSERT_TRUE(depth_fit_with_near_line_at(s, 0, NEAR_LINE_Z) < alone);
    TEST_ASSERT_GREATER_THAN_INT(0, count_of(raster_color(&s->raster), RED));
    draw_with_curves(s, false);
    TEST_ASSERT_EQUAL_FLOAT(alone, raster_depth_near(&s->raster));
    TEST_ASSERT_EQUAL_INT(0, count_of(raster_color(&s->raster), RED));
}

#if R3D_PATHS
static void
count_curves(scene_t* s) {
    r3d_path_forget();
    draw(s);
}

/* The source segments the cull and the level cut kept this draw: each band then sets up those its rows can show. */
static size_t
kept_segments(const scene_t* s) {
    return raster_census_head(&s->raster)->curve_segments;
}

enum { CURVES = 2, KNOTS = 5, BEND = 8, RIBBON_KNOTS = 3, BAND_SHIFT = 230, FAR_SHIFT = 1800 };

typedef struct {
    scene_t* scene;
    uint32_t state[R3D_LOD_CURVE_WORDS(CURVES, KNOTS)];
    render_settings_t settings;
} curve_lod_fixture_t;

static void
curve_lod_init(curve_lod_fixture_t* fixture) {
    scene_t* s = scene_open();
    fixture->scene = s;
    part_t* p = &s->curve[0];
    const r3d_curve_t rows[CURVES] = {
        {.count = RIBBON_KNOTS,
         .lo = {-LINE_HALF - THICK, -THICK, LINE_Z - THICK},
         .hi = {LINE_HALF + THICK, BEND + THICK, LINE_Z + THICK}},
        {.first = 3, .count = 2, .lo = {-THIN, -THIN, LINE_Z - THIN}, .hi = {2 * THIN, THIN, LINE_Z + THIN}}};
    const r3d_curve_knot_t knots[KNOTS] = {{-LINE_HALF, 0, LINE_Z, THICK, RED},
                                           {0, BEND, LINE_Z, THICK, RED},
                                           {LINE_HALF, 0, LINE_Z, THICK, RED},
                                           {0, 0, LINE_Z, THIN, FADED},
                                           {THIN, 0, LINE_Z, THIN, FADED}};
    p->curves = malloc(sizeof rows + sizeof knots);
    TEST_ASSERT_NOT_NULL(p->curves);
    memcpy(p->curves, rows, sizeof rows);
    memcpy(p->curves + CURVES, knots, sizeof knots);
    static const uint16_t errors[KNOTS] = {R3D_CURVE_ERROR_KEEP, BEND, R3D_CURVE_ERROR_KEEP, R3D_CURVE_ERROR_KEEP,
                                           R3D_CURVE_ERROR_KEEP};
    p->quad.mesh.curves = p->curves;
    p->quad.mesh.curve_count = CURVES;
    p->quad.mesh.curve_errors = errors;
    place(s, 0, p, &s->model[0]);
    s->instance[0].lod_coarse = fixture->state;
    scene_raster(s, 1, false);
    fixture->settings = RENDER_SETTINGS_DEFAULT;
    fixture->settings.lod.tolerance_px = 1.25F;
    fixture->settings.lod.hysteresis_px = 0.0F;
    fixture->settings.depth_fit = false;
    s->raster.settings = &fixture->settings;
    s->raster.picks_levels = true;
}

static void
test_curve_lod_joins_across_a_skipped_knot_and_drops_a_small_curve(void) {
    curve_lod_fixture_t fixture = {0};
    curve_lod_init(&fixture);
    scene_t* s = fixture.scene;
    count_curves(s);
    TEST_ASSERT_EQUAL_UINT(2, kept_segments(s));
    const int near_pixels = count_of(raster_color(&s->raster), RED);

    s->model[0].m[2][3] = FAR_SHIFT;
    count_curves(s);
    TEST_ASSERT_TRUE(bits32_get(fixture.state, 1));
    TEST_ASSERT_TRUE(bits32_get(fixture.state, CURVES + 1));
    TEST_ASSERT_EQUAL_UINT(1, kept_segments(s));
    TEST_ASSERT_GREATER_THAN_INT(0, r3d_path_hits("curve.pixels_mixed"));
    TEST_ASSERT_LESS_THAN_INT(near_pixels, r3d_path_hits("curve.pixels_mixed"));

    s->raster.picks_levels = false;
    s->raster.finest_levels = true;
    s->model[0].m[2][3] = 0;
    count_curves(s);
    TEST_ASSERT_EQUAL_UINT(3, kept_segments(s));
    TEST_ASSERT_EQUAL_INT(near_pixels, count_of(raster_color(&s->raster), RED));
}

static void
test_curve_lod_tint_matches_kept_knot_share(void) {
    curve_lod_fixture_t fixture = {0};
    curve_lod_init(&fixture);
    scene_t* s = fixture.scene;
    draw(s);
    const int near_pixels = count_of(raster_color(&s->raster), RED);
    TEST_ASSERT_GREATER_THAN_INT(0, near_pixels);
    const raster_attachment_t tint = {.curve_lod_tint = true};
    const raster_attachment_t* attachments[] = {&tint};
    s->raster.attachments = attachments;
    s->raster.attachment_count = 1;
    draw(s);
    TEST_ASSERT_EQUAL_INT(near_pixels, count_of(raster_color(&s->raster), R3D_CURVE_LOD_FULL));
    TEST_ASSERT_EQUAL_INT(0, count_of(raster_color(&s->raster), RED));

    s->raster.attachment_count = 0;
    s->model[0].m[2][3] = FAR_SHIFT;
    draw(s);
    const uint8_t cover = faded_share(s, THICK, EYE_TO(LINE_Z) + FAR_SHIFT);
    const int untinted = count_of(raster_color(&s->raster), rgb565be_mix(CLEAR, RED, cover));
    TEST_ASSERT_GREATER_THAN_INT(0, untinted);
    s->raster.attachment_count = 1;
    draw(s);
    const uint8_t share = (RIBBON_KNOTS - 1) * RGB565_MIX_FULL / RIBBON_KNOTS;
    const uint16_t reduced = rgb565be_mix(R3D_CURVE_LOD_REDUCED, R3D_CURVE_LOD_FULL, share);
    TEST_ASSERT_EQUAL_INT(untinted, count_of(raster_color(&s->raster), rgb565be_mix(CLEAR, reduced, cover)));
}

static void
test_curve_only_changes_invalidate_rows_on_pick_frames(void) {
    curve_lod_fixture_t fixture = {0};
    curve_lod_init(&fixture);
    scene_t* s = fixture.scene;
    draw(s);
    s->model[0].m[2][3] = FAR_SHIFT;
    s->raster.first_row = 1;
    s->raster.end_row = SIZE;
    fixture.settings.lod.pick_every = 3;
    s->raster.pick_round = 1;
    draw(s);
    TEST_ASSERT_FALSE(raster_drew_every_row(&s->raster));
    TEST_ASSERT_FALSE(bits32_get(fixture.state, CURVES + 1));

    s->raster.pick_round = (uint32_t)fixture.settings.lod.pick_every;
    draw(s);
    TEST_ASSERT_TRUE(raster_drew_every_row(&s->raster));
    TEST_ASSERT_TRUE(bits32_get(fixture.state, CURVES + 1));
    draw(s);
    TEST_ASSERT_FALSE(raster_drew_every_row(&s->raster));

    s->curve[0].quad.mesh.curve_errors = NULL;
    s->model[0].m[2][3] = 0;
    const uint32_t before = fixture.state[0];
    count_curves(s);
    TEST_ASSERT_FALSE(raster_drew_every_row(&s->raster));
    TEST_ASSERT_EQUAL_UINT(before, fixture.state[0]);
    TEST_ASSERT_EQUAL_UINT(3, kept_segments(s));
}

enum { RUN_LINES_MAX = (5 * R3D_CURVE_RUN) + 3 };

_Static_assert(RUN_LINES_MAX >= (RASTER_SHARED_CURVE_RUNS * R3D_CURVE_RUN),
               "the largest run test must reach the shared cull");

/* Rows of curves across and past the picture: a run starts in the view, outside it and across its edge. */
static void
check_curve_runs_out_of_view(int lines) {
    enum { STEP = 24, FIRST_X = -600, LINE_TOP = 40 };

    struct {
        line_t lines[RUN_LINES_MAX];
        uint16_t
            levels[(2 * RUN_LINES_MAX) + (R3D_CURVE_RUNS(RUN_LINES_MAX) * (int)(sizeof(box3s_t) / sizeof(uint16_t)))];
        uint32_t state[R3D_LOD_CURVE_WORDS(RUN_LINES_MAX, 2 * RUN_LINES_MAX)];
        uint16_t picture[PIXELS];
    }* b = calloc(1, sizeof *b);

    test_block = b;
    TEST_ASSERT_NOT_NULL(b);
    scene_t* s = scene_open();
    for (int i = 0; i < lines; i++) {
        const int16_t x = (int16_t)(FIRST_X + (i * STEP));
        b->lines[i] = (line_t){x, -LINE_TOP, (int16_t)(x + STEP), LINE_TOP, LINE_Z, THICK, RED};
    }
    part_lines(&s->curve[0], b->lines, lines);
    r3d_lit_mesh_t* mesh = &s->curve[0].quad.mesh;
    const r3d_curve_set_t set = r3d_lit_mesh_curves(mesh);
    TEST_ASSERT_LESS_OR_EQUAL_UINT(sizeof b->levels, r3d_lit_mesh_curve_bytes(set));
    r3d_lit_mesh_attach_curves(mesh, set, b->levels);
    place(s, 0, &s->curve[0], &s->model[0]);
    s->instance[0].lod_coarse = b->state;
    scene_raster(s, 1, false);
    s->raster.picks_levels = true;

    count_curves(s);
    const size_t boxes = r3d_path_hits("curve.boxes");
    const size_t segments = r3d_path_hits("curve.segments_setup");
    const float depth_near = raster_depth_near(&s->raster);
    memcpy(b->picture, raster_color(&s->raster), sizeof b->picture);
    TEST_ASSERT_GREATER_THAN_INT(0, count_of(raster_color(&s->raster), RED));

    mesh->curve_runs = NULL;
    count_curves(s);
    TEST_ASSERT_EQUAL_UINT(lines, r3d_path_hits("curve.boxes"));
    TEST_ASSERT_LESS_THAN_UINT(lines, boxes);
    TEST_ASSERT_EQUAL_UINT(segments, r3d_path_hits("curve.segments_setup"));
    TEST_ASSERT_EQUAL_FLOAT(depth_near, raster_depth_near(&s->raster));
    TEST_ASSERT_EQUAL_MEMORY(b->picture, raster_color(&s->raster), sizeof b->picture);
}

/* Five rows of curves, a set both cores cull. */
static void
test_curve_runs_out_of_view_change_nothing_drawn_and_are_not_box_tested(void) {
    check_curve_runs_out_of_view(RUN_LINES_MAX);
}

/* One curve short of the shared set: its owner culls it alone, with the same picture and boxes. */
static void
test_curve_runs_below_the_shared_floor_are_culled_by_their_owner_alike(void) {
    check_curve_runs_out_of_view((RASTER_SHARED_CURVE_RUNS * R3D_CURVE_RUN) - 1);
}

static void
test_curve_hysteresis_keeps_state_across_culled_frames(void) {
    curve_lod_fixture_t fixture = {0};
    curve_lod_init(&fixture);
    scene_t* s = fixture.scene;
    s->model[0].m[2][3] = FAR_SHIFT;
    draw(s);
    fixture.settings.lod.pick_every = 1;
    fixture.settings.lod.hysteresis_px = 0.2F;
    s->raster.first_row = 1;
    s->raster.end_row = SIZE;
    const int poses[] = {BAND_SHIFT, BAND_SHIFT, 0, 0, BAND_SHIFT, BAND_SHIFT, FAR_SHIFT, FAR_SHIFT};
    for (size_t i = 0; i < sizeof(poses) / sizeof(poses[0]); i++) {
        s->model[0].m[2][3] = (float)poses[i];
        draw(s);
        TEST_ASSERT_EQUAL_INT(i < 2 || i >= 6, bits32_get(fixture.state, CURVES + 1));
        TEST_ASSERT_EQUAL_INT(i == 2 || i == 6, raster_drew_every_row(&s->raster));
    }
    s->model[0].m[0][3] = STUB_SIDE;
    const box3f_t outside = r3d_lit_mesh_world_bounds(&s->curve[0].quad.mesh, &s->model[0]);
    s->instance[0].world_bounds = &outside;
    for (int i = 0; i < 2; i++) {
        count_curves(s);
        TEST_ASSERT_EQUAL_UINT(0, r3d_path_hits("curve.boxes"));
        TEST_ASSERT_TRUE(bits32_get(fixture.state, CURVES + 1));
    }
    s->instance[0].world_bounds = NULL;
    s->model[0].m[0][3] = 0;
    s->model[0].m[2][3] = BAND_SHIFT;
    draw(s);
    TEST_ASSERT_TRUE(bits32_get(fixture.state, CURVES + 1));
}

static void
test_widened_curves_reach_both_edge_rows(void) {
    enum {
        FAR_DEPTH = 2048,
        FAR_Z = FAR_DEPTH - CAMERA_BACK,
        VIEW_EDGE = FAR_DEPTH / 2,
        ALIGN_CENTRE = FAR_DEPTH / (2 * SIZE),
        OUTSIDE = 2,
        OFFSET = 64,
        BEYOND = 100,
        PIXEL_RADIUS = FAR_DEPTH / SIZE /* a pixel's radius at FAR_DEPTH: a ribbon, where a thinner one is a line */
    };

    scene_t* s = scene_open();
    place(s, 0, &s->curve[0], NULL);
    for (int side = -1; side <= 1; side += 2) {
        const int edge = side > 0 ? 0 : SIZE - 1;
        for (int n = 0; n < 2; n++) {
            const int y = VIEW_EDGE + OUTSIDE + n * BEYOND;
            const line_t line = {ALIGN_CENTRE,
                                 (int16_t)(side * y),
                                 ALIGN_CENTRE + OFFSET,
                                 (int16_t)(side * (y + OFFSET)),
                                 FAR_Z,
                                 PIXEL_RADIUS,
                                 RED};
            part_lines(&s->curve[0], &line, 1);
            scene_raster(s, 1, false);
            count_curves(s);
            const uint16_t* depth = raster_depth(&s->raster) + edge * SIZE;
            int hits = 0;
            for (int x = 0; x < SIZE; x++) {
                hits += depth[x] != R3D_DEPTH_EMPTY;
            }
            TEST_ASSERT_EQUAL_INT(n == 0, hits > 0);
            TEST_ASSERT_EQUAL_INT(n == 0, r3d_path_hits("curve.segments_setup") > 0);
        }
    }
}

static void
test_draw_split_adds_cluster_and_ribbon_rows(void) {
    enum { SHORT = 4, LONG = 24, FIRST_CLUSTER_ROW = 40, LAST_CLUSTER_ROW = 59 };

    const r3d_lit_cluster_t cluster = {.triangle_count = 1};
    const r3d_lit_mesh_t mesh = {.clusters = &cluster};
    const uint16_t cluster_index = 0;
    const r3d_pipeline_rows_t rows = {.y0 = FIRST_CLUSTER_ROW * R3D_SUBPIXEL, .y1 = LAST_CLUSTER_ROW * R3D_SUBPIXEL};
    const r3d_pipeline_part_t part = {&mesh, &cluster_index, 1, &rows};
    r3d_pipeline_split_extra_t curve = {0};
    r3d_pipeline_split_add(&curve, SIZE, 0, SHORT, 1);
    const int mesh_only = r3d_pipeline_draw_split(&part, 1, NULL, SIZE, JOB_SHARE_EVEN, NULL);
    const int short_ribbon = r3d_pipeline_draw_split(&part, 1, &curve, SIZE, JOB_SHARE_EVEN, NULL);
    curve = (r3d_pipeline_split_extra_t){0};
    r3d_pipeline_split_add(&curve, SIZE, 0, LONG, 1);
    const int long_ribbon = r3d_pipeline_draw_split(&part, 1, &curve, SIZE, JOB_SHARE_EVEN, NULL);
    const int curve_only = r3d_pipeline_draw_split(NULL, 0, &curve, SIZE, JOB_SHARE_EVEN, NULL);
    TEST_ASSERT_EQUAL_INT((FIRST_CLUSTER_ROW + LAST_CLUSTER_ROW + 1) / 2, mesh_only);
    TEST_ASSERT_LESS_THAN_INT(mesh_only, short_ribbon);
    TEST_ASSERT_LESS_THAN_INT(short_ribbon, long_ribbon);
    TEST_ASSERT_LESS_THAN_INT(long_ribbon, curve_only);
}

#ifndef DEVICE_BUILD
/* The wall's batch and the line's stub batch each weigh too little to fork
 * their draw, so their shares hold; the line's ribbon, drawn in the last
 * batch, makes that draw fork, and steering moves its share. */
static void
test_a_batch_with_curves_forks_its_draw(void) {
    enum { READINGS = 64 };

    scene_t* s = line_over_wall(THICK, RED);
    scene_raster(s, 2, false);
    const int16_t offset = JOB_SHARE_MAX - JOB_SHARE_EVEN;
    /* Every timed half takes a different positive time, so any fork steers. */
    int64_t readings_us[READINGS];
    readings_us[0] = 0;
    for (int i = 1; i < READINGS; i++) {
        readings_us[i] = readings_us[i - 1] + READINGS - i;
    }
    for (int curves = 0; curves <= 1; curves++) {
        raster_split_t split = {.top_offset = {offset, offset}};
        s->raster.split = &split;
        clock_fake_script(readings_us, READINGS);
        draw_with_curves(s, curves != 0);
        clock_fake_reset();
        s->raster.split = NULL;
        TEST_ASSERT_EQUAL_INT(offset, split.top_offset[0]);
        TEST_ASSERT_EQUAL_INT(curves == 0, split.top_offset[1] == offset);
    }
}
#endif

static void
test_curve_boxes_are_tested_once_even_without_depth_fit(void) {
    scene_t* s = line_over_wall(THICK, RED);
    scene_raster(s, 2, false);
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    s->raster.settings = &settings;
    for (int fit = 0; fit <= 1; fit++) {
        settings.depth_fit = fit != 0;
        count_curves(s);
        TEST_ASSERT_EQUAL_UINT(1, r3d_path_hits("curve.boxes"));
    }
}

/* A curve-only picture splits its bands inside the curves' rows, so both bands set up both lines. */
static void
test_curve_segments_set_up_in_each_band_their_reach_crosses(void) {
    scene_t* s = scene_open();
    const line_t lines[] = {FAR_OPAQUE, NEAR_FADED};
    part_lines(&s->curve[0], lines, 2);
    place(s, 0, &s->curve[0], NULL);
    scene_raster(s, 1, false);
    count_curves(s);
    TEST_ASSERT_EQUAL_UINT(2, kept_segments(s));
    TEST_ASSERT_EQUAL_UINT(2 * kept_segments(s), r3d_path_hits("curve.segments_setup"));
}

/* Two like lines apart split the bands between them, so each band sets up only its own line. */
static void
test_a_curve_in_one_band_sets_up_once(void) {
    scene_t* s = scene_open();
    const line_t lines[] = {{-LINE_HALF, LINE_HALF, LINE_HALF, LINE_HALF, LINE_Z, THICK, RED},
                            {-LINE_HALF, -LINE_HALF, LINE_HALF, -LINE_HALF, LINE_Z, THICK, RED}};
    part_lines(&s->curve[0], lines, 2);
    place(s, 0, &s->curve[0], NULL);
    scene_raster(s, 1, false);
    count_curves(s);
    TEST_ASSERT_EQUAL_UINT(2, kept_segments(s));
    TEST_ASSERT_EQUAL_UINT(2, r3d_path_hits("curve.segments_setup"));
    TEST_ASSERT_EQUAL_UINT(2, r3d_path_hits("curve.ribbons"));
}

/* A curve wholly behind a nearer cluster is rejected on its box: no segment is set up, and the picture is the
 * clusters'. */
static void
test_a_curve_behind_drawn_depth_sets_up_nothing(void) {
    scene_t* s = line_over_wall(THICK, RED);
    place(s, 2, &s->card, NULL);
    scene_raster(s, 3, false);
    count_curves(s);
    TEST_ASSERT_EQUAL_UINT(1, kept_segments(s));
    TEST_ASSERT_GREATER_THAN_UINT(0, r3d_path_hits("curve.curves_hidden"));
    TEST_ASSERT_EQUAL_UINT(0, r3d_path_hits("curve.segments_setup"));
    TEST_ASSERT_EQUAL_UINT(0, r3d_path_hits("curve.projection_divisions"));
    expect_shows(s, WALL, CARD);
}

#define FAR_BACK (4 * CAMERA_BACK) /* an eye this far back sees the line farther than the near eye sees the wall */

/* A census drawn through another eye, as a second view draws it: the reach and depth the census measured hold
 * only for its own eye. A far eye's census, drawn through the near eye, still shows the line over the wall. */
static void
test_a_census_drawn_through_another_eye_draws_its_curves_as_that_eye_sees_them(void) {
    scene_t* s = line_over_wall(THICK, RED);
    scene_raster(s, 2, false);
    fixture_camera_t far = CAMERA;
    far.eye.z = -(float)FAR_BACK;
    const render_view_t census_view = render_view_fixture(&far, &s->raster, 0);
    const render_view_t drawn_view = render_view_fixture(&CAMERA, &s->raster, 0);
    const render_settings_t* original = s->raster.settings;
    render_settings_t settings = raster_settings(&s->raster);
    settings.curves = true;
    settings.depth_fit = false; /* both eyes' depth at one scale, as a list drawn through another eye needs */
    s->raster.settings = &settings;
    (void)raster_census(&s->raster, &drawn_view);
    (void)raster_draw_culled(&s->raster, &drawn_view);
    const int expected = count_of(raster_color(&s->raster), RED);
    TEST_ASSERT_GREATER_THAN_INT(0, expected);
    (void)raster_census(&s->raster, &census_view);
    (void)raster_draw_culled(&s->raster, &drawn_view);
    TEST_ASSERT_EQUAL_INT(expected, count_of(raster_color(&s->raster), RED));
    s->raster.settings = original;
}

static void
test_an_inside_ribbon_skips_clip_and_fills_only_its_slice(void) {
    scene_t* s = scene_open();
    const line_t line = {-LINE_HALF, LINE_HALF, LINE_HALF, LINE_HALF, LINE_Z, THICK, RED};
    part_lines(&s->curve[0], &line, 1);
    place(s, 0, &s->wall, NULL);
    place(s, 1, &s->curve[0], NULL);
    scene_raster(s, 2, false);
    draw(s);
    s->raster.first_row = 1;
    s->raster.end_row = SIZE;
    count_curves(s);
    TEST_ASSERT_FALSE(raster_drew_every_row(&s->raster));
    TEST_ASSERT_EQUAL_UINT(1, r3d_path_hits("curve.ribbons"));
    TEST_ASSERT_EQUAL_UINT(0, r3d_path_hits("curve.screen_clips"));
}

static void
test_curve_only_instances_balance_rows_inside_their_extent(void) {
    scene_t* s = scene_open();
    const line_t line = {-LINE_HALF, LINE_HALF, LINE_HALF, LINE_HALF, LINE_Z, THICK, RED};
    part_lines(&s->curve[0], &line, 1);
    place(s, 0, &s->curve[0], NULL);
    s->model[0].m[1][3] = LINE_HALF / 2;
    place(s, 1, &s->curve[0], &s->model[0]);
    scene_raster(s, 2, false);
    count_curves(s);
    TEST_ASSERT_GREATER_THAN_UINT(0, r3d_path_hits("curve.pixels_filled"));
    TEST_ASSERT_EQUAL_UINT(2, r3d_path_hits("curve.ribbons"));
    TEST_ASSERT_EQUAL_UINT(2 * r3d_path_hits("curve.segments_setup"), r3d_path_hits("curve.projection_divisions"));
}

static void
test_segment_cap_keeps_cursor_order_inside_a_curve(void) {
    enum { PREFIX = R3D_CURVE_SEGMENT_CAP - 1, CURVES = PREFIX + 1, KNOTS = 2 * PREFIX + 3, GUARD = 32, CANARY = 0xA5 };

    scene_t* s = scene_open();
    part_t* p = &s->curve[0];
    p->quad.mesh.curve_count = CURVES;
    p->curves = malloc(CURVES * sizeof(r3d_curve_t) + KNOTS * sizeof(r3d_curve_knot_t));
    TEST_ASSERT_NOT_NULL(p->curves);
    p->quad.mesh.curves = p->curves;
    r3d_curve_knot_t* knots = (r3d_curve_knot_t*)(void*)(p->curves + CURVES);
    for (uint16_t i = 0; i < CURVES; i++) {
        p->curves[i] = (r3d_curve_t){.first = 2 * i,
                                     .count = 2,
                                     .lo = {-LINE_HALF - THICK, -LINE_HALF - THICK, LINE_Z - THICK},
                                     .hi = {LINE_HALF + THICK, LINE_HALF + THICK, LINE_Z + THICK}};
        knots[2 * i] = (r3d_curve_knot_t){-LINE_HALF, LINE_HALF, LINE_Z, THICK, RED};
        knots[2 * i + 1] = (r3d_curve_knot_t){0, LINE_HALF, LINE_Z, THICK, RED};
    }
    p->curves[PREFIX].count = 3;
    knots[2 * PREFIX].y = 0;
    knots[2 * PREFIX + 1].y = 0;
    knots[KNOTS - 1] = (r3d_curve_knot_t){LINE_HALF, -LINE_HALF, LINE_Z, THICK, FADED};
    const line_t next = {-LINE_HALF, -LINE_HALF, LINE_HALF, -LINE_HALF, LINE_Z, THICK, CARD};
    part_lines(&s->curve[1], &next, 1);
    place(s, 0, p, NULL);
    place(s, 1, &s->curve[1], NULL);
    scene_raster(s, 2, false);
    const size_t bytes = raster_scratch_bytes(&s->raster);
    memory_free(s->raster.scratch);
    uint8_t* scratch = memory_alloc(bytes + GUARD, MEMORY_APP);
    s->raster.scratch = scratch;
    TEST_ASSERT_NOT_NULL(scratch);
    memset(scratch + bytes, CANARY, GUARD);
    s->view = render_view_fixture(&CAMERA, &s->raster, 0);
    render_settings_t settings = raster_settings(&s->raster);
    settings.curves = true;
    s->raster.settings = &settings;
    r3d_path_forget();
    const raster_stats_t stats = raster_draw(&s->raster, &s->view);
    for (int i = 0; i < GUARD; i++) {
        TEST_ASSERT_EQUAL_HEX8(CANARY, scratch[bytes + i]);
    }
    /* The first part's boxes span both bands, so each band fills its cap there and drops that part's last
     * segment; the next line lies in one band, which drops it too. */
    TEST_ASSERT_EQUAL_UINT(2 + 1, stats.segments_dropped);
    TEST_ASSERT_EQUAL_UINT(stats.segments_dropped, r3d_path_hits("curve.segments_dropped"));
    TEST_ASSERT_EQUAL_UINT(2 * R3D_CURVE_SEGMENT_CAP, r3d_path_hits("curve.segments_setup"));
    uint16_t* expected = malloc(2 * PIXELS * sizeof(*expected));
    TEST_ASSERT_NOT_NULL(expected);
    memcpy(expected, raster_color(&s->raster), PIXELS * sizeof(*expected));
    memcpy(expected + PIXELS, raster_depth(&s->raster), PIXELS * sizeof(*expected));

    p->curves[PREFIX].count = 2;
    scene_raster(s, 1, false);
    draw(s);
    const bool matches_color = memcmp(expected, raster_color(&s->raster), PIXELS * sizeof(*expected)) == 0;
    const bool matches_depth = memcmp(expected + PIXELS, raster_depth(&s->raster), PIXELS * sizeof(*expected)) == 0;
    free(expected);
    TEST_ASSERT_TRUE(matches_color);
    TEST_ASSERT_TRUE(matches_depth);
}

/* The picture (colour, then depth) of a draw from the scene's census, and the segments that draw set up. With
 * `reach` off the census is of another picture, so the draw tests no curve against its rows and columns. */
static size_t
draw_reaching(scene_t* s, bool reach, uint16_t* picture, int pixels) {
    const render_view_t drawn = render_view_fixture(&CAMERA, &s->raster, 0);
    render_view_t censused = drawn;
    if (!reach) {
        censused.shift.x += 1.0F; /* named by render_view_same_picture() only: the cull and the lens ignore it */
    }
    const render_settings_t* original = s->raster.settings;
    render_settings_t settings = raster_settings(&s->raster);
    settings.curves = true;
    settings.depth_fit = false;
    s->raster.settings = &settings;
    r3d_path_forget();
    (void)raster_census(&s->raster, &censused);
    (void)raster_draw_culled(&s->raster, &drawn);
    s->raster.settings = original;
    memcpy(picture, raster_color(&s->raster), (size_t)pixels * sizeof(*picture));
    memcpy(picture + pixels, raster_depth(&s->raster), (size_t)pixels * sizeof(*picture));
    return r3d_path_hits("curve.segments_setup");
}

/* Both draws, reach on and off, of one scene: their pictures equal, the reach one setting up fewer segments. */
static void
expect_reach_changes_only_the_work(scene_t* s, int pixels) {
    uint16_t* pictures = malloc(4 * (size_t)pixels * sizeof(*pictures));
    TEST_ASSERT_NOT_NULL(pictures);
    test_block = pictures;
    const size_t everything = draw_reaching(s, false, pictures, pixels);
    const size_t reached = draw_reaching(s, true, pictures + (2 * pixels), pixels);
    TEST_ASSERT_GREATER_THAN_UINT(0, everything);
    TEST_ASSERT_LESS_THAN_UINT(everything, reached);
    TEST_ASSERT_EQUAL_MEMORY(pictures, pictures + (2 * pixels), 2 * (size_t)pixels * sizeof(*pictures));
}

enum {
    SWEEP_EDGE = 135, /* lines' boxes step across the picture and past its edges, in world units at the line's depth */
    SWEEP_STEP = 2,   /* under a pixel, so each edge sees boxes at every fraction of a pixel */
    SWEEP_FAMILY = (2 * SWEEP_EDGE / SWEEP_STEP) + 1,
    SWEEP_LINES = 3 * SWEEP_FAMILY,
    SWEEP_HALF = 20,
    SWEEP_SLANT = 3,
    DEEP_NEAR = -250, /* the deep lines start 50 from the eye and run to 550 */
    DEEP_RUN = 500
};

/* Over the wall, one mesh of lines whose boxes step past every row and column of the picture and its edges: short
 * horizontals and steep slants `radius` thick, and long thin lines running deep, whose boxes span many depths. */
static scene_t*
sweep_over_wall(int radius) {
    scene_t* s = scene_open();
    line_t* lines = malloc(SWEEP_LINES * sizeof(*lines));
    TEST_ASSERT_NOT_NULL(lines);
    for (int i = 0; i < SWEEP_FAMILY; i++) {
        const int16_t at = (int16_t)(-SWEEP_EDGE + (i * SWEEP_STEP));
        const gfx_color_t color = i % 2 == 0 ? RED : FADED;
        const uint16_t r = (uint16_t)radius;
        lines[i] = (line_t){-SWEEP_HALF, at, SWEEP_HALF, at, LINE_Z, r, color};
        lines[SWEEP_FAMILY + i] = (line_t){
            at, (int16_t)(at - SWEEP_HALF), (int16_t)(at + SWEEP_SLANT), (int16_t)(at + SWEEP_HALF), LINE_Z, r, color};
        lines[(2 * SWEEP_FAMILY) + i] = (line_t){at, (int16_t)(at / 3), at, (int16_t)(at / 3), DEEP_NEAR, THIN, color};
    }
    part_lines(&s->curve[0], lines, SWEEP_LINES);
    free(lines);
    /* The third family's far ends are deeper: each of its curves, its box too, runs on from DEEP_NEAR. */
    r3d_curve_t* curves = s->curve[0].curves;
    r3d_curve_knot_t* knots = (r3d_curve_knot_t*)(void*)(curves + SWEEP_LINES);
    for (int i = 2 * SWEEP_FAMILY; i < SWEEP_LINES; i++) {
        knots[(2 * i) + 1].z = DEEP_NEAR + DEEP_RUN;
        curves[i].hi[2] = (int16_t)(DEEP_NEAR + DEEP_RUN + THIN);
    }
    place(s, 0, &s->wall, NULL);
    place(s, 1, &s->curve[0], NULL);
    return s;
}

/* The radii the sweeps run at: under half a pixel wide (a line, or a ribbon drawn faded) and several pixels. */
static const int SWEEP_RADII[] = {THIN, 2 * THICK};

/* A band skips a curve only by what its box cannot reach: with several curves in and across the rows and the
 * columns, the picture is the one drawn with no curve rejected, and fewer segments are set up. */
static void
test_curve_reach_rejection_changes_no_pixel_and_sets_up_fewer_segments(void) {
    for (size_t i = 0; i < sizeof SWEEP_RADII / sizeof *SWEEP_RADII; i++) {
        scene_t* s = sweep_over_wall(SWEEP_RADII[i]);
        scene_raster(s, 2, false);
        expect_reach_changes_only_the_work(s, PIXELS);
        TEST_ASSERT_GREATER_THAN_INT(0, PIXELS - count_of(raster_color(&s->raster), WALL)); /* the curves show */
        release();
    }
}

/* A viewport whose picture-to-viewport ratio differs by axis scales a curve's reach by each axis's own ratio and
 * widens it by the gap to the larger: a thick ribbon takes that larger scale for its width. */
static void
test_curve_reach_holds_on_a_picture_whose_axes_scale_unequally(void) {
    enum { SHAPES = 2, LONG = SIZE, SHORT = SIZE / 2 };

    static const int shapes[SHAPES][2] = {{LONG, SHORT}, {SHORT, LONG}};
    for (size_t i = 0; i < sizeof SWEEP_RADII / sizeof *SWEEP_RADII; i++) {
        for (int shape = 0; shape < SHAPES; shape++) {
            const int width = shapes[shape][0];
            const int height = shapes[shape][1];
            scene_t* s = sweep_over_wall(SWEEP_RADII[i]);
            scene_raster_shaped(s, 2, width, height, SIZE, SIZE);
            expect_reach_changes_only_the_work(s, width * height);
            TEST_ASSERT_GREATER_THAN_INT(
                0,
                (width * height) - count_of_in(raster_color(&s->raster), width * height, WALL)); /* the curves show */
            release();
        }
    }
}

/* A box that reaches the near plane reaches the whole picture and has no nearest depth to test: it sets up in
 * every band, is never hidden, and its ribbon draws as it does with no rejection. */
static void
test_a_curve_box_across_the_near_plane_draws_and_is_never_rejected_or_hidden(void) {
    enum { BEHIND = -340, AHEAD = -250, HALF = 15, DOWN = 10, RADIUS = 5 };

    scene_t* s = scene_open();
    part_t* p = &s->curve[0];
    p->curves = malloc(sizeof(r3d_curve_t) + (2 * sizeof(r3d_curve_knot_t)));
    TEST_ASSERT_NOT_NULL(p->curves);
    r3d_curve_knot_t* knots = (r3d_curve_knot_t*)(void*)(p->curves + 1);
    knots[0] = (r3d_curve_knot_t){-HALF, DOWN, BEHIND, RADIUS, RED};
    knots[1] = (r3d_curve_knot_t){HALF, DOWN, AHEAD, RADIUS, RED};
    p->curves[0] = (r3d_curve_t){.first = 0,
                                 .count = 2,
                                 .lo = {-HALF - RADIUS, DOWN - RADIUS, BEHIND - RADIUS},
                                 .hi = {HALF + RADIUS, DOWN + RADIUS, AHEAD + RADIUS}};
    p->quad.mesh.curves = p->curves;
    p->quad.mesh.curve_count = 1;
    TEST_ASSERT_TRUE(BEHIND - RADIUS < -CAMERA_BACK + NEAR_Z && AHEAD + RADIUS > -CAMERA_BACK + NEAR_Z);
    place(s, 0, &s->wall, NULL);
    place(s, 1, &s->card, NULL);
    place(s, 2, p, NULL);
    scene_raster(s, 3, false);

    uint16_t* pictures = malloc(4 * PIXELS * sizeof(*pictures));
    TEST_ASSERT_NOT_NULL(pictures);
    test_block = pictures;
    const size_t everything = draw_reaching(s, false, pictures, PIXELS);
    const size_t reached = draw_reaching(s, true, pictures + (2 * PIXELS), PIXELS);
    TEST_ASSERT_GREATER_THAN_INT(0, count_of(raster_color(&s->raster), RED));
    TEST_ASSERT_GREATER_THAN_UINT(0, reached);
    TEST_ASSERT_EQUAL_UINT(everything, reached);
    TEST_ASSERT_EQUAL_UINT(0, r3d_path_hits("curve.curves_hidden"));
    TEST_ASSERT_EQUAL_MEMORY(pictures, pictures + (2 * PIXELS), 2 * PIXELS * sizeof(*pictures));
}
#endif

void
suite_raster_curves(void) {
    RUN_TEST(test_a_faded_curve_mixes_once_over_a_wall_however_many_batches_draw);
    RUN_TEST(test_a_curve_behind_a_nearer_cluster_is_hidden);
    RUN_TEST(test_a_curve_in_front_of_a_farther_cluster_shows);
    RUN_TEST(test_a_model_places_and_sizes_an_instance_s_curves_like_its_transformed_geometry);
    RUN_TEST(test_the_two_slice_draw_equals_a_whole_picture_draw);
    RUN_TEST(test_a_faded_curve_over_empty_depth_shows_through_the_upscale_and_keeps_no_old_pixel);
    RUN_TEST(test_opaque_and_faded_curves_of_one_mesh_draw_the_same_in_either_declaration_order);
    RUN_TEST(test_opaque_and_faded_curves_of_two_instances_draw_the_same_in_either_order);
    RUN_TEST(test_a_curve_behind_the_wall_leaves_the_depth_fit_where_the_clusters_put_it);
    RUN_TEST(test_a_curve_nearer_than_every_cluster_lowers_the_depth_fit);
    RUN_TEST(test_a_curve_box_outside_the_view_leaves_the_depth_fit_to_the_clusters);
    RUN_TEST(test_a_curve_box_across_a_side_plane_lowers_the_fit_only_as_far_as_its_visible_part);
    RUN_TEST(test_with_the_depth_fit_off_a_nearer_curve_leaves_the_unfitted_scale);
    RUN_TEST(test_with_curves_off_a_nearer_curve_draws_nothing_and_leaves_the_depth_fit);
#if R3D_PATHS
    RUN_TEST(test_curve_lod_joins_across_a_skipped_knot_and_drops_a_small_curve);
    RUN_TEST(test_curve_lod_tint_matches_kept_knot_share);
    RUN_TEST(test_curve_only_changes_invalidate_rows_on_pick_frames);
    RUN_TEST(test_curve_runs_out_of_view_change_nothing_drawn_and_are_not_box_tested);
    RUN_TEST(test_curve_runs_below_the_shared_floor_are_culled_by_their_owner_alike);
    RUN_TEST(test_curve_hysteresis_keeps_state_across_culled_frames);
    RUN_TEST(test_widened_curves_reach_both_edge_rows);
    RUN_TEST(test_draw_split_adds_cluster_and_ribbon_rows);
#ifndef DEVICE_BUILD
    RUN_TEST(test_a_batch_with_curves_forks_its_draw);
#endif
    RUN_TEST(test_curve_boxes_are_tested_once_even_without_depth_fit);
    RUN_TEST(test_curve_segments_set_up_in_each_band_their_reach_crosses);
    RUN_TEST(test_a_curve_in_one_band_sets_up_once);
    RUN_TEST(test_a_curve_behind_drawn_depth_sets_up_nothing);
    RUN_TEST(test_a_census_drawn_through_another_eye_draws_its_curves_as_that_eye_sees_them);
    RUN_TEST(test_an_inside_ribbon_skips_clip_and_fills_only_its_slice);
    RUN_TEST(test_curve_only_instances_balance_rows_inside_their_extent);
    RUN_TEST(test_segment_cap_keeps_cursor_order_inside_a_curve);
    RUN_TEST(test_curve_reach_rejection_changes_no_pixel_and_sets_up_fewer_segments);
    RUN_TEST(test_curve_reach_holds_on_a_picture_whose_axes_scale_unequally);
    RUN_TEST(test_a_curve_box_across_the_near_plane_draws_and_is_never_rejected_or_hidden);
#endif
}

SUITE_REGISTER(suite_raster_curves);
