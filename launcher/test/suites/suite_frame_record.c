/* frame_record against a render context drawing the raster rig: the stream
 * opens with its header, keyframes carry every mesh and the frames between
 * only what moved, a frame the sink has no room for is dropped whole and counted
 * with the next one a keyframe, a changed tunable rides in the next frame,
 * a keyframe's composed picture is hashed into a CHECK that waits for a
 * frame the sink takes, a generated frame is never a keyframe, and a mesh
 * the app made carries what it was made from (a pose's palette, a build's
 * source) in every instance drawing it, its note giving way when full or
 * when its block is made over. */

#include <float.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "raster_rig.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "unity.h"

#include "core/tune.h"
#include "hash/crc32.h"
#include "math/linear/mat4f.h"
#include "render/context/render_context.h"
#include "render/record/frame_record.h"
#include "render/record/frame_record_format.h"
#include "render/texture/r3d_texture.h"
#include "render/texture/r3d_texture_tint.h"

#ifndef DEVICE_BUILD
#include <stdio.h>

#include "asset/asset_store.h"
#include "test_asset_dir.h"
#include "test_pack.h"
#endif

#define W              64
#define H              48
/* Short, so a few frames hold two keyframe intervals. */
#define KEYFRAME_EVERY 4
/* Every test's whole stream: a rig frame is a few hundred bytes. */
#define SINK_BYTES     (32 * 1024)
#define RECORDS_MAX    256
#define DT_MS          16
/* The most bytes the recorder hands the sink at once: less than a rig frame. */
#define SINK_SLICE     64

typedef struct {
    uint8_t* bytes;
    size_t size;
    int writes;
    int asked;            /* frames between keyframes the recorder asked about */
    int no_room;          /* the asked frame (0 is the first) with no room, or -1 */
    int gone;             /* the write (0 is the header's first) the reader is gone at, or -1 */
    size_t ring;          /* a link's ring this many bytes long, which the reader drains when full; 0: none */
    size_t queued;        /* in the ring, not yet drained */
    size_t largest;       /* the most bytes one write handed over */
    int waits;            /* writes that waited for the reader to drain the ring */
    void (*on_ask)(void); /* runs as the recorder asks for room: between a frame's two walks */
    int abandons;         /* times the recorder said it gave up */
} sink_t;

typedef struct {
    uint16_t type;
    const uint8_t* body;
    uint32_t length;
} found_t;

static sink_t* sink;
static render_context_t* context;
static raster_rig_t* rig;
static found_t* found; /* RECORDS_MAX, taken per test: on-chip RAM is scarce */
static int found_count;

static bool
fits(void* state, size_t count) {
    sink_t* s = state;
    if (s->on_ask != NULL) {
        s->on_ask();
    }
    return s->asked++ != s->no_room && (s->ring == 0 || s->queued + count <= s->ring);
}

static bool
take(void* state, const uint8_t* bytes, size_t count) {
    sink_t* s = state;
    const int n = s->writes++;
    TEST_ASSERT_TRUE(count <= SINK_SLICE);
    if (n == s->gone) {
        return false;
    }
    if (s->ring > 0 && s->queued + count > s->ring) {
        s->queued = 0; /* the reader catches up */
        s->waits++;
    }
    s->queued += count;
    s->largest = count > s->largest ? count : s->largest;
    TEST_ASSERT_TRUE(s->size + count <= SINK_BYTES);
    memcpy(s->bytes + s->size, bytes, count);
    s->size += count;
    return true;
}

static void
abandon(void* state) {
    ((sink_t*)state)->abandons++;
}

static void
release(void) {
    frame_record_stop();
    if (sink != NULL) {
        free(sink->bytes);
    }
    free(sink);
    sink = NULL;
    free(found);
    found = NULL;
    found_count = 0;
    if (context != NULL) {
        render_context_release(context);
    }
    free(context);
    context = NULL;
    raster_rig_release();
}

/* The rig's two quads, both placed, recording from here with `no_room` the
 * frame between keyframes the sink has no room for. */
static void
open_recording(int no_room) {
    rig = raster_rig_open(raster_rig_wall_and_card, RASTER_RIG_QUADS, 3U, W, H, 0);
    suite_set_test_cleanup(release);
    for (int i = 0; i < RASTER_RIG_QUADS; i++) {
        rig->model[i] = mat4f_identity();
    }
    context = calloc(1, sizeof(*context)); /* too big for the device stack */
    sink = calloc(1, sizeof(*sink));
    TEST_ASSERT_NOT_NULL(context);
    TEST_ASSERT_NOT_NULL(sink);
    sink->bytes = malloc(SINK_BYTES);
    TEST_ASSERT_NOT_NULL(sink->bytes);
    found = calloc(RECORDS_MAX, sizeof(*found));
    TEST_ASSERT_NOT_NULL(found);
    sink->no_room = no_room;
    sink->gone = -1;
    render_context_set_scale(context, 100);
    const frame_record_out_t out = {fits, take, abandon, sink, SINK_SLICE};
    TEST_ASSERT_TRUE(frame_record_start(&out, KEYFRAME_EVERY));
}

static void
draw_frame(void) {
    const render_view_t view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
    TEST_ASSERT_TRUE(render_context_draw(context, rig->instance, RASTER_RIG_QUADS, &view, 0));
    render_context_record_frame(context, DT_MS);
}

/* Every record in what the sink took, in order. */
static void
find_records(void) {
    found_count = 0;
    for (size_t at = 0; at < sink->size;) {
        frame_record_head_t head;
        TEST_ASSERT_TRUE(at + sizeof head <= sink->size);
        memcpy(&head, sink->bytes + at, sizeof head);
        at += sizeof head;
        TEST_ASSERT_TRUE(at + head.length <= sink->size);
        TEST_ASSERT_TRUE(found_count < RECORDS_MAX);
        found[found_count++] = (found_t){head.type, sink->bytes + at, head.length};
        at += head.length;
    }
}

/* The k-th FRAME record's position in `found`, or -1. */
static int
frame_at(int k) {
    for (int i = 0; i < found_count; i++) {
        if (found[i].type == FRAME_RECORD_FRAME && k-- == 0) {
            return i;
        }
    }
    return -1;
}

static frame_record_frame_t
frame_of(int k) {
    const int at = frame_at(k);
    TEST_ASSERT_TRUE(at >= 0);
    frame_record_frame_t frame;
    memcpy(&frame, found[at].body, sizeof frame);
    return frame;
}

/* How many records of `type` the k-th frame holds. */
static int
count_in_frame(int k, uint16_t type) {
    const int at = frame_at(k);
    TEST_ASSERT_TRUE(at >= 0);
    int count = 0;
    for (int i = at + 1; i < found_count && found[i].type != FRAME_RECORD_FRAME; i++) {
        count += found[i].type == type;
    }
    return count;
}

/* The first record of `type` in the k-th frame. */
static const found_t*
first_in_frame(int k, uint16_t type) {
    for (int i = frame_at(k) + 1; i < found_count && found[i].type != FRAME_RECORD_FRAME; i++) {
        if (found[i].type == type) {
            return &found[i];
        }
    }
    TEST_FAIL_MESSAGE("no such record in the frame");
    return NULL;
}

static void
test_a_stream_opens_with_its_header_then_each_frame_with_frame_view_and_choice(void) {
    open_recording(-1);
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_UINT16(FRAME_RECORD_HEADER, found[0].type);
    frame_record_header_t header;
    TEST_ASSERT_EQUAL_UINT32(sizeof header, found[0].length);
    memcpy(&header, found[0].body, sizeof header);
    TEST_ASSERT_EQUAL_UINT16(FRAME_RECORD_VERSION, header.version);
    TEST_ASSERT_EQUAL_UINT16(KEYFRAME_EVERY, header.keyframe_every);
    TEST_ASSERT_EQUAL_UINT16(FRAME_RECORD_FRAME, found[1].type);
    TEST_ASSERT_EQUAL_UINT16(FRAME_RECORD_VIEW, found[2].type);
    TEST_ASSERT_EQUAL_UINT32(sizeof(render_view_t), found[2].length);
    TEST_ASSERT_EQUAL_UINT16(FRAME_RECORD_CHOICE, found[3].type);
    frame_record_choice_t choice;
    TEST_ASSERT_EQUAL_UINT32(sizeof choice, found[3].length);
    memcpy(&choice, found[3].body, sizeof choice);
    /* The size it drew at: scale 100 draws the whole viewport. */
    TEST_ASSERT_EQUAL_UINT16(W, choice.width);
    TEST_ASSERT_EQUAL_UINT16(H, choice.height);
    const frame_record_frame_t frame = frame_of(0);
    TEST_ASSERT_EQUAL_UINT32(0, frame.index);
    TEST_ASSERT_EQUAL_UINT32(DT_MS, frame.dt_ms);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_KEYFRAME, frame.flags);
    TEST_ASSERT_EQUAL_UINT16(RASTER_RIG_QUADS, frame.instances);
    /* The records after its FRAME, to the stream's end: it is the only frame. */
    TEST_ASSERT_EQUAL_UINT32((uint32_t)(sink->bytes + sink->size - (found[1].body + found[1].length)), frame.bytes);
}

static void
test_keyframes_carry_every_mesh_and_the_frames_between_only_one_that_moved(void) {
    open_recording(-1);
    for (int i = 0; i < KEYFRAME_EVERY + 1; i++) {
        if (i == 2) {
            rig->model[1].m[0][0] = 2.0F; /* any change of its place */
        }
        draw_frame();
    }
    find_records();
    TEST_ASSERT_EQUAL_INT(RASTER_RIG_QUADS, count_in_frame(0, FRAME_RECORD_MESH));
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(1, FRAME_RECORD_MESH));
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(2, FRAME_RECORD_MESH));
    frame_record_mesh_t moved;
    memcpy(&moved, first_in_frame(2, FRAME_RECORD_MESH)->body, sizeof moved);
    TEST_ASSERT_EQUAL_UINT16(1, moved.index);
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(3, FRAME_RECORD_MESH));
    TEST_ASSERT_EQUAL_UINT8(0, frame_of(3).flags);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_KEYFRAME, frame_of(KEYFRAME_EVERY).flags);
    TEST_ASSERT_EQUAL_INT(RASTER_RIG_QUADS, count_in_frame(KEYFRAME_EVERY, FRAME_RECORD_MESH));
}

static void
test_a_frame_with_no_room_is_dropped_whole_and_counted_and_the_next_is_a_keyframe(void) {
    open_recording(0); /* frame 1, the first after the keyframe */
    for (int i = 0; i < 3; i++) {
        draw_frame();
    }
    const frame_record_counts_t counts = frame_record_counts();
    TEST_ASSERT_EQUAL_UINT32(2, counts.frames);
    TEST_ASSERT_EQUAL_UINT32(1, counts.dropped);
    find_records();
    TEST_ASSERT_EQUAL_UINT32(0, frame_of(0).index);
    const frame_record_frame_t after = frame_of(1);
    TEST_ASSERT_EQUAL_UINT32(2, after.index);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_KEYFRAME | FRAME_RECORD_AFTER_DROP, after.flags);
    TEST_ASSERT_EQUAL_INT(RASTER_RIG_QUADS, count_in_frame(1, FRAME_RECORD_MESH));
    TEST_ASSERT_EQUAL_INT(-1, frame_at(2));
}

/* A ring smaller than the rig's keyframe, which is a few hundred bytes. */
#define SMALL_RING 128

static void
test_a_keyframe_larger_than_the_links_ring_crosses_it_in_slices(void) {
    open_recording(-1);
    sink->ring = SMALL_RING;
    draw_frame();
    const frame_record_counts_t counts = frame_record_counts();
    TEST_ASSERT_EQUAL_UINT32(1, counts.frames);
    TEST_ASSERT_EQUAL_UINT32(0, counts.dropped);
    find_records();
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_KEYFRAME, frame_of(0).flags);
    TEST_ASSERT_EQUAL_INT(RASTER_RIG_QUADS, count_in_frame(0, FRAME_RECORD_MESH));
    TEST_ASSERT_TRUE(sink->size > SMALL_RING);
    TEST_ASSERT_TRUE(sink->waits > 0);
}

/* A frame between keyframes goes when the ring holds it, to the byte, and
 * drops before its first byte when the ring is one byte short. */
static void
test_a_frame_between_keyframes_drops_when_the_ring_is_one_byte_short(void) {
    open_recording(-1);
    draw_frame();
    size_t before = sink->size;
    draw_frame();
    const size_t delta = sink->size - before;
    sink->ring = delta - 1;
    sink->queued = 0; /* the reader caught up between frames */
    const int writes = sink->writes;
    draw_frame();
    TEST_ASSERT_EQUAL_INT(writes, sink->writes);
    TEST_ASSERT_EQUAL_UINT32(1, frame_record_counts().dropped);
    sink->ring = 0;
    draw_frame(); /* the keyframe after the drop */
    draw_frame(); /* the interval's own keyframe */
    sink->ring = delta;
    sink->queued = 0;
    const int waits = sink->waits;
    before = sink->size;
    draw_frame();
    TEST_ASSERT_EQUAL_size_t(delta, sink->size - before);
    TEST_ASSERT_EQUAL_INT(waits, sink->waits);
    TEST_ASSERT_EQUAL_UINT32(5, frame_record_counts().frames);
}

/* The reader goes away while a keyframe crosses: half a frame cannot be
 * dropped, so the recording stops there and writes nothing more. */
static void
test_a_reader_gone_mid_frame_abandons_the_recording(void) {
    open_recording(-1);
    sink->gone = sink->writes + 1; /* frame 0's second slice */
    static const uint16_t picture[W * H];
    draw_frame();
    frame_record_note_shown(picture, W, H);
    draw_frame();
    draw_frame();
    const frame_record_counts_t counts = frame_record_counts();
    TEST_ASSERT_TRUE(counts.abandoned);
    TEST_ASSERT_EQUAL_UINT32(0, counts.frames);
    TEST_ASSERT_EQUAL_UINT32(1, counts.dropped);
    frame_record_stop();
    TEST_ASSERT_EQUAL_INT(sink->gone + 1, sink->writes);
    TEST_ASSERT_EQUAL_INT(1, sink->abandons);
}

static void
note_a_contact(void) {
    static const contact_blob_t blob = {{1, 2, 3}, {4, 5, 6}, {7, 8, 9}, 0.5f, NULL};
    frame_record_note_contacts(&blob, 1);
}

/* A contact noted between a frame's two walks makes the frame it sends
 * longer than the frame it sized: the recording ends there, as when the
 * reader is gone, rather than send a frame a reader cannot walk. */
static void
test_a_frame_sent_longer_than_it_was_sized_abandons_the_recording(void) {
    open_recording(-1);
    sink->on_ask = note_a_contact; /* asked first for frame 1 */
    draw_frame();
    draw_frame();
    const int writes = sink->writes;
    draw_frame();
    const frame_record_counts_t counts = frame_record_counts();
    TEST_ASSERT_TRUE(counts.abandoned);
    TEST_ASSERT_EQUAL_UINT32(1, counts.frames);
    TEST_ASSERT_EQUAL_INT(1, sink->abandons);
    TEST_ASSERT_EQUAL_INT(writes, sink->writes);
}

static const tune_entry_t* knob;

static void
reset_knob(void) {
    (void)tune_reset(tune_shared(), knob->name);
    release();
}

/* How many TUNE records in the k-th frame name `name`, the last one's value in `value`. Other tunables may be
 * off their initial values already, as a booted board's settings leave them. */
static int
tunes_named(int k, const char* name, int32_t* value) {
    const int at = frame_at(k);
    TEST_ASSERT_TRUE(at >= 0);
    int count = 0;
    for (int i = at + 1; i < found_count && found[i].type != FRAME_RECORD_FRAME; i++) {
        frame_record_tune_t tune;
        if (found[i].type != FRAME_RECORD_TUNE) {
            continue;
        }
        memcpy(&tune, found[i].body, sizeof tune);
        if (strncmp(tune.name, name, sizeof tune.name) == 0) {
            *value = tune.value;
            count++;
        }
    }
    return count;
}

static void
test_a_changed_tunable_rides_in_the_next_frame_and_every_keyframe_while_off_its_initial(void) {
    knob = tune_find(tune_shared(), TUNE_NAME(render, cull));
    TEST_ASSERT_NOT_NULL(knob);
    open_recording(-1);
    suite_set_test_cleanup(reset_knob);
    const int32_t value = knob->initial != knob->low ? knob->low : knob->high;
    for (int i = 0; i < KEYFRAME_EVERY + 1; i++) {
        if (i == 1) {
            TEST_ASSERT_TRUE(tune_set(tune_shared(), knob->name, value));
        }
        draw_frame();
    }
    find_records();
    int32_t recorded = 0;
    TEST_ASSERT_EQUAL_INT(0, tunes_named(0, knob->name, &recorded));
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(1, FRAME_RECORD_TUNE));
    TEST_ASSERT_EQUAL_INT(1, tunes_named(1, knob->name, &recorded));
    TEST_ASSERT_EQUAL_INT32(value, recorded);
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(2, FRAME_RECORD_TUNE));
    recorded = 0;
    TEST_ASSERT_EQUAL_INT(1, tunes_named(KEYFRAME_EVERY, knob->name, &recorded));
    TEST_ASSERT_EQUAL_INT32(value, recorded);
}

/* Whether each FRAME record's `bytes` counts the records up to the next one. */
static bool
frames_whole(void) {
    for (int k = 0; frame_at(k) >= 0; k++) {
        size_t after = 0;
        for (int i = frame_at(k) + 1; i < found_count && found[i].type != FRAME_RECORD_FRAME; i++) {
            after += sizeof(frame_record_head_t) + found[i].length;
        }
        if (after != frame_of(k).bytes) {
            return false;
        }
    }
    return true;
}

static void
set_knob_off_initial(void) {
    (void)tune_set(tune_shared(), knob->name, knob->initial != knob->low ? knob->low : knob->high);
}

/* `autana tune` sets a value from the console's task: one set between a
 * frame's sizing and sending walks still leaves the frame whole. */
static void
test_a_tunable_set_between_a_frames_two_walks_leaves_the_frame_whole(void) {
    knob = tune_find(tune_shared(), TUNE_NAME(render, cull));
    TEST_ASSERT_NOT_NULL(knob);
    open_recording(-1);
    suite_set_test_cleanup(reset_knob);
    sink->on_ask = set_knob_off_initial; /* asked first for frame 1 */
    draw_frame();
    draw_frame();
    draw_frame();
    TEST_ASSERT_FALSE(frame_record_counts().abandoned);
    find_records();
    TEST_ASSERT_TRUE(frames_whole());
    int32_t recorded = 0;
    TEST_ASSERT_EQUAL_INT(1, tunes_named(1, knob->name, &recorded) + tunes_named(2, knob->name, &recorded));
}

static void
test_a_keyframes_picture_is_hashed_into_the_next_frame_and_the_last_one_at_stop(void) {
    open_recording(-1);
    uint16_t* picture = calloc((size_t)W * H, sizeof *picture);
    TEST_ASSERT_NOT_NULL(picture);
    picture[7] = 0xBEEF;
    const uint32_t crc = crc32_update(0, picture, (size_t)W * H * sizeof *picture);
    for (int i = 0; i < KEYFRAME_EVERY + 1; i++) {
        draw_frame();
        frame_record_note_shown(picture, W, H);
    }
    free(picture);
    frame_record_stop();
    find_records();
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(0, FRAME_RECORD_CHECK));
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(1, FRAME_RECORD_CHECK));
    frame_record_check_t check;
    memcpy(&check, first_in_frame(1, FRAME_RECORD_CHECK)->body, sizeof check);
    TEST_ASSERT_EQUAL_UINT32(0, check.index);
    TEST_ASSERT_EQUAL_UINT16(W, check.width);
    TEST_ASSERT_EQUAL_UINT16(H, check.height);
    TEST_ASSERT_EQUAL_HEX32(crc, check.crc32);
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(2, FRAME_RECORD_CHECK));
    /* The last keyframe's hash, written at stop after the last frame. */
    TEST_ASSERT_EQUAL_UINT16(FRAME_RECORD_CHECK, found[found_count - 1].type);
    memcpy(&check, found[found_count - 1].body, sizeof check);
    TEST_ASSERT_EQUAL_UINT32(KEYFRAME_EVERY, check.index);
}

static void
test_a_mesh_in_no_pack_is_named_by_no_pack_and_no_pack_is_named(void) {
    open_recording(-1);
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(0, FRAME_RECORD_PACK));
    frame_record_mesh_t mesh;
    memcpy(&mesh, first_in_frame(0, FRAME_RECORD_MESH)->body, sizeof mesh);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_STATIC, mesh.kind);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_NO_PACK, mesh.positions.pack);
    TEST_ASSERT_EQUAL_HEX32(FRAME_RECORD_NO_ENTRY, mesh.positions.entry);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_NO_PACK, mesh.batch.pack);
}

static void
forget_notes(void) {
    frame_record_forget_notes();
    release();
}

/* The k-th frame's record of `type` for mesh `index`, the index its first field. */
static const found_t*
mesh_record(int k, uint16_t type, uint16_t index) {
    for (int i = frame_at(k) + 1; i < found_count && found[i].type != FRAME_RECORD_FRAME; i++) {
        uint16_t at;
        memcpy(&at, found[i].body, sizeof at);
        if (found[i].type == type && at == index) {
            return &found[i];
        }
    }
    return NULL;
}

/* Frame 0's record of `type` for mesh `index`, whose MESH record names it `kind`. */
static const found_t*
carried(uint16_t index, uint8_t kind, uint16_t type) {
    frame_record_mesh_t mesh;
    memcpy(&mesh, mesh_record(0, FRAME_RECORD_MESH, index)->body, sizeof mesh);
    TEST_ASSERT_EQUAL_UINT8(kind, mesh.kind);
    const found_t* found_record = mesh_record(0, type, index);
    TEST_ASSERT_NOT_NULL(found_record);
    return found_record;
}

/* One colour per triangle of the rig's quad, as a mesh lit per face carries. */
static const uint16_t quad_face_colours[2] = {1, 2};

static void
test_a_mesh_lit_per_face_is_recorded_as_lit_per_face(void) {
    open_recording(-1);
    rig->quad[0].mesh.face_colors = quad_face_colours;
    draw_frame();
    find_records();
    frame_record_mesh_t lit_per_face, lit_per_vertex;
    memcpy(&lit_per_face, mesh_record(0, FRAME_RECORD_MESH, 0)->body, sizeof lit_per_face);
    memcpy(&lit_per_vertex, mesh_record(0, FRAME_RECORD_MESH, 1)->body, sizeof lit_per_vertex);
    TEST_ASSERT_TRUE(lit_per_face.faces);
    TEST_ASSERT_FALSE(lit_per_vertex.faces);
}

static void
test_mesh_records_follow_texturing_changes(void) {
    static const uint8_t cluster_material[][R3D_TEXTURE_CHARTS] = {{R3D_TEXTURE_NONE}};
    static const r3d_mesh_texturing_t texturing = {.cluster_material = cluster_material};
    open_recording(-1);
    rig->quad[0].mesh.texturing = &texturing;
    draw_frame();
    rig->quad[0].mesh.texturing = NULL;
    draw_frame();
    find_records();

    frame_record_mesh_t textured, plain;
    memcpy(&textured, mesh_record(0, FRAME_RECORD_MESH, 0)->body, sizeof textured);
    memcpy(&plain, mesh_record(0, FRAME_RECORD_MESH, 1)->body, sizeof plain);
    TEST_ASSERT_EQUAL_UINT8(1, textured.textured);
    TEST_ASSERT_EQUAL_UINT8(0, plain.textured);
    const found_t* changed = mesh_record(1, FRAME_RECORD_MESH, 0);
    TEST_ASSERT_NOT_NULL(changed);
    memcpy(&plain, changed->body, sizeof plain);
    TEST_ASSERT_EQUAL_UINT8(0, plain.textured);
}

static void
test_a_mesh_with_plain_tiles_records_that_only_some_textures_draw(void) {
    static const uint8_t cluster_material[][R3D_TEXTURE_CHARTS] = {{R3D_TEXTURE_NONE}};
    static const r3d_mesh_texturing_t texturing = {.cluster_material = cluster_material};
    open_recording(-1);
    rig->quad[0].mesh.texturing = &texturing;
    draw_frame();
    rig->quad[0].mesh.tiles_plain = true;
    draw_frame();
    find_records();
    const found_t* changed = mesh_record(1, FRAME_RECORD_MESH, 0);
    TEST_ASSERT_NOT_NULL(changed);
    frame_record_mesh_t mesh;
    memcpy(&mesh, changed->body, sizeof mesh);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_TEXTURED_ALWAYS, mesh.textured);
}

/* A mesh's record says how far its tints were merged, and that it drew without any; made anew to less room, it is
 * recorded again. */
static void
test_mesh_records_follow_the_merge_of_its_tints(void) {
    static const uint8_t cluster_material[][R3D_TEXTURE_CHARTS] = {{R3D_TEXTURE_NONE}};
    static const r3d_mesh_texturing_t texturing = {.cluster_material = cluster_material};
    static const uint8_t row[RECORDS_MAX];
    r3d_texture_tints_t tints = {.row = row, .merged = R3D_TEXTURE_TINTS_WHOLE};
    open_recording(-1);
    rig->quad[0].mesh.texturing = &texturing;
    rig->quad[0].mesh.tints = &tints;
    draw_frame();
    tints.merged = 2.5F;
    draw_frame();
    rig->quad[0].mesh.tints = NULL;
    draw_frame();
    find_records();

    const float merged[] = {R3D_TEXTURE_TINTS_WHOLE, 2.5F, FLT_MAX};
    for (int f = 0; f < 3; f++) {
        const found_t* record = mesh_record(f, FRAME_RECORD_MESH, 0);
        TEST_ASSERT_NOT_NULL(record);
        frame_record_mesh_t mesh;
        memcpy(&mesh, record->body, sizeof mesh);
        TEST_ASSERT_EQUAL_FLOAT(merged[f], mesh.tints_merged);
    }
}

static void
test_mesh_records_follow_backdrop_changes(void) {
    open_recording(-1);
    rig->instance[0].backdrop = true;
    draw_frame();
    rig->instance[0].backdrop = false;
    draw_frame();
    find_records();

    const found_t* changed = mesh_record(1, FRAME_RECORD_MESH, 0);
    TEST_ASSERT_NOT_NULL(changed);
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(1, FRAME_RECORD_MESH));

    frame_record_mesh_t backdrop, plain, toggled;
    memcpy(&backdrop, mesh_record(0, FRAME_RECORD_MESH, 0)->body, sizeof backdrop);
    memcpy(&plain, mesh_record(0, FRAME_RECORD_MESH, 1)->body, sizeof plain);
    memcpy(&toggled, changed->body, sizeof toggled);
    TEST_ASSERT_EQUAL_UINT8(1, backdrop.backdrop);
    TEST_ASSERT_EQUAL_UINT8(0, plain.backdrop);
    TEST_ASSERT_EQUAL_UINT8(0, toggled.backdrop);
}

static void
test_a_posed_mesh_names_its_bind_and_its_palette_rides_each_keyframe_and_each_new_pose(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    mat4f_t palette[2] = {mat4f_identity(), mat4f_identity()};
    palette[1].m[3][0] = 0.25F;
    const r3d_lit_mesh_t* posed = &rig->quad[0].mesh;
    const r3d_lit_mesh_t* bind = &rig->quad[1].mesh; /* the same vertex count, elsewhere */
    /* No pack holds the rig's skin: the POSE names none. */
    const r3d_skin_t skin = {.joint_count = 2, .vertices = (const uint8_t*)palette};
    frame_record_note_skin(posed, bind, &skin, palette, 2);
    draw_frame();
    draw_frame();
    frame_record_note_skin(posed, bind, &skin, palette, 2);
    draw_frame();
    find_records();
    const found_t* pose = carried(0, FRAME_RECORD_SKINNED, FRAME_RECORD_POSE);
    frame_record_pose_t head;
    memcpy(&head, pose->body, sizeof head);
    TEST_ASSERT_EQUAL_UINT16(2, head.joints);
    /* The rig's colours are its own, no pack's: they ride as the pose lit them. */
    TEST_ASSERT_NOT_NULL(posed->colors);
    TEST_ASSERT_EQUAL_UINT16(posed->vertex_count, head.lit);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_NO_PACK, head.skin.pack);
    const size_t colours = (size_t)head.lit * sizeof posed->colors[0];
    TEST_ASSERT_EQUAL_UINT32(sizeof head + sizeof palette + colours, pose->length);
    TEST_ASSERT_EQUAL_MEMORY(palette, pose->body + sizeof head, sizeof palette);
    TEST_ASSERT_EQUAL_MEMORY(posed->colors, pose->body + sizeof head + sizeof palette, colours);
    TEST_ASSERT_NULL(mesh_record(1, FRAME_RECORD_POSE, 0));
    TEST_ASSERT_NOT_NULL(mesh_record(2, FRAME_RECORD_POSE, 0));
    TEST_ASSERT_NULL(mesh_record(0, FRAME_RECORD_POSE, 1));
}

/* One built mesh's source: a triangle. */
static const vec3f_t triangle_positions[3] = {{0, 0, 0}, {1, 0, 0}, {0, 1, 0}};
static const uint8_t triangle_colours[3][3] = {{1, 2, 3}, {4, 5, 6}, {7, 8, 9}};
static const uint16_t triangle_indices[1][3] = {{0, 1, 2}};
static const r3d_mesh_source_t triangle = {triangle_positions, triangle_colours, 3, triangle_indices, 1, true, NULL};
/* The same triangle textured: its UVs in LUVS's form. */
static const int16_t triangle_uvs[3][2] = {{0, 0}, {256, 0}, {0, 256}};
static const r3d_mesh_source_t textured_triangle = {triangle_positions, triangle_colours, 3, triangle_indices, 1, false,
                                                    triangle_uvs};

static void
test_a_built_mesh_carries_its_source_whole_each_keyframe_and_each_build(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    frame_record_note_built(&rig->quad[1].mesh, &triangle, true);
    draw_frame();
    draw_frame();
    find_records();
    const found_t* dyn = carried(1, FRAME_RECORD_BUILT, FRAME_RECORD_DYNMESH);
    frame_record_dynmesh_t head;
    memcpy(&head, dyn->body, sizeof head);
    TEST_ASSERT_EQUAL_UINT32(3, head.vertices);
    TEST_ASSERT_EQUAL_UINT32(1, head.triangles);
    TEST_ASSERT_EQUAL_UINT8(1, head.fitted);
    TEST_ASSERT_EQUAL_UINT8(1, head.double_sided);
    TEST_ASSERT_EQUAL_UINT8(0, head.textured);
    TEST_ASSERT_EQUAL_UINT32(
        sizeof head + sizeof triangle_positions + sizeof triangle_colours + sizeof triangle_indices, dyn->length);
    const uint8_t* at = dyn->body + sizeof head;
    TEST_ASSERT_EQUAL_MEMORY(triangle_positions, at, sizeof triangle_positions);
    TEST_ASSERT_EQUAL_MEMORY(triangle_colours, at + sizeof triangle_positions, sizeof triangle_colours);
    TEST_ASSERT_EQUAL_MEMORY(triangle_indices, at + sizeof triangle_positions + sizeof triangle_colours,
                             sizeof triangle_indices);
    TEST_ASSERT_NULL(mesh_record(1, FRAME_RECORD_DYNMESH, 1));
}

static void
test_a_textured_built_mesh_carries_its_uvs_after_its_triangles(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    frame_record_note_built(&rig->quad[1].mesh, &textured_triangle, false);
    draw_frame();
    find_records();
    const found_t* dyn = carried(1, FRAME_RECORD_BUILT, FRAME_RECORD_DYNMESH);
    frame_record_dynmesh_t head;
    memcpy(&head, dyn->body, sizeof head);
    TEST_ASSERT_EQUAL_UINT8(1, head.textured);
    TEST_ASSERT_EQUAL_UINT8(0, head.double_sided);
    const size_t before_uvs =
        sizeof head + sizeof triangle_positions + sizeof triangle_colours + sizeof triangle_indices;
    TEST_ASSERT_EQUAL_UINT32(before_uvs + sizeof triangle_uvs, dyn->length);
    TEST_ASSERT_EQUAL_MEMORY(triangle_uvs, dyn->body + before_uvs, sizeof triangle_uvs);
}

/* Two curves of two knots each, rows then knots as an LCRV holds them. */
static const struct {
    r3d_curve_t rows[2];
    r3d_curve_knot_t knots[4];
} two_curves = {{{0, 2, {0, 0, 0}, {4, 4, 0}}, {2, 2, {0, 0, 0}, {4, 4, 0}}},
                {{0, 0, 0, 1, 7}, {4, 4, 0, 1, 7}, {0, 4, 0, 1, 7}, {4, 0, 0, 1, 7}}};

/* Builds the rig's second quad from the triangle `frames` times, curves attached, recording each. */
static void
draw_built_with_curves(int frames) {
    rig->quad[1].mesh.curves = two_curves.rows;
    rig->quad[1].mesh.curve_count = 2;
    for (int i = 0; i < frames; i++) {
        frame_record_note_built(&rig->quad[1].mesh, &triangle, true);
        draw_frame();
    }
    find_records();
}

static void
test_a_built_meshs_curves_go_once_a_keyframe_interval_named_by_their_id(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    draw_built_with_curves(KEYFRAME_EVERY + 1);
    const found_t* sent = first_in_frame(0, FRAME_RECORD_CURVES);
    frame_record_curves_t head;
    memcpy(&head, sent->body, sizeof head);
    TEST_ASSERT_EQUAL_UINT16(2, head.curves);
    TEST_ASSERT_EQUAL_UINT32(4, head.knots);
    TEST_ASSERT_EQUAL_UINT8(0, head.runs);
    TEST_ASSERT_EQUAL_UINT32(sizeof head + sizeof two_curves, sent->length);
    TEST_ASSERT_EQUAL_MEMORY(&two_curves, sent->body + sizeof head, sizeof two_curves);
    TEST_ASSERT_NOT_EQUAL_UINT32(0, head.id);
    for (int k = 0; k <= KEYFRAME_EVERY; k++) {
        frame_record_dynmesh_t built;
        memcpy(&built, mesh_record(k, FRAME_RECORD_DYNMESH, 1)->body, sizeof built);
        TEST_ASSERT_EQUAL_UINT32(head.id, built.curves);
        TEST_ASSERT_EQUAL_UINT32(0, built.texturing);
        TEST_ASSERT_EQUAL_INT(k % KEYFRAME_EVERY == 0, count_in_frame(k, FRAME_RECORD_CURVES));
    }
}

static void
test_curves_in_a_dropped_frame_go_again_in_the_keyframe_after_it(void) {
    open_recording(0); /* frame 1, the first with the curves */
    suite_set_test_cleanup(forget_notes);
    draw_frame();
    draw_built_with_curves(2);
    TEST_ASSERT_EQUAL_UINT32(2, frame_of(1).index);
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(1, FRAME_RECORD_CURVES));
}

/* An INDEX4 material of one 4 x 4 level, for a built mesh's texturing. */
#define TEXTURED_SIZE_LOG2 2
#define TEXTURED_CLUSTERS  4 /* at least the rig quad's */
static const uint8_t texel_level[8] = {0x10, 0x32, 0x54, 0x76, 0x98, 0xba, 0xdc, 0xfe};
static const r3d_texture_t one_material = {.texels = {texel_level},
                                           .format = R3D_TEXTURE_INDEX4,
                                           .size_log2 = TEXTURED_SIZE_LOG2,
                                           .levels = 1,
                                           .always = true,
                                           .colormap = {[1] = {0x1234, 0x5678}}};
static const uint8_t cluster_charts[TEXTURED_CLUSTERS][R3D_TEXTURE_CHARTS] = {
    {0, R3D_TEXTURE_NONE}, {0, R3D_TEXTURE_NONE}, {0, R3D_TEXTURE_NONE}, {0, R3D_TEXTURE_NONE}};
static const int32_t cluster_shifts[TEXTURED_CLUSTERS] = {3, 5, 7, 9};
static const uint8_t plain_codes[TEXTURED_CLUSTERS] = {0};
static const int16_t zero_uvs[8][2] = {{0}};

static void
test_a_built_meshs_texturing_goes_as_its_material_then_charts_shifts_and_codes(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    r3d_lit_mesh_t* mesh = &rig->quad[1].mesh;
    TEST_ASSERT_TRUE(mesh->cluster_count <= TEXTURED_CLUSTERS);
    TEST_ASSERT_TRUE(mesh->vertex_count <= (int)(sizeof zero_uvs / sizeof zero_uvs[0]));
    const r3d_mesh_texturing_t texturing = {.uvs = zero_uvs,
                                            .cluster_material = cluster_charts,
                                            .cluster_shift = cluster_shifts,
                                            .triangle_code = plain_codes,
                                            .materials = &one_material,
                                            .material_count = 1,
                                            .vertex_count = (uint32_t)mesh->vertex_count,
                                            .cluster_count = (uint32_t)mesh->cluster_count,
                                            .triangle_count = (uint32_t)mesh->triangle_count,
                                            .uv_count = (uint32_t)mesh->vertex_count};
    mesh->texturing = &texturing;
    frame_record_note_built(mesh, &triangle, true);
    draw_frame();
    find_records();
    const found_t* sent = first_in_frame(0, FRAME_RECORD_TEXTURING);
    frame_record_texturing_t head;
    memcpy(&head, sent->body, sizeof head);
    const size_t rows = (size_t)mesh->cluster_count;
    const size_t codes =
        ((size_t)mesh->triangle_count + R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE - 1U) / R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE;
    TEST_ASSERT_EQUAL_UINT8(1, head.materials);
    TEST_ASSERT_EQUAL_UINT32(rows, head.cluster_rows);
    TEST_ASSERT_EQUAL_UINT32(codes, head.code_bytes);
    const uint8_t* at = sent->body + sizeof head;
    const uint8_t shape[] = {R3D_TEXTURE_INDEX4, TEXTURED_SIZE_LOG2, 1, true};
    TEST_ASSERT_EQUAL_MEMORY(shape, at, sizeof shape);
    at += sizeof shape;
    TEST_ASSERT_EQUAL_MEMORY(one_material.colormap, at, sizeof one_material.colormap);
    at += sizeof one_material.colormap;
    TEST_ASSERT_EQUAL_MEMORY(texel_level, at, sizeof texel_level);
    at += sizeof texel_level;
    TEST_ASSERT_EQUAL_MEMORY(cluster_charts, at, rows * R3D_TEXTURE_CHARTS);
    at += rows * R3D_TEXTURE_CHARTS;
    TEST_ASSERT_EQUAL_MEMORY(cluster_shifts, at, rows * sizeof cluster_shifts[0]);
    at += rows * sizeof cluster_shifts[0];
    TEST_ASSERT_EQUAL_MEMORY(plain_codes, at, codes);
    TEST_ASSERT_EQUAL_UINT32((size_t)(at + codes - sent->body), sent->length);
    frame_record_dynmesh_t built;
    memcpy(&built, mesh_record(0, FRAME_RECORD_DYNMESH, 1)->body, sizeof built);
    TEST_ASSERT_EQUAL_UINT32(head.id, built.texturing);
}

static void
test_contact_footprints_drawn_in_a_frame_go_as_one_contact_record_in_it(void) {
    open_recording(-1);
    contact_mask_t* mask = calloc(1, sizeof *mask);
    TEST_ASSERT_NOT_NULL(mask);
    mask->coverage = calloc(1, CONTACT_MASK_BYTES);
    TEST_ASSERT_NOT_NULL(mask->coverage);
    mask->coverage[0] = 9;
    mask->coverage[CONTACT_MASK_BYTES - 1] = 7;
    const contact_blob_t blobs[2] = {{{1, 2, 3}, {4, 5, 6}, {7, 8, 9}, 0.5f, NULL},
                                     {{-1, -2, -3}, {1, 0, 0}, {0, 0, 1}, 0.25f, mask}};
    frame_record_note_contacts(blobs, 2);
    draw_frame();
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(0, FRAME_RECORD_CONTACT));
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(1, FRAME_RECORD_CONTACT));
    const found_t* sent = first_in_frame(0, FRAME_RECORD_CONTACT);
    uint16_t count;
    memcpy(&count, sent->body, sizeof count);
    TEST_ASSERT_EQUAL_UINT16(2, count);
    TEST_ASSERT_EQUAL_UINT32(sizeof count + (2 * FRAME_RECORD_BLOB_BYTES) + CONTACT_MASK_BYTES, sent->length);
    frame_record_blob_t first, second;
    memcpy(&first, sent->body + sizeof count, sizeof first);
    memcpy(&second, sent->body + sizeof count + FRAME_RECORD_BLOB_BYTES, sizeof second);
    TEST_ASSERT_EQUAL_FLOAT(3.0f, first.centre[2]);
    TEST_ASSERT_EQUAL_FLOAT(0.5f, first.strength);
    TEST_ASSERT_EQUAL_UINT8(0, first.masked);
    TEST_ASSERT_EQUAL_FLOAT(-1.0f, second.centre[0]);
    TEST_ASSERT_EQUAL_FLOAT(1.0f, second.v[2]);
    TEST_ASSERT_EQUAL_UINT8(1, second.masked);
    TEST_ASSERT_EQUAL_MEMORY(mask->coverage, sent->body + sizeof count + (2 * FRAME_RECORD_BLOB_BYTES),
                             CONTACT_MASK_BYTES);
    free(mask->coverage);
    free(mask);
}

/* The frame the context just drew, recorded as a generated one: it reuses the
 * last drawn frame's picture and draws no meshes. */
static void
generate_frame(void) {
    context->frame.generated = true;
    render_context_record_frame(context, DT_MS);
    context->frame.generated = false;
}

static void
test_a_generated_frame_on_a_keyframes_turn_hands_the_keyframe_to_the_next_drawn_frame(void) {
    open_recording(-1);
    for (int i = 0; i < KEYFRAME_EVERY; i++) {
        draw_frame();
    }
    generate_frame();
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_GENERATED, frame_of(KEYFRAME_EVERY).flags);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_KEYFRAME, frame_of(KEYFRAME_EVERY + 1).flags);
    TEST_ASSERT_EQUAL_INT(RASTER_RIG_QUADS, count_in_frame(KEYFRAME_EVERY + 1, FRAME_RECORD_MESH));
}

static void
test_generated_frames_after_a_drop_wait_for_a_drawn_keyframe(void) {
    open_recording(0); /* frame 1 */
    draw_frame();
    draw_frame();
    generate_frame();
    generate_frame();
    draw_frame();
    generate_frame();
    find_records();
    TEST_ASSERT_EQUAL_UINT32(3, frame_record_counts().dropped);
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_AFTER_DROP | FRAME_RECORD_KEYFRAME, frame_of(1).flags);
    TEST_ASSERT_EQUAL_UINT32(4, frame_of(1).index);
    TEST_ASSERT_EQUAL_INT(RASTER_RIG_QUADS, count_in_frame(1, FRAME_RECORD_MESH));
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_GENERATED, frame_of(2).flags);
}

static void
test_a_hash_whose_frame_is_dropped_rides_the_next_frame_taken(void) {
    open_recording(0); /* frame 1, which carries frame 0's hash */
    static const uint16_t picture[W * H];
    draw_frame();
    frame_record_note_shown(picture, W, H);
    draw_frame();
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_UINT32(2, frame_of(1).index);
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(1, FRAME_RECORD_CHECK));
    frame_record_check_t check;
    memcpy(&check, first_in_frame(1, FRAME_RECORD_CHECK)->body, sizeof check);
    TEST_ASSERT_EQUAL_UINT32(0, check.index);
}

static void
test_a_mesh_struct_rewritten_in_place_with_new_arrays_is_recorded_again(void) {
    open_recording(-1);
    draw_frame();
    rig->quad[1].mesh.positions = rig->quad[0].mesh.positions; /* the same struct, another array */
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(1, FRAME_RECORD_MESH));
    TEST_ASSERT_NOT_NULL(mesh_record(1, FRAME_RECORD_MESH, 1));
}

static void
test_each_instance_drawing_a_rebuilt_mesh_carries_the_build(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    rig->instance[1].mesh = rig->instance[0].mesh;
    frame_record_note_built(rig->instance[0].mesh, &triangle, true);
    draw_frame();
    draw_frame();
    frame_record_note_built(rig->instance[0].mesh, &triangle, true);
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(1, FRAME_RECORD_DYNMESH));
    TEST_ASSERT_NOT_NULL(mesh_record(2, FRAME_RECORD_DYNMESH, 0));
    TEST_ASSERT_NOT_NULL(mesh_record(2, FRAME_RECORD_DYNMESH, 1));
}

static void
test_a_build_before_a_generated_frame_rides_the_next_drawn_frame(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    frame_record_note_built(&rig->quad[1].mesh, &triangle, true);
    draw_frame();
    draw_frame();
    frame_record_note_built(&rig->quad[1].mesh, &triangle, true);
    generate_frame();
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_INT(0, count_in_frame(2, FRAME_RECORD_DYNMESH));
    TEST_ASSERT_NOT_NULL(mesh_record(3, FRAME_RECORD_DYNMESH, 1));
}

static uint8_t
kind_of(int k, uint16_t index) {
    frame_record_mesh_t mesh;
    memcpy(&mesh, mesh_record(k, FRAME_RECORD_MESH, index)->body, sizeof mesh);
    return mesh.kind;
}

static void
test_a_full_note_table_gives_its_oldest_note_to_a_new_build(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    static int16_t elsewhere[FRAME_RECORD_NOTED_BUILT_MAX][3];
    for (int i = 0; i < FRAME_RECORD_NOTED_BUILT_MAX; i++) {
        const r3d_lit_mesh_t gone = {.positions = &elsewhere[i], .vertex_count = 3};
        frame_record_note_built(&gone, &triangle, true);
    }
    frame_record_note_built(&rig->quad[1].mesh, &triangle, true);
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_BUILT, kind_of(0, 1));
}

static void
test_a_mesh_made_in_a_block_forgets_the_notes_of_meshes_that_lived_there(void) {
    open_recording(-1);
    suite_set_test_cleanup(forget_notes);
    const r3d_lit_mesh_t* mesh = &rig->quad[1].mesh;
    frame_record_note_built(mesh, &triangle, true);
    const r3d_skin_t skin = {0};
    frame_record_note_skin(&rig->quad[0].mesh, mesh, &skin, NULL, 0);
    frame_record_forget(mesh->positions, sizeof mesh->positions[0]);
    frame_record_forget(rig->quad[0].mesh.positions, sizeof mesh->positions[0]);
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_STATIC, kind_of(0, 0));
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_STATIC, kind_of(0, 1));
}

static void
test_a_keyframe_without_a_snapshot_drops_instead_of_reusing_lod_state(void) {
    open_recording(-1);
    for (int i = 0; i < KEYFRAME_EVERY; i++) {
        draw_frame();
    }
    const size_t before = sink->size;
    render_context_record_frame(context, DT_MS);
    TEST_ASSERT_EQUAL_UINT32(before, sink->size);
    TEST_ASSERT_EQUAL_UINT32(1, frame_record_counts().dropped);
    draw_frame();
    find_records();
    TEST_ASSERT_EQUAL_UINT8(FRAME_RECORD_KEYFRAME | FRAME_RECORD_AFTER_DROP, frame_of(KEYFRAME_EVERY).flags);
    TEST_ASSERT_EQUAL_INT(1, count_in_frame(KEYFRAME_EVERY, FRAME_RECORD_LODSTATE));
}

static frame_record_choice_t
choice_of(int k) {
    frame_record_choice_t choice;
    const found_t* record = first_in_frame(k, FRAME_RECORD_CHOICE);
    TEST_ASSERT_EQUAL_UINT32(sizeof choice, record->length);
    memcpy(&choice, record->body, sizeof choice);
    return choice;
}

/* A drawn frame at scale 50, its step set off the fixed scale's -1 by hand, then the generated frame after it. */
static void
test_a_choice_carries_the_contexts_own_step_scale_size_and_generated_flag(void) {
    open_recording(-1);
    render_context_set_scale(context, 50);
    const render_view_t view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
    TEST_ASSERT_TRUE(render_context_draw(context, rig->instance, RASTER_RIG_QUADS, &view, 0));
    context->frame.step = 2;
    const int drawn_width = context->frame.width;
    const int drawn_height = context->frame.height;
    TEST_ASSERT_EQUAL_INT(W / 2, drawn_width);
    TEST_ASSERT_EQUAL_INT(H / 2, drawn_height);
    render_context_record_frame(context, DT_MS);
    generate_frame();
    find_records();
    const frame_record_choice_t drawn = choice_of(0);
    TEST_ASSERT_EQUAL_INT16(2, drawn.step);
    TEST_ASSERT_EQUAL_UINT8(50, drawn.scale_percent);
    TEST_ASSERT_EQUAL_UINT16(drawn_width, drawn.width);
    TEST_ASSERT_EQUAL_UINT16(drawn_height, drawn.height);
    TEST_ASSERT_EQUAL_UINT8(0, drawn.generated);
    const frame_record_choice_t generated = choice_of(1);
    TEST_ASSERT_EQUAL_INT16(2, generated.step);
    TEST_ASSERT_EQUAL_UINT8(50, generated.scale_percent);
    TEST_ASSERT_EQUAL_UINT16(drawn_width, generated.width);
    TEST_ASSERT_EQUAL_UINT16(drawn_height, generated.height);
    TEST_ASSERT_EQUAL_UINT8(1, generated.generated);
}

/* The frame's SETTINGS record is the caller's own, not the copy the tunables override for the draw. */
static void
test_a_settings_record_is_the_callers_own_not_the_tuned_copy(void) {
    knob = tune_find(tune_shared(), TUNE_NAME(render, cull));
    TEST_ASSERT_NOT_NULL(knob);
    open_recording(-1);
    suite_set_test_cleanup(reset_knob);
    render_settings_t own = RENDER_SETTINGS_DEFAULT;
    own.lod.tolerance_px = 3.25F;
    own.lod.pick_every = 3;
    render_context_set_settings(context, &own);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), knob->name, own.cull ? 0 : 1));
    draw_frame();
    TEST_ASSERT_TRUE(context->drawn_settings.cull != own.cull); /* the draw saw the override, the record must not */
    find_records();
    const found_t* record = first_in_frame(0, FRAME_RECORD_SETTINGS);
    render_settings_t recorded;
    TEST_ASSERT_TRUE(frame_record_settings_read(record->body, record->length, &recorded));
    TEST_ASSERT_TRUE(render_settings_equal(&own, &recorded));
    TEST_ASSERT_EQUAL_FLOAT(3.25F, recorded.lod.tolerance_px);
    TEST_ASSERT_EQUAL_INT(3, recorded.lod.pick_every);
    TEST_ASSERT_EQUAL(own.cull, recorded.cull);
}

/* One SETTINGS entry at `at`: name length, name, value size, value. */
static size_t
put_setting(uint8_t* at, const char* name, uint8_t size, const void* value) {
    const size_t name_length = strlen(name);
    at[0] = (uint8_t)name_length;
    memcpy(at + 1, name, name_length);
    at[1 + name_length] = size;
    memcpy(at + 2 + name_length, value, size);
    return 2 + name_length + size;
}

/* Every field written comes back, in a body of the size the format gives. */
static void
test_settings_written_read_back_field_by_field(void) {
    render_settings_t own = RENDER_SETTINGS_DEFAULT;
    own.cull = !own.cull;
    own.lod.tolerance_px = 2.75F;
    own.lod.far = !own.lod.far;
    own.texture.far_level = 3;
    own.texture.light_dither = !own.texture.light_dither;
    own.settle.hold_frames = 9;
    uint8_t body[FRAME_RECORD_SETTINGS_LENGTH];
    TEST_ASSERT_EQUAL_size_t(FRAME_RECORD_SETTINGS_LENGTH, frame_record_settings_write(&own, body));
    render_settings_t read;
    TEST_ASSERT_TRUE(frame_record_settings_read(body, sizeof body, &read));
    TEST_ASSERT_TRUE(render_settings_equal(&own, &read));
}

/* A record from before a field existed names only the fields it had: the rest read as their defaults. */
static void
test_a_settings_field_the_record_does_not_name_reads_as_its_default(void) {
    const int32_t pick_every = 3;
    uint8_t body[64];
    const size_t length = put_setting(body, "lod.pick_every", sizeof pick_every, &pick_every);
    render_settings_t read;
    TEST_ASSERT_TRUE(frame_record_settings_read(body, length, &read));
    render_settings_t expected = RENDER_SETTINGS_DEFAULT;
    expected.lod.pick_every = pick_every;
    TEST_ASSERT_TRUE(render_settings_equal(&expected, &read));
}

/* A record from after a field was removed, or from a newer engine, names fields this one has not: skipped. */
static void
test_a_settings_field_this_engine_does_not_know_is_skipped(void) {
    const int32_t unknown = 2;
    const int32_t pick_every = 3;
    uint8_t body[64];
    size_t length = put_setting(body, "texture.affine_level", sizeof unknown, &unknown);
    length += put_setting(body + length, "lod.pick_every", sizeof pick_every, &pick_every);
    render_settings_t read;
    TEST_ASSERT_TRUE(frame_record_settings_read(body, length, &read));
    TEST_ASSERT_EQUAL_INT(pick_every, read.lod.pick_every);
}

/* A known field of another size, a value outside its interval (a bool past 1), or an entry cut short anywhere is
 * refused, `out` untouched. */
static void
test_a_settings_body_the_engine_cannot_read_is_refused(void) {
    const int16_t short_value = 3;
    const int32_t past_max = RENDER_LOD_PICK_EVERY_MAX + 1;
    const int32_t pick_every = 3;
    uint8_t wrong_size[64];
    uint8_t out_of_range[64];
    uint8_t cut[64];
    const size_t wrong_size_length = put_setting(wrong_size, "lod.pick_every", sizeof short_value, &short_value);
    const size_t out_of_range_length = put_setting(out_of_range, "lod.pick_every", sizeof past_max, &past_max);
    const size_t cut_length = put_setting(cut, "lod.pick_every", sizeof pick_every, &pick_every) - 1;
    const uint8_t name_past_end[] = {5, 'l', 'o'};
    const uint8_t lone_length[] = {0};
    const uint8_t not_a_bool = 2;
    uint8_t bool_past_one[64];
    const size_t bool_past_one_length = put_setting(bool_past_one, "lod.far", sizeof not_a_bool, &not_a_bool);
    const render_settings_t untouched = RENDER_SETTINGS_DEFAULT;
    render_settings_t read = untouched;
    TEST_ASSERT_FALSE(frame_record_settings_read(wrong_size, wrong_size_length, &read));
    TEST_ASSERT_FALSE(frame_record_settings_read(out_of_range, out_of_range_length, &read));
    TEST_ASSERT_FALSE(frame_record_settings_read(cut, cut_length, &read));
    TEST_ASSERT_FALSE(frame_record_settings_read(name_past_end, sizeof name_past_end, &read));
    TEST_ASSERT_FALSE(frame_record_settings_read(lone_length, sizeof lone_length, &read));
    TEST_ASSERT_FALSE(frame_record_settings_read(bool_past_one, bool_past_one_length, &read));
    TEST_ASSERT_TRUE(render_settings_equal(&untouched, &read));
}

/* A keyframe's LODSTATE opens with the pick round of the raster and the steering of the context, as they stood
 * before the draw. */
static void
test_a_keyframes_lodstate_carries_the_contexts_steer_and_the_rasters_pick_round(void) {
    open_recording(-1);
    context->steer.tolerance_px = 7.5F;
    context->steer.picked_tolerance_px = 6.25F;
    context->steer.picked_coverage_permille = 123;
    context->steer.bin = 3;
    context->steer.drawn = 99999;
    context->steer.frames = 11;
    context->steer.settled = true;
    context->raster.pick_round = 41;
    const r3d_lod_steer_t before = context->steer;
    draw_frame();
    find_records();
    const found_t* record = first_in_frame(0, FRAME_RECORD_LODSTATE);
    frame_record_lodstate_t state;
    TEST_ASSERT_TRUE(record->length >= sizeof state);
    memcpy(&state, record->body, sizeof state);
    TEST_ASSERT_EQUAL_UINT32(41, state.pick_round);
    TEST_ASSERT_EQUAL_FLOAT(before.tolerance_px, state.steer.tolerance_px);
    TEST_ASSERT_EQUAL_FLOAT(before.picked_tolerance_px, state.steer.picked_tolerance_px);
    TEST_ASSERT_EQUAL_INT(before.picked_coverage_permille, state.steer.picked_coverage_permille);
    TEST_ASSERT_EQUAL_INT(before.bin, state.steer.bin);
    TEST_ASSERT_EQUAL_INT64(before.drawn, state.steer.drawn);
    TEST_ASSERT_EQUAL_INT(before.frames, state.steer.frames);
    TEST_ASSERT_TRUE(state.steer.settled);
}

static void
test_a_second_start_is_refused_while_recording(void) {
    open_recording(-1);
    const frame_record_out_t out = {fits, take, abandon, sink, SINK_SLICE};
    TEST_ASSERT_FALSE(frame_record_start(&out, KEYFRAME_EVERY));
    TEST_ASSERT_TRUE(frame_record_active());
    frame_record_stop();
    TEST_ASSERT_FALSE(frame_record_active());
}

#ifndef DEVICE_BUILD
#define POSITIONS_TYPE ASSET_TYPE('P', 'O', 'S', ' ')

/* Pack `name`: one entry holding the rig's first quad's positions. */
static void
write_positions_pack(const char* name) {
    const r3d_lit_mesh_t* quad = &rig->quad[0].mesh;
    const uint32_t bytes = (uint32_t)(sizeof(*quad->positions) * (size_t)quad->vertex_count);
    const uint32_t capacity = ASSET_PACK_HEADER_SIZE + ASSET_PACK_ENTRY_SIZE + (uint32_t)test_pack_aligned(bytes);
    uint8_t* pack_bytes = malloc(capacity);
    TEST_ASSERT_NOT_NULL(pack_bytes);
    test_pack_t pack = test_pack_begin(pack_bytes, capacity, 1);
    memcpy(test_pack_add(&pack, "pos", POSITIONS_TYPE, bytes), quad->positions, bytes);
    const uint32_t size = test_pack_finish(&pack);
    char path[64];
    (void)snprintf(path, sizeof path, "./%s.apak", name);
    test_write_file(path, pack_bytes, size);
    free(pack_bytes);
}

static void
remove_positions_packs(void) {
    (void)remove("./suite_record_first.apak");
    (void)remove("./suite_record_second.apak");
}

/* The rig's first quad drawn from pack `name`'s positions; the load to release. */
static handle_t
draw_from_pack(const char* name) {
    const handle_t load = asset_store_load(name);
    const asset_pack_t* pack = asset_store_loaded(load);
    TEST_ASSERT_NOT_NULL(pack);
    asset_view_t view;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(pack, "pos", POSITIONS_TYPE, &view));
    rig->quad[0].mesh.positions = (const int16_t (*)[3])view.data;
    draw_frame();
    return load;
}

/* A scene switch between keyframes: the next pack mounts in the slot the
 * last one freed, perhaps at the same address. Every mesh is recorded
 * again, whether its pointers moved or not, and the slot is named anew. */
static void
test_a_pack_mounted_in_a_freed_slot_between_keyframes_is_named_again(void) {
    open_recording(-1);
    const int16_t (*own)[3] = rig->quad[0].mesh.positions;
    test_asset_dir_use(".");
    suite_add_test_cleanup(remove_positions_packs);
    write_positions_pack("suite_record_first");
    write_positions_pack("suite_record_second");
    asset_store_release(draw_from_pack("suite_record_first"));
    const handle_t second = draw_from_pack("suite_record_second");
    rig->quad[0].mesh.positions = own;
    asset_store_release(second);
    find_records();
    TEST_ASSERT_EQUAL_INT(RASTER_RIG_QUADS, count_in_frame(1, FRAME_RECORD_MESH));
    frame_record_pack_t first_pack, second_pack;
    memcpy(&first_pack, first_in_frame(0, FRAME_RECORD_PACK)->body, sizeof first_pack);
    memcpy(&second_pack, first_in_frame(1, FRAME_RECORD_PACK)->body, sizeof second_pack);
    TEST_ASSERT_EQUAL_UINT8(first_pack.slot, second_pack.slot);
    TEST_ASSERT_EQUAL_STRING("suite_record_first", first_pack.name);
    TEST_ASSERT_EQUAL_STRING("suite_record_second", second_pack.name);
}
#endif

void
run_frame_record_suite(void) {
    RUN_TEST(test_a_stream_opens_with_its_header_then_each_frame_with_frame_view_and_choice);
    RUN_TEST(test_keyframes_carry_every_mesh_and_the_frames_between_only_one_that_moved);
    RUN_TEST(test_a_frame_with_no_room_is_dropped_whole_and_counted_and_the_next_is_a_keyframe);
    RUN_TEST(test_a_keyframe_larger_than_the_links_ring_crosses_it_in_slices);
    RUN_TEST(test_a_frame_between_keyframes_drops_when_the_ring_is_one_byte_short);
    RUN_TEST(test_a_reader_gone_mid_frame_abandons_the_recording);
    RUN_TEST(test_a_frame_sent_longer_than_it_was_sized_abandons_the_recording);
    RUN_TEST(test_a_changed_tunable_rides_in_the_next_frame_and_every_keyframe_while_off_its_initial);
    RUN_TEST(test_a_tunable_set_between_a_frames_two_walks_leaves_the_frame_whole);
    RUN_TEST(test_a_keyframes_picture_is_hashed_into_the_next_frame_and_the_last_one_at_stop);
    RUN_TEST(test_a_keyframe_without_a_snapshot_drops_instead_of_reusing_lod_state);
    RUN_TEST(test_a_second_start_is_refused_while_recording);
    RUN_TEST(test_a_choice_carries_the_contexts_own_step_scale_size_and_generated_flag);
    RUN_TEST(test_a_settings_record_is_the_callers_own_not_the_tuned_copy);
    RUN_TEST(test_settings_written_read_back_field_by_field);
    RUN_TEST(test_a_settings_field_the_record_does_not_name_reads_as_its_default);
    RUN_TEST(test_a_settings_field_this_engine_does_not_know_is_skipped);
    RUN_TEST(test_a_settings_body_the_engine_cannot_read_is_refused);
    RUN_TEST(test_a_keyframes_lodstate_carries_the_contexts_steer_and_the_rasters_pick_round);
    RUN_TEST(test_a_mesh_in_no_pack_is_named_by_no_pack_and_no_pack_is_named);
    RUN_TEST(test_a_mesh_lit_per_face_is_recorded_as_lit_per_face);
    RUN_TEST(test_mesh_records_follow_texturing_changes);
    RUN_TEST(test_a_mesh_with_plain_tiles_records_that_only_some_textures_draw);
    RUN_TEST(test_mesh_records_follow_the_merge_of_its_tints);
    RUN_TEST(test_mesh_records_follow_backdrop_changes);
#ifndef DEVICE_BUILD
    RUN_TEST(test_a_pack_mounted_in_a_freed_slot_between_keyframes_is_named_again);
#endif
    RUN_TEST(test_a_posed_mesh_names_its_bind_and_its_palette_rides_each_keyframe_and_each_new_pose);
    RUN_TEST(test_a_built_mesh_carries_its_source_whole_each_keyframe_and_each_build);
    RUN_TEST(test_a_textured_built_mesh_carries_its_uvs_after_its_triangles);
    RUN_TEST(test_a_built_meshs_curves_go_once_a_keyframe_interval_named_by_their_id);
    RUN_TEST(test_curves_in_a_dropped_frame_go_again_in_the_keyframe_after_it);
    RUN_TEST(test_a_built_meshs_texturing_goes_as_its_material_then_charts_shifts_and_codes);
    RUN_TEST(test_contact_footprints_drawn_in_a_frame_go_as_one_contact_record_in_it);
    RUN_TEST(test_a_generated_frame_on_a_keyframes_turn_hands_the_keyframe_to_the_next_drawn_frame);
    RUN_TEST(test_generated_frames_after_a_drop_wait_for_a_drawn_keyframe);
    RUN_TEST(test_a_hash_whose_frame_is_dropped_rides_the_next_frame_taken);
    RUN_TEST(test_a_mesh_struct_rewritten_in_place_with_new_arrays_is_recorded_again);
    RUN_TEST(test_each_instance_drawing_a_rebuilt_mesh_carries_the_build);
    RUN_TEST(test_a_build_before_a_generated_frame_rides_the_next_drawn_frame);
    RUN_TEST(test_a_full_note_table_gives_its_oldest_note_to_a_new_build);
    RUN_TEST(test_a_mesh_made_in_a_block_forgets_the_notes_of_meshes_that_lived_there);
}

SUITE_REGISTER(run_frame_record_suite);
