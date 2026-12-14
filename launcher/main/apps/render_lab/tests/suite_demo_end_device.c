/* Device suite: the capybara-in-Sponza demo once its run has ended. The
 * held picture settles (render/settle refines its quiet tiles); a drag turns
 * the camera and nothing settles while it moves; let go, the camera comes to
 * rest and the picture settles again; a double tap runs the demo again from
 * its start. */
#include "suites.h"

#ifdef DEVICE_BUILD

#include "testkit/cleanup.h"
#include "unity.h"

#include "apps/render_lab/capybara_sponza/scene_capybara_sponza.h"
#include "apps/render_lab/render_lab.h"
#include "core/tune.h"
#include "gfx/gfx.h"
#include "input/mapping/orbit_motion_touch.h"
#include "lab/test/lab_test.h"
#include "render/context/render_context.h"
#include "scene/camera/camera.h"
#include "scene/transform/transform.h"

#define DRAG_PX      30
#define DRAG_FRAMES  4
#define CENTRE_X     (GFX_WIDTH / 2)
#define CENTRE_Y     (GFX_HEIGHT / 2)
/* A drag's fling comes to rest well within this (ORBIT_MOTION_COAST_REST). */
#define REST_MS      6000U
#define POSE_EPSILON 1.0E-3F

static lab_test_t saved;

static void
release_fixture(void) {
    lab_test_exit(&saved);
}

static input_t
finger(bool pressed, bool down, bool released, int x) {
    input_t in = {0};
    in.pressed = pressed;
    in.down = down;
    in.released = released;
    in.press = (vec2i_t){CENTRE_X, CENTRE_Y};
    in.point = (vec2i_t){x, CENTRE_Y};
    return in;
}

static void
frame_with(const input_t* input) {
    (void)lab_test_frame(false, input);
}

static void
idle(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += LAB_TEST_FRAME_MS) {
        frame_with(NULL);
    }
}

static void
tap(void) {
    const input_t down = finger(true, true, false, CENTRE_X);
    const input_t up = finger(false, false, true, CENTRE_X);
    frame_with(&down);
    frame_with(&up);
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
        frame_with(NULL);
        settling += settled();
    }
    return settling;
}

static void
expect_eye(vec3f_t expected, vec3f_t at) {
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, expected.x, at.x);
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, expected.y, at.y);
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, expected.z, at.z);
}

static void
test_the_ended_demo_orbits_settles_and_replays(void) {
    lab_test_enter(&saved, &render_lab, scene_capybara_sponza.key);
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, partial_redraw), 1));
    frame_with(NULL);
    const entity_t camera = camera_active();
    const vec3f_t start = transform_local(camera).position;

    const lab_path_t path = scene_capybara_sponza.path();
    TEST_ASSERT_GREATER_THAN_UINT32(0, path.duration_ms);
    TEST_ASSERT_TRUE(path.seek(path.duration_ms - LAB_TEST_FRAME_MS));
    path.play();
    idle(2 * LAB_TEST_FRAME_MS);
    TEST_ASSERT_TRUE_MESSAGE(scene_capybara_sponza.path().ended, "the run has ended");
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, idle_settling(REST_MS), "the ended demo settles");
    const vec3f_t ended_at = transform_local(camera).position;

    const input_t down = finger(true, true, false, CENTRE_X);
    frame_with(&down);
    for (int i = 1; i <= DRAG_FRAMES; i++) {
        const input_t moved = finger(false, true, false, CENTRE_X + (i * DRAG_PX));
        frame_with(&moved);
        TEST_ASSERT_FALSE_MESSAGE(transform_local(camera).position.x == ended_at.x
                                      && transform_local(camera).position.z == ended_at.z,
                                  "the drag turned the camera");
        TEST_ASSERT_FALSE_MESSAGE(settled(), "nothing settles while the drag moves the camera");
    }
    const input_t up = finger(false, false, true, CENTRE_X + (DRAG_FRAMES * DRAG_PX));
    frame_with(&up);
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, idle_settling(REST_MS), "let go, the picture settles again");
    TEST_ASSERT_TRUE_MESSAGE(scene_capybara_sponza.path().ended, "a drag never replays");

    tap();
    tap();
    TEST_ASSERT_FALSE_MESSAGE(scene_capybara_sponza.path().ended, "a double tap runs the demo again");
    frame_with(NULL);
    expect_eye(start, transform_local(camera).position);
}

void
run_demo_end_device_suite(void) {
    RUN_TEST(test_the_ended_demo_orbits_settles_and_replays);
}

#endif /* DEVICE_BUILD */

SUITE_DEVICE_ONLY(run_demo_end_device_suite, "drives the capybara-in-Sponza scene and partial redraw on the panel");
