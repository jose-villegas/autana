#include <stdlib.h>
#include <string.h>

#include "apps/scene_viewer/live_scene.h"
#include "apps/scene_viewer/live_wire.h"
#include "hash/crc32.h"
#include "scene/scene_format.h"
#include "testkit/suite.h"
#include "unity.h"

#ifndef DEVICE_BUILD
#include "asset/asset_file.h"
#include "scene/camera/camera.h"
#include "scene/scene.h"
#include "scene/transform/transform.h"
#endif

static const char EMPTY_PACK[] = "QVBBSwEAAAAAAAAAIAAAAAAAAAAAAAAAAAAAAAAAAAA=";
static const uint8_t DIGEST[LIVE_SCENE_DIGEST_BYTES] = {23};

typedef struct {
    live_transfer_t transfer;
    _Alignas(ASSET_PACK_BASE_ALIGN) uint8_t bytes[ASSET_PACK_HEADER_SIZE];
} fixture_t;

#ifndef DEVICE_BUILD
static entity_t
load_guard(asset_pack_t* pack, void** buffer) {
    TEST_ASSERT_EQUAL(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), pack, buffer));
    const entity_t root = scene_load_from(pack, "live-guard");
    TEST_ASSERT_EQUAL(PENDING_READY, scene_state(root));
    TEST_ASSERT_TRUE(camera_activate(camera_first(root)));
    return root;
}
#endif

static void
fixture(fixture_t* f) {
    live_transfer_start(&f->transfer, 7, sizeof f->bytes, f->bytes, f->bytes, DIGEST, 10);
}

static void
test_offer_checks_cap(void) {
    TEST_ASSERT_EQUAL(LIVE_OK, live_transfer_offer(ASSET_PACK_VERSION, SCENE_ASSET_VERSION, LIVE_SCENE_PACK_MAX));
    TEST_ASSERT_EQUAL(LIVE_SIZE,
                      live_transfer_offer(ASSET_PACK_VERSION, SCENE_ASSET_VERSION, LIVE_SCENE_PACK_MAX + 1U));
}

static void
test_offer_checks_versions(void) {
    TEST_ASSERT_EQUAL(LIVE_VERSION, live_transfer_offer(ASSET_PACK_VERSION + 1U, SCENE_ASSET_VERSION, 32));
    TEST_ASSERT_EQUAL(LIVE_VERSION, live_transfer_offer(ASSET_PACK_VERSION, SCENE_ASSET_VERSION + 1U, 32));
}

static void
test_block_checks_offset_and_crc_before_advancing(void) {
    fixture_t f;
    fixture(&f);
    TEST_ASSERT_EQUAL(LIVE_CRC, live_transfer_block(&f.transfer, 0, 0, EMPTY_PACK, sizeof EMPTY_PACK - 1U, 20));
    TEST_ASSERT_EQUAL(LIVE_OFFSET, live_transfer_block(&f.transfer, 1, 0, EMPTY_PACK, sizeof EMPTY_PACK - 1U, 20));
    TEST_ASSERT_EQUAL_UINT32(0, f.transfer.offset);
}

static void
test_check_refuses_an_incomplete_transfer(void) {
    fixture_t f;
    fixture(&f);
    TEST_ASSERT_EQUAL(LIVE_INCOMPLETE, live_transfer_check(&f.transfer, DIGEST, 20));
    TEST_ASSERT_NULL(f.transfer.checked.base);
}

static void
test_a_full_block_and_short_tail_advance_to_the_exact_size(void) {
    const size_t size = LIVE_SCENE_BLOCK_BYTES + 1U;
    uint8_t* bytes = calloc(1, size);
    char* text = malloc(LIVE_SCENE_BLOCK_TEXT);
    TEST_ASSERT_NOT_NULL(bytes);
    TEST_ASSERT_NOT_NULL(text);
    memset(text, 'A', LIVE_SCENE_BLOCK_TEXT);
    memset(text + LIVE_SCENE_BLOCK_TEXT - 2U, '=', 2);
    const uint32_t first = crc32_update(0, bytes, LIVE_SCENE_BLOCK_BYTES);
    const uint32_t last = crc32_update(0, bytes, 1);
    live_transfer_t transfer;
    live_transfer_start(&transfer, 7, (uint32_t)size, bytes, bytes, DIGEST, 10);
    TEST_ASSERT_EQUAL(LIVE_OK, live_transfer_block(&transfer, 0, first, text, LIVE_SCENE_BLOCK_TEXT, 20));
    TEST_ASSERT_EQUAL_UINT32(LIVE_SCENE_BLOCK_BYTES, transfer.offset);
    TEST_ASSERT_EQUAL(LIVE_BLOCK, live_transfer_block(&transfer, transfer.offset, last, "AB==", 4, 21));
    TEST_ASSERT_EQUAL(LIVE_OK, live_transfer_block(&transfer, transfer.offset, last, "AA==", 4, 22));
    TEST_ASSERT_EQUAL_UINT32(size, transfer.offset);
    free(text);
    free(live_transfer_discard(&transfer));
}

static void
test_check_validates_digest_and_opens_pack(void) {
    fixture_t f;
    fixture(&f);
    TEST_ASSERT_EQUAL(LIVE_OK,
                      live_transfer_block(&f.transfer, 0, 0x3E5E763FU, EMPTY_PACK, sizeof EMPTY_PACK - 1U, 20));
    TEST_ASSERT_EQUAL(LIVE_DIGEST, live_transfer_check(&f.transfer, (const uint8_t[LIVE_SCENE_DIGEST_BYTES]){0}, 21));
    TEST_ASSERT_EQUAL(LIVE_OK, live_transfer_check(&f.transfer, DIGEST, 22));
    TEST_ASSERT_EQUAL_PTR(f.bytes, f.transfer.checked.base);
}

static void
test_a_broken_off_offer_gives_back_its_buffer(void) {
    fixture_t f;
    fixture(&f);
    TEST_ASSERT_NULL(live_transfer_expire(&f.transfer, 9 + LIVE_SCENE_TIMEOUT_US));
    TEST_ASSERT_EQUAL_PTR(f.bytes, live_transfer_expire(&f.transfer, 10 + LIVE_SCENE_TIMEOUT_US));
    TEST_ASSERT_EQUAL_UINT32(0, f.transfer.id);
    TEST_ASSERT_NULL(live_transfer_expire(&f.transfer, 11 + LIVE_SCENE_TIMEOUT_US));
}

static void
edit(live_edit_t* value, const char* name, live_field_t field, uint32_t seq) {
    *value = (live_edit_t){.field = field, .generation = 3, .seq = seq, .pose = transformf_identity()};
    value->pose.position.x = (float)seq;
    strcpy(value->name, name);
}

#ifndef DEVICE_BUILD
static void
test_two_entities_and_two_fields_survive_one_frame(void) {
    live_edits_t* pending = calloc(1, sizeof *pending);
    TEST_ASSERT_NOT_NULL(pending);
    live_edit_t value;
    asset_pack_t pack;
    void* buffer = NULL;
    const entity_t root = load_guard(&pack, &buffer);
    edit(&value, "cube", LIVE_TRANSFORM, 1);
    TEST_ASSERT_EQUAL(LIVE_OK, live_edits_post(pending, &value, 3));
    edit(&value, "second", LIVE_TRANSFORM, 2);
    TEST_ASSERT_EQUAL(LIVE_OK, live_edits_post(pending, &value, 3));
    edit(&value, "second", LIVE_ENABLED, 3);
    TEST_ASSERT_EQUAL(LIVE_OK, live_edits_post(pending, &value, 3));
    edit(&value, "cube", LIVE_TRANSFORM, 4);
    TEST_ASSERT_EQUAL(LIVE_OK, live_edits_post(pending, &value, 3));
    TEST_ASSERT_EQUAL_UINT32(3, pending->count);
    TEST_ASSERT_EQUAL_UINT32(2, pending->edit[0].seq);
    TEST_ASSERT_EQUAL_UINT32(3, pending->edit[1].seq);
    TEST_ASSERT_EQUAL_UINT32(4, pending->edit[2].seq);
    live_view_t view = {0};
    for (size_t i = 0; i < pending->count; i++) {
        TEST_ASSERT_EQUAL(LIVE_OK, live_edit_apply(root, &pending->edit[i], &view));
    }
    const entity_t cube = entity_find(root, name_hash("cube"));
    const entity_t second = entity_find(root, name_hash("second"));
    TEST_ASSERT_EQUAL_FLOAT(4, transform_local(cube).position.x);
    TEST_ASSERT_EQUAL_FLOAT(2, transform_local(second).position.x);
    TEST_ASSERT_FALSE(entity_enabled(second));
    scene_release(root);
    asset_file_release(buffer);
    free(pending);
}
#endif

static void
test_a_stale_edit_and_a_full_frame_are_refused(void) {
    live_edits_t* pending = calloc(1, sizeof *pending);
    TEST_ASSERT_NOT_NULL(pending);
    live_edit_t value;
    edit(&value, "cube", LIVE_TRANSFORM, 1);
    TEST_ASSERT_EQUAL(LIVE_GENERATION, live_edits_post(pending, &value, 4));
    for (size_t i = 0; i < LIVE_SCENE_EDITS_MAX; i++) {
        value.name[0] = (char)('a' + i);
        TEST_ASSERT_EQUAL(LIVE_OK, live_edits_post(pending, &value, 3));
    }
    value.name[0] = 'z';
    TEST_ASSERT_EQUAL(LIVE_BUSY, live_edits_post(pending, &value, 3));
    value.name[0] = 'b';
    TEST_ASSERT_EQUAL(LIVE_OK, live_edits_post(pending, &value, 3));
    TEST_ASSERT_EQUAL_UINT32(LIVE_SCENE_EDITS_MAX, pending->count);
    value.generation = 4;
    TEST_ASSERT_EQUAL(LIVE_BUSY, live_edits_post(pending, &value, 4));
    free(pending);
}

static void
test_wire_names_values_and_refusals(void) {
    live_request_t request;
    TEST_ASSERT_TRUE(live_wire_request("SET 3 12 TRANSFORM two%20cubes 1.25 0 -2e0 0 0 0 1 1 2 1", &request));
    TEST_ASSERT_EQUAL_STRING("two cubes", request.edit.name);
    TEST_ASSERT_EQUAL_FLOAT(-2, request.edit.pose.position.z);
    TEST_ASSERT_EQUAL_FLOAT(2, request.edit.pose.scale.y);
    TEST_ASSERT_FALSE(live_wire_request("SET 3 12 VIEW 0 0 0 0 0 0 1 NaN 0.1", &request));
    TEST_ASSERT_FALSE(live_wire_request("OPEN 12 x %00", &request));
    TEST_ASSERT_FALSE(live_wire_request("OPEN 12 x - ", &request));
    char line[80];
    live_wire_refusal(line, sizeof line, 12, LIVE_DRIVEN, "two cubes");
    TEST_ASSERT_EQUAL_STRING("LIVE_REFUSED 12 DRIVEN two%20cubes", line);
}

#ifndef DEVICE_BUILD
static void
check_value(const char* args, live_status_t want) {
    asset_pack_t pack;
    void* buffer = NULL;
    const entity_t root = load_guard(&pack, &buffer);
    live_request_t request;
    live_view_t view = {0};
    TEST_ASSERT_TRUE(live_wire_request(args, &request));
    const live_status_t result = live_edit_apply(root, &request.edit, &view);
    scene_release(root);
    asset_file_release(buffer);
    TEST_ASSERT_EQUAL_MESSAGE(want, result, args);
}

static void
test_timeline_owns_camera_pose(void) {
    check_value("SET 1 2 TRANSFORM camera 1 0 0 0 0 0 1 1 1 1", LIVE_DRIVEN);
}

static void
test_timeline_owns_camera_lens(void) {
    check_value("SET 1 2 CAMERA camera 0.75 0.2", LIVE_DRIVEN);
}

static void
test_timeline_owns_enabled(void) {
    check_value("SET 1 2 ENABLED cube 0", LIVE_DRIVEN);
}

static void
test_constraint_owns_transform(void) {
    check_value("SET 1 2 TRANSFORM follower 1 0 0 0 0 0 1 1 1 1", LIVE_DRIVEN);
}

static void
test_hinge_owns_transform(void) {
    check_value("SET 1 2 TRANSFORM door 1 0 0 0 0 0 1 1 1 1", LIVE_DRIVEN);
}

static void
test_view_ignores_writers_but_checks_its_projection(void) {
    check_value("SET 1 2 VIEW 1 0 0 0 0 0 1 0.75 0.2", LIVE_OK);
    check_value("SET 1 2 VIEW 1 0 0 0 0 0 1 0.75 0", LIVE_VALUE);
}

static void
test_an_unknown_target_or_invalid_transform_is_refused(void) {
    check_value("SET 1 2 TRANSFORM cube 1 0 0 0 0 0 1 -1 1 1", LIVE_VALUE);
    check_value("SET 1 2 ENABLED absent 0", LIVE_NO_ENTITY);
    check_value("SET 1 2 CAMERA cube", LIVE_NO_CAMERA);
}
#endif

static void
run_live_scene_suite(void) {
    RUN_TEST(test_offer_checks_cap);
    RUN_TEST(test_offer_checks_versions);
    RUN_TEST(test_block_checks_offset_and_crc_before_advancing);
    RUN_TEST(test_check_refuses_an_incomplete_transfer);
    RUN_TEST(test_a_full_block_and_short_tail_advance_to_the_exact_size);
    RUN_TEST(test_check_validates_digest_and_opens_pack);
    RUN_TEST(test_a_broken_off_offer_gives_back_its_buffer);
    RUN_TEST(test_a_stale_edit_and_a_full_frame_are_refused);
    RUN_TEST(test_wire_names_values_and_refusals);
#ifndef DEVICE_BUILD
    RUN_TEST(test_two_entities_and_two_fields_survive_one_frame);
    RUN_TEST(test_timeline_owns_camera_pose);
    RUN_TEST(test_timeline_owns_camera_lens);
    RUN_TEST(test_timeline_owns_enabled);
    RUN_TEST(test_constraint_owns_transform);
    RUN_TEST(test_hinge_owns_transform);
    RUN_TEST(test_view_ignores_writers_but_checks_its_projection);
    RUN_TEST(test_an_unknown_target_or_invalid_transform_is_refused);
#endif
}

SUITE_REGISTER(run_live_scene_suite);
