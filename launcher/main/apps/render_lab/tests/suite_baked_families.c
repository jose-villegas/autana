/*
 * suite_baked_families: every family render_lab shows by its bake has, in its
 * pack, that renderer and the camera it starts on, and its loaded scene
 * leaves the app heap the room a profiled visit takes.
 */
#include <stdio.h>

#include "esp_log.h"
#include "frame_profile.h"
#include "suites.h"
#include "unity.h"

#include "apps/render_lab/baked_families.h"
#include "apps/render_lab/render_lab_view.h"
#include "apps/render_lab/sponza_content.h"
#include "apps/render_lab/tests/scene_suite.h"
#include "core/memory.h"
#include "display/display.h"
#include "gfx/gfx.h"
#include "render/context/render_context.h"
#include "render/r3d_lit_mesh.h"
#include "render/texture/r3d_texture.h"
#include "scene/camera/camera.h"
#include "scene/director/director.h"
#include "scene/renderer/renderer.h"
#include "scene/scene.h"
#include "scene/scene_shell.h"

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

/* What a visit takes from the app heap beside the scene at its fullest, the
 * traced profile of the family's camera path
 * (suite_render_lab_frame_profile.c), each part as its owner sizes it. */
typedef struct {
    size_t frame;   /* its scratch, one take, and the curves it draws */
    size_t profile; /* the samples and the trace */
    size_t cull;    /* the state of the cull view each replayed pose is counted through */
} visit_bytes_t;

/* Draws one frame of `scene` through `family`'s camera as the lab draws it,
 * takes what it holds from the heap's own count, and gives it back. */
static __attribute__((noinline)) visit_bytes_t
measure_visit(entity_t scene, const scene_baked_t* family) {
    const entity_t camera = entity_find(scene, name_hash(family->camera));
    TEST_ASSERT_TRUE_MESSAGE(camera_activate(camera), family->camera);
    render_lab_apply_raster_settings();
    TEST_ASSERT_TRUE_MESSAGE(render_lab_apply_camera_settings(camera), family->camera);
    const size_t free_before = memory_free_bytes(MEMORY_APP);
    scene_render(0, DISPLAY_PORTRAIT, GFX_WIDTH, GFX_HEIGHT);
    const size_t held = free_before - memory_free_bytes(MEMORY_APP);
    const render_context_t* context = render_context_main();
    const render_debug_view_t* cull = render_context_debug_view(render_context_debug_view_named("cull"));
    TEST_ASSERT_NOT_NULL(cull);
    /* A refused frame holds no scratch: its raster still says the least it asked for. */
    const visit_bytes_t visit = {
        .frame = context->scratch_bytes != 0 ? held : raster_scratch_bytes(&context->raster),
        .profile = frame_profile_bytes((int64_t)director_duration_ms(camera) * MATH_US_PER_MS, true),
        .cull = cull->state_bytes,
    };
    camera_deactivate();
    render_context_release(render_context_main());
    return visit;
}

/* Fails unless `largest`, the app heap's largest free block, holds the visit's parts end to end. */
static __attribute__((noinline)) void
check_room(const char* scene, size_t largest, const visit_bytes_t* visit) {
    const size_t needed = visit->frame + visit->profile + visit->cull;
    char line[192];
    (void)snprintf(line, sizeof line,
                   "%s: a visit needs %zu bytes (frame %zu, profile %zu, cull view %zu), largest block %zu", scene,
                   needed, visit->frame, visit->profile, visit->cull, largest);
    ESP_LOGI(TAG, "%s", line);
    TEST_ASSERT_GREATER_THAN_size_t_MESSAGE(0, visit->profile, scene);
    TEST_ASSERT_TRUE_MESSAGE(largest >= needed, line);
}

/* The bake keeps its meshes' copies, and its texels once its textures are on,
 * until the scene closes, so a bake that grows any of them takes from a
 * visit: this names the family, the need and the room, where the visit
 * itself would only fail to draw. Measured with textures on, which holds the most. */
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
        const entity_t bake = entity_find(scene, name_hash(family->bake));
        TEST_ASSERT_FALSE_MESSAGE(handle_is_none(bake), family->bake);
        if (renderer_has_textures(bake)) {
            TEST_ASSERT_TRUE_MESSAGE(renderer_set_textured(bake, true, NULL), family->scene);
        }
        const size_t largest = memory_largest_block(MEMORY_APP);
        const visit_bytes_t visit = measure_visit(scene, family);
        scene_suite_release(&loaded);
        check_room(family->scene, largest, &visit);
    }
}

/* Whether `e` draws its tiles, not only the textures that always draw, such as a leaf card. */
static bool
draws_tiles(entity_t e) {
    const r3d_lit_mesh_t* mesh = renderer_mesh(e);
    return mesh->texturing != NULL && !mesh->tiles_plain;
}

/* Turns `bake`'s textures `on` and asserts every part under it took the
 * setting; returns how many. */
static int
check_parts_textured(entity_t bake, bool on) {
    int parts = 0;
    TEST_ASSERT_TRUE_MESSAGE(renderer_set_textured(bake, on, NULL), entity_name(bake));
    TEST_ASSERT_EQUAL_MESSAGE(on, draws_tiles(bake), entity_name(bake));
    for (entity_t e = entity_next(bake, ENTITY_NONE); !handle_is_none(e); e = entity_next(bake, e)) {
        if (renderer_has_textures(e)) {
            TEST_ASSERT_EQUAL_MESSAGE(on, draws_tiles(e), entity_name(e));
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
