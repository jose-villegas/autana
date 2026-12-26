/*
 * suite_baked_families: every family render_lab shows by its bake has, in its
 * pack, that renderer and the camera it starts on, and its loaded scene
 * leaves the app heap the room a profiled visit takes.
 */
#include "esp_log.h"
#include "suites.h"
#include "unity.h"

#include "apps/render_lab/baked_families.h"
#include "apps/render_lab/sponza_content.h"
#include "apps/render_lab/tests/scene_suite.h"
#include "core/memory.h"
#include "render/texture/r3d_texture.h"
#include "scene/renderer/renderer.h"
#include "scene/scene.h"

static const char* TAG = "baked_families";

static void
test_every_family_places_its_bake_and_its_camera(void) {
    for (int f = 0; f < BAKED_FAMILY_COUNT; f++) {
        const scene_baked_t* family = baked_families[f];
        scene_suite_t loaded = scene_suite_load(family->scene);
        const entity_t scene = loaded.scene;
        TEST_ASSERT_FALSE_MESSAGE(handle_is_none(scene), family->scene);
        const entity_t bake = entity_find(scene, name_hash(family->bake));
        TEST_ASSERT_FALSE_MESSAGE(handle_is_none(bake), family->bake);
        TEST_ASSERT_NOT_NULL_MESSAGE(renderer_mesh(bake), family->bake);
        TEST_ASSERT_FALSE_MESSAGE(handle_is_none(entity_find(scene, name_hash(family->camera))), family->camera);
        scene_suite_release(&loaded);
    }
}

/* The block a loaded family must leave free in the app heap: room for what
 * a visit takes beside the scene at its fullest, the frame profile of the
 * longest camera path (suite_render_lab_frame_profile.c): its frame scratch,
 * its two trace buffers and the cull view's state. One block, since the
 * scratch is one take. */
#define FAMILY_VISIT_BYTES (2560U * 1024U)

/* The bake keeps its meshes' copies, and its texels once its textures are on,
 * until the scene closes, so a bake that grows any of them takes from a
 * visit: this names the family and the bytes short, where the visit itself
 * would only fail to draw. Measured with textures on, which holds the most. */
static void
test_every_family_leaves_a_profiled_visit_its_room(void) {
    for (int f = 0; f < BAKED_FAMILY_COUNT; f++) {
        const scene_baked_t* family = baked_families[f];
        scene_suite_t loaded = scene_suite_load(family->scene);
        const entity_t scene = loaded.scene;
        TEST_ASSERT_FALSE_MESSAGE(handle_is_none(scene), family->scene);
        (void)scene_bounds(scene); /* resolves the scene: the bake takes its copies */
        scene_failure_t why;
        TEST_ASSERT_FALSE_MESSAGE(scene_failure(scene, &why), family->scene);
        const size_t plain = memory_largest_block(MEMORY_APP);
        const entity_t bake = entity_find(scene, name_hash(family->bake));
        TEST_ASSERT_FALSE_MESSAGE(handle_is_none(bake), family->bake);
        if (renderer_has_textures(bake)) {
            TEST_ASSERT_TRUE_MESSAGE(renderer_set_textured(bake, true, NULL), family->scene);
        }
        const size_t left = memory_largest_block(MEMORY_APP);
        ESP_LOGI(TAG, "%s: largest app heap block %u bytes plain, %u textured, %u needed", family->scene,
                 (unsigned)plain, (unsigned)left, (unsigned)FAMILY_VISIT_BYTES);
        scene_suite_release(&loaded);
        TEST_ASSERT_GREATER_OR_EQUAL_size_t_MESSAGE(FAMILY_VISIT_BYTES, left, family->scene);
    }
}

/* Turns `bake`'s textures `on` and asserts every part under it took the
 * setting; returns how many. A cut, such as a leaf card, draws either way. */
static int
check_parts_textured(entity_t bake, bool on) {
    int parts = 0;
    TEST_ASSERT_TRUE_MESSAGE(renderer_set_textured(bake, on, NULL), entity_name(bake));
    TEST_ASSERT_EQUAL_MESSAGE(on, renderer_mesh(bake)->texturing != NULL, entity_name(bake));
    for (entity_t e = entity_next(bake, ENTITY_NONE); !handle_is_none(e); e = entity_next(bake, e)) {
        const r3d_mesh_texturing_t* drawn = renderer_has_textures(e) ? renderer_mesh(e)->texturing : NULL;
        const bool cuts = drawn != NULL && r3d_texture_texturing_cuts(drawn);
        if (renderer_has_textures(e) && !cuts) {
            TEST_ASSERT_EQUAL_MESSAGE(on, drawn != NULL, entity_name(e));
            parts++;
        }
    }
    return parts;
}

/* Every part of a bake, a renderer each, takes the setting, not only the first. */
static void
test_textures_turn_on_and_off_for_every_part_of_a_bake(void) {
    int parts = 0;
    for (int f = 0; f < BAKED_FAMILY_COUNT; f++) {
        const scene_baked_t* family = baked_families[f];
        scene_suite_t loaded = scene_suite_load(family->scene);
        TEST_ASSERT_FALSE_MESSAGE(handle_is_none(loaded.scene), family->scene);
        const entity_t bake = entity_find(loaded.scene, name_hash(family->bake));
        parts += check_parts_textured(bake, true);
        parts += check_parts_textured(bake, false);
        scene_suite_release(&loaded);
    }
    TEST_ASSERT_GREATER_THAN_INT(0, parts);
}

static void
test_only_the_bistro_family_skips_hidden_clusters(void) {
    for (int f = 0; f < BAKED_FAMILY_COUNT; f++) {
        const scene_baked_t* family = baked_families[f];
        TEST_ASSERT_EQUAL_MESSAGE(family == &baked_bistro, family->skip_hidden, family->scene);
    }
}

static void
run_baked_families_suite(void) {
    RUN_TEST(test_only_the_bistro_family_skips_hidden_clusters);
    RUN_TEST(test_every_family_places_its_bake_and_its_camera);
    RUN_TEST(test_textures_turn_on_and_off_for_every_part_of_a_bake);
    RUN_TEST(test_every_family_leaves_a_profiled_visit_its_room);
}

SUITE_REGISTER(run_baked_families_suite);
SUITE_READS(run_baked_families_suite, SPONZA_SCENE, BISTRO_SCENE);
