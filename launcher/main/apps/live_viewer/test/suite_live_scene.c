#include <stdlib.h>
#include <string.h>

#include "apps/live_viewer/live_session.h"
#include "hash/crc32.h"
#include "scene/scene_format.h"
#include "testkit/suite.h"
#include "unity.h"

#ifndef DEVICE_BUILD
#include "asset/asset_file.h"
#include "render/context/render_context.h"
#include "scene/camera/camera.h"
#include "scene/scene.h"
#include "scene/scene_shell.h"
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

static live_open_t posted;

static bool
post_open(const live_open_t* open) {
    if (posted.id != 0) {
        return false;
    }
    posted = *open;
    return true;
}

static void
pack_digest(const uint8_t* bytes, size_t size, uint8_t* out) {
    TEST_ASSERT_NOT_NULL(bytes);
    TEST_ASSERT_EQUAL_UINT32(ASSET_PACK_HEADER_SIZE, size);
    memcpy(out, DIGEST, sizeof DIGEST);
}

static live_status_t
dispatch(live_session_t* session, const char* line, int64_t now) {
    static const live_session_ports_t ports = {.post = post_open, .digest = pack_digest};
    live_request_t request;
    uint32_t offset;
    TEST_ASSERT_TRUE(live_wire_request(line, &request));
    return live_session_dispatch(session, &request, now, &offset, &ports);
}

static void
offer(live_session_t* session, uint32_t id, int64_t now, live_status_t wanted) {
    static const live_session_ports_t ports = {.post = post_open, .digest = pack_digest};
    live_request_t request = {
        .op = LIVE_OP_BEGIN, .id = id, .offer = {ASSET_PACK_VERSION, SCENE_ASSET_VERSION, ASSET_PACK_HEADER_SIZE, {0}}};
    memcpy(request.offer.digest, DIGEST, sizeof DIGEST);
    uint32_t offset;
    TEST_ASSERT_EQUAL(wanted, live_session_dispatch(session, &request, now, &offset, &ports));
}

static void
test_second_offer_and_expiry_preserve_the_shown_generation(void) {
    live_session_t* session = calloc(1, sizeof *session);
    TEST_ASSERT_NOT_NULL(session);
    live_session_visit(session, true);
    live_session_complete(session, 5);
    offer(session, 7, 10, LIVE_OK);
    void* buffer = session->transfer.owner;
    offer(session, 8, 20, LIVE_BUSY);
    TEST_ASSERT_EQUAL_PTR(buffer, session->transfer.owner);
    const int64_t deadline = 10 + LIVE_SCENE_TIMEOUT_US;
    TEST_ASSERT_EQUAL(LIVE_TIMEOUT, dispatch(session, "CHECK 7", deadline));
    TEST_ASSERT_NULL(session->transfer.owner);
    TEST_ASSERT_EQUAL_UINT32(5, session->generation);
    offer(session, 8, deadline + 1, LIVE_OK);
    live_session_visit(session, false);
    TEST_ASSERT_NULL(session->transfer.owner);
    TEST_ASSERT_EQUAL(LIVE_NOT_VIEWING, dispatch(session, "ABORT 8", deadline + 2));
    free(session);
}

static void
test_busy_commit_keeps_staging_and_a_post_cannot_cross_visits(void) {
    live_session_t* session = calloc(1, sizeof *session);
    TEST_ASSERT_NOT_NULL(session);
    live_session_visit(session, true);
    TEST_ASSERT_EQUAL(LIVE_OK, dispatch(session, "OPEN 6 scene -", 1));
    live_session_visit(session, false);
    live_session_visit(session, true);
    offer(session, 7, 10, LIVE_OK);
    TEST_ASSERT_EQUAL(LIVE_OK, dispatch(session,
                                        "BLOCK 7 0 3e5e763f "
                                        "QVBBSwEAAAAAAAAAIAAAAAAAAAAAAAAAAAAAAAAAAAA=",
                                        11));
    TEST_ASSERT_EQUAL(LIVE_OK, dispatch(session, "CHECK 7", 12));
    void* buffer = session->transfer.owner;
    TEST_ASSERT_EQUAL(LIVE_BUSY, dispatch(session, "COMMIT 7 scene -", 13));
    TEST_ASSERT_EQUAL_PTR(buffer, session->transfer.owner);
    TEST_ASSERT_FALSE(live_session_accept_open(session, &posted));
    posted.id = 0;
    TEST_ASSERT_EQUAL(LIVE_OK, dispatch(session, "COMMIT 7 scene -", 14));
    TEST_ASSERT_EQUAL_PTR(buffer, posted.buffer);
    TEST_ASSERT_NULL(session->transfer.owner);
    offer(session, 8, 15, LIVE_BUSY);
    live_session_visit(session, false);
    live_session_visit(session, true);
    TEST_ASSERT_FALSE(live_session_accept_open(session, &posted));
    posted = (live_open_t){0};
    free(session);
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
    TEST_ASSERT_FALSE(live_wire_request("OPEN 12x x -", &request));
    TEST_ASSERT_EQUAL_UINT32(0, request.id);
    char line[80];
    live_wire_refusal(line, sizeof line, 12, LIVE_DRIVEN, "two cubes");
    TEST_ASSERT_EQUAL_STRING("LIVE_REFUSED 12 DRIVEN two%20cubes", line);
}

#ifndef DEVICE_BUILD
static void
test_candidate_without_requested_camera_is_disabled(void) {
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    const entity_t root = scene_load_from(&pack, "live-guard");
    TEST_ASSERT_TRUE(entity_enabled(root));
    entity_t camera;
    const live_status_t result = live_candidate_camera(root, "absent", &camera);
    const bool enabled = entity_enabled(root);
    scene_release(root);
    asset_file_release(buffer);
    TEST_ASSERT_EQUAL(LIVE_NO_CAMERA, result);
    TEST_ASSERT_FALSE(enabled);
}

static void
test_candidate_with_hinge_opens_and_uses_the_independent_lens(void) {
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    const entity_t root = scene_load_from(&pack, "live-guard");
    entity_t camera;
    TEST_ASSERT_EQUAL(LIVE_OK, live_candidate_camera(root, "", &camera));
    TEST_ASSERT_TRUE(camera_activate(camera));
    live_request_t request;
    live_view_t view = {0};
    TEST_ASSERT_TRUE(live_wire_request("SET 1 2 VIEW 0 0 0 0 0 0 1 0.5 0.25", &request));
    TEST_ASSERT_EQUAL(LIVE_OK, live_edit_apply(root, &request.edit, &view));
    const scene_target_t target = {.width = 64, .height = 64};
    (void)scene_compose(0, 0, &target);
    bool blank;
    TEST_ASSERT_TRUE(live_candidate_drawn(root, scene_composed(), &blank));
    TEST_ASSERT_FALSE(blank);
    const render_view_t* drawn = &render_context_main()->frame_view;
    TEST_ASSERT_EQUAL_FLOAT(0.25F, drawn->lens.near_z);
    TEST_ASSERT_EQUAL_FLOAT(64.0F, drawn->lens.fx);
    TEST_ASSERT_EQUAL_FLOAT(0.1F, camera_lens(camera)->near_z);
    scene_set_view_pose(NULL);
    scene_release(root);
    asset_file_release(buffer);
}

static void
test_candidate_with_all_renderers_disabled_at_zero_opens_blank(void) {
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    const entity_t root = scene_load_from(&pack, "live-blank");
    entity_t camera;
    TEST_ASSERT_EQUAL(LIVE_OK, live_candidate_camera(root, "", &camera));
    TEST_ASSERT_TRUE(camera_activate(camera));
    const scene_target_t target = {.width = 64, .height = 64};
    (void)scene_compose(0, 0, &target);
    TEST_ASSERT_FALSE(scene_composed());
    bool blank;
    TEST_ASSERT_TRUE(live_candidate_drawn(root, scene_composed(), &blank));
    TEST_ASSERT_TRUE(blank);
    scene_release(root);
    asset_file_release(buffer);
}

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

static void
test_uneven_scale_is_refused_on_a_parent(void) {
    check_value("SET 1 2 TRANSFORM second 0 0 0 0 0 0 1 1 2 1", LIVE_VALUE);
    check_value("SET 1 2 TRANSFORM child 0 0 0 0 0 0 1 1 2 1", LIVE_OK);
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
    RUN_TEST(test_second_offer_and_expiry_preserve_the_shown_generation);
    RUN_TEST(test_busy_commit_keeps_staging_and_a_post_cannot_cross_visits);
    RUN_TEST(test_a_stale_edit_and_a_full_frame_are_refused);
    RUN_TEST(test_wire_names_values_and_refusals);
#ifndef DEVICE_BUILD
    RUN_TEST(test_candidate_without_requested_camera_is_disabled);
    RUN_TEST(test_candidate_with_hinge_opens_and_uses_the_independent_lens);
    RUN_TEST(test_candidate_with_all_renderers_disabled_at_zero_opens_blank);
    RUN_TEST(test_two_entities_and_two_fields_survive_one_frame);
    RUN_TEST(test_timeline_owns_camera_pose);
    RUN_TEST(test_timeline_owns_camera_lens);
    RUN_TEST(test_timeline_owns_enabled);
    RUN_TEST(test_constraint_owns_transform);
    RUN_TEST(test_hinge_owns_transform);
    RUN_TEST(test_view_ignores_writers_but_checks_its_projection);
    RUN_TEST(test_an_unknown_target_or_invalid_transform_is_refused);
    RUN_TEST(test_uneven_scale_is_refused_on_a_parent);
#endif
}

SUITE_REGISTER(run_live_scene_suite);
