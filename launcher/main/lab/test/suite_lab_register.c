/*
 * Portable suite: what LAB_REGISTER() and LAB_APP_CALLBACKS() give an app.
 * Each app_t callback reaches its own lab step, so a scene sees enter, frame,
 * update and exit in the slot it was called through, and the console word
 * comes back in capitals as the reply tag. A path with its own seek
 * (lab_path_t.seek) gives the lab its length, takes a seek wrapped to it, and
 * gets "pose <ms>" and "pose play" instead of an animator. The BOOT menu
 * hands the lab's settings rows the scene showing. A frame with no HUD and no
 * menu leaves the UI alone.
 */

#include "suites.h"
#include "unity.h"

#include "app/app.h"
#include "input/input.h"
#include "lab/lab.h"
#include "ui/ui.h"

#define FRAME_DT_MS  16
#define UPDATE_DT_MS 33
#define PATH_MS      18000U
#define LATER_MS     5000U

typedef struct {
    int enters;
    int frames;
    int updates;
    int exits;
    uint32_t frame_dt_ms;
    uint32_t update_dt_ms;
    int seeks;
    uint32_t seek_ms;
    int plays;
    int settings;
    const lab_scene_t* settings_showing;
} calls_t;

static calls_t calls;

static void
probe_enter(const lab_scene_t* self) {
    (void)self;
    calls.enters++;
}

static void
probe_frame(uint32_t dt_ms) {
    calls.frames++;
    calls.frame_dt_ms = dt_ms;
}

static void
probe_update(uint32_t dt_ms) {
    calls.updates++;
    calls.update_dt_ms = dt_ms;
}

static void
probe_exit(void) {
    calls.exits++;
}

static bool
probe_seek(uint32_t t_ms) {
    calls.seeks++;
    calls.seek_ms = t_ms;
    return true;
}

static void
probe_play(void) {
    calls.plays++;
}

static lab_path_t
probe_path(void) {
    return (lab_path_t){
        .scene = ENTITY_NONE, .entity = ENTITY_NONE, .seek = probe_seek, .play = probe_play, .duration_ms = PATH_MS};
}

static const lab_scene_t probe_scene = {
    .key = "probe",
    .family = "Probe",
    .name = "Probe",
    .enter = probe_enter,
    .frame = probe_frame,
    .update = probe_update,
    .exit = probe_exit,
    .path = probe_path,
};

static const lab_scene_t* const probe_scenes[] = {&probe_scene};

static void
probe_settings(const lab_scene_t* showing, int width) {
    (void)width;
    calls.settings++;
    calls.settings_showing = showing;
}

LAB_VIEW(probe_view, "lab_register_probe");
static lab_t probe_lab = {
    .view = &probe_view,
    .console_word = "probe",
    .scenes = probe_scenes,
    .scene_count = 1,
    .hooks = {.settings = probe_settings},
};
LAB_REGISTER(probe_lab);
static const app_t probe_app = {.name = "Probe Lab", LAB_APP_CALLBACKS(probe_lab)};

/* Each callback lands in its own step, once, with the time it was given. */
static void
test_each_callback_reaches_its_own_step(void) {
    const input_t input = {0};
    calls = (calls_t){0};

    probe_app.enter();
    TEST_ASSERT_EQUAL_INT(1, calls.enters);
    TEST_ASSERT_EQUAL_INT(0, calls.frames + calls.updates + calls.exits);

    probe_app.update(UPDATE_DT_MS, &input);
    TEST_ASSERT_EQUAL_INT(1, calls.updates);
    TEST_ASSERT_EQUAL_INT(0, calls.frames);
    TEST_ASSERT_EQUAL_UINT32(UPDATE_DT_MS, calls.update_dt_ms);

    probe_app.frame(FRAME_DT_MS, &input);
    TEST_ASSERT_EQUAL_INT(1, calls.frames);
    TEST_ASSERT_EQUAL_INT(1, calls.updates);
    TEST_ASSERT_EQUAL_UINT32(FRAME_DT_MS, calls.frame_dt_ms);

    probe_app.exit();
    TEST_ASSERT_EQUAL_INT(1, calls.exits);
    TEST_ASSERT_EQUAL_INT(1, calls.enters);
}

/* Registration, before any entry, sets the capitalised reply tag. */
static void
test_registration_sets_the_reply_tag(void) {
    TEST_ASSERT_EQUAL_STRING("PROBE", lab_reply_tag(&probe_lab));
}

static void
test_a_seek_path_has_its_own_length(void) {
    TEST_ASSERT_EQUAL_UINT32(PATH_MS, lab_path_duration_ms(&probe_lab));
}

static void
test_a_seek_wraps_to_the_path_and_reaches_the_scene(void) {
    calls = (calls_t){0};
    TEST_ASSERT_TRUE(lab_seek_path(&probe_lab, PATH_MS + LATER_MS));
    TEST_ASSERT_EQUAL_INT(1, calls.seeks);
    TEST_ASSERT_EQUAL_UINT32(LATER_MS, calls.seek_ms);
}

static void
test_pose_and_play_reach_the_scene(void) {
    calls = (calls_t){0};
    TEST_ASSERT_TRUE(lab_console(&probe_lab, "pose 5000"));
    TEST_ASSERT_EQUAL_INT(1, calls.seeks);
    TEST_ASSERT_EQUAL_UINT32(LATER_MS, calls.seek_ms);
    TEST_ASSERT_TRUE(lab_console(&probe_lab, "pose play"));
    TEST_ASSERT_EQUAL_INT(1, calls.plays);
}

/* A key finds its scene's index; a key no scene has finds none. */
static void
test_a_scene_key_finds_its_index_and_an_unknown_one_none(void) {
    TEST_ASSERT_EQUAL_INT(0, lab_scene_index(&probe_lab, "probe"));
    TEST_ASSERT_EQUAL_INT(-1, lab_scene_index(&probe_lab, "no-such-scene"));
}

/* The open menu draws the lab's settings rows for the scene showing; a
 * closed one draws none. */
static void
test_menu_hands_settings_the_showing_scene(void) {
    const input_t idle = {0};
    const input_t boot = {.boot = {.pressed = true}};
    probe_app.enter();
    calls = (calls_t){0};
    probe_app.frame(FRAME_DT_MS, &idle);
    TEST_ASSERT_EQUAL_INT(0, calls.settings);
    probe_app.frame(FRAME_DT_MS, &boot);
    TEST_ASSERT_EQUAL_INT(1, calls.settings);
    TEST_ASSERT_EQUAL_PTR(&probe_scene, calls.settings_showing);
    probe_app.frame(FRAME_DT_MS, &boot);
    TEST_ASSERT_EQUAL_INT(1, calls.settings);
    probe_app.exit();
}

/* Whether a lab frame ran the UI: text clipped before it is counted until the
 * next ui_begin(). */
static bool
frame_runs_the_ui(const input_t* input) {
    ui_begin(NULL);
    ui_screen();
    ui_text((recti_t){0, 0, 1, ui_text_height()}, "clipped");
    TEST_ASSERT_GREATER_THAN_INT(0, ui_clipped_text());
    ui_end(UI_NO_BACKGROUND);
    probe_app.frame(FRAME_DT_MS, input);
    return ui_clipped_text() == 0;
}

/* With the HUD off a frame runs the UI only right after one that showed some,
 * to take it off the picture. */
static void
test_a_frame_with_nothing_to_show_leaves_the_ui_alone(void) {
    const input_t idle = {0};
    const input_t boot = {.boot = {.pressed = true}};
    ui_show_status(false);
    probe_app.enter();
    TEST_ASSERT_TRUE(frame_runs_the_ui(&idle)); /* what showed before the lab */
    TEST_ASSERT_FALSE(frame_runs_the_ui(&idle));

    TEST_ASSERT_TRUE(frame_runs_the_ui(&boot)); /* the menu opens */
    TEST_ASSERT_TRUE(frame_runs_the_ui(&idle));
    TEST_ASSERT_TRUE(frame_runs_the_ui(&boot)); /* it closes, and comes off */
    TEST_ASSERT_FALSE(frame_runs_the_ui(&idle));

    probe_lab.show_hud = true;
    TEST_ASSERT_TRUE(frame_runs_the_ui(&idle));
    TEST_ASSERT_TRUE(frame_runs_the_ui(&idle));
    probe_lab.show_hud = false;
    TEST_ASSERT_TRUE(frame_runs_the_ui(&idle));
    TEST_ASSERT_FALSE(frame_runs_the_ui(&idle));
    probe_app.exit();
}

/* A status strip repaints over the picture, so with one every frame runs the
 * UI. */
static void
test_a_status_strip_runs_the_ui_every_frame(void) {
    const input_t idle = {0};
    ui_show_status(true);
    probe_app.enter();
    TEST_ASSERT_TRUE(frame_runs_the_ui(&idle));
    TEST_ASSERT_TRUE(frame_runs_the_ui(&idle));
    TEST_ASSERT_TRUE(frame_runs_the_ui(&idle));
    probe_app.exit();
    ui_show_status(false);
}

void
run_lab_register_suite(void) {
    RUN_TEST(test_registration_sets_the_reply_tag);
    RUN_TEST(test_each_callback_reaches_its_own_step);
    RUN_TEST(test_a_seek_path_has_its_own_length);
    RUN_TEST(test_a_seek_wraps_to_the_path_and_reaches_the_scene);
    RUN_TEST(test_pose_and_play_reach_the_scene);
    RUN_TEST(test_a_scene_key_finds_its_index_and_an_unknown_one_none);
    RUN_TEST(test_menu_hands_settings_the_showing_scene);
    RUN_TEST(test_a_status_strip_runs_the_ui_every_frame);
    RUN_TEST(test_a_frame_with_nothing_to_show_leaves_the_ui_alone);
}

SUITE_REGISTER(run_lab_register_suite);
