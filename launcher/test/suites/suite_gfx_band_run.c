/* Host tests for gfx's transient-picture loop over the live gfx build. */

#include "suites.h"
#include "unity.h"

#include <stdlib.h>

#include "gfx/gfx.h"
#include "gfx/present/gfx_debug.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "gfx/present/gfx_test.h"
#include "gfx/present/modes/band/gfx_band_run.h"
#include "testkit/cleanup.h"

typedef struct {
    int draw_calls;
    int overlay_calls;
    int capacity;
    int* row0;
    int* row1;
} band_probe_t;

static band_probe_t* probe;

static void
fixture(void) {
#ifndef DEVICE_BUILD
    if (gfx_mode_current()->width == 0) {
        TEST_ASSERT_TRUE(gfx_init());
    }
    suite_set_test_cleanup(gfx_reset_for_test);
#endif
#if CONFIG_LAUNCHER_DEVELOPMENT
    gfx_set_debug_overlay(false);
    gfx_set_leaf_overlay(false);
#endif
    probe = NULL;
}

static band_probe_t*
probe_new(void) {
    const gfx_mode_t* const mode = gfx_mode_current();
    const int capacity = mode->layout == GFX_LAYOUT_BANDS ? mode->height / mode->band_height : 0;
    const size_t allocation_capacity = capacity > 0 ? (size_t)capacity : 1;
    band_probe_t* const state = calloc(1, sizeof(*state));
    TEST_ASSERT_NOT_NULL(state);
    state->row0 = calloc(allocation_capacity, sizeof(*state->row0));
    state->row1 = calloc(allocation_capacity, sizeof(*state->row1));
    TEST_ASSERT_NOT_NULL(state->row0);
    TEST_ASSERT_NOT_NULL(state->row1);
    state->capacity = capacity;
    return state;
}

static void
probe_free(band_probe_t* state) {
    free(state->row1);
    free(state->row0);
    free(state);
}

static void
draw(int row0, int row1, gfx_color_t* target) {
    TEST_ASSERT_TRUE(probe->draw_calls < probe->capacity);
    probe->row0[probe->draw_calls] = row0;
    probe->row1[probe->draw_calls++] = row1;
    target[0] = 0x1111;
}

static void
overlay(int row0, int row1) {
    TEST_ASSERT_TRUE(probe->overlay_calls < probe->capacity);
    probe->row0[probe->overlay_calls] = row0;
    probe->row1[probe->overlay_calls++] = row1;
}

static void
enter_bands(void) {
    const gfx_mode_request_t request = {.layout = GFX_LAYOUT_BANDS};
    TEST_ASSERT_EQUAL_INT(GFX_LAYOUT_BANDS, gfx_mode_enter(&request)->layout);
}

static void
test_dirty_bands_are_drawn_then_overlaid_and_submitted(void) {
    fixture();
    enter_bands();

    TEST_ASSERT_EQUAL_INT(GFX_READBACK_PENDING, gfx_readback_begin());
    probe = probe_new();
    gfx_band_run(draw, NULL);
    probe_free(probe);

    probe = probe_new();
    gfx_mark_dirty(0, 2 * GFX_BAND_HEIGHT, 1, 1);
    gfx_band_run(draw, overlay);
    TEST_ASSERT_EQUAL_INT(1, probe->draw_calls);
    TEST_ASSERT_EQUAL_INT(1, probe->overlay_calls);
    TEST_ASSERT_EQUAL_INT(2 * GFX_BAND_HEIGHT, probe->row0[0]);
    TEST_ASSERT_EQUAL_INT(3 * GFX_BAND_HEIGHT, probe->row1[0]);

    gfx_color_t* const row = malloc(GFX_WIDTH * sizeof *row);
    TEST_ASSERT_NOT_NULL(row);
    gfx_read_panel_row(2 * GFX_BAND_HEIGHT, row);
    TEST_ASSERT_EQUAL_HEX16(0x1111, row[0]);

    probe_free(probe);
    gfx_readback_end();
    gfx_mode_exit();
    free(row);
}

static void
test_full_dirty_frame_covers_every_row_once_in_order(void) {
    fixture();
    enter_bands();

    probe = probe_new();
    gfx_band_run(draw, NULL);
    TEST_ASSERT_EQUAL_INT(probe->capacity, probe->draw_calls);
    for (int i = 0; i < probe->capacity; i++) {
        TEST_ASSERT_EQUAL_INT(i * GFX_BAND_HEIGHT, probe->row0[i]);
        TEST_ASSERT_EQUAL_INT((i + 1) * GFX_BAND_HEIGHT, probe->row1[i]);
    }

    probe_free(probe);
    gfx_mode_exit();
}

#if CONFIG_LAUNCHER_DEVELOPMENT
/* Runs one frame; returns how many bands it drew and the panel's first pixel. */
static int
run_frame(gfx_color_t* first_pixel) {
    probe = probe_new();
    gfx_band_run(draw, NULL);
    const int drawn = probe->draw_calls;
    probe_free(probe);
    gfx_color_t* const row = malloc(GFX_WIDTH * sizeof *row);
    TEST_ASSERT_NOT_NULL(row);
    gfx_read_panel_row(0, row);
    *first_pixel = row[0];
    free(row);
    return drawn;
}

static void
test_overlay_switched_off_redraws_bordered_bands_bare_once(void) {
    fixture();
    enter_bands();
    const int bands = gfx_mode_current()->height / GFX_BAND_HEIGHT;
    TEST_ASSERT_EQUAL_INT(GFX_READBACK_PENDING, gfx_readback_begin());

    gfx_color_t bordered, bare, quiet;
    gfx_set_debug_overlay(true);
    const int bordered_bands = run_frame(&bordered);
    gfx_set_debug_overlay(false);
    const int bare_bands = run_frame(&bare);
    const int quiet_bands = run_frame(&quiet);
    gfx_readback_end();
    gfx_mode_exit();

    TEST_ASSERT_EQUAL_INT(bands, bordered_bands);
    TEST_ASSERT_NOT_EQUAL_HEX16(0x1111, bordered);
    TEST_ASSERT_EQUAL_INT_MESSAGE(bands, bare_bands, "a bordered band was not drawn again");
    TEST_ASSERT_EQUAL_HEX16_MESSAGE(0x1111, bare, "the band went out with its border again");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, quiet_bands, "a bare band was drawn again");
}
#endif

static void
test_non_band_mode_returns_before_the_loop(void) {
    fixture();
    const gfx_mode_request_t request = {
        .layout = GFX_LAYOUT_INDEXED,
        .index_grid_w = 1,
        .index_grid_h = 1,
        .cell_size = 1,
    };
    TEST_ASSERT_EQUAL_INT(GFX_LAYOUT_INDEXED, gfx_mode_enter(&request)->layout);

    probe = probe_new();
    gfx_band_run(draw, overlay);
    TEST_ASSERT_EQUAL_INT(0, probe->draw_calls);
    TEST_ASSERT_EQUAL_INT(0, probe->overlay_calls);

    probe_free(probe);
    gfx_mode_exit();
}

void
run_gfx_band_run_suite(void) {
    RUN_TEST(test_dirty_bands_are_drawn_then_overlaid_and_submitted);
    RUN_TEST(test_full_dirty_frame_covers_every_row_once_in_order);
#if CONFIG_LAUNCHER_DEVELOPMENT
    RUN_TEST(test_overlay_switched_off_redraws_bordered_bands_bare_once);
#endif
    RUN_TEST(test_non_band_mode_returns_before_the_loop);
}

SUITE_REGISTER(run_gfx_band_run_suite);
