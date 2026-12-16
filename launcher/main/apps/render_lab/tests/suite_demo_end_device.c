/* Device suite: the finger on render_lab's scenes. In every kind of scene a
 * swipe pauses it on the frame shown and orbits, and a double tap lets it go
 * on. Once the capybara-in-Sponza run has ended the picture settles
 * (render/settle refines its quiet tiles); a drag turns the camera and
 * nothing settles while it moves; let go, the camera comes to rest and the
 * picture settles again; a double tap runs the demo again from its start. */
#include "suites.h"

#ifdef DEVICE_BUILD

#include "testkit/cleanup.h"
#include "unity.h"

#include "apps/render_lab/capybara_sponza/scene_capybara_sponza.h"
#include "apps/render_lab/herd/scene_herd.h"
#include "apps/render_lab/render_lab.h"
#include "apps/render_lab/scene_baked.h"
#include "core/tune.h"
#include "esp_log.h"
#include "gfx/gfx.h"
#include "lab/test/lab_test.h"
#include "render/context/render_context.h"
#include "scene/camera/camera.h"
#include "scene/director/director.h"
#include "scene/scene_internal.h"
#include "scene/transform/transform.h"

#define DRAG_PX      30
#define DRAG_FRAMES  4
#define CENTRE_X     (GFX_WIDTH / 2)
#define CENTRE_Y     (GFX_HEIGHT / 2)
/* A drag's fling comes to rest well within this (ORBIT_MOTION_COAST_REST). */
#define REST_MS      6000U
#define POSE_EPSILON 1.0E-3F
/* How long a scene plays before the finger lands. */
#define PLAYED_MS    320U

static const char* const TAG = "demo_end";

static lab_test_t saved;

static void
release_fixture(void) {
    lab_test_exit(&saved);
}

/* The finger, static so no frame of the test's holds it under the render's
 * deep chain. */
static input_t touch;

/* One frame with the finger at `x` on the centre row, landed at the centre. */
static __attribute__((noinline)) void
finger_frame(bool pressed, bool down, bool released, int x) {
    touch = (input_t){0};
    touch.pressed = pressed;
    touch.down = down;
    touch.released = released;
    touch.press = (vec2i_t){CENTRE_X, CENTRE_Y};
    touch.point = (vec2i_t){x, CENTRE_Y};
    (void)lab_test_frame(false, &touch);
}

static void
idle(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += LAB_TEST_FRAME_MS) {
        (void)lab_test_frame(false, NULL);
    }
}

static void
tap(void) {
    finger_frame(true, true, false, CENTRE_X);
    finger_frame(false, false, true, CENTRE_X);
}

/* Whether the last frame refined settle tiles: only a held camera's does. */
static bool
settled(void) {
    return render_context_frame(render_context_main()).settled_rows > 0;
}

/* Frames for `ms` with no finger; how many of them settled. */
static int
idle_settling(uint32_t ms) {
    int settling = 0;
    for (uint32_t t = 0; t < ms; t += LAB_TEST_FRAME_MS) {
        (void)lab_test_frame(false, NULL);
        settling += settled();
    }
    return settling;
}

/* Puts the run a frame from its end and lets it go on. */
static __attribute__((noinline)) void
play_to_the_end(void) {
    const uint32_t duration_ms = lab_path_duration_ms(&render_lab);
    TEST_ASSERT_GREATER_THAN_UINT32(0, duration_ms);
    TEST_ASSERT_TRUE(lab_seek_path(&render_lab, duration_ms - LAB_TEST_FRAME_MS));
    lab_play_path(&render_lab);
}

/* Out of line, as are the helpers above: the camera's transform copy stays
 * off the test's own frame, which sits under the render's deep chain. */
static __attribute__((noinline)) vec3f_t
eye(void) {
    return transform_local(camera_active()).position;
}

static __attribute__((noinline)) void
expect_eye(vec3f_t expected) {
    const vec3f_t at = eye();
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, expected.x, at.x);
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, expected.y, at.y);
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, expected.z, at.z);
}

/* Lands at the centre and drags right DRAG_PX a frame for DRAG_FRAMES, then lets go. */
static __attribute__((noinline)) void
drag(void) {
    finger_frame(true, true, false, CENTRE_X);
    for (int i = 1; i <= DRAG_FRAMES; i++) {
        finger_frame(false, true, false, CENTRE_X + (i * DRAG_PX));
    }
    finger_frame(false, false, true, CENTRE_X + (DRAG_FRAMES * DRAG_PX));
}

typedef struct {
    vec3f_t eye;
    uint32_t path_ms;
    uint32_t clip_ms;
} moment_t;

/* How far along its clip the scene's animated subject is, time owed to a pose
 * not yet due included; 0 for a scene that animates none. */
static uint32_t
clip_ms(entity_t subject) {
    scene_row_t row;
    const scene_t* scene = scene_entity_row(subject, &row);
    if (scene == NULL || scene->animators[row].layer.current.clip == ANIM_LAYER_CLIP_NONE) {
        return 0;
    }
    return scene->animators[row].layer.current.playhead.t_ms + scene->animators[row].owed_ms;
}

static __attribute__((noinline)) moment_t
moment(void) {
    const lab_path_t path = lab_current(&render_lab)->path();
    const entity_t director = camera_director(path.entity);
    return (moment_t){eye(), handle_is_none(director) ? path.at_ms : director_time_ms(director), clip_ms(path.entity)};
}

/* A swipe stops the scene on the frame shown and turns the camera; it stays
 * stopped while the fling runs out and through a second swipe, and a double
 * tap lets it go on from that moment. */
static void
swipe_pauses_until_a_double_tap(const char* key) {
    lab_test_enter(&saved, &render_lab, key);
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, partial_redraw), 1));
    idle(PLAYED_MS);
    const moment_t shown = moment();
    drag();
    const moment_t paused = moment();
    idle(REST_MS);
    const moment_t turned = moment();
    /* a path or a clip: every scene here has one */
    const uint32_t landed_ms = shown.path_ms > 0 ? paused.path_ms - shown.path_ms : paused.clip_ms - shown.clip_ms;
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(LAB_TEST_FRAME_MS, landed_ms, "only the frame the finger landed on played");
    TEST_ASSERT_FALSE_MESSAGE(shown.eye.x == turned.eye.x && shown.eye.z == turned.eye.z, "the swipe turned it");
    drag();
    idle(REST_MS);
    const moment_t again = moment();
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(paused.path_ms, again.path_ms, "the path stands still");
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(paused.clip_ms, again.clip_ms, "the clip stands still");
    TEST_ASSERT_FALSE_MESSAGE(turned.eye.x == again.eye.x && turned.eye.z == again.eye.z, "a second swipe turns it on");

    tap();
    tap();
    const moment_t on = moment();
    const uint32_t went_on_ms = shown.path_ms > 0 ? on.path_ms - again.path_ms : on.clip_ms - again.clip_ms;
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(LAB_TEST_FRAME_MS, went_on_ms, "a double tap goes on from that moment");
    ESP_LOGI(TAG, "%s: paused at path %lu clip %lu ms, went on to %lu and %lu", key, (unsigned long)again.path_ms,
             (unsigned long)again.clip_ms, (unsigned long)on.path_ms, (unsigned long)on.clip_ms);
}

static void
test_a_swipe_pauses_bistro(void) {
    swipe_pauses_until_a_double_tap(scene_bistro.key);
}

static void
test_a_swipe_pauses_sponza(void) {
    swipe_pauses_until_a_double_tap(scene_sponza.key);
}

static void
test_a_swipe_pauses_the_capybara_run(void) {
    swipe_pauses_until_a_double_tap(scene_capybara_sponza.key);
}

static void
test_a_swipe_pauses_the_capybara(void) {
    swipe_pauses_until_a_double_tap(scene_capybara.key);
}

static void
test_a_swipe_pauses_the_herd(void) {
    swipe_pauses_until_a_double_tap(scene_herd[0].key);
}

static void
test_the_ended_demo_orbits_settles_and_replays(void) {
    lab_test_enter(&saved, &render_lab, scene_capybara_sponza.key);
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, partial_redraw), 1));
    idle(LAB_TEST_FRAME_MS);
    const vec3f_t start = eye();

    play_to_the_end();
    idle(2 * LAB_TEST_FRAME_MS);
    TEST_ASSERT_TRUE_MESSAGE(lab_path_ended(&render_lab), "the run has ended");
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, idle_settling(REST_MS), "the ended demo settles");
    const vec3f_t ended_at = eye();

    finger_frame(true, true, false, CENTRE_X);
    for (int i = 1; i <= DRAG_FRAMES; i++) {
        finger_frame(false, true, false, CENTRE_X + (i * DRAG_PX));
        TEST_ASSERT_FALSE_MESSAGE(eye().x == ended_at.x && eye().z == ended_at.z, "the drag turned the camera");
        TEST_ASSERT_FALSE_MESSAGE(settled(), "nothing settles while the drag moves the camera");
    }
    finger_frame(false, false, true, CENTRE_X + (DRAG_FRAMES * DRAG_PX));
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, idle_settling(REST_MS), "let go, the picture settles again");
    TEST_ASSERT_TRUE_MESSAGE(lab_path_ended(&render_lab), "a drag never replays");

    tap();
    tap();
    TEST_ASSERT_FALSE_MESSAGE(lab_path_ended(&render_lab), "a double tap runs the demo again");
    idle(LAB_TEST_FRAME_MS);
    expect_eye(start);
}

void
run_demo_end_device_suite(void) {
    RUN_TEST(test_a_swipe_pauses_bistro);
    RUN_TEST(test_a_swipe_pauses_sponza);
    RUN_TEST(test_a_swipe_pauses_the_capybara_run);
    RUN_TEST(test_a_swipe_pauses_the_capybara);
    RUN_TEST(test_a_swipe_pauses_the_herd);
    RUN_TEST(test_the_ended_demo_orbits_settles_and_replays);
}

#endif /* DEVICE_BUILD */

SUITE_DEVICE_ONLY(run_demo_end_device_suite, "drives render_lab's scenes and partial redraw on the panel");
