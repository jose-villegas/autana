/*
 * Portable suite: the "wireframe" debug view. Its lines lie on the drawn
 * triangles' visible edges and nowhere else, every other pixel is the shaded
 * frame's, and they fade out where triangles are about a pixel wide.
 */

#include "suites.h"
#include "unity.h"

#ifndef DEVICE_BUILD
#include <math.h>
#include <string.h>

#include "raster_rig.h"

#include "core/memory.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_present.h"
#include "gfx/present/gfx_test.h"
#include "math/linear/mat3f.h"
#include "math/projection/projectf.h"
#include "math/scalar/mathf.h"
#include "math/scalar/mathi.h"
#include "render/context/render_context.h"
#include "render/r3d_pipeline.h"

#define VIEW_NAME   "wireframe"
#define PIXELS      (GFX_WIDTH * GFX_HEIGHT)
#define FRAME_BYTES (sizeof(gfx_color_t) * PIXELS)

/* The rig's card, its second quad: before the wall, or moved behind it. */
#define CARD        1
#define CARD_BEHIND 150.0F
/* The composed pixels one raster pixel covers at the context's default scale. */
#define RASTER_PX   (100 / RENDER_CONTEXT_DEFAULT_SCALE_PERCENT)
/* How far a line may lie from the edge it marks: coverage and the upscale
 * each round by up to a raster pixel. */
#define NEAR_PX     (2.0F * (float)RASTER_PX)
/* Samples this far from an edge's ends are clear of the edges meeting there. */
#define NEAR_END_PX 12.0F

static render_context_t* context;
static gfx_color_t* shaded;
static gfx_color_t* wired;

static void
context_close(void) {
    render_context_release(context);
    free(context);
    memory_free(shaded);
    context = NULL;
    shaded = wired = NULL;
}

static raster_rig_t*
rig_open(const int16_t (*const positions[])[3], int count, unsigned placed) {
    raster_rig_t* r = raster_rig_open(positions, count, placed, 1, 1, 0);
    TEST_ASSERT_TRUE(gfx_init());
    suite_add_test_cleanup(gfx_reset_for_test);
    context = calloc(1, sizeof *context);
    shaded = memory_alloc(2 * FRAME_BYTES, MEMORY_APP);
    suite_add_test_cleanup(context_close);
    TEST_ASSERT_NOT_NULL(context);
    TEST_ASSERT_NOT_NULL(shaded);
    wired = shaded + PIXELS;
    *context = RENDER_CONTEXT_DEFAULT;
    r->view = render_view_fixture_at(&raster_rig_camera, (viewport_t){GFX_WIDTH, GFX_HEIGHT, 0});
    return r;
}

/* The composed frame under view `name`, its overlay over it, into `out`. */
static void
frame(const raster_rig_t* r, const r3d_instance_t* instances, int count, const char* name, gfx_color_t* out) {
    const int view = render_context_debug_view_named(name);
    TEST_ASSERT_NOT_EQUAL_INT(RENDER_DEBUG_VIEW_UNKNOWN, view);
    render_context_set_debug_view(context, view);
    TEST_ASSERT_TRUE(render_context_draw(context, instances, count, &r->view, 0));
    /* As the shell does over a picture an overlay painted on: every row is composed. */
    (void)render_context_compose(context, NULL, NULL, NULL);
    TEST_ASSERT_FALSE(render_context_compose(context, gfx_framebuffer(), NULL, NULL));
    render_context_overlay(context, GFX_WIDTH, GFX_HEIGHT);
    memcpy(out, gfx_framebuffer(), FRAME_BYTES);
}

static void
both_frames(const raster_rig_t* r, const r3d_instance_t* instances, int count) {
    frame(r, instances, count, "shaded", shaded);
    frame(r, instances, count, VIEW_NAME, wired);
}

static bool
lined(int x, int y) {
    return shaded[(y * GFX_WIDTH) + x] != wired[(y * GFX_WIDTH) + x];
}

static int
lined_count(void) {
    int count = 0;
    for (int p = 0; p < PIXELS; p++) {
        count += shaded[p] != wired[p];
    }
    return count;
}

typedef struct {
    vec2f_t a, b;
} edge_t;

enum { QUAD_EDGES = 6 };

/* The edges of quad `q`'s two triangles as the full picture shows them. */
static void
quad_edges(const raster_rig_t* r, int q, edge_t out[QUAD_EDGES]) {
    const r3d_lit_mesh_t* mesh = r->instance[q].mesh;
    r3d_lens_t lens;
    r3d_lens_init(&lens, &r->view, mesh->position_scale);
    vec2f_t corner[4];
    for (int k = 0; k < 4; k++) {
        const int16_t* p = mesh->positions[k];
        corner[k] =
            projectf_screen(&lens.project, mat4f_apply(&lens.m, (vec3f_t){(float)p[0], (float)p[1], (float)p[2]}));
    }
    for (int e = 0; e < QUAD_EDGES; e++) {
        const uint16_t* triangle = mesh->triangles[e / 3];
        out[e] = (edge_t){corner[triangle[e % 3]], corner[triangle[(e + 1) % 3]]};
    }
}

static float
distance_to(edge_t e, float x, float y) {
    const vec2f_t along = {e.b.x - e.a.x, e.b.y - e.a.y};
    const vec2f_t to = {x - e.a.x, y - e.a.y};
    const float t = mathf_clamp(vec2f_dot(to, along) / vec2f_dot(along, along), 0.0F, 1.0F);
    return vec2f_length((vec2f_t){to.x - (t * along.x), to.y - (t * along.y)});
}

static bool
line_near(float x, float y) {
    for (int v = mathi_max((int)(y - NEAR_PX), 0); v <= mathi_min((int)(y + NEAR_PX), GFX_HEIGHT - 1); v++) {
        for (int u = mathi_max((int)(x - NEAR_PX), 0); u <= mathi_min((int)(x + NEAR_PX), GFX_WIDTH - 1); u++) {
            if (lined(u, v)) {
                return true;
            }
        }
    }
    return false;
}

/* Every sample of `e` on the picture and at least NEAR_END_PX from its ends has a
 * line by it, but those inside `hiding` (NULL: nothing hides any). */
static int
check_edge_is_lined(edge_t e, const recti_t* hiding) {
    const float length = vec2f_length((vec2f_t){e.b.x - e.a.x, e.b.y - e.a.y});
    int checked = 0;
    for (float at = NEAR_END_PX; at < length - NEAR_END_PX; at += 1.0F) {
        const vec2f_t p = vec2f_lerp(e.a, e.b, at / length);
        const bool on = p.x >= 0.0F && p.y >= 0.0F && p.x < (float)GFX_WIDTH && p.y < (float)GFX_HEIGHT;
        if (!on || (hiding != NULL && recti_contains(*hiding, (int)p.x, (int)p.y))) {
            continue;
        }
        TEST_ASSERT_TRUE_MESSAGE(line_near(p.x, p.y), "a visible edge without its line");
        checked++;
    }
    return checked;
}

/* The picture rect the card covers, grown by `by` pixels. */
static recti_t
card_rect(const raster_rig_t* r, int by) {
    edge_t edges[QUAD_EDGES];
    quad_edges(r, CARD, edges);
    float x0 = INFINITY, y0 = INFINITY, x1 = -INFINITY, y1 = -INFINITY;
    for (int e = 0; e < QUAD_EDGES; e++) {
        x0 = mathf_min(x0, edges[e].a.x);
        y0 = mathf_min(y0, edges[e].a.y);
        x1 = mathf_max(x1, edges[e].a.x);
        y1 = mathf_max(y1, edges[e].a.y);
    }
    return recti_from_edges((int)x0 - by, (int)y0 - by, (int)x1 + by, (int)y1 + by);
}

static void
test_lines_lie_on_the_visible_edges_and_nowhere_else(void) {
    raster_rig_t* r = rig_open(raster_rig_wall_and_card, 2, 0);
    both_frames(r, r->instance, 2);
    edge_t edges[2][QUAD_EDGES];
    const recti_t grown = card_rect(r, (int)NEAR_PX);
    int checked = 0;
    for (int q = 0; q < 2; q++) {
        quad_edges(r, q, edges[q]);
        for (int e = 0; e < QUAD_EDGES; e++) {
            checked += check_edge_is_lined(edges[q][e], q == CARD ? NULL : &grown);
        }
    }
    TEST_ASSERT_GREATER_THAN_INT(GFX_WIDTH, checked);
    /* Over the card, clear of its border, only its own diagonal may show: the wall's is hidden there. */
    const recti_t inside = card_rect(r, -(int)NEAR_PX);
    for (int y = 0; y < GFX_HEIGHT; y++) {
        for (int x = 0; x < GFX_WIDTH; x++) {
            if (!lined(x, y)) {
                continue;
            }
            float nearest = INFINITY;
            for (int q = recti_contains(inside, x, y) ? CARD : 0; q < 2; q++) {
                for (int e = 0; e < QUAD_EDGES; e++) {
                    nearest = mathf_min(nearest, distance_to(edges[q][e], (float)x, (float)y));
                }
            }
            TEST_ASSERT_TRUE_MESSAGE(nearest <= NEAR_PX, "a line away from every visible edge");
        }
    }
}

static void
test_an_object_behind_a_surface_draws_no_line(void) {
    raster_rig_t* r = rig_open(raster_rig_wall_and_card, 2, 1U << CARD);
    r->model[CARD] = mat4f_identity();
    r->model[CARD].m[2][MAT3F_AXES] = CARD_BEHIND;
    frame(r, r->instance, 1, VIEW_NAME, shaded);
    frame(r, r->instance, 2, VIEW_NAME, wired);
    TEST_ASSERT_EQUAL_INT(0, lined_count());
}

static void
test_the_view_leaves_the_shaded_frames_around_it_as_they_were(void) {
    raster_rig_t* r = rig_open(raster_rig_wall_and_card, 2, 0);
    both_frames(r, r->instance, 2);
    TEST_ASSERT_GREATER_THAN_INT(0, lined_count());
    const size_t bytes = sizeof(gfx_color_t) * (size_t)context->raster.width * (size_t)context->raster.height;
    gfx_color_t* under = suite_test_calloc(1, bytes);
    memcpy(under, raster_color(&context->raster), bytes);
    frame(r, r->instance, 2, "shaded", wired);
    TEST_ASSERT_EQUAL_INT(0, lined_count());
    TEST_ASSERT_EQUAL_MEMORY(raster_color(&context->raster), under, bytes);
}

enum { QUARTER_PERCENT = 25, QUARTER_PX = 100 / QUARTER_PERCENT };

/* A raster pixel is composed as a block, so a line lies on a block's last column or row, beside the next one. */
static void
test_lines_at_a_quarter_scale_follow_the_composed_blocks(void) {
    raster_rig_t* r = rig_open(raster_rig_wall_and_card, 2, 0);
    render_context_set_scale(context, QUARTER_PERCENT);
    both_frames(r, r->instance, 2);
    TEST_ASSERT_EQUAL_INT(UPSCALE_BLOCKS, context->raster.upscale.path);
    TEST_ASSERT_GREATER_THAN_INT(0, lined_count());
    for (int y = 0; y < GFX_HEIGHT; y++) {
        for (int x = 0; x < GFX_WIDTH; x++) {
            const bool last = x % QUARTER_PX == QUARTER_PX - 1 || y % QUARTER_PX == QUARTER_PX - 1;
            TEST_ASSERT_TRUE_MESSAGE(last || !lined(x, y), "a line inside a raster pixel's block");
        }
    }
}

/* Every channel of `color`, summed at its own precision. */
static int
brightness(gfx_color_t color) {
    const uint16_t c = rgb565_swap(color);
    return (int)(rgb565_r5(c) + rgb565_g6(c) + rgb565_b5(c));
}

static void
test_lines_darken_a_bright_ground_and_lighten_a_dark_one(void) {
    static const uint8_t grounds[2][4][3] = {{{24, 24, 24}, {24, 24, 24}, {24, 24, 24}, {24, 24, 24}},
                                             {{232, 232, 232}, {232, 232, 232}, {232, 232, 232}, {232, 232, 232}}};
    raster_rig_t* r = rig_open(raster_rig_wall_and_card, 1, 0);
    for (int bright = 0; bright < 2; bright++) {
        r->quad[0].mesh.colors = grounds[bright];
        both_frames(r, r->instance, 1);
        TEST_ASSERT_GREATER_THAN_INT(0, lined_count());
        for (int p = 0; p < PIXELS; p++) {
            if (shaded[p] != wired[p]) {
                TEST_ASSERT_EQUAL_INT(bright, brightness(wired[p]) < brightness(shaded[p]));
            }
        }
    }
}

enum { STRIPS = 24 };

/* The largest change of brightness the view makes over upright strips `width`
 * raster pixels wide side by side, away from the outer two. */
static int
strongest_line_over_strips(raster_rig_t* r, int width) {
    r3d_lens_t lens;
    r3d_lens_init(&lens, &r->view, 1);
    const vec3f_t card = mat4f_apply(&lens.m, (vec3f_t){0.0F, 0.0F, (float)raster_rig_card[0][2]});
    const float unit_px = lens.focal_x / card.z;
    const float strip = (float)(width * RASTER_PX) / unit_px;
    const float side = (float)(raster_rig_card[1][0] - raster_rig_card[0][0]);
    mat4f_t* models = suite_test_calloc(STRIPS, sizeof *models);
    r3d_instance_t* instances = suite_test_calloc(STRIPS, sizeof *instances);
    for (int i = 0; i < STRIPS; i++) {
        models[i] = mat4f_identity();
        models[i].m[0][0] = strip / side;
        models[i].m[0][MAT3F_AXES] = ((float)i - ((float)STRIPS / 2.0F)) * strip;
        instances[i] = r->instance[0];
        instances[i].model = &models[i];
    }
    both_frames(r, instances, STRIPS);
    const int half = (STRIPS / 2 - 3) * width * RASTER_PX;
    int strongest = 0;
    for (int y = (GFX_HEIGHT / 2) - half; y < (GFX_HEIGHT / 2) + half; y++) {
        for (int x = (GFX_WIDTH / 2) - half; x < (GFX_WIDTH / 2) + half; x++) {
            const int p = (mathi_clamp(y, 0, GFX_HEIGHT - 1) * GFX_WIDTH) + mathi_clamp(x, 0, GFX_WIDTH - 1);
            strongest = mathi_max(strongest, mathi_abs(brightness(wired[p]) - brightness(shaded[p])));
        }
    }
    return strongest;
}

/* The strips are copies of one mesh: a line between two is a line between instances. */
static void
test_lines_fade_as_triangles_narrow_to_a_pixel(void) {
    static const int16_t (*const card[])[3] = {raster_rig_card};
    raster_rig_t* r = rig_open(card, 1, 0);
    const int wide = strongest_line_over_strips(r, 6);
    const int narrow = strongest_line_over_strips(r, 2);
    TEST_ASSERT_GREATER_THAN_INT(0, wide);
    TEST_ASSERT_LESS_THAN_INT(wide, narrow);
    TEST_ASSERT_EQUAL_INT(0, strongest_line_over_strips(r, 1));
}

void
run_raster_wireframe_suite(void) {
    RUN_TEST(test_lines_lie_on_the_visible_edges_and_nowhere_else);
    RUN_TEST(test_an_object_behind_a_surface_draws_no_line);
    RUN_TEST(test_the_view_leaves_the_shaded_frames_around_it_as_they_were);
    RUN_TEST(test_lines_at_a_quarter_scale_follow_the_composed_blocks);
    RUN_TEST(test_lines_darken_a_bright_ground_and_lighten_a_dark_one);
    RUN_TEST(test_lines_fade_as_triangles_narrow_to_a_pixel);
}
#endif

SUITE_HOST_ONLY(run_raster_wireframe_suite, "uses the host raster rig and graphics harness");
