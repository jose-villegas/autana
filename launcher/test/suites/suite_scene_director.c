#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "asset/asset_bytes.h"
#include "asset/asset_file.h"
#include "math/scalar/rng.h"
#include "math/scalar/units.h"

#include "anim/anim_tracks_format.h"
#include "render/context/render_context.h"
#include "scene/animator/animator.h"
#include "scene/director/director.h"
#include "scene/scene_asset.h"
#include "scene/scene_internal.h"
#include "suites.h"
#include "test_alloc.h"
#if !defined(DEVICE_BUILD)
#include "test_asset_dir.h"
#endif
#include "test_anim_tracks.h"
#include "test_scene_director.h"
#include "testkit/cleanup.h"

#include "../scene_examples/director.c"

enum {
    ROLE_COUNT = 2,
    CHILD = 2,
    CAPACITY = 8192,
    ARENA_BYTES = 4096,
    DURATION = 1000,
    STEP_MAX = 97,
    SAMPLES = 12,
    FIRST_START = 100,
    SECOND_START = 250,
    MID_SPEED_KEY = 500,
    THIRD_START = 625,
    SECOND_BLEND = 500,
    THIRD_BLEND = 250,
    CAMERA = 1,
    SUBJECT = 0,
    KEYS = 2,
    TRACKS = 6,
    BLOCK_KEYS = 3,
    SPEED_KEYS = 4,
    TRACK_CAPACITY = TRACKS + BLOCK_KEYS,
    RANDOM_SEED = 0x7351U,
    TIMES = TEST_TRACKS_HEADER_SIZE + TRACK_CAPACITY * (TEST_TRACK_ROW_SIZE + TEST_TRACK_STRING_SLOT),
    CAMERA_VALUES = TIMES + KEYS * sizeof(float),
    SUBJECT_VALUES = CAMERA_VALUES + KEYS * 3 * sizeof(float),
    FOV_VALUES = SUBJECT_VALUES + KEYS * 3 * sizeof(float),
    NEAR_VALUES = FOV_VALUES + KEYS * sizeof(float),
    ROTATION_VALUES = NEAR_VALUES + KEYS * sizeof(float),
    SCALE_VALUES = ROTATION_VALUES + KEYS * 4 * sizeof(float),
    BLOCK_TIMES = SCALE_VALUES + KEYS * 3 * sizeof(float),
    BLOCK_NAMES = BLOCK_TIMES + BLOCK_KEYS * sizeof(float),
    BLOCK_BLENDS = BLOCK_NAMES + BLOCK_KEYS * ANIM_NAME_WIDTH * sizeof(float),
    SPEED_TIMES = BLOCK_BLENDS + BLOCK_KEYS * sizeof(float),
    SPEED_VALUES = SPEED_TIMES + SPEED_KEYS * sizeof(float),
    CLIP_BYTES = SPEED_VALUES + SPEED_KEYS * sizeof(float)
};

static const char CLIP[] = "director.clip";
static const char CAMERA_NAME[] = "camera";
static const char POSITION[] = "position";
static const anim_wrap_t DIRECTOR_WRAPS[] = {ANIM_CLAMP, ANIM_LOOP};

static void* allocation;
static uint8_t* arena;
static size_t arena_used;
#if !defined(DEVICE_BUILD)
static void* probe_allocation;
#endif

static void*
lend_director_memory(size_t bytes, size_t align) {
    size_t end = arena_used;
    const size_t at = mem_carve(&end, bytes, align);
    if (end > ARENA_BYTES) {
        return NULL;
    }
    arena_used = end;
    return arena + at;
}

static void
release_fixture(void) {
    scene_unload_all();
    if (arena != NULL) {
        (void)scene_set_take(NULL);
        memory_free(arena);
        arena = NULL;
        arena_used = 0;
    }
#if !defined(DEVICE_BUILD)
    if (probe_allocation != NULL) {
        asset_file_release(probe_allocation);
        probe_allocation = NULL;
    }
#endif
    test_free_aligned(allocation);
    allocation = NULL;
}

static uint8_t*
part_row(uint8_t* entry, scene_asset_part_t part) {
    return entry + asset_read_u32(entry + SCENE_ASSET_AT_OFFSETS + part * sizeof(uint32_t));
}

static uint8_t*
fixture(test_pack_t* pack, int directors, int positions, int aims, int hinges, bool property, const char* path,
        const char* field, uint32_t duration) {
    uint8_t* bytes = test_alloc_aligned(CAPACITY, ASSET_PACK_BASE_ALIGN, &allocation);
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_NOT_NULL(bytes);
    const uint16_t counts[SCENE_ASSET_PART_COUNT] = {[SCENE_ASSET_DIRECTORS] = directors,
                                                     [SCENE_ASSET_DIRECTOR_BINDINGS] = directors * ROLE_COUNT,
                                                     [SCENE_ASSET_POSITION_CONSTRAINTS] = positions,
                                                     [SCENE_ASSET_AIM_CONSTRAINTS] = aims,
                                                     [SCENE_ASSET_CONSTRAINT_SOURCES] = positions || aims,
                                                     [SCENE_ASSET_HINGES] = hinges};
    const size_t sizes[SCENE_ASSET_PART_COUNT] = {
        [SCENE_ASSET_DIRECTORS] = sizeof(scene_asset_director_t),
        [SCENE_ASSET_DIRECTOR_BINDINGS] = sizeof(scene_asset_director_binding_t),
        [SCENE_ASSET_POSITION_CONSTRAINTS] = sizeof(scene_asset_position_constraint_t),
        [SCENE_ASSET_AIM_CONSTRAINTS] = sizeof(scene_asset_aim_constraint_t),
        [SCENE_ASSET_CONSTRAINT_SOURCES] = sizeof(scene_asset_constraint_source_t),
        [SCENE_ASSET_HINGES] = sizeof(scene_asset_hinge_t)};
    uint8_t* entry = scene_test_director_entry(pack, bytes, CAPACITY, counts, sizes, property);
    uint8_t* clip = test_pack_add(pack, CLIP, ANIM_TRACKS_ASSET, CLIP_BYTES);
    test_tracks_header(clip, TRACKS, duration);
    const test_track_t tracks[] = {
        {path, field, ANIM_COMPONENT_TRANSFORM, ANIM_VALUE_VEC3, TIMES, CAMERA_VALUES, KEYS, ANIM_LINEAR},
        {"red", POSITION, ANIM_COMPONENT_TRANSFORM, ANIM_VALUE_VEC3, TIMES, SUBJECT_VALUES, KEYS, ANIM_LINEAR},
        {CAMERA_NAME, "half_fov_short_tan", ANIM_COMPONENT_CAMERA, ANIM_VALUE_FLOAT, TIMES, FOV_VALUES, KEYS,
         ANIM_LINEAR},
        {CAMERA_NAME, "near_z", ANIM_COMPONENT_CAMERA, ANIM_VALUE_FLOAT, TIMES, NEAR_VALUES, KEYS, ANIM_LINEAR},
        {CAMERA_NAME, "rotation", ANIM_COMPONENT_TRANSFORM, ANIM_VALUE_QUAT, TIMES, ROTATION_VALUES, KEYS, ANIM_LINEAR},
        {"red", "scale", ANIM_COMPONENT_TRANSFORM, ANIM_VALUE_VEC3, TIMES, SCALE_VALUES, KEYS, ANIM_LINEAR},
    };
    const float times[] = {0.0F, 1.0F};
    const float values[] = {3,    0, -10, 6, 0, -10, 1, 0, 0, 4, 0, 0, 0.5F, 0.75F, 0.25F,
                            0.5F, 0, 0,   0, 1, 0,   0, 1, 0, 1, 1, 1, 2,    2,     2};
    for (int i = 0; i < TRACKS; i++) {
        test_track_row(clip, i, &tracks[i]);
    }
    test_pack_put_floats(clip + TIMES, times, KEYS);
    test_pack_put_floats(clip + CAMERA_VALUES, values, sizeof values / sizeof *values);
    for (int d = 0; d < directors; d++) {
        const uint16_t entity = d == 0 ? CAMERA : SUBJECT;
        const uint16_t first = d * ROLE_COUNT;
        scene_asset_director_t row = {
            .entity = entity, .binding_first = first, .binding_count = ROLE_COUNT, .wrap = ANIM_CLAMP};
        memcpy(row.clip, CLIP, sizeof CLIP);
        memcpy(part_row(entry, SCENE_ASSET_DIRECTORS) + d * sizeof row, &row, sizeof row);
        const scene_asset_director_binding_t bindings[ROLE_COUNT] = {
            {.track = name_hash(CAMERA_NAME), .entity = entity},
            {.track = name_hash("red"), .entity = SUBJECT},
        };
        memcpy(part_row(entry, SCENE_ASSET_DIRECTOR_BINDINGS) + first * sizeof *bindings, bindings, sizeof bindings);
    }
    if (positions || aims) {
        const scene_asset_constraint_source_t source = {.target = name_hash(CAMERA_NAME), .weight = 1.0F};
        memcpy(part_row(entry, SCENE_ASSET_CONSTRAINT_SOURCES), &source, sizeof source);
    }
    if (positions) {
        const scene_asset_position_constraint_t row = {.entity = CAMERA, .source_count = 1, .weight = 1.0F};
        memcpy(part_row(entry, SCENE_ASSET_POSITION_CONSTRAINTS), &row, sizeof row);
    }
    if (aims) {
        const scene_asset_aim_constraint_t row = {.entity = CAMERA,
                                                  .source_count = 1,
                                                  .world_up_object = SCENE_ASSET_WORLD_UP_OBJECT_NONE,
                                                  .weight = 1.0F,
                                                  .aim_vector = {0, 0, 1},
                                                  .up_vector = {0, 1, 0},
                                                  .world_up_vector = {0, 1, 0},
                                                  .rotation_offset = {.w = 1.0F}};
        memcpy(part_row(entry, SCENE_ASSET_AIM_CONSTRAINTS), &row, sizeof row);
    }
    if (hinges) {
        const scene_asset_hinge_t row = {.entity = CAMERA, .axis = {0, 0, 1}, .min = -1.0F, .max = 1.0F};
        memcpy(part_row(entry, SCENE_ASSET_HINGES), &row, sizeof row);
    }
    return entry;
}

static entity_t
load(asset_pack_t* pack) {
    return scene_load_from(pack, SCENE_TEST_DIRECTOR_ID);
}

static scene_t*
columns(entity_t root) {
    scene_row_t row;
    scene_root_t* record = scene_entity_lookup(root, &row);
    TEST_ASSERT_NOT_NULL(record);
    TEST_ASSERT_NOT_NULL(record->scene);
    return record->scene;
}

static entity_t
director_owner(entity_t root) {
    return scene_row_entity(columns(root), CAMERA);
}

static void
open_pack(test_pack_t* writer, asset_pack_t* pack) {
    const uint32_t bytes = test_pack_finish(writer);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(pack, writer->bytes, bytes));
}

static void
put_blocks(test_pack_t* writer, const char* last_clip) {
    uint8_t* clip = writer->bytes + writer->end - test_pack_aligned(CLIP_BYTES);
    const test_track_t tracks[] = {
        {"red", "clip", ANIM_COMPONENT_ANIMATOR, ANIM_VALUE_NAME, BLOCK_TIMES, BLOCK_NAMES, BLOCK_KEYS, ANIM_STEP},
        {"red", "speed", ANIM_COMPONENT_ANIMATOR, ANIM_VALUE_FLOAT, SPEED_TIMES, SPEED_VALUES, SPEED_KEYS, ANIM_STEP},
        {"red", "blend_ms", ANIM_COMPONENT_ANIMATOR, ANIM_VALUE_FLOAT, BLOCK_TIMES, BLOCK_BLENDS, BLOCK_KEYS,
         ANIM_STEP},
    };
    const size_t strings = TEST_TRACKS_HEADER_SIZE + TRACK_CAPACITY * TEST_TRACK_ROW_SIZE;
    const size_t old_strings = TEST_TRACKS_HEADER_SIZE + TRACKS * TEST_TRACK_ROW_SIZE;
    memmove(clip + strings, clip + old_strings, TRACKS * TEST_TRACK_STRING_SLOT);
    test_tracks_header(clip, TRACK_CAPACITY, DURATION);
    const char* const names[] = {"idle", "walk", last_clip};
    const float times[] = {(float)FIRST_START / MATH_MS_PER_S, (float)SECOND_START / MATH_MS_PER_S,
                           (float)THIRD_START / MATH_MS_PER_S};
    const float speed_times[] = {times[0], times[1], (float)MID_SPEED_KEY / MATH_MS_PER_S, times[2]};
    const float speeds[] = {1.0F, 0.3F, 1.0F / 3.0F, 1.25F};
    const float blends[] = {0, SECOND_BLEND, THIRD_BLEND};
    float values[BLOCK_KEYS * ANIM_NAME_WIDTH];
    for (int i = 0; i < BLOCK_KEYS; i++) {
        anim_name_encode(name_hash(names[i]), values + i * ANIM_NAME_WIDTH);
        test_track_row(clip, TRACKS + i, &tracks[i]);
    }
    test_pack_put_floats(clip + BLOCK_TIMES, times, BLOCK_KEYS);
    test_pack_put_floats(clip + BLOCK_NAMES, values, BLOCK_KEYS * ANIM_NAME_WIDTH);
    test_pack_put_floats(clip + BLOCK_BLENDS, blends, BLOCK_KEYS);
    test_pack_put_floats(clip + SPEED_TIMES, speed_times, SPEED_KEYS);
    test_pack_put_floats(clip + SPEED_VALUES, speeds, SPEED_KEYS);
}

static void
test_director_refuses_animator_role_on_unskinned_entity(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, true, CAMERA_NAME, POSITION, DURATION);
    uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
    test_tracks_header(clip, 1, DURATION);
    const test_track_t track = {CAMERA_NAME, "clip",   ANIM_COMPONENT_ANIMATOR, ANIM_VALUE_NAME, TIMES, BLOCK_NAMES,
                                1,           ANIM_STEP};
    test_track_row(clip, 0, &track);
    float value[ANIM_NAME_WIDTH];
    anim_name_encode(name_hash("idle"), value);
    test_pack_put_floats(clip + BLOCK_NAMES, value, ANIM_NAME_WIDTH);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    scene_failure_t failure;
    TEST_ASSERT_TRUE(scene_failure(load(&pack), &failure));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, failure.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, failure.asset);
    TEST_ASSERT_EQUAL_STRING("camera:ANMR.clip", failure.what);
}

static void
test_animator_track_load_errors_name_the_field(void) {
    const struct {
        const char* last_clip;
        const char* path;
        const char* field;
        float value;
        bool remove_clip;
    } cases[] = {
        {"missing", "red", "clip", 0, false},
        {"costarring", "red", "clip", 0, false},
        {"gallop", CAMERA_NAME, "clip", 0, false},
        {"gallop", "red", "speed", 0, true},
        {"gallop", "red", "blend_ms", 0, true},
        {"gallop", "red", "speed", -1, false},
        {"gallop", "red", "speed", NAN, false},
        {"gallop", "red", "speed", (float)ANIM_PLAYHEAD_SPEED_MAX + 1.0F, false},
        {"gallop", "red", "blend_ms", -1, false},
        {"gallop", "red", "blend_ms", (float)UINT32_MAX, false},
    };

    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        test_pack_t writer;
        uint8_t* entry = fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
        put_blocks(&writer, cases[i].last_clip);
        uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
        if (strcmp(cases[i].last_clip, "costarring") == 0) {
            uint8_t* names = part_row(entry, SCENE_ASSET_CLIPS);
            memset(names, 0, 2 * ASSET_NAME_MAX);
            memcpy(names, "costarring", sizeof "costarring");
            memcpy(names + ASSET_NAME_MAX, "liquid", sizeof "liquid");
            float value[ANIM_NAME_WIDTH];
            anim_name_encode(name_hash(cases[i].last_clip), value);
            test_pack_put_floats(clip + BLOCK_NAMES, value, ANIM_NAME_WIDTH);
            test_pack_put_floats(clip + BLOCK_NAMES + ANIM_NAME_WIDTH * sizeof(float), value, ANIM_NAME_WIDTH);
        }
        if (strcmp(cases[i].path, CAMERA_NAME) == 0) {
            const test_track_t wrong = {CAMERA_NAME,     "clip",      ANIM_COMPONENT_ANIMATOR,
                                        ANIM_VALUE_NAME, BLOCK_TIMES, BLOCK_NAMES,
                                        BLOCK_KEYS,      ANIM_STEP};
            test_track_row(clip, TRACKS, &wrong);
        } else if (strcmp(cases[i].field, "clip") != 0) {
            const bool speed = strcmp(cases[i].field, "speed") == 0;
            const test_track_t control = {"red",
                                          cases[i].field,
                                          ANIM_COMPONENT_ANIMATOR,
                                          ANIM_VALUE_FLOAT,
                                          speed ? SPEED_TIMES : BLOCK_TIMES,
                                          speed ? SPEED_VALUES : BLOCK_BLENDS,
                                          speed ? SPEED_KEYS : BLOCK_KEYS,
                                          ANIM_STEP};
            if (cases[i].remove_clip) {
                const size_t strings = TEST_TRACKS_HEADER_SIZE + (TRACKS + 1) * TEST_TRACK_ROW_SIZE;
                const size_t old_strings = TEST_TRACKS_HEADER_SIZE + TRACK_CAPACITY * TEST_TRACK_ROW_SIZE;
                memmove(clip + strings, clip + old_strings, TRACKS * TEST_TRACK_STRING_SLOT);
                test_tracks_header(clip, TRACKS + 1, DURATION);
                test_track_row(clip, TRACKS, &control);
            }
            test_pack_put_floats(clip + (speed ? SPEED_VALUES : BLOCK_BLENDS), &cases[i].value, 1);
        }
        asset_pack_t pack;
        open_pack(&writer, &pack);
        scene_failure_t failure;
        TEST_ASSERT_TRUE(scene_failure(load(&pack), &failure));
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, failure.asset);
        TEST_ASSERT_NOT_NULL(strstr(failure.what, cases[i].path));
        TEST_ASSERT_NOT_NULL(strstr(failure.what, cases[i].field));
        release_fixture();
    }
}

static void
test_rejected_non_animator_row_names_the_binding(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
    const float invalid = NAN;
    test_pack_put_floats(clip + NEAR_VALUES, &invalid, 1);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    scene_failure_t failure;
    TEST_ASSERT_TRUE(scene_failure(load(&pack), &failure));
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, failure.asset);
    TEST_ASSERT_EQUAL_STRING("camera:CAMR.near_z", failure.what);
}

static void
test_director_validates_rounded_block_times(void) {
    static const struct {
        uint32_t duration;
        size_t offset;
        float time;
        const char* failed;
    } cases[] = {
        {1500, BLOCK_TIMES + sizeof(float), 0.6246F, "red:ANMR.clip"},
        {1500, SPEED_TIMES + 2 * sizeof(float), 0.6246F, "red:ANMR.speed"},
        {THIRD_START, BLOCK_TIMES, 0.1F, "red:ANMR.clip"},
        {DURATION, BLOCK_TIMES + 2 * sizeof(float), 0.9F, "red:ANMR.blend_ms"},
        {16777217, BLOCK_TIMES + 2 * sizeof(float), 16777.216F, NULL},
    };

    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        test_pack_t writer;
        fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
        put_blocks(&writer, "gallop");
        uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
        test_pack_put32(clip + ANIM_TRACKS_AT_DURATION, cases[i].duration);
        test_pack_put_floats(clip + cases[i].offset, &cases[i].time, 1);
        if (cases[i].failed == NULL) {
            const float cut = 0;
            test_pack_put_floats(clip + BLOCK_BLENDS + 2 * sizeof(float), &cut, 1);
        }
        asset_pack_t pack;
        open_pack(&writer, &pack);
        const entity_t root = load(&pack);
        if (cases[i].failed != NULL) {
            scene_failure_t failure;
            TEST_ASSERT_TRUE_MESSAGE(scene_failure(root, &failure), cases[i].failed);
            TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, failure.asset);
            TEST_ASSERT_EQUAL_STRING(cases[i].failed, failure.what);
        } else {
            director_seek(director_owner(root), cases[i].duration - 1);
            TEST_ASSERT_EQUAL_UINT8(2, columns(root)->animators[SUBJECT].layer.current.clip);
        }
        release_fixture();
    }
}

static void
assert_director_pose(const scene_t* a, const scene_t* b, bool palette_due, const char* message) {
    for (int e = 0; e < a->asset.entity_count; e++) {
        TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&a->locals[e].position, &b->locals[e].position, sizeof(vec3f_t), message);
        TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&a->locals[e].rotation, &b->locals[e].rotation, sizeof(quatf_t), message);
        TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&a->locals[e].scale, &b->locals[e].scale, sizeof(vec3f_t), message);
    }
    TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&a->cameras[0].lens, &b->cameras[0].lens, sizeof a->cameras[0].lens, message);
    const scene_animator_t* x = &a->animators[SUBJECT];
    const scene_animator_t* y = &b->animators[SUBJECT];
    TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&x->layer.current, &y->layer.current, sizeof x->layer.current, message);
    TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&x->layer.previous, &y->layer.previous, sizeof x->layer.previous, message);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(x->layer.blend_ms, y->layer.blend_ms, message);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(x->layer.blended_ms, y->layer.blended_ms, message);
    TEST_ASSERT_FALSE_MESSAGE(y->layer.frozen_previous, message);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(0, x->owed_ms, message);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(0, y->owed_ms, message);
    TEST_ASSERT_FALSE_MESSAGE(y->director_pose_pending, message);
    const scene_skinned_renderer_t* skin_a = &a->skinned_renderers[SUBJECT];
    const scene_skinned_renderer_t* skin_b = &b->skinned_renderers[SUBJECT];
    TEST_ASSERT_NOT_NULL_MESSAGE(skin_a->palette, message);
    TEST_ASSERT_NOT_NULL_MESSAGE(skin_b->palette, message);
    if (palette_due) {
        TEST_ASSERT_EQUAL_MEMORY_MESSAGE(skin_a->palette, skin_b->palette,
                                         skin_a->skin.joint_count * sizeof *skin_a->palette, message);
    }
}

static void
seek_fixture(test_pack_t* writer, anim_wrap_t wrap) {
    uint8_t* entry = fixture(writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    part_row(entry, SCENE_ASSET_DIRECTORS)[SCENE_ASSET_DIRECTOR_AT_WRAP] = wrap;
}

static void
test_seek_matches_play_at_the_same_millisecond(void) {
    const uint32_t edges[] = {FIRST_START,
                              SECOND_START,
                              MID_SPEED_KEY,
                              THIRD_START,
                              SECOND_START + SECOND_BLEND,
                              THIRD_START + THIRD_BLEND,
                              DURATION,
                              DURATION + FIRST_START};
    rng_t random;
    rng_seed(&random, RANDOM_SEED);
    for (size_t mode = 0; mode < sizeof DIRECTOR_WRAPS / sizeof *DIRECTOR_WRAPS; mode++) {
        const anim_wrap_t wrap = DIRECTOR_WRAPS[mode];
        test_pack_t writer;
        seek_fixture(&writer, wrap);
        put_blocks(&writer, "gallop");
        asset_pack_t pack;
        open_pack(&writer, &pack);
        const entity_t played = load(&pack), sought = load(&pack);
        scene_t* a = columns(played);
        scene_t* b = columns(sought);
        director_play(director_owner(played));
        uint32_t elapsed = 0;
        bool posed = false, skipped = false, blended = false;
        for (size_t i = 0; i < sizeof edges / sizeof *edges; i++) {
            for (uint32_t target = edges[i] - 1; target <= edges[i] + 1; target++) {
                for (; elapsed < target;) {
                    const uint32_t draw = (uint32_t)rng_below(&random, STEP_MAX) + 1;
                    const uint32_t dt = draw < target - elapsed ? draw : target - elapsed;
                    scene_animation_step(a, dt);
                    elapsed += dt;
                }
                director_seek(director_owner(sought), target);
                const uint32_t expected =
                    wrap == ANIM_LOOP ? target % DURATION : (target < DURATION ? target : DURATION);
                char message[80];
                (void)snprintf(message, sizeof message, "%s at %lu ms (edge %lu ms)",
                               wrap == ANIM_LOOP ? "loop" : "clamp", (unsigned long)target, (unsigned long)edges[i]);
                TEST_ASSERT_EQUAL_UINT32_MESSAGE(expected, director_time_ms(director_owner(played)), message);
                TEST_ASSERT_EQUAL_UINT32_MESSAGE(expected, director_time_ms(director_owner(sought)), message);
                const scene_animator_t* anim = &a->animators[SUBJECT];
                const bool due = anim->posed;
                TEST_ASSERT_GREATER_THAN_UINT32_MESSAGE(1, anim->interval, message);
                assert_director_pose(a, b, due, message);
                posed |= due;
                skipped |= !due;
                blended |= anim->layer.blended_ms < anim->layer.blend_ms;
                if (expected < FIRST_START) {
                    TEST_ASSERT_EQUAL_UINT8_MESSAGE(ANIM_LAYER_CLIP_NONE, anim->layer.current.clip, message);
                    const vec3f_t rest_position = vec3f_zero();
                    TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&rest_position,
                                                     &b->animators[SUBJECT].layer.shown.local[0].position,
                                                     sizeof rest_position, message);
                } else {
                    const int active = expected < SECOND_START ? 0 : expected < THIRD_START ? 1 : 2;
                    TEST_ASSERT_EQUAL_INT_MESSAGE(active, anim->layer.current.clip, message);
                }
            }
        }
        TEST_ASSERT_TRUE(posed && skipped && blended);
        const uint32_t rewind = SECOND_START + 1;
        const entity_t fresh = load(&pack);
        director_seek(director_owner(played), rewind);
        director_seek(director_owner(fresh), rewind);
        assert_director_pose(a, columns(fresh), true, wrap == ANIM_LOOP ? "loop rewind" : "clamp rewind");
        TEST_ASSERT_FALSE(a->animators[SUBJECT].director_pose_pending);
        TEST_ASSERT_EQUAL_UINT32(rewind, director_time_ms(director_owner(played)));

        const entity_t driven = scene_row_entity(a, SUBJECT);
        const char* const clips[] = {"idle", "walk", "gallop"};
        TEST_ASSERT_FALSE(animator_play(driven, 1, SECOND_BLEND));
        TEST_ASSERT_FALSE(animator_set_clips(driven, "rig", clips, sizeof clips / sizeof *clips, NULL));
        const animator_slot_t slots[] = {ANIMATOR_CURRENT, ANIMATOR_PREVIOUS};
        for (size_t i = 0; i < sizeof slots / sizeof *slots; i++) {
            TEST_ASSERT_FALSE(animator_set_speed(driven, slots[i], 0.5F));
            TEST_ASSERT_FALSE(animator_set_paused(driven, slots[i], true));
            TEST_ASSERT_FALSE(animator_seek(driven, slots[i], rewind));
        }
        release_fixture();
        fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
        open_pack(&writer, &pack);
        const entity_t manual = scene_row_entity(columns(load(&pack)), SUBJECT);
        TEST_ASSERT_TRUE(animator_set_clips(manual, "rig", clips, sizeof clips / sizeof *clips, NULL));
        TEST_ASSERT_TRUE(animator_play(manual, 0, 0));
        TEST_ASSERT_TRUE(animator_play(manual, 1, SECOND_BLEND));
        for (size_t i = 0; i < sizeof slots / sizeof *slots; i++) {
            TEST_ASSERT_TRUE(animator_set_speed(manual, slots[i], 0.5F));
            TEST_ASSERT_TRUE(animator_set_paused(manual, slots[i], true));
            TEST_ASSERT_TRUE(animator_seek(manual, slots[i], rewind));
        }
        release_fixture();
    }
}

static void
test_seek_matches_play_for_camera_and_manual_animator(void) {
    rng_t random;
    rng_seed(&random, RANDOM_SEED);
    for (size_t mode = 0; mode < sizeof DIRECTOR_WRAPS / sizeof *DIRECTOR_WRAPS; mode++) {
        const anim_wrap_t wrap = DIRECTOR_WRAPS[mode];
        test_pack_t writer;
        seek_fixture(&writer, wrap);
        asset_pack_t pack;
        open_pack(&writer, &pack);
        for (int i = 0; i < SAMPLES; i++) {
            const uint32_t target = (uint32_t)rng_below(&random, DURATION) + (i % 3) * DURATION;
            const entity_t played = load(&pack), sought = load(&pack);
            scene_t* a = columns(played);
            scene_t* b = columns(sought);
            director_play(director_owner(played));
            for (uint32_t elapsed = 0; elapsed < target;) {
                const uint32_t draw = (uint32_t)rng_below(&random, STEP_MAX) + 1;
                const uint32_t dt = draw < target - elapsed ? draw : target - elapsed;
                a->animators[SUBJECT].drawn_radius_px = INFINITY;
                scene_animation_step(a, dt);
                elapsed += dt;
            }
            scene_skins_settle(b);
            b->animators[SUBJECT].drawn_radius_px = INFINITY;
            TEST_ASSERT_TRUE(animator_seek(scene_row_entity(b, SUBJECT), ANIMATOR_CURRENT, target));
            director_seek(director_owner(sought), target);
            const uint32_t expected = wrap == ANIM_LOOP ? target % DURATION : (target < DURATION ? target : DURATION);
            TEST_ASSERT_EQUAL_UINT32(expected, director_time_ms(director_owner(played)));
            TEST_ASSERT_EQUAL_UINT32(director_time_ms(director_owner(played)),
                                     director_time_ms(director_owner(sought)));
            for (int e = 0; e < a->asset.entity_count; e++) {
                TEST_ASSERT_EQUAL_MEMORY(&a->locals[e].position, &b->locals[e].position, sizeof(vec3f_t));
                TEST_ASSERT_EQUAL_MEMORY(&a->locals[e].rotation, &b->locals[e].rotation, sizeof(quatf_t));
                TEST_ASSERT_EQUAL_MEMORY(&a->locals[e].scale, &b->locals[e].scale, sizeof(vec3f_t));
            }
            TEST_ASSERT_EQUAL_MEMORY(&a->cameras[0].lens, &b->cameras[0].lens, sizeof a->cameras[0].lens);
            const scene_skinned_renderer_t* x = &a->skinned_renderers[SUBJECT];
            const scene_skinned_renderer_t* y = &b->skinned_renderers[SUBJECT];
            TEST_ASSERT_NOT_NULL(x->palette);
            TEST_ASSERT_NOT_NULL(y->palette);
            TEST_ASSERT_EQUAL_MEMORY(x->palette, y->palette, x->skin.joint_count * sizeof(*x->palette));
            scene_release(sought);
            scene_release(played);
        }
        release_fixture();
    }
}

static void
test_directors_share_tracks_and_keep_independent_clocks(void) {
    test_pack_t writer;
    uint8_t* entry = fixture(&writer, 2, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
    test_pack_put16(clip + ANIM_TRACKS_AT_COUNT, 1);
    uint8_t* first = part_row(entry, SCENE_ASSET_DIRECTORS);
    first[SCENE_ASSET_DIRECTOR_AT_WRAP] = ANIM_LOOP;
    first[SCENE_ASSET_DIRECTOR_AT_FLAGS] = SCENE_ASSET_DIRECTOR_PLAY;

    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    const entity_t a = director_owner(root);
    const entity_t b = scene_row_entity(scene, SUBJECT);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    TEST_ASSERT_EQUAL_PTR(scene->directors[0].tracks, scene->directors[1].tracks);
    TEST_ASSERT_TRUE(director_playing(a));
    TEST_ASSERT_FALSE(director_playing(b));
    scene_animation_step(scene, DURATION / 2);
    TEST_ASSERT_EQUAL_UINT32(DURATION / 2, director_time_ms(a));
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(b));
    TEST_ASSERT_EQUAL_FLOAT(4.5F, scene->locals[CAMERA].position.x);
    TEST_ASSERT_EQUAL_FLOAT(3.0F, scene->locals[SUBJECT].position.x);
    director_seek(b, DURATION * 2);
    TEST_ASSERT_EQUAL_UINT32(DURATION, director_time_ms(b));
    TEST_ASSERT_EQUAL_UINT32(DURATION / 2, director_time_ms(a));
    TEST_ASSERT_EQUAL_FLOAT(4.5F, scene->locals[CAMERA].position.x);
    TEST_ASSERT_EQUAL_FLOAT(6.0F, scene->locals[SUBJECT].position.x);
    scene_animation_step(scene, DURATION / 2);
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(a));
    TEST_ASSERT_EQUAL_FLOAT(3.0F, scene->locals[CAMERA].position.x);
    TEST_ASSERT_EQUAL_FLOAT(6.0F, scene->locals[SUBJECT].position.x);
}

static void
test_director_resolves_a_child_under_its_bound_entity(void) {
    test_pack_t writer;
    uint8_t* entry = fixture(&writer, 1, 0, 0, 0, false, "red/child", POSITION, DURATION);
    test_pack_put16(part_row(entry, SCENE_ASSET_PARENTS) + CHILD * sizeof(uint16_t), SUBJECT);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    director_seek(director_owner(root), DURATION);
    TEST_ASSERT_EQUAL_FLOAT(6.0F, scene->locals[CHILD].position.x);
    TEST_ASSERT_EQUAL_FLOAT(4.0F, scene->locals[SUBJECT].position.x);
}

static const test_track_t WRITER_TRACKS[SCENE_COMPONENT_COUNT] = {
    [SCENE_COMPONENT_TRANSFORM] = {CAMERA_NAME, POSITION, ANIM_COMPONENT_TRANSFORM, ANIM_VALUE_VEC3, TIMES,
                                   CAMERA_VALUES, KEYS, ANIM_LINEAR},
    [SCENE_COMPONENT_LENS] = {CAMERA_NAME, "near_z", ANIM_COMPONENT_CAMERA, ANIM_VALUE_FLOAT, TIMES, NEAR_VALUES, KEYS,
                              ANIM_LINEAR},
    [SCENE_COMPONENT_ANIMATOR] = {"red", "clip", ANIM_COMPONENT_ANIMATOR, ANIM_VALUE_NAME, TIMES, BLOCK_NAMES, 1,
                                  ANIM_STEP},
};

static void
put_writer_track(test_pack_t* writer, int component) {
    uint8_t* clip = writer->bytes + writer->end - test_pack_aligned(CLIP_BYTES);
    test_tracks_header(clip, 1, DURATION);
    test_track_row(clip, 0, &WRITER_TRACKS[component]);
    if (component == SCENE_COMPONENT_ANIMATOR) {
        float value[ANIM_NAME_WIDTH];
        anim_name_encode(name_hash("idle"), value);
        test_pack_put_floats(clip + BLOCK_NAMES, value, ANIM_NAME_WIDTH);
    }
}

static void
test_component_writer_policy_follows_the_column(void) {
#define TEST_WRITER_ANY_WRITER                         false
#define TEST_WRITER_DIRECTOR_ONLY                      true
#define TEST_WRITER(name, table, count, prior, writer) [SCENE_COMPONENT_##name] = TEST_WRITER_##writer,
    const bool director_only[SCENE_COMPONENT_COUNT] = {SCENE_COMPONENT_LIST(TEST_WRITER)};
#undef TEST_WRITER
#undef TEST_WRITER_DIRECTOR_ONLY
#undef TEST_WRITER_ANY_WRITER
    for (int component = 0; component < SCENE_COMPONENT_COUNT; component++) {
        TEST_ASSERT_EQUAL_INT(director_only[component], scene_component_director_only(component));
        test_pack_t writer;
        fixture(&writer, 0, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
        put_writer_track(&writer, component);
        asset_pack_t pack;
        open_pack(&writer, &pack);
        const char* clips[] = {CLIP};
        const bool bound = animator_set_clips(director_owner(load(&pack)), NULL, clips, 1, NULL);
        TEST_ASSERT_EQUAL_INT(!director_only[component], bound);
        release_fixture();
    }
}

static void
test_two_directors_cannot_write_the_same_field(void) {
    const struct {
        int component;
        const char* what;
    } cases[] = {
        {SCENE_COMPONENT_ANIMATOR, "red:ANMR.clip"},
        {SCENE_COMPONENT_TRANSFORM, "camera:TRNS.position"},
    };

    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        test_pack_t writer;
        uint8_t* entry = fixture(&writer, 2, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
        put_writer_track(&writer, cases[i].component);
        uint8_t* second =
            part_row(entry, SCENE_ASSET_DIRECTOR_BINDINGS) + ROLE_COUNT * SCENE_ASSET_DIRECTOR_BINDING_SIZE;
        test_pack_put16(second + SCENE_ASSET_DIRECTOR_BINDING_AT_ENTITY, CAMERA);
        asset_pack_t pack;
        open_pack(&writer, &pack);
        scene_failure_t failure;
        TEST_ASSERT_TRUE(scene_failure(load(&pack), &failure));
        TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, failure.status);
        TEST_ASSERT_EQUAL_STRING(cases[i].what, failure.what);
        release_fixture();
    }
}

static void
test_clock_and_immediate_seek(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    TEST_ASSERT_FALSE(director_playing(director_owner(root)));
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(director_owner(root)));
    TEST_ASSERT_EQUAL_UINT32(DURATION, director_duration_ms(director_owner(root)));
    TEST_ASSERT_EQUAL_FLOAT(3.0F, scene->locals[CAMERA].position.x);
    director_play(director_owner(root));
    scene_animation_step(scene, DURATION / 2);
    TEST_ASSERT_EQUAL_UINT32(DURATION / 2, director_time_ms(director_owner(root)));
    director_pause(director_owner(root));
    scene_animation_step(scene, DURATION);
    TEST_ASSERT_EQUAL_UINT32(DURATION / 2, director_time_ms(director_owner(root)));
    TEST_ASSERT_TRUE(camera_activate(scene_row_entity(scene, CAMERA)));
    render_context_t* render = render_context_main();
    render->kept = true;
    scene_set_paused(true);
    director_seek(director_owner(root), UINT32_MAX);
    TEST_ASSERT_FALSE(render->kept);
    TEST_ASSERT_EQUAL_UINT32(DURATION, director_time_ms(director_owner(root)));
    TEST_ASSERT_EQUAL_FLOAT(6.0F, scene->locals[CAMERA].position.x);
    TEST_ASSERT_NOT_NULL(scene->skinned_renderers[SUBJECT].palette);
    scene_set_paused(false);
    director_play(director_owner(root));
    scene_animation_step(scene, UINT32_MAX);
    TEST_ASSERT_TRUE(director_playing(director_owner(root)));
    TEST_ASSERT_EQUAL_UINT32(DURATION, director_time_ms(director_owner(root)));
}

static void
test_zero_duration_loop_holds_zero(void) {
    test_pack_t writer;
    uint8_t* entry = fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, 0);
    part_row(entry, SCENE_ASSET_DIRECTORS)[SCENE_ASSET_DIRECTOR_AT_WRAP] = ANIM_LOOP;
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    director_play(director_owner(root));
    director_seek(director_owner(root), UINT32_MAX);
    scene_animation_step(columns(root), UINT32_MAX);
    TEST_ASSERT_TRUE(director_playing(director_owner(root)));
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(director_owner(root)));
    TEST_ASSERT_EQUAL_FLOAT(3.0F, columns(root)->locals[CAMERA].position.x);
}

static void
test_scene_without_a_director_ignores_controls(void) {
    test_pack_t writer;
    fixture(&writer, 0, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    const transformf_t before = scene->locals[CAMERA];
    director_play(director_owner(root));
    director_seek(director_owner(root), DURATION);
    TEST_ASSERT_FALSE(director_playing(director_owner(root)));
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(director_owner(root)));
    TEST_ASSERT_EQUAL_UINT32(0, director_duration_ms(director_owner(root)));
    TEST_ASSERT_EQUAL_MEMORY(&before, &scene->locals[CAMERA], sizeof before);
    director_pause(director_owner(root));
}

static void
test_load_names_the_failing_clip_field_or_table(void) {
    static const struct {
        const char* path;
        const char* field;
        const char* what;
        bool missing, property, position, aim, hinge;
    } cases[] = {
        {CAMERA_NAME, POSITION, "missing", .missing = true},
        {.path = "missing", .field = POSITION, .what = "missing:TRNS.position"},
        {.path = "camera/missing", .field = POSITION, .what = "camera/missing:TRNS.position"},
        {.path = CAMERA_NAME, .field = "missing", .what = "camera:TRNS.missing"},
        {.path = ANIM_TARGET_SELF, .field = POSITION, .what = ANIM_TARGET_SELF ":TRNS.position"},
        {CAMERA_NAME, POSITION, ANIM_TARGET_SELF ":TRNS.position", .property = true},
        {CAMERA_NAME, POSITION, "constraint", .position = true},
        {CAMERA_NAME, POSITION, "constraint", .aim = true},
        {CAMERA_NAME, POSITION, "hinge", .hinge = true},
    };

    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        test_pack_t writer;
        uint8_t* entry = fixture(&writer, 1, cases[i].position, cases[i].aim, cases[i].hinge, cases[i].property,
                                 cases[i].path, cases[i].field, DURATION);
        if (cases[i].missing) {
            uint8_t* clip = part_row(entry, SCENE_ASSET_DIRECTORS) + SCENE_ASSET_DIRECTOR_AT_CLIP;
            memset(clip, 0, ASSET_NAME_MAX);
            memcpy(clip, cases[i].what, strlen(cases[i].what));
        }
        asset_pack_t pack;
        open_pack(&writer, &pack);
        scene_failure_t failure;
        TEST_ASSERT_TRUE(scene_failure(load(&pack), &failure));
        const bool unsupported = cases[i].position || cases[i].aim || cases[i].hinge;
        TEST_ASSERT_EQUAL_INT(unsupported ? SCENE_ERR_UNSUPPORTED : SCENE_ERR_ASSET, failure.status);
        TEST_ASSERT_EQUAL_INT(unsupported        ? ASSET_OK
                              : cases[i].missing ? ASSET_ERR_NOT_FOUND
                                                 : ASSET_ERR_FORMAT,
                              failure.asset);
        TEST_ASSERT_EQUAL_STRING(cases[i].what, failure.what);
        release_fixture();
    }
}

static void
test_scne_validates_every_new_table(void) {
    test_pack_t writer;
    uint8_t* entry = fixture(&writer, 2, 2, 2, 2, false, CAMERA_NAME, POSITION, DURATION);
    const asset_view_t view = {.data = entry,
                               .size = (uint32_t)(part_row(entry, SCENE_ASSET_HINGES) - entry)
                                       + 2 * sizeof(scene_asset_hinge_t)};
    scene_asset_t* asset = suite_test_calloc(1, sizeof(*asset));
    static const scene_asset_part_t parts[] = {SCENE_ASSET_DIRECTORS, SCENE_ASSET_POSITION_CONSTRAINTS,
                                               SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_HINGES};
    static const size_t strides[] = {sizeof(scene_asset_director_t), sizeof(scene_asset_position_constraint_t),
                                     sizeof(scene_asset_aim_constraint_t), sizeof(scene_asset_hinge_t)};
    for (size_t i = 0; i < sizeof parts / sizeof *parts; i++) {
        uint8_t* row = part_row(entry, parts[i]);
        memcpy(row + strides[i], row, strides[i]);
        uint8_t* count = entry + SCENE_ASSET_AT_COUNTS + parts[i] * sizeof(uint16_t);
        test_pack_put16(count, 1);
    }
    test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + SCENE_ASSET_DIRECTOR_BINDINGS * sizeof(uint16_t), ROLE_COUNT);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(view, asset));

    const asset_view_t incomplete_header = {.data = entry, .size = SCENE_ASSET_HEADER_SIZE - 1};
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_BOUNDS, scene_asset_open(incomplete_header, asset));
    uint8_t* source = part_row(entry, SCENE_ASSET_CONSTRAINT_SOURCES);
    const name_hash_t bad_targets[] = {name_hash("absent"), NAME_HASH_NONE};
    for (size_t i = 0; i < sizeof bad_targets / sizeof *bad_targets; i++) {
        test_pack_put32(source + SCENE_ASSET_CONSTRAINT_SOURCE_AT_TARGET, bad_targets[i]);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, scene_asset_open(view, asset));
    }
    test_pack_put32(source + SCENE_ASSET_CONSTRAINT_SOURCE_AT_TARGET, name_hash(CAMERA_NAME));
    const float zero = 0.0F;
    test_pack_put_floats(source + SCENE_ASSET_CONSTRAINT_SOURCE_AT_WEIGHT, &zero, 1);
    uint8_t* hinge = part_row(entry, SCENE_ASSET_HINGES);
    test_pack_put_floats(hinge + SCENE_ASSET_HINGE_AT_MIN, &zero, 1);
    test_pack_put_floats(hinge + SCENE_ASSET_HINGE_AT_MAX, &zero, 1);
    const float inside[] = {1.00004F, 0, 0};
    test_pack_put_floats(hinge + SCENE_ASSET_HINGE_AT_AXIS, inside, 3);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(view, asset));
    const float outside[] = {0.9999856352806091F, 0.011344963684678078F, 0};
    test_pack_put_floats(hinge + SCENE_ASSET_HINGE_AT_AXIS, outside, 3);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, scene_asset_open(view, asset));
    const float unit[] = {0, 0, 1};
    test_pack_put_floats(hinge + SCENE_ASSET_HINGE_AT_AXIS, unit, 3);

    enum { PREVIOUS_VERSION = 6, BAD_CODE = UINT8_MAX };

    test_pack_put16(entry, PREVIOUS_VERSION);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_VERSION, scene_asset_open(view, asset));
    test_pack_put16(entry, SCENE_ASSET_VERSION);
    for (size_t i = 0; i < sizeof parts / sizeof *parts; i++) {
        uint8_t* count = entry + SCENE_ASSET_AT_COUNTS + parts[i] * sizeof(uint16_t);
        test_pack_put16(count, 2);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, scene_asset_open(view, asset));
        test_pack_put16(count, 1);
    }

    static const struct {
        scene_asset_part_t part;
        size_t offset;
        uint8_t bad;
    } bytes[] = {
        {SCENE_ASSET_DIRECTORS, SCENE_ASSET_DIRECTOR_AT_CLIP, 0},
        {SCENE_ASSET_DIRECTORS, SCENE_ASSET_DIRECTOR_AT_WRAP, BAD_CODE},
        {SCENE_ASSET_DIRECTORS, SCENE_ASSET_DIRECTOR_AT_PAD, 1},
        {SCENE_ASSET_DIRECTORS, SCENE_ASSET_DIRECTOR_AT_FLAGS, BAD_CODE},
        {SCENE_ASSET_DIRECTORS, SCENE_ASSET_DIRECTOR_AT_BINDING_FIRST, 1},
        {SCENE_ASSET_DIRECTOR_BINDINGS, SCENE_ASSET_DIRECTOR_BINDING_AT_ENTITY, BAD_CODE},
        {SCENE_ASSET_DIRECTOR_BINDINGS, SCENE_ASSET_DIRECTOR_BINDING_AT_PAD, 1},
        {SCENE_ASSET_POSITION_CONSTRAINTS, SCENE_ASSET_POSITION_CONSTRAINT_AT_ENTITY, BAD_CODE},
        {SCENE_ASSET_POSITION_CONSTRAINTS, SCENE_ASSET_POSITION_CONSTRAINT_AT_BINDING_MODE, BAD_CODE},
        {SCENE_ASSET_POSITION_CONSTRAINTS, SCENE_ASSET_POSITION_CONSTRAINT_AT_PAD, 1},
        {SCENE_ASSET_POSITION_CONSTRAINTS, SCENE_ASSET_POSITION_CONSTRAINT_AT_SOURCE_COUNT, 0},
        {SCENE_ASSET_POSITION_CONSTRAINTS, SCENE_ASSET_POSITION_CONSTRAINT_AT_SOURCE_COUNT,
         SCENE_CONSTRAINT_SOURCES_MAX + 1},
        {SCENE_ASSET_POSITION_CONSTRAINTS, SCENE_ASSET_POSITION_CONSTRAINT_AT_SOURCE_FIRST, 1},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_WORLD_UP_TYPE, BAD_CODE},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_WORLD_UP_TYPE, SCENE_ASSET_WORLD_UP_OBJECT_UP},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_WORLD_UP_OBJECT, 0},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_SOURCE_FIRST, 1},
        {SCENE_ASSET_HINGES, SCENE_ASSET_HINGE_AT_ENTITY, BAD_CODE},
        {SCENE_ASSET_HINGES, SCENE_ASSET_HINGE_AT_PAD, 1},
    };

    for (size_t i = 0; i < sizeof bytes / sizeof *bytes; i++) {
        uint8_t* at = part_row(entry, bytes[i].part) + bytes[i].offset;
        const uint8_t good = *at;
        *at = bytes[i].bad;
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, scene_asset_open(view, asset));
        *at = good;
    }

    static const struct {
        scene_asset_part_t part;
        size_t offset;
        float bad;
    } floats[] = {
        {SCENE_ASSET_POSITION_CONSTRAINTS, SCENE_ASSET_POSITION_CONSTRAINT_AT_TRANSLATION_OFFSET, NAN},
        {SCENE_ASSET_POSITION_CONSTRAINTS, SCENE_ASSET_POSITION_CONSTRAINT_AT_WEIGHT, -0.5F},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_WEIGHT, 1.5F},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_AIM_VECTOR + offsetof(vec3f_t, z), 0.0F},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_UP_VECTOR + offsetof(vec3f_t, y), 0.0F},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_WORLD_UP_VECTOR, INFINITY},
        {SCENE_ASSET_AIM_CONSTRAINTS, SCENE_ASSET_AIM_CONSTRAINT_AT_ROTATION_OFFSET, NAN},
        {SCENE_ASSET_CONSTRAINT_SOURCES, SCENE_ASSET_CONSTRAINT_SOURCE_AT_WEIGHT, 1.5F},
        {SCENE_ASSET_HINGES, SCENE_ASSET_HINGE_AT_AXIS, 1.0F},
        {SCENE_ASSET_HINGES, SCENE_ASSET_HINGE_AT_AXIS, NAN},
        {SCENE_ASSET_HINGES, SCENE_ASSET_HINGE_AT_MIN, 2.0F},
        {SCENE_ASSET_HINGES, SCENE_ASSET_HINGE_AT_MIN, -INFINITY},
        {SCENE_ASSET_HINGES, SCENE_ASSET_HINGE_AT_MAX, INFINITY},
        {SCENE_ASSET_HINGES, SCENE_ASSET_HINGE_AT_ANGLE, NAN},
    };

    for (size_t i = 0; i < sizeof floats / sizeof *floats; i++) {
        uint8_t* at = part_row(entry, floats[i].part) + floats[i].offset;
        float good;
        memcpy(&good, at, sizeof good);
        test_pack_put_floats(at, &floats[i].bad, 1);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, scene_asset_open(view, asset));
        test_pack_put_floats(at, &good, 1);
    }
}

static void
test_director_leaves_resting_transforms_clean(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    const uint32_t resting[] = {0, DURATION};
    for (size_t i = 0; i < sizeof resting / sizeof *resting; i++) {
        director_seek(director_owner(root), resting[i]);
        scene->flags[CAMERA] &= (uint8_t)~SCENE_FLAG_CHANGED;
        scene->locals[CAMERA].cached = true;
        scene_director_step(scene, DURATION);
        TEST_ASSERT_EQUAL_UINT8(0, scene->flags[CAMERA] & SCENE_FLAG_CHANGED);
        TEST_ASSERT_TRUE(scene->locals[CAMERA].cached);
        director_play(director_owner(root));
    }
}

static void
test_runtime_animator_cannot_take_director_field(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    const char* clips[] = {CLIP};
    scene_failure_t failure;
    TEST_ASSERT_FALSE(animator_set_clips(scene_row_entity(scene, CAMERA), NULL, clips, 1, &failure));
    TEST_ASSERT_EQUAL_STRING("camera:TRNS.position", failure.what);
    director_seek(director_owner(root), DURATION / 2);
    const transformf_t at_middle = scene->locals[CAMERA];
    director_seek(director_owner(root), DURATION / 2);
    TEST_ASSERT_EQUAL_MEMORY(&at_middle, &scene->locals[CAMERA], sizeof at_middle);
}

static void
test_camera_cut_on_loop_wrap(void) {
    test_pack_t writer;
    uint8_t* entry = fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    part_row(entry, SCENE_ASSET_DIRECTORS)[SCENE_ASSET_DIRECTOR_AT_WRAP] = ANIM_LOOP;
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    TEST_ASSERT_TRUE(camera_activate(scene_row_entity(scene, CAMERA)));
    render_context_t* render = render_context_main();
    render->kept = true;
    director_play(director_owner(root));
    scene_director_step(scene, DURATION - 1);
    TEST_ASSERT_TRUE(render->kept);
    scene_director_step(scene, 1);
    TEST_ASSERT_FALSE(render->kept);
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(director_owner(root)));
    render->kept = true;
    scene_director_step(scene, 2 * DURATION);
    TEST_ASSERT_FALSE(render->kept);
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(director_owner(root)));
    const entity_t other = scene_load_from(&pack, SCENE_TEST_STATIC_ID);
    TEST_ASSERT_TRUE(camera_activate(scene_row_entity(columns(other), CAMERA)));
    render->kept = true;
    director_seek(director_owner(root), DURATION / 2);
    TEST_ASSERT_TRUE(render->kept);
    scene_director_step(scene, DURATION);
    TEST_ASSERT_TRUE(render->kept);
}

static void
test_director_seek_clears_fraction(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    anim_playhead_t* clock = &columns(root)->directors[0].clock;
    TEST_ASSERT_TRUE(anim_playhead_set_speed(clock, 0.5F));
    director_play(director_owner(root));
    scene_director_step(columns(root), 1);
    TEST_ASSERT_NOT_EQUAL(0, clock->fraction);
    director_seek(director_owner(root), DURATION / 2);
    TEST_ASSERT_EQUAL_UINT16(0, clock->fraction);
}

static void
test_scene_rejects_overlapping_tables(void) {
    test_pack_t writer;
    uint8_t* entry = fixture(&writer, 1, 1, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    const asset_view_t view = {.data = entry, .size = (uint32_t)(part_row(entry, SCENE_ASSET_HINGES) - entry)};

    enum { TABLE = SCENE_ASSET_AT_OFFSETS + SCENE_ASSET_SETTINGS * sizeof(uint32_t) };

    scene_asset_t asset;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(view, &asset));
    const uint32_t overlap = (uint32_t)(part_row(entry, SCENE_ASSET_POSITION_CONSTRAINTS) - entry);
    test_pack_put32(entry + TABLE, overlap);
    TEST_ASSERT_NOT_EQUAL(ASSET_OK, scene_asset_open(view, &asset));
}

static void
test_director_refuses_duplicate_tracks(void) {
    const test_track_t duplicate = {
        CAMERA_NAME, POSITION, ANIM_COMPONENT_TRANSFORM, ANIM_VALUE_VEC3, TIMES, CAMERA_VALUES, KEYS, ANIM_LINEAR};
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
    test_track_row(clip, 1, &duplicate);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    scene_failure_t failure;
    TEST_ASSERT_TRUE(scene_failure(load(&pack), &failure));
    TEST_ASSERT_EQUAL_STRING("camera:TRNS.position", failure.what);
}

static void
test_scene_writers_refuse_bad_lens_keys(void) {
    for (int director = 0; director <= 1; director++) {
        test_pack_t writer;
        fixture(&writer, director, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
        uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
        const float invalid = 0.0F;
        test_pack_put_floats(clip + NEAR_VALUES + sizeof(float), &invalid, 1);
        asset_pack_t pack;
        open_pack(&writer, &pack);
        const entity_t root = load(&pack);
        scene_failure_t failure;
        if (director) {
            TEST_ASSERT_TRUE(scene_failure(root, &failure));
        } else {
            const char* clips[] = {CLIP};
            const entity_t camera = scene_row_entity(columns(root), CAMERA);
            TEST_ASSERT_FALSE(animator_set_clips(camera, NULL, clips, 1, &failure));
        }
        TEST_ASSERT_EQUAL_STRING("camera:CAMR.near_z", failure.what);
        release_fixture();
    }
}

static void
test_unsupported_rows_without_director(void) {
    for (int hinge = 0; hinge <= 1; hinge++) {
        test_pack_t writer;
        fixture(&writer, 0, !hinge, 0, hinge, false, CAMERA_NAME, POSITION, DURATION);
        asset_pack_t pack;
        open_pack(&writer, &pack);
        scene_failure_t failure;
        TEST_ASSERT_TRUE(scene_failure(load(&pack), &failure));
        TEST_ASSERT_EQUAL_INT(SCENE_ERR_UNSUPPORTED, failure.status);
        TEST_ASSERT_EQUAL_INT(ASSET_OK, failure.asset);
        TEST_ASSERT_EQUAL_STRING(hinge ? "hinge" : "constraint", failure.what);
        release_fixture();
    }
}

static void
test_clamp_samples_fractional_final_step_key(void) {
    enum { CLAMP_MS = 100 };

    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, CLAMP_MS);
    uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
    const float times[] = {0.0F, 0.1004F};
    test_pack_put_floats(clip + TIMES, times, KEYS);
    clip[TEST_TRACKS_HEADER_SIZE + ANIM_TRACKS_ROW_INTERP] = ANIM_STEP;
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    const scene_t* scene = columns(root);
    director_seek(director_owner(root), CLAMP_MS - 1);
    TEST_ASSERT_EQUAL_FLOAT(3.0F, scene->locals[CAMERA].position.x);
    director_seek(director_owner(root), CLAMP_MS);
    TEST_ASSERT_EQUAL_FLOAT(6.0F, scene->locals[CAMERA].position.x);
}

static void
test_property_clamp_samples_fractional_final_step_key(void) {
    enum { CLAMP_MS = 100 };

    test_pack_t writer;
    fixture(&writer, 0, 0, 0, 0, true, CAMERA_NAME, POSITION, CLAMP_MS);
    uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
    const float times[] = {0.0F, 0.1004F};
    test_pack_put_floats(clip + TIMES, times, KEYS);
    clip[TEST_TRACKS_HEADER_SIZE + ANIM_TRACKS_ROW_INTERP] = ANIM_STEP;
    asset_pack_t pack;
    open_pack(&writer, &pack);
    scene_t* scene = columns(load(&pack));
    const entity_t camera = scene_row_entity(scene, CAMERA);
    const char* clips[] = {CLIP};
    TEST_ASSERT_TRUE(animator_set_clips(camera, NULL, clips, 1, NULL));
    scene->animators[CAMERA].wrap = ANIM_CLAMP;
    TEST_ASSERT_TRUE(animator_play(camera, 0, 0));
    TEST_ASSERT_TRUE(animator_seek(camera, ANIMATOR_CURRENT, CLAMP_MS - 1));
    TEST_ASSERT_EQUAL_FLOAT(3.0F, scene->locals[CAMERA].position.x);
    scene_animation_step(scene, 1);
    TEST_ASSERT_EQUAL_FLOAT(6.0F, scene->locals[CAMERA].position.x);
}

static void
test_director_and_disabled_animator_seek_to_the_same_boundary(void) {
    for (size_t mode = 0; mode < sizeof DIRECTOR_WRAPS / sizeof *DIRECTOR_WRAPS; mode++) {
        const anim_wrap_t wrap = DIRECTOR_WRAPS[mode];
        test_pack_t writer;
        uint8_t* entry = fixture(&writer, 1, 0, 0, 0, true, "red", POSITION, DURATION);
        part_row(entry, SCENE_ASSET_DIRECTORS)[SCENE_ASSET_DIRECTOR_AT_WRAP] = wrap;
        part_row(entry, SCENE_ASSET_ANIMATORS)[offsetof(scene_asset_animator_t, wrap)] = wrap;
        uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
        test_pack_put16(clip + ANIM_TRACKS_AT_COUNT, 1);
        asset_pack_t pack;
        open_pack(&writer, &pack);
        const entity_t root = load(&pack);
        scene_t* scene = columns(root);
        const entity_t camera = scene_row_entity(scene, CAMERA);
        entity_set_enabled(camera, false);
        const uint32_t target = DURATION + DURATION / 2;
        director_seek(director_owner(root), target);
        TEST_ASSERT_TRUE(animator_seek(camera, ANIMATOR_CURRENT, target));
        const uint32_t expected = wrap == ANIM_LOOP ? DURATION / 2 : DURATION;
        TEST_ASSERT_EQUAL_UINT32(expected, director_time_ms(director_owner(root)));
        TEST_ASSERT_EQUAL_UINT32(expected, scene->animators[CAMERA].layer.current.playhead.t_ms);
        release_fixture();
    }
}

static void
test_animator_and_director_can_write_different_camera_fields(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, true, CAMERA_NAME, POSITION, DURATION);
    uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
    const test_track_t lens = {CAMERA_NAME, "near_z",   ANIM_COMPONENT_CAMERA, ANIM_VALUE_FLOAT, TIMES, NEAR_VALUES,
                               KEYS,        ANIM_LINEAR};
    test_track_row(clip, 0, &lens);
    test_pack_put16(clip + ANIM_TRACKS_AT_COUNT, 1);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    const scene_t* scene = columns(root);
    director_seek(director_owner(root), DURATION);
    TEST_ASSERT_EQUAL_FLOAT(0.5F, scene->cameras[0].lens.near_z);
    TEST_ASSERT_TRUE(animator_seek(scene_row_entity(scene, CAMERA), ANIMATOR_CURRENT, DURATION / 2));
    TEST_ASSERT_EQUAL_FLOAT(2.5F, scene->locals[CAMERA].position.x);
}

static void
test_nondriven_active_camera_keeps_history(void) {
    test_pack_t writer;
    uint8_t* entry = fixture(&writer, 1, 0, 0, 0, false, "red", POSITION, DURATION);
    part_row(entry, SCENE_ASSET_DIRECTORS)[SCENE_ASSET_DIRECTOR_AT_WRAP] = ANIM_LOOP;
    uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
    test_pack_put16(clip + ANIM_TRACKS_AT_COUNT, 1);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    TEST_ASSERT_TRUE(camera_activate(scene_row_entity(scene, CAMERA)));
    render_context_t* render = render_context_main();
    render->kept = true;
    director_seek(director_owner(root), DURATION / 2);
    TEST_ASSERT_TRUE(render->kept);
    director_play(director_owner(root));
    scene_director_step(scene, DURATION);
    TEST_ASSERT_TRUE(render->kept);
}

static void
test_director_clip_type_root_and_empty_tracks(void) {
    for (int i = 0; i < 3; i++) {
        test_pack_t writer;
        uint8_t* entry = fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
        const bool wrong_type = i == 0;
        const bool wrong_root = i == 1;
        uint8_t* clip = writer.bytes + writer.end - test_pack_aligned(CLIP_BYTES);
        if (wrong_type) {
            memcpy(part_row(entry, SCENE_ASSET_DIRECTORS) + SCENE_ASSET_DIRECTOR_AT_CLIP,
                   (const char[ASSET_NAME_MAX]){"red"}, ASSET_NAME_MAX);
        } else if (wrong_root) {
            clip[ANIM_TRACKS_AT_ROOT] = ANIM_ROOT_SKELETON;
        } else {
            test_pack_put16(clip + ANIM_TRACKS_AT_COUNT, 0);
        }
        asset_pack_t pack;
        open_pack(&writer, &pack);
        const entity_t root = load(&pack);
        if (wrong_type || wrong_root) {
            scene_failure_t failure;
            TEST_ASSERT_TRUE(scene_failure(root, &failure));
            TEST_ASSERT_EQUAL_INT(wrong_type ? ASSET_ERR_TYPE : ASSET_ERR_FORMAT, failure.asset);
            TEST_ASSERT_EQUAL_STRING(wrong_type ? "red" : CLIP, failure.what);
        } else {
            TEST_ASSERT_NOT_NULL(columns(root));
            director_seek(director_owner(root), DURATION);
            TEST_ASSERT_EQUAL_UINT32(DURATION, director_time_ms(director_owner(root)));
        }
        release_fixture();
    }
}

static void
test_refused_scene_leaves_lender_untouched(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, true, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    arena = memory_alloc(ARENA_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(arena);
    (void)scene_set_take(lend_director_memory);
    for (int attempt = 0; attempt < SCENE_ROOTS_MAX; attempt++) {
        const entity_t refused = load(&pack);
        scene_failure_t failure;
        TEST_ASSERT_TRUE(scene_failure(refused, &failure));
        TEST_ASSERT_EQUAL_STRING(ANIM_TARGET_SELF ":TRNS.position", failure.what);
        TEST_ASSERT_EQUAL_size_t(0, arena_used);
        for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
            TEST_ASSERT_NULL(scene_roots[i].scene);
        }
        scene_release(refused);
    }
    const entity_t good = scene_load_from(&pack, SCENE_TEST_STATIC_ID);
    TEST_ASSERT_NOT_NULL(columns(good));
}

static void
test_pause_seek_backwards_and_preview(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    const entity_t fresh = load(&pack);
    scene_t* scene = columns(root);
    director_play(director_owner(root));
    scene_animation_step(scene, DURATION - 1);
    TEST_ASSERT_EQUAL_UINT32(DURATION / 2, preview_director(director_owner(root)));
    TEST_ASSERT_FALSE(director_playing(director_owner(root)));
    director_seek(director_owner(fresh), DURATION / 2);
    const vec3f_t expected = columns(fresh)->locals[CAMERA].position;
    TEST_ASSERT_EQUAL_MEMORY(&expected, &scene->locals[CAMERA].position, sizeof expected);
    director_seek(director_owner(root), DURATION / 4);
    TEST_ASSERT_EQUAL_FLOAT(3.75F, scene->locals[CAMERA].position.x);
    scene_animation_step(scene, DURATION);
    TEST_ASSERT_EQUAL_UINT32(DURATION / 4, director_time_ms(director_owner(root)));
    TEST_ASSERT_EQUAL_FLOAT(3.75F, scene->locals[CAMERA].position.x);

    director_play(director_owner(root));
    scene_set_paused(true);
    director_seek(director_owner(root), DURATION / 2);
    TEST_ASSERT_EQUAL_MEMORY(&expected, &scene->locals[CAMERA].position, sizeof expected);
    scene_set_paused(false);
}

static void
test_director_boundaries_seek_and_step(void) {
    const uint32_t times[] = {0, DURATION - 1, DURATION, 2 * DURATION + DURATION / 2};
    for (int wrap = ANIM_CLAMP; wrap <= ANIM_LOOP; wrap++) {
        test_pack_t writer;
        uint8_t* entry = fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
        part_row(entry, SCENE_ASSET_DIRECTORS)[SCENE_ASSET_DIRECTOR_AT_WRAP] = wrap;
        asset_pack_t pack;
        open_pack(&writer, &pack);
        const entity_t root = load(&pack);
        const entity_t reference = load(&pack);
        scene_t* scene = columns(root);
        for (size_t i = 0; i < sizeof times / sizeof *times; i++) {
            director_seek(director_owner(root), 0);
            director_play(director_owner(root));
            scene_director_step(scene, times[i]);
            director_seek(director_owner(reference), times[i]);
            const uint32_t expected =
                wrap == ANIM_LOOP ? times[i] % DURATION : (times[i] < DURATION ? times[i] : DURATION);
            TEST_ASSERT_EQUAL_UINT32(expected, director_time_ms(director_owner(root)));
            TEST_ASSERT_EQUAL_UINT32(expected, director_time_ms(director_owner(reference)));
            TEST_ASSERT_EQUAL_MEMORY(&columns(reference)->locals[CAMERA].position, &scene->locals[CAMERA].position,
                                     sizeof(vec3f_t));
        }
        release_fixture();
    }
}

static void
test_director_on_nonroot_and_released_handles(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    const entity_t child = director_owner(root);
    director_play(child);
    TEST_ASSERT_TRUE(director_playing(child));
    director_seek(child, DURATION);
    director_pause(child);
    TEST_ASSERT_EQUAL_UINT32(DURATION, director_time_ms(child));
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(root));
    TEST_ASSERT_FALSE(director_playing(root));
    scene_release(root);
    scene_row_t row;
    TEST_ASSERT_NULL(scene_entity_peek(root, &row));
#if !defined(ESP_PLATFORM) || !CONFIG_LAUNCHER_DEVELOPMENT
    director_play(child);
    director_seek(child, DURATION);
    director_pause(child);
    TEST_ASSERT_FALSE(director_playing(child));
    TEST_ASSERT_EQUAL_UINT32(0, director_time_ms(child));
    TEST_ASSERT_EQUAL_UINT32(0, director_duration_ms(child));
#endif
}

#if !defined(DEVICE_BUILD)
static void
test_checkpoint_restores_director_clock_and_locals(void) {
    test_pack_t writer;
    fixture(&writer, 1, 0, 0, 0, false, CAMERA_NAME, POSITION, DURATION);
    asset_pack_t pack;
    open_pack(&writer, &pack);
    const entity_t root = load(&pack);
    scene_t* scene = columns(root);
    director_seek(director_owner(root), DURATION / 4);
    const vec3f_t expected = scene->locals[CAMERA].position;
    checkpoint_t saved = {0};
    scene_checkpoint_capture(&saved, scene);
    director_play(director_owner(root));
    director_seek(director_owner(root), DURATION / 2);
    const bool restored = checkpoint_restore(&saved);
    checkpoint_clear(&saved);
    TEST_ASSERT_TRUE(restored);
    TEST_ASSERT_EQUAL_UINT32(DURATION / 4, director_time_ms(director_owner(root)));
    TEST_ASSERT_FALSE(director_playing(director_owner(root)));
    TEST_ASSERT_EQUAL_MEMORY(&expected, &scene->locals[CAMERA].position, sizeof expected);
}

static void
test_keys_glb_blocks_play_through_scene_load(void) {
    enum { SWITCH_MS = 1003, BLEND_MS = 250 };

    suite_set_test_cleanup(release_fixture);
    test_asset_dir_use(".");
    const entity_t root = scene_load("keys_blocks");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    scene_t* scene = columns(root);
    const entity_t first = entity_find(root, name_hash("first"));
    scene_row_t row;
    TEST_ASSERT_EQUAL_PTR(scene->root, scene_entity_lookup(first, &row));
    const anim_layer_t* layer = &scene->animators[row].layer;
    director_play(first);
    scene_animation_step(scene, SWITCH_MS - 1);
    TEST_ASSERT_EQUAL_UINT8(0, layer->current.clip);
    scene_animation_step(scene, 1);
    TEST_ASSERT_EQUAL_UINT8(1, layer->current.clip);
    TEST_ASSERT_EQUAL_UINT8(0, layer->previous.clip);
    TEST_ASSERT_EQUAL_UINT32(BLEND_MS, layer->blend_ms);
    scene_animation_step(scene, BLEND_MS);
    TEST_ASSERT_EQUAL_UINT8(ANIM_LAYER_CLIP_NONE, layer->previous.clip);
}

static void
test_python_baked_v7_motion_row_layout(void) {
    suite_set_test_cleanup(release_fixture);
    asset_pack_t pack;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &probe_allocation));
    asset_view_t entry;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&pack, "motion", SCENE_ASSET, &entry));
    scene_asset_t asset;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(entry, &asset));
    TEST_ASSERT_EQUAL_UINT16(1, asset.director_count);
    TEST_ASSERT_EQUAL_STRING("probe", asset.directors[0].clip);
    TEST_ASSERT_EQUAL_UINT8(ANIM_LOOP, asset.directors[0].wrap);
    TEST_ASSERT_EQUAL_UINT16(CAMERA, asset.directors[0].entity);
    TEST_ASSERT_EQUAL_UINT16(1, asset.director_binding_count);
    TEST_ASSERT_EQUAL_UINT32(name_hash("lamp"), asset.director_bindings[0].track);
    TEST_ASSERT_EQUAL_UINT16(CAMERA, asset.director_bindings[0].entity);
    TEST_ASSERT_EQUAL_UINT16(1, asset.position_constraint_count);
    const scene_asset_position_constraint_t* position = asset.position_constraints;
    TEST_ASSERT_EQUAL_UINT16(CAMERA, position->entity);
    TEST_ASSERT_EQUAL_UINT8(SCENE_ASSET_BIND_LOCK_TO_TARGET_WITH_WORLD_UP, position->binding_mode);
    TEST_ASSERT_EQUAL_UINT8(2, position->source_count);
    TEST_ASSERT_EQUAL_FLOAT(3.0F, position->translation_offset.z);
    TEST_ASSERT_EQUAL_FLOAT(0.5F, position->weight);
    TEST_ASSERT_EQUAL_UINT16(1, asset.aim_constraint_count);
    const scene_asset_aim_constraint_t* aim = asset.aim_constraints;
    TEST_ASSERT_EQUAL_UINT16(CAMERA, aim->entity);
    TEST_ASSERT_EQUAL_UINT8(SCENE_ASSET_WORLD_UP_OBJECT_ROTATION_UP, aim->world_up_type);
    TEST_ASSERT_EQUAL_UINT16(CAMERA, aim->world_up_object);
    TEST_ASSERT_EQUAL_FLOAT(6.0F, aim->aim_vector.z);
    TEST_ASSERT_EQUAL_FLOAT(1.0F, aim->rotation_offset.w);
    TEST_ASSERT_EQUAL_UINT16(3, asset.source_count);
    TEST_ASSERT_EQUAL_UINT32(name_hash("red"), asset.sources[position->source_first].target);
    TEST_ASSERT_EQUAL_FLOAT(0.25F, asset.sources[position->source_first + 1].weight);
    TEST_ASSERT_EQUAL_UINT32(name_hash("green"), asset.sources[aim->source_first].target);
    TEST_ASSERT_EQUAL_UINT16(1, asset.hinge_count);
    const scene_asset_hinge_t* h = asset.hinges;
    TEST_ASSERT_EQUAL_UINT16(CAMERA, h->entity);
    TEST_ASSERT_EQUAL_FLOAT(1.0F, h->axis.y);
    TEST_ASSERT_EQUAL_FLOAT(-0.75F, h->min);
    TEST_ASSERT_EQUAL_FLOAT(0.75F, h->max);
    TEST_ASSERT_EQUAL_FLOAT(0.25F, h->angle);
}
#endif

static void
suite_scene_director(void) {
    scene_unload_all();
    const memory_take_fn lender = scene_set_take(NULL);
    RUN_TEST(test_animator_and_director_can_write_different_camera_fields);
    RUN_TEST(test_nondriven_active_camera_keeps_history);
    RUN_TEST(test_director_clip_type_root_and_empty_tracks);
    RUN_TEST(test_refused_scene_leaves_lender_untouched);
    RUN_TEST(test_pause_seek_backwards_and_preview);
    RUN_TEST(test_director_boundaries_seek_and_step);
    RUN_TEST(test_director_on_nonroot_and_released_handles);
#if !defined(DEVICE_BUILD)
    RUN_TEST(test_checkpoint_restores_director_clock_and_locals);
    RUN_TEST(test_python_baked_v7_motion_row_layout);
    RUN_TEST(test_keys_glb_blocks_play_through_scene_load);
#endif
    RUN_TEST(test_director_refuses_duplicate_tracks);
    RUN_TEST(test_scene_writers_refuse_bad_lens_keys);
    RUN_TEST(test_unsupported_rows_without_director);
    RUN_TEST(test_clamp_samples_fractional_final_step_key);
    RUN_TEST(test_property_clamp_samples_fractional_final_step_key);
    RUN_TEST(test_director_and_disabled_animator_seek_to_the_same_boundary);
    RUN_TEST(test_director_leaves_resting_transforms_clean);
    RUN_TEST(test_runtime_animator_cannot_take_director_field);
    RUN_TEST(test_camera_cut_on_loop_wrap);
    RUN_TEST(test_director_seek_clears_fraction);
    RUN_TEST(test_scene_rejects_overlapping_tables);
    RUN_TEST(test_director_refuses_animator_role_on_unskinned_entity);
    RUN_TEST(test_animator_track_load_errors_name_the_field);
    RUN_TEST(test_rejected_non_animator_row_names_the_binding);
    RUN_TEST(test_director_validates_rounded_block_times);
    RUN_TEST(test_seek_matches_play_at_the_same_millisecond);
    RUN_TEST(test_seek_matches_play_for_camera_and_manual_animator);
    RUN_TEST(test_directors_share_tracks_and_keep_independent_clocks);
    RUN_TEST(test_director_resolves_a_child_under_its_bound_entity);
    RUN_TEST(test_component_writer_policy_follows_the_column);
    RUN_TEST(test_two_directors_cannot_write_the_same_field);
    RUN_TEST(test_clock_and_immediate_seek);
    RUN_TEST(test_zero_duration_loop_holds_zero);
    RUN_TEST(test_scene_without_a_director_ignores_controls);
    RUN_TEST(test_load_names_the_failing_clip_field_or_table);
    RUN_TEST(test_scne_validates_every_new_table);
    scene_unload_all();
    (void)scene_set_take(lender);
}

SUITE_REGISTER(suite_scene_director);
