/* Device suite: scene requests applied after the shell composes an expanded
 * frame, and what each scene takes from the app arena given back on a switch. */
#include "suites.h"

#ifdef DEVICE_BUILD

#include <stdio.h>

#include "testkit/cleanup.h"
#include "unity.h"

#include "app/app_arena.h"
#include "apps/render_lab/capybara_sponza/scene_capybara_sponza.h"
#include "apps/render_lab/herd/scene_herd.h"
#include "apps/render_lab/render_lab.h"
#include "apps/render_lab/render_lab_dynres.h"
#include "apps/render_lab/render_lab_view.h"
#include "apps/render_lab/scene_baked.h"
#include "core/tune.h"
#include "lab/lab_scene.h"
#include "lab/test/lab_test.h"
#include "render/context/render_context.h"
#include "render/raster.h"
#include "scene/entity/entity.h"
#include "scene/renderer/renderer.h"
#include "scene/scene_shell.h"

static lab_test_t saved;

static void
release_fixture(void) {
    (void)render_lab_textures_set_on(false);
    (void)scene_capybara_sponza_contact_set_percent(CAPYBARA_SPONZA_CONTACT_PERCENT_DEFAULT);
#if TUNE_ENABLED
    (void)render_lab_dynres_set_on(false);
#endif
    lab_test_exit(&saved);
}

static void
fixture(void) {
    lab_test_enter(&saved, &render_lab, "sponza");
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_TRUE(scene_has_active_camera());
    TEST_ASSERT_NOT_NULL(app_render_lab.console);
}

static void
test_console_scene_requests_survive_expanded_frames(void) {
    fixture();

    static const struct {
        const char* request;
        const char* key;
    } switches[] = {
        {"scene capybara", "capybara"}, {"scene sponza", "sponza"}, {"scene water", "water"},
        {"scene capybara", "capybara"}, {"scene sponza", "sponza"},
    };

    lab_test_frame(false, NULL);
    TEST_ASSERT_FALSE(app_render_lab.console->handle("clips"));
    TEST_ASSERT_FALSE(app_render_lab.console->handle("clip gallop"));
    TEST_ASSERT_FALSE(app_render_lab.console->handle("unknown"));
    for (size_t i = 0; i < sizeof switches / sizeof switches[0]; i++) {
        TEST_ASSERT_TRUE(app_render_lab.console->handle(switches[i].request));
        lab_test_frame(true, NULL);
        TEST_ASSERT_EQUAL_STRING(switches[i].key, render_lab.start_key);
        TEST_ASSERT_TRUE(scene_has_active_camera());
        lab_test_frame(false, NULL);
    }
}

/* Shows `key` through the console, as a menu tap would, and draws it twice. */
static void
show_scene(const char* key) {
    char request[LAB_STATUS_LEN];
    TEST_ASSERT_GREATER_THAN_INT(0, snprintf(request, sizeof request, "scene %s", key));
    TEST_ASSERT_TRUE_MESSAGE(app_render_lab.console->handle(request), key);
    lab_test_frame(false, NULL);
    lab_test_frame(false, NULL);
    TEST_ASSERT_EQUAL_STRING(key, render_lab.start_key);
}

/* The capybara-in-Sponza demo's runner casts its silhouette, not a blob, as
 * dark as capybara_sponza.contact_strength says, and follows a change live. */
static void
test_capybara_sponza_runner_casts_its_silhouette(void) {
    fixture();
    show_scene("capybara-sponza");
    const entity_t runner = lab_current(&render_lab)->path().entity;
    TEST_ASSERT_FALSE(handle_is_none(runner));
    TEST_ASSERT_EQUAL_INT(SCENE_CONTACT_SILHOUETTE, scene_contact_get(runner).shape);
    TEST_ASSERT_TRUE(scene_contact_masked(runner));
    TEST_ASSERT_EQUAL_FLOAT((float)CAPYBARA_SPONZA_CONTACT_PERCENT_DEFAULT
                                / (float)CAPYBARA_SPONZA_CONTACT_PERCENT_FULL,
                            scene_contact_get(runner).strength);
    TEST_ASSERT_TRUE(scene_capybara_sponza_contact_set_percent(CAPYBARA_SPONZA_CONTACT_PERCENT_FULL));
    lab_test_frame(false, NULL);
    TEST_ASSERT_EQUAL_FLOAT(1.0F, scene_contact_get(runner).strength);
}

/* Every scene, lap after lap: a switch gives back all the leaving scene took
 * from the app arena, so each lap ends with the
 * arena where the first ended, and leaving puts it back where entering found it. */
static void
test_scene_switches_keep_the_arena_flat(void) {
    enum { LAPS = 3 };

    const size_t before = app_arena_mark();
    fixture();
    size_t first_lap = 0;
    for (int lap = 0; lap < LAPS; lap++) {
        show_scene(scene_sponza.key);
        show_scene(scene_bistro.key);
        TEST_ASSERT_TRUE(render_lab_textures_set_on(true));
        lab_test_frame(false, NULL);
        show_scene(scene_capybara.key);
        show_scene(scene_capybara_sponza.key);
        for (int n = 0; n < HERD_SIZE_COUNT; n++) {
            show_scene(scene_herd[n].key);
        }
        show_scene("sponza");
        const size_t lap_end = app_arena_mark();
        TEST_ASSERT_GREATER_THAN_size_t(before, lap_end); /* the showing scene lives in the arena */
        if (lap == 0) {
            first_lap = lap_end;
        }
        TEST_ASSERT_EQUAL_size_t(first_lap, lap_end);
    }
    suite_clear_test_cleanup();
    release_fixture();
    TEST_ASSERT_EQUAL_size_t(before, app_arena_mark());
}

/* Whether the last frame drew Sponza's bake, and with its textures. */
static void
sponza_bake_drawn(bool* drawn, bool* textured) {
    const entity_t bake = entity_find(lab_test_loaded_scene(baked_sponza.scene), name_hash(baked_sponza.bake));
    const r3d_lit_mesh_t* mesh = renderer_mesh(bake);
    TEST_ASSERT_NOT_NULL(mesh);
    const raster_t* raster = &render_context_main()->raster;
    *drawn = false;
    for (int i = 0; i < raster_drawn_count(raster); i++) {
        *drawn = *drawn || raster_drawn_at(raster, i)->mesh == mesh;
    }
    *textured = mesh->texturing != NULL && !mesh->tiles_plain;
}

/* The capybara demo draws Sponza's bake textured with render_lab.textures
 * off, which Sponza's own scene draws plain. */
static void
test_capybara_sponza_draws_sponza_textured(void) {
    fixture();
    TEST_ASSERT_FALSE(render_lab_textures_on());
    bool drawn;
    bool textured;
    show_scene(scene_sponza.key);
    sponza_bake_drawn(&drawn, &textured);
    TEST_ASSERT_TRUE(drawn);
    TEST_ASSERT_FALSE(textured);
    show_scene(scene_capybara_sponza.key);
    sponza_bake_drawn(&drawn, &textured);
    TEST_ASSERT_TRUE(drawn);
    TEST_ASSERT_TRUE(textured);
}

#if TUNE_ENABLED
/* A suite's flight draws every frame with render_lab.framegen at its default, and leaves the setting as it was. */
static void
test_a_suites_flight_generates_no_frame(void) {
    enum { FLIGHT_FRAMES = 12 };

    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(render_lab, framegen)));
    const bool before = render_lab_framegen_on();
    fixture();
    TEST_ASSERT_TRUE(lab_current(&render_lab)->generates_frames);
    for (int i = 0; i < FLIGHT_FRAMES; i++) {
        lab_test_frame(false, NULL);
        TEST_ASSERT_FALSE_MESSAGE(render_context_frame(render_context_main()).generated, "a frame was generated");
    }
    suite_clear_test_cleanup();
    release_fixture();
    TEST_ASSERT_EQUAL(before, render_lab_framegen_on());
}

/* The menu's toggle holds across a switch to a scene of another family: a
 * frame under it draws at a ladder step, and off returns to the fixed scale. */
static void
test_dynamic_resolution_toggle_follows_the_showing_scene(void) {
    fixture();
    lab_test_frame(false, NULL);
    TEST_ASSERT_LESS_THAN_INT(0, render_context_frame(render_context_main()).step);

    TEST_ASSERT_TRUE(render_lab_dynres_set_on(true));
    lab_test_frame(false, NULL);
    lab_test_frame(false, NULL);
    TEST_ASSERT_GREATER_OR_EQUAL_INT(0, render_context_frame(render_context_main()).step);

    /* The step the budget picks decides whether this frame is a half
     * picture, so the switch need not meet an expanded one; the suite's
     * fixed-scale test holds that path. */
    TEST_ASSERT_TRUE(app_render_lab.console->handle("scene capybara"));
    lab_test_frame(false, NULL);
    lab_test_frame(false, NULL);
    TEST_ASSERT_EQUAL_STRING("capybara", render_lab.start_key);
    TEST_ASSERT_GREATER_OR_EQUAL_INT(0, render_context_frame(render_context_main()).step);

    TEST_ASSERT_TRUE(render_lab_dynres_set_on(false));
    lab_test_frame(false, NULL);
    lab_test_frame(false, NULL);
    TEST_ASSERT_LESS_THAN_INT(0, render_context_frame(render_context_main()).step);
}
#endif

#endif

#ifdef DEVICE_BUILD
void
run_render_lab_scene_switch_suite(void) {
    RUN_TEST(test_capybara_sponza_runner_casts_its_silhouette);
    RUN_TEST(test_console_scene_requests_survive_expanded_frames);
    RUN_TEST(test_scene_switches_keep_the_arena_flat);
    RUN_TEST(test_capybara_sponza_draws_sponza_textured);
#if TUNE_ENABLED
    RUN_TEST(test_a_suites_flight_generates_no_frame);
    RUN_TEST(test_dynamic_resolution_toggle_follows_the_showing_scene);
#endif
}
#endif

SUITE_DEVICE_ONLY(run_render_lab_scene_switch_suite, "drives the live render lab scene and device framebuffer");
