#include <stdlib.h>
#include <string.h>

#include "collections/bits.h"
#include "image/pixel/rgb565_layout.h"
#include "r3d_curve_lines.h"
#include "raster_rig.h"
#include "render/context/render_context.h"
#include "render/lod/r3d_lod.h"
#include "render/r3d_span.h"
#include "render/settle/render_settle.h"
#include "render/texture/r3d_texture.h"
#include "suites.h"
#include "unity.h"
#ifndef ESP_PLATFORM
#include "clock_fake.h"
#include "core/checkpoint.h"
#endif

#define W                     96
#define H                     64
#define CARD                  1
#define HOLD                  3
#define ROW_COST              100
#define FAR_EYE_Z             -740.0F
#define SLIDE                 6.0F
#define TEX_LOG2              3
#define TEX_LEVELS            2
#define TEX_SIDE              (1 << TEX_LOG2)
#define TEX_BYTES             (TEX_SIDE * TEX_SIDE / 2)
#define TEX_TILES             16
#define TEX_CHECKER_EVEN      0x01
#define TEX_CHECKER_ODD       0x10
#define TEX_UV_SPAN           ((TEX_SIDE << R3D_TEXTURE_UV_SHIFT) * TEX_TILES)
#define TEX_BOTH_TRIANGLES    (1U | (1U << R3D_TEXTURE_UVS_CODE_BITS))
#define CONTEXTS              3
#define LIVE                  2
#define CARD_GROUPS           1
#define CARD_FINE_TRIANGLES   2
#define CARD_COARSE_TRIANGLES 1
#define CARD_GROUP_RADIUS     57
#define CARD_Z                -100
#define CARD_FINE_Z           -300
#define CARD_CORNERS          4
#define CARD_FINE_CORNER      3
#define SPREAD_PICKS          2
#define FOLLOWUP_FRAMES       3
#define CLOSE_EYE_Z           -350.0F
#define MOVE_TOLERANCE        0.2F
#define CHANGE_ABOVE_CARD     17.0F
#define CARD_ERROR            1
#define EVEN_CULL_OFFSET      0
#define UNEVEN_CULL_OFFSET    -1
#define CURVE_HALF            30
#define CURVE_Z               -110
#define CURVE_RADIUS          1
#define RUN_FRAMES            4

/* The picture's tile grid, and the rect of tiles [x0, x1) x [y0, y1). */
#define TILE_COLUMNS          (W / RASTER_TILE)
#define TILE_ROWS             (H / RASTER_TILE)
#define TILES(x0_, y0_, x1_, y1_)                                                                                      \
    ((recti_t){(x0_) * RASTER_TILE, (y0_) * RASTER_TILE, ((x1_) - (x0_)) * RASTER_TILE, ((y1_) - (y0_)) * RASTER_TILE})
/* A held box's tiles, inside the grid's middle. */
#define BOX_X0 5
#define BOX_X1 7
#define BOX_Y0 3
#define BOX_Y1 5

/* Unit-test state, off the stack: one tile grid at a time, released by the cleanup. */
static render_settle_t grid;

static render_settle_t*
fresh_grid(void) {
    render_settle_release(&grid);
    grid = (render_settle_t){0};
    return &grid;
}

static void
assert_rect(recti_t expected, recti_t actual) {
    TEST_ASSERT_EQUAL_INT(expected.x, actual.x);
    TEST_ASSERT_EQUAL_INT(expected.y, actual.y);
    TEST_ASSERT_EQUAL_INT(expected.w, actual.w);
    TEST_ASSERT_EQUAL_INT(expected.h, actual.h);
}

static void
age_quiet(render_settle_t* s, int frames) {
    for (int i = 0; i < frames; i++) {
        TEST_ASSERT_TRUE(render_settle_age(s, W, H, NULL, 0));
    }
}

/* Nothing refines before the hold; then one whole tile row a frame, middle
 * out, each drawn despite a budget too small for any. */
static void
test_middle_out_and_one_tile_row_despite_a_tiny_budget(void) {
    render_settle_t* s = fresh_grid();
    const render_settle_settings_t settings = {1, HOLD};
    for (int i = 0; i < HOLD; i++) {
        TEST_ASSERT_TRUE(recti_is_empty(render_settle_next(s, W, H, settings)));
        age_quiet(s, 1);
    }
    for (int i = 0; i < TILE_ROWS; i++) {
        const int row = (TILE_ROWS / 2) + (i % 2 == 0 ? i / 2 : -(i + 1) / 2);
        const recti_t rect = render_settle_next(s, W, H, settings);
        assert_rect(TILES(0, row, TILE_COLUMNS, row + 1), rect);
        render_settle_done(s, W, H, rect, ROW_COST * rect.h);
    }
    TEST_ASSERT_TRUE(recti_is_empty(render_settle_next(s, W, H, settings)));
    TEST_ASSERT_EQUAL_INT(TILE_COLUMNS * TILE_ROWS, render_settle_refined(s));
    render_settle_release(&grid);
}

/* Quiet frames saturate; a live rect resets and unrefines exactly the tiles
 * it touches, and forgetting keeps the learned cost. */
static void
test_quiet_saturates_and_live_rects_reset_their_tiles(void) {
    render_settle_t* s = fresh_grid();
    age_quiet(s, RENDER_SETTLE_HOLD_MAX + HOLD);
    render_settle_done(s, W, H, (recti_t){0, 0, W, H}, H * ROW_COST);
    const recti_t live = {RASTER_TILE + 1, RASTER_TILE + 1, 2, RASTER_TILE};
    TEST_ASSERT_TRUE(render_settle_age(s, W, H, &live, 1));
    for (int y = 0; y < TILE_ROWS; y++) {
        for (int x = 0; x < TILE_COLUMNS; x++) {
            const bool touched = x == 1 && (y == 1 || y == 2);
            TEST_ASSERT_EQUAL_INT(touched ? 0 : RENDER_SETTLE_HOLD_MAX, render_settle_quiet(s, (y * TILE_COLUMNS) + x));
            TEST_ASSERT_EQUAL(!touched, s->refined[(y * TILE_COLUMNS) + x]);
        }
    }
    const int32_t learned_cost = s->tile_us;
    render_settle_forget(s);
    TEST_ASSERT_EQUAL_INT(0, render_settle_refined(s));
    age_quiet(s, 1);
    TEST_ASSERT_EQUAL_INT(0, render_settle_refined(s));
    TEST_ASSERT_EQUAL_INT(1, render_settle_quiet(s, 0));
    TEST_ASSERT_EQUAL_INT32(learned_cost, s->tile_us);
    render_settle_release(&grid);
}

/* Beside a held box, each rect keeps to the tiles that are due: the box's
 * rows split in two, and every other tile refines. */
static void
test_rects_go_around_a_live_box(void) {
    render_settle_t* s = fresh_grid();
    const recti_t box = TILES(BOX_X0, BOX_Y0, BOX_X1, BOX_Y1);
    const render_settle_settings_t settings = {1, HOLD};
    for (int i = 0; i < HOLD; i++) {
        TEST_ASSERT_TRUE(render_settle_age(s, W, H, &box, 1));
    }
    const recti_t first = render_settle_next(s, W, H, settings);
    assert_rect(TILES(0, TILE_ROWS / 2, BOX_X0, TILE_ROWS / 2 + 1), first);
    int frames = 0;
    for (recti_t rect = first; !recti_is_empty(rect); rect = render_settle_next(s, W, H, settings)) {
        TEST_ASSERT_TRUE(recti_is_empty(recti_intersect(rect, box)));
        render_settle_done(s, W, H, rect, ROW_COST * rect.h);
        TEST_ASSERT_TRUE(render_settle_age(s, W, H, &box, 1));
        frames++;
    }
    TEST_ASSERT_EQUAL_INT((TILE_COLUMNS * TILE_ROWS) - ((BOX_X1 - BOX_X0) * (BOX_Y1 - BOX_Y0)),
                          render_settle_refined(s));
    TEST_ASSERT_LESS_OR_EQUAL_INT(RENDER_SETTLE_RUNS, frames);
    render_settle_release(&grid);
}

/* A measured cost grows a rect over due rows, across refined ones, until the
 * budget or a live tile stops it. */
static void
test_cost_learns_and_a_rect_grows_within_its_budget(void) {
    render_settle_t* s = fresh_grid();
    age_quiet(s, HOLD);
    const recti_t row = TILES(0, 0, TILE_COLUMNS, 1);
    render_settle_done(s, W, H, row, TILE_COLUMNS * ROW_COST);
    const int32_t initial_cost = s->tile_us;
    render_settle_done(s, W, H, row, TILE_COLUMNS * (ROW_COST + 1));
    TEST_ASSERT_GREATER_THAN_INT32(initial_cost, s->tile_us);
    s->tile_us = ROW_COST << RENDER_SETTLE_COST_FRAC_BITS;
    const recti_t live = TILES(0, TILE_ROWS - 1, 1, TILE_ROWS);
    TEST_ASSERT_TRUE(render_settle_age(s, W, H, &live, 1));
    const int middle = TILE_ROWS / 2;
    const recti_t three = render_settle_next(s, W, H, (render_settle_settings_t){3 * TILE_COLUMNS * ROW_COST, HOLD});
    assert_rect(TILES(0, middle - 1, TILE_COLUMNS, middle + 2), three);
    const recti_t most = render_settle_next(s, W, H, (render_settle_settings_t){W * H * ROW_COST, HOLD});
    assert_rect(TILES(0, 1, TILE_COLUMNS, TILE_ROWS - 1), most);
    render_settle_release(&grid);
}

/* A picture taller than RENDER_SETTLE_RUNS tile rows, its tiles all due at
 * once, refines in at most RENDER_SETTLE_RUNS frames even at a budget too
 * small for any tile. */
static void
test_a_tall_picture_refines_within_its_runs(void) {
    enum { TALL = RASTER_TILE * ((2 * RENDER_SETTLE_RUNS) + 1) };

    render_settle_t* s = fresh_grid();
    TEST_ASSERT_TRUE(render_settle_age(s, W, TALL, NULL, 0));
    int frames = 0;
    for (recti_t rect = render_settle_next(s, W, TALL, (render_settle_settings_t){1, 1}); !recti_is_empty(rect);
         rect = render_settle_next(s, W, TALL, (render_settle_settings_t){1, 1})) {
        render_settle_done(s, W, TALL, rect, ROW_COST * rect.h);
        frames++;
    }
    TEST_ASSERT_EQUAL_INT(s->columns * s->rows, render_settle_refined(s));
    TEST_ASSERT_LESS_OR_EQUAL_INT(RENDER_SETTLE_RUNS, frames);
    render_settle_release(&grid);
}

/* Pictures that are not whole tiles refine every pixel. */
static void
test_short_and_uneven_sizes_cover_each_tile(void) {
    const int sizes[][2] = {{1, 1}, {17, 9}, {13, 65}};
    for (size_t k = 0; k < sizeof sizes / sizeof sizes[0]; k++) {
        render_settle_t* s = fresh_grid();
        const int width = sizes[k][0];
        const int height = sizes[k][1];
        TEST_ASSERT_TRUE(render_settle_age(s, width, height, NULL, 0));
        int area = 0;
        for (recti_t rect = render_settle_next(s, width, height, (render_settle_settings_t){1, 1});
             !recti_is_empty(rect); rect = render_settle_next(s, width, height, (render_settle_settings_t){1, 1})) {
            area += recti_area(rect);
            render_settle_done(s, width, height, rect, ROW_COST);
        }
        TEST_ASSERT_EQUAL_INT(width * height, area);
        TEST_ASSERT_EQUAL_INT(s->columns * s->rows, render_settle_refined(s));
    }
    render_settle_release(&grid);
}

typedef struct {
    render_context_t c[CONTEXTS];
    render_settings_t settings;
    render_view_t view;
    uint16_t picture[CONTEXTS][W * H];
    r3d_texture_t texture;
    uint8_t texels[TEX_BYTES];
    r3d_mesh_texturing_t texturing;
    int16_t positions[CARD_CORNERS][3];
    r3d_lit_cluster_t clusters[2];
    r3d_lit_node_t nodes[3];
    r3d_instance_t instances[CONTEXTS][RASTER_RIG_QUADS];
    uint32_t lod[CONTEXTS][R3D_LOD_STATE_WORDS(CARD_GROUPS)];

    r3d_curve_t* curve;
#ifndef ESP_PLATFORM
    checkpoint_t saved;
    uint16_t replay[W * H];
#endif
} fixture_t;

static fixture_t* f;
static const box3f_t change_at_eye = {{0, 0, FAR_EYE_Z}, {0, 0, FAR_EYE_Z}};

/* Keep view construction off the stack while frame() draws. */
static __attribute__((noinline)) void
set_view(float eye_x, float eye_z) {
    fixture_camera_t camera = raster_rig_camera;
    camera.eye.z = eye_z;
    camera.eye.x = eye_x;
    f->view = render_view_fixture_at(&camera, (viewport_t){W, H, 0});
}

static void
cleanup(void) {
#ifndef ESP_PLATFORM
    clock_fake_reset();
#endif
    render_settle_release(&grid);
    if (f != NULL) {
#ifndef ESP_PLATFORM
        checkpoint_clear(&f->saved);
#endif
        for (int k = 0; k < CONTEXTS; k++) {
            render_context_release(&f->c[k]);
        }
        free(f->curve);
        free(f);
        f = NULL;
    }
    raster_rig_release();
}

static void
level_card(r3d_quad_t* card, bool coarse_near) {
    static const uint16_t triangles[][3] = {{0, 1, 2}, {0, 2, 3}, {0, 1, 2}};
    static const r3d_lit_cluster_lod_t levels[] = {{R3D_LOD_NONE, 0}, {0, R3D_LOD_NONE}};
    static const r3d_lit_lod_group_t groups[] = {
        {{{0, 0, CARD_Z}, CARD_GROUP_RADIUS}, CARD_ERROR, CARD_FINE_TRIANGLES - CARD_COARSE_TRIANGLES},
    };
    f->clusters[0] = card->cluster;
    f->clusters[1] = card->cluster;
    f->clusters[1].triangle_first = CARD_FINE_TRIANGLES;
    f->clusters[1].triangle_count = CARD_COARSE_TRIANGLES;
    f->nodes[0] = (r3d_lit_node_t){card->node.bounds, 1, 2, false};
    f->nodes[1] = card->node;
    f->nodes[2] = (r3d_lit_node_t){card->node.bounds, 1, 1, true};
    memcpy(f->positions, card->mesh.positions, sizeof f->positions);
    if (coarse_near) {
        f->clusters[1].bounds.lo.z = CARD_FINE_Z;
        f->nodes[2].bounds.lo.z = CARD_FINE_Z;
    } else {
        f->positions[CARD_FINE_CORNER][2] = CARD_FINE_Z;
        f->clusters[0].bounds.lo.z = CARD_FINE_Z;
        f->nodes[1].bounds.lo.z = CARD_FINE_Z;
    }
    f->nodes[0].bounds.lo.z = CARD_FINE_Z;
    card->mesh.positions = (const int16_t (*)[3])f->positions;
    card->mesh.triangles = triangles;
    card->mesh.triangle_count = CARD_FINE_TRIANGLES + CARD_COARSE_TRIANGLES;
    card->mesh.clusters = f->clusters;
    card->mesh.cluster_count = sizeof levels / sizeof levels[0];
    card->mesh.nodes = f->nodes;
    card->mesh.node_count = sizeof f->nodes / sizeof f->nodes[0];
    card->mesh.cluster_lod = levels;
    card->mesh.lod_groups = groups;
    card->mesh.lod_group_count = CARD_GROUPS;
    card->mesh.lod_error_least = CARD_ERROR;
    r3d_lit_mesh_find_levels(&card->mesh);
}

static void
texture_wall(r3d_lit_mesh_t* mesh) {
    static const int16_t uvs[4][2] = {{0, 0}, {TEX_UV_SPAN, 0}, {TEX_UV_SPAN, TEX_UV_SPAN}, {0, TEX_UV_SPAN}};
    static const uint8_t material[1][R3D_TEXTURE_CHARTS] = {{0, R3D_TEXTURE_NONE}};
    static const int32_t shift[1] = {0};
    static const uint8_t codes[1] = {TEX_BOTH_TRIANGLES};
    for (int i = 0; i < TEX_BYTES; i++) {
        f->texels[i] = (uint8_t)((i % 2 == 0) ? TEX_CHECKER_EVEN : TEX_CHECKER_ODD);
    }
    f->texture = (r3d_texture_t){.format = R3D_TEXTURE_INDEX4, .size_log2 = TEX_LOG2, .levels = TEX_LEVELS};
    for (int i = 0; i < TEX_LEVELS; i++) {
        f->texture.texels[i] = f->texels;
    }
    for (int light = 0; light < R3D_TEXTURE_LIGHT_LEVELS; light++) {
        for (int color = 0; color < R3D_TEXTURE_COLOURS; color++) {
            f->texture.colormap[light][color] = color % 2 == 0 ? RGB565_RED_MASK : RGB565_GREEN_MASK;
        }
    }
    f->texturing = (r3d_mesh_texturing_t){uvs, material, shift, codes, &f->texture, 1, 4, 1, 2, 4};
    mesh->texturing = &f->texturing;
}

static __attribute__((noinline)) raster_rig_t*
fixture(int budget, bool levels, bool coarse_near) {
    static const uint8_t gradient[4][3] = {{32, 80, 96}, {128, 112, 48}, {224, 160, 144}, {48, 96, 80}};
    raster_rig_t* r = raster_rig_open(raster_rig_wall_and_card, RASTER_RIG_QUADS, 1U << CARD, W, H, 0);
    suite_set_test_cleanup(cleanup);
#ifndef ESP_PLATFORM
    clock_fake_set(0);
#endif
    f = calloc(1, sizeof(*f));
    TEST_ASSERT_NOT_NULL(f);
    set_view(raster_rig_camera.eye.x, FAR_EYE_Z);
    texture_wall(&r->quad[0].mesh);
    r->quad[CARD].mesh.colors = gradient;
    r->model[CARD] = mat4f_identity();
    f->settings = RENDER_SETTINGS_DEFAULT;
    f->settings.settle = (render_settle_settings_t){budget, HOLD};
    f->settings.small_fill = SMALL_FILL_FAST_DITHER;
    f->settings.texture.far_level = 1;
    if (levels) {
        level_card(&r->quad[CARD], coarse_near);
        const render_settings_t quality = render_settle_quality(&f->settings);
        f->settings.texture = quality.texture;
        f->settings.small_fill = quality.small_fill;
        f->settings.lod.blend = RENDER_LOD_BLEND_ON;
        f->settings.lod.triangle_budget = r->quad[0].mesh.triangle_count + CARD_FINE_TRIANGLES;
    } else {
        f->settings.lod.pick_every = 1;
    }
    for (int k = 0; k < CONTEXTS; k++) {
        f->c[k] = RENDER_CONTEXT_DEFAULT;
        render_context_set_scale(&f->c[k], 100);
        render_settings_t settings = k == 1 ? render_settle_quality(&f->settings) : f->settings;
        if (levels) {
            memcpy(f->instances[k], r->instance, sizeof r->instance);
            f->instances[k][CARD].lod_coarse = f->lod[k];
        }
        if (k > 0) {
            settings.partial_redraw = k == LIVE;
            settings.settle.frame_us = 0;
        }
        render_context_set_settings(&f->c[k], &settings);
    }
    return r;
}

static void
pin_learned(void) {
    /* A held frame plans its tiles from the cost a rect taught it, measured in
     * wall time, which QEMU or a busy board stretches: plan at a known one.
     * An unmeasured cost stays 0, so a rect that taught nothing still fails. */
    if (f->c[0].settle.tile_us != 0) {
        f->c[0].settle.tile_us = ROW_COST << RENDER_SETTLE_COST_FRAC_BITS;
    }
    /* QEMU or a busy board moves each context's learned core split: hold
     * the settled one's apart from the live one's, as timing can. */
    f->c[0].split.cull_offset = UNEVEN_CULL_OFFSET;
    f->c[LIVE].split.cull_offset = EVEN_CULL_OFFSET;
}

static render_context_frame_t
frame(raster_rig_t* r, const box3f_t* changed, int count) {
    pin_learned();
    render_context_set_changed(&f->c[0], changed, count);
    render_context_set_changed(&f->c[LIVE], changed, count);
    for (int k = 0; k < CONTEXTS; k++) {
        const r3d_instance_t* instances = r->quad[CARD].mesh.lod_group_count > 0 ? f->instances[k] : r->instance;
        TEST_ASSERT_TRUE(render_context_draw(&f->c[k], instances, RASTER_RIG_QUADS, &f->view, 0));
        (void)render_context_compose(&f->c[k], f->picture[k], NULL, NULL);
    }
    return render_context_frame(&f->c[0]);
}

static __attribute__((noinline)) void
assert_picture(int oracle) {
    TEST_ASSERT_EQUAL_MEMORY(f->picture[oracle], f->picture[0], sizeof f->picture[0]);
}

static __attribute__((noinline)) bool
assert_band_depth(int first, int end, float live_near) {
    raster_t* oracle = &f->c[1].raster;
    *raster_carve(oracle).depth_near = live_near;
    raster_draw_culled(oracle, &f->view);
    const uint16_t* expected = raster_depth(oracle);
    const int offset = first * W;
    const size_t pixels = (size_t)(end - first) * W;
    TEST_ASSERT_EQUAL_MEMORY(expected + offset, raster_depth(&f->c[0].raster) + offset, pixels * sizeof(*expected));
    bool clamped = false;
    for (int j = offset; j < end * W; j++) {
        clamped |= expected[j] == R3D_DEPTH_NEAREST;
    }
    return clamped;
}

static raster_rig_t*
settle_held(int budget, bool levels, bool coarse_near) {
    raster_rig_t* r = fixture(budget, levels, coarse_near);
    (void)frame(r, NULL, -1);
    TEST_ASSERT_NOT_EQUAL(0, memcmp(f->picture[1], f->picture[LIVE], sizeof f->picture[0]));
    for (int i = 1; i < HOLD; i++) {
        TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
        assert_picture(LIVE);
    }
    const float live_near = raster_depth_near(&f->c[LIVE].raster);
    int card_rows = 0;
    bool clamped = false;
    if (levels) {
        TEST_ASSERT_TRUE(bits32_any(f->lod[LIVE], BITS32_WORDS(CARD_GROUPS)));
        const float finest_near = raster_depth_near(&f->c[1].raster);
        TEST_ASSERT_TRUE(coarse_near ? finest_near > live_near : finest_near < live_near);
    }
    const int rounds = budget == 1 ? TILE_ROWS : 2;
    for (int i = 0; i < rounds; i++) {
        const render_context_frame_t out = frame(r, NULL, 0);
        TEST_ASSERT_FALSE(out.unchanged);
        const int row = TILE_ROWS / 2 + (i % 2 == 0 ? i / 2 : -(i + 1) / 2);
        const int first = row * RASTER_TILE;
        const int end = (row + 1) * RASTER_TILE;
        TEST_ASSERT_EQUAL_INT(budget != 1 && i == 1 ? H : end - first, out.settled_rows);
        if (budget == 1 || i == 0) {
            TEST_ASSERT_EQUAL_INT(first, f->c[0].raster.first_row);
            TEST_ASSERT_EQUAL_INT(end, f->c[0].raster.end_row);
        }
        if (budget == 1) {
            TEST_ASSERT_EQUAL_MEMORY(&f->picture[1][first * W], &f->picture[0][first * W],
                                     (end - first) * W * sizeof(uint16_t));
        }
        TEST_ASSERT_EQUAL_FLOAT(live_near, raster_depth_near(&f->c[0].raster));
        if (levels && budget == 1) {
            const size_t bytes = (end - first) * W * sizeof(uint16_t);
            const int offset = first * W;
            card_rows += memcmp(f->picture[1] + offset, f->picture[LIVE] + offset, bytes) != 0;
            clamped |= assert_band_depth(first, end, live_near);
        }
        TEST_ASSERT_TRUE(render_settings_equal(&f->c[0].drawn_settings, &f->c[0].partial.settings));
    }
    if (levels && budget == 1) {
        TEST_ASSERT_GREATER_THAN_INT(1, card_rows);
        TEST_ASSERT_EQUAL(!coarse_near, clamped);
    }
    assert_picture(1);
    const render_context_frame_t after = frame(r, NULL, 0);
    TEST_ASSERT_TRUE(after.unchanged);
    TEST_ASSERT_EQUAL_INT(0, after.settled_rows);
    assert_picture(1);
    return r;
}

static void
test_a_held_picture_samples_one_tile_row_before_spending_a_large_budget(void) {
    settle_held(RENDER_SETTLE_FRAME_US_MAX, false, false);
}

static void
test_a_tiny_budget_refines_one_tile_row_each_frame(void) {
    settle_held(1, false, false);
}

static void
test_held_lod_refines_to_the_full_finest_picture(void) {
    settle_held(RENDER_SETTLE_FRAME_US_MAX, true, false);
}

static void
test_each_lod_tile_row_matches_the_same_finest_picture(void) {
    settle_held(1, true, false);
}

static void
test_lod_tile_rows_keep_the_nearer_live_fit(void) {
    settle_held(1, true, true);
}

static void
assert_live_lod(void) {
    TEST_ASSERT_EQUAL_MEMORY(f->lod[LIVE], f->lod[0], sizeof f->lod[0]);
    TEST_ASSERT_EQUAL_UINT32(f->c[LIVE].raster.pick_round, f->c[0].raster.pick_round);
    TEST_ASSERT_EQUAL_FLOAT(raster_depth_near(&f->c[LIVE].raster), raster_depth_near(&f->c[0].raster));
    TEST_ASSERT_EQUAL_INT(f->c[LIVE].frame.stats.triangles, f->c[0].frame.stats.triangles);
    TEST_ASSERT_EQUAL_INT(f->c[LIVE].frame.stats.clusters, f->c[0].frame.stats.clusters);
    const r3d_lod_steer_t* live = &f->c[LIVE].steer;
    const r3d_lod_steer_t* settled = &f->c[0].steer;
    TEST_ASSERT_EQUAL_FLOAT(live->tolerance_px, settled->tolerance_px);
    TEST_ASSERT_EQUAL_FLOAT(live->picked_tolerance_px, settled->picked_tolerance_px);
    TEST_ASSERT_EQUAL_INT(live->picked_coverage_permille, settled->picked_coverage_permille);
    TEST_ASSERT_EQUAL_INT(live->bin, settled->bin);
    /* Each context learns its own core split from its own timings, so a
     * triangle may count in either core's half: steering reads their sum. */
    for (int b = 0; b < R3D_LOD_BINS; b++) {
        TEST_ASSERT_EQUAL_INT32(live->halves[0].saves[b] + live->halves[1].saves[b],
                                settled->halves[0].saves[b] + settled->halves[1].saves[b]);
    }
    TEST_ASSERT_EQUAL_INT32(live->halves[0].finest + live->halves[1].finest,
                            settled->halves[0].finest + settled->halves[1].finest);
    TEST_ASSERT_EQUAL_FLOAT(live->halves[0].unit, settled->halves[0].unit);
    TEST_ASSERT_EQUAL_INT64(live->drawn, settled->drawn);
    TEST_ASSERT_EQUAL_INT(live->frames, settled->frames);
    TEST_ASSERT_EQUAL(live->settled, settled->settled);
}

static void
test_lod_settle_leaves_live_picks_and_steering_untouched(void) {
    raster_rig_t* r = fixture(1, true, false);
    (void)frame(r, NULL, -1);
    TEST_ASSERT_TRUE(bits32_any(f->lod[0], BITS32_WORDS(CARD_GROUPS)));
    for (int i = 0; i < HOLD + RENDER_SETTLE_RUNS; i++) {
        assert_live_lod();
        (void)frame(r, NULL, 0);
    }
    assert_live_lod();
    set_view(SLIDE, raster_rig_camera.eye.z);
    (void)frame(r, NULL, 0);
    assert_live_lod();
    assert_picture(LIVE);
}

static void
test_live_pick_round_advances_only_when_picks_run(void) {
    const int budgets[] = {0, 1};
    for (size_t b = 0; b < sizeof budgets / sizeof budgets[0]; b++) {
        for (int partial = 0; partial <= 1; partial++) {
            raster_rig_t* r = fixture(budgets[b], false, false);
            render_settings_t settings = f->c[0].settings;
            settings.partial_redraw = partial != 0;
            render_context_set_settings(&f->c[0], &settings);
            for (int i = 0; i <= HOLD; i++) {
                const uint32_t before = f->c[0].raster.pick_round;
                const render_context_frame_t out = frame(r, NULL, i == 0 ? -1 : 0);
                const bool settle = partial && budgets[b] > 0 && i == HOLD;
                TEST_ASSERT_EQUAL_UINT32(before + (i == 0 || !partial), f->c[0].raster.pick_round);
                TEST_ASSERT_EQUAL_INT(settle ? RASTER_TILE : 0, out.settled_rows);
                TEST_ASSERT_EQUAL(partial && i > 0 && !settle, out.unchanged);
            }
            cleanup();
        }
    }
}

static void
test_moving_after_settle_takes_the_next_spread_pick(void) {
    raster_rig_t* r = fixture(1, true, false);
    for (int i = 0; i < CONTEXTS; i += LIVE) {
        render_settings_t settings = f->c[i].settings;
        settings.lod.tolerance_px = MOVE_TOLERANCE;
        settings.lod.hysteresis_px = 0.0F;
        settings.lod.blend = RENDER_LOD_BLEND_SWITCH;
        settings.lod.triangle_budget = 0;
        settings.lod.pick_every = SPREAD_PICKS;
        render_context_set_settings(&f->c[i], &settings);
    }
    for (int i = 0; i < CONTEXTS; i++) {
        const r3d_instance_t wall = f->instances[i][0];
        f->instances[i][0] = f->instances[i][CARD];
        f->instances[i][CARD] = wall;
    }
    (void)frame(r, NULL, -1);
    const uint32_t held_cut = f->lod[0][0];
    TEST_ASSERT_TRUE(bits32_any(f->lod[0], BITS32_WORDS(CARD_GROUPS)));
    for (int i = 0; i < HOLD + RENDER_SETTLE_RUNS; i++) {
        (void)frame(r, NULL, 0);
    }
    assert_picture(1);
    for (int i = 0; i < FOLLOWUP_FRAMES; i++) {
        set_view(raster_rig_camera.eye.x + (i + 1) * SLIDE, CLOSE_EYE_Z);
        TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
        TEST_ASSERT_NOT_EQUAL(held_cut, f->lod[0][0]);
        assert_live_lod();
        assert_picture(LIVE);
    }
}

static void
test_refines_coarse_or_blended_settings_with_refined_textures(void) {
    const render_settings_t defaults = RENDER_SETTINGS_DEFAULT;
    render_settings_t settings = render_settle_quality(&defaults);
    TEST_ASSERT_FALSE(render_settle_refines(&settings));
    settings.lod.tolerance_px = defaults.lod.tolerance_px;
    TEST_ASSERT_TRUE(render_settle_refines(&settings));
    settings.lod.tolerance_px = 0.0F;
    settings.lod.blend = RENDER_LOD_BLEND_ON;
    TEST_ASSERT_TRUE(render_settle_refines(&settings));
    settings.lod.blend = RENDER_LOD_BLEND_SWITCH;
    settings.lod.triangle_budget = CARD_FINE_TRIANGLES;
    TEST_ASSERT_TRUE(render_settle_refines(&settings));
}

static box3f_t
slide(raster_rig_t* r, int i) {
    const box3f_t was = r3d_lit_mesh_world_bounds(&r->quad[CARD].mesh, &r->model[CARD]);
    transformf_t pose = transformf_identity();
    transformf_set_position(&pose, (vec3f_t){i % 2 == 0 ? SLIDE : -SLIDE, 0, 0});
    r->model[CARD] = transformf_compute_matrix(&pose);
    return box3f_union(was, r3d_lit_mesh_world_bounds(&r->quad[CARD].mesh, &r->model[CARD]));
}

/* Whether tile (x, y) meets one of the live reference's rects. */
static bool
tile_live(int x, int y) {
    const raster_t* raster = &f->c[LIVE].raster;
    const recti_t tile = TILES(x, y, x + 1, y + 1);
    for (int k = 0; k < raster->rect_count; k++) {
        if (!recti_is_empty(recti_intersect(tile, raster->rects[k]))) {
            return true;
        }
    }
    return false;
}

/* Each tile is the live picture's where the live reference redrew it, else
 * the refined one's, and some live tile borders a refined one. */
static void
assert_partial_redraw_tiles(bool levels) {
    TEST_ASSERT_GREATER_THAN_INT(0, f->c[LIVE].raster.rect_count);
    bool seam = false;
    int live_tiles = 0;
    for (int y = 0; y < TILE_ROWS; y++) {
        for (int x = 0; x < TILE_COLUMNS; x++) {
            const bool draws_live = tile_live(x, y);
            seam |= (x > 0 && draws_live != tile_live(x - 1, y)) || (y > 0 && draws_live != tile_live(x, y - 1));
            live_tiles += draws_live;
            TEST_ASSERT_EQUAL(!draws_live, f->c[0].settle.refined[(y * TILE_COLUMNS) + x]);
            const uint16_t* expected = f->picture[draws_live ? LIVE : 1];
            for (int row = y * RASTER_TILE; row < (y + 1) * RASTER_TILE; row++) {
                const int at = (row * W) + (x * RASTER_TILE);
                TEST_ASSERT_EQUAL_MEMORY(&expected[at], &f->picture[0][at], RASTER_TILE * sizeof(uint16_t));
            }
        }
    }
    if (levels) {
        TEST_ASSERT_TRUE(seam);
    }
    TEST_ASSERT_GREATER_THAN_INT(0, live_tiles);
    TEST_ASSERT_LESS_THAN_INT(TILE_COLUMNS * TILE_ROWS, live_tiles);
}

/* Not inlined: its frame stays off the chain of the test above settle_held. Slide the card for frame `i`
 * and check that only the changed rows draw live, the same rows as the live reference. */
static __attribute__((noinline)) void
assert_a_slide_redraws_only_changed_rows(raster_rig_t* r, int i, bool levels) {
    box3f_t changed = slide(r, i);
    if (levels) {
        changed.hi.y += CHANGE_ABOVE_CARD;
    }
    const render_context_frame_t out = frame(r, &changed, 1);
    const int first = render_context_rows_first(&f->c[LIVE]);
    const int end = render_context_rows_end(&f->c[LIVE]);
    TEST_ASSERT_LESS_THAN_INT(H, end - first);
    TEST_ASSERT_EQUAL_INT(first, out.rows_first);
    TEST_ASSERT_EQUAL_INT(end, out.rows_end);
    if (levels) {
        assert_picture(LIVE);
        TEST_ASSERT_EQUAL_MEMORY(raster_depth(&f->c[LIVE].raster), raster_depth(&f->c[0].raster), sizeof f->picture[0]);
    }
    assert_partial_redraw_tiles(levels);
}

/* A card idling on a still camera, from the first frame: within the hold and
 * RENDER_SETTLE_RUNS frames every tile it leaves alone refines, those in its
 * rows included, and its own tiles stay live. */
static void
test_an_idling_box_leaves_every_other_tile_settled(void) {
    raster_rig_t* r = fixture(RENDER_SETTLE_FRAME_US_MAX, false, false);
    (void)frame(r, NULL, -1);
    for (int i = 0; i < HOLD + RENDER_SETTLE_RUNS; i++) {
        const box3f_t changed = slide(r, i);
        (void)frame(r, &changed, 1);
    }
    assert_partial_redraw_tiles(false);
}

/* With RASTER_RECTS_MAX live rects, a refined rect has no room beside them:
 * the frame composes every column of the rows both span. */
static void
test_a_refine_beside_full_live_rects_composes_every_column(void) {
    /* Rig units between points: each a rect of its own at the rig camera. */
    static const float POINT_X = 120.0F;
    static const float POINT_Y = 60.0F;
    raster_rig_t* r = fixture(RENDER_SETTLE_FRAME_US_MAX, false, false);
    set_view(raster_rig_camera.eye.x, raster_rig_camera.eye.z);
    box3f_t points[RASTER_RECTS_MAX];
    for (int k = 0; k < RASTER_RECTS_MAX; k++) {
        points[k] =
            box3f_from_point((vec3f_t){(float)((k % 2 * 2) - 1) * POINT_X, (float)((k / 2 * 2) - 1) * POINT_Y, 0});
    }
    (void)frame(r, NULL, -1);
    render_context_frame_t out = {0};
    for (int i = 0; i < HOLD && out.settled_rows == 0; i++) {
        out = frame(r, points, RASTER_RECTS_MAX);
    }
    TEST_ASSERT_EQUAL_INT(RASTER_RECTS_MAX, f->c[LIVE].raster.rect_count);
    TEST_ASSERT_GREATER_THAN_INT(0, out.settled_rows);
    TEST_ASSERT_EQUAL_INT(0, f->c[0].raster.rect_count);
    recti_t rects[RASTER_RECTS_MAX];
    TEST_ASSERT_EQUAL_INT(1, render_context_rects(&f->c[0], rects));
    TEST_ASSERT_EQUAL_INT(0, rects[0].x);
    TEST_ASSERT_EQUAL_INT(f->c[0].raster.destination_width, rects[0].w);
    TEST_ASSERT_LESS_OR_EQUAL_INT(f->c[0].settle_rect.y, rects[0].y);
}

static void
test_changed_rows_stay_live_and_partial_redraw_survives_settling(void) {
    for (int levels = 0; levels <= 1; levels++) {
        raster_rig_t* r = settle_held(RENDER_SETTLE_FRAME_US_MAX, levels != 0, false);
        for (int i = 0; i < HOLD + RENDER_SETTLE_RUNS; i++) {
            assert_a_slide_redraws_only_changed_rows(r, i, levels != 0);
        }
        cleanup();
    }
}

static void
test_full_live_redraw_refines_no_tile(void) {
    raster_rig_t* r = fixture(1, false, false);
    (void)frame(r, NULL, -1);
    for (int i = 1; i < HOLD; i++) {
        TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
    }
    TEST_ASSERT_EQUAL_INT(RASTER_TILE, frame(r, NULL, 0).settled_rows);
    const render_context_frame_t out = frame(r, &change_at_eye, 1);
    TEST_ASSERT_EQUAL_INT(0, out.rows_first);
    TEST_ASSERT_EQUAL_INT(H, out.rows_end);
    TEST_ASSERT_EQUAL_INT(0, out.settled_rows);
    assert_picture(LIVE);
}

static void
test_a_moved_camera_cancels_and_restarts_the_hold(void) {
    for (int fully_settled = 0; fully_settled <= 1; fully_settled++) {
        raster_rig_t* r = fixture(RENDER_SETTLE_FRAME_US_MAX, false, false);
        (void)frame(r, NULL, -1);
        for (int i = 1; i < HOLD; i++) {
            TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
            assert_picture(LIVE);
        }
        TEST_ASSERT_EQUAL_INT(RASTER_TILE, frame(r, NULL, 0).settled_rows);
        TEST_ASSERT_TRUE(f->c[0].settle.refined[(TILE_ROWS / 2) * TILE_COLUMNS]);
        TEST_ASSERT_FALSE(f->c[0].settle.refined[0]);
        if (fully_settled) {
            TEST_ASSERT_EQUAL_INT(H, frame(r, NULL, 0).settled_rows);
            assert_picture(1);
        }
        set_view(SLIDE, FAR_EYE_Z);
        for (int i = 0; i < HOLD; i++) {
            TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
            assert_picture(LIVE);
        }
        TEST_ASSERT_EQUAL_INT(H, frame(r, NULL, 0).settled_rows);
        assert_picture(1);
        cleanup();
    }
}

/* A line across the card, just in front of it, drawn as a curve at the live tolerance. */
static void
curve_on_card(raster_rig_t* r) {
    static const curve_line_t line = {-CURVE_HALF, -CURVE_HALF,  CURVE_HALF,     CURVE_HALF,
                                      CURVE_Z,     CURVE_RADIUS, RGB565_RED_MASK};
    f->curve = r3d_curve_lines(&line, 1);
    TEST_ASSERT_NOT_NULL(f->curve);
    r->quad[CARD].mesh.curves = f->curve;
    r->quad[CARD].mesh.curve_count = 1;
    for (int k = 0; k < CONTEXTS; k++) {
        render_settings_t settings = *render_context_settings(&f->c[k]);
        settings.curves = true;
        render_context_set_settings(&f->c[k], &settings);
    }
}

/* A held camera over a scene whose runner still moves (its rows change every
 * frame) settles once: no frame redraws every row, and once the quiet tiles
 * are refined no frame refines again. */
static void
assert_hold_settles_once(raster_rig_t* r) {
    static const box3f_t runner = {{-40.0F, 30.0F, -100.0F}, {-40.0F, 40.0F, -100.0F}};
    int last_refine = -1;
    for (int i = 0; i < HOLD + (2 * RENDER_SETTLE_RUNS); i++) {
        const render_context_frame_t out = frame(r, &runner, 1);
        if (i > 0) {
            TEST_ASSERT_FALSE(raster_drew_every_row(&f->c[0].raster));
        }
        last_refine = out.settled_rows > 0 ? i : last_refine;
    }
    TEST_ASSERT_GREATER_OR_EQUAL_INT(HOLD - 1, last_refine);
    TEST_ASSERT_LESS_THAN_INT(HOLD + RENDER_SETTLE_RUNS, last_refine);
    TEST_ASSERT_TRUE(f->c[0].settle.refined[(TILE_COLUMNS * TILE_ROWS) - 1]);
}

/* A run (the camera moving), its end (held while the runner idles) and the
 * wrap to the start (a cut), with a curve on screen: each hold settles once. */
static void
test_curves_settle_once_through_a_run_its_end_and_a_wrap(void) {
    raster_rig_t* r = fixture(RENDER_SETTLE_FRAME_US_MAX, false, false);
    curve_on_card(r);
    for (int i = 0; i < RUN_FRAMES; i++) {
        set_view(SLIDE * (float)i, FAR_EYE_Z);
        TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, -1).settled_rows);
    }
    TEST_ASSERT_GREATER_THAN_INT(0, f->c[0].frame.stats.triangles);
    assert_hold_settles_once(r);
    set_view(raster_rig_camera.eye.x, FAR_EYE_Z);
    TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, -1).settled_rows);
    assert_hold_settles_once(r);
}

static void
test_disabled_and_already_refined_settings_never_settle(void) {
    raster_rig_t* r = fixture(RENDER_SETTLE_FRAME_US_MAX, false, false);
    (void)frame(r, NULL, -1);
    for (int i = 0; i < HOLD + 1; i++) {
        (void)frame(r, NULL, 0);
    }
    assert_picture(1);
    f->settings.settle.frame_us = 0;
    render_context_set_settings(&f->c[0], &f->settings);
    for (int i = 0; i < HOLD + RENDER_SETTLE_RUNS; i++) {
        TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
    }
    assert_picture(LIVE);
    f->settings.settle.frame_us = RENDER_SETTLE_FRAME_US_MAX;
    render_context_set_settings(&f->c[0], &f->settings);
    for (int i = 0; i < HOLD; i++) {
        TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
    }
    TEST_ASSERT_EQUAL_INT(H, frame(r, NULL, 0).settled_rows);
    assert_picture(1);
    f->settings = render_settle_quality(&f->settings);
    render_context_set_settings(&f->c[0], &f->settings);
    for (int i = 0; i < HOLD + RENDER_SETTLE_RUNS; i++) {
        TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
    }
    assert_picture(1);
}

#ifndef ESP_PLATFORM
static void
restore_picture(void) {
    TEST_ASSERT_TRUE(checkpoint_validate(&f->saved));
    TEST_ASSERT_TRUE(render_context_checkpoint_prepare(&f->saved, &f->c[0]));
    TEST_ASSERT_TRUE(checkpoint_restore(&f->saved));
}

static void
test_checkpoint_before_settle_keeps_the_allocation_blank(void) {
    raster_rig_t* r = fixture(1, false, false);
    render_context_t* c = &f->c[0];
    (void)frame(r, NULL, -1);
    TEST_ASSERT_NULL(c->settle.live_at);
    render_context_checkpoint_capture(&f->saved, c);
    (void)frame(r, NULL, 0);
    uint16_t* allocation = c->settle.live_at;
    TEST_ASSERT_NOT_NULL(allocation);
    for (int restores = 0; restores < 2; restores++) {
        restore_picture();
        TEST_ASSERT_EQUAL_PTR(allocation, c->settle.live_at);
        TEST_ASSERT_TRUE(c->settle.blank);
        TEST_ASSERT_EQUAL_INT(0, frame(r, NULL, 0).settled_rows);
    }
}

static void
test_checkpoint_replays_the_next_refined_tiles_and_picture(void) {
    raster_rig_t* r = fixture(1, false, false);
    render_context_t* c = &f->c[0];
    (void)frame(r, NULL, -1);
    for (int i = 0; i < HOLD; i++) {
        (void)frame(r, NULL, 0);
    }
    TEST_ASSERT_EQUAL_INT(TILE_COLUMNS, render_settle_refined(&c->settle));
    render_context_checkpoint_capture(&f->saved, c);
    CHECKPOINT_CAPTURE(&f->saved, f->picture[0]);
    TEST_ASSERT_EQUAL_INT(RASTER_TILE, frame(r, NULL, 0).settled_rows);
    const recti_t next = c->settle_rect;
    memcpy(f->replay, f->picture[0], sizeof f->replay);
    (void)frame(r, &change_at_eye, 1);
    restore_picture();
    TEST_ASSERT_EQUAL_INT(TILE_COLUMNS, render_settle_refined(&c->settle));
    TEST_ASSERT_EQUAL_INT(RASTER_TILE, frame(r, NULL, 0).settled_rows);
    assert_rect(next, c->settle_rect);
    TEST_ASSERT_EQUAL_MEMORY(f->replay, f->picture[0], sizeof f->replay);
}

static void
test_checkpoint_after_grid_growth_uses_the_larger_allocation(void) {
    raster_rig_t* r = fixture(1, false, false);
    render_context_t* c = &f->c[0];
    render_context_set_scale(c, RENDER_CONTEXT_DEFAULT_SCALE_PERCENT);
    (void)frame(r, NULL, -1);
    (void)frame(r, NULL, 0);
    TEST_ASSERT_NOT_NULL(c->settle.live_at);
    render_context_checkpoint_capture(&f->saved, c);
    render_context_set_scale(c, 100);
    (void)frame(r, NULL, -1);
    (void)frame(r, NULL, 0);
    TEST_ASSERT_EQUAL_INT(TILE_COLUMNS * TILE_ROWS, c->settle.capacity);
    uint16_t* allocation = c->settle.live_at;
    for (int restores = 0; restores < 2; restores++) {
        restore_picture();
        TEST_ASSERT_EQUAL_INT(1, render_settle_quiet(&c->settle, 0));
        TEST_ASSERT_EQUAL_PTR(allocation, c->settle.live_at);
        TEST_ASSERT_EQUAL_INT(TILE_COLUMNS * TILE_ROWS, c->settle.capacity);
        (void)frame(r, NULL, 0);
    }
}

static void
test_dynamic_resolution_settles_at_the_top_without_pricing_refinement(void) {
    static const resolution_step_t steps[] = {{W, H}, {W / 2, H / 2}};
    raster_rig_t* r = fixture(RENDER_SETTLE_FRAME_US_MAX, false, false);
    const resolution_config_t config = resolution_config(steps, 2, 2, RENDER_SETTLE_FRAME_US_MAX);
    render_context_t* c = &f->c[0];
    render_context_set_dynamic_resolution(c, &config, NULL, 1);
    TEST_ASSERT_EQUAL_UINT32(0, c->raster.pick_round);
    (void)frame(r, NULL, 0);
    TEST_ASSERT_EQUAL_UINT32(1, c->raster.pick_round);
    for (int i = 1; i < HOLD + 1; i++) {
        (void)frame(r, NULL, 0);
    }
    const int32_t live_us = 1;
    const int32_t over_us = config.budget_us + 1;
    /* Presentation, live draw, settle draw, then compose. */
    const int64_t settle_only[] = {0, 0, live_us, live_us, live_us + over_us, live_us + over_us, live_us + over_us};
    clock_fake_script(settle_only, sizeof settle_only / sizeof settle_only[0]);
    const render_context_frame_t refined = frame(r, NULL, 0);
    TEST_ASSERT_TRUE(c->still_judged);
    TEST_ASSERT_EQUAL_INT(0, refined.step);
    TEST_ASSERT_GREATER_THAN_INT(0, refined.settled_rows);
    TEST_ASSERT_EQUAL_INT(over_us, refined.settle_us);
    TEST_ASSERT_EQUAL_INT(live_us, refined.draw_us);
    TEST_ASSERT_FALSE(c->still_over);

    /* A held frame that only refines composes settled rows: that compose is not judged. */
    const int64_t refine_free[] = {0, 0, live_us};
    clock_fake_script(refine_free, sizeof refine_free / sizeof refine_free[0]);
    pin_learned();
    render_context_set_changed(c, NULL, 0);
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, RASTER_RIG_QUADS, &f->view, 0));
    const int64_t settled_compose[] = {live_us, live_us + over_us};
    clock_fake_script(settled_compose, sizeof settled_compose / sizeof settled_compose[0]);
    (void)render_context_compose(c, f->picture[0], NULL, NULL);
    const render_context_frame_t composed = render_context_frame(c);
    TEST_ASSERT_GREATER_THAN_INT(0, composed.settled_rows);
    TEST_ASSERT_EQUAL_INT(0, composed.settle_us);
    TEST_ASSERT_EQUAL_INT(over_us, composed.upscale_us);
    TEST_ASSERT_FALSE(c->still_over);

    const int64_t live_only[] = {0, 0, over_us, over_us, over_us};
    clock_fake_script(live_only, sizeof live_only / sizeof live_only[0]);
    const uint32_t before = c->raster.pick_round;
    const render_context_frame_t over = frame(r, &change_at_eye, 1);
    TEST_ASSERT_EQUAL_UINT32(before + 1, c->raster.pick_round);
    TEST_ASSERT_TRUE(c->still_judged);
    TEST_ASSERT_EQUAL_INT(over_us, over.draw_us);
    TEST_ASSERT_EQUAL_INT(0, over.settle_us);
    TEST_ASSERT_TRUE(c->still_over);
}

/* The fake clock's step between two frames. */
#define HANDED_BACK_TICK 1

/* Context [0] alone draws and composes frame `i` at the fake clock, the card
 * idling: slid to one side or the other. */
static void
idle_frame(raster_rig_t* r, int i) {
    const box3f_t changed = slide(r, i);
    render_context_set_changed(&f->c[0], &changed, 1);
    TEST_ASSERT_TRUE(render_context_draw(&f->c[0], r->instance, RASTER_RIG_QUADS, &f->view, 0));
    (void)render_context_compose(&f->c[0], f->picture[0], NULL, NULL);
}

/* A held view under dynamic resolution between a full and a half step, the
 * card idling, handed back by a held frame over the budget. Returns the
 * clock at that frame: each later frame is HANDED_BACK_TICK on. */
static int64_t
hand_back(raster_rig_t* r, const resolution_model_t* model) {
    static const resolution_step_t steps[] = {{W, H}, {W / 2, H / 2}};
    render_context_t* c = &f->c[0];
    const resolution_config_t config = resolution_config(steps, 2, 2, RENDER_SETTLE_FRAME_US_MAX);
    render_context_set_dynamic_resolution(c, &config, model, 1);
    clock_fake_set(HANDED_BACK_TICK);
    idle_frame(r, 0);
    clock_fake_set(2 * HANDED_BACK_TICK);
    idle_frame(r, 1); /* held: the top, whole, not judged */
    const int64_t now_us = 3 * HANDED_BACK_TICK;
    const int64_t over_us = now_us + config.budget_us + 1;
    /* Presentation, live draw, then compose. */
    const int64_t over_budget[] = {now_us, now_us, over_us, over_us, over_us};
    clock_fake_script(over_budget, sizeof over_budget / sizeof over_budget[0]);
    idle_frame(r, 2);
    TEST_ASSERT_TRUE(c->still_over);
    return over_us;
}

/* A held frame over the budget hands the view back to dynamic resolution;
 * with the card idling on, the view still redraws only the card's tiles and
 * the quiet ones refine. */
static void
test_a_held_view_handed_back_keeps_partial_redraw_and_settle(void) {
    raster_rig_t* r = fixture(RENDER_SETTLE_FRAME_US_MAX, false, false);
    render_context_t* c = &f->c[0];
    const int64_t over_us = hand_back(r, NULL);
    int width = c->raster.width;
    int partial = 0;
    int steps_changed = 0;
    for (int i = 0; i < HOLD + RENDER_SETTLE_RUNS; i++) {
        clock_fake_set(over_us + ((i + 1) * HANDED_BACK_TICK));
        idle_frame(r, i);
        /* The first frame at a step the policy chose redraws every row. */
        if (c->raster.width == width) {
            TEST_ASSERT_GREATER_THAN_INT(0, c->raster.rect_count);
            partial++;
        }
        steps_changed += c->raster.width != width;
        width = c->raster.width;
    }
    TEST_ASSERT_GREATER_THAN_INT(HOLD, partial);
    /* Down once for the frame over budget, up once on cheap partial frames: a
     * whole frame at the top teaches nothing, so it never steps back down. */
    TEST_ASSERT_LESS_OR_EQUAL_INT(2, steps_changed);
    TEST_ASSERT_EQUAL_INT(W, c->raster.width);
    TEST_ASSERT_TRUE(c->still_over); /* still the policy's */
    TEST_ASSERT_GREATER_THAN_INT(0, render_settle_refined(&c->settle));
}

/* Handed back under the predictor, a held view's frames are partial: the
 * model, whose features are a whole frame's, learns nothing from them. */
static void
test_a_handed_back_view_teaches_the_predictor_nothing(void) {
    /* Every step fits, at a price a measured frame would move the model off. */
    static const resolution_model_t priced_model = {.base_us = ROW_COST};
    raster_rig_t* r = fixture(RENDER_SETTLE_FRAME_US_MAX, false, false);
    render_context_t* c = &f->c[0];
    const int64_t over_us = hand_back(r, &priced_model);
    const float scale = c->predict.scale;
    const float offset_us = c->predict.offset_us;
    for (int i = 0; i < HOLD + RENDER_SETTLE_RUNS; i++) {
        clock_fake_set(over_us + ((i + 1) * HANDED_BACK_TICK));
        idle_frame(r, i);
    }
    TEST_ASSERT_TRUE(c->still_over);
    TEST_ASSERT_EQUAL_FLOAT(scale, c->predict.scale);
    TEST_ASSERT_EQUAL_FLOAT(offset_us, c->predict.offset_us);
}
#endif

void
run_render_settle_suite(void) {
    RUN_TEST(test_middle_out_and_one_tile_row_despite_a_tiny_budget);
    RUN_TEST(test_quiet_saturates_and_live_rects_reset_their_tiles);
    RUN_TEST(test_rects_go_around_a_live_box);
    RUN_TEST(test_cost_learns_and_a_rect_grows_within_its_budget);
    RUN_TEST(test_a_tall_picture_refines_within_its_runs);
    RUN_TEST(test_short_and_uneven_sizes_cover_each_tile);
    RUN_TEST(test_a_held_picture_samples_one_tile_row_before_spending_a_large_budget);
    RUN_TEST(test_a_tiny_budget_refines_one_tile_row_each_frame);
    RUN_TEST(test_held_lod_refines_to_the_full_finest_picture);
    RUN_TEST(test_each_lod_tile_row_matches_the_same_finest_picture);
    RUN_TEST(test_lod_tile_rows_keep_the_nearer_live_fit);
    RUN_TEST(test_lod_settle_leaves_live_picks_and_steering_untouched);
    RUN_TEST(test_refines_coarse_or_blended_settings_with_refined_textures);
    RUN_TEST(test_live_pick_round_advances_only_when_picks_run);
    RUN_TEST(test_moving_after_settle_takes_the_next_spread_pick);
    RUN_TEST(test_an_idling_box_leaves_every_other_tile_settled);
    RUN_TEST(test_a_refine_beside_full_live_rects_composes_every_column);
    RUN_TEST(test_changed_rows_stay_live_and_partial_redraw_survives_settling);
    RUN_TEST(test_full_live_redraw_refines_no_tile);
    RUN_TEST(test_a_moved_camera_cancels_and_restarts_the_hold);
    RUN_TEST(test_disabled_and_already_refined_settings_never_settle);
    RUN_TEST(test_curves_settle_once_through_a_run_its_end_and_a_wrap);
#ifndef ESP_PLATFORM
    RUN_TEST(test_checkpoint_before_settle_keeps_the_allocation_blank);
    RUN_TEST(test_checkpoint_replays_the_next_refined_tiles_and_picture);
    RUN_TEST(test_checkpoint_after_grid_growth_uses_the_larger_allocation);
    RUN_TEST(test_dynamic_resolution_settles_at_the_top_without_pricing_refinement);
    RUN_TEST(test_a_held_view_handed_back_keeps_partial_redraw_and_settle);
    RUN_TEST(test_a_handed_back_view_teaches_the_predictor_nothing);
#endif
}

SUITE_REGISTER(run_render_settle_suite);
