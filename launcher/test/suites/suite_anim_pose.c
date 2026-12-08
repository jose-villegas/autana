#include <float.h>
#include <stdlib.h>
#include <string.h>
#include "anim/anim_skeleton_format.h"
#include "anim/pose/anim_pose.h"
#include "suites.h"
#include "test_anim_tracks.h"
#include "unity.h"

enum { JOINTS = 3, BINDINGS = 3, ENTRY_BYTES = 512, TIMES = 360, VALUES = 364 };

static const anim_skeleton_joint_t JOINT_ROWS[] = {{0, ANIM_SKELETON_ROOT, 0}, {2, 0, 0}, {10, ANIM_SKELETON_ROOT, 0}};
static const float REST[][ANIM_SKELETON_REST_WIDTH] = {
    {2, 0, 0, 0, 0, 0, 1, 2, 2, 2},
    {0, 3, 0, 0, 0, 0, 1, 1, 1, 1},
    {0, 0, 4, 0, 0, 0, 1, 1, 1, 1},
};
static const anim_skeleton_t SKELETON = {JOINTS, JOINT_ROWS, REST, "a\0a/child\0b"};

typedef struct {
    transformf_t* local;
    mat4f_t* model;
    anim_pose_t pose;
} fixture_t;

static fixture_t
fixture(void) {
    fixture_t f = {.local = calloc(JOINTS, sizeof *f.local), .model = calloc(JOINTS, sizeof *f.model)};
    TEST_ASSERT_NOT_NULL(f.local);
    TEST_ASSERT_NOT_NULL(f.model);
    f.pose = (anim_pose_t){f.local, JOINTS};
    return f;
}

static void
release(fixture_t* f) {
    free(f->model);
    free(f->local);
}

static void
test_rest_and_multiple_roots(void) {
    fixture_t f = fixture();
    anim_pose_rest(&SKELETON, &f.pose);
    TEST_ASSERT_EQUAL_FLOAT(2, f.local[0].position.x);
    TEST_ASSERT_EQUAL_FLOAT(1, f.local[1].rotation.w);
    anim_pose_model(&SKELETON, &f.pose, f.model);
    TEST_ASSERT_EQUAL_FLOAT(2, f.model[1].m[0][3]);
    TEST_ASSERT_EQUAL_FLOAT(6, f.model[1].m[1][3]);
    TEST_ASSERT_EQUAL_FLOAT(4, f.model[2].m[2][3]);
    TEST_ASSERT_EQUAL_FLOAT(0, f.model[2].m[0][3]);
    release(&f);
}

static void
test_transition_blend_endpoints_midpoint_and_hemisphere(void) {
    fixture_t a = fixture(), b = fixture(), out = fixture();
    anim_pose_rest(&SKELETON, &a.pose);
    anim_pose_rest(&SKELETON, &b.pose);
    transformf_set_position(&b.local[0], (vec3f_t){6, 0, 0});
    transformf_set_scale(&b.local[0], (vec3f_t){4, 4, 4});
    transformf_set_rotation(&b.local[0], (quatf_t){0, 0, 1, 0});

    static const struct {
        float weight, position, z, w;
    } ENDPOINTS[] = {{0, 2, 0, 1}, {1, 6, 1, 0}};

    for (size_t i = 0; i < sizeof ENDPOINTS / sizeof ENDPOINTS[0]; i++) {
        anim_pose_blend(&a.pose, &b.pose, ENDPOINTS[i].weight, &out.pose);
        TEST_ASSERT_EQUAL_FLOAT(ENDPOINTS[i].position, out.local[0].position.x);
        TEST_ASSERT_EQUAL_FLOAT(ENDPOINTS[i].z, out.local[0].rotation.z);
        TEST_ASSERT_EQUAL_FLOAT(ENDPOINTS[i].w, out.local[0].rotation.w);
    }
    anim_pose_blend(&a.pose, &b.pose, 0.5F, &out.pose);
    TEST_ASSERT_EQUAL_FLOAT(4, out.local[0].position.x);
    TEST_ASSERT_EQUAL_FLOAT(3, out.local[0].scale.x);
    const vec3f_t turned = quatf_rotate(out.local[0].rotation, vec3f_unit_x());
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, 0, turned.x);
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, 1, turned.y);
    transformf_set_rotation(&b.local[0], (quatf_t){0, 0, 0, -1});
    anim_pose_blend(&a.pose, &b.pose, 0.5F, &a.pose);
    TEST_ASSERT_EQUAL_FLOAT(1, a.local[0].rotation.w);
    TEST_ASSERT_FALSE(a.local[0].cached);
    release(&out);
    release(&b);
    release(&a);
}

static void
assert_blend_vec3_matches_reference(vec3f_t a, vec3f_t b, float to, vec3f_t actual) {
    const float lhs[] = {a.x, a.y, a.z}, rhs[] = {b.x, b.y, b.z};
    const float got[] = {actual.x, actual.y, actual.z};
    for (unsigned i = 0; i < sizeof got / sizeof got[0]; i++) {
#ifdef ESP_PLATFORM
        const float expected = lhs[i] * (1.0F - to) + rhs[i] * to;
#else
        const float expected = (float)(lhs[i] * (1.0 - (double)to) + rhs[i] * (double)to);
#endif
        /* The weight complement and the first product each round before the fused sum. */
        const float slack = 2.0F * FLT_EPSILON * (fabsf(lhs[i]) + fabsf(rhs[i]));
        TEST_ASSERT_FLOAT_WITHIN(slack, expected, got[i]);
    }
}

static void
test_pose_blend_matches_trs_reference(void) {
    fixture_t a = fixture(), b = fixture(), out = fixture();
    static const float weights[] = {-1.0F, 0.0F, 0.3F, 1.0F / 3.0F, 0.999F, 1.0F, 2.0F};
    const quatf_t first = quatf_normalize((quatf_t){1, -2, 3, 4});
    const quatf_t second = quatf_normalize((quatf_t){-4, 3, -2, -1});
    for (size_t i = 0; i < sizeof weights / sizeof weights[0]; i++) {
        for (int j = 0; j < JOINTS; j++) {
            const float joint = (float)j;
            a.local[j] = (transformf_t){
                .position = {-3.7F, joint + 0.3F, -4.9F}, .rotation = first, .scale = {1.3F, -0.9F, joint + 7.2F}};
            b.local[j] = (transformf_t){
                .position = {joint - 0.2F, -16.7F, 0.3F}, .rotation = second, .scale = {-9.1F, 0.3F, 0.2F}};
            (void)transformf_matrix(&a.local[j]);
            (void)transformf_matrix(&out.local[j]);
        }
        anim_pose_blend(&a.pose, &b.pose, weights[i], &out.pose);
        for (int j = 0; j < JOINTS; j++) {
            const float to = mathf_clamp(weights[i], 0.0F, 1.0F);
            const quatf_t rotation = quatf_nlerp(a.local[j].rotation, b.local[j].rotation, to);
            assert_blend_vec3_matches_reference(a.local[j].position, b.local[j].position, to, out.local[j].position);
            assert_blend_vec3_matches_reference(a.local[j].scale, b.local[j].scale, to, out.local[j].scale);
            TEST_ASSERT_EQUAL_INT(0, memcmp(&rotation, &out.local[j].rotation, sizeof rotation));
            TEST_ASSERT_FALSE(out.local[j].cached);
        }
        anim_pose_blend(&a.pose, &b.pose, weights[i], &a.pose);
        for (int j = 0; j < JOINTS; j++) {
            TEST_ASSERT_EQUAL_INT(0, memcmp(&out.local[j].position, &a.local[j].position, sizeof(vec3f_t)));
            TEST_ASSERT_EQUAL_INT(0, memcmp(&out.local[j].rotation, &a.local[j].rotation, sizeof(quatf_t)));
            TEST_ASSERT_EQUAL_INT(0, memcmp(&out.local[j].scale, &a.local[j].scale, sizeof(vec3f_t)));
            TEST_ASSERT_FALSE(a.local[j].cached);
        }
    }
    release(&out);
    release(&b);
    release(&a);
}

static void
test_skeleton_binding_failure_index_and_sampling(void) {
    fixture_t f = fixture();
    uint8_t* entry = calloc(1, ENTRY_BYTES);
    TEST_ASSERT_NOT_NULL(entry);
    test_tracks_header(entry, BINDINGS, 1000);
    entry[ANIM_TRACKS_AT_ROOT] = ANIM_ROOT_SKELETON;
    static const char* const FIELDS[] = {"position", "rotation", "scale"};
    static const float SAMPLES[][ANIM_WIDTH_MAX] = {{5, 6, 7, 0}, {0, 0, 0, 1}, {3, 4, 5, 0}};
    for (int c = 0; c < BINDINGS; c++) {
        test_track_row(entry, c,
                       &(test_track_t){"a/child", FIELDS[c], ANIM_COMPONENT_TRANSFORM,
                                       c == ANIM_JOINT_ROTATION ? ANIM_VALUE_QUAT : ANIM_VALUE_VEC3, TIMES,
                                       VALUES + c * ANIM_WIDTH_MAX * sizeof(float), 1, ANIM_STEP});
        test_pack_put_floats(entry + VALUES + c * ANIM_WIDTH_MAX * sizeof(float), SAMPLES[c], ANIM_WIDTH_MAX);
    }
    anim_tracks_t clip;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, anim_tracks_open((asset_view_t){entry, ENTRY_BYTES}, &clip));
    anim_joint_bound_t bound[BINDINGS];
    int failed;
    TEST_ASSERT_EQUAL_INT(ANIM_BIND_OK, anim_bind_skeleton(&clip, &SKELETON, bound, BINDINGS, &failed));
    TEST_ASSERT_EQUAL_INT(-1, failed);
    anim_pose_rest(&SKELETON, &f.pose);
    (void)transformf_matrix(&f.local[1]);
    anim_sample_pose(bound, BINDINGS, 0, &f.pose);
    TEST_ASSERT_EQUAL_FLOAT(5, f.local[1].position.x);
    TEST_ASSERT_EQUAL_FLOAT(4, f.local[1].scale.y);
    TEST_ASSERT_EQUAL_FLOAT(1, f.local[1].rotation.w);
    TEST_ASSERT_FALSE(f.local[1].cached);
    TEST_ASSERT_EQUAL_FLOAT(2, f.local[0].position.x);
    TEST_ASSERT_EQUAL_INT(ANIM_BIND_ERR_SPACE, anim_bind_skeleton(&clip, &SKELETON, bound, BINDINGS - 1, &failed));
    TEST_ASSERT_EQUAL_INT(-1, failed);
    clip.root = ANIM_ROOT_SCENE;
    TEST_ASSERT_EQUAL_INT(ANIM_BIND_ERR_ROOT, anim_bind_skeleton(&clip, &SKELETON, bound, BINDINGS, &failed));
    TEST_ASSERT_EQUAL_INT(-1, failed);
    clip.root = ANIM_ROOT_SKELETON;
    uint8_t* row = entry + ANIM_TRACKS_HEADER_SIZE + ANIM_TRACKS_ROW_SIZE;
    test_pack_put32(row + ANIM_TRACKS_ROW_COMPONENT, ASSET_TYPE('B', 'A', 'D', '!'));
    TEST_ASSERT_EQUAL_INT(ANIM_BIND_ERR_COMPONENT, anim_bind_skeleton(&clip, &SKELETON, bound, BINDINGS, &failed));
    TEST_ASSERT_EQUAL_INT(1, failed);
    test_pack_put32(row + ANIM_TRACKS_ROW_COMPONENT, ANIM_COMPONENT_TRANSFORM);
    row[ANIM_TRACKS_ROW_TYPE] = ANIM_VALUE_VEC3;
    TEST_ASSERT_EQUAL_INT(ANIM_BIND_ERR_TYPE, anim_bind_skeleton(&clip, &SKELETON, bound, BINDINGS, &failed));
    TEST_ASSERT_EQUAL_INT(1, failed);
    row[ANIM_TRACKS_ROW_TYPE] = ANIM_VALUE_QUAT;
    const int strings = ANIM_TRACKS_HEADER_SIZE + BINDINGS * ANIM_TRACKS_ROW_SIZE;
    entry[strings + TEST_TRACK_STRING_SLOT] = 'z';
    test_pack_put32(row + ANIM_TRACKS_ROW_PATH_HASH, name_hash((const char*)entry + strings + TEST_TRACK_STRING_SLOT));
    TEST_ASSERT_EQUAL_INT(ANIM_BIND_ERR_PATH, anim_bind_skeleton(&clip, &SKELETON, bound, BINDINGS, &failed));
    TEST_ASSERT_EQUAL_INT(1, failed);
    free(entry);
    release(&f);
}

static void
test_joint_binding_distinguishes_hash_collisions(void) {
    uint8_t* entry = calloc(1, ENTRY_BYTES);
    TEST_ASSERT_NOT_NULL(entry);
    const char* first = "costarring";
    const char* second = "liquid";
    TEST_ASSERT_EQUAL_UINT32(name_hash(first), name_hash(second));
    const anim_skeleton_joint_t joints[] = {{0, ANIM_SKELETON_ROOT, 0}, {sizeof "costarring", ANIM_SKELETON_ROOT, 0}};
    const anim_skeleton_t skeleton = {2, joints, REST, "costarring\0liquid"};
    test_tracks_header(entry, 1, 1000);
    entry[ANIM_TRACKS_AT_ROOT] = ANIM_ROOT_SKELETON;
    test_track_row(
        entry, 0,
        &(test_track_t){second, "position", ANIM_COMPONENT_TRANSFORM, ANIM_VALUE_VEC3, TIMES, VALUES, 1, ANIM_STEP});
    anim_tracks_t clip;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, anim_tracks_open((asset_view_t){entry, ENTRY_BYTES}, &clip));
    anim_joint_bound_t bound;
    TEST_ASSERT_EQUAL_INT(ANIM_BIND_OK, anim_bind_skeleton(&clip, &skeleton, &bound, 1, NULL));
    TEST_ASSERT_EQUAL_INT(1, bound.joint);
    anim_skeleton_t missing = skeleton;
    missing.joint_count = 1;
    TEST_ASSERT_EQUAL_INT(ANIM_BIND_ERR_PATH, anim_bind_skeleton(&clip, &missing, &bound, 1, NULL));
    free(entry);
}

void
suite_anim_pose(void) {
    RUN_TEST(test_joint_binding_distinguishes_hash_collisions);
    RUN_TEST(test_pose_blend_matches_trs_reference);
    RUN_TEST(test_rest_and_multiple_roots);
    RUN_TEST(test_transition_blend_endpoints_midpoint_and_hemisphere);
    RUN_TEST(test_skeleton_binding_failure_index_and_sampling);
}

SUITE_REGISTER(suite_anim_pose);
