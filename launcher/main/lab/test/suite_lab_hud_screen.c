/*
 * Portable suite: the HUD's layout and fade, read from the face frame the
 * REAL lab_hud_screen_draw() builds. The host renders of the HUD are
 * unpinned (the scene under it is float), so these are what pin it. Over a
 * held expanded picture, a reading that changes one digit dirties only that
 * digit's glyph and its outline.
 */

#include <string.h>
#include "suites.h"
#include "unity.h"

#include "asset/asset_store.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "gfx/present/gfx_test.h"
#include "lab/ui/lab_hud_screen.h"
#include "ui/layout/ui_transform.h"
#include "ui/ui.h"
#include "ui_probe.h"

#define HUD_TITLE       "Sponza"
#define HUD_STATUS_LONG "12859 tris, 42 meshlets"
#define HUD_FADE        128
#define HUD_FPS_LOW     1.0F
#define HUD_FPS_HIGH    999.9F

/* Portrait: the narrower canvas, where the title meets the corner rows. */
static void
hud_frame(const lab_hud_screen_state_t* state) {
    ui_init();
    ui_set_transform(ui_transform_quarter_turn(0, GFX_WIDTH, GFX_HEIGHT));
    ui_begin(NULL);
    lab_hud_screen_draw(state);
    ui_end_for_bands(UI_NO_BACKGROUND);
}

static recti_t
drawn(const char* s) {
    recti_t r = recti_empty();
    TEST_ASSERT_TRUE_MESSAGE(ui_probe_text(s, &r), s);
    return r;
}

#ifndef DEVICE_BUILD
/* Two readings one digit apart, that digit's index in the line and the line it ends as. */
#define HUD_FPS_BEFORE     30.1F
#define HUD_FPS_AFTER      30.2F
#define HUD_FPS_DIGIT      4
#define HUD_FPS_AFTER_TEXT " 30.2 fps"

/* Rows the scene rewrites under the HUD in a frame where it moves. */
static const recti_t SCENE_ROWS = {0, GFX_HEIGHT / 2, GFX_WIDTH, GFX_HEIGHT / 4};

/* One HUD frame over an expanded picture that rewrote `scene` (none when
 * empty), keeping the UI's history of the frames before. */
static void
expanded_hud_frame(float fps, recti_t scene) {
    gfx_expand_frame(false, &scene, recti_is_empty(scene) ? 0 : 1);
    ui_set_transform(ui_transform_quarter_turn(0, GFX_WIDTH, GFX_HEIGHT));
    ui_begin(NULL);
    lab_hud_screen_draw(&(lab_hud_screen_state_t){.fps_value = fps, .scene_title = HUD_TITLE});
    ui_end_for_bands(UI_NO_BACKGROUND);
}

/* `r` grown by the HUD text's halo each way. */
static recti_t
outlined(recti_t r) {
    return (recti_t){r.x - UI_TEXT_HALO_PX, r.y - UI_TEXT_HALO_PX, r.w + (2 * UI_TEXT_HALO_PX),
                     r.h + (2 * UI_TEXT_HALO_PX)};
}

/* From a HUD reading HUD_FPS_BEFORE, one frame at HUD_FPS_AFTER over a
 * scene that rewrote `scene`: the dirt is that digit's glyph and outline
 * and the scene's rows, not the rows of the line or its band. */
static void
assert_one_digit_change(recti_t scene) {
    TEST_ASSERT_TRUE(gfx_init());
    ui_init();
    TEST_ASSERT_NOT_NULL(gfx_half_picture());
    expanded_hud_frame(HUD_FPS_BEFORE, recti_empty());
    gfx_present();
    expanded_hud_frame(HUD_FPS_BEFORE, recti_empty());
    TEST_ASSERT_FALSE_MESSAGE(gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT), "an unchanged HUD dirtied the panel");
    gfx_present();

    expanded_hud_frame(HUD_FPS_AFTER, scene);
    const recti_t line = drawn(HUD_FPS_AFTER_TEXT);
    const int glyph_w = line.w / (int)strlen(HUD_FPS_AFTER_TEXT);
    const recti_t digit = outlined((recti_t){line.x + (HUD_FPS_DIGIT * glyph_w), line.y, glyph_w, line.h});
    gfx_dirty_leaves_t every;
    memset(every.rows, UINT8_MAX, sizeof every.rows);
    gfx_dirty_leaves_t expected = {0};
    gfx_dirty_leaves_add(&expected, &every, digit);
    gfx_dirty_leaves_add(&expected, &every, scene);
    gfx_dirty_leaves_t got;
    gfx_dirty_leaves(&got);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(expected.rows, got.rows, GFX_DIRTY_LEAF_ROWS);
    gfx_present();
    gfx_reset_for_test();
}

static void
test_one_digit_change_dirties_only_its_glyph(void) {
    assert_one_digit_change(recti_empty());
}

/* The same in a frame where the scene moves and rewrites rows elsewhere. */
static void
test_one_digit_change_over_a_moving_scene_dirties_only_its_glyph(void) {
    assert_one_digit_change(SCENE_ROWS);
}
#endif

/* The status line sits under the fps line, and is absent without a status. */
static void
test_status_stacks_under_fps(void) {
    hud_frame(&(lab_hud_screen_state_t){.fps_value = HUD_FPS_LOW, .scene_title = HUD_TITLE, .status = HUD_STATUS_LONG});
    const recti_t fps = drawn("  1.0 fps");
    const recti_t status = drawn(HUD_STATUS_LONG);
    TEST_ASSERT_EQUAL_INT(fps.x, status.x);
    TEST_ASSERT_GREATER_THAN_INT(recti_bottom(fps), status.y);

    hud_frame(&(lab_hud_screen_state_t){.fps_value = HUD_FPS_LOW, .scene_title = HUD_TITLE});
    recti_t none;
    TEST_ASSERT_FALSE(ui_probe_text(HUD_STATUS_LONG, &none));
}

/* The title is centred, keeps its row as the fps reading changes, and drops
 * below a status line that reaches it. */
static void
test_title_row_follows_corner_boxes(void) {
    hud_frame(
        &(lab_hud_screen_state_t){.fps_value = HUD_FPS_LOW, .scene_title = HUD_TITLE, .scene_title_alpha = UINT8_MAX});
    const recti_t low = drawn(HUD_TITLE);
    TEST_ASSERT_INT_WITHIN(1, (ui_width() - low.w) / 2, low.x);

    hud_frame(
        &(lab_hud_screen_state_t){.fps_value = HUD_FPS_HIGH, .scene_title = HUD_TITLE, .scene_title_alpha = UINT8_MAX});
    TEST_ASSERT_EQUAL_INT(low.y, drawn(HUD_TITLE).y);

    hud_frame(&(lab_hud_screen_state_t){
        .fps_value = HUD_FPS_LOW, .scene_title = HUD_TITLE, .scene_title_alpha = UINT8_MAX, .status = HUD_STATUS_LONG});
    TEST_ASSERT_GREATER_THAN_INT(recti_bottom(drawn(HUD_STATUS_LONG)), drawn(HUD_TITLE).y);
}

/* Alpha fades the title's ink alone; 0 draws no title. */
static void
test_title_fades_alone(void) {
    hud_frame(
        &(lab_hud_screen_state_t){.fps_value = HUD_FPS_LOW, .scene_title = HUD_TITLE, .scene_title_alpha = HUD_FADE});
    TEST_ASSERT_EQUAL_INT(HUD_FADE, ui_probe_text_alpha(HUD_TITLE));
    TEST_ASSERT_EQUAL_INT(UINT8_MAX, ui_probe_text_alpha("  1.0 fps"));

    hud_frame(&(lab_hud_screen_state_t){.fps_value = HUD_FPS_LOW, .scene_title = HUD_TITLE});
    TEST_ASSERT_EQUAL_INT(-1, ui_probe_text_alpha(HUD_TITLE));
}

void
run_lab_hud_screen_suite(void) {
    RUN_TEST(test_status_stacks_under_fps);
    RUN_TEST(test_title_row_follows_corner_boxes);
    RUN_TEST(test_title_fades_alone);
#ifndef DEVICE_BUILD
    RUN_TEST(test_one_digit_change_dirties_only_its_glyph);
    RUN_TEST(test_one_digit_change_over_a_moving_scene_dirties_only_its_glyph);
#endif
}

SUITE_REGISTER(run_lab_hud_screen_suite);
SUITE_READS(run_lab_hud_screen_suite, ASSET_ENGINE_PACK);
