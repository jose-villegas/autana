/* Portable suite: a scene loaded and released through scene_suite.h while the
 * suite holds another, as a perf suite's flights are. */
#include "suites.h"
#include "unity.h"

#include "app/app_arena.h"
#include "apps/render_lab/capybara_content.h"
#include "apps/render_lab/tests/scene_suite.h"
#include "render/context/render_context.h"
#include "scene/camera/camera.h"
#include "scene/entity/entity.h"
#include "scene/scene_shell.h"
#include "testkit/cleanup.h"

#define FLIGHTS     3
#define FRAME_MS    16U
#define PICTURE_PX  32
#define CAMERA_NAME "camera"

static scene_suite_t held;
static scene_suite_t flown;

static void
release_fixture(void) {
    scene_suite_release(&flown);
    scene_suite_release(&held);
}

static void
fixture(void) {
    held = scene_suite_load(CAPYBARA_SCENE);
    flown = (scene_suite_t){ENTITY_NONE, app_arena_mark()};
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_FALSE(handle_is_none(held.scene));
}

/* Loads the scene, draws a frame of it and lets it go. */
static void
fly(void) {
    flown = scene_suite_load(CAPYBARA_SCENE);
    TEST_ASSERT_FALSE(handle_is_none(flown.scene));
    TEST_ASSERT_TRUE(camera_activate(entity_find(flown.scene, name_hash(CAMERA_NAME))));
    scene_render(FRAME_MS, 0, PICTURE_PX, PICTURE_PX);
    TEST_ASSERT_NOT_NULL(render_context_main()->scratch);
    scene_suite_release(&flown);
}

/* The frame scratch is the arena's too: kept past the rewind, the next
 * flight's scene would load over it. */
static void
test_each_flight_beside_a_held_scene_gives_back_all_it_took(void) {
    fixture();
    entity_set_enabled(held.scene, false);
    const size_t before = app_arena_mark();
    for (int i = 0; i < FLIGHTS; i++) {
        fly();
        TEST_ASSERT_EQUAL_size_t(before, app_arena_mark());
        TEST_ASSERT_NULL(render_context_main()->scratch);
    }
}

void
run_scene_suite_suite(void) {
    RUN_TEST(test_each_flight_beside_a_held_scene_gives_back_all_it_took);
}

SUITE_REGISTER(run_scene_suite_suite);
SUITE_READS(run_scene_suite_suite, CAPYBARA_SCENE);
