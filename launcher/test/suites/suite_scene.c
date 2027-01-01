/*
 * Portable scene-manager tests use small packs with distinct quad colours
 * so pixels identify the drawn entry. Each camera stands CAMERA_DISTANCE in
 * front of the quads' plane with a half-field tangent of 1, so a unit across
 * is PIXELS_PER_UNIT pixels from the centre.
 */

#include <limits.h>
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "anim/anim_tracks_format.h"
#include "box3f_expect.h"
#include "collections/bits.h"
#include "hash/crc32.h"
#include "math/scalar/math_const.h"
#include "suites.h"
#include "unity.h"

#include "anim/anim_tracks.h"
#include "app/app_arena.h"
#include "asset/asset_pack.h"
#include "asset/asset_store.h"
#include "gfx/target/gfx_color.h"
#ifndef DEVICE_BUILD
#include "display/display.h"
#include "draw/draw.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_internal.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "gfx/present/gfx_test.h"
#include "shell/shell_frame.h"
#include "ui/ui.h"
#endif
#include "core/memory.h"
#include "core/tune.h"
#ifdef HOST_HEAP_ARENA
#include "job_calls.h"
#endif
#include "asset/asset_store.h"
#include "asset/asset_store_shell.h"
#include "lcol_name_vectors.h"
#include "math/scalar/mathi.h"
#include "render/context/render_context.h"
#include "render/lcol_format.h"
#include "render/llod_format.h"
#include "render/lmor_format.h"
#include "render/texture/r3d_texture.h"
#include "render/texture/r3d_texture_scale.h"
#include "render/texture/r3d_texture_tint.h"
#include "scene/animator/animator.h"
#include "scene/camera/camera.h"
#include "scene/director/director.h"
#include "scene/light/light.h"
#include "scene/renderer/renderer.h"
#include "scene/scene.h"
#include "scene/scene_internal.h"
#include "scene/scene_shell.h"
#include "scene/skin/skin.h"
#include "scene/transform/transform.h"
#include "test_alloc.h"
#include "test_anim_tracks.h"
#include "test_pack.h"
#include "test_scene_director.h"
#include "testkit/cleanup.h"

#ifndef DEVICE_BUILD
#include <stdio.h>

#include "../scene_examples/animator.c"
#include "../scene_examples/hall.c"
#include "../scene_examples/load_scene_async.c"
#include "../scene_examples/present.c"
#include "anim/anim_skeleton_format.h"
#include "asset/asset_file.h"
#include "image/pixel/rgb565.h"
#include "render/r3d_skin_format.h"
#include "test_asset_dir.h"
#include "ui/ui_internal.h"
#endif

#define SIZE               64
#define CENTER             (SIZE / 2)
#define PICTURE_HEIGHT     (SIZE / 2)
#define GREEN_PIXEL_OFFSET 6
#define CAMERA_DISTANCE    10
/* Under a tenth of one depth step at CAMERA_DISTANCE, z^2 / (65535 depth_near)
 * with depth_near at most CAMERA_DISTANCE. */
#define BACKDROP_TIE_GAP   1e-5F
#define PIXELS_PER_UNIT    ((float)CENTER / CAMERA_DISTANCE)
#define CLEAR_RGB          0x336699
#define QUAD_BYTES         (R3D_LIT_MESH_HEADER_BYTES + 88)
#define PACK_MAX           32768
#define SENTINEL           0x5A5A

/* Takes of a test's lender whose place and size are kept. */
#define LENT_TAKES_MAX     32

/* Copies of one mesh a test draws, to make a culled list worth measuring. */
#define INSTANCES_MAX      64

/* A unit quad in the plane z = 0, two-sided, in one colour. The arrays sit
 * one after another after the header. */
enum {
    QUAD_VERTICES = 4,
    QUAD_TRIANGLES = 2,
    MESH_HEADER = R3D_LIT_MESH_HEADER_BYTES,
    MESH_SCALE_AT = 4 * sizeof(uint32_t),
    RIG_JOINTS = 4,
    RIG_ENTRIES = 11,
    RIG_MESH_BYTES = R3D_LIT_MESH_HEADER_BYTES + 160,
    RIG_VERTICES = 2 * QUAD_VERTICES,
    RIG_DURATION_MS = 1000,
    RIG_GROUND_MM_S = 300,
    RIG_TRAVEL = 4,
    RIG_AXIS_X = 0, /* a clip's travel axis */
    RIG_AXIS_Y = 1
};

static void
make_quad_entry(uint8_t* entry, uint8_t red, uint8_t green, uint8_t blue, int copies) {
    const int vertices = QUAD_VERTICES * copies, triangles = QUAD_TRIANGLES * copies;
    const uint32_t positions = MESH_HEADER, colors = positions + vertices * sizeof(int16_t[3]);
    const uint32_t corners_at = colors + vertices * sizeof(uint8_t[3]);
    const uint32_t clusters = corners_at + triangles * sizeof(uint16_t[3]);
    const uint32_t nodes = mathi_size_ceil(clusters + copies * sizeof(r3d_lit_cluster_t), sizeof(uint32_t));
    const uint32_t words[] = {vertices, triangles, copies, 1, 1, positions, colors, corners_at, clusters, nodes, 0, 0};
    for (size_t i = 0; i < sizeof words / sizeof words[0]; i++) {
        test_pack_put32(entry + sizeof(uint32_t) * i, words[i]);
    }
    static const int16_t points[QUAD_VERTICES][3] = {{-1, -1, 0}, {1, -1, 0}, {1, 1, 0}, {-1, 1, 0}};
    static const uint16_t corners[QUAD_TRIANGLES][3] = {{0, 1, 2}, {0, 2, 3}};
    for (int c = 0; c < copies; c++) {
        memcpy(entry + positions + c * sizeof points, points, sizeof points);
        for (int v = c * QUAD_VERTICES; v < (c + 1) * QUAD_VERTICES; v++) {
            const uint8_t color[] = {red, green, blue};
            memcpy(entry + colors + v * sizeof color, color, sizeof color);
        }
        for (int t = 0; t < QUAD_TRIANGLES; t++) {
            for (int axis = 0; axis < 3; axis++) {
                test_pack_put16(entry + corners_at + (c * QUAD_TRIANGLES + t) * sizeof(uint16_t[3])
                                    + axis * sizeof(uint16_t),
                                corners[t][axis] + c * QUAD_VERTICES);
            }
        }
        const r3d_lit_cluster_t cluster = {
            c * QUAD_VERTICES, QUAD_VERTICES, c * QUAD_TRIANGLES, QUAD_TRIANGLES, {{-1, -1, 0}, {1, 1, 0}}, true, 0, 0};
        memcpy(entry + clusters + c * sizeof cluster, &cluster, sizeof cluster);
    }
    const r3d_lit_node_t node = {{{-1, -1, 0}, {1, 1, 0}}, 0, copies, true};
    memcpy(entry + nodes, &node, sizeof node);
}

static const struct {
    const char* name;
    uint8_t red, green, blue;
} QUADS[] = {{"red", 255, 0, 0}, {"green", 0, 255, 0}, {"blue", 0, 0, 255}};

#define QUAD_COUNT 3

/* A clip of the camera node flying 5 units along x in a second, facing down
 * +z. Both tracks share the times; each array starts where the last ends. */
enum {
    FLIGHT_TIMES = TEST_TRACKS_HEADER_SIZE + (2 * (TEST_TRACK_ROW_SIZE + TEST_TRACK_STRING_SLOT)),
    FLIGHT_POSITIONS = FLIGHT_TIMES + (2 * sizeof(float)),
    FLIGHT_TURNS = FLIGHT_POSITIONS + (6 * sizeof(float)),
    FLIGHT_BYTES = FLIGHT_TURNS + (8 * sizeof(float)),
    FLIGHT_DURATION_MS = 1000
};

/* A camera translation must be three-wide; unkeyed rotation retains its value. */
static const struct {
    const char* id;
    anim_value_t position_type;
    int track_count;
} CLIPS[] = {{"flight", ANIM_VALUE_VEC3, 2}, {"skewed", ANIM_VALUE_VEC2, 2}, {"unturned", ANIM_VALUE_VEC3, 1}};

#define CLIP_COUNT ((int)(sizeof CLIPS / sizeof CLIPS[0]))

static void
make_clip_entry(uint8_t* entry, anim_value_t position_type, int track_count) {
    const float times[] = {0.0F, 1.0F};
    const float positions[] = {0, 0, -10, 5, 0, -10};
    const float turns[] = {0, 0, 0, 1, 0, 0, 0, 1};
    test_tracks_header(entry, track_count, FLIGHT_DURATION_MS);
    test_track_row(entry, 0,
                   &(test_track_t){.path = ANIM_TARGET_SELF,
                                   .field = "position",
                                   .component = ANIM_COMPONENT_TRANSFORM,
                                   .times = FLIGHT_TIMES,
                                   .values = FLIGHT_POSITIONS,
                                   .keys = 2,
                                   .type = position_type,
                                   .interp = ANIM_LINEAR});
    if (track_count > 1) {
        test_track_row(entry, 1,
                       &(test_track_t){.path = ANIM_TARGET_SELF,
                                       .field = "rotation",
                                       .component = ANIM_COMPONENT_TRANSFORM,
                                       .times = FLIGHT_TIMES,
                                       .values = FLIGHT_TURNS,
                                       .keys = 2,
                                       .type = ANIM_VALUE_QUAT,
                                       .interp = ANIM_LINEAR});
    }
    test_pack_put_floats(entry + FLIGHT_TIMES, times, 2);
    test_pack_put_floats(entry + FLIGHT_POSITIONS, positions, 6);
    test_pack_put_floats(entry + FLIGHT_TURNS, turns, 8);
}

#define IDENTITY {{{{1, 0, 0}, {0, 1, 0}, {0, 0, 1}}}, {0, 0, 0}}
#define AT(x, y, z)                                                                                                    \
    {                                                                                                                  \
        {{{1, 0, 0}, {0, 1, 0}, {0, 0, 1}}}, { x, y, z }                                                               \
    }
#define CAMERA_AT(x)   AT(x, 0, -CAMERA_DISTANCE) /* a camera's pose, x across */
#define MIRRORED       {{{{-1, 0, 0}, {0, 1, 0}, {0, 0, 1}}}, {0, 0, 0}}

/* The herd's pool: skinned copies of one mesh, all but the first hidden. */
#define HERD_POOL      8

/* The crowd: a camera and CROWD_QUADS red quads in a row, more renderers than
 * one partial redraw's changed boxes hold when two crowds move together. */
#define CROWD_QUADS    9
#define CROWD_ENTITIES (CROWD_QUADS + 1)

/* What a scene entry holds, written out as tools/r3d/scene_asset.py would.
 * Every camera has a half field of view and a near plane of 1. */
typedef struct {
    const char* id;
    int entity_count, renderer_count, camera_count;

    struct {
        const char* name;
        scene_asset_transform_t at;
    } entities[CROWD_ENTITIES];

    struct {
        int entity;
        const char* mesh;
        bool backdrop;
    } renderers[CROWD_QUADS];

    struct {
        int entity;
        uint32_t clear_rgb;
        const char* clip;
    } cameras[2];

    int skinned; /* entities 0 up to this draw the skinned red quad, each with its own animator */
    bool lit;
} scene_spec_t;

typedef struct {
    uint8_t mode;
    uint16_t default_clip;
    vec3f_t ambient;
    float intensity;
    float tonemap_white;
    bool timeline_clips;
} skin_fixture_options_t;

static const skin_fixture_options_t SKIN_OPTIONS = {R3D_SKIN_LIGHT_DIRECT, 0, {0.25F, 0.5F, 0.75F}, 0.3F, 0.4F, false};

static const scene_spec_t SCENES[] = {
    /* a camera, a red quad at the origin and a green one 4 units right */
    {"test_pair",
     3,
     2,
     1,
     {{"camera", CAMERA_AT(0)}, {"red", IDENTITY}, {"green", AT(4, 0, 0)}},
     {{1, "red", false}, {2, "green", false}},
     {{0, CLEAR_RGB, ""}},
     false,
     false},
    /* its own camera and one blue quad at the origin */
    {"test_solo",
     2,
     1,
     1,
     {{"eye", CAMERA_AT(0)}, {"blue", IDENTITY}},
     {{1, "blue", false}},
     {{0, CLEAR_RGB, ""}},
     false,
     false},
    /* the same as solo, its camera clearing to a colour of its own */
    {"test_sky",
     2,
     1,
     1,
     {{"eye", CAMERA_AT(0)}, {"blue", IDENTITY}},
     {{1, "blue", false}},
     {{0, 0x996633, ""}},
     false,
     false},
    /* names a mesh the pack does not hold */
    {"test_broken",
     2,
     2,
     0,
     {{"red", IDENTITY}, {"gone", IDENTITY}},
     {{0, "red", false}, {1, "gone", false}},
     {{0}},
     false,
     false},
    /* a camera that flies the clip "flight", and a red quad */
    {"test_flight",
     2,
     1,
     1,
     {{"camera", IDENTITY}, {"red", IDENTITY}},
     {{1, "red", false}},
     {{0, CLEAR_RGB, "flight"}},
     false,
     false},
    /* two cameras, 4 units apart, and a red quad at the origin */
    {"test_twin",
     3,
     1,
     2,
     {{"left", CAMERA_AT(0)}, {"right", CAMERA_AT(4)}, {"red", IDENTITY}},
     {{2, "red", false}},
     {{0, CLEAR_RGB, ""}, {1, CLEAR_RGB, ""}},
     false,
     false},
    /* a still camera first, then one flying the clip "flight", and a red quad */
    {"test_still_then_flight",
     3,
     1,
     2,
     {{"visitor", CAMERA_AT(0)}, {"camera", IDENTITY}, {"red", IDENTITY}},
     {{2, "red", false}},
     {{0, CLEAR_RGB, ""}, {1, CLEAR_RGB, "flight"}},
     false,
     false},
    {.id = "test_aliases",
     .entity_count = 2,
     .camera_count = 2,
     .entities = {{"camera", CAMERA_AT(0)}, {"right", CAMERA_AT(4)}},
     .cameras = {{.entity = 0, .clear_rgb = CLEAR_RGB, .clip = "flight"},
                 {.entity = 1, .clear_rgb = CLEAR_RGB, .clip = "flight"}}},
    /* a camera flying a clip the pack does not hold */
    {"test_lost",
     2,
     1,
     1,
     {{"camera", IDENTITY}, {"red", IDENTITY}},
     {{1, "red", false}},
     {{0, CLEAR_RGB, "nowhere"}},
     false,
     false},
    /* cameras flying a translation of the wrong width, and a clip with no rotation */
    {"test_skewed",
     2,
     1,
     1,
     {{"camera", IDENTITY}, {"red", IDENTITY}},
     {{1, "red", false}},
     {{0, CLEAR_RGB, "skewed"}},
     false,
     false},
    {"test_unturned",
     2,
     1,
     1,
     {{"camera", IDENTITY}, {"red", IDENTITY}},
     {{1, "red", false}},
     {{0, CLEAR_RGB, "unturned"}},
     false,
     false},

    {.id = "test_lit",
     .lit = true,
     .entity_count = 3,
     .renderer_count = 1,
     .camera_count = 1,
     .entities = {{"camera", CAMERA_AT(0)}, {"red", IDENTITY}, {"sun", IDENTITY}},
     .renderers = {{1, "red", false}},
     .cameras = {{0, CLEAR_RGB, ""}}},
    {.id = "test_mixed",
     .skinned = true,
     .entity_count = 2,
     .renderer_count = 2,
     .entities = {{"red", IDENTITY}, {"copy", AT(4, 0, 0)}},
     .renderers = {{1, "red", false}, {0, "red", false}}},
    {.id = "test_herd",
     .skinned = HERD_POOL,
     .entity_count = HERD_POOL,
     .renderer_count = HERD_POOL,
     .entities = {{"copy0", AT(0, 0, 0)},
                  {"copy1", AT(1, 0, 0)},
                  {"copy2", AT(2, 0, 0)},
                  {"copy3", AT(3, 0, 0)},
                  {"copy4", AT(4, 0, 0)},
                  {"copy5", AT(5, 0, 0)},
                  {"copy6", AT(6, 0, 0)},
                  {"copy7", AT(7, 0, 0)}}},
    {.id = "test_skin",
     .skinned = true,
     .entity_count = 2,
     .renderer_count = 1,
     .entities = {{"red", IDENTITY}, {"lamp", IDENTITY}},
     .renderers = {{0, "red", false}}},
    /* a red quad 2 units left, carrying a green one 4 units to its right */
    {.id = "test_family",
     .entity_count = 3,
     .renderer_count = 2,
     .camera_count = 1,
     .entities = {{"camera", CAMERA_AT(0)}, {"red", AT(-2, 0, 0)}, {"green", AT(4, 0, 0)}}, /* green's parent: red */
     .renderers = {{1, "red", false}, {2, "green", false}},
     .cameras = {{0, CLEAR_RGB, ""}}},
    /* a scaled root, a turned child, a grandchild that draws; and a second root carrying a quad */
    {.id = "test_tree",
     .entity_count = 5,
     .renderer_count = 2,
     .entities = {{"root", {{{{2, 0, 0}, {0, 2, 0}, {0, 0, 2}}}, {1, 0, 0}}},
                  {"arm", {{{{0, -1, 0}, {1, 0, 0}, {0, 0, 1}}}, {0, 2, 0}}},
                  {"hand", AT(1, 0, 0)},
                  {"other", AT(0, 0, 5)},
                  {"cup", AT(0, 1, 0)}},
     .renderers = {{2, "red", false}, {4, "green", false}}},
    /* a root scaled 2 along x only, carrying a quad */
    {.id = "test_uneven",
     .entity_count = 2,
     .renderer_count = 1,
     .entities = {{"stretched", {{{{2, 0, 0}, {0, 1, 0}, {0, 0, 1}}}, {0, 0, 0}}}, {"quad", AT(1, 0, 0)}},
     .renderers = {{1, "red", false}}},
    /* a red quad turned inside out */
    {.id = "test_mirror",
     .entity_count = 1,
     .renderer_count = 1,
     .entities = {{"mirror", MIRRORED}},
     .renderers = {{0, "red", false}}},
    /* its own camera and nine red quads side by side, a unit apart, centred */
    {.id = "test_crowd",
     .entity_count = CROWD_ENTITIES,
     .renderer_count = CROWD_QUADS,
     .camera_count = 1,
     .entities = {{"camera", CAMERA_AT(0)},
                  {"q0", AT(-4, 0, 0)},
                  {"q1", AT(-3, 0, 0)},
                  {"q2", AT(-2, 0, 0)},
                  {"q3", AT(-1, 0, 0)},
                  {"q4", AT(0, 0, 0)},
                  {"q5", AT(1, 0, 0)},
                  {"q6", AT(2, 0, 0)},
                  {"q7", AT(3, 0, 0)},
                  {"q8", AT(4, 0, 0)}},
     .renderers = {{1, "red", false},
                   {2, "red", false},
                   {3, "red", false},
                   {4, "red", false},
                   {5, "red", false},
                   {6, "red", false},
                   {7, "red", false},
                   {8, "red", false},
                   {9, "red", false}},
     .cameras = {{0, CLEAR_RGB, ""}}},
    {"hall",
     2,
     1,
     1,
     {{"camera", CAMERA_AT(0)}, {"statue", IDENTITY}},
     {{1, "red", false}},
     {{0, CLEAR_RGB, ""}},
     false,
     false},
    {.id = "meadow",
     .skinned = true,
     .entity_count = 2,
     .renderer_count = 1,
     .entities = {{"subject", IDENTITY}, {"lamp", IDENTITY}},
     .renderers = {{0, "red", false}}},
    /* a red backdrop quad at the origin and a green quad half as far again
     * behind it: nearer than twice the backdrop's distance, so it shows */
    {"test_backdrop_near",
     3,
     2,
     1,
     {{"camera", CAMERA_AT(0)}, {"red", IDENTITY}, {"green", AT(0, 0, CAMERA_DISTANCE / 2)}},
     {{1, "red", true}, {2, "green", false}},
     {{0, CLEAR_RGB, ""}},
     false,
     false},
    /* a red backdrop quad and a green quad in front of it by a small part of
     * one depth step: they would tie, and the red drawn first would win */
    {"test_backdrop_tie",
     3,
     2,
     1,
     {{"camera", CAMERA_AT(0)}, {"red", IDENTITY}, {"green", AT(0, 0, -BACKDROP_TIE_GAP)}},
     {{1, "red", true}, {2, "green", false}},
     {{0, CLEAR_RGB, ""}},
     false,
     false},
    /* the same, the green quad three times as far as the backdrop: hidden */
    {"test_backdrop_far",
     3,
     2,
     1,
     {{"camera", CAMERA_AT(0)}, {"red", IDENTITY}, {"green", AT(0, 0, 2 * CAMERA_DISTANCE)}},
     {{1, "red", true}, {2, "green", false}},
     {{0, CLEAR_RGB, ""}},
     false,
     false},
};

/* The bytes of an entity_parents part, padded as the writer pads every part. */
static uint32_t
parents_size(int entities) {
    return (uint32_t)mathi_size_ceil(sizeof(uint16_t) * (size_t)entities, sizeof(uint32_t));
}

enum { FAMILY_PARENT = 1, FAMILY_CHILD = 2 };

/* Which entities have a parent; every other entity is a root. */
static const struct {
    const char* scene;
    int child, parent;
} PARENTS[] = {{"test_family", FAMILY_CHILD, FAMILY_PARENT},
               {"test_tree", 1, 0},
               {"test_tree", 2, 1},
               {"test_tree", 4, 3},
               {"test_uneven", 1, 0}};

static uint16_t
parent_index(const scene_spec_t* s, int entity) {
    for (size_t i = 0; i < sizeof PARENTS / sizeof PARENTS[0]; i++) {
        if (strcmp(s->id, PARENTS[i].scene) == 0 && entity == PARENTS[i].child) {
            return (uint16_t)PARENTS[i].parent;
        }
    }
    return SCENE_ASSET_PARENT_ROOT;
}

#define SCENE_COUNT ((int)(sizeof SCENES / sizeof SCENES[0]))

static const scene_spec_t*
spec_named(const char* id) {
    for (int i = 0; i < SCENE_COUNT; i++) {
        if (strcmp(SCENES[i].id, id) == 0) {
            return &SCENES[i];
        }
    }
    TEST_FAIL_MESSAGE(id);
    return NULL;
}

#define BAD_SCENE "test_bad" /* the pair, its second renderer naming entity 9 */

static int
camera_clip_count(const scene_spec_t* s) {
    int count = 0;
    for (int i = 0; i < s->camera_count; i++) {
        count += s->cameras[i].clip[0] != '\0';
    }
    return count;
}

/* A names row: the name's hash, then the name, NUL padded as the rest of the row is. */
static void
put_name(uint8_t* row, const char* name) {
    test_pack_put32(row + SCENE_ASSET_NAME_AT_HASH, name_hash(name));
    memcpy(row + SCENE_ASSET_NAME_AT_TEXT, name, strlen(name));
}

static uint32_t
scene_entry_size(const scene_spec_t* s) {
    return SCENE_ASSET_HEADER_SIZE
           + ((uint32_t)s->entity_count * (sizeof(scene_asset_name_t) + sizeof(scene_asset_transform_t)))
           + (uint32_t)mathi_size_ceil((size_t)(s->renderer_count - s->skinned) * sizeof(scene_asset_renderer_t),
                                       sizeof(uint32_t))
           + ((uint32_t)s->camera_count * sizeof(scene_asset_camera_t)) + sizeof(scene_asset_settings_t)
           + camera_clip_count(s) * (sizeof(scene_asset_animator_t) + ASSET_NAME_MAX)
           + (s->lit ? sizeof(scene_asset_light_t) : 0)
           + (uint32_t)s->skinned
                 * (sizeof(scene_asset_skinned_renderer_t) + sizeof(scene_asset_animator_t) + 2 * ASSET_NAME_MAX)
           + parents_size(s->entity_count);
}

/* Writes the header of an entry with `counts` rows of `sizes` bytes in each
 * part, each part 4-aligned, and its offsets into `offsets`; returns the
 * entry's size. A NULL entry only measures. */
static uint32_t
put_scene_header(uint8_t* entry, const uint16_t* counts, const size_t* sizes, uint32_t* offsets) {
    uint32_t at = SCENE_ASSET_HEADER_SIZE;
    if (entry != NULL) {
        test_pack_put16(entry, SCENE_ASSET_VERSION);
    }
    for (int i = 0; i < SCENE_ASSET_PART_COUNT; i++) {
        offsets[i] = at;
        if (entry != NULL) {
            test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + i * sizeof(uint16_t), counts[i]);
            test_pack_put32(entry + SCENE_ASSET_AT_OFFSETS + i * sizeof(uint32_t), at);
        }
        at += (uint32_t)mathi_size_ceil(counts[i] * sizes[i], sizeof(uint32_t));
    }
    return at;
}

static void
make_scene_entry_with_skin(uint8_t* entry, const scene_spec_t* s, const skin_fixture_options_t* options) {
    const uint16_t skins = s->skinned;
    const int skin_clips = options->timeline_clips ? 3 : 2;
    const uint16_t clips = camera_clip_count(s) + skin_clips * skins;
    const uint16_t lights = s->lit;
    const uint16_t counts[SCENE_ASSET_PART_COUNT] = {s->entity_count,
                                                     s->entity_count,
                                                     s->renderer_count - skins,
                                                     s->camera_count,
                                                     lights,
                                                     skins,
                                                     camera_clip_count(s) + skins,
                                                     clips,
                                                     1,
                                                     s->entity_count};
    static const size_t sizes[SCENE_ASSET_PART_COUNT] = {
        sizeof(scene_asset_name_t),     sizeof(scene_asset_transform_t),
        sizeof(scene_asset_renderer_t), sizeof(scene_asset_camera_t),
        sizeof(scene_asset_light_t),    sizeof(scene_asset_skinned_renderer_t),
        sizeof(scene_asset_animator_t), ASSET_NAME_MAX,
        sizeof(scene_asset_settings_t), sizeof(uint16_t)};
    uint32_t* offsets = malloc(SCENE_ASSET_PART_COUNT * sizeof *offsets);
    TEST_ASSERT_NOT_NULL(offsets);
    (void)put_scene_header(entry, counts, sizes, offsets);
    for (int i = 0; i < s->entity_count; i++) {
        put_name(entry + offsets[SCENE_ASSET_NAMES] + sizeof(scene_asset_name_t) * i, s->entities[i].name);
        memcpy(entry + offsets[SCENE_ASSET_TRANSFORMS] + sizeof(scene_asset_transform_t) * i, &s->entities[i].at,
               sizeof(scene_asset_transform_t));
        test_pack_put16(entry + offsets[SCENE_ASSET_PARENTS] + sizeof(uint16_t) * i, parent_index(s, i));
    }
    for (int i = 0; i < s->renderer_count - skins; i++) {
        const scene_asset_renderer_t row = {.entity = s->renderers[i].entity,
                                            .colour_set = SCENE_ASSET_COLOUR_SET_OWN,
                                            .flags = s->renderers[i].backdrop ? SCENE_RENDERER_BACKDROP : 0U};
        uint8_t* bytes = entry + offsets[SCENE_ASSET_RENDERERS] + sizeof row * i;
        memcpy(bytes, &row, sizeof row);
        memcpy(bytes + offsetof(scene_asset_renderer_t, mesh), s->renderers[i].mesh, strlen(s->renderers[i].mesh));
    }
    for (uint16_t i = 0; i < skins; i++) {
        const scene_asset_skinned_renderer_t skin = {.entity = i, .mesh = "red", .skin = "rig.quad", .skeleton = "rig"};
        const scene_asset_animator_t animator = {.entity = i,
                                                 .clip_count = skin_clips,
                                                 .first_clip = skin_clips * i,
                                                 .default_clip = options->default_clip,
                                                 .wrap = ANIM_CLAMP};
        memcpy(entry + offsets[SCENE_ASSET_SKINS] + sizeof skin * i, &skin, sizeof skin);
        memcpy(entry + offsets[SCENE_ASSET_ANIMATORS] + sizeof animator * i, &animator, sizeof animator);
        static const char TIMELINE_CLIPS[][ASSET_NAME_MAX] = {"idle", "walk", "gallop"};
        static const char RIG_CLIPS[][ASSET_NAME_MAX] = {"rig.move", "rig.back"};
        const char (*names)[ASSET_NAME_MAX] = options->timeline_clips ? TIMELINE_CLIPS : RIG_CLIPS;
        memcpy(entry + offsets[SCENE_ASSET_CLIPS] + ASSET_NAME_MAX * skin_clips * i, names,
               ASSET_NAME_MAX * skin_clips);
    }
    int clip = 0;
    for (int i = 0; i < s->camera_count; i++) {
        const scene_asset_camera_t row = {.entity = s->cameras[i].entity,
                                          .half_fov_short_tan = 1.0F,
                                          .near_z = 1.0F,
                                          .clear_rgb = s->cameras[i].clear_rgb};
        memcpy(entry + offsets[SCENE_ASSET_CAMERAS] + sizeof row * i, &row, sizeof row);
        if (s->cameras[i].clip[0] != '\0') {
            const scene_asset_animator_t animator = {
                .entity = row.entity, .clip_count = 1, .first_clip = clip, .default_clip = 0, .wrap = ANIM_LOOP};
            memcpy(entry + offsets[SCENE_ASSET_ANIMATORS] + sizeof animator * clip, &animator, sizeof animator);
            memcpy(entry + offsets[SCENE_ASSET_CLIPS] + ASSET_NAME_MAX * clip, s->cameras[i].clip,
                   strlen(s->cameras[i].clip));
            clip++;
        }
    }
    if (lights != 0) {
        const scene_asset_light_t light = {
            .entity = 2, .kind = SCENE_LIGHT_KIND_DIRECTIONAL, .color = {0.25F, 0.5F, 0.75F}, .intensity = 2.0F};
        memcpy(entry + offsets[SCENE_ASSET_LIGHTS], &light, sizeof light);
    }
    const scene_asset_settings_t settings = {.ambient_color = options->ambient,
                                             .ambient_intensity = skins != 0 ? options->intensity : 0.0F,
                                             .tonemap_white =
                                                 skins != 0 ? options->tonemap_white : SCENE_TONEMAP_WHITE_NONE};
    memcpy(entry + offsets[SCENE_ASSET_SETTINGS], &settings, sizeof settings);
    free(offsets);
}

static void
make_scene_entry(uint8_t* entry, const scene_spec_t* s) {
    make_scene_entry_with_skin(entry, s, &SKIN_OPTIONS);
}

static void
make_rig_skeleton(test_pack_t* pack, const char* id, int joints) {
    const uint32_t rest = ANIM_SKELETON_HEADER_SIZE + joints * ANIM_SKELETON_ROW_SIZE;
    const uint32_t strings = rest + joints * sizeof(float[ANIM_SKELETON_REST_WIDTH]);
    uint8_t* entry = test_pack_add(pack, id, ANIM_SKELETON_ASSET, strings + joints * sizeof("root"));
    test_pack_put16(entry + ANIM_SKELETON_AT_VERSION, ANIM_SKELETON_VERSION);
    entry[ANIM_SKELETON_AT_COUNT] = joints;
    test_pack_put32(entry + ANIM_SKELETON_AT_STRINGS, strings);
    test_pack_put32(entry + ANIM_SKELETON_AT_STRINGS_SIZE, joints * sizeof("root"));
    test_pack_put32(entry + ANIM_SKELETON_AT_REST, rest);
    static const char* const paths[] = {"root", "tip1", "tip2", "tip3"};
    static const float local[ANIM_SKELETON_REST_WIDTH] = {0, 0, 0, 0, 0, 0, 1, 1, 1, 1};
    for (int j = 0; j < joints; j++) {
        uint8_t* row = entry + ANIM_SKELETON_HEADER_SIZE + j * ANIM_SKELETON_ROW_SIZE;
        test_pack_put16(row, j * sizeof("root"));
        row[offsetof(anim_skeleton_joint_t, parent)] = j == 0 ? ANIM_SKELETON_ROOT : 0;
        memcpy(entry + strings + j * sizeof("root"), paths[j], sizeof("root"));
        test_pack_put_floats(entry + rest + j * sizeof local, local, ANIM_SKELETON_REST_WIDTH);
    }
}

static void
make_rig_skin(test_pack_t* pack, const char* id, int influences, int joints, int vertices, uint8_t mode) {
    const uint32_t records = R3D_SKIN_HEADER_SIZE + joints * sizeof(float[R3D_SKIN_MATRIX_WIDTH]);
    const int stride = 2 * influences + R3D_SKIN_RECORD_TAIL;
    uint8_t* entry = test_pack_add(pack, id, R3D_SKIN_ASSET, records + vertices * stride);
    test_pack_put16(entry + R3D_SKIN_AT_VERSION, R3D_SKIN_VERSION);
    entry[R3D_SKIN_AT_LIGHTING_MODE] = mode;
    entry[R3D_SKIN_AT_JOINTS] = joints;
    entry[R3D_SKIN_AT_INFLUENCES] = influences;
    test_pack_put32(entry + R3D_SKIN_AT_VERTICES, vertices);
    test_pack_put32(entry + R3D_SKIN_AT_INVERSE, R3D_SKIN_HEADER_SIZE);
    test_pack_put32(entry + R3D_SKIN_AT_RECORDS, records);
    static const float inverse[R3D_SKIN_MATRIX_WIDTH] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0};
    for (int j = 0; j < joints; j++) {
        test_pack_put_floats(entry + R3D_SKIN_HEADER_SIZE + j * sizeof inverse, inverse, R3D_SKIN_MATRIX_WIDTH);
    }
    for (int v = 0; v < vertices; v++) {
        uint8_t* row = entry + records + v * stride;
        for (int i = 0; i < influences; i++) {
            row[i] = i;
            row[influences + i] = R3D_SKIN_WEIGHT_SUM / influences;
        }
        row[influences] += R3D_SKIN_WEIGHT_SUM % influences;
        row[2 * influences + 2] = R3D_SKIN_NORMAL_SCALE;
    }
}

static void
make_rig_clip(test_pack_t* pack, const char* id, const char* target, uint8_t root, int axis, int travel) {
    enum {
        KEYS = 2,
        WIDTH = 3,
        TIMES = TEST_TRACKS_HEADER_SIZE + TEST_TRACK_ROW_SIZE + TEST_TRACK_STRING_SLOT,
        VALUES = TIMES + KEYS * sizeof(float),
        BYTES = VALUES + KEYS * WIDTH * sizeof(float)
    };

    uint8_t* entry = test_pack_add(pack, id, ANIM_TRACKS_ASSET, BYTES);
    test_tracks_header(entry, 1, RIG_DURATION_MS);
    test_pack_put16(entry + ANIM_TRACKS_AT_GROUND, RIG_GROUND_MM_S);
    entry[ANIM_TRACKS_AT_ROOT] = root;
    const test_track_t track = {target, "position", ANIM_COMPONENT_TRANSFORM, ANIM_VALUE_VEC3, TIMES, VALUES,
                                KEYS,   ANIM_LINEAR};
    test_track_row(entry, 0, &track);
    static const float times[] = {0, 1};
    float values[KEYS * WIDTH] = {0};
    values[WIDTH + axis] = (float)travel;
    test_pack_put_floats(entry + TIMES, times, KEYS);
    test_pack_put_floats(entry + VALUES, values, KEYS * WIDTH);
}

static void
make_rig_entries(test_pack_t* pack, const skin_fixture_options_t* options) {
    make_rig_skeleton(pack, "rig", RIG_JOINTS);
    make_rig_skeleton(pack, "rig.short", R3D_SKIN_INFLUENCES_MIN);
    make_rig_skin(pack, "rig.skin2", R3D_SKIN_INFLUENCES_MIN, RIG_JOINTS, RIG_VERTICES, R3D_SKIN_LIGHT_DIRECT);
    make_rig_skin(pack, "rig.skin4", R3D_SKIN_INFLUENCES_MAX, RIG_JOINTS, RIG_VERTICES, R3D_SKIN_LIGHT_DIRECT);
    make_rig_skin(pack, "rig.quad", R3D_SKIN_INFLUENCES_MIN, RIG_JOINTS, QUAD_VERTICES, options->mode);
    make_rig_skin(pack, "rig.shortj", R3D_SKIN_INFLUENCES_MIN, R3D_SKIN_INFLUENCES_MIN, RIG_VERTICES,
                  R3D_SKIN_LIGHT_DIRECT);
    make_rig_clip(pack, "rig.move", "root", ANIM_ROOT_SKELETON, RIG_AXIS_X, RIG_TRAVEL);
    make_rig_clip(pack, "rig.up", "root", ANIM_ROOT_SKELETON, RIG_AXIS_Y, RIG_TRAVEL);
    make_rig_clip(pack, "rig.back", "root", ANIM_ROOT_SKELETON, RIG_AXIS_X, -RIG_TRAVEL);
    make_rig_clip(pack, "property.move", "red", ANIM_ROOT_SCENE, RIG_AXIS_X, RIG_TRAVEL);
    make_quad_entry(test_pack_add(pack, "rig.mesh", R3D_LIT_MESH_ASSET, RIG_MESH_BYTES), 255, 0, 0, 2);
}

uint8_t*
scene_test_director_entry(test_pack_t* pack, uint8_t* bytes, size_t capacity, const uint16_t* counts,
                          const size_t* sizes, bool property) {
    const bool constrained = counts[SCENE_ASSET_CONSTRAINT_SOURCES] != 0;
    const bool visibility = counts[SCENE_ASSET_LIGHTS] != 0;
    static const scene_spec_t VISIBILITY_SCENE = {.id = SCENE_TEST_DIRECTOR_ID,
                                                  .skinned = VIS_COPIES,
                                                  .lit = true,
                                                  .entity_count = VIS_ROWS,
                                                  .renderer_count = VIS_COPIES,
                                                  .camera_count = 1,
                                                  .entities = {{"red", IDENTITY},
                                                               {"green", IDENTITY},
                                                               {"blue", IDENTITY},
                                                               {"camera", CAMERA_AT(0)},
                                                               {"lamp", IDENTITY},
                                                               {"parent", IDENTITY},
                                                               {"child", IDENTITY}},
                                                  .cameras = {{VIS_CAMERA, CLEAR_RGB, ""}}};
    static const scene_spec_t BASE_SCENE = {
        .id = SCENE_TEST_DIRECTOR_ID,
        .entity_count = 3,
        .renderer_count = 1,
        .skinned = 1,
        .camera_count = 1,
        .entities = {{"red", IDENTITY}, {"camera", CAMERA_AT(0)}, {"child", IDENTITY}, {"marker", IDENTITY}},
        .cameras = {{1, CLEAR_RGB, ""}}};
    scene_spec_t* spec = suite_test_calloc(1, sizeof *spec);
    *spec = visibility ? VISIBILITY_SCENE : BASE_SCENE;
    if (!visibility && (constrained || counts[SCENE_ASSET_HINGES] > 1)) {
        spec->entities[spec->entity_count - 1].name = "anchor";
        spec->entity_count++;
    }
    if (property) {
        spec->skinned = 0;
        spec->renderer_count = 0;
        if (!visibility) {
            spec->cameras[0].clip = "flight";
        }
    }
    const skin_fixture_options_t options = {.default_clip = property || visibility ? 0 : 1,
                                            .timeline_clips = !property};
    const uint32_t base_size = scene_entry_size(spec) + (options.timeline_clips ? spec->skinned * ASSET_NAME_MAX : 0);
    uint32_t end = base_size;
    for (int part = SCENE_ASSET_DIRECTORS; part < SCENE_ASSET_PART_COUNT; part++) {
        end += (uint32_t)(counts[part] * sizes[part]);
    }
    *pack = test_pack_begin(bytes, capacity, RIG_ENTRIES + 5 + (property ? 0 : 3));
    make_rig_entries(pack, &options);
    if (!property) {
        make_rig_clip(pack, "idle", "root", ANIM_ROOT_SKELETON, RIG_AXIS_X, 0);
        make_rig_clip(pack, "walk", "root", ANIM_ROOT_SKELETON, RIG_AXIS_X, RIG_TRAVEL);
        make_rig_clip(pack, "gallop", "root", ANIM_ROOT_SKELETON, RIG_AXIS_X, 2 * RIG_TRAVEL);
    }
    make_quad_entry(test_pack_add(pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES), 255, 0, 0, 1);
    make_clip_entry(test_pack_add(pack, "flight", ANIM_TRACKS_ASSET, FLIGHT_BYTES), ANIM_VALUE_VEC3, 2);
    uint8_t* entry = test_pack_add(pack, spec->id, SCENE_ASSET, end);
    make_scene_entry_with_skin(entry, spec, &options);
    uint32_t offset = base_size;
    for (int part = SCENE_ASSET_DIRECTORS; part < SCENE_ASSET_PART_COUNT; part++) {
        test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + part * sizeof(uint16_t), counts[part]);
        test_pack_put32(entry + SCENE_ASSET_AT_OFFSETS + part * sizeof(uint32_t), offset);
        offset += (uint32_t)(counts[part] * sizes[part]);
    }
    const uint32_t static_bytes = base_size;
    uint8_t* still = test_pack_add(pack, SCENE_TEST_STATIC_ID, SCENE_ASSET, static_bytes);
    make_scene_entry_with_skin(still, spec, &options);
    return entry;
}

/* The pack of every quad, scene and the clip, with the CRC set. */
static uint32_t
make_pack(uint8_t* bytes, const skin_fixture_options_t* options, bool probes) {
    static const char* const probe_names[] = {"test_pair" SH_PROBES_NAME_SUFFIX, "test_skin" SH_PROBES_NAME_SUFFIX};
    const int probe_count = sizeof probe_names / sizeof *probe_names;
    test_pack_t pack = test_pack_begin(
        bytes, PACK_MAX, QUAD_COUNT + SCENE_COUNT + 1 + CLIP_COUNT + RIG_ENTRIES + (probes ? probe_count : 0));
    for (int i = 0; i < QUAD_COUNT; i++) {
        uint8_t* entry = test_pack_add(&pack, QUADS[i].name, R3D_LIT_MESH_ASSET, QUAD_BYTES);
        make_quad_entry(entry, QUADS[i].red, QUADS[i].green, QUADS[i].blue, 1);
    }
    for (int i = 0; i < SCENE_COUNT; i++) {
        make_scene_entry_with_skin(test_pack_add(&pack, SCENES[i].id, SCENE_ASSET, scene_entry_size(&SCENES[i])),
                                   &SCENES[i], options);
    }
    uint8_t* bad = test_pack_add(&pack, BAD_SCENE, SCENE_ASSET, scene_entry_size(&SCENES[0]));
    make_scene_entry(bad, &SCENES[0]);
    test_pack_put16(bad + SCENE_ASSET_HEADER_SIZE + (3 * (32 + sizeof(scene_asset_transform_t)))
                        + sizeof(scene_asset_renderer_t),
                    9);
    for (int i = 0; i < CLIP_COUNT; i++) {
        make_clip_entry(test_pack_add(&pack, CLIPS[i].id, ANIM_TRACKS_ASSET, FLIGHT_BYTES), CLIPS[i].position_type,
                        CLIPS[i].track_count);
    }
    make_rig_entries(&pack, options);
    for (int grid = 0; probes && grid < probe_count; grid++) {
        uint8_t* entry =
            test_pack_add(&pack, probe_names[grid], SH_PROBES_ASSET, SH_PROBES_HEADER_SIZE + SH_PROBES_RECORD_SIZE);
        test_pack_put16(entry + SH_PROBES_AT_VERSION, SH_PROBES_VERSION);
        const float spacing[] = {1, 1, 1};
        test_pack_put_floats(entry + SH_PROBES_AT_SPACING, spacing, MAT3F_AXES);
        test_pack_put_floats(entry + SH_PROBES_AT_SCALE, spacing, 1);
        for (int axis = 0; axis < MAT3F_AXES; axis++) {
            test_pack_put16(entry + SH_PROBES_AT_DIMS + axis * sizeof(uint16_t), 1);
        }
        test_pack_put16(entry + SH_PROBES_HEADER_SIZE, grid + 1);
    }
    return test_pack_finish(&pack);
}

typedef struct {
    void* raw;      /* what the aligned allocation gave */
    uint8_t* bytes; /* aligned inside it, as a pack must be */
    uint16_t* pixels;
    uint16_t* held; /* a picture kept to compare the next with */
    r3d_instance_t* instances;
    void* saved_skin[2];
    asset_pack_t pack;
    scene_target_t target;
    uint8_t* lent; /* a test's own lender: its block and how much it handed out */
    size_t lent_used;
    void* lent_last;
    size_t lent_last_size;
    size_t lent_calls;
    bool on_arena; /* scenes take from the app arena, from `arena_mark` on */
    size_t arena_mark;

    /* Where the first LENT_TAKES_MAX takes lie and how big they are. */
    struct {
        const uint8_t* at;
        size_t size;
    } lent_takes[LENT_TAKES_MAX];
} fixture_t;

static fixture_t fx;

static void
release_fixture(void) {
    scene_unload_all();
    (void)scene_set_take(NULL);
    if (fx.on_arena) {
        app_arena_rewind(fx.arena_mark);
    }
    memory_free(fx.lent);
#ifndef DEVICE_BUILD
    gfx_reset_for_test();
#endif
    test_free_aligned(fx.raw);
    memory_free(fx.pixels);
    memory_free(fx.held);
    free(fx.instances);
    free(fx.saved_skin[0]);
    free(fx.saved_skin[1]);
    render_context_set_settings(render_context_main(), &RENDER_SETTINGS_DEFAULT);
    fx = (fixture_t){0};
}

/* Every test starts from an empty engine, so the order of tests is no one's
 * business. */
/* Not inlined: the pack it builds stays off every test's frame chain. */
static __attribute__((noinline)) void
fixture_with_skin(const skin_fixture_options_t* options) {
    scene_unload_all();
#ifndef DEVICE_BUILD
    hall = ENTITY_NONE;
    statue = ENTITY_NONE;
    scene = ENTITY_NONE;
    subject = ENTITY_NONE;
#endif
    fx.bytes = test_alloc_aligned(PACK_MAX, ASSET_PACK_BASE_ALIGN, &fx.raw);
    fx.pixels = malloc(sizeof(*fx.pixels) * SIZE * SIZE);
    fx.held = malloc(sizeof(*fx.held) * SIZE * SIZE);
    fx.instances = malloc(sizeof(*fx.instances) * INSTANCES_MAX);
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_NOT_NULL(fx.bytes);
    TEST_ASSERT_NOT_NULL(fx.pixels);
    TEST_ASSERT_NOT_NULL(fx.held);
    TEST_ASSERT_NOT_NULL(fx.instances);
    const uint32_t total = make_pack(fx.bytes, options, false);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, total));
    fx.target = (scene_target_t){fx.pixels, SIZE, SIZE, NULL, NULL};
}

static void
fixture(void) {
    fixture_with_skin(&SKIN_OPTIONS);
}

#define TEST_ASSERT_ENTITY(expected, actual) TEST_ASSERT_TRUE(handle_equal((expected), (actual)))
#define TEST_ASSERT_ENTITY_NONE(actual)      TEST_ASSERT_TRUE(handle_is_none(actual))

static entity_t
load(const char* name) {
    entity_t scene = scene_load_from(&fx.pack, name);
    TEST_ASSERT_EQUAL_INT_MESSAGE(PENDING_READY, scene_state(scene), name);
    return scene;
}

/* Whether the load of `root` failed: `why`, which may be NULL, says why.
 * Releases the root either way. */
static bool
fails(entity_t root, scene_failure_t* why) {
    scene_failure_t failure = {0};
    const bool failed = scene_failure(root, &failure);
    if (why != NULL) {
        *why = failure;
    }
    scene_release(root);
    return failed;
}

/* The columns of the scene `entity` is in: NULL while it is WAIT, FAILED or CANCELLED. */
static __attribute__((noinline)) scene_t*
columns_or_null(entity_t entity) {
    scene_row_t row;
    scene_root_t* record = scene_entity_lookup(entity, &row);
    TEST_ASSERT_NOT_NULL(record);
    return record->scene;
}

/* The columns of the loaded scene `entity` is in. */
static __attribute__((noinline)) scene_t*
columns(entity_t entity) {
    scene_t* scene = columns_or_null(entity);
    TEST_ASSERT_NOT_NULL(scene);
    return scene;
}

/* How many scenes are READY. */
static int
loaded_count(void) {
    int count = 0;
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        count += scene_ready_at(i) != NULL ? 1 : 0;
    }
    return count;
}

/* The columns of the `n`th READY scene, in record order. */
static scene_t*
loaded_at(int n) {
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        scene_t* scene = scene_ready_at(i);
        if (scene != NULL && n-- == 0) {
            return scene;
        }
    }
    return NULL;
}

/* The row of `entity` in its scene's columns. */
static scene_row_t
row_of(entity_t entity) {
    scene_row_t row = SCENE_ROW_NONE;
    TEST_ASSERT_NOT_NULL(scene_entity_row(entity, &row));
    return row;
}

/* The skinned-renderer column entry of `entity`. */
static scene_skinned_renderer_t*
skin_of(entity_t entity) {
    return &columns(entity)->skinned_renderers[row_of(entity)];
}

#ifndef DEVICE_BUILD
/* The root of the loaded scene `index`, in record order. */
static entity_t
loaded_root(int index) {
    return scene_row_entity(loaded_at(index), SCENE_ROW_ROOT);
}
#endif

/* The entity at `row` of the scene under `root`. */
static entity_t
entity_at(entity_t root, int row) {
    return scene_row_entity(columns(root), (scene_row_t)row);
}

static void
assert_light(entity_t entity, vec3f_t color, float intensity) {
    const vec3f_t got = light_color(entity);
    TEST_ASSERT_EQUAL_FLOAT(color.x, got.x);
    TEST_ASSERT_EQUAL_FLOAT(color.y, got.y);
    TEST_ASSERT_EQUAL_FLOAT(color.z, got.z);
    TEST_ASSERT_EQUAL_FLOAT(intensity, light_intensity(entity));
}

/* Loads and activates its first camera at full size. */
static entity_t
show(const char* name) {
    entity_t scene = load(name);
    TEST_ASSERT_TRUE(camera_activate(camera_first(scene)));
    render_context_set_scale(render_context_main(), 100);
    return scene;
}

/* One frame as the shell composes it, into a picture first filled with a
 * value nothing draws. */
static void
frame(uint32_t dt_ms) {
    for (int i = 0; i < SIZE * SIZE; i++) {
        fx.pixels[i] = SENTINEL;
    }
    scene_compose(dt_ms, 0, &fx.target);
}

static void
test_a_turned_non_square_scene_places_the_coloured_instance(void) {
    fixture();
    show("test_pair");
    fx.target.height = PICTURE_HEIGHT;
    for (int quarter = 1; quarter <= 3; quarter += 2) {
        scene_render(0, quarter, fx.target.width, fx.target.height);
        scene_compose(0, quarter, &fx.target);
        const int offset = quarter == 1 ? GREEN_PIXEL_OFFSET : -GREEN_PIXEL_OFFSET;
        TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), fx.pixels[(((PICTURE_HEIGHT / 2) + offset) * SIZE) + CENTER]);
        TEST_ASSERT_EQUAL_HEX16(RGB565BE(CLEAR_RGB),
                                fx.pixels[((PICTURE_HEIGHT / 2) * SIZE) + CENTER + GREEN_PIXEL_OFFSET]);
    }
}

static void
test_a_scaled_context_preserves_the_non_square_views_destination(void) {
    fixture();
    entity_t scene = show("test_pair");
    fx.target.height = PICTURE_HEIGHT;
    scene_render(0, 0, fx.target.width, fx.target.height);
    const transformf_t camera_pose = transform_world(camera_first(scene));
    const render_view_t view =
        lens_view(camera_lens(camera_first(scene)), &camera_pose, (viewport_t){SIZE, SIZE / 2, 0});
    render_context_t* c = render_context_main();
    for (int scale = 100; scale >= 50; scale -= 50) {
        render_context_set_scale(c, scale);
        TEST_ASSERT_TRUE(render_context_draw(c, scene_drawn_instances(), 2, &view, RGB565BE(CLEAR_RGB)));
        TEST_ASSERT_EQUAL_INT(SIZE, c->raster.destination_width);
        TEST_ASSERT_EQUAL_INT(SIZE / 2, c->raster.destination_height);
        TEST_ASSERT_EQUAL_INT(SIZE * scale / 100, c->raster.width);
        TEST_ASSERT_EQUAL_INT(SIZE * scale / 200, c->raster.height);
        render_context_compose(c, fx.pixels, NULL, NULL);
        TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00),
                                fx.pixels[((PICTURE_HEIGHT / 2) * SIZE) + CENTER + GREEN_PIXEL_OFFSET]);
        TEST_ASSERT_EQUAL_HEX16(RGB565BE(CLEAR_RGB),
                                fx.pixels[(((PICTURE_HEIGHT / 2) + GREEN_PIXEL_OFFSET) * SIZE) + CENTER]);
    }
}

static uint16_t
pixel_at(float right_units, float down_units) {
    return fx.pixels[((CENTER + (int)(down_units * PIXELS_PER_UNIT)) * SIZE) + CENTER
                     + (int)(right_units * PIXELS_PER_UNIT)];
}

static uint16_t
pixel(float units_from_center) {
    return pixel_at(units_from_center, 0.0F);
}

static const uint16_t CLEAR = RGB565BE(CLEAR_RGB);

/* A lender as the app arena is one: a block handed out by bumping. */
#define LENT_BYTES (1024u * 1024u)

static void*
lend(size_t size, size_t align) {
    const size_t at = (fx.lent_used + align - 1) & ~(align - 1);
    if (at > LENT_BYTES || size > LENT_BYTES - at) {
        return NULL;
    }
    fx.lent_used = at + size;
    if (fx.lent_calls < LENT_TAKES_MAX) {
        fx.lent_takes[fx.lent_calls] = (__typeof__(fx.lent_takes[0])){fx.lent + at, size};
    }
    fx.lent_calls++;
    fx.lent_last = fx.lent + at;
    fx.lent_last_size = size;
    return fx.lent_last;
}

static size_t
resident_mesh_bytes(const r3d_lit_mesh_t* mesh) {
    size_t bytes = (size_t)mesh->vertex_count * sizeof *mesh->positions;
    bytes = mathi_size_ceil(bytes, _Alignof(__typeof__(*mesh->triangles)))
            + (size_t)mesh->triangle_count * sizeof *mesh->triangles;
    if (mesh->colors != NULL) {
        bytes = mathi_size_ceil(bytes, _Alignof(__typeof__(*mesh->colors)))
                + (size_t)mesh->vertex_count * sizeof *mesh->colors;
    }
    if (mesh->face_colors != NULL) {
        bytes = mathi_size_ceil(bytes, _Alignof(__typeof__(*mesh->face_colors)))
                + (size_t)mesh->triangle_count * sizeof *mesh->face_colors;
    }
    return bytes;
}

/* The scene told the asset store `copy` holds `size` bytes of `source`, so
 * a frame record names the copy by the pack entry it copies. */
static void
assert_told(const scene_t* scene, const void* copy, const void* source, size_t size) {
    for (int r = 0; r < scene->asset.renderer_count; r++) {
        const asset_copies_t* copies = scene->renderers[r].copies;
        for (int i = 0; copies != NULL && i < copies->count; i++) {
            const asset_copy_t* told = &copies->copies[i];
            if (told->copy == copy) {
                TEST_ASSERT_EQUAL_PTR(source, told->source);
                TEST_ASSERT_EQUAL_size_t(size, told->bytes);
                return;
            }
        }
    }
    TEST_FAIL_MESSAGE("a resident copy the scene did not tell");
}

/* The size of the lender's latest take that starts at `at`. */
static size_t
lent_size(const void* at) {
    for (size_t i = fx.lent_calls < LENT_TAKES_MAX ? fx.lent_calls : LENT_TAKES_MAX; i-- > 0;) {
        if (fx.lent_takes[i].at == at) {
            return fx.lent_takes[i].size;
        }
    }
    TEST_FAIL_MESSAGE("not a take of the lender");
    return 0;
}

/* Whether `size` bytes at `at` lie in a renderer's resident take: one the
 * lender sized, else a copy the scene told the asset store. */
static bool
in_a_take(const scene_t* scene, uintptr_t at, size_t size) {
    for (int i = 0; i < scene->asset.renderer_count; i++) {
        const scene_renderer_t* r = &scene->renderers[i];
        const uintptr_t begin = (uintptr_t)r->resident;
        if (fx.lent != NULL && begin != 0 && at >= begin && at + size <= begin + lent_size(r->resident)) {
            return true;
        }
        for (int c = 0; fx.lent == NULL && r->copies != NULL && c < r->copies->count; c++) {
            const uintptr_t copy = (uintptr_t)r->copies->copies[c].copy;
            if (at >= copy && at + size <= copy + r->copies->copies[c].bytes) {
                return true;
            }
        }
    }
    return false;
}

/* The columns of `root`'s scene, resolved as its first frame does, which
 * takes its ACTIVE renderers' resident copies. */
static scene_t*
resolved(entity_t root) {
    scene_t* scene = columns(root);
    scene_resolve(scene);
    return scene;
}

/* Every static renderer draws pack-equal copies from the scene's takes, which
 * a lender sees sum to `bytes`. */
static void
assert_resident_mesh_arrays(const scene_t* scene, size_t bytes) {
    size_t taken = 0;
    for (int i = 0; i < scene->asset.renderer_count; i++) {
        const void* take = scene->renderers[i].resident;
        taken += take != NULL && fx.lent != NULL ? lent_size(take) : 0U;
    }
    if (fx.lent != NULL) {
        TEST_ASSERT_EQUAL_size_t(bytes, taken);
    }
    for (int i = 0; i < scene->asset.renderer_count; i++) {
        const r3d_lit_mesh_t* mesh = &scene->renderers[i].mesh;
        r3d_lit_mesh_t source;
        TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open(&fx.pack, scene->asset.renderers[i].mesh, &source, NULL));
        if (scene->asset.renderers[i].colour_set != SCENE_ASSET_COLOUR_SET_OWN) {
            TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open_colours(&fx.pack, scene->asset.renderers[i].mesh,
                                                                      scene->asset.renderers[i].colour_set, &source));
        }

        const struct {
            const void* source;
            const void* copy;
            size_t size, alignment;
        } arrays[] = {
            {source.positions, mesh->positions, (size_t)mesh->vertex_count * sizeof *mesh->positions,
             _Alignof(int16_t[3])},
            {source.triangles, mesh->triangles, (size_t)mesh->triangle_count * sizeof *mesh->triangles,
             _Alignof(uint16_t[3])},
            {source.colors, mesh->colors, (size_t)mesh->vertex_count * sizeof *mesh->colors, _Alignof(uint8_t[3])},
            {source.face_colors, mesh->face_colors, (size_t)mesh->triangle_count * sizeof *mesh->face_colors,
             _Alignof(uint16_t)},
        };

        for (size_t j = 0; j < sizeof arrays / sizeof arrays[0]; j++) {
            if (arrays[j].source == NULL) {
                TEST_ASSERT_NULL(arrays[j].copy);
                continue;
            }
            const uintptr_t at = (uintptr_t)arrays[j].copy;
            TEST_ASSERT_TRUE(in_a_take(scene, at, arrays[j].size));
            TEST_ASSERT_EQUAL_size_t(0, at % arrays[j].alignment);
            TEST_ASSERT_EQUAL_MEMORY(arrays[j].source, arrays[j].copy, arrays[j].size);
            assert_told(scene, arrays[j].copy, arrays[j].source, arrays[j].size);
        }
    }
}

static void
test_static_mesh_arrays_are_resident_and_equal_the_pack(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const scene_t* scene = resolved(load("test_pair"));
    const r3d_lit_mesh_t* mesh = &scene->renderers[0].mesh;
    assert_resident_mesh_arrays(scene, scene->asset.renderer_count * resident_mesh_bytes(mesh));
    TEST_ASSERT_NOT_EQUAL(scene->renderers[0].mesh.positions, scene->renderers[1].mesh.positions);
}

static void
test_only_static_mesh_arrays_are_made_resident(void) {
    fixture();
    const entity_t root = load("test_mixed");
    const scene_t* scene = resolved(root);
    const r3d_lit_mesh_t* mesh = &scene->renderers[0].mesh;
    const size_t bytes = resident_mesh_bytes(mesh);
    assert_resident_mesh_arrays(scene, bytes);
    scene_animation_step(columns(root), 0); /* a skin takes its buffers at its first step */
    const scene_skinned_renderer_t* skin = &scene->skinned_renderers[0];
    const r3d_lit_mesh_t* posed_mesh = &scene->renderers[scene->asset.renderer_count].mesh;
    r3d_lit_mesh_t source;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open(&fx.pack, "red", &source, NULL));
    TEST_ASSERT_EQUAL_PTR(source.positions, skin->bind.positions);
    TEST_ASSERT_EQUAL_PTR(source.triangles, skin->bind.triangles);
    TEST_ASSERT_EQUAL_PTR(source.colors, skin->bind.colors);
    TEST_ASSERT_EQUAL_PTR(source.face_colors, skin->bind.face_colors);
    TEST_ASSERT_EQUAL_PTR(skin->output.positions, posed_mesh->positions);
    TEST_ASSERT_EQUAL_PTR(skin->bind.triangles, posed_mesh->triangles);
    TEST_ASSERT_EQUAL_PTR(skin->output.mesh.colors, posed_mesh->colors);
    TEST_ASSERT_EQUAL_PTR(skin->bind.face_colors, posed_mesh->face_colors);
    const void* arrays[] = {posed_mesh->positions, posed_mesh->triangles, posed_mesh->colors, posed_mesh->face_colors};
    TEST_ASSERT_NULL(scene->renderers[scene->asset.renderer_count].resident);
    for (size_t i = 0; i < sizeof arrays / sizeof arrays[0]; i++) {
        if (arrays[i] != NULL) {
            TEST_ASSERT_FALSE(in_a_take(scene, (uintptr_t)arrays[i], 1));
        }
    }
    scene_release(root);
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    entity_t skin_scene = load("test_skin");
    TEST_ASSERT_NULL(resolved(skin_scene)->renderers[0].resident);

    enum { SCENE_AND_ANIMATOR_TAKES = 2 };

    TEST_ASSERT_EQUAL_size_t(SCENE_AND_ANIMATOR_TAKES, fx.lent_calls);
    scene_release(skin_scene);
    const scene_t* aliases = resolved(load("test_aliases"));
    for (int i = 0; i < aliases->renderer_count; i++) {
        TEST_ASSERT_NULL(aliases->renderers[i].resident);
    }
}

/* Across, in units from the centre: the pair's red at 0 and green at 4; nothing else drawn. */
static void
assert_the_pair_alone(void) {
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(4.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(-2.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(2.0F));
}

/* Whether every static array renderer `index` draws is the pack's own. */
static bool
reads_the_pack(const scene_t* scene, int index) {
    const r3d_lit_mesh_t* mesh = &scene->renderers[index].mesh;
    r3d_lit_mesh_t source;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open(&fx.pack, scene->asset.renderers[index].mesh, &source, NULL));
    return mesh->positions == source.positions && mesh->triangles == source.triangles && mesh->colors == source.colors
           && mesh->face_colors == source.face_colors && scene->renderers[index].resident == NULL;
}

/* Loading takes no copies; the first resolve copies only the renderers
 * shown, a renderer's first enable takes its own, and a later disable and
 * enable takes nothing more. */
static void
test_only_shown_renderers_take_resident_copies(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const entity_t root = load("test_pair");
    scene_t* scene = columns(root);
    TEST_ASSERT_TRUE(reads_the_pack(scene, 0));
    TEST_ASSERT_TRUE(reads_the_pack(scene, 1));
    const entity_t green = entity_find(root, name_hash("green"));
    entity_set_enabled(green, false);
    scene_resolve(scene);
    const size_t red_bytes = resident_mesh_bytes(&scene->renderers[0].mesh);
    TEST_ASSERT_NOT_NULL(scene->renderers[0].resident);
    TEST_ASSERT_EQUAL_size_t(red_bytes, lent_size(scene->renderers[0].resident));
    TEST_ASSERT_TRUE(reads_the_pack(scene, 1));

    entity_set_enabled(green, true);
    scene_resolve(scene);
    assert_resident_mesh_arrays(scene, red_bytes + resident_mesh_bytes(&scene->renderers[1].mesh));
    const size_t both = fx.lent_used;
    entity_set_enabled(green, false);
    scene_resolve(scene);
    entity_set_enabled(green, true);
    scene_resolve(scene);
    TEST_ASSERT_EQUAL_size_t(both, fx.lent_used);
    TEST_ASSERT_TRUE(camera_activate(camera_first(root)));
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    assert_the_pair_alone();
}

/* A mesh an app sets before the renderer is first shown is drawn where it
 * is: the renderer takes no copies, nor is it pointed at another's. */
static void
test_a_mesh_set_before_the_first_show_takes_no_copies(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const entity_t root = load("test_pair");
    r3d_lit_mesh_t given;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open(&fx.pack, "red", &given, NULL));
    TEST_ASSERT_TRUE(renderer_set_mesh(entity_find(root, name_hash("green")), &given));
    const scene_t* scene = resolved(root);
    TEST_ASSERT_NOT_NULL(scene->renderers[0].resident);
    TEST_ASSERT_NULL(scene->renderers[1].resident);
    TEST_ASSERT_EQUAL_PTR(given.positions, scene->renderers[1].mesh.positions);
    TEST_ASSERT_EQUAL_PTR(given.colors, scene->renderers[1].mesh.colors);
    TEST_ASSERT_NOT_EQUAL(given.positions, scene->renderers[0].mesh.positions);
}

/* A shown renderer whose copies do not fit is not drawn and is reported
 * through scene_failure(); the rest draw, and it takes them again when it is
 * next enabled. */
static void
test_a_refused_resident_take_hides_only_its_renderer_until_enabled_again(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const entity_t root = show("test_pair");
    const entity_t green = entity_find(root, name_hash("green"));
    entity_set_enabled(green, false);
    scene_resolve(columns(root));
    const size_t used = fx.lent_used;
    fx.lent_used = LENT_BYTES;
    entity_set_enabled(green, true);
    scene_resolve(columns(root));
    TEST_ASSERT_NULL(columns(root)->renderers[1].resident);
    TEST_ASSERT_NULL(columns(root)->renderers[1].copies);
    fx.lent_used = used;
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(4.0F));
    scene_failure_t why;
    TEST_ASSERT_TRUE(scene_failure(root, &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);
    TEST_ASSERT_EQUAL_STRING("green", why.what);
    TEST_ASSERT_TRUE(reads_the_pack(columns(root), 1));

    entity_set_enabled(green, false);
    TEST_ASSERT_FALSE(scene_failure(root, &why));
    entity_set_enabled(green, true); /* no resolve between: the retry still comes */
    frame(16);
    assert_the_pair_alone();
    TEST_ASSERT_FALSE(scene_failure(root, &why));
}

static void
test_a_scene_loads_by_name_and_unloading_gives_back_everything_it_took(void) {
    fixture();
    const size_t before = memory_free_bytes(MEMORY_APP);
    entity_t scene = load("test_pair");
    TEST_ASSERT_NOT_NULL(resolved(scene)->renderers[1].resident); /* both renderers took copies */
    TEST_ASSERT_TRUE(memory_free_bytes(MEMORY_APP) < before);
    scene_release(scene);
    TEST_ASSERT_TRUE(memory_free_bytes(MEMORY_APP) == before);
}

/* The shell fails a suite that ends with a scene held (shell.c), by this id. */
static void
test_a_held_scene_is_named_until_it_is_released(void) {
    fixture();
    TEST_ASSERT_NULL(scene_held_id());
    entity_t scene = load("test_pair");
    TEST_ASSERT_EQUAL_STRING("test_pair", scene_held_id());
    scene_release(scene);
    TEST_ASSERT_NULL(scene_held_id());
}

static bool
lent_from(const void* p) {
    return (const uint8_t*)p >= fx.lent && (const uint8_t*)p < fx.lent + LENT_BYTES;
}

/* With a take installed, the scene comes from it and only the frame's scratch
 * from the heap. Unloading gives the lender nothing back, and unloading the
 * last scene frees the scratch. */
static void
test_a_lent_scene_takes_from_its_lender_and_unloading_returns_it_to_the_lender(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const size_t before = memory_free_bytes(MEMORY_APP);
    entity_t scene = show("test_pair");
    TEST_ASSERT_EQUAL_size_t(before, memory_free_bytes(MEMORY_APP));
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_TRUE(lent_from(columns(scene)));
    TEST_ASSERT_TRUE(lent_from(columns(scene)->renderers[0].resident));
    TEST_ASSERT_FALSE(lent_from(render_context_main()->scratch));
    const size_t taken = fx.lent_used;
    scene_release(scene);
    TEST_ASSERT_NULL(render_context_main()->scratch);
    TEST_ASSERT_EQUAL_size_t(taken, fx.lent_used);
    TEST_ASSERT_EQUAL_size_t(before, memory_free_bytes(MEMORY_APP));
}

/* A free block too small for anything a draw needs. */
#define HEAP_SCRAP_BYTES 256U

static void* take_app_heap(size_t least);
static void give_app_heap(void* chain);

/* A refused take leaves the scene unloaded, and a full heap its camera drawing
 * nothing until there is room. */
static void
test_a_refused_take_loads_nothing_and_a_refused_scratch_draws_nothing(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    fx.lent_used = LENT_BYTES;
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_pair"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);

    fx.lent_used = 0;
    entity_t scene = show("test_pair");
    void* taken = take_app_heap(HEAP_SCRAP_BYTES);
    frame(16);
    give_app_heap(taken);
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
    TEST_ASSERT_NULL(render_context_main()->scratch);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    scene_release(scene);
}

/* Leaves the app heap one free block that a request of `bytes` just fits, next
 * to the last block taken; the blocks taken, for give_app_heap(). */
static void*
leave_one_block(size_t bytes) {
    void* room = memory_alloc(bytes, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(room);
    void* taken = take_app_heap(HEAP_SCRAP_BYTES);
    memory_free(room);
    return taken;
}

/* On the board's arena, a draw that outgrew its scratch gets the old block's
 * room: with too little beside it for the larger one, the larger draw still
 * draws. */
static void
test_a_larger_draw_takes_the_room_of_the_scratch_it_outgrew(void) {
    fixture();
    (void)scene_set_take(app_arena_take);
    fx.arena_mark = app_arena_mark();
    fx.on_arena = true;
    render_context_t* context = render_context_main();
    (void)show("test_pair");
    render_context_set_scale(context, 100);
    frame(16);
    const size_t larger = context->scratch_bytes;
    render_context_drop_scratch(context);
    render_context_set_scale(context, 50);
    frame(16);
    const size_t smaller = context->scratch_bytes;
    TEST_ASSERT_LESS_THAN_size_t(larger, smaller);

    void* taken = leave_one_block(larger - (smaller / 2));
    const size_t largest = memory_largest_block(MEMORY_APP);
    render_context_set_scale(context, 100);
    frame(16);
    give_app_heap(taken);
    TEST_ASSERT_LESS_THAN_size_t(larger, largest);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
}

/* The scratch holds a debug view's pixels from when one shows, not before. */
static void
test_a_debug_views_pixels_are_taken_when_it_shows(void) {
    fixture();
    render_context_t* context = render_context_main();
    entity_t scene = show("test_pair");
    render_context_set_scale(context, 50);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_size_t(raster_scratch_bytes(&context->raster) + RENDER_COMPOSE_AGAIN_ROW_BYTES,
                             context->scratch_bytes);
    const size_t shaded = context->scratch_bytes;

    render_context_set_debug_view(context, render_context_debug_view_named("overdraw"));
    frame(16);
    TEST_ASSERT_NOT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
    TEST_ASSERT_GREATER_THAN_size_t(shaded, context->scratch_bytes);
    render_context_set_debug_view(context, render_context_debug_view_named("cull"));
    frame(16);
    TEST_ASSERT_NOT_NULL(render_context_debug_view_state(context));
    TEST_ASSERT_NOT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
    render_context_set_debug_view(context, RENDER_DEBUG_VIEW_SHADED);
    scene_release(scene);
}

static void
test_a_camera_clears_to_the_colour_its_scene_gives(void) {
    fixture();
    entity_t scene = load("test_sky");
    TEST_ASSERT_TRUE(camera_activate(camera_first(scene)));
    render_context_set_scale(render_context_main(), 100);
    frame(0);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x996633), pixel(-8.0F));
}

/* Dynamic resolution is opt-in: a camera draws at its own scale until a
 * caller asks, again once it asks no more, and again after the app leaves. */
static void
test_a_camera_keeps_its_fixed_scale_unless_dynamic_resolution_is_asked_for(void) {
    fixture();
    entity_t scene = show("test_sky");
    render_context_set_scale(render_context_main(), 50);
    frame(0);
    TEST_ASSERT_EQUAL_INT(-1, render_context_main()->frame.step);
    TEST_ASSERT_EQUAL_INT(SIZE / 2, render_context_main()->frame.width);

    const resolution_step_t quarter = {SIZE / 4, SIZE / 4};
    const resolution_config_t one = resolution_config(&quarter, 1, 1, INT32_MAX);
    render_context_set_dynamic_resolution(render_context_main(), &one, NULL, 0);
    frame(0);
    TEST_ASSERT_EQUAL_INT(0, render_context_main()->frame.step);
    TEST_ASSERT_EQUAL_INT(SIZE / 4, render_context_main()->frame.width);

    render_context_set_dynamic_resolution(render_context_main(), NULL, NULL, 0);
    frame(0);
    TEST_ASSERT_EQUAL_INT(-1, render_context_main()->frame.step);
    TEST_ASSERT_EQUAL_INT(SIZE / 2, render_context_main()->frame.width);

    render_context_set_dynamic_resolution(render_context_main(), &one, NULL, 0);
    (void)scene;
    scene_unload_all();
    scene = show("test_sky");
    frame(0);
    TEST_ASSERT_EQUAL_INT(-1, render_context_main()->frame.step);
    TEST_ASSERT_EQUAL_INT(SIZE, render_context_main()->frame.width);
}

static void
test_a_load_that_fails_says_what_it_was_about(void) {
    fixture();
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_nothing_of_the_kind"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_UNKNOWN, why.status);
    TEST_ASSERT_EQUAL_STRING("test_nothing_of_the_kind", why.what);

    const size_t before = memory_free_bytes(MEMORY_APP);
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_broken"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_NOT_FOUND, why.asset);
    TEST_ASSERT_EQUAL_STRING("gone", why.what);
    TEST_ASSERT_TRUE(memory_free_bytes(MEMORY_APP) == before);

    TEST_ASSERT_TRUE(fails(scene_load_from(NULL, "test_pair"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_NO_PACK, why.asset);
    TEST_ASSERT_EQUAL_STRING("test_pair", why.what);
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_nothing_of_the_kind"), NULL)); /* no one to tell */
}

/* A caller's id too long for a pack name fails as unknown, and the failure
 * holds as much of it as a pack name does. */
static void
test_an_id_too_long_for_a_pack_name_is_cut_where_the_failure_names_it(void) {
    fixture();
    const char* const longest = "test_abcdefghijklmnopqrstuvwxyz";   /* 31 bytes */
    const char* const too_long = "test_abcdefghijklmnopqrstuvwxyz0"; /* 32 bytes */
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, longest), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_UNKNOWN, why.status);
    TEST_ASSERT_EQUAL_STRING(longest, why.what);
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, too_long), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_UNKNOWN, why.status);
    TEST_ASSERT_EQUAL_STRING(longest, why.what);
}

/* Each failure names the entry it was about, and the load takes nothing. */
static void
expect_failure(const char* id, asset_status_t asset, const char* what) {
    const size_t before = memory_free_bytes(MEMORY_APP);
    scene_failure_t why;
    TEST_ASSERT_TRUE_MESSAGE(fails(scene_load_from(&fx.pack, id), &why), id);
    TEST_ASSERT_EQUAL_INT_MESSAGE(SCENE_ERR_ASSET, why.status, id);
    TEST_ASSERT_EQUAL_INT_MESSAGE(asset, why.asset, id);
    TEST_ASSERT_EQUAL_STRING_MESSAGE(what, why.what, id);
    TEST_ASSERT_TRUE_MESSAGE(memory_free_bytes(MEMORY_APP) == before, id);
}

static void
test_a_malformed_entry_a_missing_clip_or_track_and_a_mesh_id_fail_naming_the_entry(void) {
    fixture();
    expect_failure(BAD_SCENE, ASSET_ERR_FORMAT, BAD_SCENE);
    expect_failure("test_lost", ASSET_ERR_NOT_FOUND, "nowhere");
    expect_failure("test_skewed", ASSET_ERR_FORMAT, ANIM_TARGET_SELF ":TRNS.position");
    expect_failure("red", ASSET_ERR_TYPE, "red"); /* a mesh, not a scene */
    TEST_ASSERT_EQUAL_INT(0, loaded_count());
}

static void
test_a_scene_gives_each_entity_s_mesh_id_and_each_camera_s_lens(void) {
    fixture();
    entity_t pair = load("test_pair");
    TEST_ASSERT_EQUAL_STRING("green", renderer_mesh_id(entity_find(pair, name_hash("green"))));
    TEST_ASSERT_NULL(renderer_mesh_id(entity_find(pair, name_hash("camera"))));
    const r3d_lit_mesh_t* green = renderer_mesh(entity_find(pair, name_hash("green")));
    TEST_ASSERT_NOT_NULL(green);
    TEST_ASSERT_TRUE(green->vertex_count > 0);
    TEST_ASSERT_NULL(renderer_mesh(entity_find(pair, name_hash("camera"))));
    TEST_ASSERT_NOT_NULL(camera_lens(entity_find(pair, name_hash("camera"))));
    TEST_ASSERT_NULL(camera_lens(entity_find(pair, name_hash("red"))));

    entity_t scene = load("test_flight");
    const entity_t camera = entity_find(scene, name_hash("camera"));
    TEST_ASSERT_EQUAL_UINT32(1000, animator_clip_duration_ms(camera, 0));
    render_context_main()->split.top_offset[0] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    TEST_ASSERT_TRUE(animator_seek(camera, ANIMATOR_CURRENT, 500));
    TEST_ASSERT_EQUAL_INT(JOB_SHARE_MIN - JOB_SHARE_EVEN, render_context_main()->split.top_offset[0]);
    TEST_ASSERT_TRUE(camera_activate(camera_first(scene)));
    render_context_main()->split.top_offset[0] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    TEST_ASSERT_TRUE(animator_seek(camera, ANIMATOR_CURRENT, 500));
    TEST_ASSERT_EQUAL_INT(0, render_context_main()->split.top_offset[0]);
    const transformf_t flight = transform_local(camera);
    TEST_ASSERT_EQUAL_FLOAT(2.5F, flight.position.x);
    TEST_ASSERT_EQUAL_FLOAT(1.0F, quatf_rotate(flight.rotation, vec3f_unit_z()).z);
}

/* Where the pair's entry puts its parts, as the pack holds it. */
enum {
    PAIR_NAMES = SCENE_ASSET_HEADER_SIZE,
    PAIR_NAME_TEXT = PAIR_NAMES + SCENE_ASSET_NAME_AT_TEXT,
    PAIR_RENDERERS = PAIR_NAMES + 3 * (sizeof(scene_asset_name_t) + sizeof(scene_asset_transform_t)),
    PAIR_CAMERA = PAIR_RENDERERS + 2 * sizeof(scene_asset_renderer_t),
    PAIR_PARENTS = PAIR_CAMERA + sizeof(scene_asset_camera_t) + sizeof(scene_asset_settings_t),
    PAIR_LAST_ROW_END = PAIR_PARENTS + 3 * sizeof(uint16_t),
    PAIR_BYTES = PAIR_PARENTS + 4 * sizeof(uint16_t), /* three rows, padded to 4 bytes */
    PAIR_FAR_COUNT = SCENE_ASSET_AT_COUNTS + SCENE_ASSET_FARS * sizeof(uint16_t)
};

/* A renderer row's flags for a contact shadow. */
#define CONTACT_FLAGS(shape, percent)                                                                                  \
    (((uint32_t)(shape) << SCENE_RENDERER_CONTACT_SHAPE_SHIFT) | ((percent) << SCENE_RENDERER_CONTACT_PERCENT_SHIFT))

/* One edit that breaks the pair's entry: `width` bytes of `value` at `at`,
 * little-endian, or with `fill` every byte of a 32-byte field. */
typedef struct {
    const char* what;
    uint32_t at, width, value;
    bool fill;
    asset_status_t want;
} breakage_t;

static const breakage_t BREAKAGES[] = {
    {"another version", 0, 2, 1, false, ASSET_ERR_VERSION},
    {"names not 4-aligned", SCENE_ASSET_AT_OFFSETS, 4, PAIR_NAMES + 2, false, ASSET_ERR_BOUNDS},
    {"names inside the header", SCENE_ASSET_AT_OFFSETS, 4, 20, false, ASSET_ERR_BOUNDS},
    {"the camera past the end by part of a row", SCENE_ASSET_AT_OFFSETS + SCENE_ASSET_CAMERAS * sizeof(uint32_t), 4,
     PAIR_BYTES, false, ASSET_ERR_BOUNDS},
    {"a name with no NUL", PAIR_NAME_TEXT, 1, 'x', true, ASSET_ERR_FORMAT},
    {"bytes after a name's NUL", PAIR_NAME_TEXT + 20, 1, 'x', false, ASSET_ERR_FORMAT},
    {"an empty entity name", PAIR_NAME_TEXT, 1, 0, true, ASSET_ERR_FORMAT},
    {"a name hash not the name's", PAIR_NAMES + SCENE_ASSET_NAME_AT_HASH, 1, 0x5A, false, ASSET_ERR_FORMAT},
    {"a name changed under its hash", PAIR_NAME_TEXT, 1, 'r', false, ASSET_ERR_FORMAT},
    {"an empty mesh id", PAIR_RENDERERS + offsetof(scene_asset_renderer_t, mesh), 1, 0, true, ASSET_ERR_FORMAT},
    {"a renderer flag it does not know", PAIR_RENDERERS + offsetof(scene_asset_renderer_t, flags), 2,
     SCENE_RENDERER_BACKDROP << 1, false, ASSET_ERR_FORMAT},
    {"a backdrop with a contact shadow", PAIR_RENDERERS + offsetof(scene_asset_renderer_t, flags), 2,
     SCENE_RENDERER_BACKDROP | CONTACT_FLAGS(SCENE_CONTACT_SILHOUETTE, 100), false, ASSET_OK},
    {"a contact shadow past full", PAIR_RENDERERS + offsetof(scene_asset_renderer_t, flags), 2,
     CONTACT_FLAGS(SCENE_CONTACT_BLOB, 101), false, ASSET_ERR_FORMAT},
    {"feet of a mesh without a skin", PAIR_RENDERERS + offsetof(scene_asset_renderer_t, flags), 2,
     CONTACT_FLAGS(SCENE_CONTACT_FEET, 10), false, ASSET_ERR_FORMAT},
    {"a camera of no entity", PAIR_CAMERA, 2, 3, false, ASSET_ERR_FORMAT},
    {"a camera's padding in use", PAIR_CAMERA + 2, 2, 1, false, ASSET_ERR_FORMAT},
    {"a field of view of 0", PAIR_CAMERA + 4, 4, 0, false, ASSET_ERR_FORMAT},
    {"a near plane that is not a number", PAIR_CAMERA + 8, 4, 0x7FC00000U, false, ASSET_ERR_FORMAT},
    {"an infinite field of view", PAIR_CAMERA + 4, 4, 0x7F800000U, false, ASSET_ERR_FORMAT},
    {"a clear colour past 0xFFFFFF", PAIR_CAMERA + 12, 4, 0x1000000U, false, ASSET_ERR_FORMAT},
    {"far rows outside the entry", PAIR_FAR_COUNT, 2, 1, false, ASSET_ERR_BOUNDS},
    {"an entity its own parent", PAIR_PARENTS + 2, 2, 1, false, ASSET_ERR_FORMAT},
    {"a parent listed after its child", PAIR_PARENTS + 2, 2, 2, false, ASSET_ERR_FORMAT},
    {"a parent past the entities", PAIR_PARENTS + 4, 2, 3, false, ASSET_ERR_FORMAT},
    {"the padding after the parents in use", PAIR_LAST_ROW_END, 2, 1, false, ASSET_ERR_FORMAT},
};

static void
apply(uint8_t* entry, const breakage_t* b) {
    if (b->fill) {
        memset(entry + b->at, (int)b->value, ASSET_NAME_MAX);
        return;
    }
    for (uint32_t i = 0; i < b->width; i++) {
        entry[b->at + i] = (uint8_t)(b->value >> (8 * i));
    }
}

static asset_status_t
open_entry(const uint8_t* entry, uint32_t size) {
    scene_asset_t asset;
    return scene_asset_open((asset_view_t){entry, size}, &asset);
}

/* NAME_HASH_NONE marks no name, so a name that hashes to it is refused even
 * when the row stores that hash; the bake refuses it first. */
static void
test_a_name_hashing_to_none_is_refused(void) {
    fixture();
    static const char NONE_NAME[] = "akhnp9x";
    TEST_ASSERT_EQUAL_HEX32(NAME_HASH_NONE, name_hash(NONE_NAME));
    const scene_spec_t* pair = spec_named("test_pair");
    const uint32_t size = scene_entry_size(pair);
    void* raw = NULL;
    uint8_t* entry = test_alloc_aligned(size, 4, &raw);
    TEST_ASSERT_NOT_NULL(entry);
    memset(entry, 0, size);
    make_scene_entry(entry, pair);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, open_entry(entry, size));
    memset(entry + PAIR_NAMES, 0, sizeof(scene_asset_name_t));
    put_name(entry + PAIR_NAMES, NONE_NAME);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(entry, size));
    test_free_aligned(raw);
}

/* Finds compare the stored hashes: each entity is found by its name's hash,
 * and a hash no entity holds, NAME_HASH_NONE among them, finds none. */
static void
test_finds_compare_name_hashes(void) {
    fixture();
    entity_t pair = load("test_pair");
    int count = 0;
    for (entity_t e = entity_next(pair, ENTITY_NONE); !handle_is_none(e); e = entity_next(pair, e)) {
        TEST_ASSERT_ENTITY(e, entity_find(pair, name_hash(entity_name(e))));
        count++;
    }
    TEST_ASSERT_EQUAL_INT(spec_named("test_pair")->entity_count, count);
    TEST_ASSERT_ENTITY_NONE(entity_find(pair, name_hash("nobody")));
    TEST_ASSERT_ENTITY_NONE(entity_find(pair, NAME_HASH_NONE));
    TEST_ASSERT_EQUAL_PTR(camera_lens(camera_first(pair)), camera_lens(entity_find(pair, name_hash("camera"))));
    TEST_ASSERT_NULL(camera_lens(entity_find(pair, name_hash("nobody"))));
    TEST_ASSERT_FALSE(camera_activate(entity_find(pair, name_hash("red"))));
    TEST_ASSERT_TRUE(camera_activate(entity_find(pair, name_hash("camera"))));
    camera_deactivate();
}

/* Each edit alone is refused with its status; the entry as written opens,
 * and a load of it fails taking nothing. */
static void
test_scene_header_counts_are_independent_of_components(void) {
    fixture();

    enum { ENTITIES = 2, ROWS = ENTITIES + 1 };

    const uint32_t names = SCENE_ASSET_HEADER_SIZE;
    const uint32_t transforms = names + ROWS * sizeof(scene_asset_name_t);
    const uint32_t settings = transforms + ROWS * sizeof(scene_asset_transform_t);
    const uint32_t parents = settings + 2 * sizeof(scene_asset_settings_t);
    const uint32_t size = parents + parents_size(ROWS);
    uint8_t* entry = fx.bytes;
    memset(entry, 0, size);
    test_pack_put16(entry, SCENE_ASSET_VERSION);
    for (int part = 0; part < SCENE_ASSET_PART_COUNT; part++) {
        test_pack_put32(entry + SCENE_ASSET_AT_OFFSETS + part * sizeof(uint32_t), settings);
    }
    test_pack_put32(entry + SCENE_ASSET_AT_OFFSETS + SCENE_ASSET_NAMES * sizeof(uint32_t), names);
    test_pack_put32(entry + SCENE_ASSET_AT_OFFSETS + SCENE_ASSET_TRANSFORMS * sizeof(uint32_t), transforms);
    test_pack_put32(entry + SCENE_ASSET_AT_OFFSETS + SCENE_ASSET_PARENTS * sizeof(uint32_t), parents);
    test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + SCENE_ASSET_PARENTS * sizeof(uint16_t), ENTITIES);
    memset(entry + parents, 0xFF, sizeof(uint16_t) * ROWS); /* every row a root */
    test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + SCENE_ASSET_NAMES * sizeof(uint16_t), ENTITIES);
    test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + SCENE_ASSET_TRANSFORMS * sizeof(uint16_t), ENTITIES);
    test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + SCENE_ASSET_SETTINGS * sizeof(uint16_t), 1);
    for (int i = 0; i < ROWS; i++) {
        char name[ASSET_NAME_MAX];
        (void)snprintf(name, sizeof name, "entity_%d", i);
        put_name(entry + names + i * sizeof(scene_asset_name_t), name);
    }
    TEST_ASSERT_EQUAL_INT(ASSET_OK, open_entry(entry, size));

    const struct {
        int part, count;
    } changes[] = {{SCENE_ASSET_TRANSFORMS, ENTITIES - 1},
                   {SCENE_ASSET_TRANSFORMS, ENTITIES + 1},
                   {SCENE_ASSET_PARENTS, ENTITIES - 1},
                   {SCENE_ASSET_PARENTS, ENTITIES + 1},
                   {SCENE_ASSET_SETTINGS, 0},
                   {SCENE_ASSET_SETTINGS, 2}};

    const int entity_parts[] = {SCENE_ASSET_NAMES, SCENE_ASSET_TRANSFORMS, SCENE_ASSET_PARENTS};
    for (size_t i = 0; i < sizeof entity_parts / sizeof entity_parts[0]; i++) {
        test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + entity_parts[i] * sizeof(uint16_t), SCENE_ROW_NONE);
    }
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_ERR_FORMAT, open_entry(entry, size), "as many entities as the none mark");
    for (size_t i = 0; i < sizeof entity_parts / sizeof entity_parts[0]; i++) {
        test_pack_put16(entry + SCENE_ASSET_AT_COUNTS + entity_parts[i] * sizeof(uint16_t), ENTITIES);
    }
    for (size_t i = 0; i < sizeof changes / sizeof changes[0]; i++) {
        const uint32_t at = SCENE_ASSET_AT_COUNTS + changes[i].part * sizeof(uint16_t);
        test_pack_put16(entry + at, changes[i].count);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(entry, size));
        test_pack_put16(entry + at, changes[i].part == SCENE_ASSET_SETTINGS ? 1 : ENTITIES);
    }
}

static void
test_a_child_is_drawn_where_its_parent_places_it(void) {
    fixture();
    entity_t scene = show("test_family");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(2.0F));
    transformf_t home = transformf_identity();
    transform_set_local(entity_find(scene, name_hash("red")), home);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(4.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(-2.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(2.0F));
}

/* The parent's world is kept, so a child moved alone composes with it. */
static void
test_a_child_moved_alone_stays_in_its_parents_frame(void) {
    fixture();
    entity_t scene = show("test_family");
    frame(16);
    transformf_t near = transformf_identity();
    transformf_set_position(&near, (vec3f_t){2, 0, 0});
    transform_set_local(entity_find(scene, name_hash("green")), near);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(2.0F));
}

/* One renderer leaving as another joins keeps the drawn count, but the
 * frame cannot know where the one that left was drawn: every row. */
static void
test_a_renderer_swapped_for_another_redraws_every_row(void) {
    fixture();
    entity_t scene = show("test_pair");
    const entity_t red = entity_find(scene, name_hash("red"));
    const entity_t green = entity_find(scene, name_hash("green"));
    entity_set_enabled(green, false);
    frame(16);
    frame(16);
    TEST_ASSERT_TRUE(render_context_frame(render_context_main()).unchanged);
    entity_set_enabled(red, false);
    entity_set_enabled(green, true);
    frame(16);
    const render_context_frame_t swapped = render_context_frame(render_context_main());
    TEST_ASSERT_FALSE(swapped.unchanged);
    TEST_ASSERT_EQUAL_INT(SIZE, swapped.rows_end - swapped.rows_first);
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(0.0F));
}

static void
test_a_disabled_parent_hides_its_children_and_keeps_their_own_flags(void) {
    fixture();
    entity_t scene = show("test_family");
    const entity_t red = entity_find(scene, name_hash("red"));
    const entity_t green = entity_find(scene, name_hash("green"));
    entity_set_enabled(red, false);
    TEST_ASSERT_TRUE(entity_enabled(green));
    TEST_ASSERT_FALSE(entity_active(green));
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(2.0F));
    entity_set_enabled(green, false);
    entity_set_enabled(red, true);
    TEST_ASSERT_TRUE(entity_active(red));
    TEST_ASSERT_FALSE(entity_active(green));
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(2.0F));
    entity_set_enabled(green, true);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(2.0F));
}

static void
test_an_entity_knows_its_parent_its_ancestors_and_its_world(void) {
    fixture();
    entity_t scene = load("test_family");
    const entity_t camera = entity_find(scene, name_hash("camera"));
    const entity_t red = entity_find(scene, name_hash("red"));
    const entity_t green = entity_find(scene, name_hash("green"));
    TEST_ASSERT_ENTITY(scene, entity_parent(red)); /* a top-level entity's parent is the scene's root */
    TEST_ASSERT_ENTITY_NONE(entity_parent(scene));
    TEST_ASSERT_ENTITY(red, entity_parent(green));
    TEST_ASSERT_TRUE(entity_is_within(green, red));
    TEST_ASSERT_TRUE(entity_is_within(red, red));
    TEST_ASSERT_FALSE(entity_is_within(red, green));
    TEST_ASSERT_FALSE(entity_is_within(green, camera));
    TEST_ASSERT_FALSE(entity_is_within(green, ENTITY_NONE));
    TEST_ASSERT_EQUAL_FLOAT(2.0F, transform_world(green).position.x);
    TEST_ASSERT_EQUAL_FLOAT(4.0F, transform_local(green).position.x);
}

/* The tree's hand: 1 right of an arm turned a quarter about z and 2 up,
 * under a root scaled 2 and 1 right, so at (1, 6, 0); multiplied the other
 * way round it would be at (1, 3, 0). */
static void
assert_at(vec3f_t want, mat4f_t m) {
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, want.x, m.m[0][3]);
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, want.y, m.m[1][3]);
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, want.z, m.m[2][3]);
}

static __attribute__((noinline)) mat4f_t
model_of(entity_t root, const char* name) {
    const scene_t* scene = columns(root);
    return scene->renderers[scene_renderer_index(scene, row_of(entity_find(root, name_hash(name))))].model;
}

/* Two placements agree in their top three rows: with positive scales, the
 * same position, rotation and scale. Its own frame, so the two matrices stay
 * off the stack of the test that calls it. */
static __attribute__((noinline)) void
assert_same_placement(mat4f_t want, mat4f_t got, float tolerance) {
    for (int r = 0; r < 3; r++) {
        for (int c = 0; c < 4; c++) {
            TEST_ASSERT_FLOAT_WITHIN(tolerance, want.m[r][c], got.m[r][c]);
        }
    }
}

static void
test_a_world_is_the_parents_world_times_the_entitys_own(void) {
    fixture();
    entity_t scene = load("test_tree");
    scene_resolve(columns(scene));
    assert_at((vec3f_t){1, 6, 0}, model_of(scene, "hand"));
    assert_at((vec3f_t){1, 6, 0}, transform_world_matrix(entity_find(scene, name_hash("hand"))));
    const transformf_t hand = transform_world(entity_find(scene, name_hash("hand"))); /* the root scales evenly */
    assert_same_placement(model_of(scene, "hand"), transformf_compute_matrix(&hand), 1e-5F);
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, -2.0F, model_of(scene, "hand").m[0][1]); /* turned, and scaled by 2 */
    assert_at((vec3f_t){0, 1, 5}, model_of(scene, "cup"));
}

static __attribute__((noinline)) void
assert_same_transform(const transformf_t* want, const transformf_t* got, float tolerance) {
    assert_same_placement(transformf_compute_matrix(want), transformf_compute_matrix(got), tolerance);
}

/* Under an evenly scaled root and a turned arm, a world set on the hand
 * reads back as set, and is where the hand draws; the stored local is
 * relative to the arm. A leaf may scale unevenly. */
static void
test_a_world_set_under_turned_parents_reads_back_exactly(void) {
    fixture();
    entity_t scene = load("test_tree");
    const entity_t hand = entity_find(scene, name_hash("hand"));
    transformf_t want = transformf_identity();
    transformf_set_position(&want, (vec3f_t){4, 5, 6});
    transformf_set_rotation(&want, quatf_from_axis_angle(vec3f_unit_y(), 0.7F));
    transformf_set_scale(&want, (vec3f_t){1, 2, 3});
    transform_set_world(hand, want);
    const transformf_t got = transform_world(hand);
    assert_same_transform(&want, &got, 1e-5F);
    TEST_ASSERT_FLOAT_WITHIN(1e-5F, 0.5F, transform_local(hand).scale.x); /* under the root's 2 */
    scene_resolve(columns(scene));
    assert_same_placement(transformf_compute_matrix(&got), model_of(scene, "hand"), 1e-4F);
}

/* An entity with children keeps an even scale, so no world below it
 * shears: an entry with an uneven parent does not load, and names it. A
 * leaf may scale unevenly. */
static void
test_an_uneven_scale_on_an_entity_with_children_is_refused(void) {
    fixture();
    entity_t scene = load("test_tree");
    const entity_t hand = entity_find(scene, name_hash("hand"));
    transformf_t uneven = transform_local(hand);
    transformf_set_scale(&uneven, (vec3f_t){2, 1, 1});
    transform_set_local(hand, uneven);
    TEST_ASSERT_EQUAL_FLOAT(2.0F, transform_local(hand).scale.x);
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_uneven"), &why));
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
    TEST_ASSERT_EQUAL_STRING("stretched", why.what);
}

/* Moving the root carries its grandchild through the arm; the other root's
 * child stays where it was. Moves made while disabled land on enabling. */
static void
test_a_moved_grandparent_carries_its_grandchild(void) {
    fixture();
    entity_t scene = load("test_tree");
    scene_resolve(columns(scene));
    const entity_t root = entity_find(scene, name_hash("root"));
    entity_set_enabled(root, false);
    transformf_t moved = transform_local(root);
    transformf_set_position(&moved, vec3f_zero());
    transform_set_local(root, moved);
    transformf_set_position(&moved, (vec3f_t){3, 0, 0});
    transform_set_local(root, moved);
    entity_set_enabled(root, true);
    scene_resolve(columns(scene));
    assert_at((vec3f_t){3, 6, 0}, model_of(scene, "hand"));
    assert_at((vec3f_t){0, 1, 5}, model_of(scene, "cup"));
}

static void
test_enabling_carries_down_every_level_and_stops_at_a_disabled_middle(void) {
    fixture();
    entity_t scene = load("test_tree");
    const entity_t root = entity_find(scene, name_hash("root"));
    const entity_t arm = entity_find(scene, name_hash("arm"));
    const entity_t hand = entity_find(scene, name_hash("hand"));
    const entity_t cup = entity_find(scene, name_hash("cup"));
    entity_set_enabled(root, false);
    TEST_ASSERT_FALSE(entity_active(hand));
    TEST_ASSERT_TRUE(entity_active(cup));
    entity_set_enabled(arm, false);
    entity_set_enabled(root, true);
    TEST_ASSERT_TRUE(entity_active(root));
    TEST_ASSERT_FALSE(entity_active(hand));
    entity_set_enabled(arm, true);
    TEST_ASSERT_TRUE(entity_active(hand));
    TEST_ASSERT_TRUE(entity_is_within(hand, root));
    TEST_ASSERT_FALSE(entity_is_within(cup, root));
}

/* Instance `instance` of the last draw, as `scene`'s renderer index. */
static int
drawn_renderer(const scene_t* scene, int instance) {
    const r3d_instance_t* drawn = &scene_drawn_instances()[instance];
    const scene_renderer_t* r =
        (const scene_renderer_t*)(const void*)((const uint8_t*)drawn->mesh - offsetof(scene_renderer_t, mesh));
    return (int)(r - scene->renderers);
}

/* Renderers of test_family. */
#define FAMILY_RENDERERS_MAX 4

static __attribute__((noinline)) void
copy_poses(entity_t root, entity_t fresh_root, int count) {
    for (int e = 0; e < count; e++) {
        const entity_t from = entity_at(root, e), to = entity_at(fresh_root, e);
        transform_set_local(to, transform_local(from));
        entity_set_enabled(to, entity_enabled(from));
    }
}

/* `scene`'s last frame and instances equal a fresh load put in the same state,
 * drawn with `root` hidden: every renderer CHANGED, so the reference walks
 * them all. */
static void
assert_draws_as_fresh(entity_t root, int drawn) {
    memcpy(fx.held, fx.pixels, sizeof(*fx.pixels) * SIZE * SIZE);
    const scene_t* scene = columns(root);
    TEST_ASSERT_TRUE(drawn <= FAMILY_RENDERERS_MAX);
    int* const held = malloc(FAMILY_RENDERERS_MAX * sizeof *held);
    TEST_ASSERT_NOT_NULL(held);
    for (int i = 0; i < drawn; i++) {
        held[i] = drawn_renderer(scene, i);
    }
    const entity_t fresh_root = show("test_family");
    const scene_t* fresh = columns(fresh_root);
    copy_poses(root, fresh_root, scene->asset.entity_count);
    entity_set_enabled(root, false);
    frame(0);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(fx.pixels, fx.held, SIZE * SIZE);
    int count = 0;
    for (int i = 0; i < fresh->renderer_count; i++) {
        count += entity_active(scene_row_entity(fresh, fresh->renderers[i].entity));
    }
    TEST_ASSERT_EQUAL_INT(drawn, count);
    for (int i = 0; i < count; i++) {
        const int r = held[i];
        TEST_ASSERT_EQUAL_INT(drawn_renderer(fresh, i), r);
        TEST_ASSERT_EQUAL_MEMORY(&fresh->renderers[r].model, &scene->renderers[r].model, sizeof(mat4f_t));
        TEST_ASSERT_EQUAL_MEMORY(&fresh->renderers[r].world_bounds, &scene->renderers[r].world_bounds, sizeof(box3f_t));
    }
    scene_release(fresh_root);
    entity_set_enabled(root, true);
    TEST_ASSERT_TRUE(camera_activate(camera_first(root)));
    free(held);
}

/* Disabling, moving and re-enabling a parent with a drawn child, and an
 * animator bound mid-run, draw exactly what a fresh scene in that state draws. */
static void
test_toggled_parents_and_a_late_animator_draw_as_a_fresh_scene(void) {
    fixture();
    entity_t scene = show("test_family");
    const entity_t camera = entity_find(scene, name_hash("camera"));
    const entity_t red = entity_find(scene, name_hash("red"));
    const entity_t green = entity_find(scene, name_hash("green"));
    static const char* const flight[] = {"flight"};
    frame(0);
    assert_draws_as_fresh(scene, 2);
    entity_set_enabled(red, false);
    frame(0);
    assert_draws_as_fresh(scene, 0);
    transformf_t moved = transform_local(red);
    transformf_set_position(&moved, (vec3f_t){-3, 1, 0});
    transform_set_local(red, moved);
    TEST_ASSERT_TRUE(animator_set_clips(camera, NULL, flight, 1, NULL));
    TEST_ASSERT_TRUE(animator_play(camera, 0, 0));
    frame(FLIGHT_DURATION_MS / 4);
    assert_draws_as_fresh(scene, 0);
    entity_set_enabled(red, true);
    frame(FLIGHT_DURATION_MS / 4);
    assert_draws_as_fresh(scene, 2);
    entity_set_enabled(green, false);
    frame(FLIGHT_DURATION_MS / 4);
    assert_draws_as_fresh(scene, 1);
    entity_set_enabled(green, true);
    entity_set_enabled(red, false);
    entity_set_enabled(red, true);
    frame(FLIGHT_DURATION_MS / 4);
    assert_draws_as_fresh(scene, 2);
    TEST_ASSERT_EQUAL_INT(1, columns(scene)->staged_count);
}

/* Attached out of entity order, and twice, lights and animators stage each
 * entity once, in entity order: the light and skin loops walk that order. */
static void
test_staged_entities_stay_in_entity_order_once_each(void) {
    fixture();
    entity_t scene = load("test_lit");
    const entity_t camera = entity_find(scene, name_hash("camera"));
    const entity_t red = entity_find(scene, name_hash("red"));
    const entity_t sun = entity_find(scene, name_hash("sun"));
    TEST_ASSERT_TRUE(row_of(camera) < row_of(red) && row_of(red) < row_of(sun));
    static const char* const flight[] = {"flight"};
    TEST_ASSERT_TRUE(animator_set_clips(camera, NULL, flight, 1, NULL));
    TEST_ASSERT_TRUE(animator_set_clips(camera, NULL, flight, 1, NULL));
    TEST_ASSERT_TRUE(light_set_intensity(red, 1));
    TEST_ASSERT_TRUE(light_set_intensity(sun, 1));
    const scene_row_t want[] = {row_of(camera), row_of(red), row_of(sun)};
    TEST_ASSERT_EQUAL_INT(sizeof want / sizeof want[0], columns(scene)->staged_count);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want, columns(scene)->staged, sizeof want / sizeof want[0]);
}

static void
test_a_light_or_skin_does_not_attach_under_a_parent(void) {
    fixture();
    entity_t scene = load("test_family");
    const entity_t green = entity_find(scene, name_hash("green"));
    TEST_ASSERT_FALSE(light_set_intensity(green, 1.0F));
    TEST_ASSERT_EQUAL_FLOAT(0.0F, light_intensity(green));
    scene_failure_t why;
    TEST_ASSERT_FALSE(renderer_set_skin(green, "rig.quad", &why));
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
    TEST_ASSERT_TRUE(light_set_intensity(entity_find(scene, name_hash("red")), 1.0F));
}

static void
test_a_camera_with_a_parent_is_refused(void) {
    fixture();

    enum {
        FAMILY_CAMERA = SCENE_ASSET_HEADER_SIZE + 3 * (sizeof(scene_asset_name_t) + sizeof(scene_asset_transform_t))
                        + 2 * sizeof(scene_asset_renderer_t)
    };

    const scene_spec_t* family = spec_named("test_family");
    const uint32_t size = scene_entry_size(family);
    void* raw = NULL;
    uint8_t* entry = test_alloc_aligned(size, 4, &raw);
    TEST_ASSERT_NOT_NULL(entry);
    memset(entry, 0, size);
    make_scene_entry(entry, family);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, open_entry(entry, size));
    test_pack_put16(entry + FAMILY_CAMERA, FAMILY_CHILD);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(entry, size));
    test_free_aligned(raw);
}

/* Until the raster can draw a reflection the right way out, a mirrored
 * transform is refused and named. */
static void
test_a_mirrored_transform_is_refused_by_name(void) {
    fixture();
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_mirror"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
    TEST_ASSERT_EQUAL_STRING("mirror", why.what);
}

static void
test_the_reader_refuses_an_entry_that_breaks_any_one_rule(void) {
    void* raw = NULL;
    uint8_t* entry = test_alloc_aligned(PAIR_BYTES + 4, 4, &raw);
    TEST_ASSERT_NOT_NULL(entry);
    TEST_ASSERT_EQUAL_UINT32(PAIR_BYTES, scene_entry_size(&SCENES[0]));
    for (size_t i = 0; i < sizeof BREAKAGES / sizeof BREAKAGES[0]; i++) {
        memset(entry, 0, PAIR_BYTES);
        make_scene_entry(entry, &SCENES[0]);
        TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_OK, open_entry(entry, PAIR_BYTES), BREAKAGES[i].what);
        apply(entry, &BREAKAGES[i]);
        TEST_ASSERT_EQUAL_INT_MESSAGE(BREAKAGES[i].want, open_entry(entry, PAIR_BYTES), BREAKAGES[i].what);
    }
    memset(entry, 0, PAIR_BYTES + 4);
    make_scene_entry(entry, &SCENES[0]);
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_ERR_BOUNDS, open_entry(entry, 23), "shorter than its header");
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_ERR_BOUNDS, open_entry(entry, PAIR_LAST_ROW_END - 1), "a byte short");
    memmove(entry + 1, entry, PAIR_BYTES);
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_ERR_BOUNDS, open_entry(entry + 1, PAIR_BYTES), "not 4-aligned");
    test_free_aligned(raw);
}

static void
assert_load_failures_release(const asset_pack_t* pack, const char* id) {
    const size_t internal = memory_free_bytes(MEMORY_INTERNAL);
    const size_t psram = memory_free_bytes(MEMORY_APP);

    enum { ALLOCATION_LIMIT = 16 };

    bool succeeded = false;
    for (int allocation = 0; allocation < ALLOCATION_LIMIT; allocation++) {
        scene_fail_allocation_after = allocation;
        const entity_t scene = scene_load_from(pack, id);
        scene_fail_allocation_after = -1;
        scene_failure_t why;
        if (!fails(scene, &why)) {
            succeeded = true;
        } else {
            TEST_ASSERT_EQUAL_INT_MESSAGE(SCENE_ERR_MEMORY, why.status, why.what);
        }
        TEST_ASSERT_EQUAL_UINT(internal, memory_free_bytes(MEMORY_INTERNAL));
        TEST_ASSERT_EQUAL_UINT(psram, memory_free_bytes(MEMORY_APP));
        if (succeeded) {
            break;
        }
    }
    TEST_ASSERT_TRUE(succeeded);
}

static void
test_a_scene_with_parents_releases_everything_when_a_load_fails(void) {
    fixture();
    assert_load_failures_release(&fx.pack, "test_tree");
}

#ifndef DEVICE_BUILD
static void
test_authored_clip_ids_require_nonempty_terminated_text(void) {
    fixture();
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    asset_view_t entry;
    scene_asset_t asset;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&pack, "authored", SCENE_ASSET, &entry));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(entry, &asset));
    uint8_t* bytes = (uint8_t*)(uintptr_t)entry.data;
    const uint32_t size = entry.size;
    for (int i = 0; i < asset.clip_count; i++) {
        char* clip = (char*)(uintptr_t)asset.clips[i];
        char saved[ASSET_NAME_MAX];
        memcpy(saved, clip, sizeof saved);
        memset(clip, 'x', sizeof saved);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(bytes, size));
        memset(clip, 0, sizeof saved);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(bytes, size));
        memcpy(clip, saved, sizeof saved);
        TEST_ASSERT_EQUAL_INT(ASSET_OK, open_entry(bytes, size));
    }
    asset_file_release(buffer);
}

static void
check_authored_colors(uint8_t* bytes, uint32_t size, uint32_t light, uint32_t settings) {
    const float invalid[] = {-1.0F, INFINITY, NAN};
    const uint32_t fields[] = {light + offsetof(scene_asset_light_t, color),
                               light + offsetof(scene_asset_light_t, intensity),
                               settings + offsetof(scene_asset_settings_t, ambient_color),
                               settings + offsetof(scene_asset_settings_t, ambient_intensity),
                               settings + offsetof(scene_asset_settings_t, tonemap_white)};
    for (size_t f = 0; f < sizeof fields / sizeof fields[0]; f++) {
        float saved;
        memcpy(&saved, bytes + fields[f], sizeof saved);
        for (size_t v = 0; v < sizeof invalid / sizeof invalid[0]; v++) {
            memcpy(bytes + fields[f], &invalid[v], sizeof invalid[v]);
            TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(bytes, size));
        }
        memcpy(bytes + fields[f], &saved, sizeof saved);
    }
    const uint32_t colors[] = {light + offsetof(scene_asset_light_t, color), settings};
    for (size_t c = 0; c < sizeof colors / sizeof colors[0]; c++) {
        for (int axis = 0; axis < R3D_SKIN_LIGHT_CHANNELS; axis++) {
            const uint32_t at = colors[c] + axis * sizeof(float);
            float saved;
            const float too_bright = 1.1F;
            memcpy(&saved, bytes + at, sizeof saved);
            memcpy(bytes + at, &too_bright, sizeof too_bright);
            TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(bytes, size));
            memcpy(bytes + at, &saved, sizeof saved);
        }
    }
}

static void
test_authored_rows_and_refusals(void) {
    fixture();
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    asset_view_t entry;
    scene_asset_t* const asset = malloc(sizeof *asset);
    TEST_ASSERT_NOT_NULL(asset);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&pack, "authored", SCENE_ASSET, &entry));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(entry, asset));
    TEST_ASSERT_EQUAL_INT(2, asset->light_count);
    TEST_ASSERT_EQUAL_INT(2, asset->skinned_renderer_count);
    TEST_ASSERT_EQUAL_INT(2, asset->animator_count);
    TEST_ASSERT_EQUAL_FLOAT(1.5F, asset->lights[0].intensity);
    TEST_ASSERT_EQUAL_FLOAT(0.5F, asset->settings->tonemap_white);
    /* Two skinned renderers of one import share its mesh and skin. */
    TEST_ASSERT_EQUAL_STRING("mesh.skin", asset->skinned_renderers[0].skin);
    TEST_ASSERT_EQUAL_STRING("mesh.skin", asset->skinned_renderers[1].skin);
    TEST_ASSERT_EQUAL_STRING("mesh", asset->skinned_renderers[1].mesh);
    TEST_ASSERT_EQUAL_STRING("walk", asset->clips[1]);
    TEST_ASSERT_EQUAL_STRING("first", asset->names[1].name);
    TEST_ASSERT_EQUAL_HEX32(name_hash("first"), asset->names[1].hash); /* the tools' hash is the device's */
    uint8_t* bytes = (uint8_t*)(uintptr_t)entry.data;
    const uint32_t light = (const uint8_t*)asset->lights - entry.data;
    const uint32_t skin = (const uint8_t*)asset->skinned_renderers - entry.data;
    const uint32_t animator = (const uint8_t*)asset->animators - entry.data;
    const uint32_t settings = (const uint8_t*)asset->settings - entry.data;
    const breakage_t changes[] = {
        {"light entity", light, 2, asset->entity_count, false, ASSET_ERR_FORMAT},
        {"skin entity", skin, 2, asset->entity_count, false, ASSET_ERR_FORMAT},
        {"animator entity", animator, 2, asset->entity_count, false, ASSET_ERR_FORMAT},
        {"fewer transforms", SCENE_ASSET_AT_COUNTS + SCENE_ASSET_TRANSFORMS * sizeof(uint16_t), 2,
         asset->entity_count - 1, false, ASSET_ERR_FORMAT},
        {"more transforms", SCENE_ASSET_AT_COUNTS + SCENE_ASSET_TRANSFORMS * sizeof(uint16_t), 2,
         asset->entity_count + 1, false, ASSET_ERR_FORMAT},
        {"no settings", SCENE_ASSET_AT_COUNTS + SCENE_ASSET_SETTINGS * sizeof(uint16_t), 2, 0, false, ASSET_ERR_FORMAT},
        {"two settings", SCENE_ASSET_AT_COUNTS + SCENE_ASSET_SETTINGS * sizeof(uint16_t), 2, 2, false,
         ASSET_ERR_FORMAT},
        {"light kind zero", light + offsetof(scene_asset_light_t, kind), 1, 0, false, ASSET_ERR_FORMAT},
        {"light kind next", light + offsetof(scene_asset_light_t, kind), 1, SCENE_LIGHT_KIND_DIRECTIONAL + 1, false,
         ASSET_ERR_FORMAT},
        {"wrap next", animator + offsetof(scene_asset_animator_t, wrap), 1, ANIM_WRAP_LOOP + 1, false,
         ASSET_ERR_FORMAT},
        {"overflow clips", animator + offsetof(scene_asset_animator_t, first_clip), 4, UINT32_MAX, false,
         ASSET_ERR_FORMAT},
        {"light mode", light + offsetof(scene_asset_light_t, mode), 1, LIGHT_MODE_BAKED + 1, false, ASSET_ERR_FORMAT},
        {"light baked", light + offsetof(scene_asset_light_t, mode), 1, LIGHT_MODE_BAKED, false, ASSET_OK},
        {"two lights", light + sizeof(scene_asset_light_t), 2, asset->lights[0].entity, false, ASSET_ERR_FORMAT},
        {"skin flag it does not know", skin + offsetof(scene_asset_skinned_renderer_t, flags), 2, 1, false,
         ASSET_ERR_FORMAT},
        {"two skins", skin + sizeof(scene_asset_skinned_renderer_t), 2, asset->skinned_renderers[0].entity, false,
         ASSET_ERR_FORMAT},
        {"two animators", animator + sizeof(scene_asset_animator_t), 2, asset->animators[0].entity, false,
         ASSET_ERR_FORMAT},
        {"default clip", animator + offsetof(scene_asset_animator_t, default_clip), 2, 1, false, ASSET_ERR_FORMAT},
        {"animator pad", animator + offsetof(scene_asset_animator_t, pad), 1, 1, false, ASSET_ERR_FORMAT},
    };
    for (size_t i = 0; i < sizeof changes / sizeof changes[0]; i++) {
        uint32_t saved;
        memcpy(&saved, bytes + changes[i].at, changes[i].width);
        apply(bytes, &changes[i]);
        TEST_ASSERT_EQUAL_INT_MESSAGE(changes[i].want, open_entry(bytes, entry.size), changes[i].what);
        memcpy(bytes + changes[i].at, &saved, changes[i].width);
    }
    const uint32_t entities[] = {skin, animator};
    for (size_t i = 0; i < sizeof entities / sizeof entities[0]; i++) {
        uint16_t saved;
        memcpy(&saved, bytes + entities[i], sizeof saved);
        test_pack_put16(bytes + entities[i], asset->entity_count - 1);
        TEST_ASSERT_EQUAL_INT(ASSET_OK, open_entry(bytes, entry.size));
        test_pack_put16(bytes + entities[i], saved);
    }
    const uint32_t ids[] = {skin + offsetof(scene_asset_skinned_renderer_t, mesh),
                            skin + offsetof(scene_asset_skinned_renderer_t, skin),
                            skin + offsetof(scene_asset_skinned_renderer_t, skeleton)};
    for (size_t i = 0; i < sizeof ids / sizeof ids[0]; i++) {
        char saved[ASSET_NAME_MAX];
        memcpy(saved, bytes + ids[i], sizeof saved);
        memset(bytes + ids[i], 'x', sizeof saved);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(bytes, entry.size));
        memset(bytes + ids[i], 0, sizeof saved);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, open_entry(bytes, entry.size));
        memcpy(bytes + ids[i], saved, sizeof saved);
    }
    check_authored_colors(bytes, entry.size, light, settings);
    test_pack_put16(bytes + animator + offsetof(scene_asset_animator_t, default_clip), SCENE_ASSET_DEFAULT_CLIP_NONE);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, open_entry(bytes, entry.size));
    asset_file_release(buffer);
    free(asset);
}

static void
test_encoder_authored_components_load_and_reach_runtime(void) {
    fixture();
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    scene_failure_t why = {0};
    entity_t loaded = scene_load_from(&pack, "authored");
    TEST_ASSERT_FALSE_MESSAGE(scene_failure(loaded, &why), why.what);
    const scene_t* columns_of = columns(loaded);
    TEST_ASSERT_EQUAL_INT(2, columns_of->light_count);
    const entity_t entity = entity_find(loaded, name_hash("first"));
    TEST_ASSERT_EQUAL_INT(1, row_of(entity));
    TEST_ASSERT_EQUAL_STRING("mesh", renderer_mesh_id(entity));
    TEST_ASSERT_NULL(skin_of(entity)->storage); /* its buffers wait for its first step */
    scene_animation_step(columns(loaded), 0);
    TEST_ASSERT_NOT_NULL(skin_of(entity)->storage);
    TEST_ASSERT_NOT_NULL(columns_of->light_transfer);
    assert_light(entity_find(loaded, name_hash("sun")), (vec3f_t){0.8F, 0.7F, 0.6F}, 1.5F);
    scene_release(loaded);
    asset_file_release(buffer);
}

static void
assert_contact(entity_t entity, float ground_y, float strength, scene_contact_shape_t shape) {
    const scene_contact_t contact = scene_contact_get(entity);
    TEST_ASSERT_EQUAL_FLOAT(ground_y, contact.ground_y);
    TEST_ASSERT_EQUAL_FLOAT(strength, contact.strength);
    TEST_ASSERT_EQUAL_INT(shape, contact.shape);
    TEST_ASSERT_FALSE(contact.warp);
}

static void
test_skin_contact_flags_are_checked(void) {
    static const struct {
        uint32_t flags;
        asset_status_t want;
    } CASES[] = {
        {CONTACT_FLAGS(SCENE_CONTACT_FEET, 100), ASSET_OK},
        {CONTACT_FLAGS(SCENE_CONTACT_BLOB, 101), ASSET_ERR_FORMAT},
        {CONTACT_FLAGS(SCENE_CONTACT_SILHOUETTE + 1, 10), ASSET_ERR_FORMAT},
    };

    fixture();
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    asset_view_t entry;
    scene_asset_t asset;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&pack, "authored", SCENE_ASSET, &entry));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(entry, &asset));
    uint8_t* flags = (uint8_t*)(uintptr_t)&asset.skinned_renderers[0].flags;
    for (size_t i = 0; i < sizeof CASES / sizeof CASES[0]; i++) {
        test_pack_put16(flags, (uint16_t)CASES[i].flags);
        TEST_ASSERT_EQUAL_INT(CASES[i].want, open_entry(entry.data, entry.size));
    }
    asset_file_release(buffer);
}

static void
test_authored_contact_shadows_load_at_their_objects_height(void) {
    fixture();
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    scene_failure_t why = {0};
    const entity_t loaded = scene_load_from(&pack, "authored");
    TEST_ASSERT_FALSE_MESSAGE(scene_failure(loaded, &why), why.what);
    assert_contact(entity_find(loaded, name_hash("first")), 0, 0.1F, SCENE_CONTACT_SILHOUETTE);
    assert_contact(entity_find(loaded, name_hash("second")), 0, 0, SCENE_CONTACT_BLOB);
    assert_contact(entity_find(loaded, name_hash("backdrop")), 2.5F, SCENE_CONTACT_STRENGTH_DEFAULT,
                   SCENE_CONTACT_BLOB);
    /* 1.5 above a shelf at 1, which is scaled by 2. */
    assert_contact(entity_find(loaded, name_hash("on_shelf")), 4, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB);
    scene_release(loaded);
    asset_file_release(buffer);
}

static void
test_authored_animator_clip_array_allocation_failure_releases_memory(void) {
    fixture();
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    const size_t internal = memory_free_bytes(MEMORY_INTERNAL);
    const size_t psram = memory_free_bytes(MEMORY_APP);

    enum { ALLOCATION_SWEEP_LIMIT = 64 };

    bool completed = false;
    for (int allocation = 0; allocation < ALLOCATION_SWEEP_LIMIT; allocation++) {
        scene_fail_allocation_after = allocation;
        scene_failure_t why;
        entity_t loaded = scene_load_from(&pack, "authored");
        scene_fail_allocation_after = -1;
        if (!fails(loaded, &why)) {
            TEST_ASSERT_GREATER_THAN_INT(0, allocation);
            completed = true;
        } else {
            TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);
        }
        TEST_ASSERT_EQUAL_UINT(internal, memory_free_bytes(MEMORY_INTERNAL));
        TEST_ASSERT_EQUAL_UINT(psram, memory_free_bytes(MEMORY_APP));
        if (completed) {
            break;
        }
    }
    asset_file_release(buffer);
    TEST_ASSERT_TRUE(completed);
}

static void
test_encoder_authored_two_skin_allocation_failures_release_lighting(void) {
    fixture();
    asset_pack_t pack;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(getenv("AUTANA_SCENE_PROBE"), &pack, &buffer));
    assert_load_failures_release(&pack, "authored");
    asset_file_release(buffer);
}

/* The scene tools/tests/scene_probe.py bakes with the tools' own writer,
 * loaded beside quads for its two meshes: what the scene file says arrives. */
static void
test_a_scene_the_tools_bake_loads_as_its_file_says(void) {
    fixture();
    const char* path = getenv("AUTANA_SCENE_PROBE");
    TEST_ASSERT_NOT_NULL_MESSAGE(path, "AUTANA_SCENE_PROBE names the pack scene_probe.py wrote");
    asset_pack_t probe;
    void* buffer = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_file_open(path, &probe, &buffer));
    asset_view_t scene_entry;
    asset_view_t clip_entry;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&probe, "probe_scene", SCENE_ASSET, &scene_entry));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&probe, "probe", ANIM_TRACKS_ASSET, &clip_entry));
    test_pack_t built = test_pack_begin(fx.bytes, PACK_MAX, 4);
    make_quad_entry(test_pack_add(&built, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES), 255, 0, 0, 1);
    make_quad_entry(test_pack_add(&built, "green", R3D_LIT_MESH_ASSET, QUAD_BYTES), 0, 255, 0, 1);
    memcpy(test_pack_add(&built, "probe_scene", SCENE_ASSET, scene_entry.size), scene_entry.data, scene_entry.size);
    memcpy(test_pack_add(&built, "probe", ANIM_TRACKS_ASSET, clip_entry.size), clip_entry.data, clip_entry.size);
    asset_file_release(buffer);
    asset_pack_t pack;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&pack, fx.bytes, test_pack_finish(&built)));

    entity_t scene = scene_load_from(&pack, "probe_scene");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(scene));
    TEST_ASSERT_ENTITY(entity_at(scene, 0), entity_find(scene, name_hash("red")));
    TEST_ASSERT_ENTITY(entity_at(scene, 1), entity_find(scene, name_hash("camera")));
    TEST_ASSERT_ENTITY(entity_at(scene, 2), entity_find(scene, name_hash("green")));
    TEST_ASSERT_EQUAL_STRING("red", renderer_mesh_id(entity_at(scene, 0)));
    TEST_ASSERT_EQUAL_STRING("green", renderer_mesh_id(entity_at(scene, 2)));
    TEST_ASSERT_NULL(renderer_mesh_id(entity_at(scene, 1)));
    /* a quarter turn about y, scaled (2, 4, 0.5), at (1, 2, 3) */
    const mat4f_t want = mat4f_from_trs((vec3f_t){1, 2, 3}, quatf_from_axis_angle(vec3f_unit_y(), MATH_PI * 0.5F),
                                        (vec3f_t){2, 4, 0.5F});
    const transformf_t pose = transform_local(entity_at(scene, 0));
    const mat4f_t got = transformf_compute_matrix(&pose);
    for (int row = 0; row < MAT3F_AXES; row++) {
        for (int column = 0; column < MAT3F_AXES; column++) {
            TEST_ASSERT_FLOAT_WITHIN(1e-6F, want.m[row][column], got.m[row][column]);
        }
        TEST_ASSERT_EQUAL_FLOAT(want.m[row][MAT3F_AXES], got.m[row][MAT3F_AXES]);
    }
    const lens_t* lens = camera_lens(entity_find(scene, name_hash("camera")));
    TEST_ASSERT_EQUAL_FLOAT(0.75F, lens->half_fov_short_tan);
    TEST_ASSERT_EQUAL_FLOAT(1.5F, lens->near_z);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(CLEAR_RGB), columns(scene)->cameras[0].clear);
    TEST_ASSERT_EQUAL_UINT32(
        3000, director_duration_ms(entity_find(scene, name_hash("camera")))); /* the probe clip's length */
}
#endif

#ifndef DEVICE_BUILD
/* The fixture's pack as pack `name` in the working directory, one byte
 * after its header flipped when `damage` is set. */
static void
write_pack(const char* name, bool damage) {
    char path[64];
    (void)snprintf(path, sizeof path, "./%s.apak", name);
    fx.bytes[ASSET_PACK_HEADER_SIZE] ^= damage ? 1U : 0U;
    test_write_file(path, fx.bytes, fx.pack.size);
    fx.bytes[ASSET_PACK_HEADER_SIZE] ^= damage ? 1U : 0U;
}

static void
remove_pack(const char* name) {
    char path[64];
    (void)snprintf(path, sizeof path, "./%s.apak", name);
    TEST_ASSERT_EQUAL_INT(0, remove(path));
}

static void
test_doc_scene_load_find_activate(void) {
    fixture();
    test_asset_dir_use(".");
    write_pack("hall", false);
    hall_example_start();
    remove_pack("hall");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(hall));
    TEST_ASSERT_ENTITY(entity_find(hall, name_hash("statue")), statue);
    TEST_ASSERT_ENTITY_NONE(entity_find(hall, name_hash("missing")));
    TEST_ASSERT_TRUE(scene_has_active_camera());
    frame(0);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), fx.pixels[CENTER * SIZE + CENTER]);
}

static void
test_doc_scene_missing_leaves_entities_and_camera_alone(void) {
    fixture();
    test_asset_dir_use(".");
    const entity_t untouched = handle_make(HANDLE_OWNER_ENTITY, 1, 1); /* a mark the example must leave */
    statue = untouched;
    hall_example_start();
    TEST_ASSERT_ENTITY_NONE(hall);
    TEST_ASSERT_ENTITY(untouched, statue);
    TEST_ASSERT_FALSE(scene_has_active_camera());
    scene_failure_t why = {0};
    TEST_ASSERT_TRUE(fails(scene_load("hall"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_NO_PACK, why.asset);
    TEST_ASSERT_EQUAL_STRING("hall", why.what);
}

static void
test_doc_animator_blends_to_selected_clip(void) {
    fixture();
    test_asset_dir_use(".");
    write_pack("meadow", false);
    start();
    remove_pack("meadow");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(scene));
    TEST_ASSERT_ENTITY(entity_find(scene, name_hash("subject")), subject);
    TEST_ASSERT_TRUE(on_pick(1));
    const anim_layer_t* layer = &columns(scene)->animators[row_of(subject)].layer;
    TEST_ASSERT_EQUAL_INT(1, layer->current.clip);
    TEST_ASSERT_EQUAL_INT(0, layer->previous.clip);
    TEST_ASSERT_EQUAL_UINT32(BLEND_MS, layer->blend_ms);
    TEST_ASSERT_FALSE(on_pick(animator_clip_count(subject)));
}

static void
test_doc_present_modes_reach_camera(void) {
    fixture();
    entity_t loaded = show("test_pair");
    const entity_t camera = entity_find(loaded, name_hash("camera"));
    TEST_ASSERT_TRUE(present_example(camera));
    TEST_ASSERT_EQUAL_INT(CAMERA_PRESENT_SCANLINE, camera_lens(camera_first(loaded))->present);
    TEST_ASSERT_FALSE(present_example(entity_find(loaded, name_hash("red"))));
}

/* scene_load() reads the pack named after the scene once and holds it while
 * a scene loaded from it stays: damage to the file goes unseen until the last
 * one unloads and the next load reads it again. */
static void
test_scene_load_holds_its_pack_until_the_last_scene_from_it_unloads(void) {
    fixture();
    test_asset_dir_use(".");
    write_pack("test_pair", false);
    scene_failure_t why;
    entity_t first = scene_load("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(first));
    write_pack("test_pair", true);
    entity_t second = scene_load("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(second));
    scene_release(first);
    scene_release(second);
    TEST_ASSERT_TRUE(fails(scene_load("test_pair"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_NO_PACK, why.asset);
    remove_pack("test_pair");
}

/* A "pack/scene" id loads the scene from the pack it names, whatever the pack is called; two scenes
 * of one pack share its one mount, which goes when the last of them is released. */
static void
test_scene_load_reads_a_scene_from_the_pack_its_id_names(void) {
    fixture();
    test_asset_dir_use(".");
    write_pack("test_folder", false);
    const int mounted = asset_store_mounted();
    entity_t pair = scene_load("test_folder/test_pair");
    entity_t tree = scene_load("test_folder/test_tree");
    remove_pack("test_folder");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(pair));
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(tree));
    scene_row_t row;
    TEST_ASSERT_EQUAL_STRING("test_pair", scene_entity_peek(pair, &row)->id);
    TEST_ASSERT_EQUAL_STRING("test_tree", scene_entity_peek(tree, &row)->id);
    TEST_ASSERT_EQUAL_INT(mounted + 1, asset_store_mounted());
    scene_release(pair);
    TEST_ASSERT_EQUAL_INT(mounted + 1, asset_store_mounted());
    scene_release(tree);
    TEST_ASSERT_EQUAL_INT(mounted, asset_store_mounted());
}

/* An id with an empty part, a part longer than a pack name holds, or a second separator is refused before
 * any pack is read, by either load. */
static void
test_scene_load_refuses_a_malformed_id(void) {
    fixture();
    test_asset_dir_use(".");
    char long_part[ASSET_NAME_MAX + 2];
    (void)memset(long_part, 'a', ASSET_NAME_MAX);
    long_part[ASSET_NAME_MAX] = '\0';
    const char* const malformed[] = {"", "/test_pair", "test_folder/", "/", "a/b/c", long_part};
    const int mounted = asset_store_mounted();
    for (size_t i = 0; i < sizeof malformed / sizeof malformed[0]; i++) {
        for (int async = 0; async <= 1; async++) {
            scene_failure_t why = {0};
            const entity_t root = async ? scene_load_async(malformed[i], NULL, HANDLE_NONE) : scene_load(malformed[i]);
            TEST_ASSERT_TRUE_MESSAGE(fails(root, &why), malformed[i]);
            TEST_ASSERT_EQUAL_INT_MESSAGE(SCENE_ERR_ASSET, why.status, malformed[i]);
            TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_ERR_FORMAT, why.asset, malformed[i]);
            TEST_ASSERT_EQUAL_INT_MESSAGE(0, strncmp(malformed[i], why.what, ASSET_NAME_MAX - 1),
                                          malformed[i]); /* cut to fit */
        }
    }
    TEST_ASSERT_EQUAL_INT(mounted, asset_store_mounted());
}

/* A load that fails gives its use of the pack back. */
static void
test_a_scene_that_fails_to_load_does_not_hold_its_pack(void) {
    fixture();
    test_asset_dir_use(".");
    write_pack("test_broken", false);
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load("test_broken"), &why));
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_NOT_FOUND, why.asset);
    TEST_ASSERT_EQUAL_STRING("gone", why.what); /* a copy: the pack it was read from is gone */
    write_pack("test_broken", true);
    TEST_ASSERT_TRUE(fails(scene_load("test_broken"), &why));
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_ERR_NO_PACK, why.asset, "the damaged file was read again");
    remove_pack("test_broken");
}
#endif

static void
test_each_failed_root_keeps_its_own_reason(void) {
    fixture();
    scene_failure_t why = {0};
    const entity_t broken = scene_load_from(&fx.pack, "test_broken");
    const entity_t pair = load("test_pair");
    TEST_ASSERT_TRUE(scene_failure(broken, &why)); /* each root keeps its own failure */
    TEST_ASSERT_EQUAL_STRING("gone", why.what);
    why = (scene_failure_t){.status = SCENE_ERR_UNKNOWN};
    TEST_ASSERT_FALSE(scene_failure(pair, &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_UNKNOWN, why.status); /* a READY root leaves `why` alone */
    scene_release(broken);
}

static void
test_a_load_with_no_memory_left_says_so_and_takes_nothing(void) {
    fixture();
    scene_failure_t why;
    scene_fail_allocation_after = 0;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_pair"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);
    /* the failure was for one load only */
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(scene_load_from(&fx.pack, "test_pair")));
}

static void
test_a_full_manager_refuses_another_scene_until_one_is_unloaded(void) {
    fixture();
    entity_t held[SCENE_ROOTS_MAX];
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        held[i] = load("test_solo");
    }
    TEST_ASSERT_ENTITY_NONE(scene_load_from(&fx.pack, "test_solo")); /* as many roots as the world holds */
    scene_release(held[3]);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(scene_load_from(&fx.pack, "test_solo")));
}

static void
test_an_entity_is_found_by_its_name(void) {
    fixture();
    entity_t scene = load("test_pair");
    TEST_ASSERT_ENTITY(entity_at(scene, 1), entity_find(scene, name_hash("red")));
    TEST_ASSERT_ENTITY(entity_at(scene, 2), entity_find(scene, name_hash("green")));
    TEST_ASSERT_ENTITY_NONE(entity_find(scene, name_hash("yellow")));
    TEST_ASSERT_EQUAL_FLOAT(4.0F, transform_local(entity_find(scene, name_hash("green"))).position.x);
}

enum { LCOL_TEST_SETS = 2, MESH_COLOURS_WORD = 6 };

static void
test_lcol_shared_names(void) {
    fixture();
    static const char* const meshes[] = LCOL_TEST_MESHES;
    static const char* const names[] = LCOL_TEST_NAMES;
    static const char* const invalid[] = LCOL_TEST_INVALID;
    for (size_t i = 0; i < sizeof meshes / sizeof meshes[0]; i++) {
        test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, 1);
        uint8_t* colors = test_pack_add(&pack, names[i], LCOL_ASSET, LCOL_HEADER_SIZE + LCOL_RGB888_BYTES);
        test_pack_put16(colors + LCOL_AT_VERSION, LCOL_VERSION);
        test_pack_put16(colors + LCOL_AT_ENCODING, LCOL_ENCODING_RGB888);
        test_pack_put32(colors + LCOL_AT_SET_COUNT, 1);
        test_pack_put32(colors + LCOL_AT_COUNT, 1);
        const uint32_t total = test_pack_finish(&pack);
        TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, total));
        r3d_lit_mesh_t mesh = {.vertex_count = 1};
        TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open_colours(&fx.pack, meshes[i], 0, &mesh));
        TEST_ASSERT_EQUAL_PTR(colors + LCOL_HEADER_SIZE, mesh.colors);
    }
    for (size_t i = 0; i < sizeof invalid / sizeof invalid[0]; i++) {
        r3d_lit_mesh_t mesh = {0};
        const asset_status_t expected = invalid[i][0] == '\0' ? ASSET_ERR_FORMAT : ASSET_ERR_BOUNDS;
        TEST_ASSERT_EQUAL_INT(expected, r3d_lit_mesh_open_colours(&fx.pack, invalid[i], 0, &mesh));
    }
}

static void
test_skinned_mesh_requires_colours(void) {
    const skin_fixture_options_t options = {.mode = R3D_SKIN_LIGHT_DIRECT};
    fixture_with_skin(&options);
    entity_t scene = load("test_skin");
    TEST_ASSERT_NOT_NULL(columns(scene)->renderers[0].mesh.colors);
    scene_unload_all();
    asset_view_t mesh;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&fx.pack, "red", R3D_LIT_MESH_ASSET, &mesh));

    test_pack_put32((uint8_t*)mesh.data + MESH_COLOURS_WORD * sizeof(uint32_t), 0);
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_skin"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
}

typedef struct {
    const char* id;
    asset_status_t expected;
    uint16_t first_set, second_set;
    bool missing, coloured, wrong_encoding, short_entry;
    uint16_t version_delta;
    uint32_t count_extra, payload_extra;
} lcol_case_t;

static void
make_lcol_scene(test_pack_t* pack, const lcol_case_t* spec, const char* message) {
    const uint32_t size = scene_entry_size(&SCENES[0]);
    uint8_t* entry = test_pack_add(pack, "test_pair", SCENE_ASSET, size);
    make_scene_entry(entry, &SCENES[0]);
    scene_asset_t asset;
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_OK, scene_asset_open((asset_view_t){entry, size}, &asset), message);
    scene_asset_renderer_t* rows = (scene_asset_renderer_t*)(void*)asset.renderers;
    test_pack_put16((uint8_t*)&rows[0] + sizeof(uint16_t), spec->first_set);
    test_pack_put16((uint8_t*)&rows[1] + sizeof(uint16_t), spec->second_set);
    memset(rows[1].mesh, 0, sizeof rows[1].mesh);
    memcpy(rows[1].mesh, "red", sizeof "red");
}

static void
make_lcol_entry(test_pack_t* pack, const lcol_case_t* spec, uint16_t encoding) {
    const int count = encoding == LCOL_ENCODING_RGB888 ? QUAD_VERTICES : QUAD_TRIANGLES;
    const int stride = encoding == LCOL_ENCODING_RGB888 ? LCOL_RGB888_BYTES : LCOL_RGB565_BYTES;
    uint8_t* colors = test_pack_add(pack, "red.colors", LCOL_ASSET,
                                    LCOL_HEADER_SIZE + LCOL_TEST_SETS * count * stride + spec->payload_extra);
    test_pack_put16(colors + LCOL_AT_VERSION, LCOL_VERSION + spec->version_delta);
    test_pack_put16(colors + LCOL_AT_ENCODING, spec->wrong_encoding ? 1 - encoding : encoding);
    test_pack_put32(colors + LCOL_AT_SET_COUNT, LCOL_TEST_SETS);
    test_pack_put32(colors + LCOL_AT_COUNT, count + spec->count_extra);
    for (int v = 0; v < count; v++) {
        if (encoding == LCOL_ENCODING_RGB888) {
            colors[LCOL_HEADER_SIZE + v * stride] = UINT8_MAX;
            colors[LCOL_HEADER_SIZE + (count + v) * stride + 1] = UINT8_MAX;
        } else {
            test_pack_put16(colors + LCOL_HEADER_SIZE + v * stride, RGB565BE(0xFF0000));
            test_pack_put16(colors + LCOL_HEADER_SIZE + (count + v) * stride, RGB565BE(0x00FF00));
        }
    }
}

static void
make_lcol_pack(const lcol_case_t* spec, uint16_t encoding, const char* message) {
    enum { ENTRY_SIZE_AT = ASSET_NAME_MAX + 2 * sizeof(uint32_t) };

    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, spec->missing ? 2 : 3);
    uint8_t* mesh = test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES);
    make_quad_entry(mesh, UINT8_MAX, 0, 0, 1);
    if (!spec->coloured) {
        test_pack_put32(mesh + MESH_COLOURS_WORD * sizeof(uint32_t), 0);
    }
    make_lcol_scene(&pack, spec, message);
    if (!spec->missing) {
        make_lcol_entry(&pack, spec, encoding);
    }
    if (spec->short_entry) {
        test_pack_put32(pack.bytes + ASSET_PACK_HEADER_SIZE + (pack.added - 1) * ASSET_PACK_ENTRY_SIZE + ENTRY_SIZE_AT,
                        LCOL_HEADER_SIZE - 1);
    }
    const uint32_t total = test_pack_finish(&pack);
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, total), message);
}

static void
test_static_face_colours_are_resident_and_equal_the_pack(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const lcol_case_t spec = {.second_set = LCOL_TEST_SETS - 1};
    make_lcol_pack(&spec, LCOL_ENCODING_RGB565, "static face colours");
    const scene_t* scene = resolved(load("test_pair"));
    const r3d_lit_mesh_t* first = &scene->renderers[0].mesh;
    const r3d_lit_mesh_t* second = &scene->renderers[1].mesh;
    TEST_ASSERT_NULL(first->colors);
    TEST_ASSERT_NULL(second->colors);
    TEST_ASSERT_NOT_NULL(first->face_colors);
    TEST_ASSERT_NOT_NULL(second->face_colors);
    const size_t bytes = resident_mesh_bytes(first) + (size_t)second->triangle_count * sizeof *second->face_colors;
    assert_resident_mesh_arrays(scene, bytes);
}

static void
assert_lcol_scene(const lcol_case_t* spec, const char* message) {
    scene_failure_t why;
    const entity_t root = scene_load_from(&fx.pack, "test_pair");
    if (spec->expected != ASSET_OK) {
        TEST_ASSERT_TRUE_MESSAGE(fails(root, &why), message);
        TEST_ASSERT_EQUAL_INT_MESSAGE(SCENE_ERR_ASSET, why.status, message);
        TEST_ASSERT_EQUAL_INT_MESSAGE(spec->expected, why.asset, message);
        return;
    }
    TEST_ASSERT_EQUAL_INT_MESSAGE(PENDING_READY, scene_state(root), message);
    const scene_t* scene = resolved(root);
    size_t bytes = resident_mesh_bytes(&scene->renderers[0].mesh);
    if (spec->first_set != spec->second_set) {
        const r3d_lit_mesh_t* mesh = &scene->renderers[1].mesh;
        bytes += mesh->colors != NULL ? (size_t)mesh->vertex_count * sizeof *mesh->colors
                                      : (size_t)mesh->triangle_count * sizeof *mesh->face_colors;
    }
    assert_resident_mesh_arrays(scene, bytes);
    TEST_ASSERT_TRUE_MESSAGE(camera_activate(camera_first(root)), message);
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16_MESSAGE(RGB565BE(0xFF0000), pixel(0.0F), message);
    TEST_ASSERT_EQUAL_HEX16_MESSAGE(spec->second_set == 0 ? RGB565BE(0xFF0000) : RGB565BE(0x00FF00), pixel(4.0F),
                                    message);
    TEST_ASSERT_EQUAL_PTR_MESSAGE(scene->renderers[0].mesh.positions, scene->renderers[1].mesh.positions, message);
    TEST_ASSERT_EQUAL_PTR_MESSAGE(scene->renderers[0].mesh.triangles, scene->renderers[1].mesh.triangles, message);
    if (spec->first_set != spec->second_set) {
        const r3d_lit_mesh_t* first = &scene->renderers[0].mesh;
        const r3d_lit_mesh_t* second = &scene->renderers[1].mesh;
        if (first->colors != NULL) {
            TEST_ASSERT_NOT_EQUAL(first->colors, second->colors);
            TEST_ASSERT_NULL(first->face_colors);
            TEST_ASSERT_NULL(second->face_colors);
        } else {
            TEST_ASSERT_NOT_NULL(first->face_colors);
            TEST_ASSERT_NOT_EQUAL(first->face_colors, second->face_colors);
            TEST_ASSERT_NULL(second->colors);
        }
    } else {
        TEST_ASSERT_EQUAL_PTR_MESSAGE(scene->renderers[0].mesh.colors, scene->renderers[1].mesh.colors, message);
        TEST_ASSERT_EQUAL_PTR_MESSAGE(scene->renderers[0].mesh.face_colors, scene->renderers[1].mesh.face_colors,
                                      message);
    }
}

/* With two renderers starved, scene_failure() names one still starved as
 * the other recovers, and nothing once both have. */
static void
test_scene_failure_names_a_renderer_still_starved(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const entity_t root = load("test_pair");
    fx.lent_used = LENT_BYTES;
    scene_resolve(columns(root));
    scene_failure_t why;
    TEST_ASSERT_TRUE(scene_failure(root, &why));
    TEST_ASSERT_EQUAL_STRING("red", why.what);
    entity_set_enabled(entity_find(root, name_hash("red")), false);
    TEST_ASSERT_TRUE(scene_failure(root, &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);
    TEST_ASSERT_EQUAL_STRING("green", why.what);
    entity_set_enabled(entity_find(root, name_hash("green")), false);
    TEST_ASSERT_FALSE(scene_failure(root, &why));
    fx.lent_used = 0;
}

/* An array two renderers share is copied by the first shown and only
 * pointed at by the other, which takes just its own arrays when it is shown
 * later: here the pair's quad, each renderer with its own colour set. */
static void
test_a_shared_array_is_copied_once_whichever_renderer_is_shown_first(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const lcol_case_t spec = {.second_set = LCOL_TEST_SETS - 1};
    make_lcol_pack(&spec, LCOL_ENCODING_RGB888, "shared quad");
    const entity_t root = load("test_pair");
    scene_t* scene = columns(root);
    const r3d_lit_mesh_t* red = &scene->renderers[0].mesh;
    const r3d_lit_mesh_t* green = &scene->renderers[1].mesh;
    TEST_ASSERT_EQUAL_PTR(red->positions, green->positions);
    const void* red_colours = red->colors;
    const entity_t first = entity_find(root, name_hash("red"));
    entity_set_enabled(first, false);
    scene_resolve(scene);
    TEST_ASSERT_EQUAL_size_t(resident_mesh_bytes(green), lent_size(scene->renderers[1].resident));
    TEST_ASSERT_NULL(scene->renderers[0].resident);
    TEST_ASSERT_EQUAL_PTR(green->positions, red->positions);
    TEST_ASSERT_EQUAL_PTR(green->triangles, red->triangles);
    TEST_ASSERT_EQUAL_PTR(red_colours, red->colors);

    entity_set_enabled(first, true);
    scene_resolve(scene);
    const size_t colours = (size_t)red->vertex_count * sizeof *red->colors;
    TEST_ASSERT_EQUAL_size_t(colours, lent_size(scene->renderers[0].resident));
    assert_resident_mesh_arrays(scene, resident_mesh_bytes(green) + colours);
}

static void
test_lcol_instances_and_refusals(void) {
    static const lcol_case_t cases[] = {
        {.id = "valid", .expected = ASSET_OK, .second_set = LCOL_TEST_SETS - 1},
        {.id = "shared", .expected = ASSET_OK},
        {.id = "range", .expected = ASSET_ERR_FORMAT, .second_set = LCOL_TEST_SETS},
        {.id = "missing", .expected = ASSET_ERR_NOT_FOUND, .missing = true},
        {.id = "count", .expected = ASSET_ERR_FORMAT, .count_extra = 1},
        {.id = "encoding", .expected = ASSET_ERR_FORMAT, .wrong_encoding = true},
        {.id = "colourless-own",
         .expected = ASSET_ERR_FORMAT,
         .first_set = SCENE_ASSET_COLOUR_SET_OWN,
         .missing = true},
        {.id = "version", .expected = ASSET_ERR_VERSION, .version_delta = 1},
        {.id = "short", .expected = ASSET_ERR_BOUNDS, .short_entry = true},
        {.id = "oversized", .expected = ASSET_ERR_BOUNDS, .payload_extra = sizeof(uint16_t)},
        {.id = "coloured-prototype",
         .expected = ASSET_ERR_FORMAT,
         .second_set = SCENE_ASSET_COLOUR_SET_OWN,
         .coloured = true},
    };
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    for (uint16_t encoding = LCOL_ENCODING_RGB888; encoding <= LCOL_ENCODING_RGB565; encoding++) {
        for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
            char message[64];
            snprintf(message, sizeof message, "LCOL case %s encoding %u", cases[i].id, encoding);
            scene_unload_all();
            fx.lent_used = 0;
            fx.lent_calls = 0;
            make_lcol_pack(&cases[i], encoding, message);
            assert_lcol_scene(&cases[i], message);
        }
    }
}

/* A batch: one renderer of "red" drawing two copies at test_pair's red and
 * green places, the second in LCOL set 1, so the picture is test_pair's. */
enum { BATCH_COPIES = 2, BATCH_ENTITIES = 2, BATCH_REACH = 2, BATCH_LARGEST_W = 3 };

/* A change to one field of the batch scene: `width` bytes of `value` at
 * `at` in part `part`; `at` SIZE_MAX changes nothing. */
typedef struct {
    const char* id;
    int part;
    size_t at;
    uint32_t value;
    int width;
    uint16_t turns; /* the turn rows the header states */
} batch_case_t;

static void
put_batch_rows(uint8_t* entry, const uint32_t* offsets, uint16_t turn_count) {
    static const scene_asset_transform_t at[BATCH_ENTITIES] = {CAMERA_AT(0), IDENTITY};
    static const char* const names[BATCH_ENTITIES] = {"camera", "copies"};
    for (int i = 0; i < BATCH_ENTITIES; i++) {
        put_name(entry + offsets[SCENE_ASSET_NAMES] + sizeof(scene_asset_name_t) * i, names[i]);
        memcpy(entry + offsets[SCENE_ASSET_TRANSFORMS] + sizeof(scene_asset_transform_t) * i, &at[i], sizeof at[i]);
        test_pack_put16(entry + offsets[SCENE_ASSET_PARENTS] + sizeof(uint16_t) * i, SCENE_ASSET_PARENT_ROOT);
    }
    const scene_asset_renderer_t renderer = {.entity = 1, .colour_set = 0, .mesh = "red"};
    const scene_asset_camera_t camera = {.half_fov_short_tan = 1.0F, .near_z = 1.0F, .clear_rgb = CLEAR_RGB};
    const scene_asset_settings_t settings = {.ambient_color = SKIN_OPTIONS.ambient};
    const scene_asset_batch_t batch = {.renderer = 0, .copy_count = BATCH_COPIES, .far = SCENE_ASSET_FAR_NONE};
    const r3d_copy_chunk_t chunk = {{BATCH_REACH, 0.0F, 0.0F}, BATCH_REACH};
    const r3d_copy_place_t places[BATCH_COPIES] = {{{-R3D_COPY_STEPS, 0, 0}, 0}, {{R3D_COPY_STEPS, 0, 0}, 1}};
    const r3d_copy_turn_t turns[BATCH_COPIES] = {{{0, 0, 0}, BATCH_LARGEST_W}, {{0, 0, 0}, BATCH_LARGEST_W}};
    memcpy(entry + offsets[SCENE_ASSET_RENDERERS], &renderer, sizeof renderer);
    memcpy(entry + offsets[SCENE_ASSET_CAMERAS], &camera, sizeof camera);
    memcpy(entry + offsets[SCENE_ASSET_SETTINGS], &settings, sizeof settings);
    memcpy(entry + offsets[SCENE_ASSET_BATCHES], &batch, sizeof batch);
    memcpy(entry + offsets[SCENE_ASSET_CHUNKS], &chunk, sizeof chunk);
    memcpy(entry + offsets[SCENE_ASSET_PLACES], places, sizeof places);
    memcpy(entry + offsets[SCENE_ASSET_TURNS], turns, sizeof(r3d_copy_turn_t) * turn_count);
}

/* A copy-batch scene's part counts: its entities and renderers, its batches with their chunks, places and turns,
 * and its impostors; one camera and its settings. */
typedef struct {
    uint16_t entities, renderers, batches, chunks, places, turns, fars;
} batch_parts_t;

/* Writes a copy-batch scene's header for `parts` when `entry` is not NULL; returns the entry's size. */
static uint32_t
put_batch_header(uint8_t* entry, const batch_parts_t* parts, uint32_t* offsets) {
    const uint16_t counts[SCENE_ASSET_PART_COUNT] = {[SCENE_ASSET_NAMES] = parts->entities,
                                                     [SCENE_ASSET_TRANSFORMS] = parts->entities,
                                                     [SCENE_ASSET_RENDERERS] = parts->renderers,
                                                     [SCENE_ASSET_CAMERAS] = 1,
                                                     [SCENE_ASSET_SETTINGS] = 1,
                                                     [SCENE_ASSET_PARENTS] = parts->entities,
                                                     [SCENE_ASSET_BATCHES] = parts->batches,
                                                     [SCENE_ASSET_CHUNKS] = parts->chunks,
                                                     [SCENE_ASSET_PLACES] = parts->places,
                                                     [SCENE_ASSET_TURNS] = parts->turns,
                                                     [SCENE_ASSET_FARS] = parts->fars};
    const size_t sizes[SCENE_ASSET_PART_COUNT] = {[SCENE_ASSET_NAMES] = sizeof(scene_asset_name_t),
                                                  [SCENE_ASSET_TRANSFORMS] = sizeof(scene_asset_transform_t),
                                                  [SCENE_ASSET_RENDERERS] = sizeof(scene_asset_renderer_t),
                                                  [SCENE_ASSET_CAMERAS] = sizeof(scene_asset_camera_t),
                                                  [SCENE_ASSET_SETTINGS] = sizeof(scene_asset_settings_t),
                                                  [SCENE_ASSET_PARENTS] = sizeof(uint16_t),
                                                  [SCENE_ASSET_BATCHES] = sizeof(scene_asset_batch_t),
                                                  [SCENE_ASSET_CHUNKS] = sizeof(r3d_copy_chunk_t),
                                                  [SCENE_ASSET_PLACES] = sizeof(r3d_copy_place_t),
                                                  [SCENE_ASSET_TURNS] = sizeof(r3d_copy_turn_t),
                                                  [SCENE_ASSET_FARS] = sizeof(scene_asset_far_t)};
    return put_scene_header(entry, counts, sizes, offsets);
}

static void
make_batch_entry(test_pack_t* pack, const batch_case_t* spec) {
    const batch_parts_t parts = {BATCH_ENTITIES, 1, 1, 1, BATCH_COPIES, spec->turns, 0};
    uint32_t offsets[SCENE_ASSET_PART_COUNT];
    uint8_t* entry = test_pack_add(pack, "test_batch", SCENE_ASSET, put_batch_header(NULL, &parts, offsets));
    (void)put_batch_header(entry, &parts, offsets);
    put_batch_rows(entry, offsets, spec->turns);
    if (spec->at != SIZE_MAX) {
        uint8_t* byte = entry + offsets[spec->part] + spec->at;
        if (spec->width == sizeof(uint32_t)) {
            test_pack_put32(byte, spec->value);
        } else {
            test_pack_put16(byte, (uint16_t)spec->value);
        }
    }
}

/* red.colors in LCOL_TEST_SETS sets, each the quad's front colours then its
 * back ones: set k's front has channel k at full, its back channel 2 at
 * full less k. */
static void
make_back_lcol_entry(test_pack_t* pack) {
    enum { PER_SET = 2 * QUAD_VERTICES * LCOL_RGB888_BYTES };

    uint8_t* colors = test_pack_add(pack, "red.colors", LCOL_ASSET, LCOL_HEADER_SIZE + (LCOL_TEST_SETS * PER_SET));
    test_pack_put16(colors + LCOL_AT_VERSION, LCOL_VERSION);
    test_pack_put16(colors + LCOL_AT_ENCODING, LCOL_ENCODING_RGB888);
    test_pack_put32(colors + LCOL_AT_SET_COUNT, LCOL_TEST_SETS);
    test_pack_put32(colors + LCOL_AT_COUNT, QUAD_VERTICES);
    test_pack_put32(colors + LCOL_AT_BACK_COUNT, QUAD_VERTICES);
    for (int set = 0; set < LCOL_TEST_SETS; set++) {
        uint8_t* front = colors + LCOL_HEADER_SIZE + (set * PER_SET);
        for (int v = 0; v < QUAD_VERTICES; v++) {
            front[(v * LCOL_RGB888_BYTES) + set] = UINT8_MAX;
            front[((QUAD_VERTICES + v) * LCOL_RGB888_BYTES) + 2] = (uint8_t)(UINT8_MAX - set);
        }
    }
}

/* The batch scene changed by `spec`, its colour sets holding back colours
 * after their front ones when `back`. */
static void
make_batch_pack_coloured(const batch_case_t* spec, bool back) {
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, 3);
    uint8_t* mesh = test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES);
    make_quad_entry(mesh, UINT8_MAX, 0, 0, 1);
    test_pack_put32(mesh + MESH_COLOURS_WORD * sizeof(uint32_t), 0);
    make_batch_entry(&pack, spec);
    if (back) {
        make_back_lcol_entry(&pack);
    } else {
        const lcol_case_t colours = {0};
        make_lcol_entry(&pack, &colours, LCOL_ENCODING_RGB888);
    }
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)), spec->id);
}

static void
make_batch_pack(const batch_case_t* spec) {
    make_batch_pack_coloured(spec, false);
}

/* A batch whose sets hold back colours: the copy in set 1 shows set 1's back
 * colours, copied with its front ones into the renderer's resident span. */
static void
test_a_batch_copy_in_a_later_set_draws_that_set_s_resident_back_colours(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const batch_case_t spec = {.id = "back", .at = SIZE_MAX, .turns = BATCH_COPIES};
    make_batch_pack_coloured(&spec, true);
    const scene_renderer_t* r = &resolved(load("test_batch"))->renderers[0];
    const int count = r->mesh.vertex_count;
    TEST_ASSERT_EQUAL_INT(count, r->mesh.back_count);
    TEST_ASSERT_EQUAL_PTR(r->mesh.colors + count, r->mesh.back_colors);
    const uintptr_t begin = (uintptr_t)r->resident;
    TEST_ASSERT_TRUE((uintptr_t)r->mesh.colors >= begin
                     && (uintptr_t)(r->mesh.colors + (LCOL_TEST_SETS * 2 * count)) <= begin + lent_size(r->resident));
    r3d_lit_mesh_t second;
    r3d_batch_copy_mesh(r->batch, &r->mesh, 1, &second);
    TEST_ASSERT_EQUAL_UINT8(UINT8_MAX, second.colors[0][1]);
    TEST_ASSERT_EQUAL_PTR(r->mesh.back_colors + r->batch->colour_stride, second.back_colors);
    for (int v = 0; v < count; v++) {
        TEST_ASSERT_EQUAL_UINT8(UINT8_MAX - 1, second.back_colors[v][2]);
    }
}

static void
test_a_batch_draws_its_copies_from_one_renderer(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const batch_case_t spec = {.id = "valid", .at = SIZE_MAX, .turns = BATCH_COPIES};
    make_batch_pack(&spec);
    const entity_t root = load("test_batch");
    const scene_t* scene = resolved(root);
    TEST_ASSERT_EQUAL_INT(1, scene->renderer_count);
    const scene_renderer_t* r = &scene->renderers[0];
    TEST_ASSERT_NOT_NULL(r->batch);
    TEST_ASSERT_EQUAL_INT(BATCH_COPIES, r->batch->copy_count);
    TEST_ASSERT_EQUAL_INT(LCOL_TEST_SETS, r->colour_sets);
    /* Both colour sets resident in one span, set 1 a mesh's colours after set 0; the places too. */
    const uintptr_t begin = (uintptr_t)r->resident;
    const uintptr_t end = begin + lent_size(r->resident);
    TEST_ASSERT_TRUE((uintptr_t)r->mesh.colors >= begin
                     && (uintptr_t)(r->mesh.colors + (LCOL_TEST_SETS * r->mesh.vertex_count)) <= end);
    TEST_ASSERT_TRUE((uintptr_t)r->batch->places >= begin && (uintptr_t)(r->batch->places + BATCH_COPIES) <= end);
    r3d_lit_mesh_t second;
    r3d_batch_copy_mesh(r->batch, &r->mesh, 1, &second);
    TEST_ASSERT_EQUAL_UINT8(UINT8_MAX, second.colors[0][1]);
    TEST_ASSERT_FALSE(renderer_set_mesh(entity_find(root, name_hash("copies")), &r->mesh));
    TEST_ASSERT_TRUE(camera_activate(camera_first(root)));
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(4.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(8.0F));
}

static void
assert_batch_refused(const batch_case_t* spec) {
    scene_unload_all();
    make_batch_pack(spec);
    scene_failure_t why;
    TEST_ASSERT_TRUE_MESSAGE(fails(scene_load_from(&fx.pack, "test_batch"), &why), spec->id);
    TEST_ASSERT_EQUAL_INT_MESSAGE(SCENE_ERR_ASSET, why.status, spec->id);
    TEST_ASSERT_EQUAL_INT_MESSAGE(ASSET_ERR_FORMAT, why.asset, spec->id);
}

static void
test_batch_refusals(void) {
    enum { U16 = sizeof(uint16_t), U32 = sizeof(uint32_t) };

    const uint32_t minus_one = 0xBF800000U, infinity = 0x7F800000U; /* float bits */
    const batch_case_t cases[] = {
        {"renderer beyond", SCENE_ASSET_BATCHES, offsetof(scene_asset_batch_t, renderer), 1, U16, BATCH_COPIES},
        {"no copies", SCENE_ASSET_BATCHES, offsetof(scene_asset_batch_t, copy_count), 0, U16, BATCH_COPIES},
        {"fewer copies", SCENE_ASSET_BATCHES, offsetof(scene_asset_batch_t, copy_count), 1, U16, BATCH_COPIES},
        {"first copy", SCENE_ASSET_BATCHES, offsetof(scene_asset_batch_t, first_copy), 1, U32, BATCH_COPIES},
        {"first chunk", SCENE_ASSET_BATCHES, offsetof(scene_asset_batch_t, first_chunk), 1, U32, BATCH_COPIES},
        {"negative reach", SCENE_ASSET_CHUNKS, offsetof(r3d_copy_chunk_t, reach), minus_one, U32, BATCH_COPIES},
        {"infinite centre", SCENE_ASSET_CHUNKS, offsetof(r3d_copy_chunk_t, centre), infinity, U32, BATCH_COPIES},
        {"largest beyond w", SCENE_ASSET_TURNS, offsetof(r3d_copy_turn_t, largest), BATCH_LARGEST_W + 1, U16,
         BATCH_COPIES},
        /* The highest set plus one is the batch's set count: past uint16_t it wraps. */
        {"set count beyond its type", SCENE_ASSET_PLACES, offsetof(r3d_copy_place_t, colour_set), UINT16_MAX, U16,
         BATCH_COPIES},
        {"set beyond the colours", SCENE_ASSET_PLACES,
         sizeof(r3d_copy_place_t) + offsetof(r3d_copy_place_t, colour_set), LCOL_TEST_SETS, U16, BATCH_COPIES},
        {"renderer's own set", SCENE_ASSET_RENDERERS, offsetof(scene_asset_renderer_t, colour_set), 1, U16,
         BATCH_COPIES},
        {"fewer turns", 0, SIZE_MAX, 0, 0, BATCH_COPIES - 1},
    };
    fixture();
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        assert_batch_refused(&cases[i]);
    }
}

/* A backdrop stores its depth as if twice as far: a surface up to that far
 * behind it still shows through, one beyond stays hidden. */
static void
test_a_backdrop_loses_to_what_is_within_twice_its_distance(void) {
    fixture();
    show("test_backdrop_near");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(0.0F));
}

/* Two surfaces closer than one depth step apart: the one in front of the
 * backdrop wins, where without the flag the first drawn would. */
static void
test_a_surface_on_a_backdrop_wins_within_one_depth_step(void) {
    fixture();
    show("test_backdrop_tie");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(0.0F));
}

static void
test_a_backdrop_hides_what_is_beyond_twice_its_distance(void) {
    fixture();
    show("test_backdrop_far");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
}

/* The box a viewer goes round leaves out what only stands behind the scene. */
static void
test_bounds_without_the_backdrop_hold_the_rest_alone(void) {
    fixture();
    show("test_backdrop_far");
    const box3f_t all = scene_bounds(camera_active());
    const box3f_t rest = scene_bounds_no_backdrop(camera_active());
    TEST_ASSERT_LESS_THAN_FLOAT(CAMERA_DISTANCE, all.lo.z);
    TEST_ASSERT_GREATER_THAN_FLOAT(CAMERA_DISTANCE, rest.lo.z);
    TEST_ASSERT_EQUAL_FLOAT(all.hi.z, rest.hi.z);
}

static void
test_the_active_camera_draws_its_scenes_renderers(void) {
    fixture();
    show("test_pair");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(4.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(-4.0F));
}

static void
test_a_disabled_entity_is_not_drawn_and_enabling_it_draws_it_again(void) {
    fixture();
    entity_t scene = show("test_pair");
    entity_set_enabled(entity_find(scene, name_hash("green")), false);
    TEST_ASSERT_FALSE(entity_enabled(entity_find(scene, name_hash("green"))));
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(4.0F));
    entity_set_enabled(entity_find(scene, name_hash("green")), true);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(4.0F));
}

/* A mesh handed in at run time is drawn in the loaded one's place, a view
 * with no nodes draws nothing, and an entity with no renderer refuses. */
static void
test_a_runtime_mesh_is_drawn_in_place_of_the_loaded_one(void) {
    fixture();
    entity_t scene = show("test_pair");
    const entity_t green = entity_find(scene, name_hash("green"));
    r3d_lit_mesh_t blue = *renderer_mesh(green);
    uint8_t (*colors)[3] = malloc(sizeof(uint8_t[3]) * (size_t)blue.vertex_count);
    TEST_ASSERT_NOT_NULL(colors);
    for (int v = 0; v < blue.vertex_count; v++) {
        colors[v][0] = 0;
        colors[v][1] = 0;
        colors[v][2] = 0xFF;
    }
    blue.colors = (const uint8_t (*)[3])colors;
    TEST_ASSERT_TRUE(renderer_set_mesh(green, &blue));
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), pixel(4.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    blue.node_count = 0;
    TEST_ASSERT_TRUE(renderer_set_mesh(green, &blue));
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(4.0F));
    TEST_ASSERT_FALSE(renderer_set_mesh(entity_find(scene, name_hash("camera")), &blue));
    free(colors);
}

/* The loaded quad has no levels, so the scene holds no coarse bits for it: a
 * mesh with levels would draw its finest forever, and is refused instead. */
static void
test_a_runtime_mesh_with_more_levels_than_the_bits_hold_is_refused(void) {
    fixture();
    const entity_t scene = show("test_pair");
    const entity_t green = entity_find(scene, name_hash("green"));
    r3d_lit_mesh_t levelled = *renderer_mesh(green);
    TEST_ASSERT_EQUAL_INT(0, levelled.lod_group_count);
    levelled.lod_group_count = 1;
    TEST_ASSERT_FALSE(renderer_set_mesh(green, &levelled));
    TEST_ASSERT_EQUAL_INT(0, renderer_mesh(green)->lod_group_count);
}

/* A camera takes a lens shift; anything else, or a shift that is not a
 * number, is refused. */
static void
test_a_camera_takes_a_lens_shift_and_nothing_else_does(void) {
    fixture();
    entity_t scene = load("test_pair");
    const vec2f_t shift = {0.25F, -0.1F};
    TEST_ASSERT_TRUE(camera_set_shift(entity_find(scene, name_hash("camera")), shift));
    TEST_ASSERT_FALSE(camera_set_shift(entity_find(scene, name_hash("red")), shift));
    TEST_ASSERT_FALSE(camera_set_shift(entity_find(scene, name_hash("camera")), (vec2f_t){NAN, 0.0F}));
}

static void
test_a_moved_entity_is_drawn_where_it_now_stands(void) {
    fixture();
    entity_t scene = show("test_pair");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    transformf_t away = transformf_identity();
    transformf_set_position(&away, (vec3f_t){-4, 0, 0});
    transform_set_local(entity_find(scene, name_hash("red")), away);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-4.0F));
    const transformf_t home = transformf_identity();
    transform_set_local(entity_find(scene, name_hash("red")), home);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
}

/* A renderer's world box, by entity name. */
static box3f_t
world_box_of(entity_t root, const char* name) {
    const scene_t* scene = columns(root);
    return scene->renderers[scene_renderer_index(scene, row_of(entity_find(root, name_hash(name))))].world_bounds;
}

static void
assert_box(box3f_t box, vec3f_t lo, vec3f_t hi) {
    box3f_expect_within(1e-5F, (box3f_t){lo, hi}, box);
}

static void
move_to(entity_t scene, const char* name, float x, float y) {
    transformf_t pose = transformf_identity();
    transformf_set_position(&pose, (vec3f_t){x, y, 0});
    transform_set_local(entity_find(scene, name_hash(name)), pose);
}

/* The box is the quad's two-unit square carried to where the entity now
 * stands, and an entity moved from far outside the view back into it is
 * drawn: a box left where it was would skip it. */
static void
test_a_renderer_s_world_box_follows_its_entity_s_pose(void) {
    fixture();
    entity_t scene = show("test_pair");
    frame(16);
    assert_box(world_box_of(scene, "green"), (vec3f_t){3, -1, 0}, (vec3f_t){5, 1, 0});
    move_to(scene, "green", 50, 2);
    frame(16);
    assert_box(world_box_of(scene, "green"), (vec3f_t){49, 1, 0}, (vec3f_t){51, 3, 0});
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(4.0F));
    move_to(scene, "green", -4, 0);
    frame(16);
    assert_box(world_box_of(scene, "green"), (vec3f_t){-5, -1, 0}, (vec3f_t){-3, 1, 0});
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(-4.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
}

/* A mesh of another extent boxes at once, with no move and no frame. */
static void
test_a_runtime_mesh_of_another_extent_boxes_without_a_move(void) {
    fixture();
    entity_t scene = show("test_pair");
    frame(16);
    const entity_t green = entity_find(scene, name_hash("green"));
    r3d_lit_mesh_t other = *renderer_mesh(green);
    other.position_scale = 2; /* ticks of half a unit: the quad shrinks to one unit */
    TEST_ASSERT_TRUE(renderer_set_mesh(green, &other));
    assert_box(world_box_of(scene, "green"), (vec3f_t){3.5F, -0.5F, 0}, (vec3f_t){4.5F, 0.5F, 0});
    r3d_lit_node_t wide = other.nodes[0];
    wide.bounds = (box3s_t){{-3, -1, 0}, {3, 1, 0}};
    other.nodes = &wide;
    other.position_scale = 1;
    TEST_ASSERT_TRUE(renderer_set_mesh(green, &other));
    assert_box(world_box_of(scene, "green"), (vec3f_t){1, -1, 0}, (vec3f_t){7, 1, 0});
}

/* The green quad is red's child 4 units along: its box moves with red. */
static void
test_a_parent_move_updates_its_child_s_world_box(void) {
    fixture();
    entity_t scene = show("test_family");
    frame(16);
    assert_box(world_box_of(scene, "green"), (vec3f_t){1, -1, 0}, (vec3f_t){3, 1, 0});
    move_to(scene, "red", -12, 0);
    frame(16);
    assert_box(world_box_of(scene, "green"), (vec3f_t){-9, -1, 0}, (vec3f_t){-7, 1, 0});
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(-8.0F));
    move_to(scene, "red", 40, 0);
    frame(16);
    assert_box(world_box_of(scene, "green"), (vec3f_t){43, -1, 0}, (vec3f_t){45, 1, 0});
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(2.0F));
    move_to(scene, "red", -2, 0);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(2.0F));
}

/* The green quad stands off the view axis, so a roll of the camera about it
 * moves the quad round the picture: a quarter turn takes it from beside the
 * centre to above or below it. */
static void
test_a_camera_rolled_about_its_view_axis_draws_the_picture_turned(void) {
    fixture();
    entity_t scene = show("test_pair");
    const uint16_t green = RGB565BE(0x00FF00);
    const entity_t camera = entity_find(scene, name_hash("camera"));
    const float beside = transform_local(entity_find(scene, name_hash("green"))).position.x;
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(green, pixel(beside));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel_at(0.0F, -beside));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel_at(0.0F, beside));

    transformf_t rolled = transform_local(camera);
    transformf_set_rotation(&rolled, quatf_mul(rolled.rotation, quatf_from_axis_angle(vec3f_unit_z(), MATH_PI / 2)));
    transform_set_local(camera, rolled);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(beside));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(-beside));
    const bool above = pixel_at(0.0F, -beside) == green;
    const bool below = pixel_at(0.0F, beside) == green;
    TEST_ASSERT_TRUE(above != below);
}

static void
test_with_nothing_enabled_the_picture_is_left_alone(void) {
    fixture();
    entity_t scene = show("test_pair");
    entity_set_enabled(entity_find(scene, name_hash("red")), false);
    entity_set_enabled(entity_find(scene, name_hash("green")), false);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
}

/* Every ready scene draws through the active camera: switching cameras changes
 * the view, not which scenes are drawn, and a disabled root hides its scene. */
static void
test_two_scenes_are_held_at_once_and_both_draw_through_the_active_camera(void) {
    fixture();
    entity_t pair = show("test_pair");
    entity_t solo = load("test_solo");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    render_context_main()->split.top_offset[0] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    TEST_ASSERT_TRUE(camera_activate(entity_find(solo, name_hash("eye"))));
    TEST_ASSERT_EQUAL_INT(0, render_context_main()->split.top_offset[0]);
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(4.0F)); /* the other scene's quad */
    entity_set_enabled(pair, false);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(4.0F)); /* its root disabled, the scene is hidden */
    entity_set_enabled(pair, true);
    entity_set_enabled(entity_find(pair, name_hash("red")), false);
    TEST_ASSERT_TRUE(camera_activate(camera_first(pair)));
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    /* Each scene kept its own state: red stays disabled, and the other
     * scene's quad behind it shows. */
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), pixel(0.0F));
}

/* Copies draw from every drawn scene, not the active camera's alone. */
static void
test_a_scene_without_the_active_camera_draws_its_copies(void) {
    fixture();
    const batch_case_t spec = {.id = "valid", .at = SIZE_MAX, .turns = BATCH_COPIES};
    make_batch_pack(&spec);
    const entity_t seen = load("test_batch");
    const entity_t other = load("test_batch");
    TEST_ASSERT_TRUE(camera_activate(camera_first(seen)));
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    TEST_ASSERT_EQUAL_INT(2, render_context_main()->raster.batch_count);
    entity_set_enabled(other, false);
    frame(16);
    TEST_ASSERT_EQUAL_INT(1, render_context_main()->raster.batch_count);
}

/* Moved down past a quad's height, so the twins share no rows: a partial
 * redraw of one leaves the other's rows alone. */
#define SWAPPED_SCENE_DROP 3.0F

/* Frames shown until a scene's first frames have drawn every renderer where it is. */
#define FRAMES_TO_SETTLE   3

/* A renderer that leaves one scene as its twin, with the same index, joins
 * another is a changed drawn set: the frame is drawn whole, as a forgotten
 * context draws it. */
static void
test_a_renderer_swapped_for_its_twin_in_another_scene_redraws_the_frame(void) {
    fixture();
    const entity_t pair = show("test_pair"); /* its camera; its quads hidden, so the twins show */
    entity_set_enabled(entity_find(pair, name_hash("red")), false);
    entity_set_enabled(entity_find(pair, name_hash("green")), false);
    const entity_t first = load("test_solo");
    const entity_t second = load("test_solo");
    transformf_t dropped = transform_local(second);
    transformf_set_position(&dropped, vec3f_add(dropped.position, (vec3f_t){0, -SWAPPED_SCENE_DROP, 0}));
    transform_set_local(second, dropped);
    /* Each drawn alone first, so each was last drawn where it is. */
    for (int shown = 0; shown < 2; shown++) {
        entity_set_enabled(first, shown == 1);
        entity_set_enabled(second, shown == 0);
        for (int i = 0; i < FRAMES_TO_SETTLE; i++) {
            frame(0);
        }
    }
    entity_set_enabled(first, false);
    entity_set_enabled(second, true);
    frame(0);
    memcpy(fx.held, fx.pixels, sizeof(*fx.pixels) * SIZE * SIZE);
    render_context_forget(render_context_main());
    frame(0);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(fx.pixels, fx.held, SIZE * SIZE);
}

/* A frame drawn over the picture the last left, as a screen is: nothing is
 * cleared first, so rows a partial redraw leaves alone keep what they held. */
static void
frame_over_the_last(void) {
    scene_compose(0, 0, &fx.target);
}

/* Draws every renderer where it is, for the frames after to be partial ones. */
static void
settle_the_picture(void) {
    for (int i = 0; i < SIZE * SIZE; i++) {
        fx.pixels[i] = SENTINEL;
    }
    for (int i = 0; i < FRAMES_TO_SETTLE; i++) {
        frame_over_the_last();
    }
}

/* Whether the picture a partial redraw left is the one a whole draw makes. */
static void
assert_the_picture_is_the_whole_draw(void) {
    memcpy(fx.held, fx.pixels, sizeof(*fx.pixels) * SIZE * SIZE);
    render_context_forget(render_context_main());
    frame_over_the_last();
    TEST_ASSERT_EQUAL_HEX16_ARRAY(fx.held, fx.pixels, SIZE * SIZE);
}

static int
rows_the_last_frame_drew(void) {
    const render_context_frame_t drawn = render_context_frame(render_context_main());
    return drawn.unchanged ? 0 : drawn.rows_end - drawn.rows_first;
}

static void
put_at(entity_t entity, float x, float y) {
    transformf_t at = transform_local(entity);
    transformf_set_position(&at, (vec3f_t){x, y, at.position.z});
    transform_set_local(entity, at);
}

/* How far up a mover goes, a unit a frame. */
#define MOVER_STEPS 4

/* The pair shown, and scene `id` loaded and moved back so the two never tie
 * in depth: its quads share the pair's rows. Returns `id`'s root, the pair's in `pair`. */
static entity_t
behind_the_pair(const char* id, entity_t* pair) {
    *pair = show("test_pair");
    const entity_t second = load(id);
    transformf_t behind = transform_local(second);
    transformf_set_position(&behind, vec3f_add(behind.position, vec3f_unit_z()));
    transform_set_local(second, behind);
    return second;
}

/* Each of the next frames of `dt_ms` redraws some rows but not all, and is the whole draw's picture. */
static void
assert_partial_frame_is_the_whole_draw(uint32_t dt_ms) {
    (void)scene_compose(dt_ms, 0, &fx.target);
    const int rows = rows_the_last_frame_drew();
    TEST_ASSERT_GREATER_THAN_INT(0, rows);
    TEST_ASSERT_LESS_THAN_INT(SIZE, rows);
    assert_the_picture_is_the_whole_draw();
}

/* From a settled picture, `mover` goes up a unit a frame, each frame partial and the whole draw's. */
static void
assert_partial_frames_of_a_mover_match_the_whole_draw(entity_t mover) {
    settle_the_picture();
    for (int step = 1; step <= MOVER_STEPS; step++) {
        put_at(mover, 0.0F, (float)step);
        assert_partial_frame_is_the_whole_draw(0);
    }
}

/* A renderer of a scene that is not the active camera's moves over frames,
 * over rows the first scene's renderer also covers: the rows it changes are
 * redrawn, and the picture is a whole draw's. */
static void
test_a_renderer_moving_in_a_second_scene_redraws_its_rows_as_a_whole_draw_does(void) {
    fixture();
    entity_t pair;
    const entity_t second = behind_the_pair("test_solo", &pair);
    assert_partial_frames_of_a_mover_match_the_whole_draw(entity_find(second, name_hash("blue")));
}

static void
test_a_renderer_moving_in_the_cameras_scene_redraws_its_rows_as_a_whole_draw_does(void) {
    fixture();
    entity_t pair;
    (void)behind_the_pair("test_solo", &pair);
    assert_partial_frames_of_a_mover_match_the_whole_draw(entity_find(pair, name_hash("red")));
}

/* A held frame's step: the clip cut into one more step than the held frames, so
 * each carries the pose a row or more on and the last ends inside the clip. */
#define SKINNED_HELD_DT_MS ((uint32_t)RIG_DURATION_MS / (MOVER_STEPS + 1U))

/* A skinned renderer of a second scene, held where it is, plays a clip whose
 * root travels up over the still pair, so only its pose moves it across rows:
 * each frame redraws its rows only and is the whole draw's picture. Settle
 * off: its refined rows are meant to differ from a live draw. */
static void
test_a_skinned_renderer_moving_redraws_its_rows_as_a_whole_draw_does(void) {
    fixture();
    /* Static: keeps the settings off the test's frame. */
    static render_settings_t settings;
    settings = RENDER_SETTINGS_DEFAULT;
    settings.settle.frame_us = 0;
    settings.anim.mid_every = settings.anim.far_every = RENDER_ANIM_EVERY_MIN; /* a pose every frame */
    render_context_set_settings(render_context_main(), &settings);
    entity_t pair;
    const entity_t mover = entity_find(behind_the_pair("test_skin", &pair), name_hash("red"));
    static const char* const clips[] = {"rig.up"};
    TEST_ASSERT_TRUE(animator_set_clips(mover, "rig", clips, 1, NULL));
    TEST_ASSERT_TRUE(animator_play(mover, 0, 0));
    settle_the_picture();
    for (int frame = 0; frame < MOVER_STEPS; frame++) {
        assert_partial_frame_is_the_whole_draw(SKINNED_HELD_DT_MS);
    }
}

/* Two crowds, the second drawn through the first's camera, settled, then
 * `in_first` quads of the first and `in_second` of the second moved up. */
static void
move_crowds_up(int in_first, int in_second) {
    fixture();
    const entity_t first = show("test_crowd");
    const entity_t second = load("test_crowd");
    settle_the_picture();
    const entity_t crowds[] = {first, second};
    const int moved[] = {in_first, in_second};
    for (int c = 0; c < 2; c++) {
        for (int q = 0; q < moved[c]; q++) {
            put_at(entity_at(crowds[c], 1 + q), (float)(q - (CROWD_QUADS / 2)), 1.0F);
        }
    }
    frame_over_the_last();
}

/* The changed renderers of every drawn scene count together against the
 * cap, though neither scene's alone is over it: the frame is drawn whole. */
static void
test_more_changed_renderers_than_the_cap_over_two_scenes_draws_every_row(void) {
    TEST_ASSERT_TRUE(CROWD_QUADS <= RENDER_PARTIAL_CHANGES_MAX);
    move_crowds_up(CROWD_QUADS, RENDER_PARTIAL_CHANGES_MAX - CROWD_QUADS + 1);
    TEST_ASSERT_EQUAL_INT(SIZE, rows_the_last_frame_drew());
    assert_the_picture_is_the_whole_draw();
}

/* Exactly the cap changed, over two scenes: still a partial redraw. */
static void
test_as_many_changed_renderers_as_the_cap_over_two_scenes_redraws_only_their_rows(void) {
    move_crowds_up(CROWD_QUADS, RENDER_PARTIAL_CHANGES_MAX - CROWD_QUADS);
    const int rows = rows_the_last_frame_drew();
    TEST_ASSERT_GREATER_THAN_INT(0, rows);
    TEST_ASSERT_LESS_THAN_INT(SIZE, rows);
    assert_the_picture_is_the_whole_draw();
}

/* Across, in units from the centre: the pair's red at 0 and green at 4, and
 * the family's red at -2 and green at 2. */
static void
assert_the_pair_and_the_family(void) {
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(4.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(2.0F));
}

/* Bytes from the drawn list to the end of the lender's take it lies in. */
static size_t
drawn_list_room(void) {
    const uint8_t* list = (const uint8_t*)scene_drawn_instances();
    for (size_t i = 0; i < fx.lent_calls && i < LENT_TAKES_MAX; i++) {
        const uint8_t* end = fx.lent_takes[i].at + fx.lent_takes[i].size;
        if (list >= fx.lent_takes[i].at && list < end) {
            return (size_t)(end - list);
        }
    }
    return 0;
}

/* The one list the raster draws holds every drawn scene's renderers: it grows
 * when a scene joins after a frame, drops when one goes while the other
 * draws, and is made again for the next frame. A lender hands it out, so the
 * take the list lies in is room for every instance drawn. */
static void
test_the_drawn_list_follows_the_scenes_that_join_and_leave(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    show("test_pair");
    frame(16);
    assert_the_pair_alone();
    TEST_ASSERT_EQUAL_INT(2, render_context_main()->raster.instance_count);
    TEST_ASSERT_TRUE(drawn_list_room() >= 2 * sizeof(r3d_instance_t));
    for (int round = 0; round < 2; round++) {
        const entity_t family = load("test_family");
        frame(16);
        assert_the_pair_and_the_family();
        TEST_ASSERT_EQUAL_INT(4, render_context_main()->raster.instance_count);
        TEST_ASSERT_TRUE(drawn_list_room() >= 4 * sizeof(r3d_instance_t));
        scene_release(family);
        frame(16);
        assert_the_pair_alone();
        TEST_ASSERT_EQUAL_INT(2, render_context_main()->raster.instance_count);
        TEST_ASSERT_TRUE(drawn_list_room() >= 2 * sizeof(r3d_instance_t));
    }
}

/* No memory for the list: the frame is left blank and logged, nothing is
 * drawn into the picture, and the next frame that finds memory draws. */
static void
test_a_drawn_list_with_no_memory_leaves_the_frame_blank_and_the_next_draws(void) {
    fixture();
    (void)resolved(show("test_pair"));
    scene_fail_allocation_after = 0;
    frame(16);
    scene_fail_allocation_after = -1;
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(4.0F));
    frame(16);
    assert_the_pair_alone();
}

/* The same when a second scene's renderers outgrow a list already drawn. */
static void
test_a_drawn_list_that_cannot_grow_leaves_the_frame_blank_and_the_next_draws(void) {
    fixture();
    show("test_pair");
    frame(16);
    assert_the_pair_alone();
    const entity_t family = load("test_family");
    (void)resolved(family);
    scene_fail_allocation_after = 0;
    frame(16);
    scene_fail_allocation_after = -1;
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(-2.0F));
    frame(16);
    assert_the_pair_and_the_family();
    scene_release(family);
    frame(16);
    assert_the_pair_alone();
}

static void
test_unloading_the_active_scene_stops_drawing_and_leaves_the_other_alone(void) {
    fixture();
    entity_t pair = show("test_pair");
    entity_t solo = load("test_solo");
    TEST_ASSERT_TRUE(scene_has_active_camera());
    scene_release(pair);
    TEST_ASSERT_FALSE(scene_has_active_camera());
    TEST_ASSERT_TRUE(camera_activate(camera_first(solo)));
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), pixel(0.0F));
}

static void
test_activating_a_camera_the_scene_does_not_have_changes_nothing(void) {
    fixture();
    entity_t pair = show("test_pair");
    TEST_ASSERT_FALSE(camera_activate(entity_find(pair, name_hash("red")))); /* an entity, but not a camera */
    TEST_ASSERT_FALSE(camera_activate(entity_find(pair, name_hash("nothing"))));
    TEST_ASSERT_TRUE(scene_has_active_camera());
}

static void
test_the_active_camera_flies_its_path_by_the_time_the_shell_gives_it(void) {
    fixture();
    show("test_flight");
    frame(500);
    /* halfway: 2.5 units along x, so the quad is 2.5 units to the left */
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.5F));
    frame(250); /* 3.75 units along, the quad further left still */
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(-1.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-3.75F));
}

/* The shell draws in scene_render(), while the last frame is being sent, and
 * upscales in scene_compose(): time passes once, and the picture is the one
 * scene_compose() alone would have made. */
static void
test_a_frame_drawn_in_two_steps_is_the_frame_drawn_in_one(void) {
    fixture();
    show("test_flight");
    scene_render(500, 0, SIZE, SIZE);
    scene_compose(500, 0, &fx.target);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.5F));
    scene_render(250, 0, SIZE, SIZE);
    scene_compose(250, 0, &fx.target);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-3.75F));
}

static void
test_a_paused_scene_neither_advances_nor_draws_until_resumed(void) {
    fixture();
    show("test_flight");
    scene_set_paused(true);
    TEST_ASSERT_FALSE(scene_has_active_camera());
    frame(500);
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(-2.5F));
    scene_render(500, 0, SIZE, SIZE); /* the shell's overlapped half counts no time either */
    scene_set_paused(false);
    frame(500);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.5F)); /* the paused 500 ms did not count */
}

/* With time held the camera can still be moved about the frozen picture. */
static void
test_held_time_draws_every_frame_and_advances_no_clock(void) {
    fixture();
    const entity_t scene = show("test_flight");
    frame(500);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.5F));
    scene_hold_time(true);
    const entity_t camera = camera_first(scene);
    const transformf_t flown = transform_local(camera);
    transformf_t moved = flown;
    moved.position.x += 1.0F;
    transform_set_local(camera, moved);
    frame(250);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-3.5F));
    transform_set_local(camera, flown);
    scene_hold_time(false);
    frame(250); /* the held time did not count */
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-3.75F));
}

static void
test_a_scale_renders_smaller_and_the_picture_is_upscaled_to_the_target(void) {
    fixture();
    show("test_pair");
    render_context_set_scale(render_context_main(), 50);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(4.0F));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(-4.0F));
}

static void
test_the_stats_count_what_the_last_draw_kept(void) {
    fixture();
    entity_t scene = show("test_pair");
    frame(16);
    TEST_ASSERT_EQUAL_INT(4,
                          render_context_frame(render_context_main()).stats.triangles); /* two quads of two triangles */
    entity_set_enabled(entity_find(scene, name_hash("green")), false);
    frame(16);
    TEST_ASSERT_EQUAL_INT(2, render_context_frame(render_context_main()).stats.triangles);
}

/* An app leaving: nothing it loaded outlives it, and the raster's scratch
 * goes too. */
static void
test_leaving_the_app_unloads_every_scene_and_frees_the_scratch(void) {
    fixture();
    const size_t before = memory_free_bytes(MEMORY_APP);
    show("test_pair");
    load("test_solo");
    frame(16);
    TEST_ASSERT_TRUE(memory_free_bytes(MEMORY_APP) < before);
    scene_unload_all();
    TEST_ASSERT_FALSE(scene_has_active_camera());
    TEST_ASSERT_TRUE(memory_free_bytes(MEMORY_APP) == before);
}

/* The draw happens in scene_render(): it touches no framebuffer and leaves
 * the picture to scene_compose(), but the work is done. */
static void
test_scene_render_draws_into_scratch_and_leaves_the_framebuffer_alone(void) {
    fixture();
    show("test_pair");
    for (int i = 0; i < SIZE * SIZE; i++) {
        fx.pixels[i] = SENTINEL;
    }
    scene_render(16, 0, SIZE, SIZE);
    TEST_ASSERT_EQUAL_INT(4, render_context_frame(render_context_main()).stats.triangles);
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
    scene_compose(16, 0, &fx.target);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
}

/* Band mode has no framebuffer: the scene still draws, and the compose that
 * follows has nowhere to upscale to and writes nothing. */
static void
test_a_compose_with_no_framebuffer_writes_nothing(void) {
    fixture();
    show("test_pair");
    for (int i = 0; i < SIZE * SIZE; i++) {
        fx.pixels[i] = SENTINEL;
    }
    scene_render(16, 0, SIZE, SIZE);
    const scene_target_t none = {NULL, SIZE, SIZE, NULL, NULL};
    scene_compose(16, 0, &none);
    TEST_ASSERT_EQUAL_INT(4, render_context_frame(render_context_main()).stats.triangles);
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
    frame(16); /* and the next frame, with a framebuffer again, is whole */
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
}

static void
test_leaving_an_app_while_paused_lifts_the_pause(void) {
    fixture();
    show("test_pair");
    scene_set_paused(true);
    scene_unload_all();
    show("test_pair");
    TEST_ASSERT_TRUE(scene_has_active_camera());
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
}

static void
test_a_scene_with_two_cameras_is_seen_from_the_one_activated_by_name(void) {
    fixture();
    entity_t twin = load("test_twin");
    TEST_ASSERT_TRUE(camera_activate(entity_find(twin, name_hash("right"))));
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(CLEAR, pixel(0.0F)); /* the quad is 4 units left of this camera */
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-4.0F));
    TEST_ASSERT_TRUE(camera_activate(entity_find(twin, name_hash("left"))));
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
    TEST_ASSERT_TRUE(camera_activate(camera_first(twin))); /* the first */
    TEST_ASSERT_FALSE(camera_activate(entity_find(twin, name_hash("red"))));
}

static void
fly_at(float x) {
    transformf_t pose = transform_world(camera_active());
    transformf_set_position(&pose, (vec3f_t){x, 0, -CAMERA_DISTANCE});
    scene_set_view_pose(&pose);
}

static void
test_releasing_the_active_scene_ends_its_flight(void) {
    fixture();
    const entity_t pair = show("test_pair");
    fly_at(4);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(0.0F));
    scene_release(pair);
    show("test_solo");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), pixel(0.0F));
}

static void
test_flight_survives_a_camera_switch_within_its_scene_only(void) {
    fixture();
    const entity_t twin = show("test_twin");
    fly_at(2);
    TEST_ASSERT_TRUE(camera_activate(entity_find(twin, name_hash("right"))));
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.0F));
    show("test_solo");
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), pixel(0.0F));
}

static void
test_the_flight_camera_is_the_first_on_a_path_else_the_first(void) {
    fixture();
    entity_t still_then_flight = load("test_still_then_flight");
    TEST_ASSERT_EQUAL_UINT32(entity_find(still_then_flight, name_hash("visitor")).id,
                             camera_first(still_then_flight).id);
    TEST_ASSERT_EQUAL_UINT32(entity_find(still_then_flight, name_hash("camera")).id,
                             camera_flight(still_then_flight).id);
    entity_t twin = load("test_twin");
    TEST_ASSERT_EQUAL_UINT32(camera_first(twin).id, camera_flight(twin).id);
}

static void
test_a_camera_without_a_path_follows_its_entitys_transform(void) {
    fixture();
    entity_t pair = show("test_pair");
    transformf_t aside = transformf_identity();
    transformf_set_position(&aside, (vec3f_t){4, 0, -10});
    transform_set_local(entity_find(pair, name_hash("camera")), aside);
    frame(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x00FF00), pixel(0.0F)); /* the green quad is 4 units right of the origin */
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-4.0F));
}

static void
test_the_render_scale_changes_the_picture_and_a_larger_one_grows_the_scratch(void) {
    fixture();
    show("test_pair");
    render_context_set_scale(render_context_main(), 50);
    frame(16);
    const size_t small_free = memory_free_bytes(MEMORY_APP);
    uint16_t* half = malloc(sizeof(*half) * SIZE * SIZE);
    TEST_ASSERT_NOT_NULL(half);
    memcpy(half, fx.pixels, sizeof(*half) * SIZE * SIZE);
    render_context_set_scale(render_context_main(), 100);
    frame(16);
    TEST_ASSERT_TRUE(memory_free_bytes(MEMORY_APP) < small_free);
    TEST_ASSERT_TRUE(memcmp(half, fx.pixels, sizeof(*half) * SIZE * SIZE) != 0);
    free(half);
}

/* Three steps of the 64-pixel destination, and a model that prices a step by
 * its share of the pixels alone: 1000, 562 and 250 microseconds. */
static const resolution_step_t LADDER[3] = {{SIZE, SIZE}, {SIZE * 3 / 4, SIZE * 3 / 4}, {SIZE / 2, SIZE / 2}};
static const resolution_model_t PIXEL_MODEL = {.per_pixel_share_us = 1000.0F};

/* The frame as the predictor draws it: opting in afresh puts the predictor on
 * `first`, so the census is taken there, and the budget picks the step; with
 * no hold, a step that fits finer is taken on the first frame. */
static void
predicted_frame(int first, int32_t budget_us) {
    resolution_config_t config = resolution_config(LADDER, 3, 3, budget_us);
    config.up_hold_us = 0;
    render_context_set_dynamic_resolution(render_context_main(), &config, &PIXEL_MODEL, first);
    frame(0);
}

/* A draw is censused where the predictor stood and drawn where it chose, from
 * the list the census kept: finer (one step at a time), coarser or two steps
 * coarser, the picture and the stats are those of a draw at the chosen size
 * alone. */
static void
test_a_predicted_draw_is_the_fixed_draw_at_the_step_it_chose(void) {
    fixture();
    show("test_pair");

    const struct {
        int first;
        int32_t budget_us;
        int chosen;
    } cases[] = {{0, 700, 1}, {2, 700, 1}, {0, 300, 2}, {2, 2000, 1}, {1, 2000, 0}, {1, 300, 2}};

    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        predicted_frame(cases[i].first, cases[i].budget_us);
        const render_context_frame_t drawn = render_context_frame(render_context_main());
        TEST_ASSERT_EQUAL_INT(cases[i].chosen, drawn.step);
        TEST_ASSERT_EQUAL_INT(LADDER[cases[i].chosen].width, drawn.width);
        memcpy(fx.held, fx.pixels, sizeof(*fx.held) * SIZE * SIZE);

        render_context_set_dynamic_resolution(render_context_main(), NULL, NULL, 0);
        render_context_set_scale(render_context_main(), 100 * LADDER[cases[i].chosen].width / SIZE);
        render_context_forget(render_context_main()); /* drawn whole, not over the predicted picture */
        frame(0);
        const render_context_frame_t fixed = render_context_frame(render_context_main());
        TEST_ASSERT_EQUAL_INT(drawn.width, fixed.width);
        TEST_ASSERT_EQUAL_INT(fixed.stats.clusters, drawn.stats.clusters);
        TEST_ASSERT_EQUAL_INT(fixed.stats.triangles, drawn.stats.triangles);
        TEST_ASSERT_EQUAL_INT(4, drawn.stats.triangles);
        TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(0.0F));
        TEST_ASSERT_EQUAL_INT(0, memcmp(fx.held, fx.pixels, sizeof(*fx.held) * SIZE * SIZE));
    }
}

/* The finest step must fit without reallocating when the step changes. */
static void
test_the_scratch_is_the_finest_steps_raster_block(void) {
    fixture();
    entity_t scene = show("test_pair");
    r3d_instance_t* instances = fx.instances;
    for (int i = 0; i < INSTANCES_MAX; i++) {
        instances[i] = (r3d_instance_t){&columns(scene)->renderers[0].mesh, NULL, NULL, NULL, false};
    }
    const resolution_config_t config = resolution_config(LADDER, 3, 3, 2000);
    render_context_t* c = render_context_main();
    render_context_set_dynamic_resolution(c, &config, &PIXEL_MODEL, 2);
    const transformf_t camera_pose = transform_world(camera_first(scene));
    const render_view_t view = lens_view(camera_lens(camera_first(scene)), &camera_pose, (viewport_t){SIZE, SIZE, 0});
    const size_t before = memory_free_bytes(MEMORY_APP);
    TEST_ASSERT_TRUE(render_context_draw(c, instances, INSTANCES_MAX, &view, 0));
    const size_t taken = before - memory_free_bytes(MEMORY_APP);

    raster_t finest = c->raster;
    finest.width = LADDER[0].width;
    finest.height = LADDER[0].height;
    const size_t needed = raster_scratch_bytes(&finest) + RENDER_COMPOSE_AGAIN_ROW_BYTES;
    TEST_ASSERT_EQUAL_UINT(needed, c->scratch_bytes);
    TEST_ASSERT_TRUE(taken >= c->scratch_bytes);
}

static void
test_unloading_the_first_of_two_scenes_leaves_the_second_with_its_own_time(void) {
    fixture();
    entity_t pair = load("test_pair");
    entity_t flight = show("test_flight");
    frame(250);
    scene_release(pair);
    TEST_ASSERT_EQUAL_INT(1, loaded_count());
    TEST_ASSERT_EQUAL_PTR(columns(flight), loaded_at(0));
    frame(250);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.5F)); /* 500 ms of flight */
}

static void
test_a_loaded_scene_that_is_not_active_keeps_its_time(void) {
    fixture();
    entity_t flight = load("test_flight");
    show("test_pair");
    frame(500);
    TEST_ASSERT_TRUE(camera_activate(camera_first(flight)));
    render_context_set_scale(render_context_main(), 100);
    frame(0);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), pixel(-2.5F)); /* it flew while another was seen */
}

#ifndef DEVICE_BUILD

int
display_quarter_now(void) {
    return DISPLAY_PORTRAIT;
}

static void
expanded_fixture(void) {
    fixture();
    TEST_ASSERT_TRUE(gfx_init());
    show("test_pair");
    render_context_t* context = render_context_main();
    render_settings_t settings = *render_context_settings(context);
    settings.settle.frame_us = 0; /* The two compose paths must start from identical scene pixels. */
    render_context_set_settings(context, &settings);
    memory_free(fx.pixels);
    memory_free(fx.held);
    fx.pixels = memory_alloc(GFX_FRAMEBUFFER_BYTES, MEMORY_APP);
    fx.held = memory_alloc(GFX_FRAMEBUFFER_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.pixels);
    TEST_ASSERT_NOT_NULL(fx.held);
    gfx_set_frame_overlay(NULL);
}

static void
expanded_picture(void) {
    expanded_fixture();
    render_context_set_scale(render_context_main(), 50);
    scene_render(16, 0, GFX_WIDTH, GFX_HEIGHT);
    raster_t* raster = &render_context_main()->raster;
    raster_upscale(raster, fx.held, GFX_WIDTH, GFX_HEIGHT);
    const size_t before_half = memory_free_bytes(MEMORY_APP);
    const scene_target_t half = {gfx_framebuffer(), GFX_WIDTH, GFX_HEIGHT, gfx_half_picture(), NULL};
    TEST_ASSERT_NOT_NULL(half.half_pixels);
    TEST_ASSERT_TRUE(half.half_pixels != half.pixels);
    TEST_ASSERT_TRUE(scene_compose(16, 0, &half));
    gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    TEST_ASSERT_TRUE(gfx_frame_expanded());
    for (int y = 0; y < GFX_HEIGHT; y++) {
        gfx_read_panel_row(y, fx.pixels + (size_t)y * GFX_WIDTH);
    }
    TEST_ASSERT_EQUAL_INT(0, memcmp(fx.held, fx.pixels, GFX_FRAMEBUFFER_BYTES));
    TEST_ASSERT_EQUAL_HEX16(CLEAR, fx.pixels[0]);
    TEST_ASSERT_TRUE(fx.pixels[(GFX_HEIGHT / 2) * GFX_WIDTH + GFX_WIDTH / 2] != CLEAR);
    gfx_mode_exit();
    TEST_ASSERT_TRUE(memory_free_bytes(MEMORY_APP) == before_half);
}

static void
test_expanded_scene_in_separate_picture_matches_upscale(void) {
    expanded_picture();
}

/* Panel row `panel_row` of a frame whose half rows are all `line`: each side
 * of a pixel blends unless a seam in `across` or the panel edge is there. */
static void
check_scattered_seams(int panel_row, const gfx_color_t* line, const uint8_t* across, gfx_color_t* row) {
    enum { HALF_WIDTH = GFX_WIDTH / 2, NEIGHBOUR = RGB565_SCALE_UNIT / 4 };

    gfx_read_panel_row(panel_row, row);
    for (int x = 0; x < HALF_WIDTH; x++) {
        const bool left = x > 0 && !gfx_seam_at(across, x - 1);
        const bool right = x + 1 < HALF_WIDTH && !gfx_seam_at(across, x);
        TEST_ASSERT_EQUAL_HEX16(left ? rgb565be_blend(line[x], line[x - 1], NEIGHBOUR) : line[x], row[2 * x]);
        TEST_ASSERT_EQUAL_HEX16(right ? rgb565be_blend(line[x], line[x + 1], NEIGHBOUR) : line[x], row[(2 * x) + 1]);
    }
}

static void
test_blended_expand_blends_within_seams_and_doubles_across_them(void) {
    enum { HALF_WIDTH = GFX_WIDTH / 2, HALF_HEIGHT = GFX_HEIGHT / 2, NEIGHBOUR = RGB565_SCALE_UNIT / 4 };

    expanded_fixture();
    gfx_color_t* half = gfx_half_picture();
    uint8_t* seams = gfx_half_seams();
    TEST_ASSERT_NOT_NULL(seams);
    /* Every row alike, so only the horizontal blend shows; random colours, so
     * a quarter toward a neighbour never rounds back to the pixel itself. */
    srand(3);
    for (int x = 0; x < HALF_WIDTH; x++) {
        half[x] = (gfx_color_t)rand();
    }
    for (int y = 1; y < HALF_HEIGHT; y++) {
        memcpy(half + ((size_t)y * HALF_WIDTH), half, HALF_WIDTH * sizeof(*half));
    }
    gfx_color_t* row = malloc(sizeof(*row) * GFX_WIDTH);
    TEST_ASSERT_NOT_NULL(row);
    const gfx_color_t* line = half + HALF_WIDTH;

    memset(seams, 0, GFX_SEAM_BYTES(HALF_WIDTH, HALF_HEIGHT));
    gfx_expand_frame(true, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    gfx_read_panel_row(2, row);
    TEST_ASSERT_EQUAL_HEX16(line[0], row[0]);
    TEST_ASSERT_EQUAL_HEX16(line[HALF_WIDTH - 1], row[GFX_WIDTH - 1]);
    for (int x = 1; x + 1 < HALF_WIDTH; x++) {
        TEST_ASSERT_EQUAL_HEX16(rgb565be_blend(line[x], line[x - 1], NEIGHBOUR), row[2 * x]);
        TEST_ASSERT_EQUAL_HEX16(rgb565be_blend(line[x], line[x + 1], NEIGHBOUR), row[(2 * x) + 1]);
    }

    memset(seams, UINT8_MAX, GFX_SEAM_BYTES(HALF_WIDTH, HALF_HEIGHT));
    gfx_expand_frame(true, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    gfx_read_panel_row(2, row);
    for (int x = 0; x < GFX_WIDTH; x++) {
        TEST_ASSERT_EQUAL_HEX16(line[x / 2], row[x]);
    }

    /* Seams scattered, through a few seeds and both panel rows of half row 1. */
    for (unsigned seed = 7; seed < 10; seed++) {
        srand(seed);
        for (size_t i = 0; i < GFX_SEAM_BYTES(HALF_WIDTH, HALF_HEIGHT); i++) {
            seams[i] = (uint8_t)rand();
        }
        gfx_expand_frame(true, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
        check_scattered_seams(2, line, seams + GFX_SEAM_PITCH(HALF_WIDTH), row);
        check_scattered_seams(3, line, seams + GFX_SEAM_PITCH(HALF_WIDTH), row);
    }
    free(row);
}

/* The shell's composed framebuffer, as the app and its UI then paint it:
 * the next frame, nothing moved, still shows the scene. */
static void
test_a_framebuffer_painted_over_after_compose_shows_the_scene_next_frame(void) {
    expanded_fixture();
    render_context_set_scale(render_context_main(), 100);
    const size_t centre = ((size_t)(GFX_HEIGHT / 2) * GFX_WIDTH) + (GFX_WIDTH / 2);
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_FALSE(gfx_frame_expanded());
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), gfx_framebuffer()[centre]);
    gfx_framebuffer()[centre] = SENTINEL;
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0xFF0000), gfx_framebuffer()[centre]);
}

/* Where scene_ui_frame() draws its window. */
static const mu_Rect SCENE_UI_WINDOW = {11, 19, 200, 110};

/* One frame's UI over the shell's picture, a window or nothing, ended as
 * scene_shell.h says a UI that keeps the picture ends. */
static void
scene_ui_frame(bool window) {
    const input_t input = {0};
    ui_begin(&input);
    if (window) {
        mu_Context* ctx = ui_context();
        mu_begin_window_ex(ctx, "over scene", SCENE_UI_WINDOW,
                           MU_OPT_NOTITLE | MU_OPT_NORESIZE | MU_OPT_NOCLOSE | MU_OPT_NOFRAME);
        mu_draw_rect(ctx, SCENE_UI_WINDOW, ui_rgb(0xAABBCC));
        mu_end_window(ctx);
    }
    recti_t composed;
    if (!scene_shell_backdrop_ready(&composed)) {
        ui_end(UI_NO_BACKGROUND);
        return;
    }
    (void)ui_end_over_places(scene_shell_backdrop, &composed, recti_is_empty(composed) ? 0 : 1);
    scene_shell_keep_picture();
}

static void
kept_picture_fixture(void) {
    expanded_fixture();
    ui_init();
    render_context_t* context = render_context_main();
    render_settings_t settings = *render_context_settings(context);
    settings.partial_redraw = true;
    render_context_set_settings(context, &settings);
    render_context_set_scale(context, 100);
}

/* A UI ended over the picture keeps it: the next frame, nothing moved,
 * composes no row, leaving what was painted over it. One not ended so, or a
 * full redraw, has the next compose write every row again. */
static void
test_a_kept_picture_composes_only_what_changed(void) {
    kept_picture_fixture();
    const size_t beside = (size_t)(GFX_HEIGHT / 2) * GFX_WIDTH;
    scene_shell_render(16);
    scene_shell_compose(16);
    const gfx_color_t scene_beside = gfx_framebuffer()[beside];
    scene_ui_frame(false);

    scene_shell_render(16);
    scene_shell_compose(16);
    gfx_framebuffer()[beside] = SENTINEL; /* painted over, and kept */
    scene_ui_frame(false);
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, gfx_framebuffer()[beside]);

    /* Not ended over the picture: the next compose writes every row. */
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_EQUAL_HEX16(scene_beside, gfx_framebuffer()[beside]);

    /* Kept, then a full redraw: the next compose writes every row too. */
    scene_ui_frame(false);
    gfx_framebuffer()[beside] = SENTINEL;
    scene_shell_forget_picture();
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_EQUAL_HEX16(scene_beside, gfx_framebuffer()[beside]);
}

/* A UI that went comes off a kept picture, even on a frame whose camera
 * composed nothing: the rows an earlier compose wrote are not this frame's. */
static void
test_a_ui_gone_over_a_frame_that_composed_nothing_comes_off(void) {
    kept_picture_fixture();
    const size_t inside = ((size_t)(SCENE_UI_WINDOW.y + 1) * GFX_WIDTH) + (size_t)SCENE_UI_WINDOW.x + 1;
    scene_shell_render(16);
    scene_shell_compose(16);
    const gfx_color_t scene_inside = gfx_framebuffer()[inside];
    scene_ui_frame(true);
    TEST_ASSERT_NOT_EQUAL(scene_inside, gfx_framebuffer()[inside]);

    entity_t scene = loaded_root(0);
    entity_set_enabled(entity_find(scene, name_hash("red")), false);
    entity_set_enabled(entity_find(scene, name_hash("green")), false);
    scene_shell_render(16);
    scene_shell_compose(16);
    scene_ui_frame(false);
    TEST_ASSERT_EQUAL_HEX16(scene_inside, gfx_framebuffer()[inside]);
}

/* A half picture is not painted over by the UI: the next frame, nothing
 * moved, composes no row. */
static void
test_a_still_half_picture_composes_no_row(void) {
    kept_picture_fixture();
    render_context_set_scale(render_context_main(), 50);
    scene_shell_render(16);
    TEST_ASSERT_TRUE(scene_shell_compose_drawn());
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_TRUE(gfx_frame_expanded());
    const render_context_frame_t frame = render_context_frame(render_context_main());
    TEST_ASSERT_EQUAL_INT(frame.rows_first, frame.rows_end);
}

/* A scene torn down after its compose leaves nothing to compose again from. */
static void
test_a_dropped_picture_cannot_be_composed_again(void) {
    kept_picture_fixture();
    render_context_t* context = render_context_main();
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_TRUE(render_context_can_compose_again(context, gfx_framebuffer()));
    render_context_forget(context);
    TEST_ASSERT_FALSE(render_context_can_compose_again(context, gfx_framebuffer()));
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_TRUE(render_context_can_compose_again(context, gfx_framebuffer()));
    render_context_drop_scratch(context);
    TEST_ASSERT_FALSE(render_context_can_compose_again(context, gfx_framebuffer()));
}

/* An expanded frame marks its rects dirty, not the rows between them. */
static void
test_an_expanded_frame_marks_only_its_rects(void) {
    expanded_fixture();
    TEST_ASSERT_NOT_NULL(gfx_half_picture());
    gfx_present_begin();
    gfx_present_wait();
    TEST_ASSERT_FALSE(gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT));
    const int side = GFX_DIRTY_STRIP_HEIGHT;
    const recti_t corners[] = {{0, 0, side, side}, {GFX_WIDTH - side, 0, side, side}};
    gfx_expand_frame(false, corners, 2);
    TEST_ASSERT_TRUE(gfx_region_dirty(0, 0, 1, 1));
    TEST_ASSERT_TRUE(gfx_region_dirty(GFX_WIDTH - 1, 0, 1, 1));
    TEST_ASSERT_FALSE(gfx_region_dirty(GFX_WIDTH / 2, 0, 1, 1));
    TEST_ASSERT_FALSE(gfx_region_dirty(0, GFX_HEIGHT - 1, 1, 1));
}

static void
test_expanded_frame_lifecycle_and_raw_draw_guard(void) {
    expanded_fixture();
    gfx_color_t* half = gfx_half_picture();
    half[0] = 0x1234;
    gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    TEST_ASSERT_TRUE(gfx_frame_expanded());
    TEST_ASSERT_TRUE(gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT));
    const unsigned trips = gfx_fb_guard_trips_for_test();
    TEST_ASSERT_NULL(gfx_framebuffer());
    TEST_ASSERT_EQUAL_UINT(trips + 1, gfx_fb_guard_trips_for_test());
    draw_pixel(0, 0, 0x5678);
    TEST_ASSERT_EQUAL_UINT(trips + 2, gfx_fb_guard_trips_for_test());
    TEST_ASSERT_EQUAL_HEX16(0x1234, half[0]);
    gfx_present_begin();
    TEST_ASSERT_TRUE(gfx_frame_expanded());
    gfx_present_wait();
    TEST_ASSERT_FALSE(gfx_frame_expanded());
    gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    gfx_mode_exit();
    TEST_ASSERT_FALSE(gfx_frame_expanded());
    TEST_ASSERT_NOT_NULL(gfx_half_picture());
    gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    gfx_reset_for_test();
    TEST_ASSERT_FALSE(gfx_frame_expanded());
    TEST_ASSERT_TRUE(gfx_init());
    const gfx_mode_request_t bands = {.layout = GFX_LAYOUT_BANDS};
    gfx_mode_enter(&bands);
    TEST_ASSERT_NULL(gfx_half_picture());
}

static void
test_failed_half_allocation_keeps_full_upscale_unexpanded(void) {
    expanded_fixture();
    render_context_set_scale(render_context_main(), 50);
    scene_shell_render(16);
    raster_upscale(&render_context_main()->raster, fx.held, GFX_WIDTH, GFX_HEIGHT);
    gfx_color_t* full = gfx_framebuffer();
    void* pressure = memory_alloc(memory_largest_block(MEMORY_PSRAM), MEMORY_PSRAM);
    const size_t remaining = memory_largest_block(MEMORY_PSRAM);
    gfx_color_t* half = gfx_half_picture();
    scene_shell_compose(16);
    memory_free(pressure);
    TEST_ASSERT_TRUE(remaining < sizeof(gfx_color_t) * (GFX_WIDTH / 2) * (GFX_HEIGHT / 2));
    TEST_ASSERT_NULL(half);
    TEST_ASSERT_FALSE(gfx_frame_expanded());
    TEST_ASSERT_TRUE(gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT));
    TEST_ASSERT_EQUAL_INT(0, memcmp(fx.held, full, GFX_FRAMEBUFFER_BYTES));
}

/* The panel doubles the half picture's rows, whatever height was drawn: a
 * height that divides the half repeats every row alike, an uneven one
 * through the row map. */
static void
check_half_composed(render_context_t* c, int quarter, const scene_target_t* target) {
    TEST_ASSERT_TRUE(raster_fits_half_picture(&c->raster));
    raster_upscale(&c->raster, fx.held, GFX_WIDTH / 2, GFX_HEIGHT / 2);
    TEST_ASSERT_TRUE(scene_compose(0, quarter, target));
    gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    for (int y = 0; y < GFX_HEIGHT; y++) {
        gfx_read_panel_row(y, fx.pixels + (size_t)y * GFX_WIDTH);
        for (int x = 0; x < GFX_WIDTH; x++) {
            TEST_ASSERT_EQUAL_HEX16(fx.held[(y / 2) * (GFX_WIDTH / 2) + x / 2], fx.pixels[y * GFX_WIDTH + x]);
        }
    }
}

static void
test_camera_present_composes_half_picture_at_any_height(void) {
    expanded_fixture();
    render_context_t* c = render_context_main();
    render_context_set_scale(c, RENDER_CONTEXT_DEFAULT_SCALE_PERCENT);
    TEST_ASSERT_TRUE(camera_set_present(entity_find(loaded_root(0), name_hash("camera")), CAMERA_PRESENT_SCANLINE));
    const scene_target_t target = {gfx_framebuffer(), GFX_WIDTH, GFX_HEIGHT, gfx_half_picture(), NULL};
    TEST_ASSERT_NOT_NULL(target.half_pixels);
    for (int quarter = 0; quarter <= 1; quarter++) {
        scene_render(0, quarter, GFX_WIDTH, GFX_HEIGHT);
        TEST_ASSERT_EQUAL_INT(GFX_WIDTH / 2, c->raster.width);
        TEST_ASSERT_EQUAL_INT(GFX_HEIGHT / 4, c->raster.height);
        check_half_composed(c, quarter, &target);
    }
    const resolution_step_t uneven = {GFX_WIDTH / 2, 179};
    const resolution_config_t one = resolution_config(&uneven, 1, 1, INT32_MAX);
    render_context_set_dynamic_resolution(c, &one, NULL, 0);
    scene_render(0, 0, GFX_WIDTH, GFX_HEIGHT);
    TEST_ASSERT_EQUAL_INT(uneven.height / 2, c->raster.height);
    TEST_ASSERT_NOT_EQUAL(0, (GFX_HEIGHT / 2) % c->raster.height);
    check_half_composed(c, 0, &target);
}

static void
assert_composed_scanlines(render_context_t* context, int quarter, camera_present_t present) {
    scene_render(0, quarter, GFX_WIDTH, GFX_HEIGHT);
    raster_t* raster = &context->raster;
    memset(raster_depth(raster), 0, sizeof(uint16_t) * raster->width * raster->height);
    const scene_target_t target = {gfx_framebuffer(), GFX_WIDTH, GFX_HEIGHT, gfx_half_picture(), NULL};
    const bool half = scene_compose(0, quarter, &target);
    const resolution_step_t size = raster_compose_size(raster);
    const int run = size.height / raster->height;
    TEST_ASSERT_EQUAL_INT(0, run % 2);
    const uint16_t* pixels = half ? target.half_pixels : target.pixels;
    const uint16_t bright = pixels[0];
    TEST_ASSERT_EQUAL_HEX16(raster->clear, bright);
    for (int y = 0; y < size.height; y++) {
        const bool dark = y % run >= run / 2;
        for (int x = 0; x < size.width; x++) {
            const uint16_t pixel = pixels[y * size.width + x];
            if (present == CAMERA_PRESENT_SCANLINE && dark) {
                TEST_ASSERT_TRUE(rgb565_swap(pixel) < rgb565_swap(bright));
                TEST_ASSERT_EQUAL_HEX16(rgb565be_scale(bright, UPSCALE_SCANLINE_KEEP), pixel);
            } else {
                TEST_ASSERT_EQUAL_HEX16(bright, pixel);
            }
        }
    }
}

static void
test_camera_present_scanline_and_double_compose_both_quarters(void) {
    expanded_fixture();
    render_context_t* context = render_context_main();
    render_context_set_scale(context, RENDER_CONTEXT_DEFAULT_SCALE_PERCENT);
    for (int quarter = 0; quarter <= 1; quarter++) {
        for (camera_present_t present = CAMERA_PRESENT_SCANLINE; present <= CAMERA_PRESENT_DOUBLE; present++) {
            TEST_ASSERT_TRUE(camera_set_present(entity_find(loaded_root(0), name_hash("camera")), present));
            assert_composed_scanlines(context, quarter, present);
        }
    }
}

static void
test_camera_present_default_setter_and_dynamic_size(void) {
    expanded_fixture();
    entity_t scene = loaded_root(0);
    const entity_t camera = entity_find(scene, name_hash("camera"));
    TEST_ASSERT_EQUAL_INT(CAMERA_PRESENT_NEAREST, camera_lens(camera_first(scene))->present);
    TEST_ASSERT_FALSE(camera_set_present(entity_find(scene, name_hash("red")), CAMERA_PRESENT_SCANLINE));
    TEST_ASSERT_FALSE(camera_set_present(ENTITY_NONE, CAMERA_PRESENT_SCANLINE));
    TEST_ASSERT_TRUE(camera_set_present(camera, CAMERA_PRESENT_SCANLINE));
    assert_composed_scanlines(render_context_main(), 0, CAMERA_PRESENT_SCANLINE);
    const resolution_step_t step = {GFX_WIDTH, GFX_HEIGHT};
    const resolution_config_t config = resolution_config(&step, 1, 1, INT32_MAX);
    render_context_set_dynamic_resolution(render_context_main(), &config, NULL, 0);
    assert_composed_scanlines(render_context_main(), 0, CAMERA_PRESENT_SCANLINE);
}

/* The main context's small fill reaches a scene's draw: the smooth default
 * keeps the picture, and each fast style draws its own. */
static void
test_render_settings_small_fill_changes_scene_pixels(void) {
    expanded_fixture();
    entity_t scene = loaded_root(0);
    static const uint8_t colors[QUAD_VERTICES][3] = {{32, 80, 96}, {128, 112, 48}, {224, 160, 144}, {48, 96, 80}};
    for (int i = 0; i < columns(scene)->renderer_count; i++) {
        columns(scene)->renderers[i].mesh.colors = colors;
    }
    render_context_t* context = render_context_main();
    scene_render(0, 0, SIZE, SIZE);
    memcpy(fx.held, raster_color(&context->raster), SIZE * SIZE * sizeof(*fx.held));
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    settings.small_fill = SMALL_FILL_SMOOTH;
    render_context_set_settings(context, &settings);
    scene_render(0, 0, SIZE, SIZE);
    TEST_ASSERT_EQUAL_MEMORY(fx.held, raster_color(&context->raster), SIZE * SIZE * sizeof(*fx.held));
    uint32_t checksums[SMALL_FILL_STYLE_COUNT];
    for (int style = SMALL_FILL_FLAT; style < SMALL_FILL_STYLE_COUNT; style++) {
        settings.small_fill = (render_small_fill_settings_t){SMALL_FILL_CEILING_FAST, 0, style};
        render_context_set_settings(context, &settings);
        scene_render(0, 0, SIZE, SIZE);
        checksums[style] = crc32_update(0, raster_color(&context->raster), SIZE * SIZE * sizeof(uint16_t));
        for (int previous = SMALL_FILL_FLAT; previous < style; previous++) {
            TEST_ASSERT_NOT_EQUAL(checksums[previous], checksums[style]);
        }
    }
}

/* A camera's on/off lens flag at the lens_t byte FIELD: off by default, and SET refuses a
 * non-camera and no entity without turning it on. Returns the scene's camera. */
static entity_t
camera_flag_off_by_default(bool (*set)(entity_t, bool), size_t field) {
    expanded_fixture();
    entity_t scene = loaded_root(0);
    const entity_t camera = entity_find(scene, name_hash("camera"));
    const bool* flag = (const bool*)((const char*)camera_lens(camera) + field);
    TEST_ASSERT_FALSE(*flag);
    TEST_ASSERT_FALSE(set(entity_find(scene, name_hash("red")), true));
    TEST_ASSERT_FALSE(set(ENTITY_NONE, true));
    TEST_ASSERT_FALSE(*flag);
    return camera;
}

/* Off by default; a camera that skips hidden clusters draws the same pixels. */
static void
test_camera_skip_hidden_setter_changes_no_pixel(void) {
    const entity_t camera = camera_flag_off_by_default(camera_set_skip_hidden, offsetof(lens_t, skip_hidden));
    render_context_t* context = render_context_main();
    scene_render(0, 0, SIZE, SIZE);
    memcpy(fx.held, raster_color(&context->raster), SIZE * SIZE * sizeof(*fx.held));
    TEST_ASSERT_TRUE(camera_set_skip_hidden(camera, true));
    TEST_ASSERT_TRUE(camera_lens(camera)->skip_hidden);
    scene_render(0, 0, SIZE, SIZE);
    TEST_ASSERT_EQUAL_MEMORY(fx.held, raster_color(&context->raster), SIZE * SIZE * sizeof(*fx.held));
}

static void
test_non_half_compose_upscales_to_the_full_destination(void) {
    expanded_fixture();
    render_context_set_scale(render_context_main(), 75);
    scene_render(16, 0, GFX_WIDTH, GFX_HEIGHT);
    render_context_t* context = render_context_main();
    raster_upscale(&context->raster, fx.held, GFX_WIDTH, GFX_HEIGHT);
    const scene_target_t target = {gfx_framebuffer(), GFX_WIDTH, GFX_HEIGHT, gfx_half_picture(), NULL};
    target.half_pixels[0] = SENTINEL;
    TEST_ASSERT_FALSE(scene_compose(16, 0, &target));
    TEST_ASSERT_EQUAL_HEX16(SENTINEL, target.half_pixels[0]);
    TEST_ASSERT_FALSE(gfx_frame_expanded());
    TEST_ASSERT_EQUAL_INT(0, memcmp(fx.held, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES));
}

static void
build_expanded_ui(ui_text_style_t style) {
    ui_set_text_style(style);
    const input_t input = {0};
    ui_begin(&input);
    mu_Context* ctx = ui_context();
    mu_begin_window_ex(ctx, "expanded", mu_rect(11, 19, 200, 110),
                       MU_OPT_NOTITLE | MU_OPT_NORESIZE | MU_OPT_NOCLOSE | MU_OPT_NOFRAME);
    mu_draw_rect(ctx, mu_rect(13, 28, 197, 67), ui_rgb(0xAABBCC));
    mu_draw_text(ctx, NULL, "strip replay", -1, mu_vec2(17, 53), ui_rgb(0xFFBB00));
    mu_end_window(ctx);
    ui_end(UI_NO_BACKGROUND);
}

static void
clip_overlay(int row0, int row1) {
    const recti_t actual = gfx_clip();
    const recti_t expected = GFX_SCREEN_RECT;
    TEST_ASSERT_EQUAL_MEMORY(&expected, &actual, sizeof actual);
    draw_set_clip(0, row0, GFX_WIDTH, row1 - row0);
    draw_rect(0, row0, GFX_WIDTH, row1 - row0, UINT16_MAX);
}

static void
test_expanded_overlay_resets_and_restores_clip(void) {
    expanded_fixture();
    TEST_ASSERT_NOT_NULL(gfx_half_picture());
    gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    const recti_t narrow = {GFX_WIDTH / 4, GFX_HEIGHT / 4, GFX_WIDTH / 4, GFX_HEIGHT / 4};
    draw_set_clip(narrow.x, narrow.y, narrow.w, narrow.h);
    gfx_set_frame_overlay(clip_overlay);
    for (int y = 0; y < GFX_HEIGHT; y++) {
        gfx_read_panel_row(y, fx.pixels + (size_t)y * GFX_WIDTH);
        const recti_t actual = gfx_clip();
        TEST_ASSERT_EQUAL_MEMORY(&narrow, &actual, sizeof actual);
        for (int x = 0; x < GFX_WIDTH; x++) {
            TEST_ASSERT_EQUAL_HEX16(UINT16_MAX, fx.pixels[y * GFX_WIDTH + x]);
        }
    }
    gfx_set_frame_overlay(NULL);
}

/* A box inside one strip with even edges, and a half-picture pattern step. */
#define EXPAND_BOX_X        100
#define EXPAND_BOX_Y        (GFX_DIRTY_STRIP_HEIGHT + 6)
#define EXPAND_BOX_W        40
#define EXPAND_BOX_H        24
#define EXPAND_PATTERN_STEP 37U

/* An overlay rect across the box's left edge, in the strip both expands cover. */
static void
box_edge_overlay(int row0, int row1) {
    draw_rect(EXPAND_BOX_X - (EXPAND_BOX_W / 2), row0, EXPAND_BOX_W, row1 - row0, UINT16_MAX);
}

/* A box expanded alone, nearest and blended, overlay and all, is the same
 * pixels as those columns of its rows expanded whole. */
static void
test_an_expanded_box_matches_its_columns_of_whole_rows(void) {
    expanded_fixture();
    gfx_color_t* const half = gfx_half_picture();
    TEST_ASSERT_NOT_NULL(half);
    for (size_t i = 0; i < (size_t)(GFX_WIDTH / 2) * (GFX_HEIGHT / 2); i++) {
        half[i] = (gfx_color_t)(i * EXPAND_PATTERN_STEP);
    }
    memset(gfx_half_seams(), 0, GFX_SEAM_BYTES(GFX_WIDTH / 2, GFX_HEIGHT / 2));
    const recti_t box = {EXPAND_BOX_X, EXPAND_BOX_Y, EXPAND_BOX_W, EXPAND_BOX_H};
    gfx_set_frame_overlay(box_edge_overlay);
    for (int blended = 0; blended < 2; blended++) {
        gfx_expand_frame(blended != 0, NULL, 0);
        expand_rows(box.y, recti_bottom(box), fx.held);
        expand_box(box, fx.pixels);
        for (int r = 0; r < box.h; r++) {
            TEST_ASSERT_EQUAL_HEX16_ARRAY(fx.held + ((size_t)r * GFX_WIDTH) + box.x, fx.pixels + ((size_t)r * box.w),
                                          box.w);
        }
        clear_expanded_frame(false);
    }
    gfx_set_frame_overlay(NULL);
}

static void
test_ui_replay_over_expanded_scene_matches_full_frame(void) {
    expanded_picture();
    for (int style = UI_TEXT_PLAIN; style <= UI_TEXT_SHADOWED; style++) {
        for (int quarter = 0; quarter < 4; quarter++) {
            raster_upscale(&render_context_main()->raster, gfx_framebuffer(), GFX_WIDTH, GFX_HEIGHT);
            ui_init();
            ui_set_transform(ui_transform_quarter_turn(quarter, GFX_WIDTH, GFX_HEIGHT));
            build_expanded_ui((ui_text_style_t)style);
            memcpy(fx.held, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
            scene_render(0, 0, GFX_WIDTH, GFX_HEIGHT);
            const scene_target_t half = {gfx_framebuffer(), GFX_WIDTH, GFX_HEIGHT, gfx_half_picture(), NULL};
            TEST_ASSERT_TRUE(scene_compose(0, 0, &half));
            gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
            gfx_set_frame_overlay(ui_replay_band);
            const unsigned trips = gfx_fb_guard_trips_for_test();
            ui_init();
            ui_set_transform(ui_transform_quarter_turn(quarter, GFX_WIDTH, GFX_HEIGHT));
            build_expanded_ui((ui_text_style_t)style);
            for (int y = 0; y < GFX_HEIGHT; y++) {
                gfx_read_panel_row(y, fx.pixels + (size_t)y * GFX_WIDTH);
            }
            TEST_ASSERT_EQUAL_UINT(trips, gfx_fb_guard_trips_for_test());
            TEST_ASSERT_EQUAL_INT(0, memcmp(fx.held, fx.pixels, GFX_FRAMEBUFFER_BYTES));
            gfx_present();
        }
    }
}

static void
test_shell_expanded_pass_replays_build_mark_without_raw_writes(void) {
    expanded_fixture();
    ui_init();
    shell_frame_init("1234567");
    gfx_set_frame_overlay(shell_frame_overlay);
    render_context_set_scale(render_context_main(), 50);
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_TRUE(gfx_frame_expanded());
    const unsigned trips = gfx_fb_guard_trips_for_test();
    build_expanded_ui(UI_TEXT_OUTLINED);
    shell_frame_extras();
    for (int y = 0; y < GFX_HEIGHT; y++) {
        gfx_read_panel_row(y, fx.pixels + (size_t)y * GFX_WIDTH);
    }
    TEST_ASSERT_EQUAL_UINT(trips, gfx_fb_guard_trips_for_test());
    gfx_set_frame_overlay(ui_replay_band);
    for (int y = 0; y < GFX_HEIGHT; y++) {
        gfx_read_panel_row(y, fx.held + (size_t)y * GFX_WIDTH);
    }
    TEST_ASSERT_TRUE(memcmp(fx.held, fx.pixels, GFX_FRAMEBUFFER_BYTES) != 0);
    gfx_present();
}

static void
test_paused_or_empty_expanded_scene_retains_its_picture(void) {
    expanded_picture();
    gfx_present();
    /* Empty first: a paused pass before it would already have cleared the
     * rows (test_a_paused_expanded_scene_marks_nothing covers that one). */
    for (int pause = 0; pause <= 1; pause++) {
        scene_set_paused(pause != 0);
        if (!pause) {
            entity_t scene = loaded_root(0);
            entity_set_enabled(entity_find(scene, name_hash("red")), false);
            entity_set_enabled(entity_find(scene, name_hash("green")), false);
        }
        scene_shell_render(16);
        scene_shell_compose(16);
        TEST_ASSERT_TRUE(gfx_frame_expanded());
        TEST_ASSERT_FALSE(gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT)); /* nothing composed, nothing to send */
        for (int y = 0; y < GFX_HEIGHT; y++) {
            gfx_read_panel_row(y, fx.pixels + (size_t)y * GFX_WIDTH);
        }
        TEST_ASSERT_EQUAL_INT(0, memcmp(fx.held, fx.pixels, GFX_FRAMEBUFFER_BYTES));
        gfx_present();
    }
    scene_set_paused(false);
    const scene_target_t full = {gfx_framebuffer(), GFX_WIDTH, GFX_HEIGHT, NULL, NULL};
    TEST_ASSERT_FALSE(scene_compose(16, 0, &full));
    const scene_target_t half = {full.pixels, GFX_WIDTH, GFX_HEIGHT, gfx_half_picture(), NULL};
    TEST_ASSERT_FALSE(scene_compose(16, 0, &half));
    entity_t scene = loaded_root(0);
    entity_set_enabled(entity_find(scene, name_hash("red")), true);
    TEST_ASSERT_TRUE(scene_compose(16, 0, &half));
    scene_release(scene);
    TEST_ASSERT_FALSE(scene_compose(16, 0, &half));
}

/* A paused expanded scene composes nothing, so its frame marks nothing: the
 * panel keeps the picture and only what paints over it is sent. */
static void
test_a_paused_expanded_scene_marks_nothing(void) {
    expanded_picture();
    gfx_present();
    scene_set_paused(true);
    scene_shell_render(16);
    scene_shell_compose(16);
    TEST_ASSERT_TRUE(gfx_frame_expanded());
    TEST_ASSERT_FALSE(gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT));
    gfx_present();
}

static void
test_expanded_frame_without_ui_does_not_replay_the_previous_hud(void) {
    expanded_picture();
    scene_render(0, 0, GFX_WIDTH, GFX_HEIGHT);
    const scene_target_t half = {gfx_framebuffer(), GFX_WIDTH, GFX_HEIGHT, gfx_half_picture(), NULL};
    TEST_ASSERT_TRUE(scene_compose(0, 0, &half));
    gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    gfx_set_frame_overlay(ui_replay_band);
    ui_init();
    build_expanded_ui(UI_TEXT_OUTLINED);
    gfx_present();
    scene_render(0, 0, GFX_WIDTH, GFX_HEIGHT);
    ui_clear_band_overlay();
    TEST_ASSERT_TRUE(scene_compose(0, 0, &half));
    gfx_expand_frame(false, &(recti_t){0, 0, GFX_WIDTH, GFX_HEIGHT}, 1);
    for (int y = 0; y < GFX_HEIGHT; y++) {
        gfx_read_panel_row(y, fx.pixels + (size_t)y * GFX_WIDTH);
    }
    TEST_ASSERT_EQUAL_INT(0, memcmp(fx.held, fx.pixels, GFX_FRAMEBUFFER_BYTES));
}

#endif

static void
test_camera_aliases_advance_independently(void) {
    fixture();
    entity_t scene = load("test_aliases");
    const entity_t left = entity_find(scene, name_hash("camera")), right = entity_find(scene, name_hash("right"));
    TEST_ASSERT_TRUE(animator_set_speed(left, ANIMATOR_CURRENT, 0.5F));
    scene_animation_step(columns(scene), 400);
    TEST_ASSERT_EQUAL_FLOAT(1.0F, columns(scene)->locals[row_of(left)].position.x);
    TEST_ASSERT_EQUAL_FLOAT(2.0F, columns(scene)->locals[row_of(right)].position.x);
}

static void
test_camera_animator_api_controls_clip_time(void) {
    fixture();
    entity_t scene = load("test_flight");
    const entity_t camera = entity_find(scene, name_hash("camera"));
    TEST_ASSERT_EQUAL_INT(1, animator_clip_count(camera));
    TEST_ASSERT_EQUAL_STRING("flight", animator_clip_name(camera, 0));
    TEST_ASSERT_FALSE(animator_play(camera, 0, 100));
    TEST_ASSERT_TRUE(animator_play(camera, 0, 0));
    TEST_ASSERT_TRUE(animator_set_speed(camera, ANIMATOR_CURRENT, 0.5F));
    scene_animation_step(columns(scene), 1000);
    TEST_ASSERT_EQUAL_FLOAT(2.5F, transform_local(camera).position.x);
    TEST_ASSERT_TRUE(animator_set_paused(camera, ANIMATOR_CURRENT, true));
    scene_animation_step(columns(scene), 1000);
    TEST_ASSERT_EQUAL_FLOAT(2.5F, transform_local(camera).position.x);
    TEST_ASSERT_FALSE(animator_play(camera, 1, 0));
}

static entity_t
rig_fixture(const char* skin_id, const char* paired_skin) {
    fixture();
    entity_t scene = show("test_pair");
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    settings.anim.mid_every = settings.anim.far_every = RENDER_ANIM_EVERY_MIN;
    render_context_set_settings(render_context_main(), &settings);
    const entity_t entity = entity_find(scene, name_hash("red"));
    const int renderer = scene_renderer_index(columns(scene), row_of(entity));
    TEST_ASSERT_EQUAL_INT(ASSET_OK,
                          r3d_lit_mesh_open(&fx.pack, "rig.mesh", &columns(scene)->renderers[renderer].mesh, NULL));
    static const char* const clips[] = {"rig.move", "rig.move"};
    TEST_ASSERT_TRUE(animator_set_clips(entity, "rig", clips, 2, NULL));
    TEST_ASSERT_TRUE(animator_play(entity, 0, 0));
    TEST_ASSERT_TRUE(renderer_set_skin(entity, skin_id, NULL));
    const entity_t green = entity_find(scene, name_hash("green"));
    entity_set_enabled(green, paired_skin != NULL);
    if (paired_skin != NULL) {
        TEST_ASSERT_TRUE(animator_set_clips(green, "rig", clips, 2, NULL));
        TEST_ASSERT_TRUE(animator_play(green, 0, 0));
        TEST_ASSERT_TRUE(renderer_set_skin(green, paired_skin, NULL));
    }
    return scene;
}

static void
test_mesh_reader_refuses_overlapping_cluster_vertices(void) {
    fixture();
    asset_view_t entry;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&fx.pack, "rig.mesh", R3D_LIT_MESH_ASSET, &entry));
    r3d_lit_mesh_t mesh;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&entry, &mesh));
    TEST_ASSERT_EQUAL_INT(mesh.clusters[0].vertex_count, mesh.clusters[1].vertex_first);
    r3d_lit_cluster_t* clusters = (r3d_lit_cluster_t*)(uintptr_t)mesh.clusters;
    clusters[0].vertex_count++;
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_from_asset(&entry, &mesh));
    TEST_ASSERT_NULL(mesh.positions);
    clusters[0].vertex_count--;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&entry, &mesh));
}

static void
test_mesh_reader_requires_complete_cluster_coverage(void) {
    fixture();
    asset_view_t entry;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&fx.pack, "rig.mesh", R3D_LIT_MESH_ASSET, &entry));
    r3d_lit_mesh_t mesh;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&entry, &mesh));
    r3d_lit_cluster_t* clusters = (r3d_lit_cluster_t*)(uintptr_t)mesh.clusters;
    const int last = mesh.cluster_count - 1;
    for (int c = 0; c <= last; c++) {
        const r3d_lit_cluster_t saved = clusters[c];
        clusters[c].triangle_count = 0;
        clusters[c].vertex_count--;
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_from_asset(&entry, &mesh));
        TEST_ASSERT_NULL(mesh.positions);
        clusters[c] = saved;
        TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&entry, &mesh));
    }
    TEST_ASSERT_EQUAL_INT(0, mesh.clusters[0].vertex_first);
    TEST_ASSERT_EQUAL_INT(mesh.vertex_count, clusters[last].vertex_first + clusters[last].vertex_count);
}

static void
test_mesh_reader_accepts_only_positive_int_scales(void) {
    fixture();
    asset_view_t entry;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&fx.pack, "rig.mesh", R3D_LIT_MESH_ASSET, &entry));
    uint8_t* bytes = (uint8_t*)(uintptr_t)entry.data;
    r3d_lit_mesh_t mesh;
    test_pack_put32(bytes + MESH_SCALE_AT, INT_MAX);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&entry, &mesh));
    TEST_ASSERT_EQUAL_INT(INT_MAX, mesh.position_scale);
    test_pack_put32(bytes + MESH_SCALE_AT, (uint32_t)INT_MAX + 1U);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_from_asset(&entry, &mesh));
    TEST_ASSERT_NULL(mesh.positions);
}

/* A red quad, double-sided, with green back colours after its nodes: an
 * entry of QUAD_BYTES and its four back colours. */
enum { BACK_COLOURS_WORD = 11, QUAD_BACK_BYTES = QUAD_BYTES + (QUAD_VERTICES * 3) };

static void
make_back_quad(uint8_t* entry) {
    memset(entry, 0, QUAD_BACK_BYTES);
    make_quad_entry(entry, UINT8_MAX, 0, 0, 1);
    for (int v = 0; v < QUAD_VERTICES; v++) {
        entry[QUAD_BYTES + (v * 3) + 1] = UINT8_MAX;
    }
    test_pack_put32(entry + BACK_COLOURS_WORD * sizeof(uint32_t), QUAD_BYTES);
}

static void
test_mesh_reader_reads_the_back_colours_of_its_double_sided_clusters(void) {
    uint8_t* bytes = calloc(1, QUAD_BACK_BYTES);
    TEST_ASSERT_NOT_NULL(bytes);
    make_back_quad(bytes);
    const asset_view_t entry = {bytes, QUAD_BACK_BYTES};
    r3d_lit_mesh_t mesh;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&entry, &mesh));
    TEST_ASSERT_EQUAL_PTR(bytes + QUAD_BYTES, mesh.back_colors);
    TEST_ASSERT_NULL(mesh.back_face_colors);
    TEST_ASSERT_EQUAL_INT(QUAD_VERTICES, mesh.back_count);
    TEST_ASSERT_EQUAL_UINT8(UINT8_MAX, mesh.back_colors[0][1]);
    free(bytes);
}

/* Back colours tile the double-sided clusters' runs from back_first and fit
 * the entry; a mesh with none to show them on has none. */
static void
test_mesh_reader_refuses_back_colours_that_do_not_fit_their_clusters(void) {
    uint8_t* bytes = calloc(1, QUAD_BACK_BYTES);
    TEST_ASSERT_NOT_NULL(bytes);
    r3d_lit_mesh_t mesh;
    for (int broken = 0; broken < 3; broken++) {
        make_back_quad(bytes);
        asset_view_t entry = {bytes, QUAD_BACK_BYTES};
        TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&entry, &mesh));
        r3d_lit_cluster_t* cluster = (r3d_lit_cluster_t*)(uintptr_t)mesh.clusters;
        asset_status_t want = ASSET_ERR_FORMAT;
        if (broken == 0) {
            cluster->back_first = 1;
        } else if (broken == 1) {
            cluster->double_sided = false;
        } else {
            entry.size -= 4;
            want = ASSET_ERR_BOUNDS;
        }
        TEST_ASSERT_EQUAL_INT(want, r3d_lit_mesh_from_asset(&entry, &mesh));
        TEST_ASSERT_NULL(mesh.positions);
    }
    free(bytes);
}

/* A colourless quad's colour set holds its front colours, then its back
 * ones: set k's back colours sit after its front, and the next set after
 * both. */
static void
test_a_colour_set_holds_its_back_colours_after_its_front_ones(void) {
    fixture();

    enum { SETS = 2, PER_SET = 2 * QUAD_VERTICES * LCOL_RGB888_BYTES };

    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, 2);
    uint8_t* quad = test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES);
    make_quad_entry(quad, UINT8_MAX, 0, 0, 1);
    test_pack_put32(quad + MESH_COLOURS_WORD * sizeof(uint32_t), 0);
    uint8_t* colors = test_pack_add(&pack, "red.colors", LCOL_ASSET, LCOL_HEADER_SIZE + SETS * PER_SET);
    test_pack_put16(colors + LCOL_AT_VERSION, LCOL_VERSION);
    test_pack_put16(colors + LCOL_AT_ENCODING, LCOL_ENCODING_RGB888);
    test_pack_put32(colors + LCOL_AT_SET_COUNT, SETS);
    test_pack_put32(colors + LCOL_AT_COUNT, QUAD_VERTICES);
    test_pack_put32(colors + LCOL_AT_BACK_COUNT, QUAD_VERTICES);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
    asset_view_t found;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&fx.pack, "red.colors", LCOL_ASSET, &found));
    r3d_lit_mesh_t mesh;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open(&fx.pack, "red", &mesh, NULL));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open_colours(&fx.pack, "red", 1, &mesh));
    const uint8_t* second = found.data + LCOL_HEADER_SIZE + PER_SET;
    TEST_ASSERT_EQUAL_PTR(second, mesh.colors);
    TEST_ASSERT_EQUAL_PTR(second + (QUAD_VERTICES * LCOL_RGB888_BYTES), mesh.back_colors);
    TEST_ASSERT_EQUAL_INT(QUAD_VERTICES, mesh.back_count);
    test_pack_put32((uint8_t*)(uintptr_t)found.data + LCOL_AT_BACK_COUNT, QUAD_VERTICES - 1);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open(&fx.pack, "red", &mesh, NULL));
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_open_colours(&fx.pack, "red", 0, &mesh));
}

/* rig.mesh's two quads with levels: the first finest in group 0, the second
 * simplified from group 0 into group 1, which holds it. */
enum {
    LEVEL_GROUPS = 2,
    LEVELS_AT = LLOD_HEADER_SIZE,
    LEVEL_GROUPS_AT = LEVELS_AT + 2 * sizeof(r3d_lit_cluster_lod_t),
    LEVELLED_BYTES = LEVEL_GROUPS_AT + LEVEL_GROUPS * sizeof(r3d_lit_lod_group_t),
    INNER_GROUP = LEVEL_GROUPS_AT,
    OUTER_GROUP = LEVEL_GROUPS_AT + sizeof(r3d_lit_lod_group_t),
    SECOND_OWN = LEVELS_AT + sizeof(r3d_lit_cluster_lod_t),
};

static uint8_t* levelled_entry;
static uint8_t* levelled_mesh;

static void
release_levelled(void) {
    free(levelled_entry);
    free(levelled_mesh);
    levelled_mesh = NULL;
    levelled_entry = NULL;
    release_fixture();
}

static asset_view_t
levelled_quads(void) {
    levelled_entry = calloc(1, LEVELLED_BYTES);
    suite_set_test_cleanup(release_levelled);
    TEST_ASSERT_NOT_NULL(levelled_entry);
    levelled_mesh = calloc(1, RIG_MESH_BYTES);
    TEST_ASSERT_NOT_NULL(levelled_mesh);
    make_quad_entry(levelled_mesh, 255, 0, 0, 2);
    test_pack_put16(levelled_entry + LLOD_AT_VERSION, LLOD_VERSION);
    test_pack_put16(levelled_entry + LLOD_AT_GROUP_COUNT, LEVEL_GROUPS);
    test_pack_put32(levelled_entry + LLOD_AT_CLUSTER_COUNT, 2);
    const r3d_lit_cluster_lod_t lod[] = {{R3D_LOD_NONE, 0}, {0, 1}};
    memcpy(levelled_entry + LEVELS_AT, lod, sizeof lod);
    const r3d_lit_lod_group_t inner = {{{0, 0, 0}, 1}, 1, 0};
    const r3d_lit_lod_group_t outer = {{{0, 0, 0}, 1 + 1 + R3D_LOD_ENCLOSE_MARGIN}, 2, 0};
    memcpy(levelled_entry + INNER_GROUP, &inner, sizeof inner);
    memcpy(levelled_entry + OUTER_GROUP, &outer, sizeof outer);
    return (asset_view_t){levelled_entry, LEVELLED_BYTES};
}

/* Batches that may draw an impostor: batch `b` is entity b + 1's renderer of
 * "red" with `copies[b]` copies, and entity b + 1 has a second renderer of
 * "far" when `far[b]`. "far" has the colour sets `far_sets` says. */
enum {
    FAR_BATCHES_MAX = 3,
    FAR_COPIES = BITS32_WORD_BITS + 1,
    FAR_ENTRIES = 5
}; /* both meshes, their colours, the scene */

typedef struct {
    int batches;
    uint16_t copies[FAR_BATCHES_MAX];
    bool far[FAR_BATCHES_MAX];
    bool levelled;                 /* "red" has levels, so each copy has coarse bits of its own */
    bool far_first;                /* the impostors' renderers come before the batches' */
    bool far_levelled, far_curved; /* "far" has levels, or a curve */
    uint16_t far_sets;             /* 0: the sets a copy of the largest batch each */
} far_case_t;

/* Mesh `id`, a quad or rig.mesh's two with the levels `levels` when `levelled`,
 * and its colours, `sets` sets of them. */
static void
put_far_mesh(test_pack_t* pack, const char* id, bool levelled, asset_view_t levels, int sets) {
    uint8_t* mesh = test_pack_add(pack, id, R3D_LIT_MESH_ASSET, levelled ? RIG_MESH_BYTES : QUAD_BYTES);
    char name[ASSET_NAME_MAX];
    if (levelled) {
        memcpy(mesh, levelled_mesh, RIG_MESH_BYTES);
        snprintf(name, sizeof name, "%s%s", id, LLOD_NAME_SUFFIX);
        memcpy(test_pack_add(pack, name, LLOD_ASSET, levels.size), levels.data, levels.size);
    } else {
        make_quad_entry(mesh, UINT8_MAX, 0, 0, 1);
    }
    test_pack_put32(mesh + MESH_COLOURS_WORD * sizeof(uint32_t), 0);
    const int vertices = levelled ? RIG_VERTICES : QUAD_VERTICES;
    snprintf(name, sizeof name, "%s.colors", id);
    uint8_t* colours =
        test_pack_add(pack, name, LCOL_ASSET, LCOL_HEADER_SIZE + ((size_t)sets * (size_t)vertices * LCOL_RGB888_BYTES));
    test_pack_put16(colours + LCOL_AT_VERSION, LCOL_VERSION);
    test_pack_put16(colours + LCOL_AT_ENCODING, LCOL_ENCODING_RGB888);
    test_pack_put32(colours + LCOL_AT_SET_COUNT, (uint32_t)sets);
    test_pack_put32(colours + LCOL_AT_COUNT, (uint32_t)vertices);
}

static void
put_far_rows(uint8_t* entry, const uint32_t* offsets, const far_case_t* spec) {
    const scene_asset_transform_t camera_at = CAMERA_AT(0);
    const scene_asset_transform_t identity = IDENTITY;
    const scene_asset_camera_t camera = {.half_fov_short_tan = 1.0F, .near_z = 1.0F, .clear_rgb = CLEAR_RGB};
    const scene_asset_settings_t settings = {.ambient_color = SKIN_OPTIONS.ambient};
    const r3d_copy_chunk_t chunk = {{0.0F, 0.0F, 0.0F}, BATCH_REACH};
    const r3d_copy_turn_t turn = {{0, 0, 0}, BATCH_LARGEST_W};
    scene_asset_renderer_t renderers[2 * FAR_BATCHES_MAX] = {0};
    int fars = 0, far_count = 0;
    for (int b = 0; b < spec->batches; b++) {
        far_count += spec->far[b];
    }
    const int batch_base = spec->far_first ? far_count : 0;
    const int far_base = spec->far_first ? 0 : spec->batches;
    uint32_t first_copy = 0, first_chunk = 0;
    for (int e = 0; e <= spec->batches; e++) {
        char name[ASSET_NAME_MAX] = "camera";
        if (e > 0) {
            snprintf(name, sizeof name, "b%d", e - 1);
        }
        put_name(entry + offsets[SCENE_ASSET_NAMES] + sizeof(scene_asset_name_t) * e, name);
        memcpy(entry + offsets[SCENE_ASSET_TRANSFORMS] + sizeof(scene_asset_transform_t) * e,
               e == 0 ? &camera_at : &identity, sizeof identity);
        test_pack_put16(entry + offsets[SCENE_ASSET_PARENTS] + sizeof(uint16_t) * e, SCENE_ASSET_PARENT_ROOT);
    }
    for (int b = 0; b < spec->batches; b++) {
        renderers[batch_base + b].entity = (uint16_t)(b + 1);
        memcpy(renderers[batch_base + b].mesh, "red", sizeof "red");
        scene_asset_batch_t batch = {.renderer = (uint16_t)(batch_base + b),
                                     .copy_count = spec->copies[b],
                                     .first_copy = first_copy,
                                     .first_chunk = first_chunk,
                                     .far = SCENE_ASSET_FAR_NONE};
        if (spec->far[b]) {
            const int at = far_base + fars;
            renderers[at].entity = (uint16_t)(b + 1);
            memcpy(renderers[at].mesh, "far", sizeof "far");
            const scene_asset_far_t far = {.renderer = (uint16_t)at, .error = 0.5F};
            memcpy(entry + offsets[SCENE_ASSET_FARS] + sizeof far * fars, &far, sizeof far);
            batch.far = (uint16_t)fars++;
        }
        memcpy(entry + offsets[SCENE_ASSET_BATCHES] + sizeof batch * b, &batch, sizeof batch);
        for (int c = 0; c < spec->copies[b]; c++) {
            const r3d_copy_place_t place = {{0, 0, 0}, (uint16_t)(c % LCOL_TEST_SETS)};
            memcpy(entry + offsets[SCENE_ASSET_PLACES] + sizeof place * (first_copy + c), &place, sizeof place);
            memcpy(entry + offsets[SCENE_ASSET_TURNS] + sizeof turn * (first_copy + c), &turn, sizeof turn);
        }
        for (int k = 0; k < r3d_batch_chunks(spec->copies[b]); k++) {
            memcpy(entry + offsets[SCENE_ASSET_CHUNKS] + sizeof chunk * (first_chunk + k), &chunk, sizeof chunk);
        }
        first_copy += spec->copies[b];
        first_chunk += (uint32_t)r3d_batch_chunks(spec->copies[b]);
    }
    memcpy(entry + offsets[SCENE_ASSET_RENDERERS], renderers, sizeof renderers[0] * (spec->batches + fars));
    memcpy(entry + offsets[SCENE_ASSET_CAMERAS], &camera, sizeof camera);
    memcpy(entry + offsets[SCENE_ASSET_SETTINGS], &settings, sizeof settings);
}

static void
make_far_scene(test_pack_t* pack, const far_case_t* spec) {
    uint16_t fars = 0, chunks = 0, copies = 0;
    for (int b = 0; b < spec->batches; b++) {
        fars += spec->far[b];
        chunks += (uint16_t)r3d_batch_chunks(spec->copies[b]);
        copies += spec->copies[b];
    }
    const uint16_t entities = (uint16_t)(1 + spec->batches);
    const batch_parts_t parts = {
        entities, (uint16_t)(spec->batches + fars), (uint16_t)spec->batches, chunks, copies, copies, fars};
    uint32_t offsets[SCENE_ASSET_PART_COUNT];
    uint8_t* entry = test_pack_add(pack, "test_far", SCENE_ASSET, put_batch_header(NULL, &parts, offsets));
    (void)put_batch_header(entry, &parts, offsets);
    put_far_rows(entry, offsets, spec);
}

/* The far scene `spec` as the fixture's pack. */
static void
make_far_pack(const far_case_t* spec) {
    const bool levels = spec->levelled || spec->far_levelled;
    const asset_view_t level_rows = levels ? levelled_quads() : (asset_view_t){0};
    const int entries = FAR_ENTRIES + spec->levelled + spec->far_levelled + spec->far_curved;
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, entries);
    put_far_mesh(&pack, "red", spec->levelled, level_rows, LCOL_TEST_SETS);
    put_far_mesh(&pack, "far", spec->far_levelled, level_rows, spec->far_sets != 0 ? spec->far_sets : FAR_COPIES);
    if (spec->far_curved) {
        enum { KNOTS = 3, RADIUS = 1, EXTENT = 10 };

        const r3d_curve_t row = {
            .count = KNOTS, .lo = {-EXTENT - RADIUS, -RADIUS, -RADIUS}, .hi = {EXTENT + RADIUS, RADIUS, RADIUS}};
        const r3d_curve_knot_t knots[KNOTS] = {
            {.x = -EXTENT, .radius = RADIUS}, {.radius = RADIUS}, {.x = EXTENT, .radius = RADIUS}};
        uint8_t* curve = test_pack_add(&pack, "far" R3D_CURVE_NAME_SUFFIX, R3D_CURVE_ASSET,
                                       R3D_CURVE_HEADER_SIZE + sizeof row + sizeof knots);
        test_pack_put16(curve + R3D_CURVE_AT_COUNT, 1);
        test_pack_put16(curve + R3D_CURVE_AT_KNOT_COUNT, KNOTS);
        test_pack_put16(curve + R3D_CURVE_AT_VERSION, R3D_CURVE_VERSION);
        memcpy(curve + R3D_CURVE_HEADER_SIZE, &row, sizeof row);
        memcpy(curve + R3D_CURVE_HEADER_SIZE + sizeof row, knots, sizeof knots);
    }
    make_far_scene(&pack, spec);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
}

/* Whether `words` words from `at` overlap `others` from `other`. */
static bool
words_overlap(const uint32_t* at, size_t words, const uint32_t* other, size_t others) {
    return words != 0 && others != 0 && at < other + others && other < at + words;
}

/* Only batches without an impostor: the scene's bits are its renderers' and
 * a batch holds no rung of its own. */
static void
test_a_scene_of_farless_batches_carves_no_rung_words(void) {
    fixture();
    const far_case_t spec = {.batches = 2, .copies = {2, 2}, .levelled = true};
    make_far_pack(&spec);
    const scene_t* scene = resolved(load("test_far"));
    TEST_ASSERT_EQUAL_INT(2, scene->renderer_count);
    size_t words = 0;
    for (int i = 0; i < scene->renderer_count; i++) {
        TEST_ASSERT_NOT_NULL(scene->renderers[i].batch);
        TEST_ASSERT_NULL(scene->renderers[i].batch->far);
        TEST_ASSERT_NULL(scene->renderers[i].batch->rungs);
        words += scene->renderers[i].lod_words;
    }
    TEST_ASSERT_EQUAL_size_t(2U * R3D_LOD_STATE_WORDS(LEVEL_GROUPS) * 2U, words);
    TEST_ASSERT_EQUAL_size_t(words, scene->lod_bit_words);
}

/* One block holds the renderers' coarse bits, then the rungs of each batch
 * with an impostor, a bit a copy, in whole words; none for a batch without. */
static void
test_each_batch_with_an_impostor_carves_its_rung_words_after_the_renderers_bits(void) {
    fixture();
    const far_case_t spec = {.batches = 3, .copies = {FAR_COPIES, 2, 2}, .far = {true, false, true}, .levelled = true};
    make_far_pack(&spec);
    scene_t* scene = (scene_t*)resolved(load("test_far"));
    TEST_ASSERT_EQUAL_INT(5, scene->renderer_count);
    size_t renderer_words = 0;
    for (int i = 0; i < scene->renderer_count; i++) {
        renderer_words += scene->renderers[i].lod_words;
    }
    TEST_ASSERT_EQUAL_size_t(R3D_LOD_STATE_WORDS(LEVEL_GROUPS) * (FAR_COPIES + 2 + 2), renderer_words);
    TEST_ASSERT_EQUAL_size_t(2U, BITS32_WORDS(FAR_COPIES));
    const size_t rung_words = BITS32_WORDS(FAR_COPIES) + BITS32_WORDS(2);
    TEST_ASSERT_EQUAL_size_t(renderer_words + rung_words, scene->lod_bit_words);
    const r3d_batch_t* first = scene->renderers[0].batch;
    const r3d_batch_t* second = scene->renderers[1].batch;
    const r3d_batch_t* third = scene->renderers[2].batch;
    TEST_ASSERT_EQUAL_PTR(scene->lod_bits + renderer_words, first->rungs);
    TEST_ASSERT_NULL(second->rungs);
    TEST_ASSERT_EQUAL_PTR(first->rungs + BITS32_WORDS(FAR_COPIES), third->rungs);
    TEST_ASSERT_TRUE(scene->renderers[3].far_only && scene->renderers[4].far_only);
    TEST_ASSERT_EQUAL_PTR(&scene->renderers[3].mesh, first->far);
    TEST_ASSERT_EQUAL_PTR(&scene->renderers[4].mesh, third->far);
    TEST_ASSERT_FALSE(bits32_any(scene->lod_bits, scene->lod_bit_words));
    for (int i = 0; i < scene->renderer_count; i++) {
        const scene_renderer_t* r = &scene->renderers[i];
        TEST_ASSERT_FALSE(words_overlap(r->lod_coarse, r->lod_words, first->rungs, BITS32_WORDS(FAR_COPIES)));
        TEST_ASSERT_FALSE(words_overlap(r->lod_coarse, r->lod_words, third->rungs, BITS32_WORDS(2)));
    }
    memset(first->rungs, UINT8_MAX, rung_words * sizeof(uint32_t));
    TEST_ASSERT_FALSE(bits32_any(scene->lod_bits, renderer_words));
    TEST_ASSERT_EQUAL_PTR(scene->lod_bits + scene->lod_bit_words, third->rungs + BITS32_WORDS(2));
}

static void
test_an_impostor_with_levels_or_a_curve_is_refused(void) {
    fixture();
    const far_case_t levelled = {.batches = 1, .copies = {2}, .far = {true}, .far_levelled = true};
    const far_case_t curved = {.batches = 1, .copies = {2}, .far = {true}, .far_curved = true};
    const far_case_t* cases[] = {&levelled, &curved};
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        scene_unload_all();
        make_far_pack(cases[i]);
        scene_failure_t why;
        TEST_ASSERT_TRUE_MESSAGE(fails(scene_load_from(&fx.pack, "test_far"), &why), i == 0 ? "levels" : "curve");
        TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
        TEST_ASSERT_EQUAL_STRING("far", why.what);
    }
    scene_unload_all();
    const far_case_t plain = {.batches = 1, .copies = {2}, .far = {true}};
    make_far_pack(&plain);
    (void)load("test_far");
}

/* A copy draws the impostor in a colour set of its own: the impostor's
 * colours must hold one for each copy, though the batch's own use two. */
static void
test_an_impostor_s_colours_must_cover_every_copy(void) {
    fixture();
    const far_case_t spec = {.batches = 1, .copies = {FAR_COPIES}, .far = {true}};
    make_far_pack(&spec);
    const scene_t* scene = resolved(load("test_far"));
    TEST_ASSERT_EQUAL_INT(LCOL_TEST_SETS, scene->renderers[0].colour_sets);
    TEST_ASSERT_EQUAL_INT(FAR_COPIES, scene->renderers[1].colour_sets);
    scene_unload_all();
    const far_case_t short_by_one = {.batches = 1, .copies = {FAR_COPIES}, .far = {true}, .far_sets = FAR_COPIES - 1};
    make_far_pack(&short_by_one);
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_far"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_STRING("far", why.what);
}

/* A batch's renderer is active with the impostor its copies may switch to:
 * the impostor's arrays come with the batch's, a refusal starves the batch
 * (its entity, as any renderer's) and never the impostor's renderer, and the
 * next activation tries again. The impostor's renderer is never listed. */
static void
test_a_batch_takes_its_impostor_s_arrays_and_starves_as_one(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const far_case_t spec = {.batches = 2, .copies = {2, 2}, .far = {true, false}};
    make_far_pack(&spec);
    const entity_t root = load("test_far");
    scene_t* scene = columns(root);
    TEST_ASSERT_EQUAL_INT(3, scene->renderer_count);
    scene_renderer_t* batch = &scene->renderers[0];
    scene_renderer_t* plain = &scene->renderers[1];
    scene_renderer_t* far = &scene->renderers[2];
    TEST_ASSERT_TRUE(far->far_only);
    const entity_t with_far = entity_find(root, name_hash("b0"));

    entity_set_enabled(with_far, false);
    scene_resolve(scene);
    TEST_ASSERT_EQUAL_INT(1, scene->active_renderer_count);
    TEST_ASSERT_EQUAL_UINT16(1, scene->active_renderers[0]);

    const size_t before_refusal = fx.lent_used;
    fx.lent_used = LENT_BYTES;
    entity_set_enabled(with_far, true);
    scene_resolve(scene);
    TEST_ASSERT_TRUE(batch->starved);
    TEST_ASSERT_FALSE(far->starved);
    TEST_ASSERT_FALSE(plain->starved);
    TEST_ASSERT_NOT_EQUAL_INT(SCENE_RESIDENT_ALL, far->resident_arrays);
    TEST_ASSERT_EQUAL_INT(1, scene->active_renderer_count);
    TEST_ASSERT_EQUAL_UINT16(1, scene->active_renderers[0]);
    scene_failure_t why;
    TEST_ASSERT_TRUE(scene_failure(root, &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);
    TEST_ASSERT_EQUAL_STRING("b0", why.what);
    scene_row_t row;
    TEST_ASSERT_NOT_NULL(scene_entity_lookup(with_far, &row));
    TEST_ASSERT_EQUAL_INT(0, scene_renderer_index(scene, row));

    entity_set_enabled(with_far, false);
    scene_resolve(scene);
    TEST_ASSERT_FALSE(batch->starved);
    fx.lent_used = before_refusal;
    entity_set_enabled(with_far, true);
    scene_resolve(scene);
    TEST_ASSERT_FALSE(batch->starved);
    TEST_ASSERT_FALSE(scene_failure(root, &why));
    TEST_ASSERT_EQUAL_INT(2, scene->active_renderer_count);
    TEST_ASSERT_EQUAL_UINT16(0, scene->active_renderers[0]);
    TEST_ASSERT_EQUAL_UINT16(1, scene->active_renderers[1]);
    TEST_ASSERT_EQUAL_INT(SCENE_RESIDENT_ALL, far->resident_arrays);
    const uintptr_t begin = (uintptr_t)batch->resident;
    const uintptr_t end = begin + lent_size(batch->resident);
    const r3d_lit_mesh_t* mesh = &far->mesh;
    TEST_ASSERT_TRUE((uintptr_t)mesh->positions >= begin && (uintptr_t)(mesh->positions + mesh->vertex_count) <= end);
    TEST_ASSERT_TRUE((uintptr_t)mesh->triangles >= begin && (uintptr_t)(mesh->triangles + mesh->triangle_count) <= end);
    TEST_ASSERT_TRUE((uintptr_t)mesh->colors >= begin && (uintptr_t)(mesh->colors + mesh->vertex_count) <= end);
    TEST_ASSERT_NULL(far->resident);
    fx.lent_used = 0;
}

/* The renderer an entity answers for is its batch's, though its impostor's
 * renderer is listed first on it: that one is never found, never listed. */
static void
test_an_entity_s_renderer_is_its_batch_s_not_its_impostor_s(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const far_case_t spec = {.batches = 1, .copies = {2}, .far = {true}, .far_first = true};
    make_far_pack(&spec);
    const entity_t root = load("test_far");
    scene_t* scene = columns(root);
    TEST_ASSERT_TRUE(scene->renderers[0].far_only);
    TEST_ASSERT_NOT_NULL(scene->renderers[1].batch);
    scene_row_t row;
    TEST_ASSERT_NOT_NULL(scene_entity_lookup(entity_find(root, name_hash("b0")), &row));
    TEST_ASSERT_EQUAL_INT(1, scene_renderer_index(scene, row));
    scene_resolve(scene);
    TEST_ASSERT_EQUAL_INT(1, scene->active_renderer_count);
    TEST_ASSERT_EQUAL_UINT16(1, scene->active_renderers[0]);
    TEST_ASSERT_EQUAL_INT(SCENE_RESIDENT_ALL, scene->renderers[0].resident_arrays);
    fx.lent_used = 0;
}

/* Each break of the levels' rules, made to a copy of the good entry. */
static void
test_mesh_reader_refuses_levels_out_of_order(void) {
    const asset_view_t entry = levelled_quads();
    uint8_t good[LEVELLED_BYTES];
    memcpy(good, levelled_entry, sizeof good);
    r3d_lit_mesh_t mesh;
    const asset_view_t geometry = {levelled_mesh, RIG_MESH_BYTES};
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&geometry, &mesh));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_levels_from_asset(&entry, &mesh));
    TEST_ASSERT_EQUAL_INT(LEVEL_GROUPS, mesh.lod_group_count);

    static const struct {
        size_t at;
        int value;
        bool word;
        asset_status_t status;
    } breaks[] = {
        {INNER_GROUP + offsetof(r3d_lit_lod_group_t, error), 3, false, ASSET_ERR_FORMAT},
        {OUTER_GROUP + offsetof(r3d_lit_lod_group_t, bounds.radius), 1, false, ASSET_ERR_FORMAT},
        {INNER_GROUP + offsetof(r3d_lit_lod_group_t, bounds.centre.x), 2, false, ASSET_ERR_FORMAT},
        {INNER_GROUP + offsetof(r3d_lit_lod_group_t, bounds.radius), -1, false, ASSET_ERR_FORMAT},
        {SECOND_OWN, LEVEL_GROUPS, false, ASSET_ERR_FORMAT},
        {LLOD_AT_CLUSTER_COUNT, 1, true, ASSET_ERR_FORMAT},
        {LLOD_AT_GROUP_COUNT, 0, false, ASSET_ERR_FORMAT},
        {LLOD_AT_GROUP_COUNT, R3D_LOD_NONE, false, ASSET_ERR_BOUNDS},
        {LLOD_AT_VERSION, LLOD_VERSION + 1, false, ASSET_ERR_VERSION},
    };

    for (size_t i = 0; i < sizeof breaks / sizeof breaks[0]; i++) {
        memcpy(levelled_entry, good, sizeof good);
        if (breaks[i].word) {
            test_pack_put32(levelled_entry + breaks[i].at, (uint32_t)breaks[i].value);
        } else {
            test_pack_put16(levelled_entry + breaks[i].at, breaks[i].value);
        }
        TEST_ASSERT_EQUAL_INT(breaks[i].status, r3d_lit_mesh_levels_from_asset(&entry, &mesh));
        TEST_ASSERT_NOT_NULL(mesh.positions);
        TEST_ASSERT_NULL(mesh.cluster_lod);
        TEST_ASSERT_NULL(mesh.lod_groups);
        TEST_ASSERT_EQUAL_INT(0, mesh.lod_group_count);
    }
    memcpy(levelled_entry, good, sizeof good);
    const asset_view_t short_entry = {entry.data, entry.size - 1};
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_BOUNDS, r3d_lit_mesh_levels_from_asset(&short_entry, &mesh));
}

/* rig.mesh's levels with the morph entry beside them: a shift per cluster, an
 * int8 delta per axis per vertex, and per vertex the coarse triangle and two
 * corner weights it lands on. The deltas are padded to the entry's alignment;
 * the landing part is not. */
enum {
    MORPH_ALIGN = 4,
    MORPH_VALUES = RIG_VERTICES * 3,
    MORPH_CLUSTERS = 2,
    MORPH_SHIFTS_AT = LMOR_HEADER_SIZE,
    MORPH_DELTAS_AT = MORPH_SHIFTS_AT + MORPH_ALIGN * ((MORPH_CLUSTERS + MORPH_ALIGN - 1) / MORPH_ALIGN),
    MORPH_PART = MORPH_ALIGN * ((MORPH_VALUES + MORPH_ALIGN - 1) / MORPH_ALIGN),
    MORPH_LANDING_AT = MORPH_DELTAS_AT + MORPH_PART,
    MORPH_PLAIN_BYTES = MORPH_LANDING_AT,
    MORPH_LANDED_BYTES = MORPH_LANDING_AT + RIG_VERTICES * LMOR_LANDING_SIZE,
    MORPH_UNKNOWN_FLAG = LMOR_LANDING << 1,
    MORPH_LANDING_TRIANGLE_AT = 0,
    MORPH_LANDING_WEIGHT_AT = 2,
    MORPH_LAST_VERTEX = RIG_VERTICES - 1,
    MORPH_TRIANGLES = 2 * QUAD_TRIANGLES,
    MORPH_LAST_TRIANGLE = MORPH_LAST_VERTEX % MORPH_TRIANGLES,
};

static uint8_t* morph_entry;

static void
release_morph(void) {
    free(morph_entry);
    morph_entry = NULL;
    release_levelled();
}

/* Where vertex `v`'s landing point starts in the entry. */
static size_t
landing_at(int v) {
    return MORPH_LANDING_AT + (size_t)v * LMOR_LANDING_SIZE;
}

/* The entry, with a landing part or not, and the marks the reader reports back. Vertex v lands on
 * triangle v (wrapped to the mesh) with weights v and 1, well inside the whole. */
static void
make_morph_entry(bool landing) {
    free(morph_entry);
    morph_entry = calloc(1, MORPH_LANDED_BYTES);
    suite_set_test_cleanup(release_morph);
    TEST_ASSERT_NOT_NULL(morph_entry);
    _Static_assert(LMOR_AXES == 3, "MORPH_VALUES counts three axes");
    test_pack_put16(morph_entry + LMOR_AT_VERSION, LMOR_VERSION);
    test_pack_put16(morph_entry + LMOR_AT_FLAGS, landing ? LMOR_LANDING : 0);
    test_pack_put32(morph_entry + LMOR_AT_CLUSTER_COUNT, MORPH_CLUSTERS);
    test_pack_put32(morph_entry + LMOR_AT_VERTEX_COUNT, RIG_VERTICES);
    morph_entry[MORPH_SHIFTS_AT] = 1;
    morph_entry[MORPH_SHIFTS_AT + 1] = LMOR_SHIFT_MAX;
    for (int i = 0; i < MORPH_VALUES; i++) {
        morph_entry[MORPH_DELTAS_AT + i] = (uint8_t)(i + 1);
    }
    for (int v = 0; v < RIG_VERTICES; v++) {
        test_pack_put16(morph_entry + landing_at(v) + MORPH_LANDING_TRIANGLE_AT, (uint16_t)(v % MORPH_TRIANGLES));
        morph_entry[landing_at(v) + MORPH_LANDING_WEIGHT_AT] = (uint8_t)v;
        morph_entry[landing_at(v) + MORPH_LANDING_WEIGHT_AT + 1] = 1;
    }
}

static r3d_lit_mesh_t
levelled_mesh_for_morph(void) {
    const asset_view_t levels = levelled_quads();
    r3d_lit_mesh_t mesh;
    const asset_view_t geometry = {levelled_mesh, RIG_MESH_BYTES};
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_from_asset(&geometry, &mesh));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_levels_from_asset(&levels, &mesh));
    return mesh;
}

static void
expect_no_morph(const r3d_lit_mesh_t* mesh) {
    TEST_ASSERT_NULL(mesh->morph_shift);
    TEST_ASSERT_NULL(mesh->morph_delta);
    TEST_ASSERT_NULL(mesh->morph_landing);
}

static void
test_morph_reader_attaches_a_well_formed_entry(void) {
    r3d_lit_mesh_t mesh = levelled_mesh_for_morph();
    for (int landing = 0; landing <= 1; landing++) {
        make_morph_entry(landing != 0);
        const asset_view_t view = {morph_entry, landing ? MORPH_LANDED_BYTES : MORPH_PLAIN_BYTES};
        TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&view, &mesh));
        TEST_ASSERT_EQUAL_PTR(morph_entry + MORPH_SHIFTS_AT, mesh.morph_shift);
        TEST_ASSERT_EQUAL_PTR(morph_entry + MORPH_DELTAS_AT, mesh.morph_delta);
        TEST_ASSERT_EQUAL_PTR(landing ? morph_entry + MORPH_LANDING_AT : NULL, mesh.morph_landing);
        TEST_ASSERT_EQUAL_INT8(1, mesh.morph_delta[0][0]);
        TEST_ASSERT_EQUAL_INT8(MORPH_VALUES, mesh.morph_delta[RIG_VERTICES - 1][2]);
        TEST_ASSERT_EQUAL_UINT8(LMOR_SHIFT_MAX, mesh.morph_shift[MORPH_CLUSTERS - 1]);
    }
}

static void
test_morph_reader_exposes_each_vertexs_landing_triangle_and_weights(void) {
    r3d_lit_mesh_t mesh = levelled_mesh_for_morph();
    make_morph_entry(true);
    const asset_view_t view = {morph_entry, MORPH_LANDED_BYTES};
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    TEST_ASSERT_EQUAL_UINT16(0, mesh.morph_landing[0].triangle);
    TEST_ASSERT_EQUAL_UINT16(MORPH_LAST_TRIANGLE, mesh.morph_landing[MORPH_LAST_VERTEX].triangle);
    TEST_ASSERT_EQUAL_UINT8(MORPH_LAST_VERTEX, mesh.morph_landing[MORPH_LAST_VERTEX].weight[0]);
    TEST_ASSERT_EQUAL_UINT8(1, mesh.morph_landing[MORPH_LAST_VERTEX].weight[1]);
}

/* Each break of the entry, made to a copy of a good one; a refusal clears what an earlier success attached. */
static void
test_morph_reader_refuses_malformed_entries_and_leaves_no_pointers(void) {
    r3d_lit_mesh_t mesh = levelled_mesh_for_morph();
    make_morph_entry(true);
    uint8_t good[MORPH_LANDED_BYTES];
    memcpy(good, morph_entry, sizeof good);
    const asset_view_t whole = {morph_entry, MORPH_LANDED_BYTES};
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&whole, &mesh));

    static const struct {
        size_t at;
        int value;
        int width;
        int size;
        asset_status_t status;
    } breaks[] = {
        {LMOR_AT_VERSION, LMOR_VERSION + 1, 2, MORPH_LANDED_BYTES, ASSET_ERR_VERSION},
        {LMOR_AT_FLAGS, MORPH_UNKNOWN_FLAG, 2, MORPH_LANDED_BYTES, ASSET_ERR_FORMAT},
        {LMOR_AT_FLAGS, LMOR_LANDING | MORPH_UNKNOWN_FLAG, 2, MORPH_LANDED_BYTES, ASSET_ERR_FORMAT},
        {LMOR_AT_CLUSTER_COUNT, MORPH_CLUSTERS - 1, 4, MORPH_LANDED_BYTES, ASSET_ERR_FORMAT},
        {LMOR_AT_VERTEX_COUNT, RIG_VERTICES + 1, 4, MORPH_LANDED_BYTES, ASSET_ERR_FORMAT},
        {MORPH_SHIFTS_AT, LMOR_SHIFT_MAX + 1, 1, MORPH_LANDED_BYTES, ASSET_ERR_FORMAT},
        {MORPH_SHIFTS_AT + 1, UINT8_MAX, 1, MORPH_LANDED_BYTES, ASSET_ERR_FORMAT},
        {LMOR_AT_VERSION, LMOR_VERSION, 2, MORPH_LANDED_BYTES - 1, ASSET_ERR_BOUNDS},
        {LMOR_AT_VERSION, LMOR_VERSION, 2, MORPH_LANDED_BYTES + MORPH_ALIGN, ASSET_ERR_BOUNDS},
        {LMOR_AT_VERSION, LMOR_VERSION, 2, MORPH_PLAIN_BYTES, ASSET_ERR_BOUNDS},
    };

    for (size_t i = 0; i < sizeof breaks / sizeof breaks[0]; i++) {
        memcpy(morph_entry, good, sizeof good);
        if (breaks[i].width == 1) {
            morph_entry[breaks[i].at] = (uint8_t)breaks[i].value;
        } else if (breaks[i].width == 2) {
            test_pack_put16(morph_entry + breaks[i].at, breaks[i].value);
        } else {
            test_pack_put32(morph_entry + breaks[i].at, (uint32_t)breaks[i].value);
        }
        const asset_view_t view = {morph_entry, (uint32_t)breaks[i].size};
        TEST_ASSERT_EQUAL_INT_MESSAGE(breaks[i].status, r3d_lit_mesh_morph_from_asset(&view, &mesh), "break");
        expect_no_morph(&mesh);
        memcpy(morph_entry, good, sizeof good);
        TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&whole, &mesh));
    }
}

/* Weights summing to exactly the whole are accepted; one past it is not. */
static void
test_morph_reader_bounds_landing_weights_by_the_whole(void) {
    r3d_lit_mesh_t mesh = levelled_mesh_for_morph();
    make_morph_entry(true);
    const asset_view_t view = {morph_entry, MORPH_LANDED_BYTES};
    const size_t weights = landing_at(MORPH_LAST_VERTEX) + MORPH_LANDING_WEIGHT_AT;
    morph_entry[weights] = LMOR_WEIGHT_WHOLE - 1;
    morph_entry[weights + 1] = 1;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    morph_entry[weights + 1] = 2;
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    expect_no_morph(&mesh);
    morph_entry[weights] = LMOR_WEIGHT_WHOLE;
    morph_entry[weights + 1] = LMOR_WEIGHT_WHOLE;
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    expect_no_morph(&mesh);
}

static void
test_morph_reader_refuses_a_landing_on_a_triangle_the_mesh_lacks(void) {
    r3d_lit_mesh_t mesh = levelled_mesh_for_morph();
    make_morph_entry(true);
    const asset_view_t view = {morph_entry, MORPH_LANDED_BYTES};
    const size_t triangle = landing_at(MORPH_LAST_VERTEX) + MORPH_LANDING_TRIANGLE_AT;
    test_pack_put16(morph_entry + triangle, (uint16_t)(mesh.triangle_count - 1));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    TEST_ASSERT_EQUAL_UINT16(mesh.triangle_count - 1, mesh.morph_landing[MORPH_LAST_VERTEX].triangle);
    test_pack_put16(morph_entry + triangle, (uint16_t)mesh.triangle_count);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    expect_no_morph(&mesh);
}

static void
test_morph_reader_refuses_a_landing_for_a_face_coloured_mesh(void) {
    r3d_lit_mesh_t mesh = levelled_mesh_for_morph();
    make_morph_entry(true);
    const asset_view_t view = {morph_entry, MORPH_LANDED_BYTES};
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    static const uint16_t face_colour[1] = {0};
    mesh.face_colors = face_colour;
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    expect_no_morph(&mesh);
    make_morph_entry(false);
    const asset_view_t plain = {morph_entry, MORPH_PLAIN_BYTES};
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&plain, &mesh));
    TEST_ASSERT_NULL(mesh.morph_landing);
}

static void
test_morph_reader_refuses_a_mesh_without_levels(void) {
    r3d_lit_mesh_t mesh = levelled_mesh_for_morph();
    make_morph_entry(false);
    const asset_view_t view = {morph_entry, MORPH_PLAIN_BYTES};
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    mesh.cluster_lod = NULL;
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, r3d_lit_mesh_morph_from_asset(&view, &mesh));
    expect_no_morph(&mesh);
}

static void
test_mesh_open_resolves_optional_levels(void) {
    fixture();
    const asset_view_t levels = levelled_quads();
    for (int present = 0; present <= 1; present++) {
        test_pack_t writer = test_pack_begin(fx.bytes, PACK_MAX, 1 + present);
        memcpy(test_pack_add(&writer, "rig.mesh", R3D_LIT_MESH_ASSET, RIG_MESH_BYTES), levelled_mesh, RIG_MESH_BYTES);
        if (present) {
            memcpy(test_pack_add(&writer, "rig.mesh" LLOD_NAME_SUFFIX, LLOD_ASSET, levels.size), levels.data,
                   levels.size);
        }
        const uint32_t size = test_pack_finish(&writer);
        asset_pack_t pack;
        TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&pack, fx.bytes, size));
        r3d_lit_mesh_t mesh;
        TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open(&pack, "rig.mesh", &mesh, NULL));
        TEST_ASSERT_EQUAL_INT(present ? LEVEL_GROUPS : 0, mesh.lod_group_count);
        if (present) {
            asset_view_t sibling;
            TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&pack, "rig.mesh" LLOD_NAME_SUFFIX, LLOD_ASSET, &sibling));
            test_pack_put16((uint8_t*)(uintptr_t)sibling.data + LLOD_AT_VERSION, LLOD_VERSION + 1);
            TEST_ASSERT_EQUAL_INT(ASSET_ERR_VERSION, r3d_lit_mesh_open(&pack, "rig.mesh", &mesh, NULL));
            TEST_ASSERT_NULL(mesh.positions);
            TEST_ASSERT_NULL(mesh.cluster_lod);
        }
    }
}

static void
test_scene_curve_state_load_swap_and_checkpoint(void) {
    enum { KNOTS = 3, RADIUS = 1, EXTENT = 10, ALLOCATION_LIMIT = 16 };

    fixture();
    const scene_spec_t* spec = spec_named("test_pair");
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, 5);
    make_scene_entry(test_pack_add(&pack, spec->id, SCENE_ASSET, scene_entry_size(spec)), spec);
    make_quad_entry(test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES), UINT8_MAX, 0, 0, 1);
    make_quad_entry(test_pack_add(&pack, "green", R3D_LIT_MESH_ASSET, QUAD_BYTES), 0, UINT8_MAX, 0, 1);
    const r3d_curve_t row = {
        .count = KNOTS, .lo = {-EXTENT - RADIUS, -RADIUS, -RADIUS}, .hi = {EXTENT + RADIUS, RADIUS, RADIUS}};
    const r3d_curve_knot_t knots[KNOTS] = {
        {.x = -EXTENT, .radius = RADIUS}, {.radius = RADIUS}, {.x = EXTENT, .radius = RADIUS}};
    for (int i = 0; i < spec->renderer_count; i++) {
        const char* id = i == 0 ? "red" R3D_CURVE_NAME_SUFFIX : "green" R3D_CURVE_NAME_SUFFIX;
        uint8_t* entry = test_pack_add(&pack, id, R3D_CURVE_ASSET, R3D_CURVE_HEADER_SIZE + sizeof row + sizeof knots);
        test_pack_put16(entry + R3D_CURVE_AT_COUNT, 1);
        test_pack_put16(entry + R3D_CURVE_AT_KNOT_COUNT, KNOTS);
        test_pack_put16(entry + R3D_CURVE_AT_VERSION, R3D_CURVE_VERSION);
        memcpy(entry + R3D_CURVE_HEADER_SIZE, &row, sizeof row);
        memcpy(entry + R3D_CURVE_HEADER_SIZE + sizeof row, knots, sizeof knots);
    }
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
    bool ready = false;
    for (int i = 0; i < ALLOCATION_LIMIT; i++) {
        scene_fail_allocation_after = i;
        const entity_t root = scene_load_from(&fx.pack, spec->id);
        scene_fail_allocation_after = -1;
        if (scene_state(root) == PENDING_READY) {
            ready = true;
            scene_release(root);
            break;
        }
        TEST_ASSERT_NULL(columns_or_null(root));
        scene_failure_t why;
        TEST_ASSERT_TRUE(fails(root, &why));
        TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);
    }
    TEST_ASSERT_TRUE(ready);

    const entity_t root = load(spec->id);
    scene_t* scene = columns(root);
    scene_renderer_t* first = &scene->renderers[0];
    scene_renderer_t* next = &scene->renderers[1];
    TEST_ASSERT_NOT_NULL(first->mesh.curve_errors);
    TEST_ASSERT_EQUAL_UINT16(R3D_CURVE_ERROR_KEEP, first->mesh.curve_errors[0]);
    TEST_ASSERT_EQUAL_UINT16(0, first->mesh.curve_errors[1]);
    TEST_ASSERT_EQUAL_UINT(r3d_lod_instance_words(&first->mesh), first->lod_words);
    TEST_ASSERT_NOT_NULL(first->lod_coarse);
    TEST_ASSERT_EQUAL_PTR(first->lod_coarse + first->lod_words, next->lod_coarse);

    const entity_t red = entity_find(root, name_hash("red"));
    const uint32_t guard = UINT32_MAX;
    next->lod_coarse[0] = guard;

    struct {
        r3d_curve_t curve;
        r3d_curve_knot_t knots[BITS32_WORD_BITS];
    } longer = {.curve = {.count = BITS32_WORD_BITS}};

    uint16_t longer_errors[BITS32_WORD_BITS];
    r3d_curve_knot_errors(r3d_curve_set_at(&longer.curve, 1), longer_errors);
    r3d_lit_mesh_t replacement = first->mesh;
    replacement.curves = &longer.curve;
    replacement.curve_errors = longer_errors;
    const size_t words = r3d_lod_instance_words(&replacement);
    TEST_ASSERT_FALSE(renderer_set_mesh(red, &replacement));
    TEST_ASSERT_TRUE(renderer_reserve_lod(red, words));
    memset(first->lod_coarse, UINT8_MAX, words * sizeof(*first->lod_coarse));
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &replacement));
    TEST_ASSERT_FALSE(bits32_any(first->lod_coarse, words));
    TEST_ASSERT_EQUAL_UINT32(guard, next->lod_coarse[0]);
    bits32_put(first->lod_coarse, BITS32_WORD_BITS, true);
    checkpoint_t saved = {0};
    scene_checkpoint_capture(&saved, scene);
    TEST_ASSERT_FALSE(saved.failed);
    bits32_put(first->lod_coarse, BITS32_WORD_BITS, false);
    const bool restored = checkpoint_restore(&saved);
    checkpoint_clear(&saved);
    TEST_ASSERT_TRUE(restored);
    TEST_ASSERT_TRUE(bits32_get(first->lod_coarse, BITS32_WORD_BITS));
    TEST_ASSERT_EQUAL_UINT32(guard, next->lod_coarse[0]);
}

/* Each copy's level is kept from frame to frame, so a checkpoint holds it: a
 * restore puts back the bits changed after it. The bits are held as
 * allocated, even after the renderer is given a mesh with fewer levels. */
static void
test_a_checkpoint_holds_each_copys_level(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    const asset_view_t levels = levelled_quads();
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, 4);
    uint8_t* mesh = test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, RIG_MESH_BYTES);
    memcpy(mesh, levelled_mesh, RIG_MESH_BYTES);
    test_pack_put32(mesh + MESH_COLOURS_WORD * sizeof(uint32_t), 0);
    memcpy(test_pack_add(&pack, "red" LLOD_NAME_SUFFIX, LLOD_ASSET, levels.size), levels.data, levels.size);
    /* A batch's copies take their colours from the sets, one set a copy. */
    uint8_t* colours = test_pack_add(&pack, "red.colors", LCOL_ASSET,
                                     LCOL_HEADER_SIZE + (LCOL_TEST_SETS * RIG_VERTICES * LCOL_RGB888_BYTES));
    test_pack_put16(colours + LCOL_AT_VERSION, LCOL_VERSION);
    test_pack_put16(colours + LCOL_AT_ENCODING, LCOL_ENCODING_RGB888);
    test_pack_put32(colours + LCOL_AT_SET_COUNT, LCOL_TEST_SETS);
    test_pack_put32(colours + LCOL_AT_COUNT, RIG_VERTICES);
    const batch_case_t spec = {.id = "levelled", .at = SIZE_MAX, .turns = BATCH_COPIES};
    make_batch_entry(&pack, &spec);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
    scene_t* scene = (scene_t*)resolved(load("test_batch"));
    const scene_renderer_t* r = &scene->renderers[0];
    TEST_ASSERT_NOT_NULL(r->batch);
    TEST_ASSERT_EQUAL_INT(LEVEL_GROUPS, r->mesh.lod_group_count);
    TEST_ASSERT_NOT_NULL(scene->lod_bits);
    const size_t bytes = r->lod_words * sizeof(uint32_t);
    uint32_t kept[R3D_LOD_STATE_WORDS(LEVEL_GROUPS) * BATCH_COPIES];
    TEST_ASSERT_EQUAL_size_t(sizeof kept, bytes);
    for (size_t w = 0; w < bytes / sizeof(uint32_t); w++) {
        scene->lod_bits[w] = (uint32_t)w + 1U;
    }
    memcpy(kept, scene->lod_bits, sizeof kept);
    ((scene_renderer_t*)r)->mesh.lod_group_count = 0;
    checkpoint_t saved = {0};
    scene_checkpoint_capture(&saved, scene);
    TEST_ASSERT_FALSE(saved.failed);
    memset(scene->lod_bits, 0, sizeof kept);
    TEST_ASSERT_TRUE(checkpoint_restore(&saved));
    TEST_ASSERT_EQUAL_MEMORY(kept, scene->lod_bits, sizeof kept);
    checkpoint_clear(&saved);
}

static void
test_clip_bind_failure_names_the_first_rejected_clip(void) {
    fixture();
    entity_t scene = show("test_pair");
    const entity_t entity = entity_find(scene, name_hash("red"));

    static const struct {
        const char* skeleton;
        const char* clips[2];
        const char* missing;
    } cases[] = {{"rig", {"rig.move", "rig.back"}, "none"}, {NULL, {"property.move", "flight"}, "bad"}};

    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        anim_tracks_t tracks;
        anim_binding_t binding;
        TEST_ASSERT_EQUAL_INT(ASSET_OK, anim_tracks_from_pack(&fx.pack, cases[i].clips[0], &tracks, NULL));
        TEST_ASSERT_EQUAL_INT(ASSET_OK, anim_tracks_binding_at(&tracks, 0, &binding));
        memcpy((char*)(uintptr_t)binding.path, cases[i].missing, strlen(cases[i].missing));
        TEST_ASSERT_TRUE(animator_set_clips(entity, cases[i].skeleton, &cases[i].clips[1], 1, NULL));
        scene_failure_t why;
        TEST_ASSERT_FALSE(animator_set_clips(entity, cases[i].skeleton, cases[i].clips, 2, &why));
        TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
        TEST_ASSERT_EQUAL_STRING(cases[i].clips[0], why.what);
        TEST_ASSERT_EQUAL_INT(1, animator_clip_count(entity));
        TEST_ASSERT_EQUAL_STRING(cases[i].clips[1], animator_clip_name(entity, 0));
    }
}

static void
test_skinned_scene_draws_clip_output_and_reskins_from_bind(void) {
    static const char* const skins[] = {"rig.skin2", "rig.skin4"};
    for (size_t k = 0; k < sizeof skins / sizeof skins[0]; k++) {
        entity_t scene = rig_fixture(skins[k], NULL);
        const entity_t entity = entity_find(scene, name_hash("red"));
        scene_skinned_renderer_t* skin = skin_of(entity);
        const r3d_lit_mesh_t* drawn = renderer_mesh(entity);
        TEST_ASSERT_EQUAL_PTR(skin->output.positions, drawn->positions);
        TEST_ASSERT_NOT_EQUAL(skin->bind.positions, drawn->positions);
        TEST_ASSERT_EQUAL_PTR(skin->bind.colors, drawn->colors);
        frame(0);
        const uint16_t red = fx.pixels[CENTER * SIZE + CENTER];
        TEST_ASSERT_NOT_EQUAL_HEX16(RGB565BE(CLEAR_RGB), red);
        for (int step = 1; step <= 3; step++) {
            scene_animation_step(columns(scene), RIG_DURATION_MS / RIG_TRAVEL);
            TEST_ASSERT_EQUAL_INT16(step - 1, drawn->positions[0][0]);
            TEST_ASSERT_EQUAL_INT16(step - 1, drawn->nodes[0].bounds.lo.x);
            TEST_ASSERT_EQUAL_INT16(step + 1, drawn->nodes[0].bounds.hi.x);
            frame(0);
            TEST_ASSERT_EQUAL_PTR(drawn, scene_drawn_instances()[0].mesh);
            const int shifted = CENTER + step * SIZE / 20;
            TEST_ASSERT_EQUAL_HEX16(red, fx.pixels[CENTER * SIZE + shifted]);
        }
        TEST_ASSERT_EQUAL_HEX16(RGB565BE(CLEAR_RGB), fx.pixels[CENTER * SIZE + CENTER]);
        TEST_ASSERT_TRUE(renderer_set_skin(entity, skins[k], NULL));
        TEST_ASSERT_EQUAL_INT16(2, renderer_mesh(entity)->positions[0][0]);
        release_fixture();
    }
}

/* A skinned renderer is boxed too: each pose's refit moves its box with its
 * bounds, and the raster is handed that box. */
static void
test_a_skinned_renderer_s_world_box_follows_its_refit(void) {
    entity_t scene = rig_fixture("rig.skin4", NULL);
    const entity_t entity = entity_find(scene, name_hash("red"));
    const scene_renderer_t* row = &columns(scene)->renderers[scene_renderer_index(columns(scene), row_of(entity))];
    frame(0);
    for (int step = 1; step <= 3; step++) {
        scene_animation_step(columns(scene), RIG_DURATION_MS / RIG_TRAVEL);
        TEST_ASSERT_FLOAT_WITHIN(1e-5F, (float)(step - 1), row->world_bounds.lo.x);
        TEST_ASSERT_FLOAT_WITHIN(1e-5F, (float)(step + 1), row->world_bounds.hi.x);
        frame(0);
        TEST_ASSERT_EQUAL_PTR(&row->world_bounds, scene_drawn_instances()[0].world_bounds);
    }
}

static void
test_skin_split_inside_an_entity_matches_full_range(void) {
    entity_t scene = rig_fixture("rig.skin4", "rig.quad");
    const entity_t red = entity_find(scene, name_hash("red")), green = entity_find(scene, name_hash("green"));
    scene_animate_range(columns(scene), 0, columns(scene)->staged_count, RIG_DURATION_MS / 2,
                        &RENDER_SETTINGS_DEFAULT.anim);
    scene_skin_range(columns(scene), 0, 3);
    const entity_t entities[] = {red, green};
    for (size_t e = 0; e < sizeof entities / sizeof entities[0]; e++) {
        scene_skinned_renderer_t* skin = skin_of(entities[e]);
        r3d_skin_refit_nodes(&skin->output);
        const size_t bytes = r3d_skin_output_bytes(&skin->bind);
        fx.saved_skin[e] = malloc(bytes);
        TEST_ASSERT_NOT_NULL(fx.saved_skin[e]);
        memcpy(fx.saved_skin[e], skin->storage, bytes);
        memset(skin->storage, 0, bytes);
        TEST_ASSERT_TRUE(r3d_skin_output_init(&skin->bind, skin->storage, bytes, &skin->output));
    }
    scene_skin_range(columns(scene), 0, 1);
    scene_skin_range(columns(scene), 1, 2);
    for (size_t e = 0; e < sizeof entities / sizeof entities[0]; e++) {
        scene_skinned_renderer_t* skin = skin_of(entities[e]);
        r3d_skin_refit_nodes(&skin->output);
        TEST_ASSERT_EQUAL_MEMORY(fx.saved_skin[e], skin->storage, r3d_skin_output_bytes(&skin->bind));
    }
}

static void
test_attachment_count_mismatches_preserve_previous_components(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red"));
    const void* animator = columns(scene)->animators[row_of(entity)].storage;
    const void* skin = skin_of(entity)->storage;
    static const char* const clips[] = {"rig.move"};
    scene_failure_t why;
    TEST_ASSERT_FALSE(animator_set_clips(entity, "rig.short", clips, 1, &why));
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
    TEST_ASSERT_EQUAL_PTR(animator, columns(scene)->animators[row_of(entity)].storage);
    static const char* const mismatches[] = {"rig.shortj", "rig.quad"};
    for (size_t i = 0; i < sizeof mismatches / sizeof mismatches[0]; i++) {
        TEST_ASSERT_FALSE(renderer_set_skin(entity, mismatches[i], &why));
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
        TEST_ASSERT_EQUAL_PTR(skin, skin_of(entity)->storage);
        TEST_ASSERT_EQUAL_PTR(animator, columns(scene)->animators[row_of(entity)].storage);
    }
    TEST_ASSERT_TRUE(animator_set_clips(entity, "rig", clips, 1, &why));
    TEST_ASSERT_TRUE(renderer_set_skin(entity, "rig.skin4", &why));
}

static void
test_scene_open_refuses_shear_and_reflection_naming_the_entity(void) {
    fixture();
    asset_view_t entry;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&fx.pack, "test_pair", SCENE_ASSET, &entry));
    scene_asset_t asset;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(entry, &asset));
    scene_asset_transform_t* placement = (scene_asset_transform_t*)(uintptr_t)&asset.transforms[1];
    const scene_asset_transform_t saved = *placement;
    for (int reflected = 0; reflected <= 1; reflected++) {
        *placement = saved;
        if (reflected) {
            placement->linear.m[0][0] = -1;
        } else {
            placement->linear.m[0][1] = 0.5F;
        }
        scene_failure_t why;
        TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_pair"), &why));
        TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
        TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
        TEST_ASSERT_EQUAL_STRING("red", why.what);
    }
    *placement = saved;
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(scene_load_from(&fx.pack, "test_pair")));
}

static void
test_property_animation_moves_a_drawn_entity(void) {
    fixture();
    entity_t scene = show("test_pair");
    const entity_t entity = entity_find(scene, name_hash("red"));
    entity_set_enabled(entity_find(scene, name_hash("green")), false);
    static const char* const clips[] = {"property.move"};
    TEST_ASSERT_TRUE(animator_set_clips(entity, NULL, clips, 1, NULL));
    TEST_ASSERT_EQUAL_INT(0, columns(scene)->animators[row_of(entity)].layer.shown.joint_count);
    TEST_ASSERT_TRUE(animator_play(entity, 0, 0));
    render_context_main()->split.top_offset[0] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    TEST_ASSERT_TRUE(animator_seek(entity, ANIMATOR_CURRENT, 0));
    TEST_ASSERT_EQUAL_INT(JOB_SHARE_MIN - JOB_SHARE_EVEN, render_context_main()->split.top_offset[0]);
    frame(0);
    const uint16_t red = fx.pixels[CENTER * SIZE + CENTER];
    frame(RIG_DURATION_MS / 2);
    TEST_ASSERT_EQUAL_FLOAT(RIG_TRAVEL / 2, transform_local(entity).position.x);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(CLEAR_RGB), fx.pixels[CENTER * SIZE + CENTER]);
    TEST_ASSERT_EQUAL_HEX16(red, fx.pixels[CENTER * SIZE + CENTER + GREEN_PIXEL_OFFSET]);
    TEST_ASSERT_EQUAL_FLOAT(RIG_TRAVEL / 2, scene_drawn_instances()[0].model->m[0][3]);
}

static void
test_paused_camera_seek_wraps_or_clamps_and_invalidates_the_entity_matrix(void) {
    fixture();
    entity_t scene = show("test_flight");
    const entity_t camera = entity_find(scene, name_hash("camera"));
    TEST_ASSERT_TRUE(transform_local(camera).cached);
    const uint32_t duration_ms = animator_clip_duration_ms(camera, 0);
    TEST_ASSERT_TRUE(animator_set_paused(camera, ANIMATOR_CURRENT, true));
    TEST_ASSERT_TRUE(animator_seek(camera, ANIMATOR_CURRENT, duration_ms + duration_ms / 2));
    transformf_t sampled = transform_local(camera);
    TEST_ASSERT_EQUAL_FLOAT(2.5F, transformf_matrix(&sampled).m[0][3]);
    columns(scene)->animators[row_of(camera)].layer.current.playhead.wrap = ANIM_CLAMP;
    TEST_ASSERT_TRUE(animator_seek(camera, ANIMATOR_CURRENT, duration_ms + duration_ms / 2));
    TEST_ASSERT_EQUAL_FLOAT(5.0F, transform_local(camera).position.x);
    TEST_ASSERT_TRUE((columns(scene)->flags[row_of(camera)] & SCENE_FLAG_DIRTY) != 0);
}

static void
test_inactive_property_target_invalidates_its_entity_matrix(void) {
    fixture();
    show("test_solo");
    entity_t scene = load("test_pair");
    const entity_t owner = entity_find(scene, name_hash("camera"));
    const entity_t target = entity_find(scene, name_hash("red"));
    static const char* const clips[] = {"property.move"};
    TEST_ASSERT_TRUE(animator_set_clips(owner, NULL, clips, 1, NULL));
    TEST_ASSERT_TRUE(animator_play(owner, 0, 0));
    TEST_ASSERT_TRUE(transform_local(target).cached);
    columns(scene)->flags[row_of(target)] &= (uint8_t)~SCENE_FLAG_DIRTY;
    render_context_main()->split.top_offset[0] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    TEST_ASSERT_TRUE(animator_seek(owner, ANIMATOR_CURRENT, RIG_DURATION_MS / 2));
    TEST_ASSERT_EQUAL_INT(JOB_SHARE_MIN - JOB_SHARE_EVEN, render_context_main()->split.top_offset[0]);
    transformf_t sampled = transform_local(target);
    TEST_ASSERT_EQUAL_FLOAT(RIG_TRAVEL / 2, transformf_matrix(&sampled).m[0][3]);
    TEST_ASSERT_TRUE((columns(scene)->flags[row_of(target)] & SCENE_FLAG_DIRTY) != 0);
}

static void
test_unchanged_poses_skip_skinning_and_refit(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red"));
    scene_animation_step(columns(scene), RIG_DURATION_MS / 4);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    scene_animation_step(columns(scene), RIG_DURATION_MS / 4);
    TEST_ASSERT_FALSE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_EQUAL_INT16(0, renderer_mesh(entity)->positions[0][0]);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, false));
    entity_set_enabled(entity, false);
    scene_animation_step(columns(scene), RIG_DURATION_MS / 4);
    TEST_ASSERT_FALSE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_EQUAL_UINT32(RIG_DURATION_MS / 4,
                             columns(scene)->animators[row_of(entity)].layer.current.playhead.t_ms);
    entity_set_enabled(entity, true);
    scene_animation_step(columns(scene), RIG_DURATION_MS / 4);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_EQUAL_INT16(1, renderer_mesh(entity)->positions[0][0]);
}

static void
test_previous_slot_pause_and_empty_or_frozen_controls(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red"));
    TEST_ASSERT_FALSE(animator_seek(entity, ANIMATOR_PREVIOUS, 0));
    TEST_ASSERT_FALSE(animator_set_speed(entity, ANIMATOR_PREVIOUS, 1));
    TEST_ASSERT_FALSE(animator_set_paused(entity, ANIMATOR_PREVIOUS, true));
    scene_animation_step(columns(scene), RIG_DURATION_MS / 4);
    TEST_ASSERT_TRUE(animator_play(entity, 1, RIG_DURATION_MS));
    TEST_ASSERT_TRUE(animator_seek(entity, ANIMATOR_PREVIOUS, RIG_DURATION_MS / 4));
    TEST_ASSERT_TRUE(animator_set_speed(entity, ANIMATOR_PREVIOUS, 2));
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_PREVIOUS, true));
    scene_animation_step(columns(scene), RIG_DURATION_MS / 4);
    TEST_ASSERT_EQUAL_UINT32(RIG_DURATION_MS / 4,
                             columns(scene)->animators[row_of(entity)].layer.previous.playhead.t_ms);
    TEST_ASSERT_EQUAL_UINT32(RIG_DURATION_MS / 4,
                             columns(scene)->animators[row_of(entity)].layer.current.playhead.t_ms);
    TEST_ASSERT_TRUE(animator_play(entity, 0, RIG_DURATION_MS));
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].layer.frozen_previous);
    TEST_ASSERT_FALSE(animator_seek(entity, ANIMATOR_PREVIOUS, 0));
    TEST_ASSERT_FALSE(animator_set_speed(entity, ANIMATOR_PREVIOUS, 1));
    TEST_ASSERT_FALSE(animator_set_paused(entity, ANIMATOR_PREVIOUS, true));
}

static void
test_animator_queries_and_controls_refuse_missing_or_out_of_range(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red")), empty = entity_find(scene, name_hash("green"));
    TEST_ASSERT_EQUAL_INT(2, animator_clip_count(entity));
    TEST_ASSERT_EQUAL_STRING("rig.move", animator_clip_name(entity, 0));
    TEST_ASSERT_EQUAL_UINT32(RIG_DURATION_MS, animator_clip_duration_ms(entity, 0));
    TEST_ASSERT_EQUAL_FLOAT((float)RIG_GROUND_MM_S / (float)ANIM_TRACKS_GROUND_PER_M,
                            animator_clip_ground_mps(entity, 0));
    TEST_ASSERT_EQUAL_INT(0, animator_clip_count(empty));
    TEST_ASSERT_NULL(animator_clip_name(empty, 0));
    TEST_ASSERT_EQUAL_UINT32(0, animator_clip_duration_ms(empty, 0));
    TEST_ASSERT_EQUAL_FLOAT(0.0F, animator_clip_ground_mps(empty, 0));
    TEST_ASSERT_FALSE(animator_play(empty, 0, 0));
    TEST_ASSERT_FALSE(animator_seek(empty, ANIMATOR_CURRENT, 0));
    TEST_ASSERT_FALSE(animator_set_paused(empty, ANIMATOR_CURRENT, true));
    TEST_ASSERT_FALSE(animator_set_speed(empty, ANIMATOR_CURRENT, 1));
    for (int clip = -1; clip <= 2; clip += 3) {
        TEST_ASSERT_NULL(animator_clip_name(entity, clip));
        TEST_ASSERT_EQUAL_UINT32(0, animator_clip_duration_ms(entity, clip));
        TEST_ASSERT_EQUAL_FLOAT(0.0F, animator_clip_ground_mps(entity, clip));
        TEST_ASSERT_FALSE(animator_play(entity, clip, 0));
    }
}

static void
test_set_transform_reads_back_exactly_and_drives_placement(void) {
    fixture();
    entity_t scene = show("test_pair");
    const entity_t entity = entity_find(scene, name_hash("red"));
    transformf_t pose = transformf_identity();
    transformf_set_position(&pose, (vec3f_t){2, 3, 4});
    transformf_set_scale(&pose, (vec3f_t){2, 3, 4});
    transformf_set_rotation(&pose, quatf_from_axis_angle((vec3f_t){1, 2, 3}, 0.5F));
    transform_set_local(entity, pose);
    const transformf_t stored = transform_local(entity);

    TEST_ASSERT_EQUAL_MEMORY(&pose, &stored, sizeof pose);
    const mat4f_t want = transformf_compute_matrix(&pose);
    frame(0);
    const mat4f_t* model = scene_drawn_instances()[0].model;
    TEST_ASSERT_EQUAL_MEMORY(&want, model, sizeof want);
}

static void
test_scene_adopts_its_pack_probe_grid(void) {
    fixture();
    entity_t root = load("test_skin");
    TEST_ASSERT_NULL(scene_probes(root));
    scene_release(root);
    const uint32_t total = make_pack(fx.bytes, &SKIN_OPTIONS, true);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, total));
    root = load("test_skin");
    const sh_probes_t* probes = scene_probes(root);
    TEST_ASSERT_NOT_NULL(probes);
    TEST_ASSERT_EQUAL_FLOAT(2, sh_probes_sample(probes, vec3f_zero()).c[0].x);
    entity_t other = load("test_pair");
    TEST_ASSERT_NOT_NULL(scene_probes(other));
    TEST_ASSERT_EQUAL_FLOAT(1, sh_probes_sample(scene_probes(other), vec3f_zero()).c[0].x);
    entity_t missing = load("test_solo");
    TEST_ASSERT_NULL(scene_probes(missing));
    scene_release(root);
    TEST_ASSERT_NULL(scene_probes(ENTITY_NONE));
    scene_unload_all();
    char longest[ASSET_NAME_MAX];
    memset(longest, 's', sizeof longest - 1);
    longest[sizeof longest - 1] = '\0';
    scene_spec_t* spec = malloc(sizeof *spec);
    TEST_ASSERT_NOT_NULL(spec);
    *spec = (scene_spec_t){.id = longest, .entity_count = 1, .entities = {{"root", IDENTITY}}};
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, 1);
    make_scene_entry(test_pack_add(&pack, longest, SCENE_ASSET, scene_entry_size(spec)), spec);
    free(spec);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
    root = load(longest);
    TEST_ASSERT_NULL(scene_probes(root));
}

static void
test_probes_sample_last_resolved_bounds_without_allocating(void) {
    static const int16_t coefficients[1][SH_PROBES_COMPONENTS] = {{1}};
    static const sh_probes_t probes = {.dims = {1, 1, 1}, .scale = 1, .coefficients = coefficients};
    fixture_with_skin(&SKIN_OPTIONS);
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    (void)scene_bounds(root);
    scene_renderer_t* renderer = &scene->renderers[scene_renderer_index(scene, row_of(entity))];
    const box3f_t bounds = renderer->world_bounds;
    const size_t fast = memory_free_bytes(MEMORY_INTERNAL), slow = memory_free_bytes(MEMORY_PSRAM);
    scene_set_probes(root, &probes);
    transformf_t pose = transform_local(entity);
    transformf_set_position(&pose, (vec3f_t){RIG_TRAVEL, 0, 0});
    transform_set_local(entity, pose);
    scene_animation_step(scene, 0);
    TEST_ASSERT_EQUAL_MEMORY(&bounds, &renderer->world_bounds, sizeof bounds);
    TEST_ASSERT_EQUAL_UINT(fast, memory_free_bytes(MEMORY_INTERNAL));
    TEST_ASSERT_EQUAL_UINT(slow, memory_free_bytes(MEMORY_PSRAM));
    (void)scene_bounds(root);
    TEST_ASSERT_GREATER_THAN_FLOAT(bounds.lo.x, renderer->world_bounds.lo.x);
}

static void
test_probes_sample_the_half_scale_skin_centre(void) {
    enum { ORIGIN_LIGHT = 1, CENTRE_LIGHT = 4, UNSCALED_LIGHT = 8 };

    static const int16_t coefficients[][SH_PROBES_COMPONENTS] = {{ORIGIN_LIGHT}, {CENTRE_LIGHT}, {UNSCALED_LIGHT}};
    static const sh_probes_t grid = {
        .dims = {3, 1, 1}, .spacing = {RIG_TRAVEL / 4.0F, 1, 1}, .scale = 0.125F, .coefficients = coefficients};
    const entity_t root = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    const scene_skinned_renderer_t* skin = skin_of(entity);
    const float scale = 0.5F;
    transformf_t pose = transform_local(root);
    transformf_set_scale(&pose, vec3f_scale(vec3f_one(), scale));
    transform_set_local(root, pose);
    TEST_ASSERT_TRUE(animator_seek(entity, ANIMATOR_CURRENT, RIG_DURATION_MS / 2));
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    frame(0);
    const scene_renderer_t* renderer = &scene->renderers[scene_renderer_index(scene, row_of(entity))];
    TEST_ASSERT_EQUAL_FLOAT(RIG_TRAVEL * scale / 2, box3f_centre(renderer->world_bounds).x);

    scene_set_probes(root, &grid);
    scene_animation_step(scene, 0);
    uint8_t sampled[RIG_VERTICES][R3D_SKIN_LIGHT_CHANNELS];
    memcpy(sampled, skin->colors, sizeof sampled);
    sh_probes_t uniform = {.dims = {1, 1, 1}, .scale = grid.scale};
    for (size_t i = 0; i < sizeof coefficients / sizeof coefficients[0]; i++) {
        uniform.coefficients = &coefficients[i];
        scene_set_probes(root, &uniform);
        scene_animation_step(scene, 0);
        if (i == 1) {
            TEST_ASSERT_EQUAL_MEMORY(sampled, skin->colors, sizeof sampled);
        } else {
            TEST_ASSERT_NOT_EQUAL(0, memcmp(sampled, skin->colors, sizeof sampled));
        }
    }
    scene_set_probes(root, NULL);
}

static void
test_light_modes_with_and_without_probes(void) {
    static const int16_t coefficients[1][SH_PROBES_COMPONENTS] = {{1}};
    static const sh_probes_t probes = {.dims = {1, 1, 1}, .scale = 1, .coefficients = coefficients};
    static const skin_light_mode_t modes[] = {SKIN_LIGHT_DIRECT, SKIN_LIGHT_RENORMALISED, SKIN_LIGHT_TABLE};
    for (size_t mode = 0; mode < sizeof modes / sizeof modes[0]; mode++) {
        const entity_t root = rig_fixture("rig.skin2", NULL);
        const entity_t entity = entity_find(root, name_hash("red"));
        const entity_t sun = entity_find(root, name_hash("camera"));
        scene_t* scene = columns(root);
        scene_skinned_renderer_t* skin = skin_of(entity);
        TEST_ASSERT_EQUAL_INT(LIGHT_MODE_REALTIME, light_mode(entity));
        TEST_ASSERT_TRUE(light_set_mode(sun, LIGHT_MODE_BAKED));
        TEST_ASSERT_EQUAL_FLOAT(SCENE_LIGHT_INTENSITY_DEFAULT, light_intensity(sun));
        TEST_ASSERT_FALSE(light_set_mode(sun, (light_mode_t)-1));
        TEST_ASSERT_FALSE(light_set_mode(sun, (light_mode_t)(LIGHT_MODE_BAKED + 1)));
        TEST_ASSERT_EQUAL_INT(LIGHT_MODE_BAKED, light_mode(sun));
        TEST_ASSERT_TRUE(light_set_intensity(sun, 1));
        transformf_t pose = transform_local(sun);
        pose.rotation = quatf_from_euler((vec3f_t){MATH_PI / 2, 0, 0});
        transform_set_local(sun, pose);
        TEST_ASSERT_TRUE(skin_set_light_mode(entity, modes[mode]));
        scene_animation_step(scene, 0);
        uint8_t direct[RIG_VERTICES][R3D_SKIN_LIGHT_CHANNELS];
        memcpy(direct, skin->colors, sizeof direct);
        TEST_ASSERT_GREATER_THAN_UINT8(0, direct[0][0]);
        TEST_ASSERT_EQUAL_INT(1, scene->world_lights.count);
        scene_set_probes(root, &probes);
        scene_animation_step(scene, 0);
        uint8_t probe_only[RIG_VERTICES][R3D_SKIN_LIGHT_CHANNELS];
        memcpy(probe_only, skin->colors, sizeof probe_only);
        TEST_ASSERT_EQUAL_INT(0, scene->world_lights.count);
        TEST_ASSERT_TRUE(light_set_intensity(sun, 0));
        scene_animation_step(scene, 0);
        TEST_ASSERT_EQUAL_MEMORY(probe_only, skin->colors, sizeof probe_only);
        TEST_ASSERT_TRUE(light_set_intensity(sun, 1));
        TEST_ASSERT_TRUE(light_set_mode(sun, LIGHT_MODE_REALTIME));
        scene_animation_step(scene, 0);
        TEST_ASSERT_EQUAL_INT(1, scene->world_lights.count);
        TEST_ASSERT_GREATER_THAN_UINT8(probe_only[0][0], skin->colors[0][0]);
        TEST_ASSERT_TRUE(light_set_mode(sun, LIGHT_MODE_BAKED));
        scene_animation_step(scene, 0);
        TEST_ASSERT_EQUAL_MEMORY(probe_only, skin->colors, sizeof probe_only);
        scene_set_probes(root, NULL);
        scene_animation_step(scene, 0);
        TEST_ASSERT_EQUAL_INT(1, scene->world_lights.count);
        TEST_ASSERT_EQUAL_MEMORY(direct, skin->colors, sizeof direct);
        release_fixture();
    }
}

static void
test_old_light_pack_defaults_to_realtime(void) {
    fixture();
    const entity_t root = load("test_lit");
    const entity_t sun = entity_find(root, name_hash("sun"));
    TEST_ASSERT_EQUAL_INT(LIGHT_MODE_REALTIME, light_mode(sun));
    TEST_ASSERT_EQUAL_INT(LIGHT_MODE_REALTIME, light_mode(ENTITY_NONE));
}

static void
test_contact_light_choice_and_shadow_invalidation(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    vec3f_t light = scene_contact_light(scene, vec3f_zero(), &scene, 1);
    TEST_ASSERT_EQUAL_FLOAT(1, light.y);
    static const int16_t coefficients[1][SH_PROBES_COMPONENTS] = {{0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1}};
    static const sh_probes_t probes = {.dims = {1, 1, 1}, .scale = 1, .coefficients = coefficients};
    scene_set_probes(root, &probes);
    light = scene_contact_light(scene, vec3f_zero(), &scene, 1);
    TEST_ASSERT_FLOAT_WITHIN(0.001F, 1, light.x);
    const entity_t other = entity_find(root, name_hash("lamp"));
    TEST_ASSERT_TRUE(light_set_color(entity, vec3f_unit_x()));
    TEST_ASSERT_TRUE(light_set_intensity(entity, 1));
    TEST_ASSERT_TRUE(light_set_color(other, vec3f_unit_y()));
    TEST_ASSERT_TRUE(light_set_intensity(other, 1));
    transformf_t other_pose = transform_local(other);
    transformf_set_rotation(&other_pose, quatf_from_axis_angle(vec3f_unit_x(), MATH_PI / 2));
    transform_set_local(other, other_pose);
    light = scene_contact_light(scene, vec3f_zero(), &scene, 1);
    TEST_ASSERT_FLOAT_WITHIN(0.001F, 1, light.z);
    (void)scene_bounds(root);
    TEST_ASSERT_TRUE(light_set_intensity(entity, 1));
    scene_lights_prepare(scene);
    render_context_main()->partial.kept = true;
    transformf_t pose = transform_local(entity);
    transformf_set_rotation(&pose, quatf_from_axis_angle(vec3f_unit_x(), MATH_PI / 4));
    transform_set_local(entity, pose);
    scene_lights_prepare(scene);
    TEST_ASSERT_TRUE(render_context_main()->partial.kept);
    scene_contact_t contact = {0};
    contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(entity, &contact);
    contact.warp = true;
    scene_set_contact(entity, &contact);
    render_context_main()->partial.kept = true;
    scene_lights_prepare(scene);
    TEST_ASSERT_TRUE(render_context_main()->partial.kept);
    transformf_set_rotation(&pose, quatf_from_axis_angle(vec3f_unit_x(), MATH_PI / 3));
    transform_set_local(entity, pose);
    scene_lights_prepare(scene);
    TEST_ASSERT_TRUE(render_context_main()->partial.kept);
    render_context_main()->partial.kept = true;
    TEST_ASSERT_TRUE(light_set_intensity(entity, 2));
    scene_lights_prepare(scene);
    TEST_ASSERT_TRUE(render_context_main()->partial.kept);
    contact = (scene_contact_t){0, 0, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(entity, &contact);
    render_context_main()->partial.kept = true;
    transformf_set_rotation(&pose, quatf_identity());
    transform_set_local(entity, pose);
    scene_lights_prepare(scene);
    TEST_ASSERT_TRUE(render_context_main()->partial.kept);
}

static void
test_disabled_contact_skips_silhouette_and_warp_work(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    scene_resolve(scene);
    scene_skinned_renderer_t* skin = skin_of(entity);
    scene_contact_t contact = {0};
    contact.warp = true;
    scene_set_contact(entity, &contact);
    contact = (scene_contact_t){0, 0, SCENE_CONTACT_SILHOUETTE, contact.warp};
    scene_set_contact(entity, &contact);
    scene_animation_repose(scene, 0);
    TEST_ASSERT_NULL(skin->contact_joints);
    TEST_ASSERT_NULL(skin->contact_mask.coverage);
    contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(entity, &contact);
    contact = (scene_contact_t){0, 0, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(entity, &contact);
    contact.warp = false;
    scene_set_contact(entity, &contact);
}

static void
test_contact_joints_allocate_only_for_silhouette(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    show("test_pair");
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_resolve(columns(root));
    scene_skinned_renderer_t* skin = skin_of(entity);
    TEST_ASSERT_NULL(skin->contact_joints);
    scene_contact_t contact = {0};
    contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(entity, &contact);
    TEST_ASSERT_NULL(skin->contact_joints);
    contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_FEET, contact.warp};
    scene_set_contact(entity, &contact);
    TEST_ASSERT_NULL(skin->contact_joints);
    contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_SILHOUETTE, contact.warp};
    scene_set_contact(entity, &contact);
    frame(0);
    TEST_ASSERT_NOT_NULL(skin->contact_joints);
    TEST_ASSERT_NOT_NULL(skin->contact_mask.coverage);
    entity_set_enabled(entity, false);
    TEST_ASSERT_NULL(skin->contact_joints);
    TEST_ASSERT_NULL(skin->contact_mask.coverage);
}

/* Not inlined, like the helpers below it: their temporaries stay off the frame chain of the test that draws. */
static __attribute__((noinline)) void
turn_entity(entity_t entity, vec3f_t axis, float angle) {
    transformf_t pose = transform_local(entity);
    transformf_set_rotation(&pose, quatf_from_axis_angle(axis, angle));
    transform_set_local(entity, pose);
}

static __attribute__((noinline)) void
set_contact_shape(entity_t entity, float strength, scene_contact_shape_t shape, bool warp) {
    const scene_contact_t contact = {0, strength, shape, warp};
    scene_set_contact(entity, &contact);
}

/* `saved` is the mask of `entity` at rest: its contact bounds sit inside the renderer's, and after a move
 * the blob follows while the mask stays as it was. */
static __attribute__((noinline)) void
assert_contact_follows_a_move(scene_t* scene, entity_t entity, const uint8_t* saved) {
    scene_skinned_renderer_t* skin = skin_of(entity);
    scene_renderer_t* r = &scene->renderers[scene_renderer_index(scene, row_of(entity))];
    const box3f_t bounds = scene_contact_bounds(scene, r, vec3f_unit_y());
    TEST_ASSERT_GREATER_OR_EQUAL_FLOAT(bounds.lo.x, r->world_bounds.lo.x);
    TEST_ASSERT_GREATER_OR_EQUAL_FLOAT(bounds.lo.z, r->world_bounds.lo.z);
    TEST_ASSERT_LESS_OR_EQUAL_FLOAT(bounds.hi.x, r->world_bounds.hi.x);
    TEST_ASSERT_LESS_OR_EQUAL_FLOAT(bounds.hi.z, r->world_bounds.hi.z);
    contact_blob_t before, after;
    TEST_ASSERT_TRUE(scene_contact_blob(scene, r, vec3f_unit_y(), &before));
    transformf_t moved = transform_local(entity);
    moved.position.x += RIG_TRAVEL;
    transform_set_local(entity, moved);
    scene_resolve(scene);
    TEST_ASSERT_TRUE(scene_contact_blob(scene, r, vec3f_unit_y(), &after));
    TEST_ASSERT_FLOAT_WITHIN(0.001F, before.centre.x + RIG_TRAVEL, after.centre.x);
    TEST_ASSERT_EQUAL_MEMORY(saved, skin->contact_mask.coverage, CONTACT_MASK_BYTES);
    const box3f_t moved_bounds = scene_contact_bounds(scene, r, vec3f_unit_y());
    TEST_ASSERT_GREATER_OR_EQUAL_FLOAT(moved_bounds.lo.x, after.centre.x - after.u.x);
    TEST_ASSERT_LESS_OR_EQUAL_FLOAT(moved_bounds.hi.x, after.centre.x + after.u.x);
}

static void
test_silhouette_mask_repose_and_lifetime(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    show("test_pair");
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    turn_entity(entity, vec3f_unit_x(), MATH_PI / 4);
    scene_resolve(scene);
    scene_skinned_renderer_t* skin = skin_of(entity);
    TEST_ASSERT_NULL(skin->contact_mask.coverage);
    set_contact_shape(entity, 1, SCENE_CONTACT_SILHOUETTE, false);
    frame(0);
    TEST_ASSERT_NOT_NULL(skin->contact_mask.coverage);
    uint8_t* saved = malloc(CONTACT_MASK_BYTES);
    TEST_ASSERT_NOT_NULL(saved);
    memcpy(saved, skin->contact_mask.coverage, CONTACT_MASK_BYTES);
    memset(skin->contact_mask.coverage, UINT8_MAX, CONTACT_MASK_BYTES);
    frame(0);
    TEST_ASSERT_EQUAL_UINT8(UINT8_MAX, skin->contact_mask.coverage[0]);
    scene->animators[row_of(entity)].dirty = true;
    frame(0);
    TEST_ASSERT_EQUAL_MEMORY(saved, skin->contact_mask.coverage, CONTACT_MASK_BYTES);
    assert_contact_follows_a_move(scene, entity, saved);
    free(saved);
    entity_set_enabled(entity, false);
    TEST_ASSERT_NULL(skin->contact_mask.coverage);
}

static void
test_silhouette_mask_refreshes_when_paused_mover_rotates(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    show("test_pair");
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    scene_resolve(scene);
    scene_contact_t contact = {0};
    contact = (scene_contact_t){0, 1, SCENE_CONTACT_SILHOUETTE, contact.warp};
    scene_set_contact(entity, &contact);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    frame(0);
    scene_skinned_renderer_t* skin = skin_of(entity);
    memset(skin->contact_mask.coverage, UINT8_MAX, CONTACT_MASK_BYTES);
    transformf_t pose = transform_local(entity);
    transformf_set_rotation(&pose, quatf_from_axis_angle(vec3f_unit_y(), MATH_PI / 4));
    transform_set_local(entity, pose);
    frame(0);
    TEST_ASSERT_NOT_EQUAL(UINT8_MAX, skin->contact_mask.coverage[0]);
}

static void
test_silhouette_allocation_failure_uses_blob(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    show("test_pair");
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    scene_skins_settle(scene);
    frame(0);
    scene_skinned_renderer_t* skin = skin_of(entity);
    scene_fail_allocation_after = 0;
    scene_contact_t contact = {0};
    contact = (scene_contact_t){0, 1, SCENE_CONTACT_SILHOUETTE, contact.warp};
    scene_set_contact(entity, &contact);
    frame(0);
    scene_fail_allocation_after = -1;
    TEST_ASSERT_NULL(skin->contact_mask.coverage);
    TEST_ASSERT_TRUE(skin->contact_mask_failed);
    scene_renderer_t* r = &scene->renderers[scene_renderer_index(scene, row_of(entity))];
    r->world_bounds = (box3f_t){{-1, 0, -1}, {1, 2, 1}};
    contact_blob_t silhouette, blob;
    TEST_ASSERT_TRUE(scene_contact_blob(scene, r, vec3f_unit_y(), &silhouette));
    TEST_ASSERT_NULL(silhouette.mask);
    contact = (scene_contact_t){0, 1, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(entity, &contact);
    TEST_ASSERT_TRUE(scene_contact_blob(scene, r, vec3f_unit_y(), &blob));
    TEST_ASSERT_EQUAL_MEMORY(&silhouette, &blob, sizeof blob);
    contact = (scene_contact_t){0, 1, SCENE_CONTACT_SILHOUETTE, contact.warp};
    scene_set_contact(entity, &contact);
    entity_set_enabled(entity, false);
    TEST_ASSERT_FALSE(skin->contact_mask_failed);
    entity_set_enabled(entity, true);
    frame(0);
    TEST_ASSERT_NOT_NULL(skin->contact_mask.coverage);
}

static void
test_contact_default_is_unwarped(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    scene_renderer_t* r = &scene->renderers[scene_renderer_index(scene, row_of(entity))];
    scene_skins_settle(scene);
    scene_contact_t contact = {0};
    contact = (scene_contact_t){0, 1, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(entity, &contact);
    r->world_bounds = (box3f_t){{-1, 0, -2}, {1, 2, 2}};
    contact_blob_t blob;
    TEST_ASSERT_TRUE(scene_contact_blob(scene, r, vec3f_unit_x(), &blob));
    TEST_ASSERT_EQUAL_FLOAT(0, blob.centre.x);
    TEST_ASSERT_EQUAL_FLOAT(1, blob.u.x);
    TEST_ASSERT_EQUAL_FLOAT(1, blob.v.z);
    const box3f_t unwarped = scene_contact_bounds(scene, r, vec3f_unit_x());
    TEST_ASSERT_EQUAL_FLOAT(-1, unwarped.lo.x);
    TEST_ASSERT_EQUAL_FLOAT(1, unwarped.hi.x);
    TEST_ASSERT_EQUAL_FLOAT(0, unwarped.lo.y);
    TEST_ASSERT_EQUAL_FLOAT(0, unwarped.hi.y);
    render_context_main()->partial.kept = true;
    contact.warp = true;
    scene_set_contact(entity, &contact);
    TEST_ASSERT_FALSE(render_context_main()->partial.kept);
    TEST_ASSERT_TRUE(r->changed);
    const box3f_t warped = scene_contact_bounds(scene, r, vec3f_unit_x());
    TEST_ASSERT_TRUE(warped.lo.x < unwarped.lo.x);
    contact.warp = false;
    scene_set_contact(entity, &contact);
    const box3f_t again = scene_contact_bounds(scene, r, vec3f_unit_x());
    TEST_ASSERT_EQUAL_MEMORY(&unwarped, &again, sizeof again);
}

static void
test_feet_follow_pose_without_height_fade(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    scene_skins_settle(scene);
    scene_contact_t contact = {0};
    contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_FEET, contact.warp};
    scene_set_contact(entity, &contact);
    scene_renderer_t* r = &scene->renderers[scene_renderer_index(scene, row_of(entity))];
    scene_skinned_renderer_t* skin = skin_of(entity);
    skin->contacts = (skin_contacts_t){.count = 2, .joints = {0, 1}, .radius = SKIN_CONTACT_RADIUS_FRACTION};
    contact_blob_t* blobs = calloc(SKIN_CONTACTS_MAX, sizeof *blobs);
    TEST_ASSERT_NOT_NULL(blobs);
    const float radius = skin->contacts.radius;

    enum { POSES = 3 };

    for (int pose = 0; pose < POSES; pose++) {
        for (int i = 0; i < skin->contacts.count; i++) {
            mat4f_t* model = &skin->model[skin->contacts.joints[i]];
            model->m[0][3] += pose;
            model->m[1][3] += pose;
        }
        TEST_ASSERT_EQUAL_INT(skin->contacts.count, scene_contact_blobs(scene, r, vec3f_unit_x(), blobs));
        const box3f_t bounds = scene_contact_bounds(scene, r, vec3f_unit_x());
        for (int i = 0; i < skin->contacts.count; i++) {
            const vec3f_t joint = mat4f_apply(&skin->model[skin->contacts.joints[i]], vec3f_zero());
            TEST_ASSERT_EQUAL_FLOAT(joint.x, blobs[i].centre.x);
            TEST_ASSERT_EQUAL_FLOAT(joint.z, blobs[i].centre.z);
            TEST_ASSERT_EQUAL_FLOAT(0, blobs[i].centre.y);
            TEST_ASSERT_EQUAL_FLOAT(radius, blobs[i].u.x);
            TEST_ASSERT_EQUAL_FLOAT(radius, blobs[i].v.z);
            TEST_ASSERT_EQUAL_FLOAT(SCENE_CONTACT_STRENGTH_DEFAULT, blobs[i].strength);
            TEST_ASSERT_TRUE(bounds.lo.x <= joint.x - radius && bounds.hi.x >= joint.x + radius);
            TEST_ASSERT_TRUE(bounds.lo.z <= joint.z - radius && bounds.hi.z >= joint.z + radius);
        }
    }
    contact.warp = true;
    scene_set_contact(entity, &contact);
    const vec3f_t light = vec3f_normalize(vec3f_one());
    TEST_ASSERT_EQUAL_INT(skin->contacts.count, scene_contact_blobs(scene, r, light, blobs));
    const box3f_t bounds = scene_contact_bounds(scene, r, light);
    for (int i = 0; i < skin->contacts.count; i++) {
        const vec3f_t joint = mat4f_apply(&skin->model[skin->contacts.joints[i]], vec3f_zero());
        r->world_bounds = (box3f_t){{joint.x - radius, 0, joint.z - radius}, {joint.x + radius, 0, joint.z + radius}};
        contact_blob_t blob;
        contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, contact.warp};
        scene_set_contact(entity, &contact);
        TEST_ASSERT_TRUE(scene_contact_blob(scene, r, light, &blob));
        TEST_ASSERT_EQUAL_MEMORY(&blob, &blobs[i], sizeof blob);
        const float x = fabsf(blob.u.x) + fabsf(blob.v.x), z = fabsf(blob.u.z) + fabsf(blob.v.z);
        TEST_ASSERT_TRUE(bounds.lo.x <= blob.centre.x - x && bounds.hi.x >= blob.centre.x + x);
        TEST_ASSERT_TRUE(bounds.lo.z <= blob.centre.z - z && bounds.hi.z >= blob.centre.z + z);
    }
    free(blobs);
}

/* A corner on the bounds' own edge may land a rounding step outside it: the device
 * rounds the corner and the bounds through different operation orders. */
#define CONTACT_CORNER_SLACK 1e-5F

static void
assert_contact_warp(scene_t* scene, scene_renderer_t* r, vec3f_t light, bool warp) {
    contact_blob_t blob;
    TEST_ASSERT_TRUE(scene_contact_blob(scene, r, light, &blob));
    const box3f_t bounds = scene_contact_bounds(scene, r, light);
    const float elevation = warp ? fmaxf(light.y, CONTACT_LIGHT_ELEVATION_MIN) : 1;
    const float area = vec3f_length(vec3f_cross(blob.u, blob.v));
    const vec2f_t reach = scene_contact_reach(scene, r);
    TEST_ASSERT_FLOAT_WITHIN(0.001F, reach.x * reach.y / elevation, area);
    TEST_ASSERT_TRUE(blob.centre.x * light.x + blob.centre.z * light.z <= 0);
    static const int8_t signs[][2] = {{-1, -1}, {1, -1}, {1, 1}, {-1, 1}};
    for (size_t i = 0; i < sizeof signs / sizeof signs[0]; i++) {
        const vec3f_t p =
            vec3f_add(blob.centre, vec3f_add(vec3f_scale(blob.u, signs[i][0]), vec3f_scale(blob.v, signs[i][1])));
        TEST_ASSERT_TRUE(p.x >= bounds.lo.x - CONTACT_CORNER_SLACK && p.x <= bounds.hi.x + CONTACT_CORNER_SLACK);
        TEST_ASSERT_TRUE(p.z >= bounds.lo.z - CONTACT_CORNER_SLACK && p.z <= bounds.hi.z + CONTACT_CORNER_SLACK);
    }
}

static void
test_contact_warp_and_bounds_sweep(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    const entity_t root = load("test_skin");
    const entity_t entity = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    scene_renderer_t* r = &scene->renderers[scene_renderer_index(scene, row_of(entity))];
    scene_skins_settle(scene);
    static const scene_contact_shape_t shapes[] = {SCENE_CONTACT_BLOB, SCENE_CONTACT_SILHOUETTE};
    for (int warp = 0; warp <= 1; warp++) {
        for (size_t shape = 0; shape < sizeof shapes / sizeof shapes[0]; shape++) {
            scene_contact_t contact = {0};
            contact = (scene_contact_t){0, 1, shapes[shape], contact.warp};
            scene_set_contact(entity, &contact);
            contact.warp = warp != 0;
            scene_set_contact(entity, &contact);
            r->world_bounds = (box3f_t){{-1, 0, -2}, {1, 2, 2}};

            enum { ELEVATIONS = 10, DIRECTIONS = 8 };

            for (int az = 0; az < DIRECTIONS; az++) {
                for (int el = 0; el <= ELEVATIONS; el++) {
                    const float e = (float)el / ELEVATIONS;
                    const float angle = 2 * MATH_PI * az / DIRECTIONS;
                    const vec3f_t light = {sqrtf(1 - e * e) * cosf(angle), e, sqrtf(1 - e * e) * sinf(angle)};
                    assert_contact_warp(scene, r, light, warp != 0);
                }
            }
        }
    }
}

/* The drawn bounds of the mover's renderer `r` take in its contact under `light`, to 0.001. */
static __attribute__((noinline)) void
assert_drawn_bounds_take_in_the_contact(scene_t* scene, scene_renderer_t* r, vec3f_t light) {
    const box3f_t bounds = box3f_union(r->world_bounds, scene_contact_bounds(scene, r, light));
    TEST_ASSERT_FLOAT_WITHIN(0.001F, bounds.hi.x, r->drawn_bounds.hi.x);
    TEST_ASSERT_FLOAT_WITHIN(0.001F, bounds.lo.x, r->drawn_bounds.lo.x);
    TEST_ASSERT_FLOAT_WITHIN(0.001F, bounds.lo.z, r->drawn_bounds.lo.z);
}

/* The blob cast along `light` lies on the far side of the mover from `towards`. */
static __attribute__((noinline)) void
assert_blob_faces_away(scene_t* scene, scene_renderer_t* r, vec3f_t light, vec3f_t towards) {
    contact_blob_t blob;
    TEST_ASSERT_TRUE(scene_contact_blob(scene, r, light, &blob));
    TEST_ASSERT_TRUE(blob.centre.x * towards.x + blob.centre.z * towards.z <= 0);
}

/* The contact light `scene` picks at `at` among `drawn` is `want`, exactly. */
static __attribute__((noinline)) void
assert_contact_light_is(vec3f_t want, scene_t* scene, vec3f_t at, scene_t* const* drawn) {
    const vec3f_t got = scene_contact_light(scene, at, drawn, 2);
    TEST_ASSERT_EQUAL_MEMORY(&want, &got, sizeof got);
}

static void
test_contact_receiver_light_and_bounds(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    const entity_t receiver_root = show("test_pair");
    const entity_t mover_root = load("test_skin");
    const entity_t sun = entity_find(receiver_root, name_hash("red"));
    const entity_t mover = entity_find(mover_root, name_hash("red"));
    scene_t* receiver = columns(receiver_root);
    scene_t* scene = columns(mover_root);
    TEST_ASSERT_TRUE(light_set_intensity(sun, 1));
    TEST_ASSERT_TRUE(light_set_intensity(mover, 2));
    turn_entity(sun, vec3f_unit_z(), MATH_PI / 3);
    set_contact_shape(mover, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, false);
    set_contact_shape(mover, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, true);
    frame(0);
    scene_renderer_t* r = &scene->renderers[scene_renderer_index(scene, row_of(mover))];
    const vec3f_t want = scene_light_brightest_direction(receiver);
    assert_drawn_bounds_take_in_the_contact(scene, r, want);
    scene_t* const drawn[] = {receiver, scene};
    assert_contact_light_is(want, scene, box3f_centre(r->world_bounds), drawn);
    r->world_bounds = (box3f_t){{-1, 0, -1}, {1, 2, 1}};
    static const scene_contact_shape_t shapes[] = {SCENE_CONTACT_BLOB, SCENE_CONTACT_SILHOUETTE};
    for (size_t shape = 0; shape < sizeof shapes / sizeof shapes[0]; shape++) {
        set_contact_shape(mover, SCENE_CONTACT_STRENGTH_DEFAULT, shapes[shape], true);
        frame(0);
        assert_blob_faces_away(scene, r, want, want);
    }
    entity_set_enabled(sun, false);
    frame(0);
    assert_drawn_bounds_take_in_the_contact(scene, r, scene_light_brightest_direction(scene));
    assert_contact_light_is(scene_light_brightest_direction(scene), scene, vec3f_zero(), drawn);
    entity_set_enabled(mover, false);
    scene_lights_prepare(scene);
    frame(0);
    static const int16_t coefficients[1][SH_PROBES_COMPONENTS] = {{0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1}};
    static const sh_probes_t probes = {.dims = {1, 1, 1}, .scale = 1, .coefficients = coefficients};
    scene_set_probes(mover_root, &probes);
    TEST_ASSERT_FLOAT_WITHIN(0.001F, 1, scene_contact_light(scene, vec3f_zero(), drawn, 2).x);
    entity_set_enabled(mover, true);
    TEST_ASSERT_TRUE(light_set_intensity(mover, 0));
    frame(0);
    TEST_ASSERT_FLOAT_WITHIN(0.001F, 1, scene_contact_light(scene, vec3f_zero(), drawn, 2).x);
    TEST_ASSERT_TRUE(light_set_intensity(mover, 1));
    TEST_ASSERT_TRUE(light_set_color(mover, vec3f_zero()));
    frame(0);
    TEST_ASSERT_FLOAT_WITHIN(0.001F, 1, scene_contact_light(scene, vec3f_zero(), drawn, 2).x);
    scene_set_probes(mover_root, NULL);
    TEST_ASSERT_EQUAL_FLOAT(1, scene_contact_light(scene, vec3f_zero(), drawn, 2).y);
}

static void
test_contact_receiver_direction_invalidates_mover_shadow(void) {
    fixture_with_skin(&SKIN_OPTIONS);
    const entity_t receiver_root = show("test_pair");
    const entity_t mover_root = load("test_skin");
    const entity_t sun = entity_find(receiver_root, name_hash("red"));
    const entity_t mover = entity_find(mover_root, name_hash("red"));
    scene_t* receiver = columns(receiver_root);
    TEST_ASSERT_TRUE(light_set_intensity(sun, 1));
    scene_contact_t contact = {0};
    contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(mover, &contact);
    contact.warp = true;
    scene_set_contact(mover, &contact);
    settle_the_picture();
    scene_t* scene = columns(mover_root);
    scene_renderer_t* r = &scene->renderers[scene_renderer_index(scene, row_of(mover))];
    const box3f_t before = r->drawn_bounds;
    transformf_t pose = transform_local(sun);
    render_context_main()->partial.kept = true;
    transformf_set_rotation(&pose, quatf_from_axis_angle(vec3f_unit_x(), MATH_PI / 3));
    transform_set_local(sun, pose);
    scene_lights_prepare(receiver);
    TEST_ASSERT_TRUE(render_context_main()->partial.kept);
    memset(render_context_main()->partial.changed, 0, sizeof render_context_main()->partial.changed);
    frame_over_the_last();
    const box3f_t both = box3f_union(before, r->drawn_bounds);
    const render_partial_t* partial = &render_context_main()->partial;
    bool found = false;
    for (int i = 0; i < RENDER_PARTIAL_CHANGES_MAX; i++) {
        const box3f_t box = partial->changed[i];
        found |= box.lo.x <= both.lo.x && box.lo.z <= both.lo.z && box.hi.x >= both.hi.x && box.hi.z >= both.hi.z;
    }
    TEST_ASSERT_TRUE(found);
    assert_the_picture_is_the_whole_draw();
}

static void
test_contact_footprint_and_partial_redraw(void) {
    enum { BLOB_HALF_X = 4, BLOB_HALF_Z = 1, GROUND_Y = -2 };

    fixture();
    const entity_t root = show("test_solo");
    const entity_t mover = entity_find(root, name_hash("blue"));
    r3d_lit_mesh_t mesh = *renderer_mesh(mover);
    r3d_lit_node_t node = mesh.nodes[0];
    node.bounds = (box3s_t){{-BLOB_HALF_X, -1, -BLOB_HALF_Z}, {BLOB_HALF_X, 1, BLOB_HALF_Z}};
    mesh.nodes = &node;
    TEST_ASSERT_TRUE(renderer_set_mesh(mover, &mesh));
    scene_contact_t contact = {0};
    contact = (scene_contact_t){GROUND_Y, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(mover, &contact);
    settle_the_picture();
    for (int step = 1; step <= MOVER_STEPS; step++) {
        put_at(mover, (float)step * 0.25F, (float)step * 0.5F);
        frame_over_the_last();
        TEST_ASSERT_GREATER_THAN_INT(0, rows_the_last_frame_drew());
        TEST_ASSERT_LESS_THAN_INT(SIZE, rows_the_last_frame_drew());
        const render_partial_t* partial = &render_context_main()->partial;
        TEST_ASSERT_EQUAL_FLOAT(GROUND_Y, partial->changed[0].lo.y);
        assert_the_picture_is_the_whole_draw();
    }
}

/* A skinned mover stepping sideways with a silhouette shadow: each frame its
 * shadow lands elsewhere, and the tiles a partial frame redraws hold it too, so
 * the picture is a whole draw's. */
static void
test_a_stepping_silhouette_shadow_redraws_inside_its_tiles(void) {
    enum { STEPS = 4 };

    static const float SHADOW_STEP = 0.25F;
    static const float SHADOW_GROUND_Y = -2.0F; /* below the mover: its shadow reaches past its own box */

    fixture_with_skin(&SKIN_OPTIONS);
    show("test_pair");
    const entity_t root = load("test_skin");
    const entity_t mover = entity_find(root, name_hash("red"));
    scene_t* scene = columns(root);
    scene_renderer_t* r = &scene->renderers[scene_renderer_index(scene, row_of(mover))];
    turn_entity(mover, vec3f_unit_x(), MATH_PI / 4);
    const scene_contact_t contact = {SHADOW_GROUND_Y, 1, SCENE_CONTACT_SILHOUETTE, false};
    scene_set_contact(mover, &contact);
    settle_the_picture();
    TEST_ASSERT_NOT_NULL(skin_of(mover)->contact_mask.coverage);
    for (int step = 1; step <= STEPS; step++) {
        const box3f_t was = scene_contact_bounds(scene, r, vec3f_unit_y());
        transformf_t at = transform_local(mover);
        at.position.x += SHADOW_STEP;
        transform_set_local(mover, at);
        frame_over_the_last();
        TEST_ASSERT_NOT_EQUAL_FLOAT(was.lo.x, scene_contact_bounds(scene, r, vec3f_unit_y()).lo.x);
        TEST_ASSERT_EQUAL_FLOAT(SHADOW_GROUND_Y, render_context_main()->partial.changed[0].lo.y);
        TEST_ASSERT_GREATER_THAN_INT(0, render_context_main()->raster.rect_count);
        assert_the_picture_is_the_whole_draw();
    }
}

static void
test_forgetting_another_scene_keeps_the_contact_draw_hook(void) {
    fixture();
    const entity_t root = show("test_pair");
    const entity_t renderer = entity_find(root, name_hash("red"));
    scene_contact_t contact = {0};
    contact = (scene_contact_t){0, SCENE_CONTACT_STRENGTH_DEFAULT, SCENE_CONTACT_BLOB, contact.warp};
    scene_set_contact(renderer, &contact);
    frame(0);
    const struct raster_post* post = render_context_main()->raster.post;
    TEST_ASSERT_NOT_NULL(post);
    const entity_t other = load("test_pair");
    scene_draw_forget(columns(other));
    TEST_ASSERT_EQUAL_PTR(post, render_context_main()->raster.post);
    const scene_t* scene = columns(root);
    const int index = scene_renderer_index(scene, row_of(renderer));
    TEST_ASSERT_EQUAL_FLOAT(SCENE_CONTACT_STRENGTH_DEFAULT, scene->renderers[index].contact.strength);
}

static void
test_authored_skin_modes_animation_and_ambient(void) {
    const size_t before = memory_free_bytes(MEMORY_INTERNAL);
    static const uint8_t modes[] = {R3D_SKIN_LIGHT_DIRECT, R3D_SKIN_LIGHT_RENORMALISED, R3D_SKIN_LIGHT_TABLE};
    for (size_t i = 0; i < sizeof modes / sizeof modes[0]; i++) {
        skin_fixture_options_t options = SKIN_OPTIONS;
        options.mode = modes[i];
        fixture_with_skin(&options);
        entity_t scene = load("test_skin");
        const entity_t entity = entity_find(scene, name_hash("red"));
        TEST_ASSERT_EQUAL_INT(modes[i], skin_of(entity)->light_mode);
        TEST_ASSERT_EQUAL_INT(0, columns(scene)->light_count);
        TEST_ASSERT_NOT_NULL(columns(scene)->light_transfer);
        TEST_ASSERT_EQUAL_FLOAT(0.4F, columns(scene)->tonemap_white);
        TEST_ASSERT_EQUAL_INT(ANIM_CLAMP, columns(scene)->animators[row_of(entity)].wrap);
        scene_animation_step(columns(scene), RIG_DURATION_MS * 2);
        const r3d_lit_mesh_t* mesh = renderer_mesh(entity);
        TEST_ASSERT_EQUAL_INT16(RIG_TRAVEL - 1, mesh->positions[0][0]);
        for (int channel = 0; channel < R3D_SKIN_LIGHT_CHANNELS; channel++) {
            const float ambient[] = {options.ambient.x, options.ambient.y, options.ambient.z};
            const float albedo =
                powf(skin_of(entity)->bind.colors[0][channel] / (float)R3D_SKIN_LIGHT_BYTE_SCALE, R3D_SKIN_LIGHT_GAMMA);
            const float radiance = albedo * ambient[channel] * options.intensity;
            const float mapped = radiance / (1.0F + radiance * columns(scene)->tonemap_white);
            const int expected = (int)lrintf(R3D_SKIN_LIGHT_BYTE_SCALE * powf(mapped, 1 / R3D_SKIN_LIGHT_GAMMA));
            TEST_ASSERT_UINT8_WITHIN(2, expected, mesh->colors[0][channel]);
        }
        TEST_ASSERT_EQUAL_INT(modes[i] == R3D_SKIN_LIGHT_TABLE, columns(scene)->light_table_users);
        release_fixture();
    }
    skin_fixture_options_t options = SKIN_OPTIONS;
    options.default_clip = SCENE_ASSET_DEFAULT_CLIP_NONE;
    fixture_with_skin(&options);
    entity_t rest = load("test_skin");
    scene_animation_step(columns(rest), RIG_DURATION_MS);
    TEST_ASSERT_EQUAL_INT16(-1, renderer_mesh(entity_at(rest, 0))->positions[0][0]);
    scene_release(rest);
    release_fixture();
    options.default_clip = 1;
    fixture_with_skin(&options);
    entity_t second = load("test_skin");
    scene_animation_step(columns(second), RIG_DURATION_MS);
    TEST_ASSERT_EQUAL_INT16(-RIG_TRAVEL - 1, renderer_mesh(entity_at(second, 0))->positions[0][0]);
    release_fixture();
    TEST_ASSERT_EQUAL_UINT(before, memory_free_bytes(MEMORY_INTERNAL));
}

static void
test_authored_tonemap_changes_skin_colors_in_both_attachment_orders(void) {
    enum { BYTE_TOLERANCE = 2, MINIMUM_TONEMAP_CHANGE = 32 };

    const float intensity = 4.0F, white = 4.0F;
    for (int runtime = 0; runtime < 2; runtime++) {
        uint8_t colors[2];
        for (int mapped = 0; mapped < 2; mapped++) {
            skin_fixture_options_t options = SKIN_OPTIONS;
            options.ambient = SCENE_LIGHT_COLOR_DEFAULT;
            options.intensity = runtime ? SCENE_AMBIENT_INTENSITY_NONE : intensity;
            options.tonemap_white = mapped ? white : SCENE_TONEMAP_WHITE_NONE;
            fixture_with_skin(&options);
            entity_t scene = load("test_skin");
            const entity_t entity = entity_find(scene, name_hash("red"));
            if (runtime) {
                TEST_ASSERT_NULL(columns(scene)->light_transfer);
                const entity_t lamp = entity_find(scene, name_hash("lamp"));
                transformf_t pose = transform_local(lamp);
                transformf_set_rotation(&pose, quatf_from_axis_angle(vec3f_unit_x(), MATH_PI / 2));
                transform_set_local(lamp, pose);
                TEST_ASSERT_TRUE(light_set_intensity(lamp, intensity));
            }
            scene_animation_step(columns(scene), 0);
            const float albedo =
                powf(skin_of(entity)->bind.colors[0][0] / (float)R3D_SKIN_LIGHT_BYTE_SCALE, R3D_SKIN_LIGHT_GAMMA);
            const float radiance = albedo * intensity;
            const float toned = radiance / (1.0F + radiance * options.tonemap_white);
            const int expected =
                (int)lrintf(R3D_SKIN_LIGHT_BYTE_SCALE * powf(fminf(toned, 1.0F), 1 / R3D_SKIN_LIGHT_GAMMA));
            colors[mapped] = renderer_mesh(entity)->colors[0][0];
            TEST_ASSERT_UINT8_WITHIN(BYTE_TOLERANCE, expected, colors[mapped]);
            release_fixture();
        }
        TEST_ASSERT_GREATER_THAN_INT(MINIMUM_TONEMAP_CHANGE, colors[0] - colors[1]);
    }
}

static void
test_lighting_storage_requires_a_skin_and_light_in_both_orders(void) {
    fixture();
    entity_t scene = load("test_pair");
    const entity_t entity = entity_find(scene, name_hash("green")), lamp = entity_find(scene, name_hash("camera"));
    static const char* const clips[] = {"rig.move"};
    const size_t before = memory_free_bytes(MEMORY_INTERNAL);
    TEST_ASSERT_TRUE(light_set_intensity(lamp, 1));
    TEST_ASSERT_NULL(columns(scene)->light_transfer);
    TEST_ASSERT_EQUAL_UINT(before, memory_free_bytes(MEMORY_INTERNAL));
    TEST_ASSERT_TRUE(animator_set_clips(entity, "rig", clips, 1, NULL));
    TEST_ASSERT_TRUE(renderer_set_skin(entity, "rig.quad", NULL));
    TEST_ASSERT_NOT_NULL(columns(scene)->light_transfer);
    TEST_ASSERT_NOT_NULL(skin_of(entity)->light_storage);
    TEST_ASSERT_EQUAL_STRING("green", renderer_mesh_id(entity));
    release_fixture();
    skin_fixture_options_t options = SKIN_OPTIONS;
    options.intensity = 0;
    fixture_with_skin(&options);
    scene = load("test_skin");
    TEST_ASSERT_NULL(columns(scene)->light_transfer);
    TEST_ASSERT_NULL(columns(scene)->skinned_renderers[0].light_storage);
    TEST_ASSERT_TRUE(light_set_intensity(entity_at(scene, 0), 1));
    TEST_ASSERT_NOT_NULL(columns(scene)->light_transfer);
    TEST_ASSERT_NULL(columns(scene)->skinned_renderers[0].light_storage); /* no buffers before its first step */
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_NOT_NULL(columns(scene)->skinned_renderers[0].light_storage);
    release_fixture();
    fixture();
    scene = load("test_pair");
    columns(scene)->ambient_intensity = SKIN_OPTIONS.intensity;
    const size_t ambient_free = memory_free_bytes(MEMORY_INTERNAL);
    scene_animation_step(columns(scene), RIG_DURATION_MS);
    TEST_ASSERT_NULL(columns(scene)->light_transfer);
    TEST_ASSERT_EQUAL_UINT(ambient_free, memory_free_bytes(MEMORY_INTERNAL));
}

static void
test_authored_skin_load_allocation_failures_release_lighting(void) {
    skin_fixture_options_t options = SKIN_OPTIONS;
    options.mode = R3D_SKIN_LIGHT_TABLE;
    fixture_with_skin(&options);
    assert_load_failures_release(&fx.pack, "test_skin");
}

static void
test_authored_light_preserves_static_mesh_colors(void) {
    fixture();
    fx.lent = memory_alloc(LENT_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(fx.lent);
    (void)scene_set_take(lend);
    r3d_lit_mesh_t packed;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_lit_mesh_open(&fx.pack, "red", &packed, NULL));
    uint8_t expected[QUAD_VERTICES][R3D_SKIN_LIGHT_CHANNELS];
    memcpy(expected, packed.colors, sizeof expected);
    entity_t scene = load("test_lit");
    scene_resolve(columns(scene));
    const entity_t entity = entity_find(scene, name_hash("red"));
    TEST_ASSERT_EQUAL_INT(1, columns(scene)->light_count);
    TEST_ASSERT_NULL(columns(scene)->light_transfer);
    assert_light(entity_find(scene, name_hash("sun")), (vec3f_t){0.25F, 0.5F, 0.75F}, 2.0F);
    const size_t available = memory_free_bytes(MEMORY_INTERNAL);
    scene_animation_step(columns(scene), RIG_DURATION_MS);
    TEST_ASSERT_EQUAL_UINT(available, memory_free_bytes(MEMORY_INTERNAL));
    TEST_ASSERT_EQUAL_MEMORY(packed.colors, renderer_mesh(entity)->colors,
                             (size_t)packed.vertex_count * sizeof *packed.colors);
    TEST_ASSERT_EQUAL_MEMORY(expected, renderer_mesh(entity)->colors, sizeof expected);
    TEST_ASSERT_TRUE(in_a_take(columns(scene), (uintptr_t)renderer_mesh(entity)->colors, sizeof expected));
}

static void
test_a_camera_view_stands_at_its_pose_looking_down_the_rotated_plus_z(void) {
    transformf_t pose = transformf_identity();
    transformf_set_position(&pose, (vec3f_t){3.0F, 2.0F, 4.0F});
    transformf_look_at(&pose, vec3f_unit_y(), vec3f_unit_y());
    transformf_set_scale(&pose, (vec3f_t){2.0F, 3.0F, 4.0F});
    const lens_t camera = {.half_fov_short_tan = 1.0F, .near_z = 1.0F};
    const render_view_t view = lens_view(&camera, &pose, (viewport_t){SIZE, SIZE, 0});
    const vec3f_t ahead = quatf_rotate(pose.rotation, vec3f_unit_z());
    TEST_ASSERT_TRUE(vec3f_equal(pose.position, view.position));
    TEST_ASSERT_FLOAT_WITHIN(1.0E-6F, ahead.x, view.forward.x);
    TEST_ASSERT_FLOAT_WITHIN(1.0E-6F, ahead.y, view.forward.y);
    TEST_ASSERT_FLOAT_WITHIN(1.0E-6F, ahead.z, view.forward.z);
}

static void
test_translation_only_camera_clip_retains_rotation(void) {
    fixture();
    entity_t scene = load("test_unturned");
    const entity_t entity = entity_find(scene, name_hash("camera"));
    transformf_t pose = transform_local(entity);
    transformf_set_rotation(&pose, quatf_from_axis_angle(vec3f_unit_y(), 0.5F));
    transform_set_local(entity, pose);
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    const transformf_t camera = transform_local(entity);
    TEST_ASSERT_EQUAL_FLOAT(2.5F, camera.position.x);
    TEST_ASSERT_EQUAL_MEMORY(&pose.rotation, &camera.rotation, sizeof pose.rotation);
    const vec3f_t wanted = quatf_rotate(pose.rotation, vec3f_unit_z());
    const vec3f_t forward = quatf_rotate(camera.rotation, vec3f_unit_z());
    TEST_ASSERT_EQUAL_MEMORY(&wanted, &forward, sizeof wanted);
}

#define ANIM_RATE_DT_MS (RIG_DURATION_MS / ((RENDER_SETTINGS_DEFAULT.anim.far_every) + 1))
/* A drawn radius past the mid band: the near tier, which poses every frame. */
#define NEAR_DRAWN_PX   ((RENDER_SETTINGS_DEFAULT.anim.mid_px) + (RENDER_SETTINGS_DEFAULT.anim.hysteresis_px) + 1.0F)

/* `entity` turned about x to frame `i`'s angle, one radian a frame; its new local. */
static transformf_t
turned(entity_t entity, int i) {
    transformf_t local = transform_local(entity);
    local.rotation = quatf_from_euler((vec3f_t){(float)(i + 1), 0, 0});
    transform_set_local(entity, local);
    return local;
}

#define ANIM_RATE_ROUNDS 3

/* Steps `scene` until `a` is due: a copy picks its tier only on its due frames. */
static void
until_due(scene_t* scene, const scene_animator_t* a) {
    while (!scene_animator_due(scene, a)) {
        scene_animation_step(scene, ANIM_RATE_DT_MS);
    }
}

/* One step of a due `a` drawn `px` pixels wide: the step that picks its tier from it. */
static void
step_due_at(scene_t* scene, scene_animator_t* a, float px) {
    until_due(scene, a);
    a->drawn_radius_px = px;
    scene_animation_step(scene, ANIM_RATE_DT_MS);
}

static scene_t*
rate_fixture(void) {
    fixture();
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    render_context_set_settings(render_context_main(), &settings);
    scene_t* scene = columns(load("test_herd"));
    scene_animation_step(scene, 0);
    for (int e = 0; e < HERD_POOL; e++) {
        scene->animators[e].wrap = ANIM_LOOP;
        scene->animators[e].layer.current.playhead.wrap = ANIM_LOOP;
    }
    scene->animation_frame = 1;
    return scene;
}

static void
test_view_pose_draws_the_offscreen_herd_at_its_scene_cadence(void) {
    typedef struct {
        uint32_t time, owed;
        mat4f_t joints[RIG_JOINTS];
    } copy_t;

    copy_t* straight = suite_test_calloc(HERD_POOL, sizeof(*straight));
    for (int flight = 0; flight <= 1; flight++) {
        scene_t* herd = rate_fixture();
        const entity_t solo = show("test_solo");
        entity_set_enabled(entity_find(solo, name_hash("blue")), false);
        const entity_t camera = camera_active();
        const transformf_t pose = transform_world(camera);
        put_at(camera, CAMERA_DISTANCE * SIZE, 0);
        render_settings_t settings = RENDER_SETTINGS_DEFAULT;
        settings.anim.mid_px = settings.anim.far_px = 1;
        settings.anim.hysteresis_px = 0;
        render_context_set_settings(render_context_main(), &settings);
        if (flight) {
            scene_set_view_pose(&pose);
        }
        for (int i = 0; i <= 2 * settings.anim.far_every; i++) {
            frame(ANIM_RATE_DT_MS);
        }
        TEST_ASSERT_EQUAL(flight, render_context_main()->frame.stats.triangles > 0);
        for (int e = 0; e < HERD_POOL; e++) {
            const scene_animator_t* a = &herd->animators[e];
            const mat4f_t* joints = herd->skinned_renderers[e].model;
            copy_t* copy = &straight[e];
            if (!flight) {
                copy->time = a->layer.current.playhead.t_ms;
                copy->owed = a->owed_ms;
                memcpy(copy->joints, joints, sizeof copy->joints);
            } else {
                TEST_ASSERT_EQUAL_UINT32(copy->time, a->layer.current.playhead.t_ms);
                TEST_ASSERT_EQUAL_UINT32(copy->owed, a->owed_ms);
                TEST_ASSERT_EQUAL_MEMORY(copy->joints, joints, sizeof copy->joints);
                TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_FAR, a->tier);
            }
        }
        release_fixture();
    }
}

static void
test_animation_rate_debt_matches_every_frame_across_loops_and_blends(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    const entity_t entity = scene_row_entity(scene, 0);
    TEST_ASSERT_TRUE(animator_play(entity, 1, RIG_DURATION_MS));
    scene_animation_step(scene, 0);
    scene->animation_frame = 1;
    anim_layer_t reference = a->layer;
    for (int i = 0; i < (RENDER_SETTINGS_DEFAULT.anim.far_every) * ANIM_RATE_ROUNDS; i++) {
        anim_layer_advance(&reference, ANIM_RATE_DT_MS);
        scene_animation_step(scene, ANIM_RATE_DT_MS);
        if (a->posed) {
            TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
            if (reference.previous.clip != ANIM_LAYER_CLIP_NONE) {
                TEST_ASSERT_EQUAL_UINT32(reference.previous.playhead.t_ms, a->layer.previous.playhead.t_ms);
            }
            TEST_ASSERT_EQUAL_UINT32(reference.blended_ms, a->layer.blended_ms);
            TEST_ASSERT_EQUAL_UINT32(0, a->owed_ms);
        }
    }
    TEST_ASSERT_TRUE(a->posed);
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
}

static void
test_animation_rate_speed_and_pause_settle_previous_time(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    const entity_t entity = scene_row_entity(scene, 0);
    anim_layer_t reference = a->layer;
    anim_layer_advance(&reference, ANIM_RATE_DT_MS);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_FALSE(a->posed);
    TEST_ASSERT_TRUE(animator_set_speed(entity, ANIMATOR_CURRENT, 2.0F));
    TEST_ASSERT_TRUE(anim_playhead_set_speed(&reference.current.playhead, 2.0F));
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    anim_layer_advance(&reference, ANIM_RATE_DT_MS);
    TEST_ASSERT_TRUE(a->posed);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, false));
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    anim_layer_advance(&reference, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
}

static void
test_animation_rate_staggers_eight_copies(void) {
    scene_t* scene = rate_fixture();
    int poses[HERD_POOL] = {0};
    for (int step = 0; step < (RENDER_SETTINGS_DEFAULT.anim.far_every); step++) {
        scene_animation_step(scene, ANIM_RATE_DT_MS);
        int posed = 0;
        for (int e = 0; e < HERD_POOL; e++) {
            posed += scene->animators[e].posed;
            poses[e] += scene->animators[e].posed;
        }
        TEST_ASSERT_EQUAL_INT(HERD_POOL / (RENDER_SETTINGS_DEFAULT.anim.far_every), posed);
    }
    for (int e = 0; e < HERD_POOL; e++) {
        TEST_ASSERT_EQUAL_INT(1, poses[e]);
    }
}

static void
test_animation_rate_controls_and_zero_dt_preserve_debt(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    entity_t entity = scene_row_entity(scene, 0);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_FALSE(a->posed);
    TEST_ASSERT_TRUE(animator_seek(entity, ANIMATOR_CURRENT, ANIM_RATE_DT_MS));
    TEST_ASSERT_TRUE(a->posed);
    TEST_ASSERT_EQUAL_UINT32(ANIM_RATE_DT_MS, a->layer.current.playhead.t_ms);
    TEST_ASSERT_EQUAL_UINT32(0, a->owed_ms);
    scene->animation_frame = 1;
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_FALSE(a->posed);
    TEST_ASSERT_TRUE(animator_play(entity, 0, 0));
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_TRUE(a->posed);
    TEST_ASSERT_EQUAL_UINT32(ANIM_RATE_DT_MS, a->layer.current.playhead.t_ms);
    scene->animation_frame = 1;
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_FALSE(a->posed);
    const uint32_t owed = a->owed_ms;
    scene_animation_step(scene, 0);
    TEST_ASSERT_FALSE(a->posed);
    TEST_ASSERT_EQUAL_UINT32(owed, a->owed_ms);
}

/* The two-column rig lit by its camera light, posed once at frame 1's slot;
 * its scene, its "red" copy and the light. */
typedef struct {
    scene_t* scene;
    entity_t red;
    entity_t lamp;
} lit_rig_t;

static lit_rig_t
lit_rig(void) {
    const entity_t root = rig_fixture("rig.skin2", NULL);
    const lit_rig_t rig = {columns(root), entity_find(root, name_hash("red")), entity_find(root, name_hash("camera"))};
    render_context_set_settings(render_context_main(), &RENDER_SETTINGS_DEFAULT);
    TEST_ASSERT_TRUE(light_set_intensity(rig.lamp, 1.0F));
    scene_animation_step(rig.scene, 0);
    rig.scene->animation_frame = 1;
    return rig;
}

/* `red`'s lit normal for the light axis, as its skin holds it. */
static float
lit_normal(entity_t red) {
    return skin_of(red)->normal_palette[0].m[2][1];
}

/* `red` turned to frame `i`'s angle and stepped; whether it was relit. Its lit
 * normal follows the turn when relit and keeps its old value otherwise. */
static bool
step_turned(lit_rig_t rig, int i) {
    const float before = lit_normal(rig.red);
    const transformf_t local = turned(rig.red, i);
    scene_animation_step(rig.scene, ANIM_RATE_DT_MS);
    const bool relit = rig.scene->animators[row_of(rig.red)].posed;
    TEST_ASSERT_FLOAT_WITHIN(0.0001F, relit ? quatf_rotate(local.rotation, SCENE_LIGHT_AXIS).z : before,
                             lit_normal(rig.red));
    return relit;
}

/* A lit far copy turned every frame, its light still: the copy and its lit
 * normals turn on its pose slots only, so a move costs no extra skinning. */
static void
test_a_moving_copy_relights_on_its_pose_slot(void) {
    const lit_rig_t rig = lit_rig();
    const scene_animator_t* a = &rig.scene->animators[row_of(rig.red)];
    int poses = 0;
    for (int i = 0; i < RENDER_SETTINGS_DEFAULT.anim.far_every; i++) {
        const bool relit = step_turned(rig, i);
        TEST_ASSERT_EQUAL(a->owed_ms == 0, relit); /* relit on its slot, and only there */
        poses += relit;
    }
    TEST_ASSERT_EQUAL_INT(1, poses);
}

/* A light change relights every lit copy at once, whatever its tier. */
static void
test_a_light_change_relights_at_once(void) {
    const lit_rig_t rig = lit_rig();
    for (int i = 0; i < RENDER_SETTINGS_DEFAULT.anim.far_every; i++) {
        TEST_ASSERT_TRUE(light_set_intensity(rig.lamp, (float)(i + 2)));
        scene_animation_step(rig.scene, ANIM_RATE_DT_MS);
        TEST_ASSERT_TRUE(rig.scene->animators[row_of(rig.red)].posed);
    }
}

/* A near copy poses every frame, so moving it relights it every frame: nothing
 * close to the camera lags its move. */
static void
test_a_moving_near_copy_relights_every_frame(void) {
    const lit_rig_t rig = lit_rig();
    scene_animator_t* a = &rig.scene->animators[row_of(rig.red)];
    step_due_at(rig.scene, a, NEAR_DRAWN_PX);
    for (int i = 0; i < RENDER_SETTINGS_DEFAULT.anim.far_every; i++) {
        a->drawn_radius_px = NEAR_DRAWN_PX;
        TEST_ASSERT_TRUE(step_turned(rig, i));
        TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_NEAR, a->tier);
    }
}

/* A copy with no clip has no pose slot to wait for: a move relights it at once. */
static void
test_a_moving_copy_with_no_clip_relights_at_once(void) {
    const lit_rig_t rig = lit_rig();
    rig.scene->animators[row_of(rig.red)].layer.current.clip = ANIM_LAYER_CLIP_NONE;
    for (int i = 0; i < RENDER_SETTINGS_DEFAULT.anim.far_every; i++) {
        TEST_ASSERT_TRUE(step_turned(rig, i));
    }
}

/* A copy between its due frames keeps its tier however large it is drawn:
 * the draw measures it, and the step re-picks its tier, only when it is due. */
static void
test_a_copy_holds_its_tier_between_its_due_frames(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    const render_anim_settings_t s = RENDER_SETTINGS_DEFAULT.anim;
    step_due_at(scene, a, 0.0F);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_FAR, a->tier);
    for (int i = 1; i < s.far_every; i++) {
        TEST_ASSERT_FALSE(scene_animator_due(scene, a));
        a->drawn_radius_px = s.mid_px + s.hysteresis_px * 2;
        scene_animation_step(scene, ANIM_RATE_DT_MS);
        TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_FAR, a->tier);
    }
    step_due_at(scene, a, s.mid_px + s.hysteresis_px * 2);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_NEAR, a->tier);
}

static void
test_animation_rate_tier_hysteresis(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    const float band = (float)(RENDER_SETTINGS_DEFAULT.anim.hysteresis_px);
    const float thresholds[] = {(RENDER_SETTINGS_DEFAULT.anim.far_px), (RENDER_SETTINGS_DEFAULT.anim.mid_px)};
    const int tiers[] = {SCENE_ANIM_TIER_FAR, SCENE_ANIM_TIER_MID, SCENE_ANIM_TIER_NEAR};
    const int intervals[] = {(RENDER_SETTINGS_DEFAULT.anim.far_every), (RENDER_SETTINGS_DEFAULT.anim.mid_every),
                             RENDER_ANIM_EVERY_MIN};
    for (int t = 0; t < (int)(sizeof thresholds / sizeof thresholds[0]); t++) {
        for (int i = 0; i < ANIM_RATE_ROUNDS; i++) {
            step_due_at(scene, a, thresholds[t] + band / 2);
            TEST_ASSERT_EQUAL_INT(intervals[t], a->interval);
            TEST_ASSERT_EQUAL_INT(tiers[t], a->tier);
            step_due_at(scene, a, thresholds[t] - band / 2);
            TEST_ASSERT_EQUAL_INT(intervals[t], a->interval);
            TEST_ASSERT_EQUAL_INT(tiers[t], a->tier);
        }
        step_due_at(scene, a, thresholds[t] + band * 2);
        TEST_ASSERT_EQUAL_INT(intervals[t + 1], a->interval);
        TEST_ASSERT_EQUAL_INT(tiers[t + 1], a->tier);
    }
    for (int t = (int)(sizeof thresholds / sizeof thresholds[0]) - 1; t >= 0; t--) {
        step_due_at(scene, a, thresholds[t] - band / 2);
        TEST_ASSERT_EQUAL_INT(intervals[t + 1], a->interval);
        TEST_ASSERT_EQUAL_INT(tiers[t + 1], a->tier);
        step_due_at(scene, a, thresholds[t] - band * 2);
        TEST_ASSERT_EQUAL_INT(intervals[t], a->interval);
        TEST_ASSERT_EQUAL_INT(tiers[t], a->tier);
    }
}

/* One step can cross both boundaries either way, and a copy never tiered has no
 * band to hold it, so inside the mid band it takes the plain threshold. */
static void
test_animation_rate_tier_jumps_and_first_read(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    const render_anim_settings_t s = RENDER_SETTINGS_DEFAULT.anim;
    const float near = s.mid_px + s.hysteresis_px * 2, far = s.far_px - s.hysteresis_px * 2;
    step_due_at(scene, a, near);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_NEAR, a->tier);
    step_due_at(scene, a, far);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_FAR, a->tier);
    step_due_at(scene, a, near);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_NEAR, a->tier);
    step_due_at(scene, a, s.mid_px - s.hysteresis_px / 2);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_NEAR, a->tier);
    a->interval = 0;
    step_due_at(scene, a, s.mid_px - s.hysteresis_px / 2);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_MID, a->tier);
    TEST_ASSERT_EQUAL_INT(s.mid_every, a->interval);
}

/* Composes frames until one draws `a` on its due frame: the draw measures a
 * copy only then, after the step that makes it due. */
static void
frame_due(scene_t* scene, const scene_animator_t* a) {
    do {
        frame(0);
    } while (!scene_animator_due(scene, a));
}

static void
test_animation_rate_reads_last_drawn_bounds_and_rejects_offscreen(void) {
    entity_t root = rig_fixture("rig.skin2", NULL);
    scene_t* scene = columns(root);
    entity_t red = entity_find(root, name_hash("red"));
    scene_animator_t* a = &scene->animators[row_of(red)];
    render_settings_t* settings = suite_test_calloc(1, sizeof(*settings));
    *settings = RENDER_SETTINGS_DEFAULT;
    render_context_set_settings(render_context_main(), settings);
    frame_due(scene, a);
    TEST_ASSERT_EQUAL_INT((RENDER_SETTINGS_DEFAULT.anim.far_every), a->interval);
    TEST_ASSERT_GREATER_THAN_FLOAT(0.0F, a->drawn_radius_px);
    entity_t camera = camera_first(root);
    transformf_t eye = transform_local(camera);
    eye.position.z = -camera_lens(camera)->near_z;
    transform_set_local(camera, eye);
    scene->cameras[0].lens.half_fov_short_tan =
        (float)SIZE / ((RENDER_SETTINGS_DEFAULT.anim.mid_px) * (RENDER_SETTINGS_DEFAULT.anim.far_every));
    frame_due(scene, a);
    TEST_ASSERT_EQUAL_INT((RENDER_SETTINGS_DEFAULT.anim.far_every), a->interval);
    TEST_ASSERT_GREATER_THAN_FLOAT((RENDER_SETTINGS_DEFAULT.anim.mid_px) + (RENDER_SETTINGS_DEFAULT.anim.hysteresis_px),
                                   a->drawn_radius_px);
    scene_animation_step(scene, 0);
    TEST_ASSERT_EQUAL_INT(RENDER_ANIM_EVERY_MIN, a->interval);
    transformf_t pose = transform_local(red);
    pose.position.x = CAMERA_DISTANCE * SIZE;
    transform_set_local(red, pose);
    frame_due(scene, a);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, a->drawn_radius_px);
    scene_animation_step(scene, 0);
    TEST_ASSERT_EQUAL_INT((RENDER_SETTINGS_DEFAULT.anim.far_every), a->interval);
}

/* Defaults, overrides and reset must select the same tiers in both worker slices. */
/* `a` tiered at `px` with every tier at `base` frames, then its tier's interval
 * set to `wanted` in the settings: the next step, not due, takes it at once and
 * keeps the tier. */
static void
interval_follows_settings(float px, int tier, int base, int wanted) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    settings.anim.mid_every = settings.anim.far_every = base;
    render_context_set_settings(render_context_main(), &settings);
    step_due_at(scene, a, px);
    TEST_ASSERT_EQUAL_INT(tier, a->tier);
    TEST_ASSERT_EQUAL_INT(base, a->interval);
    TEST_ASSERT_FALSE(scene_animator_due(scene, a));
    if (tier == SCENE_ANIM_TIER_MID) {
        settings.anim.mid_every = wanted;
    } else {
        settings.anim.far_every = wanted;
    }
    render_context_set_settings(render_context_main(), &settings);
    a->drawn_radius_px = px;
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_INT(wanted, a->interval);
    TEST_ASSERT_EQUAL_INT(tier, a->tier);
}

#define ANIM_MID_PX ((RENDER_SETTINGS_DEFAULT.anim.mid_px + RENDER_SETTINGS_DEFAULT.anim.far_px) / 2)

static void
test_animation_interval_follows_a_smaller_mid_every_on_a_non_due_step(void) {
    interval_follows_settings(ANIM_MID_PX, SCENE_ANIM_TIER_MID, 3, 2);
}

static void
test_animation_interval_follows_a_larger_mid_every_on_a_non_due_step(void) {
    interval_follows_settings(ANIM_MID_PX, SCENE_ANIM_TIER_MID, 2, RENDER_ANIM_EVERY_MAX);
}

static void
test_animation_interval_follows_a_smaller_far_every_on_a_non_due_step(void) {
    interval_follows_settings(0.0F, SCENE_ANIM_TIER_FAR, 3, 2);
}

static void
test_animation_interval_follows_a_larger_far_every_on_a_non_due_step(void) {
    interval_follows_settings(0.0F, SCENE_ANIM_TIER_FAR, 2, RENDER_ANIM_EVERY_MAX);
}

/* The frames after which `a` is not due keep the radius the step cleared; the
 * due ones carry the draw's measure. */
static void
assert_measured_only_when_due(scene_t* scene, const scene_animator_t* a) {
    for (int i = 0; i < 2 * RENDER_SETTINGS_DEFAULT.anim.far_every; i++) {
        frame(0);
        if (scene_animator_due(scene, a)) {
            TEST_ASSERT_GREATER_THAN_FLOAT(0.0F, a->drawn_radius_px);
        } else {
            TEST_ASSERT_EQUAL_FLOAT(0.0F, a->drawn_radius_px);
        }
    }
}

static void
test_the_draw_measures_a_bound_copy_only_on_its_due_frames(void) {
    entity_t root = rig_fixture("rig.skin2", NULL);
    scene_t* scene = columns(root);
    scene_animator_t* a = &scene->animators[row_of(entity_find(root, name_hash("red")))];
    render_context_set_settings(render_context_main(), &RENDER_SETTINGS_DEFAULT);
    frame_due(scene, a);
    TEST_ASSERT_EQUAL_INT(RENDER_SETTINGS_DEFAULT.anim.far_every, a->interval);
    assert_measured_only_when_due(scene, a);
    release_fixture();
}

static void
test_the_draw_never_measures_an_unbound_animated_copy(void) {
    entity_t root = rig_fixture("rig.skin2", NULL);
    scene_t* scene = columns(root);
    const entity_t green = entity_find(root, name_hash("green"));
    static const char* const clips[] = {"rig.move", "rig.move"};
    entity_set_enabled(green, true);
    TEST_ASSERT_TRUE(animator_set_clips(green, "rig", clips, 2, NULL));
    TEST_ASSERT_TRUE(animator_play(green, 0, 0));
    const scene_animator_t* unbound = &scene->animators[row_of(green)];
    TEST_ASSERT_FALSE(scene->skinned_renderers[row_of(green)].bound);
    TEST_ASSERT_EQUAL_UINT32(0, unbound->interval);
    render_context_set_settings(render_context_main(), &RENDER_SETTINGS_DEFAULT);
    for (int i = 0; i < 2 * RENDER_SETTINGS_DEFAULT.anim.far_every; i++) {
        frame(0);
        TEST_ASSERT_EQUAL_FLOAT(0.0F, unbound->drawn_radius_px);
    }
    release_fixture();
}

static void
test_the_draw_measures_two_copies_each_on_its_own_due_frames(void) {
    entity_t root = rig_fixture("rig.skin2", "rig.quad");
    scene_t* scene = columns(root);
    const scene_animator_t* red = &scene->animators[row_of(entity_find(root, name_hash("red")))];
    const scene_animator_t* green = &scene->animators[row_of(entity_find(root, name_hash("green")))];
    render_context_set_settings(render_context_main(), &RENDER_SETTINGS_DEFAULT);
    frame_due(scene, red);
    frame_due(scene, green);
    TEST_ASSERT_NOT_EQUAL(red->phase, green->phase);
    TEST_ASSERT_EQUAL_INT(RENDER_SETTINGS_DEFAULT.anim.far_every, red->interval);
    TEST_ASSERT_EQUAL_INT(RENDER_SETTINGS_DEFAULT.anim.far_every, green->interval);
    int red_only = 0, green_only = 0;
    for (int i = 0; i < 2 * RENDER_SETTINGS_DEFAULT.anim.far_every; i++) {
        frame(0);
        const bool red_due = scene_animator_due(scene, red), green_due = scene_animator_due(scene, green);
        TEST_ASSERT_EQUAL(red_due, red->drawn_radius_px > 0.0F);
        TEST_ASSERT_EQUAL(green_due, green->drawn_radius_px > 0.0F);
        red_only += red_due && !green_due;
        green_only += green_due && !red_due;
    }
    TEST_ASSERT_GREATER_THAN_INT(0, red_only);
    TEST_ASSERT_GREATER_THAN_INT(0, green_only);
    release_fixture();
}

static void
test_animation_rate_overrides_and_reset(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    settings.anim.far_every = RENDER_ANIM_EVERY_MIN;
    render_context_set_settings(render_context_main(), &settings);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(anim, far_every), RENDER_ANIM_EVERY_MAX));
    until_due(scene, a);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_INT(RENDER_ANIM_EVERY_MAX, a->interval);
    TEST_ASSERT_FALSE(tune_set(tune_shared(), TUNE_NAME(anim, far_every), RENDER_ANIM_EVERY_MAX + 1));
    until_due(scene, a);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_INT(RENDER_ANIM_EVERY_MAX, a->interval);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(anim, far_every), 0));
    until_due(scene, a);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_INT(RENDER_ANIM_EVERY_MIN, a->interval);
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(anim, far_every)));
    until_due(scene, a);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_INT(RENDER_ANIM_EVERY_MIN, a->interval);
}

static void
test_animation_rate_undrawn_and_fractional_speed(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    const uint32_t dt_ms = ANIM_RATE_DT_MS + 1;
    TEST_ASSERT_TRUE(animator_set_speed(scene_row_entity(scene, 0), ANIMATOR_CURRENT, 1.5F));
    anim_layer_t reference = a->layer;
    for (int i = 0; i < ANIM_RATE_ROUNDS * RENDER_SETTINGS_DEFAULT.anim.far_every; i++) {
        anim_layer_advance(&reference, dt_ms);
        scene_animation_step(scene, dt_ms);
        TEST_ASSERT_EQUAL_INT(RENDER_SETTINGS_DEFAULT.anim.far_every, a->interval);
        TEST_ASSERT_LESS_THAN_UINT32(dt_ms * (uint32_t)a->interval, a->owed_ms);
        if (a->posed) {
            TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
            TEST_ASSERT_EQUAL_UINT16(reference.current.playhead.fraction, a->layer.current.playhead.fraction);
        }
    }
    until_due(scene, a);
    a->drawn_radius_px = RENDER_SETTINGS_DEFAULT.anim.mid_px * 2;
    scene_animation_step(scene, dt_ms);
    TEST_ASSERT_EQUAL_INT(RENDER_ANIM_EVERY_MIN, a->interval);
    scene_animation_step(scene, dt_ms);
    TEST_ASSERT_EQUAL_INT(RENDER_SETTINGS_DEFAULT.anim.far_every, a->interval);
}

static void
test_animation_rate_blend_debt_and_phase_rebind(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    const entity_t entity = scene_row_entity(scene, 0);
    const uint32_t phase = a->phase;
    TEST_ASSERT_NOT_EQUAL(a->phase, scene->animators[1].phase);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    anim_layer_t reference = a->layer;
    anim_layer_advance(&reference, a->owed_ms);
    TEST_ASSERT_TRUE(animator_play(entity, 1, RIG_DURATION_MS));
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.previous.playhead.t_ms);
    TEST_ASSERT_EQUAL_UINT32(0, a->owed_ms);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_TRUE(a->posed);
    TEST_ASSERT_EQUAL_UINT32(ANIM_RATE_DT_MS, a->layer.blended_ms);
    const char* ids[] = {a->clips[0].id, a->clips[1].id};
    TEST_ASSERT_TRUE(animator_set_clips(entity, "rig", ids, 2, NULL));
    TEST_ASSERT_EQUAL_UINT32(phase, a->phase);
}

static void
test_animation_rate_first_placement_jump_and_debt(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* a = &scene->animators[0];
    const render_anim_settings_t settings = RENDER_SETTINGS_DEFAULT.anim;
    const float pixels[] = {settings.mid_px, settings.far_px, settings.mid_px - settings.hysteresis_px / 2,
                            settings.far_px - settings.hysteresis_px / 2};
    const int tiers[] = {SCENE_ANIM_TIER_NEAR, SCENE_ANIM_TIER_MID, SCENE_ANIM_TIER_MID, SCENE_ANIM_TIER_FAR};
    for (size_t i = 0; i < sizeof pixels / sizeof pixels[0]; i++) {
        a->interval = 0;
        a->drawn_radius_px = pixels[i];
        scene->animation_frame = 1;
        scene_animation_step(scene, ANIM_RATE_DT_MS);
        TEST_ASSERT_EQUAL_INT(tiers[i], a->tier);
        TEST_ASSERT_EQUAL_INT(a->interval == RENDER_ANIM_EVERY_MIN, a->posed);
    }
    until_due(scene, a);
    TEST_ASSERT_GREATER_THAN_UINT32(0, a->owed_ms);
    anim_layer_t reference = a->layer;
    anim_layer_advance(&reference, a->owed_ms + ANIM_RATE_DT_MS);
    a->drawn_radius_px = settings.mid_px + settings.hysteresis_px * 2;
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_NEAR, a->tier);
    TEST_ASSERT_TRUE(a->posed);
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
    TEST_ASSERT_EQUAL_UINT32(0, a->owed_ms);
    a->drawn_radius_px = settings.mid_px + settings.hysteresis_px * 2;
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    anim_layer_advance(&reference, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
    a->drawn_radius_px = 0;
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_INT(SCENE_ANIM_TIER_FAR, a->tier);
}

static void
test_animation_rate_property_setters_settle_once_and_show_pays_debt(void) {
    scene_t* scene = rate_fixture();
    scene_animator_t* skin = &scene->animators[0];
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_GREATER_THAN_UINT32(0, skin->owed_ms);
    scene_skin_show(scene, 0);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_UINT32(0, skin->owed_ms);
    TEST_ASSERT_TRUE(skin->posed);
    release_fixture();
    fixture();
    const entity_t root = load("test_pair");
    const entity_t entity = entity_find(root, name_hash("red"));
    static const char* const clips[] = {"property.move"};
    TEST_ASSERT_TRUE(animator_set_clips(entity, NULL, clips, 1, NULL));
    TEST_ASSERT_TRUE(animator_play(entity, 0, 0));
    scene = columns(root);
    scene_animator_t* a = &scene->animators[row_of(entity)];
    a->owed_ms = ANIM_RATE_DT_MS;
    TEST_ASSERT_TRUE(animator_set_speed(entity, ANIMATOR_CURRENT, 1.5F));
    TEST_ASSERT_EQUAL_UINT32(ANIM_RATE_DT_MS, a->layer.current.playhead.t_ms);
    TEST_ASSERT_EQUAL_UINT32(0, a->owed_ms);
    scene_animation_step(scene, 0);
    TEST_ASSERT_EQUAL_UINT32(ANIM_RATE_DT_MS, a->layer.current.playhead.t_ms);
    a->owed_ms = ANIM_RATE_DT_MS;
    anim_layer_t reference = a->layer;
    anim_layer_advance(&reference, ANIM_RATE_DT_MS);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
    TEST_ASSERT_EQUAL_UINT32(0, a->owed_ms);
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    TEST_ASSERT_EQUAL_UINT32(reference.current.playhead.t_ms, a->layer.current.playhead.t_ms);
}

static void
test_animation_rate_seek_preserves_other_copies_debt(void) {
    scene_t* scene = rate_fixture();
    scene_animation_step(scene, ANIM_RATE_DT_MS);
    uint32_t owed[HERD_POOL];
    for (int e = 0; e < HERD_POOL; e++) {
        owed[e] = scene->animators[e].owed_ms;
    }
    TEST_ASSERT_TRUE(animator_seek(scene_row_entity(scene, 0), ANIMATOR_CURRENT, ANIM_RATE_DT_MS));
    TEST_ASSERT_TRUE(scene->animators[0].posed);
    for (int e = 1; e < HERD_POOL; e++) {
        TEST_ASSERT_FALSE(scene->animators[e].posed);
        TEST_ASSERT_EQUAL_UINT32(owed[e], scene->animators[e].owed_ms);
    }
}

static void
test_animation_rate_one_one_disables_skips(void) {
    scene_t* scene = rate_fixture();
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    settings.anim.mid_every = settings.anim.far_every = RENDER_ANIM_EVERY_MIN;
    render_context_set_settings(render_context_main(), &settings);
    for (int step = 0; step < (RENDER_SETTINGS_DEFAULT.anim.far_every); step++) {
        scene_animation_step(scene, ANIM_RATE_DT_MS);
        for (int e = 0; e < HERD_POOL; e++) {
            TEST_ASSERT_TRUE(scene->animators[e].posed);
            TEST_ASSERT_EQUAL_UINT32((step + 1) * ANIM_RATE_DT_MS, scene->animators[e].layer.current.playhead.t_ms);
        }
    }
}

static void
test_skin_step_skips_unposed_entities_before_posed_clusters(void) {
    entity_t scene = rig_fixture("rig.skin4", "rig.quad");
    const entity_t red = entity_find(scene, name_hash("red")), green = entity_find(scene, name_hash("green"));
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(animator_set_paused(red, ANIMATOR_CURRENT, true));
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    TEST_ASSERT_FALSE(columns(scene)->animators[row_of(red)].posed);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(green)].posed);
    TEST_ASSERT_EQUAL_INT16(-1, renderer_mesh(red)->positions[0][0]);
    TEST_ASSERT_EQUAL_INT16(1, renderer_mesh(green)->positions[0][0]);
    TEST_ASSERT_EQUAL_INT16(1, renderer_mesh(green)->nodes[0].bounds.lo.x);
}

static void
test_failed_second_camera_releases_the_first_animator(void) {
    fixture();
    asset_view_t entry;
    scene_asset_t asset;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_find(&fx.pack, "test_aliases", SCENE_ASSET, &entry));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, scene_asset_open(entry, &asset));
    char (*clips)[ASSET_NAME_MAX] = (char (*)[ASSET_NAME_MAX])(uintptr_t)asset.clips;
    memset(clips[1], 0, ASSET_NAME_MAX);
    memcpy(clips[1], "nowhere", sizeof "nowhere");
    const size_t before = memory_free_bytes(MEMORY_APP);
    scene_failure_t why;
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_aliases"), &why));
    TEST_ASSERT_EQUAL_STRING("nowhere", why.what);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_NOT_FOUND, why.asset);
    TEST_ASSERT_TRUE(memory_free_bytes(MEMORY_APP) == before);
}

static void
test_replacing_skin_clips_drives_the_new_clip_after_one_step(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red"));
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    TEST_ASSERT_EQUAL_INT16(1, renderer_mesh(entity)->positions[0][0]);
    static const char* const clips[] = {"rig.back"};
    TEST_ASSERT_TRUE(animator_set_clips(entity, "rig", clips, 1, NULL));
    TEST_ASSERT_TRUE(animator_play(entity, 0, 0));
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    TEST_ASSERT_EQUAL_INT16(-3, renderer_mesh(entity)->positions[0][0]);
    static const char* const property[] = {"property.move"};
    scene_failure_t why;
    TEST_ASSERT_FALSE(animator_set_clips(entity, NULL, property, 1, &why));
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
    TEST_ASSERT_EQUAL_STRING("rig.back", animator_clip_name(entity, 0));
}

static void
test_disabled_property_animator_does_not_advance_or_write(void) {
    fixture();
    entity_t scene = load("test_pair");
    const entity_t entity = entity_find(scene, name_hash("red"));
    static const char* const clips[] = {"property.move"};
    TEST_ASSERT_TRUE(animator_set_clips(entity, NULL, clips, 1, NULL));
    TEST_ASSERT_TRUE(animator_play(entity, 0, 0));
    entity_set_enabled(entity, false);
    const transformf_t before = transform_local(entity);
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    const transformf_t stored = transform_local(entity);

    TEST_ASSERT_EQUAL_MEMORY(&before, &stored, sizeof before);
    TEST_ASSERT_EQUAL_UINT32(0, columns(scene)->animators[row_of(entity)].layer.current.playhead.t_ms);
}

static void
test_set_transform_defers_placement_until_the_scene_draws(void) {
    fixture();
    entity_t scene = load("test_pair");
    const entity_t entity = entity_find(scene, name_hash("red"));
    const int renderer = scene_renderer_index(columns(scene), row_of(entity));
    const mat4f_t before = columns(scene)->renderers[renderer].model;
    transformf_t pose = transformf_identity();
    transformf_set_position(&pose, (vec3f_t){2, 3, 4});
    transform_set_local(entity, pose);
    TEST_ASSERT_TRUE(columns(scene)->flags[row_of(entity)] & SCENE_FLAG_DIRTY);
    TEST_ASSERT_EQUAL_MEMORY(&before, &columns(scene)->renderers[renderer].model, sizeof before);
    columns(scene)->locals[row_of(entity)].cached = true;
    scene_render(RIG_DURATION_MS / 2, 0, SIZE, SIZE);
    TEST_ASSERT_TRUE(columns(scene)->locals[row_of(entity)].cached);
    TEST_ASSERT_TRUE(columns(scene)->flags[row_of(entity)] & SCENE_FLAG_DIRTY);
    TEST_ASSERT_EQUAL_MEMORY(&before, &columns(scene)->renderers[renderer].model, sizeof before);
    TEST_ASSERT_TRUE(camera_activate(camera_first(scene)));
    frame(0);
    const mat4f_t wanted = transformf_compute_matrix(&pose);
    TEST_ASSERT_EQUAL_MEMORY(&wanted, &columns(scene)->renderers[renderer].model, sizeof wanted);
    TEST_ASSERT_FALSE(columns(scene)->flags[row_of(entity)] & SCENE_FLAG_DIRTY);
}

/* `scene`'s skeleton animators and all its animators. */
static void
assert_animator_counts(entity_t scene, int skeletons, int all) {
    TEST_ASSERT_EQUAL_INT(skeletons, columns(scene)->skeleton_animator_count);
    TEST_ASSERT_EQUAL_INT(all, columns(scene)->animator_count);
}

static void
test_skeleton_animator_count_tracks_attachment_replacement_and_release(void) {
    fixture();
    entity_t scene = load("test_pair");
    const entity_t red = entity_find(scene, name_hash("red")), green = entity_find(scene, name_hash("green"));
    assert_animator_counts(scene, 0, 0);
    static const char* const clips[] = {"rig.move"};
    TEST_ASSERT_TRUE(animator_set_clips(red, "rig", clips, 1, NULL));
    assert_animator_counts(scene, 1, 1);
    TEST_ASSERT_TRUE(animator_set_clips(red, "rig", clips, 1, NULL));
    assert_animator_counts(scene, 1, 1);
    TEST_ASSERT_TRUE(animator_set_clips(green, "rig", clips, 1, NULL));
    assert_animator_counts(scene, 2, 2);
    static const char* const property[] = {"property.move"};
    TEST_ASSERT_TRUE(animator_set_clips(red, NULL, property, 1, NULL));
    assert_animator_counts(scene, 1, 2);
    scene_animation_release(columns(scene));
    assert_animator_counts(scene, 0, 0);
}

#ifdef HOST_HEAP_ARENA
static void
test_scene_without_animators_does_not_access_components(void) {
    fixture();
    scene_t untouched = *columns(load("test_pair"));
    untouched.animators = NULL;
    untouched.skinned_renderers = NULL;
    scene_animation_step(&untouched, RIG_DURATION_MS / 2);
}

static void
test_static_scene_and_unposed_skin_do_not_dispatch_jobs(void) {
    fixture();
    entity_t scene = load("test_pair");
    const int before = job_calls_count();
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    TEST_ASSERT_EQUAL_INT(before, job_calls_count());
    release_fixture();
    scene = rig_fixture("rig.skin2", NULL);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(animator_set_paused(entity_find(scene, name_hash("red")), ANIMATOR_CURRENT, true));
    const int paused = job_calls_count();
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    TEST_ASSERT_EQUAL_INT(1, columns(scene)->staged_count); /* one animated entity: its slice runs inline */
    TEST_ASSERT_EQUAL_INT(paused, job_calls_count());
    scene_skinned_renderer_t* skin = skin_of(entity_find(scene, name_hash("red")));
    const entity_t entity = entity_find(scene, name_hash("red"));
    scene_row_t* staged = malloc(sizeof *staged * (size_t)columns(scene)->asset.entity_count);
    TEST_ASSERT_NOT_NULL(staged);
    for (int entities = 1; entities <= columns(scene)->asset.entity_count; entities++) {
        for (int e = 0; e < entities; e++) {
            staged[e] = entities == 1 ? row_of(entity) : (scene_row_t)e;
        }
        for (int clusters = 1; clusters <= skin->bind.cluster_count; clusters++) {
            scene_t limited = *columns(scene);
            limited.staged = staged;
            limited.staged_count = entities;
            const int saved = skin->bind.cluster_count;
            skin->bind.cluster_count = clusters;
            TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, false));
            columns(scene)->animators[row_of(entity)].dirty = true;
            const int calls = job_calls_count();
            scene_animation_step(&limited, 0);
            TEST_ASSERT_EQUAL_INT(calls + (entities > 1) + (clusters > 1), job_calls_count());
            TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
            TEST_ASSERT_EQUAL_INT16(skin->bind.positions[0][0], skin->output.positions[0][0]);
            skin->bind.cluster_count = saved;
        }
    }
    free(staged);
}
#endif

static void
test_disabled_light_skin_and_two_object_rotations(void) {
    entity_t scene = rig_fixture("rig.skin2", "rig.quad");
    const entity_t red = entity_find(scene, name_hash("red")), green = entity_find(scene, name_hash("green"));
    const entity_t light = entity_find(scene, name_hash("camera"));
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    transformf_t transform = transform_local(green);
    transform.rotation = quatf_from_euler((vec3f_t){MATH_PI / 2, 0, 0});
    transform_set_local(green, transform);
    scene_animation_step(columns(scene), 0);
    const scene_skinned_renderer_t* a = skin_of(red);
    const scene_skinned_renderer_t* b = skin_of(green);
    TEST_ASSERT_FLOAT_WITHIN(0.0001F, SCENE_LIGHT_AXIS.y, columns(scene)->world_lights.direction[0].y);
    TEST_ASSERT_FLOAT_WITHIN(0.0001F, quatf_rotate(transform.rotation, SCENE_LIGHT_AXIS).z,
                             b->normal_palette[0].m[2][1]);
    entity_set_enabled(light, false);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_EQUAL_INT(0, columns(scene)->world_lights.count);
    for (int v = 0; v < a->bind.vertex_count; v++) {
        for (int c = 0; c < R3D_SKIN_LIGHT_CHANNELS; c++) {
            TEST_ASSERT_EQUAL_UINT8(0, a->colors[v][c]);
        }
    }
    columns(scene)->ambient_color = SCENE_LIGHT_COLOR_DEFAULT;
    columns(scene)->ambient_intensity = 1;
    columns(scene)->flags[row_of(light)] |= SCENE_FLAG_SKIN_DIRTY;
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_EQUAL_MEMORY(a->bind.colors, a->colors, (size_t)a->bind.vertex_count * R3D_SKIN_LIGHT_CHANNELS);
    entity_set_enabled(red, false);
    entity_set_enabled(light, true);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_FALSE(columns(scene)->animators[row_of(red)].posed);
    TEST_ASSERT_NULL(a->light_storage); /* a disabled skin gives its buffers back */
    TEST_ASSERT_EQUAL_PTR(a->bind.colors, renderer_mesh(red)->colors);
    TEST_ASSERT_EQUAL_INT(1, columns(scene)->world_lights.count);
    release_fixture();
}

static void
test_light_transfer_allocation_refuses_without_changes(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t lamp = entity_find(scene, name_hash("camera"));
    scene_fail_allocation_after = 0;
    TEST_ASSERT_FALSE(light_set_intensity(lamp, 1));
    TEST_ASSERT_NULL(columns(scene)->light_transfer);
    TEST_ASSERT_EQUAL_INT(0, columns(scene)->light_count);
    TEST_ASSERT_EQUAL_INT(SCENE_LIGHT_NONE, columns(scene)->lights[row_of(lamp)].kind);
    scene_fail_allocation_after = -1;
}

/* A scene whose root is disabled costs nothing: while another scene's camera
 * draws, it is neither resolved (its changes stay DIRTY) nor posed. */
static void
test_a_disabled_scene_is_not_resolved_or_posed(void) {
    scene_fail_allocation_after = -1;
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red"));
    entity_set_enabled(scene, false);
    (void)show("test_sky");
    transformf_t pose = transform_local(entity);
    pose.rotation = quatf_from_euler((vec3f_t){MATH_PI, 0, 0});
    transform_set_local(entity, pose);
    for (int frame = 0; frame < FRAMES_TO_SETTLE; frame++) {
        scene_render(0, 0, SIZE, SIZE);
        TEST_ASSERT_FALSE(columns(scene)->animators[row_of(entity)].posed);
    }
    TEST_ASSERT_TRUE((columns(scene)->flags[row_of(entity)] & SCENE_FLAG_DIRTY) != 0);
    release_fixture();
}

static void
test_idle_lit_skin_skips_and_transform_changes_run(void) {
    scene_fail_allocation_after = -1;
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red"));
    const entity_t light = entity_find(scene, name_hash("camera"));
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    entity_t active_scene = show("test_sky");
    TEST_ASSERT_FALSE(handle_equal(scene, active_scene));
    scene_render(0, 0, SIZE, SIZE);
    for (int frame = 0; frame < 3; frame++) {
        scene_render(0, 0, SIZE, SIZE);
        TEST_ASSERT_FALSE(columns(scene)->animators[row_of(entity)].posed);
    }
    /* Drawn through the other scene's camera, the rig is resolved: nothing is left DIRTY. */
    TEST_ASSERT_TRUE((columns(scene)->flags[row_of(entity)] & SCENE_FLAG_DIRTY) == 0);
    transformf_t pose = transform_local(light);
    pose.rotation = quatf_from_euler((vec3f_t){MATH_PI, 0, 0});
    transform_set_local(light, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    columns(scene)->flags[row_of(light)] &= (uint8_t)~SCENE_FLAG_DIRTY;
    transform_set_local(entity, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    release_fixture();
}

static void
test_invalid_normal_transform_skips_lighting_and_recovers(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red")), light = entity_find(scene, name_hash("camera"));
    scene_skinned_renderer_t* skin = skin_of(entity);
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    columns(scene)->ambient_color = SCENE_LIGHT_COLOR_DEFAULT;
    columns(scene)->ambient_intensity = 1;
    static const float scales[] = {0, NAN, INFINITY};
    for (size_t i = 0; i < sizeof scales / sizeof scales[0]; i++) {
        transformf_t pose = transform_local(entity);
        transformf_set_scale(&pose, (vec3f_t){scales[i], 1, 1});
        transform_set_local(entity, pose);
        scene_animation_step(columns(scene), 0);
        TEST_ASSERT_FALSE(skin->lighting_valid);
        TEST_ASSERT_EQUAL_PTR(skin->colors, renderer_mesh(entity)->colors);
        for (int v = 0; v < skin->bind.vertex_count; v++) {
            for (int c = 0; c < R3D_SKIN_LIGHT_CHANNELS; c++) {
                TEST_ASSERT_EQUAL_UINT8(0, skin->colors[v][c]);
            }
        }
    }
    transformf_t pose = transform_local(entity);
    transformf_set_scale(&pose, vec3f_one());
    transform_set_local(entity, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(skin->lighting_valid);
    TEST_ASSERT_GREATER_THAN_UINT8(0, skin->colors[0][0]);
}

static void
test_lit_load_unload_releases_internal_storage(void) {
    const size_t before = memory_free_bytes(MEMORY_INTERNAL);
    entity_t scene = rig_fixture("rig.skin2", "rig.quad");
    TEST_ASSERT_TRUE(light_set_intensity(entity_find(scene, name_hash("camera")), 1));
    TEST_ASSERT_LESS_THAN_UINT(before, memory_free_bytes(MEMORY_INTERNAL));
    const entity_t red = entity_find(scene, name_hash("red"));
    TEST_ASSERT_TRUE(renderer_set_skin(red, "rig.skin4", NULL));
    TEST_ASSERT_LESS_THAN_UINT(before, memory_free_bytes(MEMORY_INTERNAL));
    TEST_ASSERT_TRUE(renderer_set_skin(red, "rig.skin2", NULL));
    release_fixture();
    TEST_ASSERT_EQUAL_UINT(before, memory_free_bytes(MEMORY_INTERNAL));
}

static void
test_first_light_storage_rollback_and_lit_skin_allocation_failure(void) {
    entity_t scene = rig_fixture("rig.skin2", "rig.quad");
    const entity_t red = entity_find(scene, name_hash("red")), green = entity_find(scene, name_hash("green"));
    const entity_t light = entity_find(scene, name_hash("camera"));
    scene_skinned_renderer_t* a = skin_of(red);
    scene_skinned_renderer_t* b = skin_of(green);
    scene_t* saved = suite_test_calloc(1, sizeof *saved); /* off the stack: the chain under the fixture is deep */
    const size_t free_before = memory_free_bytes(MEMORY_INTERNAL);
    for (int allocation = 0; allocation < 3; allocation++) {
        *saved = *columns(scene);
        const uint8_t flags = columns(scene)->flags[row_of(light)];
        scene_fail_allocation_after = allocation;
        TEST_ASSERT_FALSE(light_set_intensity(light, 1));
        TEST_ASSERT_EQUAL_MEMORY(saved, columns(scene), sizeof *saved);
        TEST_ASSERT_EQUAL_UINT8(flags, columns(scene)->flags[row_of(light)]);
        TEST_ASSERT_EQUAL_INT(SCENE_LIGHT_NONE, columns(scene)->lights[row_of(light)].kind);
        TEST_ASSERT_NULL(a->light_storage);
        TEST_ASSERT_NULL(b->light_storage);
        TEST_ASSERT_NULL(a->colors);
        TEST_ASSERT_NULL(b->colors);
        TEST_ASSERT_NULL(a->normal_palette);
        TEST_ASSERT_NULL(b->normal_palette);
        TEST_ASSERT_EQUAL_PTR(a->bind.colors, renderer_mesh(red)->colors);
        TEST_ASSERT_EQUAL_PTR(b->bind.colors, renderer_mesh(green)->colors);
        TEST_ASSERT_EQUAL_UINT(free_before, memory_free_bytes(MEMORY_INTERNAL));
    }
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    const void* storage = a->storage;
    const void* light_storage = a->light_storage;
    const void* colors = renderer_mesh(red)->colors;
    const size_t lit_free = memory_free_bytes(MEMORY_INTERNAL);
    scene_fail_allocation_after = 0;
    scene_failure_t why;
    TEST_ASSERT_FALSE(renderer_set_skin(red, "rig.skin4", &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);
    TEST_ASSERT_EQUAL_PTR(storage, a->storage);
    TEST_ASSERT_EQUAL_PTR(light_storage, a->light_storage);
    TEST_ASSERT_EQUAL_PTR(colors, renderer_mesh(red)->colors);
    TEST_ASSERT_EQUAL_UINT(lit_free, memory_free_bytes(MEMORY_INTERNAL));
}

static void
test_paused_skin_setters_replacement_and_reenable(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red")), light = entity_find(scene, name_hash("camera"));
    scene_skinned_renderer_t* skin = skin_of(entity);
    TEST_ASSERT_NULL(skin->colors);
    TEST_ASSERT_NULL(skin->normal_palette);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    transformf_t pose = transform_local(light);
    pose.rotation = quatf_from_euler((vec3f_t){MATH_PI / 2, 0, 0});
    transform_set_local(light, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_UINT8_WITHIN(1, skin->bind.colors[0][0], skin->colors[0][0]);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_FALSE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_TRUE(light_set_intensity(light, 0));
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_EQUAL_UINT8(0, skin->colors[0][0]);
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(light_set_color(light, (vec3f_t){0, 1, 1}));
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_EQUAL_UINT8(0, skin->colors[0][0]);
    TEST_ASSERT_TRUE(light_set_color(light, SCENE_LIGHT_COLOR_DEFAULT));
    TEST_ASSERT_TRUE(renderer_set_skin(entity, "rig.skin4", NULL));
    TEST_ASSERT_EQUAL_PTR(skin->colors, renderer_mesh(entity)->colors);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_GREATER_THAN_UINT8(0, skin->bind.colors[0][0]);
    TEST_ASSERT_UINT8_WITHIN(1, skin->bind.colors[0][0], skin->colors[0][0]);
    entity_set_enabled(entity, false);
    TEST_ASSERT_TRUE(light_set_color(light, SCENE_LIGHT_COLOR_DEFAULT));
    scene_animation_step(columns(scene), 0);
    entity_set_enabled(entity, true);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_UINT8_WITHIN(1, skin->bind.colors[0][0], skin->colors[0][0]);
}

/* A skin's buffers are two heap blocks, and the device heap rounds each block
 * by where it lands, so the same buffers taken again match to within that. */
enum { SKIN_BLOCKS = 2, HEAP_BLOCK_ROUNDING = 8 };

/* A skin holds its buffers only while its entity is active, so memory follows
 * the copies shown, not the pool: the herd loads its pool holding none, one
 * copy shown takes one copy's buffers, and a disabled copy gives its back at once. */
static void
test_a_skin_holds_its_buffers_only_while_its_entity_is_active(void) {
    fixture();
    entity_t herd = load("test_herd");
    entity_t copies[HERD_POOL];
    for (int i = 0; i < HERD_POOL; i++) {
        copies[i] = entity_at(herd, i);
        TEST_ASSERT_NULL(skin_of(copies[i])->storage);
    }
    /* Counted across both RAMs: MEMORY_FAST puts a copy's buffers off chip once the on-chip reserve is reached. */
    const size_t loaded = memory_free_bytes(MEMORY_FAST);
    for (int i = 1; i < HERD_POOL; i++) {
        entity_set_enabled(copies[i], false);
    }
    scene_animation_step(columns(herd), 0);
    const size_t one = loaded - memory_free_bytes(MEMORY_FAST);
    TEST_ASSERT_GREATER_THAN_UINT(0, one);
    TEST_ASSERT_EQUAL_PTR(skin_of(copies[0])->output.positions, renderer_mesh(copies[0])->positions);
    for (int i = 1; i < HERD_POOL; i++) {
        TEST_ASSERT_NULL(skin_of(copies[i])->storage);
        TEST_ASSERT_NULL(skin_of(copies[i])->light_storage);
        TEST_ASSERT_EQUAL_PTR(skin_of(copies[i])->bind.positions, renderer_mesh(copies[i])->positions);
    }
    for (int i = 1; i < HERD_POOL; i++) {
        entity_set_enabled(copies[i], true);
    }
    scene_animation_step(columns(herd), 0);

    TEST_ASSERT_UINT_WITHIN(HERD_POOL * SKIN_BLOCKS * HEAP_BLOCK_ROUNDING, loaded - one * HERD_POOL,
                            memory_free_bytes(MEMORY_FAST));
    for (int i = 1; i < HERD_POOL; i++) {
        entity_set_enabled(copies[i], false);
    }
    TEST_ASSERT_EQUAL_UINT(loaded - one, memory_free_bytes(MEMORY_FAST));
    entity_set_enabled(copies[0], false);
    TEST_ASSERT_EQUAL_UINT(loaded, memory_free_bytes(MEMORY_FAST));
}

/* A skin disabled and enabled again draws the frame it drew before: its first
 * step back re-skins it from its animator's pose and relights it. */
static void
test_a_skin_disabled_and_enabled_again_draws_the_same_frame(void) {
    const size_t picture = sizeof(*fx.pixels) * SIZE * SIZE;
    entity_t scene = rig_fixture("rig.skin4", "rig.quad");
    const entity_t green = entity_find(scene, name_hash("green"));
    TEST_ASSERT_TRUE(light_set_intensity(entity_find(scene, name_hash("camera")), 1));
    scene_animation_step(columns(scene), RIG_DURATION_MS / RIG_TRAVEL);
    frame(0);
    memcpy(fx.held, fx.pixels, picture);
    /* Counted across both RAMs: MEMORY_FAST puts the buffers off chip once the on-chip reserve is reached. */
    const size_t shown = memory_free_bytes(MEMORY_FAST);
    entity_set_enabled(green, false);
    TEST_ASSERT_GREATER_THAN_UINT(shown, memory_free_bytes(MEMORY_FAST));
    frame(0);
    TEST_ASSERT_NOT_EQUAL_INT(0, memcmp(fx.held, fx.pixels, picture));
    entity_set_enabled(green, true);
    frame(0);
    TEST_ASSERT_UINT_WITHIN(SKIN_BLOCKS * HEAP_BLOCK_ROUNDING, shown, memory_free_bytes(MEMORY_FAST));
    TEST_ASSERT_EQUAL_MEMORY(fx.held, fx.pixels, picture);
}

static void
test_a_transient_skin_allocation_failure_recovers_during_repack(void) {
    fixture();
    entity_t herd = load("test_herd");
    const entity_t second = entity_at(herd, 1);
    for (int i = 1; i < HERD_POOL; i++) {
        entity_set_enabled(entity_at(herd, i), false);
    }
    scene_animation_step(columns(herd), 0);
    entity_set_enabled(second, true);
    scene_fail_allocation_after = 0;
    scene_animation_step(columns(herd), 0);
    TEST_ASSERT_EQUAL_INT(-1, scene_fail_allocation_after);
    scene_failure_t why = {0};
    TEST_ASSERT_FALSE(scene_failure(herd, &why));
    TEST_ASSERT_NOT_NULL(skin_of(second)->storage);
    scene_resolve(columns(herd));
    TEST_ASSERT_EQUAL_INT(2, columns(herd)->active_renderer_count);
}

static void
test_runtime_scale_and_reflection_match_float_reference(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red")), light = entity_find(scene, name_hash("camera"));
    TEST_ASSERT_TRUE(skin_set_light_mode(entity, SKIN_LIGHT_RENORMALISED));
    scene_skinned_renderer_t* skin = skin_of(entity);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    transformf_t lamp = transform_local(light);
    lamp.rotation = quatf_from_euler((vec3f_t){MATH_PI / 2, 0, 0});
    transform_set_local(light, lamp);
    uint8_t* record = (uint8_t*)(uintptr_t)skin->skin.vertices;
    for (int v = 0; v < skin->bind.vertex_count; v++) {
        int8_t* normal = (int8_t*)(record + v * skin->skin.vertex_stride + 2 * skin->skin.influences);
        normal[0] = normal[2] = R3D_SKIN_NORMAL_SCALE;
        normal[1] = 0;
    }
    static const float scales[] = {2, -2};
    for (size_t i = 0; i < sizeof scales / sizeof scales[0]; i++) {
        transformf_t pose = transform_local(entity);
        transformf_set_scale(&pose, (vec3f_t){scales[i], 1, 1});
        transform_set_local(entity, pose);
        scene_animation_step(columns(scene), 0);
        TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
        const vec3f_t normal = {1 / scales[i], 0, 1};
        const float facing = normal.z / vec3f_length(normal);
        const float albedo = powf(skin->bind.colors[0][0] / (float)R3D_SKIN_LIGHT_BYTE_SCALE, R3D_SKIN_LIGHT_GAMMA);
        const int expected = (int)lrintf(R3D_SKIN_LIGHT_BYTE_SCALE * powf(albedo * facing, 1 / R3D_SKIN_LIGHT_GAMMA));
        TEST_ASSERT_UINT8_WITHIN(2, expected, skin->colors[0][0]);
    }
}

static void
test_property_transform_relights_paused_skin(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red")), light = entity_find(scene, name_hash("camera"));
    static const char* const clips[] = {"property.move"};
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    TEST_ASSERT_TRUE(animator_set_clips(light, NULL, clips, 1, NULL));
    TEST_ASSERT_TRUE(animator_play(light, 0, 0));
    scene_animation_step(columns(scene), 0);
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_EQUAL_FLOAT(RIG_TRAVEL / 2, columns(scene)->locals[row_of(entity)].position.x);
}

static void
test_face_color_skin_refuses_lights_and_lit_attachment(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red")), light = entity_find(scene, name_hash("camera"));
    scene_skinned_renderer_t* skin = skin_of(entity);
    const uint8_t (*colors)[R3D_SKIN_LIGHT_CHANNELS] = skin->bind.colors;
    skin->bind.colors = NULL;
    static const uint16_t face_colors[] = {0};
    skin->bind.face_colors = face_colors;
    TEST_ASSERT_FALSE(light_set_intensity(light, 1));
    TEST_ASSERT_FALSE(light_set_color(light, SCENE_LIGHT_COLOR_DEFAULT));
    TEST_ASSERT_EQUAL_INT(0, columns(scene)->light_count);
    TEST_ASSERT_NULL(columns(scene)->light_transfer);
    skin->bind.colors = colors;
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    const void* storage = skin->storage;
    skin->bind.colors = NULL;
    scene_failure_t why;
    TEST_ASSERT_FALSE(renderer_set_skin(entity, "rig.skin4", &why));
    TEST_ASSERT_EQUAL_PTR(storage, skin->storage);
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
    TEST_ASSERT_EQUAL_STRING(SCENE_LIGHT_FAILURE_ALBEDO, why.what);
    skin->bind.colors = colors;
}

static void
test_light_attachment_defaults_refusals_and_capacity(void) {
    enum { ENTITIES = R3D_SKIN_LIGHT_MAX + 1, LAMPS_PACK_MAX = 2048 };

    /* one more top-level entity than the lights a scene holds, and nothing else */
    static const scene_spec_t lamps = {
        .id = "test_lamps",
        .entity_count = ENTITIES,
        .entities = {
            {"lamp0", IDENTITY}, {"lamp1", IDENTITY}, {"lamp2", IDENTITY}, {"lamp3", IDENTITY}, {"lamp4", IDENTITY}}};
    _Static_assert(ENTITIES <= sizeof lamps.entities / sizeof lamps.entities[0], "a lamp per entity");
    fixture();
    void* raw = NULL;
    uint8_t* bytes = test_alloc_aligned(LAMPS_PACK_MAX, ASSET_PACK_BASE_ALIGN, &raw);
    TEST_ASSERT_NOT_NULL(bytes);
    test_pack_t built = test_pack_begin(bytes, LAMPS_PACK_MAX, 1);
    make_scene_entry(test_pack_add(&built, lamps.id, SCENE_ASSET, scene_entry_size(&lamps)), &lamps);
    asset_pack_t pack;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&pack, bytes, test_pack_finish(&built)));
    const entity_t root = scene_load_from(&pack, lamps.id);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    entity_t lamp[ENTITIES];
    for (int i = 0; i < ENTITIES; i++) {
        lamp[i] = entity_at(root, i);
    }
    TEST_ASSERT_TRUE(light_set_color(lamp[0], (vec3f_t){0.5F, 0.25F, 0.125F}));
    TEST_ASSERT_EQUAL_FLOAT(SCENE_LIGHT_INTENSITY_DEFAULT, light_intensity(lamp[0]));
    TEST_ASSERT_TRUE(light_set_intensity(lamp[1], 2.0F));
    TEST_ASSERT_EQUAL_FLOAT(1.0F, light_color(lamp[1]).x);
    TEST_ASSERT_EQUAL_FLOAT(0, light_color(lamp[2]).x);
    static const vec3f_t invalid[] = {{-0.1F, 0, 0}, {0, 1.1F, 0}, {0, 0, NAN}, {INFINITY, 0, 0}};
    for (size_t i = 0; i < sizeof invalid / sizeof invalid[0]; i++) {
        TEST_ASSERT_FALSE(light_set_color(lamp[0], invalid[i]));
        TEST_ASSERT_FALSE(light_set_color(lamp[2], invalid[i]));
        TEST_ASSERT_EQUAL_FLOAT(0.5F, light_color(lamp[0]).x);
        TEST_ASSERT_EQUAL_INT(2, columns(root)->light_count);
    }
    static const float invalid_intensity[] = {-1, NAN, INFINITY};
    for (size_t i = 0; i < sizeof invalid_intensity / sizeof invalid_intensity[0]; i++) {
        TEST_ASSERT_FALSE(light_set_intensity(lamp[1], invalid_intensity[i]));
        TEST_ASSERT_EQUAL_FLOAT(2, light_intensity(lamp[1]));
    }
    TEST_ASSERT_FALSE(light_set_intensity(ENTITY_NONE, 1));
    TEST_ASSERT_FALSE(light_set_color(ENTITY_NONE, SCENE_LIGHT_COLOR_DEFAULT));
    for (int i = 2; i < R3D_SKIN_LIGHT_MAX; i++) {
        TEST_ASSERT_TRUE(light_set_intensity(lamp[i], 1));
    }
    TEST_ASSERT_FALSE(light_set_intensity(lamp[R3D_SKIN_LIGHT_MAX], 1));
    TEST_ASSERT_FALSE(light_set_color(lamp[R3D_SKIN_LIGHT_MAX], SCENE_LIGHT_COLOR_DEFAULT));
    TEST_ASSERT_EQUAL_INT(SCENE_LIGHT_NONE, columns(root)->lights[R3D_SKIN_LIGHT_MAX].kind);
    TEST_ASSERT_TRUE(light_set_intensity(lamp[0], 3));
    TEST_ASSERT_TRUE(light_set_intensity(lamp[0], 1e-38F));
    TEST_ASSERT_TRUE(light_set_intensity(lamp[0], 3e38F));
    scene_release(root);
    test_free_aligned(raw);
}

static __attribute__((noinline)) void
check_scene_light_rotation(entity_t scene, vec3f_t sun_angles) {
    const entity_t entity = entity_find(scene, name_hash("red"));
    const entity_t light = entity_find(scene, name_hash("camera"));
    const entity_t baked = entity_find(scene, name_hash("green"));
    scene_skinned_renderer_t* skin = skin_of(entity);
    const r3d_lit_mesh_t* mesh = renderer_mesh(entity);
    const r3d_lit_mesh_t* static_mesh = renderer_mesh(baked);
    uint8_t baked_colors[QUAD_VERTICES][3];
    memcpy(baked_colors, static_mesh->colors, sizeof baked_colors);
    TEST_ASSERT_EQUAL_PTR(skin->bind.colors, mesh->colors);
    TEST_ASSERT_EQUAL_FLOAT(SCENE_TONEMAP_WHITE_NONE, columns(scene)->tonemap_white);
    TEST_ASSERT_TRUE(light_set_intensity(light, 1));
    transformf_t pose = transform_local(light);
    pose.rotation = quatf_from_euler(sun_angles);
    transform_set_local(light, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_FLOAT_WITHIN(0.01F, quatf_rotate(pose.rotation, SCENE_LIGHT_AXIS).x,
                             columns(scene)->world_lights.direction[0].x);
    TEST_ASSERT_FLOAT_WITHIN(0.01F, quatf_rotate(pose.rotation, SCENE_LIGHT_AXIS).y,
                             columns(scene)->world_lights.direction[0].y);
    TEST_ASSERT_FLOAT_WITHIN(0.01F, quatf_rotate(pose.rotation, SCENE_LIGHT_AXIS).z,
                             columns(scene)->world_lights.direction[0].z);
    TEST_ASSERT_EQUAL_PTR(skin->colors, mesh->colors);
    TEST_ASSERT_EQUAL_MEMORY(baked_colors, static_mesh->colors, sizeof baked_colors);
    uint8_t lit_colors[RIG_VERTICES][3];
    memcpy(lit_colors, mesh->colors, sizeof lit_colors);
    const size_t bytes = r3d_skin_output_bytes(&skin->bind);
    void* block = malloc(bytes);
    TEST_ASSERT_NOT_NULL(block);
    r3d_skin_output_t output;
    TEST_ASSERT_TRUE(r3d_skin_output_init(&skin->bind, block, bytes, &output));
    uint8_t (*expected)[3] = malloc(RIG_VERTICES * sizeof *expected);
    TEST_ASSERT_NOT_NULL(expected);
    r3d_skin_clusters_lit(&skin->skin, &skin->bind, skin->palette, 0, skin->bind.cluster_count, &output,
                          skin->normal_palette, &columns(scene)->world_lights, expected);
    TEST_ASSERT_EQUAL_MEMORY(expected, mesh->colors, RIG_VERTICES * sizeof *expected);
    free(expected);
    free(block);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    pose.rotation = quatf_from_euler((vec3f_t){MATH_PI, 0, 0});
    transform_set_local(light, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_NOT_EQUAL(0, memcmp(lit_colors, mesh->colors, sizeof lit_colors));
    pose.rotation = quatf_identity();
    transform_set_local(light, pose);
    scene_animation_step(columns(scene), 0);
    memcpy(lit_colors, mesh->colors, sizeof lit_colors);
    const quatf_t turn = quatf_from_euler(sun_angles);
    pose.rotation = turn;
    transform_set_local(light, pose);
    transformf_t renderer = transform_local(entity);
    renderer.rotation = turn;
    transform_set_local(entity, renderer);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_EQUAL_MEMORY(lit_colors, mesh->colors, sizeof lit_colors);
}

static void
test_scene_light_rotation_shades_only_skin_and_matches_kernel(void) {
    static const char* const skins[] = {"rig.skin2", "rig.skin4"};

    const vec3f_t sun_angles = {40.0F * MATH_PI / MATH_HALF_TURN_DEGREES, 30.0F * MATH_PI / MATH_HALF_TURN_DEGREES, 0};
    for (size_t i = 0; i < sizeof skins / sizeof skins[0]; i++) {
        entity_t scene = rig_fixture(skins[i], NULL);
        check_scene_light_rotation(scene, sun_angles);
        release_fixture();
    }
}

static void
test_skin_modes_share_table_transactionally_and_rebuild_only_for_lights(void) {
    const size_t before = memory_free_bytes(MEMORY_INTERNAL);
    entity_t scene = rig_fixture("rig.skin2", "rig.quad");
    const entity_t red = entity_find(scene, name_hash("red")), green = entity_find(scene, name_hash("green")),
                   lamp = entity_find(scene, name_hash("camera"));
    scene_skinned_renderer_t* a = skin_of(red);
    TEST_ASSERT_EQUAL_INT(SKIN_LIGHT_DIRECT, a->light_mode);
    TEST_ASSERT_TRUE(light_set_intensity(lamp, 1));
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_NULL(columns(scene)->light_table);
    const size_t lit_free = memory_free_bytes(MEMORY_INTERNAL);
    const void* tail = a->light_storage;
    scene_fail_allocation_after = 0;
    TEST_ASSERT_FALSE(skin_set_light_mode(red, SKIN_LIGHT_TABLE));
    TEST_ASSERT_EQUAL_INT(SKIN_LIGHT_DIRECT, a->light_mode);
    TEST_ASSERT_NULL(columns(scene)->light_table);
    TEST_ASSERT_EQUAL_UINT(lit_free, memory_free_bytes(MEMORY_INTERNAL));
    scene_fail_allocation_after = -1;
    TEST_ASSERT_TRUE(skin_set_light_mode(red, SKIN_LIGHT_RENORMALISED));
    TEST_ASSERT_EQUAL_PTR(tail, a->light_storage);
    TEST_ASSERT_EQUAL_UINT(lit_free, memory_free_bytes(MEMORY_INTERNAL));
    TEST_ASSERT_TRUE(skin_set_light_mode(red, SKIN_LIGHT_TABLE));
    TEST_ASSERT_LESS_OR_EQUAL_UINT(lit_free - sizeof *columns(scene)->light_table, memory_free_bytes(MEMORY_INTERNAL));
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_FALSE(columns(scene)->light_table_dirty);
    const uint32_t cell = columns(scene)->light_table->cells[0];
    columns(scene)->light_table->cells[0] ^= 1U;
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    TEST_ASSERT_EQUAL_UINT32(cell ^ 1U, columns(scene)->light_table->cells[0]);
    transformf_t pose = transform_local(red);
    pose.rotation = quatf_from_euler((vec3f_t){0, 0, MATH_PI / 2});
    transform_set_local(red, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_EQUAL_UINT32(cell ^ 1U, columns(scene)->light_table->cells[0]);
    TEST_ASSERT_TRUE(light_set_intensity(lamp, 1));
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_EQUAL_UINT32(cell, columns(scene)->light_table->cells[0]);
    columns(scene)->light_table->cells[0] ^= 1U;
    pose = transform_local(lamp);
    pose.rotation = quatf_from_euler((vec3f_t){0, 0, MATH_PI / 2});
    transform_set_local(lamp, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_FALSE(columns(scene)->light_table_dirty);
    TEST_ASSERT_NOT_EQUAL(cell ^ 1U, columns(scene)->light_table->cells[0]);
    const void* shared = columns(scene)->light_table;
    TEST_ASSERT_TRUE(skin_set_light_mode(green, SKIN_LIGHT_TABLE));
    TEST_ASSERT_EQUAL_PTR(shared, columns(scene)->light_table);
    TEST_ASSERT_TRUE(skin_set_light_mode(red, SKIN_LIGHT_DIRECT));
    TEST_ASSERT_EQUAL_PTR(shared, columns(scene)->light_table);
    TEST_ASSERT_TRUE(skin_set_light_mode(green, SKIN_LIGHT_RENORMALISED));
    TEST_ASSERT_NULL(columns(scene)->light_table);
    TEST_ASSERT_EQUAL_UINT(lit_free, memory_free_bytes(MEMORY_INTERNAL));
    TEST_ASSERT_TRUE(skin_set_light_mode(green, SKIN_LIGHT_TABLE));
    TEST_ASSERT_TRUE(renderer_set_skin(green, "rig.quad", NULL));
    TEST_ASSERT_NULL(columns(scene)->light_table);
    release_fixture();
    TEST_ASSERT_EQUAL_UINT(before, memory_free_bytes(MEMORY_INTERNAL));
}

static void
test_table_later_frames_mode_changes_and_light_enable(void) {
    entity_t scene = rig_fixture("rig.skin2", NULL);
    const entity_t entity = entity_find(scene, name_hash("red")), lamp = entity_find(scene, name_hash("camera"));
    scene_skinned_renderer_t* skin = skin_of(entity);
    TEST_ASSERT_FALSE(skin_set_light_mode(ENTITY_NONE, SKIN_LIGHT_TABLE));
    TEST_ASSERT_FALSE(skin_set_light_mode(lamp, SKIN_LIGHT_TABLE));
    TEST_ASSERT_FALSE(skin_set_light_mode(entity, (skin_light_mode_t)-1));
    TEST_ASSERT_FALSE(skin_set_light_mode(entity, (skin_light_mode_t)(SKIN_LIGHT_TABLE + 1)));
    TEST_ASSERT_TRUE(light_set_intensity(lamp, 1));
    transformf_t light_pose = transform_local(lamp);
    light_pose.rotation = quatf_from_euler((vec3f_t){MATH_PI / 2, 0, 0});
    transform_set_local(lamp, light_pose);
    TEST_ASSERT_TRUE(skin_set_light_mode(entity, SKIN_LIGHT_TABLE));
    scene_animation_step(columns(scene), 0);
    uint8_t built[RIG_VERTICES][R3D_SKIN_LIGHT_CHANNELS];
    memcpy(built, skin->colors, sizeof built);
    TEST_ASSERT_GREATER_THAN_UINT8(0, built[0][0]);
    const float scale = columns(scene)->world_lights.table_scale;
    const void* table = columns(scene)->light_table;
    const int users = columns(scene)->light_table_users;
    const size_t available = memory_free_bytes(MEMORY_INTERNAL);
    TEST_ASSERT_TRUE(skin_set_light_mode(entity, SKIN_LIGHT_TABLE));
    TEST_ASSERT_EQUAL_PTR(table, columns(scene)->light_table);
    TEST_ASSERT_EQUAL_INT(users, columns(scene)->light_table_users);
    TEST_ASSERT_EQUAL_UINT(available, memory_free_bytes(MEMORY_INTERNAL));
    TEST_ASSERT_FALSE(columns(scene)->flags[row_of(entity)] & SCENE_FLAG_SKIN_DIRTY);
    scene_animation_step(columns(scene), RIG_DURATION_MS / 2);
    TEST_ASSERT_EQUAL_MEMORY(built, skin->colors, sizeof built);
    TEST_ASSERT_EQUAL_FLOAT(scale, columns(scene)->world_lights.table_scale);
    transformf_t pose = transform_local(entity);
    transformf_set_position(&pose, (vec3f_t){1, 2, 3});
    transform_set_local(entity, pose);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_EQUAL_MEMORY(built, skin->colors, sizeof built);
    TEST_ASSERT_GREATER_THAN_UINT8(0, skin->colors[0][0]);
    TEST_ASSERT_TRUE(animator_set_paused(entity, ANIMATOR_CURRENT, true));
    transformf_set_scale(&pose, (vec3f_t){1, 1, 2});
    transform_set_local(entity, pose);
    TEST_ASSERT_TRUE(skin_set_light_mode(entity, SKIN_LIGHT_DIRECT));
    scene_animation_step(columns(scene), 0);
    const uint8_t direct = skin->colors[0][0];
    TEST_ASSERT_TRUE(skin_set_light_mode(entity, SKIN_LIGHT_RENORMALISED));
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_TRUE(columns(scene)->animators[row_of(entity)].posed);
    TEST_ASSERT_GREATER_THAN_UINT8(direct, skin->colors[0][0]);
    TEST_ASSERT_TRUE(skin_set_light_mode(entity, SKIN_LIGHT_TABLE));
    scene_animation_step(columns(scene), 0);
    entity_set_enabled(lamp, false);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_EQUAL_UINT8(0, skin->colors[0][0]);
    for (int cell = 0; cell < R3D_SKIN_LIGHT_TABLE_CELLS; cell++) {
        TEST_ASSERT_EQUAL_UINT32(0, columns(scene)->light_table->cells[cell]);
    }
    entity_set_enabled(lamp, true);
    scene_animation_step(columns(scene), 0);
    TEST_ASSERT_EQUAL_MEMORY(built, skin->colors, sizeof built);
    release_fixture();
}

/* The world: entity handles and scene roots. Host only: they hand the
 * engine stale and foreign handles, which a development device build
 * asserts on. */
#ifndef DEVICE_BUILD

static transformf_t
moved_along_x(float x) {
    transformf_t t = transformf_identity();
    transformf_set_position(&t, (vec3f_t){x, 0.0F, 0.0F});
    return t;
}

static void
test_a_released_scenes_entities_are_refused_even_when_their_slots_return(void) {
    fixture();
    const entity_t first = load("test_pair");
    const entity_t red = entity_find(first, name_hash("red"));
    TEST_ASSERT_FALSE(handle_is_none(red));
    scene_release(first);
    const entity_t again = load("test_pair");
    const entity_t red_again = entity_find(again, name_hash("red"));
    TEST_ASSERT_EQUAL_UINT32(handle_slot(red), handle_slot(red_again));
    TEST_ASSERT_FALSE(handle_equal(red, red_again));
    TEST_ASSERT_NULL(entity_name(red));
    TEST_ASSERT_FALSE(entity_active(red));
    const transformf_t before = transform_local(red_again);
    transform_set_local(red, moved_along_x(2.0F));
    const transformf_t after = transform_local(red_again);
    TEST_ASSERT_EQUAL_MEMORY(&before, &after, sizeof before);
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(first));
}

static void
test_a_handle_with_another_owners_tag_is_refused(void) {
    fixture();
    const entity_t root = load("test_pair");
    const entity_t red = entity_find(root, name_hash("red"));
    const handle_t foreign = handle_make(HANDLE_OWNER_ASSET_LOAD, handle_slot(red), handle_generation(red));
    TEST_ASSERT_NULL(entity_name(foreign));
    TEST_ASSERT_FALSE(entity_enabled(foreign));
    TEST_ASSERT_NULL(renderer_mesh(foreign));
    TEST_ASSERT_NOT_NULL(renderer_mesh(red));
}

static void
test_a_root_slot_whose_generation_would_wrap_is_retired(void) {
    fixture();
    /* A request never polled issues its root and opens nothing: the cheapest claim of a slot. */
    entity_t root = scene_load_async("test_unpolled", NULL, HANDLE_NONE);
    const uint32_t slot = handle_slot(root);
    uint32_t generation = handle_generation(root);
    for (uint32_t i = 0; i <= HANDLE_GENERATION_MAX && handle_slot(root) == slot; i++) {
        scene_release(root);
        root = scene_load_async("test_unpolled", NULL, HANDLE_NONE);
        if (handle_slot(root) == slot) {
            TEST_ASSERT_EQUAL_UINT32(generation + 1U, handle_generation(root));
            generation = handle_generation(root);
        }
    }
    TEST_ASSERT_EQUAL_UINT32(HANDLE_GENERATION_MAX, generation);
    TEST_ASSERT_NOT_EQUAL_UINT32(slot, handle_slot(root));
    scene_release(root);
    root = scene_load_async("test_unpolled", NULL, HANDLE_NONE);
    TEST_ASSERT_NOT_EQUAL_UINT32(slot, handle_slot(root));
    scene_release(root);
}

static void
test_a_scenes_top_entities_hang_under_its_root_which_places_and_hides_them(void) {
    fixture();
    const entity_t root = load("test_pair");
    const entity_t red = entity_find(root, name_hash("red"));
    TEST_ASSERT_TRUE(handle_equal(root, entity_parent(red)));
    TEST_ASSERT_TRUE(handle_is_none(entity_parent(root)));
    TEST_ASSERT_TRUE(entity_is_within(red, root));
    TEST_ASSERT_EQUAL_STRING("test_pair", entity_name(root));
    const vec3f_t before = transform_world(red).position;
    transform_set_local(root, moved_along_x(1.0F));
    const vec3f_t after = transform_world(red).position;
    TEST_ASSERT_EQUAL_FLOAT(before.x + 1.0F, after.x);
    TEST_ASSERT_EQUAL_FLOAT(before.y, after.y);
    TEST_ASSERT_EQUAL_FLOAT(after.x, transform_world_matrix(red).m[0][3]);
    entity_set_enabled(root, false);
    TEST_ASSERT_TRUE(entity_enabled(red));
    TEST_ASSERT_FALSE(entity_active(red));
    entity_set_enabled(root, true);
    TEST_ASSERT_TRUE(entity_active(red));
}

static void
test_entity_next_walks_a_subtree_in_load_order(void) {
    fixture();
    const entity_t root = load("test_pair");
    int seen = 0;
    for (entity_t e = entity_next(root, ENTITY_NONE); !handle_is_none(e); e = entity_next(root, e)) {
        TEST_ASSERT_TRUE(entity_is_within(e, root));
        seen++;
    }
    TEST_ASSERT_EQUAL_INT(columns(root)->asset.entity_count, seen);
}

/* A scene and one of its entities often share a name (a capybara scene's capybara). */
static void
test_entity_find_searches_below_within_and_never_finds_a_root(void) {
    fixture();
    const entity_t root = load("test_pair");
    const entity_t red = entity_find(root, name_hash("red"));
    TEST_ASSERT_ENTITY_NONE(entity_find(root, name_hash("test_pair")));
    TEST_ASSERT_ENTITY_NONE(entity_find(ENTITY_NONE, name_hash("test_pair")));
    TEST_ASSERT_ENTITY_NONE(entity_find(red, name_hash("red")));
    TEST_ASSERT_ENTITY_NONE(entity_find(ENTITY_NONE, name_hash("red")));
}

/* The most rows any fixture scene walks. */
enum { WALK_MAX = 16 };

/* The rows of `root`'s scene below `ancestor`, found by walking parents up. */
static bool
row_below(const scene_t* scene, scene_row_t row, scene_row_t ancestor) {
    for (scene_row_t p = scene_row_parent(scene, row); p != SCENE_ROW_NONE; p = scene_row_parent(scene, p)) {
        if (p == ancestor) {
            return true;
        }
    }
    return false;
}

/* What entity_next() yields below `within`, from the start; the count. */
static int
walk(entity_t within, entity_t out[WALK_MAX]) {
    int count = 0;
    for (entity_t e = entity_next(within, ENTITY_NONE); !handle_is_none(e); e = entity_next(within, e)) {
        TEST_ASSERT_TRUE(count < WALK_MAX);
        out[count++] = e;
    }
    return count;
}

/* The handle `slot` would be before it was ever issued: generation 0. */
static entity_t
never_issued(uint32_t slot) {
    return (handle_t){((uint32_t)HANDLE_OWNER_ENTITY << HANDLE_OWNER_SHIFT) | (slot << HANDLE_SLOT_SHIFT)};
}

/* A request never polled: it holds a record and opens nothing. */
static entity_t
request_unpolled(void) {
    return scene_load_async("test_unpolled", NULL, HANDLE_NONE);
}

static void
test_a_stale_root_does_not_release_or_cancel_the_scene_that_took_its_slot(void) {
    fixture();
    const entity_t old_root = load("test_pair");
    scene_release(old_root);
    const entity_t root = load("test_pair");
    TEST_ASSERT_EQUAL_UINT32(handle_slot(old_root), handle_slot(root));
    TEST_ASSERT_FALSE(handle_equal(old_root, root));
    const int rows = columns(root)->asset.entity_count;
    scene_release(old_root);
    scene_cancel(old_root);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    TEST_ASSERT_EQUAL_INT(1, loaded_count());
    entity_t seen[WALK_MAX];
    TEST_ASSERT_EQUAL_INT(rows, walk(root, seen));
    TEST_ASSERT_ENTITY(entity_at(root, 1), entity_find(root, name_hash("red")));
}

static void
test_a_stale_root_reports_neither_state_nor_failure_of_the_scene_that_took_its_slot(void) {
    fixture();
    const entity_t old_root = scene_load_from(NULL, "test_pair");
    scene_failure_t why = {0};
    TEST_ASSERT_TRUE(scene_failure(old_root, &why));
    scene_release(old_root);
    const entity_t root = scene_load_from(NULL, "test_solo"); /* fails too: a failure to be mistaken for */
    TEST_ASSERT_EQUAL_UINT32(handle_slot(old_root), handle_slot(root));
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, scene_state(root));
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(old_root));
    why = (scene_failure_t){.status = SCENE_OK};
    TEST_ASSERT_FALSE(scene_failure(old_root, &why));
    TEST_ASSERT_EQUAL_INT(SCENE_OK, why.status);
    TEST_ASSERT_TRUE(scene_failure(root, &why));
    TEST_ASSERT_EQUAL_STRING("test_solo", why.what);
}

static void
test_a_full_world_of_ready_and_waiting_scenes_refuses_another_request(void) {
    fixture();
    entity_t held[SCENE_ROOTS_MAX];
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        held[i] = i % 2 == 0 ? load("test_solo") : request_unpolled();
    }
    TEST_ASSERT_ENTITY_NONE(request_unpolled());
    TEST_ASSERT_ENTITY_NONE(scene_load_from(&fx.pack, "test_solo"));
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        TEST_ASSERT_EQUAL_INT(i % 2 == 0 ? PENDING_READY : PENDING_WAIT, scene_state(held[i]));
    }
}

_Static_assert(SCENE_ROOTS_MAX >= 4, "the reclaim tests need a spent record below and one above the oldest");

/* The record respent, the oldest spent and an older one: the oldest is neither the lowest nor the highest index. */
enum { RESPENT = 1, OLDEST = 2, OLDER = SCENE_ROOTS_MAX - 2 };

static void
test_a_full_world_reclaims_the_oldest_spent_request_not_the_lowest_record(void) {
    fixture();
    entity_t held[SCENE_ROOTS_MAX];
    held[0] = load("test_solo"); /* READY and the oldest request of all */
    for (int i = 1; i < SCENE_ROOTS_MAX; i++) {
        held[i] = request_unpolled();
    }
    /* Spend the record at RESPENT and reclaim it: it now holds the newest request, at a low index. */
    scene_cancel(held[RESPENT]);
    const entity_t newest = request_unpolled();
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(newest));
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(held[RESPENT]));
    scene_cancel(newest);
    scene_cancel(held[OLDER]);
    scene_cancel(held[OLDEST]);
    const entity_t first = request_unpolled();
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(first));
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(held[OLDEST]));
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(held[OLDER]));
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(newest));
    const entity_t second = request_unpolled();
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(held[OLDER]));
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(newest));
    const entity_t third = request_unpolled();
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(newest));
    /* Nothing spent is left: the ready scene and every waiting request stay. */
    TEST_ASSERT_ENTITY_NONE(request_unpolled());
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(held[0]));
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(first));
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(second));
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(third));
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(held[SCENE_ROOTS_MAX - 1]));
}

static void
test_a_reclaimed_records_old_root_is_stale_and_cannot_touch_the_new_request(void) {
    fixture();
    entity_t held[SCENE_ROOTS_MAX];
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        held[i] = request_unpolled();
    }
    scene_cancel(held[OLDEST]);
    const entity_t reclaimed = request_unpolled();
    TEST_ASSERT_FALSE(handle_equal(reclaimed, held[OLDEST]));
    scene_release(held[OLDEST]);
    scene_cancel(held[OLDEST]);
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(held[OLDEST]));
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(reclaimed));
    TEST_ASSERT_EQUAL_STRING("test_unpolled", entity_name(reclaimed));
    TEST_ASSERT_NULL(entity_name(held[OLDEST]));
}

static void
test_a_free_record_is_taken_before_a_spent_one(void) {
    fixture();
    const entity_t spent = request_unpolled();
    scene_cancel(spent);
    const entity_t next = request_unpolled(); /* the spent record sits at the lower index */
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(next));
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(spent));
    TEST_ASSERT_FALSE(handle_equal(spent, next));
}

static void
test_pending_owner_alive_is_true_only_for_a_live_entity(void) {
    fixture();
    const entity_t root = load("test_pair");
    const entity_t red = entity_find(root, name_hash("red"));
    TEST_ASSERT_TRUE(pending_owner_alive(red));
    TEST_ASSERT_TRUE(pending_owner_alive(root));
    const handle_t foreign = handle_make(HANDLE_OWNER_ASSET_LOAD, handle_slot(red), handle_generation(red));
    TEST_ASSERT_FALSE(pending_owner_alive(foreign));
    scene_release(root);
    TEST_ASSERT_FALSE(pending_owner_alive(red));
    TEST_ASSERT_FALSE(pending_owner_alive(root));
    const entity_t again = load("test_pair");
    TEST_ASSERT_TRUE(pending_owner_alive(entity_find(again, name_hash("red"))));
    TEST_ASSERT_FALSE(pending_owner_alive(red)); /* its slot is back in use */
}

static void
test_entity_next_yields_every_row_once_in_load_order(void) {
    fixture();
    const entity_t root = load("test_tree");
    const int rows = columns(root)->asset.entity_count;
    entity_t seen[WALK_MAX];
    TEST_ASSERT_EQUAL_INT(rows, walk(root, seen));
    for (int i = 0; i < rows; i++) {
        TEST_ASSERT_ENTITY(entity_at(root, i), seen[i]);
    }
    TEST_ASSERT_ENTITY_NONE(entity_next(root, seen[rows - 1]));
}

static void
test_entity_next_within_an_inner_entity_yields_only_its_descendants(void) {
    fixture();
    const entity_t root = load("test_tree");
    const scene_t* scene = columns(root);
    bool some_inner_has_descendants = false;
    for (int top = 0; top < scene->asset.entity_count; top++) {
        entity_t expected[WALK_MAX];
        int want = 0;
        for (int r = 0; r < scene->asset.entity_count; r++) {
            if (row_below(scene, (scene_row_t)r, (scene_row_t)top)) {
                expected[want++] = entity_at(root, r);
            }
        }
        entity_t seen[WALK_MAX];
        TEST_ASSERT_EQUAL_INT_MESSAGE(want, walk(entity_at(root, top), seen), entity_name(entity_at(root, top)));
        for (int i = 0; i < want; i++) {
            TEST_ASSERT_ENTITY(expected[i], seen[i]);
        }
        some_inner_has_descendants = some_inner_has_descendants || (want > 0 && want < scene->asset.entity_count - 1);
    }
    TEST_ASSERT_TRUE(some_inner_has_descendants);
    entity_t seen[WALK_MAX];
    const entity_t arm = entity_find(root, name_hash("arm"));
    TEST_ASSERT_EQUAL_INT(1, walk(arm, seen));
    TEST_ASSERT_ENTITY(entity_find(root, name_hash("hand")), seen[0]);
}

static void
test_entity_next_refuses_an_after_that_is_the_root_stale_or_another_scenes(void) {
    fixture();
    const entity_t root = load("test_tree");
    const entity_t other_scene = load("test_pair");
    const entity_t gone_root = load("test_solo");
    const entity_t gone = entity_find(gone_root, name_hash("blue"));
    scene_release(gone_root);
    const entity_t arm = entity_find(root, name_hash("arm"));
    TEST_ASSERT_ENTITY(entity_at(root, 1), entity_next(root, entity_at(root, 0))); /* a real `after` works */
    TEST_ASSERT_ENTITY_NONE(entity_next(root, root));
    TEST_ASSERT_ENTITY_NONE(entity_next(arm, root));
    TEST_ASSERT_ENTITY_NONE(entity_next(root, gone));
    TEST_ASSERT_ENTITY_NONE(entity_next(root, entity_find(other_scene, name_hash("red"))));
}

static void
test_entity_next_and_find_within_a_stale_or_failed_root_yield_nothing(void) {
    fixture();
    const entity_t gone = load("test_tree");
    scene_release(gone);
    TEST_ASSERT_ENTITY_NONE(entity_next(gone, ENTITY_NONE));
    TEST_ASSERT_ENTITY_NONE(entity_find(gone, name_hash("hand")));
    const entity_t failed = scene_load_from(NULL, "test_tree");
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, scene_state(failed));
    TEST_ASSERT_ENTITY_NONE(entity_next(failed, ENTITY_NONE));
    TEST_ASSERT_ENTITY_NONE(entity_find(failed, name_hash("hand")));
}

static void
test_entity_find_below_an_inner_entity_finds_only_its_descendants(void) {
    fixture();
    const entity_t root = load("test_tree");
    const entity_t top = entity_find(root, name_hash("root"));
    const entity_t arm = entity_find(root, name_hash("arm"));
    const entity_t hand = entity_find(root, name_hash("hand"));
    const entity_t other = entity_find(root, name_hash("other"));
    const entity_t cup = entity_find(root, name_hash("cup"));
    TEST_ASSERT_ENTITY(hand, entity_find(arm, name_hash("hand")));
    TEST_ASSERT_ENTITY(hand, entity_find(top, name_hash("hand"))); /* a grandchild */
    TEST_ASSERT_ENTITY(cup, entity_find(other, name_hash("cup")));
    TEST_ASSERT_ENTITY_NONE(entity_find(arm, name_hash("cup")));   /* in the scene, outside the subtree */
    TEST_ASSERT_ENTITY_NONE(entity_find(top, name_hash("other"))); /* a sibling subtree */
    TEST_ASSERT_ENTITY_NONE(entity_find(hand, name_hash("hand"))); /* never itself */
    TEST_ASSERT_ENTITY_NONE(entity_find(arm, name_hash("arm")));
    TEST_ASSERT_ENTITY_NONE(entity_find(other, name_hash("hand")));
}

static void
test_entity_find_within_stays_in_its_scene_and_needs_a_real_within(void) {
    fixture();
    const entity_t first = load("test_pair");
    const entity_t second = load("test_family"); /* names its own camera and red too */
    const entity_t red = entity_find(first, name_hash("red"));
    TEST_ASSERT_ENTITY(entity_at(first, 1), red);
    TEST_ASSERT_FALSE(handle_equal(red, entity_find(second, name_hash("red"))));
    TEST_ASSERT_TRUE(entity_is_within(entity_find(second, name_hash("red")), second));
    TEST_ASSERT_FALSE(entity_is_within(entity_find(second, name_hash("red")), first));
    TEST_ASSERT_ENTITY_NONE(entity_find(ENTITY_NONE, name_hash("red")));
}

static const float ROOT_TURN = 0.7F;
static const float ROOT_SCALE = 1.5F;

/* A root's placement that moves, turns and scales evenly. */
static __attribute__((noinline)) transformf_t
placed_root(void) {
    transformf_t t = transformf_identity();
    transformf_set_position(&t, (vec3f_t){3.0F, -2.0F, 1.0F});
    transformf_set_rotation(&t, quatf_from_axis_angle(vec3f_unit_y(), ROOT_TURN));
    transformf_set_scale(&t, (vec3f_t){ROOT_SCALE, ROOT_SCALE, ROOT_SCALE});
    return t;
}

static __attribute__((noinline)) mat4f_t
local_matrix(entity_t entity) {
    const transformf_t local = transform_local(entity);
    return transformf_compute_matrix(&local);
}

/* `entity`'s world, as a placement and as a matrix, is `want`. */
static __attribute__((noinline)) void
assert_world_is(mat4f_t want, entity_t entity) {
    const transformf_t world = transform_world(entity);
    assert_same_placement(want, transformf_compute_matrix(&world), 1e-4F);
    assert_same_placement(want, transform_world_matrix(entity), 1e-4F);
}

/* The last of `chain`, top entity first, has the scene root's placement times each local down to it. */
static __attribute__((noinline)) void
assert_world_down(entity_t root, const entity_t* chain, int length) {
    const transformf_t placed = transform_local(root);
    mat4f_t want = transformf_compute_matrix(&placed);
    for (int i = 0; i < length; i++) {
        want = mat4f_mul_affine(want, local_matrix(chain[i]));
    }
    assert_world_is(want, chain[length - 1]);
}

static void
test_a_roots_turn_and_scale_reach_a_top_entity_and_a_grandchild(void) {
    fixture();
    const entity_t root = load("test_tree");
    transform_set_local(root, placed_root());
    const entity_t top = entity_find(root, name_hash("root"));
    const entity_t other = entity_find(root, name_hash("other"));
    const entity_t down_to_hand[] = {top, entity_find(root, name_hash("arm")), entity_find(root, name_hash("hand"))};
    const entity_t down_to_cup[] = {other, entity_find(root, name_hash("cup"))};
    assert_world_down(root, &top, 1);
    assert_world_down(root, &other, 1);
    assert_world_down(root, down_to_cup, 2);
    assert_world_down(root, down_to_hand, 3);
    TEST_ASSERT_FLOAT_WITHIN(1e-4F, ROOT_SCALE * transform_local(other).scale.x, transform_world(other).scale.x);
}

static void
test_a_world_set_on_a_top_entity_under_a_placed_root_reads_back(void) {
    fixture();
    const entity_t root = load("test_pair");
    transform_set_local(root, placed_root());
    const entity_t red = entity_find(root, name_hash("red"));
    transformf_t want = transformf_identity();
    transformf_set_position(&want, (vec3f_t){4.0F, 5.0F, 6.0F});
    transformf_set_rotation(&want, quatf_from_axis_angle(vec3f_unit_x(), ROOT_TURN));
    transformf_set_scale(&want, (vec3f_t){1.0F, 2.0F, 3.0F});
    transform_set_world(red, want);
    assert_world_is(transformf_compute_matrix(&want), red);
    TEST_ASSERT_FLOAT_WITHIN(1e-4F, 1.0F / ROOT_SCALE, transform_local(red).scale.x); /* local to the root */
}

static void
test_re_enabling_a_root_keeps_a_child_disabled_itself_hidden(void) {
    fixture();
    const entity_t root = load("test_tree");
    const entity_t other = entity_find(root, name_hash("other"));
    const entity_t cup = entity_find(root, name_hash("cup"));
    const entity_t arm = entity_find(root, name_hash("arm"));
    const entity_t hand = entity_find(root, name_hash("hand"));
    entity_set_enabled(other, false);
    entity_set_enabled(arm, false);
    entity_set_enabled(root, false);
    entity_set_enabled(root, true);
    TEST_ASSERT_FALSE(entity_enabled(other));
    TEST_ASSERT_FALSE(entity_active(other));
    TEST_ASSERT_FALSE(entity_active(cup)); /* enabled itself, under a disabled top entity */
    TEST_ASSERT_FALSE(entity_active(arm));
    TEST_ASSERT_FALSE(entity_active(hand));
    TEST_ASSERT_TRUE(entity_active(entity_find(root, name_hash("root"))));
    entity_set_enabled(other, true);
    TEST_ASSERT_TRUE(entity_active(cup));
}

/* `entity`'s world and local are `world` and `local`, to the bit. */
static __attribute__((noinline)) void
assert_placed_as(entity_t entity, const transformf_t* world, const transformf_t* local) {
    const transformf_t world_now = transform_world(entity);
    const transformf_t local_now = transform_local(entity);
    TEST_ASSERT_EQUAL_MEMORY(world, &world_now, sizeof world_now);
    TEST_ASSERT_EQUAL_MEMORY(local, &local_now, sizeof local_now);
}

static void
test_moving_one_scenes_root_leaves_another_scenes_entities_where_they_were(void) {
    fixture();
    const entity_t first = load("test_pair");
    const entity_t second = load("test_family");
    const entity_t green = entity_find(second, name_hash("green"));
    const transformf_t world = transform_world(green);
    const transformf_t local = transform_local(green);
    transform_set_local(first, placed_root());
    assert_placed_as(green, &world, &local);
    const transformf_t second_root = transform_local(second);
    assert_placed_as(second, &second_root, &second_root);
    TEST_ASSERT_TRUE(transform_world(entity_find(first, name_hash("green"))).position.x != world.position.x);
}

static void
test_mutators_refuse_foreign_stale_and_never_issued_handles(void) {
    fixture();
    const entity_t old_root = load("test_pair");
    const entity_t old_red = entity_find(old_root, name_hash("red"));
    scene_release(old_root);
    const entity_t root = load("test_pair");
    const entity_t red = entity_find(root, name_hash("red"));
    TEST_ASSERT_EQUAL_UINT32(handle_slot(old_red), handle_slot(red));
    const entity_t refused[] = {
        old_root,
        old_red,
        handle_make(HANDLE_OWNER_ASSET_LOAD, handle_slot(root), handle_generation(root)),
        handle_make(HANDLE_OWNER_ASSET_LOAD, handle_slot(red), handle_generation(red)),
        never_issued(handle_slot(root)),
        never_issued(handle_slot(red)),
        never_issued(HANDLE_SLOT_MAX),
    };
    const transformf_t red_before = transform_local(red);
    const transformf_t root_before = transform_local(root);
    for (size_t i = 0; i < sizeof refused / sizeof refused[0]; i++) {
        transform_set_local(refused[i], moved_along_x(7.0F));
        entity_set_enabled(refused[i], false);
        scene_cancel(refused[i]);
        scene_release(refused[i]);
        const transformf_t red_after = transform_local(red);
        const transformf_t root_after = transform_local(root);
        TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&red_before, &red_after, sizeof red_before, "red moved");
        TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&root_before, &root_after, sizeof root_before, "root moved");
        TEST_ASSERT_TRUE_MESSAGE(entity_enabled(red) && entity_enabled(root), "an entity was disabled");
        TEST_ASSERT_EQUAL_INT_MESSAGE(PENDING_READY, scene_state(root), "the scene changed state");
        TEST_ASSERT_EQUAL_INT_MESSAGE(1, loaded_count(), "the scene was released");
    }
    TEST_ASSERT_ENTITY(red, entity_find(root, name_hash("red")));
}

static void
test_an_entity_that_is_not_a_root_is_no_scene_to_release_or_cancel(void) {
    fixture();
    const entity_t root = load("test_pair");
    const entity_t red = entity_find(root, name_hash("red"));
    scene_release(red);
    scene_cancel(red);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(red));
    TEST_ASSERT_ENTITY(red, entity_find(root, name_hash("red")));
}

static void
test_a_failed_scene_holds_nothing_to_find_and_reports_no_failure_unless_failed(void) {
    fixture();
    const entity_t failed = scene_load_from(NULL, "test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, scene_state(failed));
    TEST_ASSERT_ENTITY_NONE(entity_find(failed, name_hash("red")));
    TEST_ASSERT_NULL(columns_or_null(failed));
    scene_failure_t why;
    TEST_ASSERT_TRUE(scene_failure(failed, &why));
    const entity_t ready = load("test_pair");
    TEST_ASSERT_FALSE(scene_failure(ready, &why));
    TEST_ASSERT_ENTITY(entity_at(ready, 1), entity_find(ready, name_hash("red")));
}

/* Poll passes that validate any test pack, with one to open the scene. */
#define POLL_PASSES_MAX ((int)(PACK_MAX / ASSET_STORE_STEP_BYTES) + 2)

/* What a load's completion saw. */
typedef struct {
    int calls;
    handle_t request, owner;
    pending_t state;
    entity_t nested;
    handle_t settled[SCENE_ROOTS_MAX]; /* every request a completion ran for, in order */
} completion_t;

static completion_t completion;

static void
on_loaded(handle_t request, pending_t state, handle_t owner) {
    if (completion.calls < SCENE_ROOTS_MAX) {
        completion.settled[completion.calls] = request;
    }
    completion.calls++;
    completion.request = request;
    completion.state = state;
    completion.owner = owner;
}

/* One pass of the frame loop's poll phase: the asset store, then scenes. */
static void
poll_once(void) {
    asset_store_step(0);
    scene_step(0);
}

/* Passes until `root` leaves WAIT, at most a pack's validation in steps. */
static void
poll_until_settled(entity_t root) {
    for (int i = 0; i < POLL_PASSES_MAX && scene_state(root) == PENDING_WAIT; i++) {
        poll_once();
    }
}

static void
async_fixture(void) {
    fixture();
    completion = (completion_t){0};
    test_asset_dir_use(".");
    write_pack("test_pair", false);
}

static void
test_an_async_scene_opens_on_the_poll_and_completes_once(void) {
    async_fixture();
    const entity_t root = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(root));
    TEST_ASSERT_EQUAL_INT(0, completion.calls);
    TEST_ASSERT_TRUE(handle_is_none(entity_find(root, name_hash("red"))));
    transform_set_local(root, moved_along_x(1.0F));
    poll_until_settled(root);
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_TRUE(handle_equal(root, completion.request));
    TEST_ASSERT_EQUAL_INT(PENDING_READY, completion.state);
    const entity_t red = entity_find(root, name_hash("red"));
    TEST_ASSERT_FALSE(handle_is_none(red));
    TEST_ASSERT_EQUAL_FLOAT(transform_local(red).position.x + 1.0F, transform_world(red).position.x);
    poll_once();
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
}

static void
test_cancelling_before_ready_frees_the_request_without_a_callback(void) {
    async_fixture();
    const entity_t root = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
    scene_cancel(root);
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(root));
    for (int i = 0; i < POLL_PASSES_MAX; i++) {
        poll_once();
    }
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(root));
    TEST_ASSERT_EQUAL_INT(0, completion.calls);
    scene_release(root);
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(root));
}

/* App exit runs the asset store's phase before the scene system's: a scene's
 * pack must stay held until the scene itself is released. */
static void
test_app_exit_keeps_a_scenes_pack_until_the_scene_is_released(void) {
    async_fixture();
    const entity_t root = scene_load_async("test_pair", NULL, HANDLE_NONE);
    poll_until_settled(root);
    remove_pack("test_pair");
    scene_row_t row;
    const handle_t load = scene_entity_lookup(root, &row)->load;
    asset_store_app_exit();
    TEST_ASSERT_EQUAL_INT(PENDING_READY, asset_store_state(load));
    scene_unload_all();
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, asset_store_state(load));
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(root));
}

static void
test_cancelling_a_ready_scene_keeps_it(void) {
    async_fixture();
    const entity_t root = scene_load_async("test_pair", NULL, HANDLE_NONE);
    poll_until_settled(root);
    remove_pack("test_pair");
    scene_cancel(root);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    TEST_ASSERT_FALSE(handle_is_none(entity_find(root, name_hash("red"))));
}

static void
test_a_dead_token_cancels_its_load_silently(void) {
    async_fixture();
    const handle_t token = pending_token_new();
    const entity_t root = scene_load_async("test_pair", on_loaded, token);
    pending_token_cancel(token);
    poll_until_settled(root);
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(root));
    TEST_ASSERT_EQUAL_INT(0, completion.calls);
}

static void
test_a_load_owned_by_an_entity_ends_with_its_scene(void) {
    async_fixture();
    const entity_t owner = load("test_pair");
    const entity_t root = scene_load_async("test_pair", on_loaded, owner);
    scene_release(owner);
    poll_until_settled(root);
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(root));
    TEST_ASSERT_EQUAL_INT(0, completion.calls);
}

static void
on_loaded_request_another(handle_t request, pending_t state, handle_t owner) {
    on_loaded(request, state, owner);
    completion.nested = scene_load_async("test_pair", NULL, HANDLE_NONE);
}

static void
test_a_load_requested_inside_a_callback_waits_for_the_next_pass(void) {
    async_fixture();
    const entity_t root = scene_load_async("test_pair", on_loaded_request_another, HANDLE_NONE);
    poll_until_settled(root);
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(completion.nested));
    poll_until_settled(completion.nested);
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(completion.nested));
}

static void
test_an_async_load_of_a_missing_pack_fails_with_its_reason(void) {
    async_fixture();
    remove_pack("test_pair");
    const entity_t root = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
    poll_until_settled(root);
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, scene_state(root));
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, completion.state);
    scene_failure_t why;
    TEST_ASSERT_TRUE(scene_failure(root, &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_NO_PACK, why.asset);
    TEST_ASSERT_EQUAL_STRING("test_pair", why.what);
}

static void
test_doc_scene_async_example_activates_once_ready(void) {
    async_fixture();
    load_scene_example_t visit;
    load_scene_enter(&visit, "test_pair");
    load_scene_frame(&visit);
    TEST_ASSERT_FALSE(scene_has_active_camera());
    poll_until_settled(visit.hall);
    remove_pack("test_pair");
    load_scene_frame(&visit);
    TEST_ASSERT_TRUE(scene_has_active_camera());
    const entity_t hall_root = visit.hall;
    load_scene_exit(&visit);
    TEST_ASSERT_FALSE(scene_has_active_camera());
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(hall_root));
}

/* The index of `root`'s record among the world's. */
static int
record_index(entity_t root) {
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        if (handle_equal(scene_roots[i].root, root)) {
            return i;
        }
    }
    TEST_FAIL_MESSAGE("no record holds the root");
    return -1;
}

/* Leaves the READY scene `root` as a request that settled leaves it just before its callback runs: nothing in the
 * public calls holds a READY request over a pass, since one pass opens the scene and calls back. */
static void
arm_callback(entity_t root, handle_t owner) {
    scene_root_t* record = &scene_roots[record_index(root)];
    record->async = true;
    record->done = on_loaded;
    record->owner = owner;
}

static void
test_a_live_entity_owner_does_not_cancel_its_load(void) {
    async_fixture();
    const entity_t owner = entity_find(load("test_pair"), name_hash("red"));
    const entity_t root = scene_load_async("test_pair", on_loaded, owner);
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(root));
    poll_until_settled(root);
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_TRUE(handle_equal(owner, completion.owner));
    TEST_ASSERT_TRUE(handle_equal(root, completion.request));
    poll_once();
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
}

/* A load requested for an owner already dead is CANCELLED at once and never completes. */
static void
assert_dead_owner_cancels_at_once(handle_t owner) {
    const entity_t root = scene_load_async("test_pair", on_loaded, owner);
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(root));
    for (int i = 0; i < POLL_PASSES_MAX; i++) {
        poll_once();
    }
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(root));
    TEST_ASSERT_EQUAL_INT(0, completion.calls);
    TEST_ASSERT_EQUAL_INT(0, loaded_count());
}

static void
test_a_load_whose_token_is_dead_at_the_request_is_cancelled_at_once(void) {
    async_fixture();
    const handle_t token = pending_token_new();
    pending_token_cancel(token);
    assert_dead_owner_cancels_at_once(token);
}

static void
test_a_load_whose_entity_owner_is_dead_at_the_request_is_cancelled_at_once(void) {
    async_fixture();
    const entity_t owner_root = load("test_pair");
    const entity_t owner = entity_find(owner_root, name_hash("red"));
    scene_release(owner_root);
    assert_dead_owner_cancels_at_once(owner);
}

/* The control for the owner tests below: `root`'s callback runs while `owner` lives. */
static void
assert_called_back_while_alive(entity_t root, handle_t owner) {
    arm_callback(root, owner);
    scene_step(0);
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_TRUE(handle_equal(owner, completion.owner));
}

/* After `owner` died, `root` stays READY with `name` as its second entity and no callback runs. */
static void
assert_kept_without_callback(entity_t root, const char* name) {
    scene_step(0);
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    TEST_ASSERT_ENTITY(entity_at(root, 1), entity_find(root, name_hash(name)));
}

static void
test_a_token_that_dies_after_the_scene_opened_keeps_it_and_runs_no_callback(void) {
    fixture();
    completion = (completion_t){0};
    const handle_t token = pending_token_new();
    assert_called_back_while_alive(load("test_pair"), token);
    const entity_t dying = load("test_solo");
    arm_callback(dying, token);
    pending_token_cancel(token);
    assert_kept_without_callback(dying, "blue");
}

static void
test_an_entity_owner_released_after_the_scene_opened_keeps_it_and_runs_no_callback(void) {
    fixture();
    completion = (completion_t){0};
    const entity_t owner_root = load("test_pair");
    const entity_t owner = entity_find(owner_root, name_hash("red"));
    assert_called_back_while_alive(load("test_solo"), owner);
    const entity_t dying = load("test_family");
    arm_callback(dying, owner);
    scene_release(owner_root);
    assert_kept_without_callback(dying, "red");
}

static void
test_cancelling_a_ready_scene_with_its_callback_pending_suppresses_the_callback(void) {
    fixture();
    completion = (completion_t){0};
    const entity_t called = load("test_pair");
    arm_callback(called, HANDLE_NONE);
    scene_step(0);
    TEST_ASSERT_EQUAL_INT(1, completion.calls); /* the control: left alone, it is called */
    const entity_t cancelled = load("test_solo");
    arm_callback(cancelled, HANDLE_NONE);
    scene_cancel(cancelled);
    scene_step(0);
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_TRUE(handle_equal(called, completion.request));
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(cancelled));
    TEST_ASSERT_ENTITY(entity_at(cancelled, 1), entity_find(cancelled, name_hash("blue")));
}

static void
test_cancelling_a_failed_request_keeps_its_failure_readable(void) {
    async_fixture();
    remove_pack("test_pair");
    const entity_t root = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
    poll_until_settled(root);
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, scene_state(root));
    scene_cancel(root);
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, scene_state(root));
    scene_failure_t why;
    TEST_ASSERT_TRUE(scene_failure(root, &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_NO_PACK, why.asset);
    TEST_ASSERT_EQUAL_STRING("test_pair", why.what);
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
}

static void
test_cancelling_twice_or_a_released_request_is_harmless(void) {
    fixture();
    const entity_t kept = load("test_pair");
    const entity_t waiting = request_unpolled();
    scene_cancel(waiting);
    scene_cancel(waiting);
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(waiting));
    scene_cancel(kept);
    scene_cancel(kept);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(kept));
    TEST_ASSERT_ENTITY(entity_at(kept, 1), entity_find(kept, name_hash("red")));
    scene_release(waiting);
    scene_cancel(waiting);
    scene_release(waiting);
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(waiting));
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(kept));
    TEST_ASSERT_EQUAL_INT(1, loaded_count());
}

static void
test_releasing_a_waiting_request_leaves_later_polls_nothing_to_do(void) {
    async_fixture();
    const entity_t root = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(root));
    scene_release(root);
    for (int i = 0; i < POLL_PASSES_MAX; i++) {
        poll_once();
    }
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(root));
    TEST_ASSERT_EQUAL_INT(0, completion.calls);
    TEST_ASSERT_EQUAL_INT(0, loaded_count());
}

static void
test_a_full_world_reclaims_a_failed_request_older_than_the_cancelled_ones(void) {
    async_fixture();
    remove_pack("test_pair");
    const entity_t failed = scene_load_async("test_pair", NULL, HANDLE_NONE);
    poll_until_settled(failed);
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, scene_state(failed));
    entity_t held[SCENE_ROOTS_MAX];
    held[0] = failed;
    for (int i = 1; i < SCENE_ROOTS_MAX; i++) {
        held[i] = request_unpolled();
    }
    scene_cancel(held[SCENE_ROOTS_MAX - 1]);
    scene_cancel(held[OLDEST]);
    const entity_t next = request_unpolled();
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(next));
    TEST_ASSERT_EQUAL_INT(PENDING_NONE, scene_state(failed));
    scene_failure_t why;
    TEST_ASSERT_FALSE(scene_failure(failed, &why));
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(held[SCENE_ROOTS_MAX - 1]));
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(held[OLDEST]));
}

static void
test_a_waiting_or_cancelled_root_has_no_columns_nothing_to_find_and_no_failure(void) {
    fixture();
    const entity_t waiting = request_unpolled();
    const entity_t ready = load("test_pair");
    TEST_ASSERT_TRUE(record_index(waiting) < record_index(ready));
    scene_failure_t why;
    for (int round = 0; round < 2; round++) {
        TEST_ASSERT_NULL(columns_or_null(waiting));
        TEST_ASSERT_ENTITY_NONE(entity_find(waiting, name_hash("red")));
        TEST_ASSERT_ENTITY_NONE(entity_next(waiting, ENTITY_NONE));
        TEST_ASSERT_FALSE(scene_failure(waiting, &why));
        TEST_ASSERT_FALSE(scene_failure(ready, &why));
        TEST_ASSERT_ENTITY(entity_at(ready, 1), entity_find(ready, name_hash("red")));
        scene_cancel(waiting);
    }
    TEST_ASSERT_EQUAL_INT(PENDING_CANCELLED, scene_state(waiting));
}

static void
test_a_failed_async_scene_holds_nothing_and_completes_once(void) {
    async_fixture();
    remove_pack("test_pair");
    const entity_t root = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
    poll_until_settled(root);
    for (int i = 0; i < POLL_PASSES_MAX; i++) {
        poll_once();
    }
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, scene_state(root));
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_EQUAL_INT(PENDING_FAILED, completion.state);
    TEST_ASSERT_ENTITY_NONE(entity_find(root, name_hash("red")));
    TEST_ASSERT_NULL(columns_or_null(root));
}

static void
test_two_requests_settling_in_one_pass_both_complete_in_it(void) {
    async_fixture();
    const entity_t first = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
    const entity_t second = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
    for (int i = 0; i < POLL_PASSES_MAX && completion.calls == 0; i++) {
        poll_once();
    }
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(2, completion.calls);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(first));
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(second));
    const bool in_order = handle_equal(first, completion.settled[0]) && handle_equal(second, completion.settled[1]);
    const bool reversed = handle_equal(second, completion.settled[0]) && handle_equal(first, completion.settled[1]);
    TEST_ASSERT_TRUE(in_order || reversed);
}

static void
on_loaded_then_request_logged(handle_t request, pending_t state, handle_t owner) {
    on_loaded(request, state, owner);
    completion.nested = scene_load_async("test_pair", on_loaded, HANDLE_NONE);
}

static void
test_a_request_made_in_a_callback_into_a_lower_record_waits_for_the_next_pass(void) {
    async_fixture();
    for (int i = 0; i < SCENE_ROOTS_MAX - 1; i++) {
        scene_cancel(request_unpolled()); /* spent records below the last one */
    }
    const entity_t first = scene_load_async("test_pair", on_loaded_then_request_logged, HANDLE_NONE);
    for (int i = 0; i < POLL_PASSES_MAX && completion.calls == 0; i++) {
        poll_once();
    }
    TEST_ASSERT_EQUAL_INT(1, completion.calls);
    TEST_ASSERT_TRUE(record_index(completion.nested) < record_index(first));
    TEST_ASSERT_EQUAL_INT(PENDING_WAIT, scene_state(completion.nested));
    poll_until_settled(completion.nested);
    remove_pack("test_pair");
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(completion.nested));
    TEST_ASSERT_EQUAL_INT(2, completion.calls);
    TEST_ASSERT_TRUE(handle_equal(completion.nested, completion.settled[1]));
}
#endif

/* A textured red quad: its LUVS and the one LTEX it names beside it, in a pack
 * of the pair of quads and their scene. The texture is index (x + y) & 15 in
 * grey, so it never draws the quad's flat red. */
enum {
    TEXTURED_TEX_LOG2 = 3,
    TEXTURED_TEX_LEVELS = 3,
    TEXTURED_PALETTE_AT = R3D_TEXTURE_HEADER_SIZE,
    TEXTURED_TEXELS_AT = TEXTURED_PALETTE_AT + (R3D_TEXTURE_COLOURS * R3D_TEXTURE_PALETTE_STRIDE),
    TEXTURED_TEXEL_BYTES = 32 + 8 + 2, /* an 8, a 4 and a 2 texel side at two texels a byte */
    TEXTURED_LTEX_BYTES = TEXTURED_TEXELS_AT + TEXTURED_TEXEL_BYTES,
    TEXTURED_UV_SPAN = (1 << TEXTURED_TEX_LOG2) << R3D_TEXTURE_UV_SHIFT,
    TEXTURED_LUVS_BYTES =
        R3D_TEXTURE_UVS_HEADER_SIZE + QUAD_VERTICES * sizeof(int16_t[2]) + sizeof(int32_t) + R3D_TEXTURE_CHARTS + 1,
    TEXTURED_TRIANGLES_ON_CHART_0 = 1 | (1 << R3D_TEXTURE_UVS_CODE_BITS),
    TEXTURED_PACK_ENTRIES = 5,
    /* The cut variant's MASK1 material: 8 and 4 texel sides, MASK1's smallest. */
    CUT_LEVELS = TEXTURED_TEX_LOG2 - R3D_TEXTURE_MASK1_SIZE_LOG2_MIN + 1,
    CUT_TEXELS_AT = TEXTURED_PALETTE_AT + (R3D_TEXTURE_MASK1_COLOURS * R3D_TEXTURE_PALETTE_STRIDE),
    CUT_LTEX_BYTES =
        CUT_TEXELS_AT
        + (((1 << (2 * TEXTURED_TEX_LOG2)) + (1 << (2 * (TEXTURED_TEX_LOG2 - 1)))) / R3D_TEXTURE_MASK1_PER_BYTE)
};

/* Whether the red quad's material is the INDEX4 pattern, the MASK1 cut, or
 * the pattern as a picture that always draws. */
typedef enum { TEXTURE_PATTERN, TEXTURE_CUT, TEXTURE_PICTURE } texture_kind_t;

static void
make_textured_ltex(uint8_t* b) {
    test_pack_put16(b + R3D_TEXTURE_AT_VERSION, R3D_TEXTURE_VERSION);
    test_pack_put16(b + R3D_TEXTURE_AT_FORMAT, R3D_TEXTURE_INDEX4);
    b[R3D_TEXTURE_AT_SIZE_LOG2] = TEXTURED_TEX_LOG2;
    b[R3D_TEXTURE_AT_LEVELS] = TEXTURED_TEX_LEVELS;
    memset(b + R3D_TEXTURE_AT_TINT, R3D_TEXTURE_ONE, R3D_TEXTURE_TINT_RGB);
    test_pack_put32(b + R3D_TEXTURE_AT_PALETTE_OFF, TEXTURED_PALETTE_AT);
    test_pack_put32(b + R3D_TEXTURE_AT_TEXELS_OFF, TEXTURED_TEXELS_AT);
    for (int i = 0; i < R3D_TEXTURE_COLOURS; i++) {
        memset(b + TEXTURED_PALETTE_AT + (i * R3D_TEXTURE_PALETTE_STRIDE), i * R3D_TEXTURE_COLOURS,
               R3D_TEXTURE_TINT_RGB);
    }
    uint8_t* at = b + TEXTURED_TEXELS_AT;
    for (int level = 0; level < TEXTURED_TEX_LEVELS; level++) {
        const int side = (1 << TEXTURED_TEX_LOG2) >> level;
        for (int o = 0; o < side * side; o++) {
            const int index = level == 0 ? ((o % side) + (o / side)) % R3D_TEXTURE_COLOURS : level;
            at[o / 2] |= (uint8_t)(index << ((o % 2) * 4));
        }
        at += side * side / 2;
    }
}

/* A MASK1 material kept in a 2-texel checker on level 0 and its 1-texel mip,
 * so the quad shows holes at both levels, drawn in grey palette colour 1. */
static void
make_cut_ltex(uint8_t* b) {
    test_pack_put16(b + R3D_TEXTURE_AT_VERSION, R3D_TEXTURE_VERSION);
    test_pack_put16(b + R3D_TEXTURE_AT_FORMAT, R3D_TEXTURE_MASK1);
    b[R3D_TEXTURE_AT_SIZE_LOG2] = TEXTURED_TEX_LOG2;
    b[R3D_TEXTURE_AT_LEVELS] = CUT_LEVELS;
    memset(b + R3D_TEXTURE_AT_TINT, R3D_TEXTURE_ONE, R3D_TEXTURE_TINT_RGB);
    test_pack_put32(b + R3D_TEXTURE_AT_PALETTE_OFF, TEXTURED_PALETTE_AT);
    test_pack_put32(b + R3D_TEXTURE_AT_TEXELS_OFF, CUT_TEXELS_AT);
    memset(b + TEXTURED_PALETTE_AT + R3D_TEXTURE_PALETTE_STRIDE, R3D_TEXTURE_ONE, R3D_TEXTURE_TINT_RGB);
    uint8_t* at = b + CUT_TEXELS_AT;
    for (int level = 0; level < CUT_LEVELS; level++) {
        const int side = (1 << TEXTURED_TEX_LOG2) >> level;
        const int cell = 2 >> level;
        for (int o = 0; o < side * side; o++) {
            const int kept = (((o % side) / cell) + ((o / side) / cell)) % 2 == 0;
            at[o / (int)R3D_TEXTURE_MASK1_PER_BYTE] |= (uint8_t)(kept << (o % (int)R3D_TEXTURE_MASK1_PER_BYTE));
        }
        at += side * side / (int)R3D_TEXTURE_MASK1_PER_BYTE;
    }
}

/* Adds material `name` of `kind` to `pack`. */
static void
add_material(test_pack_t* pack, const char* name, texture_kind_t kind) {
    const uint32_t bytes = kind == TEXTURE_CUT ? CUT_LTEX_BYTES : TEXTURED_LTEX_BYTES;
    uint8_t* entry = test_pack_add(pack, name, R3D_TEXTURE_ASSET, bytes);
    if (kind == TEXTURE_CUT) {
        make_cut_ltex(entry);
    } else {
        make_textured_ltex(entry);
        entry[R3D_TEXTURE_AT_ALWAYS] = kind == TEXTURE_PICTURE;
    }
}

/* Adds red's material of `kind` to `pack`. */
static void
add_red_material(test_pack_t* pack, texture_kind_t kind) {
    add_material(pack, "red" R3D_TEXTURE_MATERIAL_SUFFIX "0", kind);
}

static void
make_textured_luvs(uint8_t* b) {
    const uint32_t uvs_at = R3D_TEXTURE_UVS_HEADER_SIZE;
    const uint32_t shifts_at = uvs_at + (QUAD_VERTICES * sizeof(int16_t[2]));
    const uint32_t clusters_at = shifts_at + sizeof(int32_t);
    const uint32_t codes_at = clusters_at + R3D_TEXTURE_CHARTS;
    const uint32_t words[][2] = {{R3D_TEXTURE_UVS_AT_VERTEX_COUNT, QUAD_VERTICES},
                                 {R3D_TEXTURE_UVS_AT_CLUSTER_COUNT, 1},
                                 {R3D_TEXTURE_UVS_AT_TRIANGLE_COUNT, QUAD_TRIANGLES},
                                 {R3D_TEXTURE_UVS_AT_UV_COUNT, QUAD_VERTICES},
                                 {R3D_TEXTURE_UVS_AT_UVS_OFF, uvs_at},
                                 {R3D_TEXTURE_UVS_AT_SHIFTS_OFF, shifts_at},
                                 {R3D_TEXTURE_UVS_AT_CLUSTERS_OFF, clusters_at},
                                 {R3D_TEXTURE_UVS_AT_TRIANGLES_OFF, codes_at}};
    test_pack_put16(b + R3D_TEXTURE_UVS_AT_VERSION, R3D_TEXTURE_UVS_VERSION);
    test_pack_put16(b + R3D_TEXTURE_UVS_AT_MATERIAL_COUNT, 1);
    for (size_t i = 0; i < sizeof words / sizeof words[0]; i++) {
        test_pack_put32(b + words[i][0], words[i][1]);
    }
    const int16_t corners[QUAD_VERTICES][2] = {
        {0, 0}, {TEXTURED_UV_SPAN, 0}, {TEXTURED_UV_SPAN, TEXTURED_UV_SPAN}, {0, TEXTURED_UV_SPAN}};
    memcpy(b + uvs_at, corners, sizeof corners);
    b[clusters_at + 1] = R3D_TEXTURE_NONE;
    b[codes_at] = TEXTURED_TRIANGLES_ON_CHART_0;
}

/* The pair scene's pack with "red" textured by `kind`, in place of the fixture's. */
static void
make_textured_pack(texture_kind_t kind) {
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, TEXTURED_PACK_ENTRIES);
    make_quad_entry(test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES), UINT8_MAX, 0, 0, 1);
    make_quad_entry(test_pack_add(&pack, "green", R3D_LIT_MESH_ASSET, QUAD_BYTES), 0, UINT8_MAX, 0, 1);
    make_scene_entry(test_pack_add(&pack, "test_pair", SCENE_ASSET, scene_entry_size(&SCENES[0])), &SCENES[0]);
    make_textured_luvs(
        test_pack_add(&pack, "red" R3D_TEXTURE_UVS_NAME_SUFFIX, R3D_TEXTURE_UVS_ASSET, TEXTURED_LUVS_BYTES));
    add_red_material(&pack, kind);
    const uint32_t total = test_pack_finish(&pack);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, total));
}

/* The raster the scene last rendered into, which keeps what a frame leaves unchanged. */
static const uint16_t*
rendered_picture(void) {
    return raster_color(&render_context_main()->raster);
}

/* Two renders: the first after a change draws only what changed. */
static void
render_textured_pair(void) {
    scene_render(0, 0, SIZE, SIZE);
    scene_render(0, 0, SIZE, SIZE);
}

/* Pixels of the last render that differ from the picture `than`. */
static int
pixels_differing_from(const uint16_t* than) {
    int n = 0;
    for (int i = 0; i < SIZE * SIZE; i++) {
        n += rendered_picture()[i] != than[i];
    }
    return n;
}

/* Shows the pair scene with its red quad `red` textured-capable, and keeps
 * the picture of it drawn plain in fx.held. */
static void
show_textured_pair(entity_t* red) {
    fixture();
    make_textured_pack(TEXTURE_PATTERN);
    const entity_t scene = show("test_pair");
    *red = entity_find(scene, name_hash("red"));
    render_textured_pair();
    memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
}

static void
test_textures_draw_the_quad_other_than_plain(void) {
    entity_t red;
    show_textured_pair(&red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
    TEST_ASSERT_TRUE(renderer_set_textured(red, false, NULL));
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
}

/* The red quad's light is pure red, its material's tint grey: where the
 * texture draws, the quad stays red, as its light is, not the tint's grey. */
static void
test_a_textured_quad_keeps_its_lights_hue_over_a_grey_tint(void) {
    entity_t red;
    show_textured_pair(&red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    int lit = 0;
    for (int i = 0; i < SIZE * SIZE; i++) {
        const uint16_t plain = rgb565_swap(fx.held[i]);
        const uint16_t textured = rgb565_swap(rendered_picture()[i]);
        if (rgb565_r5(plain) != 0 && rgb565_g6(plain) == 0 && rgb565_b5(plain) == 0 && rgb565_r5(textured) != 0) {
            TEST_ASSERT_EQUAL_UINT(0, rgb565_g6(textured));
            TEST_ASSERT_EQUAL_UINT(0, rgb565_b5(textured));
            lit++;
        }
    }
    TEST_ASSERT_GREATER_THAN(0, lit);
}

/* Textures on with no tints draw their material. */
static void
check_textures_draw_the_material_without_tints(entity_t red) {
    TEST_ASSERT_NULL(renderer_mesh(red)->tints);
    render_textured_pair();
    TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
}

/* Takes the app heap until no block of `least` bytes is free; the blocks taken, chained through their first word. */
static void*
take_app_heap(size_t least) {
    void* chain = NULL;
    while (memory_largest_block(MEMORY_APP) >= least) {
        const size_t largest = memory_largest_block(MEMORY_APP);
        void** block = memory_alloc(largest - (largest / 16), MEMORY_APP); /* TLSF rounds a request up */
        TEST_ASSERT_NOT_NULL(block);
        *block = chain;
        chain = block;
    }
    return chain;
}

static void
give_app_heap(void* chain) {
    while (chain != NULL) {
        void* next = *(void**)chain;
        memory_free(chain);
        chain = next;
    }
}

/* Refused its tints' block, or with no room left to group for them, a
 * renderer draws its material, holds nothing for them and is not asked again
 * until its textures turn on again. */
static void
test_textures_without_memory_for_tints_draw_the_material(void) {
    enum { AFTER_GROUPING = 1 };

    entity_t red;
    show_textured_pair(&red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    const size_t free_before = memory_free_bytes(MEMORY_APP);
    scene_fail_allocation_after = AFTER_GROUPING;
    render_textured_pair();
    scene_fail_allocation_after = -1;
    check_textures_draw_the_material_without_tints(red);
    TEST_ASSERT_EQUAL_size_t(free_before, memory_free_bytes(MEMORY_APP));
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    void* taken = take_app_heap(R3D_TEXTURE_TINTS * sizeof(int32_t));
    render_textured_pair();
    give_app_heap(taken);
    check_textures_draw_the_material_without_tints(red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    TEST_ASSERT_NOT_NULL(renderer_mesh(red)->tints);
}

/* What a draw left of the red quad's textures. */
enum { ROOM_PLAIN, ROOM_PACK, ROOM_COPIES, ROOM_STATES };

static int
textures_left(entity_t red) {
    const r3d_mesh_textures_t* block = columns(entity_parent(red))->renderers[0].texturing;
    return renderer_mesh(red)->texturing == NULL ? ROOM_PLAIN : block->texels == NULL ? ROOM_PACK : ROOM_COPIES;
}

/* Has the red quad's scene give up all its textures but those that always draw. */
static void
give_all_textures(entity_t red) {
    for (int part = 0; part < SCENE_TEXTURES_PARTS; part++) {
        (void)scene_textures_give(columns(entity_parent(red)), (scene_textures_part_t)part);
    }
}

/* Draws and shows the whole picture afresh, into fx.pixels. */
static void
show_afresh(void) {
    render_context_forget(render_context_main());
    scene_render(0, 0, SIZE, SIZE); /* frame() shows a render that waits, however old */
    frame(0);
}

/* Pixels of the picture shown afresh that differ from `than`. */
static int
shown_differing_from(const uint16_t* than) {
    show_afresh();
    int n = 0;
    for (int i = 0; i < SIZE * SIZE; i++) {
        n += fx.pixels[i] != than[i];
    }
    return n;
}

/* A scene with room to draw plain draws with its textures on whatever the room:
 * first without them, given more with their texels in the pack, then with
 * their copies, and with either the same picture. Textures turned on again
 * where there is room have their copies back. */
static void
test_textures_give_way_to_a_draw_until_it_fits(void) {
    enum { FILLER_BYTES = 16, FILLERS = 512 };

    entity_t red;
    show_textured_pair(&red);
    show_afresh();
    memcpy(fx.held, fx.pixels, sizeof(uint16_t) * SIZE * SIZE);
    const size_t needed = render_context_main()->scratch_bytes;
    int seen[ROOM_STATES] = {0};
    for (int fillers = FILLERS; fillers >= 0 && seen[ROOM_COPIES] == 0; fillers--) {
        TEST_ASSERT_TRUE(renderer_set_textured(red, false, NULL));
        render_context_drop_scratch(render_context_main());
        give_all_textures(red);
        void* taken = leave_one_block(needed + ((size_t)FILLERS * FILLER_BYTES));
        for (int i = 0; i < fillers; i++) { /* a small request is not rounded up, as the room's is */
            void** filler = memory_alloc(FILLER_BYTES, MEMORY_APP);
            TEST_ASSERT_NOT_NULL(filler);
            *filler = taken;
            taken = filler;
        }
        if (memory_largest_block(MEMORY_APP) < needed) {
            give_app_heap(taken);
            continue; /* not even the plain scene fits */
        }
        const bool on = renderer_set_textured(red, true, NULL);
        render_textured_pair();
        const bool drawn = render_context_main()->scratch != NULL;
        give_app_heap(taken);
        TEST_ASSERT_TRUE(on);
        TEST_ASSERT_TRUE_MESSAGE(drawn, "blank with textures on, where the plain scene fits");
        const int left = textures_left(red);
        const int differing = shown_differing_from(fx.held);
        TEST_ASSERT_EQUAL_INT(left, textures_left(red));
        if (left == ROOM_PLAIN) {
            TEST_ASSERT_EQUAL_INT(0, differing);
        } else {
            TEST_ASSERT_GREATER_THAN(0, differing);
        }
        seen[left]++;
    }
    TEST_ASSERT_GREATER_THAN(0, seen[ROOM_PLAIN]);
    TEST_ASSERT_GREATER_THAN(0, seen[ROOM_PACK]);
    TEST_ASSERT_GREATER_THAN(0, seen[ROOM_COPIES]);
}

/* Texels drawn from the pack give the picture their copies gave, and textures
 * turned on again have copies again. */
static void
test_textures_in_the_pack_draw_the_same_picture(void) {
    entity_t red;
    show_textured_pair(&red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    show_afresh();
    memcpy(fx.held, fx.pixels, sizeof(uint16_t) * SIZE * SIZE);
    TEST_ASSERT_EQUAL_INT(ROOM_COPIES, textures_left(red));
    TEST_ASSERT_TRUE(scene_textures_give(columns(entity_parent(red)), SCENE_TEXTURES_TEXELS));
    TEST_ASSERT_EQUAL_INT(ROOM_PACK, textures_left(red));
    TEST_ASSERT_EQUAL_INT(0, shown_differing_from(fx.held));
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    TEST_ASSERT_EQUAL_INT(ROOM_COPIES, textures_left(red));
}

/* Textures turned on again are tinted afresh: their tints pointed into the
 * pack, and now go with their copies. */
static void
test_textures_turned_on_again_have_tints_of_their_copies(void) {
    entity_t red;
    show_textured_pair(&red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    TEST_ASSERT_TRUE(scene_textures_give(columns(entity_parent(red)), SCENE_TEXTURES_TEXELS));
    render_textured_pair();
    TEST_ASSERT_NOT_NULL(renderer_mesh(red)->tints);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    TEST_ASSERT_NULL(renderer_mesh(red)->tints);
    render_textured_pair();
    TEST_ASSERT_NOT_NULL(renderer_mesh(red)->tints);
}

/* A picture always draws, so its textures are never freed: refused frame after
 * frame it makes no tints, and has them once there is room. */
static void
test_a_picture_refused_its_draw_has_its_tints_once_there_is_room(void) {
    entity_t red;
    show_textured_pair(&red);
    scene_unload_all();
    make_textured_pack(TEXTURE_PICTURE);
    red = entity_find(show("test_pair"), name_hash("red"));
    frame(16);
    render_context_drop_scratch(render_context_main());
    void* taken = take_app_heap(HEAP_SCRAP_BYTES);
    for (int i = 0; i < 2; i++) {
        frame(16);
        TEST_ASSERT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
        TEST_ASSERT_NULL(renderer_mesh(red)->tints);
        TEST_ASSERT_TRUE(columns(entity_parent(red))->tints_due);
    }
    TEST_ASSERT_NOT_NULL(renderer_mesh(red)->texturing);
    give_app_heap(taken);
    frame(16);
    TEST_ASSERT_NOT_EQUAL_HEX16(SENTINEL, pixel(0.0F));
    TEST_ASSERT_NOT_NULL(renderer_mesh(red)->tints);
}

/* A loaded scene that is not drawn gives up its textures to the draw too. */
static void
test_a_scene_not_drawn_gives_its_textures_up_too(void) {
    entity_t hidden;
    show_textured_pair(&hidden);
    TEST_ASSERT_TRUE(renderer_set_textured(hidden, true, NULL));
    entity_set_enabled(entity_parent(hidden), false);
    const entity_t red = entity_find(show("test_pair"), name_hash("red"));
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    const size_t needed = render_context_main()->scratch_bytes;
    render_context_drop_scratch(render_context_main());
    (void)scene_textures_give(columns(entity_parent(red)), SCENE_TEXTURES_TINTS);
    (void)scene_textures_give(columns(entity_parent(hidden)), SCENE_TEXTURES_TINTS);

    void* taken = take_app_heap(HEAP_SCRAP_BYTES);
    render_textured_pair();
    TEST_ASSERT_LESS_THAN_size_t(needed, memory_largest_block(MEMORY_APP));
    TEST_ASSERT_EQUAL_INT(ROOM_PLAIN, textures_left(hidden));
    TEST_ASSERT_EQUAL_INT(ROOM_PLAIN, textures_left(red));
    give_app_heap(taken);
}

/* What a scene not drawn holds goes before the drawn one's: with room for the
 * draw once the hidden copies are given, the drawn scene keeps its own. */
static void
test_a_scene_not_drawn_gives_its_copies_up_first(void) {
    enum { FILLER_BYTES = 16, FILLERS = 512 };

    entity_t hidden;
    show_textured_pair(&hidden);
    entity_set_enabled(entity_parent(hidden), false);
    const entity_t red = entity_find(show("test_pair"), name_hash("red"));
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    const size_t needed = render_context_main()->scratch_bytes;
    bool seen = false;
    for (int fillers = FILLERS; fillers >= 0 && !seen; fillers--) {
        TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
        TEST_ASSERT_TRUE(renderer_set_textured(hidden, false, NULL));
        render_context_drop_scratch(render_context_main());
        (void)scene_textures_give(columns(entity_parent(red)), SCENE_TEXTURES_TINTS);
        give_all_textures(hidden);
        void* taken = leave_one_block(needed + ((size_t)FILLERS * FILLER_BYTES));
        for (int i = 0; i < fillers; i++) {
            void** filler = memory_alloc(FILLER_BYTES, MEMORY_APP);
            TEST_ASSERT_NOT_NULL(filler);
            *filler = taken;
            taken = filler;
        }
        if (renderer_set_textured(hidden, true, NULL) && memory_largest_block(MEMORY_APP) < needed) {
            render_textured_pair();
            seen = render_context_main()->scratch != NULL && textures_left(hidden) == ROOM_PACK;
            if (seen) {
                TEST_ASSERT_EQUAL_INT(ROOM_COPIES, textures_left(red));
            }
        }
        give_app_heap(taken);
    }
    TEST_ASSERT_TRUE_MESSAGE(seen, "never drawn in the hidden copies' room");
}

/* The red quad textured with a triangle in red and one towards blue, so with two tints. */
static void
show_two_hues(entity_t* red) {
    static const uint8_t colours[QUAD_VERTICES][3] = {
        {UINT8_MAX, 0, 0}, {UINT8_MAX, 0, 0}, {UINT8_MAX, 0, 0}, {0, 0, UINT8_MAX}};
    show_textured_pair(red);
    r3d_lit_mesh_t two = *renderer_mesh(*red);
    two.colors = colours;
    TEST_ASSERT_TRUE(renderer_set_mesh(*red, &two));
    render_textured_pair();
    memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
    TEST_ASSERT_TRUE(renderer_set_textured(*red, true, NULL));
}

static int
tints_of(entity_t e) {
    const struct r3d_texture_tints* tints = renderer_mesh(e)->tints;
    return tints == NULL ? 0 : tints->first[1];
}

/* Leaves the app heap `bytes` over what a draw with tints keeps free, at most
 * SPARE more; the blocks taken, for give_app_heap(). In pieces: on the board
 * TLSF rounds a request up by as much as 1/32 of it. */
static void*
leave_for_tints(size_t bytes) {
    enum { SPARE = 128 };

    const size_t kept = SCENE_TINTS_RESERVE_BYTES + bytes;
    void* chain = NULL;
    while (memory_free_bytes(MEMORY_APP) > kept + SPARE) {
        const size_t over = memory_free_bytes(MEMORY_APP) - kept;
        void** block = memory_alloc(over - (over / 16) - (SPARE / 2), MEMORY_APP);
        TEST_ASSERT_NOT_NULL(block);
        *block = chain;
        chain = block;
    }
    return chain;
}

/* A mesh with the caller's textures has none of the scene's to group: it is passed over. */
static void
test_tints_pass_over_a_mesh_with_its_own_textures(void) {
    static r3d_mesh_texturing_t own;
    entity_t red;
    show_two_hues(&red);
    own = *renderer_mesh(red)->texturing;
    const entity_t green = entity_find(entity_parent(red), name_hash("green"));
    r3d_lit_mesh_t mesh = *renderer_mesh(green);
    mesh.texturing = &own;
    TEST_ASSERT_TRUE(renderer_set_mesh(green, &mesh));
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(2, tints_of(red));
    TEST_ASSERT_NULL(renderer_mesh(green)->tints);
}

/* More hues than there is room for: as many tints as fit, none at the least,
 * and the textures draw all the same. */
static void
test_tints_merge_to_the_room_left(void) {
    entity_t red;
    show_two_hues(&red);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(2, tints_of(red));
    const r3d_lit_mesh_t* mesh = renderer_mesh(red);
    const size_t one = r3d_texture_tints_bytes(mesh->texturing, mesh, 1);
    const size_t rooms[] = {one + (sizeof(r3d_texture_t) / 2), one / 2};
    for (int i = 0; i < 2; i++) {
        release_fixture();
        show_two_hues(&red);
        void* taken = leave_for_tints(rooms[i]);
        render_textured_pair();
        give_app_heap(taken);
        TEST_ASSERT_EQUAL_INT(1 - i, tints_of(red));
        TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
    }
}

/* A draw that comes to want the tints' memory gets it: they are made anew to the room it leaves. */
static void
test_tints_give_way_to_a_draw_that_wants_more(void) {
    entity_t red;
    show_two_hues(&red);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(2, tints_of(red));
    void* taken = leave_for_tints(0);
    render_context_drop_scratch(render_context_main());
    give_app_heap(taken);
    taken = leave_for_tints(1); /* no room beside the scratch the next draw takes again */
    render_textured_pair();
    give_app_heap(taken);
    TEST_ASSERT_EQUAL_INT(0, tints_of(red));
    TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
}

/* Tints made anew for other colours take the place of the old, which go back to the heap. */
static void
test_a_mesh_swap_gives_its_old_tints_back(void) {
    static const uint8_t swapped[QUAD_VERTICES][3] = {
        {0, 0, UINT8_MAX}, {0, 0, UINT8_MAX}, {0, 0, UINT8_MAX}, {UINT8_MAX, 0, 0}};
    entity_t red;
    show_two_hues(&red);
    render_textured_pair();
    const int tints = tints_of(red);
    const size_t free_before = memory_free_bytes(MEMORY_APP);
    r3d_lit_mesh_t other = *renderer_mesh(red);
    other.colors = swapped;
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &other));
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(tints, tints_of(red));
    TEST_ASSERT_EQUAL_size_t(free_before, memory_free_bytes(MEMORY_APP));
}

/* Has the red quad's tints made anew with no room for any. */
static void
lose_tints(entity_t red) {
    render_context_drop_scratch(render_context_main());
    /* In pieces: a checkpoint's blocks part the heap. */
    void* chain = NULL;
    while (memory_free_bytes(MEMORY_APP) > SCENE_TINTS_RESERVE_BYTES) {
        const size_t largest = memory_largest_block(MEMORY_APP);
        const size_t over = memory_free_bytes(MEMORY_APP) - SCENE_TINTS_RESERVE_BYTES;
        void** block = memory_alloc(sizeof *block + (over < largest / 2 ? over : largest / 2), MEMORY_APP);
        TEST_ASSERT_NOT_NULL(block);
        *block = chain;
        chain = block;
    }
    render_textured_pair();
    give_app_heap(chain);
    TEST_ASSERT_EQUAL_INT(0, tints_of(red));
}

/* A checkpoint restored after the tints it was taken with were freed draws
 * its own picture again, as often as it is restored: as many tints as were
 * held, all of them or merged to the room there was, whatever there is now. */
static void
test_a_checkpoint_draws_the_tints_it_was_taken_with(void) {
    for (int held = 2; held >= 1; held--) {
        entity_t red;
        show_two_hues(&red);
        const size_t one = r3d_texture_tints_bytes(renderer_mesh(red)->texturing, renderer_mesh(red), 1);
        void* taken = held == 2 ? NULL : leave_for_tints(one + (sizeof(r3d_texture_t) / 2));
        render_textured_pair();
        give_app_heap(taken);
        TEST_ASSERT_EQUAL_INT(held, tints_of(red));
        memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
        checkpoint_t saved = {0};
        scene_shell_checkpoint_capture(&saved);
        TEST_ASSERT_FALSE(saved.failed);
        for (int again = 0; again < 2; again++) {
            lose_tints(red);
            TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
            TEST_ASSERT_TRUE(scene_shell_checkpoint_prepare(&saved));
            TEST_ASSERT_TRUE(checkpoint_restore(&saved));
            render_context_forget(render_context_main());
            render_textured_pair();
            TEST_ASSERT_EQUAL_INT(held, tints_of(red));
            TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
        }
        checkpoint_clear(&saved);
        release_fixture();
    }
}

/* Restores `saved` and turns the red quad's textures on again, as an editor redrawing a held frame does. */
static void
redraw_textured_from(checkpoint_t* saved, entity_t red) {
    TEST_ASSERT_TRUE(scene_shell_checkpoint_prepare(saved));
    TEST_ASSERT_TRUE(checkpoint_restore(saved));
    render_context_forget(render_context_main());
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
}

/* A checkpoint taken before its scene's first tints takes up those made
 * since: however often it is restored they are made once. With every
 * allocation refused, a second making would leave the quad without any. */
static void
test_tints_made_since_a_checkpoint_outlast_its_restore(void) {
    entity_t red;
    show_two_hues(&red);
    checkpoint_t saved = {0};
    scene_shell_checkpoint_capture(&saved);
    TEST_ASSERT_FALSE(saved.failed);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(2, tints_of(red));
    memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
    const size_t free_before = memory_free_bytes(MEMORY_APP);
    for (int again = 0; again < 2; again++) {
        scene_fail_allocation_after = 0;
        redraw_textured_from(&saved, red);
        const bool allocated = scene_fail_allocation_after != 0;
        scene_fail_allocation_after = -1;
        TEST_ASSERT_FALSE(allocated);
        TEST_ASSERT_EQUAL_INT(2, tints_of(red));
        TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
    }
    TEST_ASSERT_EQUAL_size_t(free_before, memory_free_bytes(MEMORY_APP));
    checkpoint_clear(&saved);
}

/* Tints a restore keeps still give way to a redraw that wants their memory. */
static void
test_tints_kept_over_a_restore_give_way_to_a_draw(void) {
    entity_t red;
    show_two_hues(&red);
    checkpoint_t saved = {0};
    scene_shell_checkpoint_capture(&saved);
    TEST_ASSERT_FALSE(saved.failed);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(2, tints_of(red));
    TEST_ASSERT_TRUE(scene_shell_checkpoint_prepare(&saved));
    TEST_ASSERT_TRUE(checkpoint_restore(&saved));
    checkpoint_clear(&saved);
    lose_tints(red);
}

/* Tints made since for other colours are not the checkpoint's mesh's: they
 * go back to the heap, and its own are made. */
static void
test_a_restore_drops_tints_made_since_for_other_colours(void) {
    static const uint8_t one_hue[QUAD_VERTICES][3] = {
        {0, 0, UINT8_MAX}, {0, 0, UINT8_MAX}, {0, 0, UINT8_MAX}, {0, 0, UINT8_MAX}};
    entity_t red;
    show_two_hues(&red);
    checkpoint_t saved = {0};
    scene_shell_checkpoint_capture(&saved);
    TEST_ASSERT_FALSE(saved.failed);
    render_textured_pair();
    memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
    const size_t free_before = memory_free_bytes(MEMORY_APP);
    r3d_lit_mesh_t other = *renderer_mesh(red);
    other.colors = one_hue;
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &other));
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(1, tints_of(red));
    redraw_textured_from(&saved, red);
    TEST_ASSERT_EQUAL_INT(2, tints_of(red));
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
    TEST_ASSERT_EQUAL_size_t(free_before, memory_free_bytes(MEMORY_APP));
    checkpoint_clear(&saved);
}

/* Without the memory for the tints it was taken with a checkpoint is
 * refused, and the scene draws on. */
static void
test_a_checkpoint_whose_tints_do_not_fit_is_refused(void) {
    entity_t red;
    show_two_hues(&red);
    render_textured_pair();
    checkpoint_t saved = {0};
    scene_shell_checkpoint_capture(&saved);
    TEST_ASSERT_FALSE(saved.failed);
    lose_tints(red);
    scene_fail_allocation_after = 0;
    const bool prepared = scene_shell_checkpoint_prepare(&saved);
    scene_fail_allocation_after = -1;
    checkpoint_clear(&saved);
    TEST_ASSERT_FALSE(prepared);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(2, tints_of(red));
}

/* A renderer whose pack mesh has an LUVS sibling has textures before any is
 * opened and after; one without, and an entity with no renderer, have none. */
static void
test_has_textures_reads_the_pack_mesh(void) {
    fixture();
    make_textured_pack(TEXTURE_PATTERN);
    const entity_t scene = show("test_pair");
    const entity_t red = entity_find(scene, name_hash("red"));
    const entity_t green = entity_find(scene, name_hash("green"));
    TEST_ASSERT_TRUE(renderer_has_textures(red));
    TEST_ASSERT_FALSE(renderer_has_textures(green));
    TEST_ASSERT_FALSE(renderer_has_textures(ENTITY_NONE));
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    TEST_ASSERT_TRUE(renderer_has_textures(red));
}

/* Shows, in the fixture, a textured red quad carrying a green one, textured by `*child` or with no textures when NULL. */
static void
show_textured_family(const texture_kind_t* child, entity_t* red, entity_t* green) {
    enum { CHILD_ENTRIES = 2 }; /* its LUVS and its material */

    const scene_spec_t* family = spec_named("test_family");
    const int entries = TEXTURED_PACK_ENTRIES + (child != NULL ? CHILD_ENTRIES : 0);
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, entries);
    make_quad_entry(test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES), UINT8_MAX, 0, 0, 1);
    make_quad_entry(test_pack_add(&pack, "green", R3D_LIT_MESH_ASSET, QUAD_BYTES), 0, UINT8_MAX, 0, 1);
    make_scene_entry(test_pack_add(&pack, family->id, SCENE_ASSET, scene_entry_size(family)), family);
    make_textured_luvs(
        test_pack_add(&pack, "red" R3D_TEXTURE_UVS_NAME_SUFFIX, R3D_TEXTURE_UVS_ASSET, TEXTURED_LUVS_BYTES));
    add_red_material(&pack, TEXTURE_PATTERN);
    if (child != NULL) {
        make_textured_luvs(
            test_pack_add(&pack, "green" R3D_TEXTURE_UVS_NAME_SUFFIX, R3D_TEXTURE_UVS_ASSET, TEXTURED_LUVS_BYTES));
        add_material(&pack, "green" R3D_TEXTURE_MATERIAL_SUFFIX "0", *child);
    }
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
    const entity_t scene = show(family->id);
    *red = entity_find(scene, name_hash("red"));
    *green = entity_find(scene, name_hash("green"));
}

/* Asserts whether `red` and `green` draw with textures after `red` takes `on`. */
static void
check_family_textured(entity_t red, bool on, entity_t green, bool green_drawn) {
    TEST_ASSERT_TRUE(renderer_set_textured(red, on, NULL));
    TEST_ASSERT_EQUAL(on, renderer_mesh(red)->texturing != NULL);
    TEST_ASSERT_EQUAL(green_drawn, renderer_mesh(green)->texturing != NULL);
}

static void
test_textures_turn_on_and_off_for_a_renderer_under_the_entity(void) {
    const texture_kind_t kind = TEXTURE_PATTERN;
    entity_t red;
    entity_t green;
    fixture();
    show_textured_family(&kind, &red, &green);
    check_family_textured(red, true, green, true);
    check_family_textured(red, false, green, false);
}

static void
test_a_renderer_without_textures_under_the_entity_is_passed_over(void) {
    entity_t red;
    entity_t green;
    fixture();
    show_textured_family(NULL, &red, &green);
    check_family_textured(red, true, green, false);
    check_family_textured(red, false, green, false);
}

static void
test_a_cut_under_the_entity_stays_on(void) {
    const texture_kind_t kind = TEXTURE_CUT;
    entity_t red;
    entity_t green;
    fixture();
    show_textured_family(&kind, &red, &green);
    check_family_textured(red, true, green, true);
    check_family_textured(red, false, green, true);
}

/* The child's textures are refused memory: the call says so, its parent keeps its own, and asking again with
 * memory gives the child them. */
static void
test_a_renderer_under_the_entity_out_of_memory_is_reported(void) {
    enum { MEMORY_REFUSALS_MAX = 8 };

    const texture_kind_t kind = TEXTURE_PATTERN;
    entity_t red;
    entity_t green;
    fixture();
    scene_failure_t why = {0};
    bool reported = false;
    for (int allocation = 0; !reported; allocation++) {
        TEST_ASSERT_LESS_THAN_INT(MEMORY_REFUSALS_MAX, allocation);
        scene_unload_all();
        show_textured_family(&kind, &red, &green);
        scene_fail_allocation_after = allocation;
        const bool on = renderer_set_textured(red, true, &why);
        scene_fail_allocation_after = -1;
        reported = !on && renderer_mesh(red)->texturing != NULL;
    }
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_MEMORY, why.status);
    TEST_ASSERT_NULL(renderer_mesh(green)->texturing);
    check_family_textured(red, true, green, true);
}

/* Another mesh does not draw or keep the textures opened for the one it
 * replaced: with other counts the LUVS no longer fits and asking again is
 * refused, still drawing plain. */
static void
test_a_mesh_of_other_counts_is_not_drawn_with_the_old_meshs_textures(void) {
    entity_t red;
    show_textured_pair(&red);
    r3d_lit_mesh_t other = *renderer_mesh(red);
    other.triangle_count = QUAD_TRIANGLES - 1;
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &other));
    TEST_ASSERT_NULL(renderer_mesh(red)->texturing);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
    scene_failure_t why = {0};
    TEST_ASSERT_FALSE(renderer_set_textured(red, true, &why));
    TEST_ASSERT_NULL(renderer_mesh(red)->texturing);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
}

static void
test_a_mesh_of_the_same_counts_opens_its_textures_again_after_the_swap(void) {
    entity_t red;
    show_textured_pair(&red);
    r3d_lit_mesh_t other = *renderer_mesh(red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
    uint16_t* textured = malloc(sizeof(uint16_t) * SIZE * SIZE);
    TEST_ASSERT_NOT_NULL(textured);
    memcpy(textured, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &other));
    TEST_ASSERT_NULL(renderer_mesh(red)->texturing);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    const int differing = pixels_differing_from(textured);
    free(textured);
    TEST_ASSERT_EQUAL_INT(0, differing);
}

static void
test_a_mesh_with_face_colours_draws_textured_triangles_plain(void) {
    const uint16_t faces[QUAD_TRIANGLES] = {RGB565BE(0x00FF00), RGB565BE(0x0000FF)};
    entity_t red;
    show_textured_pair(&red);
    r3d_lit_mesh_t flat = *renderer_mesh(red);
    flat.face_colors = faces;
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &flat));
    render_textured_pair();
    TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
    memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
}

/* Shows the pair scene with its red quad cut by a MASK1 material, keeping
 * the picture of the plain pair in fx.held. */
static void
show_cut_pair(entity_t* red) {
    show_textured_pair(red);
    scene_unload_all();
    make_textured_pack(TEXTURE_CUT);
    *red = entity_find(show("test_pair"), name_hash("red"));
    render_textured_pair();
}

/* A cut is coverage: drawn plain it would fill the whole quad. */
static void
test_a_mesh_whose_textures_cut_draws_them_as_it_loads(void) {
    entity_t red;
    show_cut_pair(&red);
    TEST_ASSERT_NOT_NULL(renderer_mesh(red)->texturing);
    TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
}

/* Turned off and on, `red` keeps the picture it draws now. */
static void
check_switch_changes_nothing(entity_t red) {
    memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
    for (int on = 0; on <= 1; on++) {
        TEST_ASSERT_TRUE(renderer_set_textured(red, on != 0, NULL));
        TEST_ASSERT_EQUAL(on == 0, renderer_mesh(red)->tiles_plain);
        render_textured_pair();
        TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
    }
}

static void
test_the_switch_leaves_a_cut_drawn(void) {
    entity_t red;
    show_cut_pair(&red);
    check_switch_changes_nothing(red);
}

/* A picture stands in for geometry the bake removed: plain, its quad would
 * be blank. It draws as the scene loads, and the switch leaves it. */
static void
test_a_picture_that_always_draws_does_as_it_loads_and_with_the_switch_off(void) {
    entity_t red;
    show_textured_pair(&red);
    scene_unload_all();
    make_textured_pack(TEXTURE_PICTURE);
    red = entity_find(show("test_pair"), name_hash("red"));
    render_textured_pair();
    TEST_ASSERT_GREATER_THAN(0, pixels_differing_from(fx.held));
    check_switch_changes_nothing(red);
}

/* Face colours leave no vertex colour to light a cut, and a mesh of other
 * counts does not fit it: either swap is refused, the loaded mesh still drawn
 * cut. A mesh it fits takes it at once. */
static void
test_a_mesh_that_cannot_take_the_cut_is_refused_and_one_that_can_takes_it(void) {
    const uint16_t faces[QUAD_TRIANGLES] = {RGB565BE(0x00FF00), RGB565BE(0x0000FF)};
    entity_t red;
    show_cut_pair(&red);
    memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
    r3d_lit_mesh_t flat = *renderer_mesh(red);
    flat.face_colors = faces;
    TEST_ASSERT_FALSE(renderer_set_mesh(red, &flat));
    r3d_lit_mesh_t fewer = *renderer_mesh(red);
    fewer.triangle_count = QUAD_TRIANGLES - 1;
    TEST_ASSERT_FALSE(renderer_set_mesh(red, &fewer));
    TEST_ASSERT_NULL(renderer_mesh(red)->face_colors);
    TEST_ASSERT_EQUAL_INT(QUAD_TRIANGLES, renderer_mesh(red)->triangle_count);
    TEST_ASSERT_NOT_NULL(renderer_mesh(red)->texturing);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
    const r3d_lit_mesh_t same = *renderer_mesh(red);
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &same));
    TEST_ASSERT_NOT_NULL(renderer_mesh(red)->texturing);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
}

/* A copy of a textured renderer's mesh set back draws plain until textures
 * are asked for again. */
static void
test_a_textured_mesh_set_back_draws_plain_until_asked_again(void) {
    entity_t red;
    show_textured_pair(&red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    const r3d_lit_mesh_t copy = *renderer_mesh(red);
    TEST_ASSERT_NOT_NULL(copy.texturing);
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &copy));
    TEST_ASSERT_NULL(renderer_mesh(red)->texturing);
    render_textured_pair();
    TEST_ASSERT_EQUAL_INT(0, pixels_differing_from(fx.held));
}

/* Textures a run-time mesh brings, the caller's, are the ones it draws with;
 * only a pointer to the renderer's own closes. */
static void
test_a_mesh_drawn_with_its_own_textures_keeps_them(void) {
    static const r3d_mesh_texturing_t callers = {0};
    entity_t red;
    show_textured_pair(&red);
    TEST_ASSERT_TRUE(renderer_set_textured(red, true, NULL));
    r3d_lit_mesh_t own = *renderer_mesh(red);
    own.texturing = &callers;
    TEST_ASSERT_TRUE(renderer_set_mesh(red, &own));
    TEST_ASSERT_EQUAL_PTR(&callers, renderer_mesh(red)->texturing);
}

/* The pair scene with both quads "red", textured by `kind`, in place of the fixture's pack. */
static void
make_twin_pack(texture_kind_t kind) {
    scene_spec_t* twins = malloc(sizeof *twins);
    TEST_ASSERT_NOT_NULL(twins);
    *twins = SCENES[0];
    twins->renderers[1].mesh = "red";
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, TEXTURED_PACK_ENTRIES - 1);
    make_quad_entry(test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES), UINT8_MAX, 0, 0, 1);
    make_scene_entry(test_pack_add(&pack, "test_pair", SCENE_ASSET, scene_entry_size(twins)), twins);
    free(twins);
    make_textured_luvs(
        test_pack_add(&pack, "red" R3D_TEXTURE_UVS_NAME_SUFFIX, R3D_TEXTURE_UVS_ASSET, TEXTURED_LUVS_BYTES));
    add_red_material(&pack, kind);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
}

/* Whether every pixel drawn plain in the pure channel `pure` (0 red, 1
 * green, 2 blue) has no other channel now, and one still has that channel
 * lit: a textured quad in its own light's hue. */
static bool
textured_in_its_lights_hue(const uint16_t* plain, int pure) {
    int lit = 0;
    for (int i = 0; i < SIZE * SIZE; i++) {
        const uint16_t was = rgb565_swap(plain[i]);
        const uint16_t now = rgb565_swap(rendered_picture()[i]);
        const unsigned before[3] = {rgb565_r5(was), rgb565_g6(was), rgb565_b5(was)};
        const unsigned after[3] = {rgb565_r5(now), rgb565_g6(now), rgb565_b5(now)};
        if (before[pure] == 0 || before[(pure + 1) % 3] != 0 || before[(pure + 2) % 3] != 0) {
            continue;
        }
        if (after[(pure + 1) % 3] != 0 || after[(pure + 2) % 3] != 0) {
            return false;
        }
        lit += after[pure] != 0;
    }
    return lit > 0;
}

/* Two renderers of one textured mesh, one red-lit and one given blue
 * light, turned textured blue first or red first: each draws its own hue. */
static void
check_renderers_of_one_textured_mesh_draw_their_own_hue(bool blue_first) {
    fixture();
    make_twin_pack(TEXTURE_PATTERN);
    const entity_t scene = show("test_pair");
    const entity_t red = entity_find(scene, name_hash("red"));
    const entity_t blue = entity_find(scene, name_hash("green"));
    r3d_lit_mesh_t* lit = suite_test_calloc(1, sizeof *lit);
    *lit = *renderer_mesh(blue);
    uint8_t (*colours)[3] = suite_test_calloc((size_t)lit->vertex_count, sizeof *colours);
    for (int v = 0; v < lit->vertex_count; v++) {
        colours[v][2] = UINT8_MAX;
    }
    lit->colors = (const uint8_t (*)[3])colours;
    TEST_ASSERT_TRUE(renderer_set_mesh(blue, lit));
    render_textured_pair();
    memcpy(fx.held, rendered_picture(), sizeof(uint16_t) * SIZE * SIZE);
    TEST_ASSERT_TRUE(renderer_set_textured(blue_first ? blue : red, true, NULL));
    TEST_ASSERT_TRUE(renderer_set_textured(blue_first ? red : blue, true, NULL));
    render_textured_pair();
    TEST_ASSERT_TRUE(textured_in_its_lights_hue(fx.held, 0));
    TEST_ASSERT_TRUE(textured_in_its_lights_hue(fx.held, 2));
}

static void
test_renderers_of_one_textured_mesh_red_first_draw_their_own_hue(void) {
    check_renderers_of_one_textured_mesh_draw_their_own_hue(false);
}

static void
test_renderers_of_one_textured_mesh_blue_first_draw_their_own_hue(void) {
    check_renderers_of_one_textured_mesh_draw_their_own_hue(true);
}

/* Renderers of one cut mesh share its textures, opened once and open for
 * the scene's life: a copy of one's mesh set on the other still draws them
 * after the first swaps its own mesh. */
static void
test_renderers_of_one_cut_mesh_share_its_textures_for_the_scenes_life(void) {
    fixture();
    make_twin_pack(TEXTURE_CUT);
    const entity_t scene = show("test_pair");
    const entity_t first = entity_find(scene, name_hash("red"));
    const entity_t second = entity_find(scene, name_hash("green"));
    const r3d_mesh_texturing_t* shared = renderer_mesh(first)->texturing;
    TEST_ASSERT_NOT_NULL(shared);
    TEST_ASSERT_EQUAL_PTR(shared, renderer_mesh(second)->texturing);
    TEST_ASSERT_TRUE(renderer_set_mesh(second, renderer_mesh(first)));
    r3d_lit_mesh_t* bare = malloc(sizeof *bare);
    TEST_ASSERT_NOT_NULL(bare);
    *bare = *renderer_mesh(first);
    bare->texturing = NULL;
    const bool swapped = renderer_set_mesh(first, bare);
    free(bare);
    TEST_ASSERT_TRUE(swapped);
    TEST_ASSERT_EQUAL_PTR(shared, renderer_mesh(first)->texturing);
    TEST_ASSERT_EQUAL_PTR(shared, renderer_mesh(second)->texturing);
}

/* The batch scene drawn, its red quad plain or cut by `kind`. */
static void
draw_batch(texture_kind_t kind) {
    scene_unload_all();
    const batch_case_t spec = {.id = "valid", .at = SIZE_MAX, .turns = BATCH_COPIES};

    enum { PLAIN_ENTRIES = 3, CUT_ENTRIES = PLAIN_ENTRIES + 2 }; /* + the LUVS and the material */

    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, kind == TEXTURE_CUT ? CUT_ENTRIES : PLAIN_ENTRIES);
    uint8_t* mesh = test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES);
    make_quad_entry(mesh, UINT8_MAX, 0, 0, 1);
    test_pack_put32(mesh + MESH_COLOURS_WORD * sizeof(uint32_t), 0);
    make_batch_entry(&pack, &spec);
    const lcol_case_t colours = {0};
    make_lcol_entry(&pack, &colours, LCOL_ENCODING_RGB888);
    if (kind == TEXTURE_CUT) {
        make_textured_luvs(
            test_pack_add(&pack, "red" R3D_TEXTURE_UVS_NAME_SUFFIX, R3D_TEXTURE_UVS_ASSET, TEXTURED_LUVS_BYTES));
        add_red_material(&pack, kind);
    }
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
    const entity_t root = load("test_batch");
    TEST_ASSERT_EQUAL(kind == TEXTURE_CUT, columns(root)->renderers[0].mesh.texturing != NULL);
    TEST_ASSERT_TRUE(camera_activate(camera_first(root)));
    render_context_set_scale(render_context_main(), 100);
    frame(16);
}

/* Pixels of fx.pixels in columns [from, to) that differ from fx.held. */
static int
columns_differing(int from, int to) {
    int n = 0;
    for (int y = 0; y < SIZE; y++) {
        for (int x = from; x < to; x++) {
            n += fx.pixels[(y * SIZE) + x] != fx.held[(y * SIZE) + x];
        }
    }
    return n;
}

/* A batch's copies share their renderer's mesh, its cut included: each copy
 * shows holes where the plain batch drew its whole quad. */
static void
test_every_copy_of_a_batch_draws_its_renderers_cut(void) {
    fixture();
    draw_batch(TEXTURE_PATTERN);
    memcpy(fx.held, fx.pixels, sizeof(uint16_t) * SIZE * SIZE);
    draw_batch(TEXTURE_CUT);
    const int between = CENTER + (int)(BATCH_REACH * PIXELS_PER_UNIT);
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, columns_differing(0, between), "the first copy is not cut");
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, columns_differing(between, SIZE), "the second copy is not cut");
}

/* A packed flat-shaded mesh whose textures cut fails its scene's load. */
static void
test_a_scene_with_a_flat_shaded_mesh_whose_textures_cut_fails_to_load(void) {
    fixture();
    const lcol_case_t spec = {.second_set = LCOL_TEST_SETS - 1};
    test_pack_t pack = test_pack_begin(fx.bytes, PACK_MAX, TEXTURED_PACK_ENTRIES);
    uint8_t* mesh = test_pack_add(&pack, "red", R3D_LIT_MESH_ASSET, QUAD_BYTES);
    make_quad_entry(mesh, UINT8_MAX, 0, 0, 1);
    test_pack_put32(mesh + MESH_COLOURS_WORD * sizeof(uint32_t), 0);
    make_lcol_scene(&pack, &spec, "flat cut");
    make_lcol_entry(&pack, &spec, LCOL_ENCODING_RGB565);
    make_textured_luvs(
        test_pack_add(&pack, "red" R3D_TEXTURE_UVS_NAME_SUFFIX, R3D_TEXTURE_UVS_ASSET, TEXTURED_LUVS_BYTES));
    add_red_material(&pack, TEXTURE_CUT);
    TEST_ASSERT_EQUAL_INT(ASSET_OK, asset_pack_open(&fx.pack, fx.bytes, test_pack_finish(&pack)));
    scene_failure_t why = {0};
    TEST_ASSERT_TRUE(fails(scene_load_from(&fx.pack, "test_pair"), &why));
    TEST_ASSERT_EQUAL_INT(SCENE_ERR_ASSET, why.status);
    TEST_ASSERT_EQUAL_INT(ASSET_ERR_FORMAT, why.asset);
}

void
run_scene_suite(void) {
    /* The tests count the heap, so they run on it; the board lends the app
     * arena, put back once they are done. */
    scene_unload_all();
    const memory_take_fn lender = scene_set_take(NULL);
    RUN_TEST(test_textures_draw_the_quad_other_than_plain);
    RUN_TEST(test_a_textured_quad_keeps_its_lights_hue_over_a_grey_tint);
    RUN_TEST(test_textures_without_memory_for_tints_draw_the_material);
    RUN_TEST(test_textures_give_way_to_a_draw_until_it_fits);
    RUN_TEST(test_textures_in_the_pack_draw_the_same_picture);
    RUN_TEST(test_textures_turned_on_again_have_tints_of_their_copies);
    RUN_TEST(test_a_picture_refused_its_draw_has_its_tints_once_there_is_room);
    RUN_TEST(test_a_scene_not_drawn_gives_its_textures_up_too);
    RUN_TEST(test_a_scene_not_drawn_gives_its_copies_up_first);
    RUN_TEST(test_tints_pass_over_a_mesh_with_its_own_textures);
    RUN_TEST(test_tints_merge_to_the_room_left);
    RUN_TEST(test_tints_give_way_to_a_draw_that_wants_more);
    RUN_TEST(test_a_mesh_swap_gives_its_old_tints_back);
    RUN_TEST(test_a_checkpoint_draws_the_tints_it_was_taken_with);
    RUN_TEST(test_tints_made_since_a_checkpoint_outlast_its_restore);
    RUN_TEST(test_tints_kept_over_a_restore_give_way_to_a_draw);
    RUN_TEST(test_a_restore_drops_tints_made_since_for_other_colours);
    RUN_TEST(test_a_checkpoint_whose_tints_do_not_fit_is_refused);
    RUN_TEST(test_has_textures_reads_the_pack_mesh);
    RUN_TEST(test_textures_turn_on_and_off_for_a_renderer_under_the_entity);
    RUN_TEST(test_a_renderer_without_textures_under_the_entity_is_passed_over);
    RUN_TEST(test_a_cut_under_the_entity_stays_on);
    RUN_TEST(test_a_renderer_under_the_entity_out_of_memory_is_reported);
    RUN_TEST(test_a_mesh_of_other_counts_is_not_drawn_with_the_old_meshs_textures);
    RUN_TEST(test_a_mesh_of_the_same_counts_opens_its_textures_again_after_the_swap);
    RUN_TEST(test_a_mesh_with_face_colours_draws_textured_triangles_plain);
    RUN_TEST(test_a_mesh_whose_textures_cut_draws_them_as_it_loads);
    RUN_TEST(test_the_switch_leaves_a_cut_drawn);
    RUN_TEST(test_a_picture_that_always_draws_does_as_it_loads_and_with_the_switch_off);
    RUN_TEST(test_a_mesh_that_cannot_take_the_cut_is_refused_and_one_that_can_takes_it);
    RUN_TEST(test_a_textured_mesh_set_back_draws_plain_until_asked_again);
    RUN_TEST(test_a_mesh_drawn_with_its_own_textures_keeps_them);
    RUN_TEST(test_renderers_of_one_cut_mesh_share_its_textures_for_the_scenes_life);
    RUN_TEST(test_renderers_of_one_textured_mesh_red_first_draw_their_own_hue);
    RUN_TEST(test_renderers_of_one_textured_mesh_blue_first_draw_their_own_hue);
    RUN_TEST(test_every_copy_of_a_batch_draws_its_renderers_cut);
    RUN_TEST(test_a_scene_with_a_flat_shaded_mesh_whose_textures_cut_fails_to_load);
    RUN_TEST(test_static_mesh_arrays_are_resident_and_equal_the_pack);
    RUN_TEST(test_static_face_colours_are_resident_and_equal_the_pack);
    RUN_TEST(test_only_static_mesh_arrays_are_made_resident);
    RUN_TEST(test_only_shown_renderers_take_resident_copies);
    RUN_TEST(test_scene_failure_names_a_renderer_still_starved);
    RUN_TEST(test_a_scene_of_farless_batches_carves_no_rung_words);
    RUN_TEST(test_each_batch_with_an_impostor_carves_its_rung_words_after_the_renderers_bits);
    RUN_TEST(test_an_impostor_with_levels_or_a_curve_is_refused);
    RUN_TEST(test_an_impostor_s_colours_must_cover_every_copy);
    RUN_TEST(test_a_batch_takes_its_impostor_s_arrays_and_starves_as_one);
    RUN_TEST(test_an_entity_s_renderer_is_its_batch_s_not_its_impostor_s);
    RUN_TEST(test_a_shared_array_is_copied_once_whichever_renderer_is_shown_first);
    RUN_TEST(test_a_mesh_set_before_the_first_show_takes_no_copies);
    RUN_TEST(test_a_refused_resident_take_hides_only_its_renderer_until_enabled_again);
    RUN_TEST(test_table_later_frames_mode_changes_and_light_enable);
    RUN_TEST(test_skin_modes_share_table_transactionally_and_rebuild_only_for_lights);
    RUN_TEST(test_invalid_normal_transform_skips_lighting_and_recovers);
    RUN_TEST(test_lit_load_unload_releases_internal_storage);
    RUN_TEST(test_first_light_storage_rollback_and_lit_skin_allocation_failure);
    RUN_TEST(test_face_color_skin_refuses_lights_and_lit_attachment);
    RUN_TEST(test_paused_skin_setters_replacement_and_reenable);
    RUN_TEST(test_a_skin_holds_its_buffers_only_while_its_entity_is_active);
    RUN_TEST(test_a_skin_disabled_and_enabled_again_draws_the_same_frame);
    RUN_TEST(test_a_transient_skin_allocation_failure_recovers_during_repack);
    RUN_TEST(test_runtime_scale_and_reflection_match_float_reference);
    RUN_TEST(test_property_transform_relights_paused_skin);
    RUN_TEST(test_disabled_light_skin_and_two_object_rotations);
    RUN_TEST(test_light_transfer_allocation_refuses_without_changes);
    RUN_TEST(test_a_disabled_scene_is_not_resolved_or_posed);
    RUN_TEST(test_idle_lit_skin_skips_and_transform_changes_run);
    RUN_TEST(test_light_attachment_defaults_refusals_and_capacity);
    RUN_TEST(test_scene_light_rotation_shades_only_skin_and_matches_kernel);
    RUN_TEST(test_scene_adopts_its_pack_probe_grid);
    RUN_TEST(test_probes_sample_last_resolved_bounds_without_allocating);
    RUN_TEST(test_probes_sample_the_half_scale_skin_centre);
    RUN_TEST(test_light_modes_with_and_without_probes);
    RUN_TEST(test_old_light_pack_defaults_to_realtime);
    RUN_TEST(test_forgetting_another_scene_keeps_the_contact_draw_hook);
    RUN_TEST(test_contact_light_choice_and_shadow_invalidation);
    RUN_TEST(test_disabled_contact_skips_silhouette_and_warp_work);
    RUN_TEST(test_contact_joints_allocate_only_for_silhouette);
    RUN_TEST(test_silhouette_mask_repose_and_lifetime);
    RUN_TEST(test_silhouette_mask_refreshes_when_paused_mover_rotates);
    RUN_TEST(test_silhouette_allocation_failure_uses_blob);
    RUN_TEST(test_feet_follow_pose_without_height_fade);
    RUN_TEST(test_contact_default_is_unwarped);
    RUN_TEST(test_contact_warp_and_bounds_sweep);
    RUN_TEST(test_contact_receiver_light_and_bounds);
    RUN_TEST(test_contact_receiver_direction_invalidates_mover_shadow);
    RUN_TEST(test_contact_footprint_and_partial_redraw);
    RUN_TEST(test_a_stepping_silhouette_shadow_redraws_inside_its_tiles);
    RUN_TEST(test_authored_skin_modes_animation_and_ambient);
    RUN_TEST(test_authored_light_preserves_static_mesh_colors);
    RUN_TEST(test_authored_tonemap_changes_skin_colors_in_both_attachment_orders);
    RUN_TEST(test_lighting_storage_requires_a_skin_and_light_in_both_orders);
    RUN_TEST(test_authored_skin_load_allocation_failures_release_lighting);
    RUN_TEST(test_translation_only_camera_clip_retains_rotation);
    RUN_TEST(test_a_camera_view_stands_at_its_pose_looking_down_the_rotated_plus_z);
    RUN_TEST(test_view_pose_draws_the_offscreen_herd_at_its_scene_cadence);
    RUN_TEST(test_animation_rate_debt_matches_every_frame_across_loops_and_blends);
    RUN_TEST(test_animation_rate_staggers_eight_copies);
    RUN_TEST(test_animation_rate_speed_and_pause_settle_previous_time);
    RUN_TEST(test_animation_rate_controls_and_zero_dt_preserve_debt);
    RUN_TEST(test_a_moving_copy_relights_on_its_pose_slot);
    RUN_TEST(test_a_light_change_relights_at_once);
    RUN_TEST(test_a_moving_near_copy_relights_every_frame);
    RUN_TEST(test_a_moving_copy_with_no_clip_relights_at_once);
    RUN_TEST(test_a_copy_holds_its_tier_between_its_due_frames);
    RUN_TEST(test_animation_rate_tier_hysteresis);
    RUN_TEST(test_animation_rate_tier_jumps_and_first_read);
    RUN_TEST(test_animation_rate_first_placement_jump_and_debt);
    RUN_TEST(test_animation_rate_property_setters_settle_once_and_show_pays_debt);
    RUN_TEST(test_animation_rate_seek_preserves_other_copies_debt);
    RUN_TEST(test_animation_rate_overrides_and_reset);
    RUN_TEST(test_animation_rate_undrawn_and_fractional_speed);
    RUN_TEST(test_animation_rate_blend_debt_and_phase_rebind);
    RUN_TEST(test_animation_rate_one_one_disables_skips);
    RUN_TEST(test_animation_rate_reads_last_drawn_bounds_and_rejects_offscreen);
    RUN_TEST(test_animation_interval_follows_a_smaller_mid_every_on_a_non_due_step);
    RUN_TEST(test_animation_interval_follows_a_larger_mid_every_on_a_non_due_step);
    RUN_TEST(test_animation_interval_follows_a_smaller_far_every_on_a_non_due_step);
    RUN_TEST(test_animation_interval_follows_a_larger_far_every_on_a_non_due_step);
    RUN_TEST(test_the_draw_measures_a_bound_copy_only_on_its_due_frames);
    RUN_TEST(test_the_draw_never_measures_an_unbound_animated_copy);
    RUN_TEST(test_the_draw_measures_two_copies_each_on_its_own_due_frames);
    RUN_TEST(test_skin_step_skips_unposed_entities_before_posed_clusters);
    RUN_TEST(test_failed_second_camera_releases_the_first_animator);
    RUN_TEST(test_replacing_skin_clips_drives_the_new_clip_after_one_step);
    RUN_TEST(test_disabled_property_animator_does_not_advance_or_write);
    RUN_TEST(test_set_transform_defers_placement_until_the_scene_draws);
    RUN_TEST(test_skeleton_animator_count_tracks_attachment_replacement_and_release);
#ifdef HOST_HEAP_ARENA
    RUN_TEST(test_scene_without_animators_does_not_access_components);
    RUN_TEST(test_static_scene_and_unposed_skin_do_not_dispatch_jobs);
#endif

    RUN_TEST(test_mesh_reader_refuses_overlapping_cluster_vertices);
    RUN_TEST(test_mesh_reader_requires_complete_cluster_coverage);
    RUN_TEST(test_mesh_reader_accepts_only_positive_int_scales);
    RUN_TEST(test_mesh_reader_reads_the_back_colours_of_its_double_sided_clusters);
    RUN_TEST(test_mesh_reader_refuses_back_colours_that_do_not_fit_their_clusters);
    RUN_TEST(test_a_colour_set_holds_its_back_colours_after_its_front_ones);
    RUN_TEST(test_mesh_reader_refuses_levels_out_of_order);
    RUN_TEST(test_mesh_open_resolves_optional_levels);
    RUN_TEST(test_a_checkpoint_holds_each_copys_level);
    RUN_TEST(test_scene_curve_state_load_swap_and_checkpoint);
    RUN_TEST(test_morph_reader_attaches_a_well_formed_entry);
    RUN_TEST(test_morph_reader_refuses_malformed_entries_and_leaves_no_pointers);
    RUN_TEST(test_morph_reader_exposes_each_vertexs_landing_triangle_and_weights);
    RUN_TEST(test_morph_reader_bounds_landing_weights_by_the_whole);
    RUN_TEST(test_morph_reader_refuses_a_landing_on_a_triangle_the_mesh_lacks);
    RUN_TEST(test_morph_reader_refuses_a_landing_for_a_face_coloured_mesh);
    RUN_TEST(test_morph_reader_refuses_a_mesh_without_levels);
    RUN_TEST(test_clip_bind_failure_names_the_first_rejected_clip);
    RUN_TEST(test_skinned_scene_draws_clip_output_and_reskins_from_bind);
    RUN_TEST(test_a_skinned_renderer_s_world_box_follows_its_refit);
    RUN_TEST(test_skin_split_inside_an_entity_matches_full_range);
    RUN_TEST(test_attachment_count_mismatches_preserve_previous_components);
    RUN_TEST(test_scene_open_refuses_shear_and_reflection_naming_the_entity);
    RUN_TEST(test_property_animation_moves_a_drawn_entity);
    RUN_TEST(test_paused_camera_seek_wraps_or_clamps_and_invalidates_the_entity_matrix);
    RUN_TEST(test_inactive_property_target_invalidates_its_entity_matrix);
    RUN_TEST(test_unchanged_poses_skip_skinning_and_refit);
    RUN_TEST(test_previous_slot_pause_and_empty_or_frozen_controls);
    RUN_TEST(test_animator_queries_and_controls_refuse_missing_or_out_of_range);
    RUN_TEST(test_set_transform_reads_back_exactly_and_drives_placement);
#ifndef DEVICE_BUILD
    RUN_TEST(test_shell_expanded_pass_replays_build_mark_without_raw_writes);
    RUN_TEST(test_paused_or_empty_expanded_scene_retains_its_picture);
    RUN_TEST(test_a_paused_expanded_scene_marks_nothing);
    RUN_TEST(test_expanded_scene_in_separate_picture_matches_upscale);
    RUN_TEST(test_an_expanded_frame_marks_only_its_rects);
    RUN_TEST(test_expanded_frame_lifecycle_and_raw_draw_guard);
    RUN_TEST(test_a_framebuffer_painted_over_after_compose_shows_the_scene_next_frame);
    RUN_TEST(test_a_kept_picture_composes_only_what_changed);
    RUN_TEST(test_a_ui_gone_over_a_frame_that_composed_nothing_comes_off);
    RUN_TEST(test_a_dropped_picture_cannot_be_composed_again);
    RUN_TEST(test_a_still_half_picture_composes_no_row);
    RUN_TEST(test_blended_expand_blends_within_seams_and_doubles_across_them);
    RUN_TEST(test_expanded_overlay_resets_and_restores_clip);
    RUN_TEST(test_an_expanded_box_matches_its_columns_of_whole_rows);
    RUN_TEST(test_ui_replay_over_expanded_scene_matches_full_frame);
    RUN_TEST(test_camera_present_composes_half_picture_at_any_height);
    RUN_TEST(test_camera_present_scanline_and_double_compose_both_quarters);
    RUN_TEST(test_camera_present_default_setter_and_dynamic_size);
    RUN_TEST(test_camera_skip_hidden_setter_changes_no_pixel);
    RUN_TEST(test_render_settings_small_fill_changes_scene_pixels);
    RUN_TEST(test_non_half_compose_upscales_to_the_full_destination);
    RUN_TEST(test_failed_half_allocation_keeps_full_upscale_unexpanded);
    RUN_TEST(test_expanded_frame_without_ui_does_not_replay_the_previous_hud);
#endif
    RUN_TEST(test_a_scene_loads_by_name_and_unloading_gives_back_everything_it_took);
    RUN_TEST(test_a_held_scene_is_named_until_it_is_released);
    RUN_TEST(test_a_lent_scene_takes_from_its_lender_and_unloading_returns_it_to_the_lender);
    RUN_TEST(test_a_refused_take_loads_nothing_and_a_refused_scratch_draws_nothing);
    RUN_TEST(test_a_larger_draw_takes_the_room_of_the_scratch_it_outgrew);
    RUN_TEST(test_a_debug_views_pixels_are_taken_when_it_shows);
    RUN_TEST(test_a_camera_clears_to_the_colour_its_scene_gives);
    RUN_TEST(test_a_load_that_fails_says_what_it_was_about);
    RUN_TEST(test_each_failed_root_keeps_its_own_reason);
    RUN_TEST(test_a_malformed_entry_a_missing_clip_or_track_and_a_mesh_id_fail_naming_the_entry);
    RUN_TEST(test_a_scene_gives_each_entity_s_mesh_id_and_each_camera_s_lens);
    RUN_TEST(test_the_reader_refuses_an_entry_that_breaks_any_one_rule);
    RUN_TEST(test_scene_header_counts_are_independent_of_components);
    RUN_TEST(test_an_id_too_long_for_a_pack_name_is_cut_where_the_failure_names_it);
#ifndef DEVICE_BUILD
    RUN_TEST(test_authored_clip_ids_require_nonempty_terminated_text);
    RUN_TEST(test_authored_rows_and_refusals);
    RUN_TEST(test_encoder_authored_components_load_and_reach_runtime);
    RUN_TEST(test_skin_contact_flags_are_checked);
    RUN_TEST(test_authored_contact_shadows_load_at_their_objects_height);
    RUN_TEST(test_authored_animator_clip_array_allocation_failure_releases_memory);
    RUN_TEST(test_encoder_authored_two_skin_allocation_failures_release_lighting);
    RUN_TEST(test_a_scene_the_tools_bake_loads_as_its_file_says);
#endif
#ifndef DEVICE_BUILD
    RUN_TEST(test_doc_scene_load_find_activate);
    RUN_TEST(test_doc_scene_missing_leaves_entities_and_camera_alone);
    RUN_TEST(test_doc_animator_blends_to_selected_clip);
    RUN_TEST(test_doc_present_modes_reach_camera);
    RUN_TEST(test_scene_load_holds_its_pack_until_the_last_scene_from_it_unloads);
    RUN_TEST(test_a_scene_that_fails_to_load_does_not_hold_its_pack);
    RUN_TEST(test_scene_load_reads_a_scene_from_the_pack_its_id_names);
    RUN_TEST(test_scene_load_refuses_a_malformed_id);
#endif
    RUN_TEST(test_a_load_with_no_memory_left_says_so_and_takes_nothing);
    RUN_TEST(test_a_full_manager_refuses_another_scene_until_one_is_unloaded);
    RUN_TEST(test_an_entity_is_found_by_its_name);
    RUN_TEST(test_skinned_mesh_requires_colours);
    RUN_TEST(test_lcol_shared_names);
    RUN_TEST(test_a_name_hashing_to_none_is_refused);
    RUN_TEST(test_finds_compare_name_hashes);
    RUN_TEST(test_lcol_instances_and_refusals);
    RUN_TEST(test_a_batch_draws_its_copies_from_one_renderer);
    RUN_TEST(test_a_batch_copy_in_a_later_set_draws_that_set_s_resident_back_colours);
    RUN_TEST(test_batch_refusals);
    RUN_TEST(test_the_active_camera_draws_its_scenes_renderers);
    RUN_TEST(test_a_disabled_entity_is_not_drawn_and_enabling_it_draws_it_again);
    RUN_TEST(test_a_runtime_mesh_is_drawn_in_place_of_the_loaded_one);
    RUN_TEST(test_a_runtime_mesh_with_more_levels_than_the_bits_hold_is_refused);
    RUN_TEST(test_a_camera_takes_a_lens_shift_and_nothing_else_does);
    RUN_TEST(test_a_moved_entity_is_drawn_where_it_now_stands);
    RUN_TEST(test_a_renderer_s_world_box_follows_its_entity_s_pose);
    RUN_TEST(test_a_runtime_mesh_of_another_extent_boxes_without_a_move);
    RUN_TEST(test_a_parent_move_updates_its_child_s_world_box);
    RUN_TEST(test_a_camera_rolled_about_its_view_axis_draws_the_picture_turned);
    RUN_TEST(test_with_nothing_enabled_the_picture_is_left_alone);
    RUN_TEST(test_two_scenes_are_held_at_once_and_both_draw_through_the_active_camera);
    RUN_TEST(test_a_scene_without_the_active_camera_draws_its_copies);
    RUN_TEST(test_a_renderer_swapped_for_its_twin_in_another_scene_redraws_the_frame);
    RUN_TEST(test_a_renderer_moving_in_a_second_scene_redraws_its_rows_as_a_whole_draw_does);
    RUN_TEST(test_a_renderer_moving_in_the_cameras_scene_redraws_its_rows_as_a_whole_draw_does);
    RUN_TEST(test_a_skinned_renderer_moving_redraws_its_rows_as_a_whole_draw_does);
    RUN_TEST(test_more_changed_renderers_than_the_cap_over_two_scenes_draws_every_row);
    RUN_TEST(test_as_many_changed_renderers_as_the_cap_over_two_scenes_redraws_only_their_rows);
    RUN_TEST(test_the_drawn_list_follows_the_scenes_that_join_and_leave);
    RUN_TEST(test_a_drawn_list_with_no_memory_leaves_the_frame_blank_and_the_next_draws);
    RUN_TEST(test_a_drawn_list_that_cannot_grow_leaves_the_frame_blank_and_the_next_draws);
    RUN_TEST(test_unloading_the_active_scene_stops_drawing_and_leaves_the_other_alone);
    RUN_TEST(test_activating_a_camera_the_scene_does_not_have_changes_nothing);
    RUN_TEST(test_the_active_camera_flies_its_path_by_the_time_the_shell_gives_it);
    RUN_TEST(test_camera_animator_api_controls_clip_time);
    RUN_TEST(test_camera_aliases_advance_independently);
    RUN_TEST(test_a_frame_drawn_in_two_steps_is_the_frame_drawn_in_one);
    RUN_TEST(test_a_paused_scene_neither_advances_nor_draws_until_resumed);
    RUN_TEST(test_held_time_draws_every_frame_and_advances_no_clock);
    RUN_TEST(test_a_scale_renders_smaller_and_the_picture_is_upscaled_to_the_target);
    RUN_TEST(test_the_stats_count_what_the_last_draw_kept);
    RUN_TEST(test_leaving_the_app_unloads_every_scene_and_frees_the_scratch);
    RUN_TEST(test_a_backdrop_loses_to_what_is_within_twice_its_distance);
    RUN_TEST(test_a_backdrop_hides_what_is_beyond_twice_its_distance);
    RUN_TEST(test_bounds_without_the_backdrop_hold_the_rest_alone);
    RUN_TEST(test_a_surface_on_a_backdrop_wins_within_one_depth_step);
    RUN_TEST(test_a_turned_non_square_scene_places_the_coloured_instance);
    RUN_TEST(test_a_scaled_context_preserves_the_non_square_views_destination);
    RUN_TEST(test_scene_render_draws_into_scratch_and_leaves_the_framebuffer_alone);
    RUN_TEST(test_a_compose_with_no_framebuffer_writes_nothing);
    RUN_TEST(test_leaving_an_app_while_paused_lifts_the_pause);
    RUN_TEST(test_a_scene_with_two_cameras_is_seen_from_the_one_activated_by_name);
    RUN_TEST(test_releasing_the_active_scene_ends_its_flight);
    RUN_TEST(test_flight_survives_a_camera_switch_within_its_scene_only);
    RUN_TEST(test_the_flight_camera_is_the_first_on_a_path_else_the_first);
    RUN_TEST(test_a_camera_without_a_path_follows_its_entitys_transform);
    RUN_TEST(test_the_render_scale_changes_the_picture_and_a_larger_one_grows_the_scratch);
    RUN_TEST(test_unloading_the_first_of_two_scenes_leaves_the_second_with_its_own_time);
    RUN_TEST(test_a_loaded_scene_that_is_not_active_keeps_its_time);
    RUN_TEST(test_a_camera_keeps_its_fixed_scale_unless_dynamic_resolution_is_asked_for);
    RUN_TEST(test_a_predicted_draw_is_the_fixed_draw_at_the_step_it_chose);
    RUN_TEST(test_the_scratch_is_the_finest_steps_raster_block);
    RUN_TEST(test_a_child_is_drawn_where_its_parent_places_it);
    RUN_TEST(test_a_child_moved_alone_stays_in_its_parents_frame);
    RUN_TEST(test_a_disabled_parent_hides_its_children_and_keeps_their_own_flags);
    RUN_TEST(test_a_renderer_swapped_for_another_redraws_every_row);
    RUN_TEST(test_an_entity_knows_its_parent_its_ancestors_and_its_world);
    RUN_TEST(test_a_camera_with_a_parent_is_refused);
    RUN_TEST(test_a_mirrored_transform_is_refused_by_name);
    RUN_TEST(test_a_world_is_the_parents_world_times_the_entitys_own);
    RUN_TEST(test_a_moved_grandparent_carries_its_grandchild);
    RUN_TEST(test_a_world_set_under_turned_parents_reads_back_exactly);
    RUN_TEST(test_an_uneven_scale_on_an_entity_with_children_is_refused);
    RUN_TEST(test_enabling_carries_down_every_level_and_stops_at_a_disabled_middle);
    RUN_TEST(test_toggled_parents_and_a_late_animator_draw_as_a_fresh_scene);
    RUN_TEST(test_staged_entities_stay_in_entity_order_once_each);
    RUN_TEST(test_a_light_or_skin_does_not_attach_under_a_parent);
    RUN_TEST(test_a_scene_with_parents_releases_everything_when_a_load_fails);
#ifndef DEVICE_BUILD
    RUN_TEST(test_a_released_scenes_entities_are_refused_even_when_their_slots_return);
    RUN_TEST(test_a_handle_with_another_owners_tag_is_refused);
    RUN_TEST(test_a_root_slot_whose_generation_would_wrap_is_retired);
    RUN_TEST(test_a_scenes_top_entities_hang_under_its_root_which_places_and_hides_them);
    RUN_TEST(test_entity_next_walks_a_subtree_in_load_order);
    RUN_TEST(test_entity_find_searches_below_within_and_never_finds_a_root);
    RUN_TEST(test_a_stale_root_does_not_release_or_cancel_the_scene_that_took_its_slot);
    RUN_TEST(test_a_stale_root_reports_neither_state_nor_failure_of_the_scene_that_took_its_slot);
    RUN_TEST(test_a_full_world_of_ready_and_waiting_scenes_refuses_another_request);
    RUN_TEST(test_a_full_world_reclaims_the_oldest_spent_request_not_the_lowest_record);
    RUN_TEST(test_a_reclaimed_records_old_root_is_stale_and_cannot_touch_the_new_request);
    RUN_TEST(test_a_free_record_is_taken_before_a_spent_one);
    RUN_TEST(test_pending_owner_alive_is_true_only_for_a_live_entity);
    RUN_TEST(test_entity_next_yields_every_row_once_in_load_order);
    RUN_TEST(test_entity_next_within_an_inner_entity_yields_only_its_descendants);
    RUN_TEST(test_entity_next_refuses_an_after_that_is_the_root_stale_or_another_scenes);
    RUN_TEST(test_entity_next_and_find_within_a_stale_or_failed_root_yield_nothing);
    RUN_TEST(test_entity_find_below_an_inner_entity_finds_only_its_descendants);
    RUN_TEST(test_entity_find_within_stays_in_its_scene_and_needs_a_real_within);
    RUN_TEST(test_a_roots_turn_and_scale_reach_a_top_entity_and_a_grandchild);
    RUN_TEST(test_a_world_set_on_a_top_entity_under_a_placed_root_reads_back);
    RUN_TEST(test_re_enabling_a_root_keeps_a_child_disabled_itself_hidden);
    RUN_TEST(test_moving_one_scenes_root_leaves_another_scenes_entities_where_they_were);
    RUN_TEST(test_mutators_refuse_foreign_stale_and_never_issued_handles);
    RUN_TEST(test_an_entity_that_is_not_a_root_is_no_scene_to_release_or_cancel);
    RUN_TEST(test_a_failed_scene_holds_nothing_to_find_and_reports_no_failure_unless_failed);
    RUN_TEST(test_an_async_scene_opens_on_the_poll_and_completes_once);
    RUN_TEST(test_cancelling_before_ready_frees_the_request_without_a_callback);
    RUN_TEST(test_cancelling_a_ready_scene_keeps_it);
    RUN_TEST(test_app_exit_keeps_a_scenes_pack_until_the_scene_is_released);
    RUN_TEST(test_a_dead_token_cancels_its_load_silently);
    RUN_TEST(test_a_load_owned_by_an_entity_ends_with_its_scene);
    RUN_TEST(test_a_load_requested_inside_a_callback_waits_for_the_next_pass);
    RUN_TEST(test_an_async_load_of_a_missing_pack_fails_with_its_reason);
    RUN_TEST(test_doc_scene_async_example_activates_once_ready);
    RUN_TEST(test_a_live_entity_owner_does_not_cancel_its_load);
    RUN_TEST(test_a_load_whose_token_is_dead_at_the_request_is_cancelled_at_once);
    RUN_TEST(test_a_load_whose_entity_owner_is_dead_at_the_request_is_cancelled_at_once);
    RUN_TEST(test_a_token_that_dies_after_the_scene_opened_keeps_it_and_runs_no_callback);
    RUN_TEST(test_an_entity_owner_released_after_the_scene_opened_keeps_it_and_runs_no_callback);
    RUN_TEST(test_cancelling_a_ready_scene_with_its_callback_pending_suppresses_the_callback);
    RUN_TEST(test_cancelling_a_failed_request_keeps_its_failure_readable);
    RUN_TEST(test_cancelling_twice_or_a_released_request_is_harmless);
    RUN_TEST(test_releasing_a_waiting_request_leaves_later_polls_nothing_to_do);
    RUN_TEST(test_a_full_world_reclaims_a_failed_request_older_than_the_cancelled_ones);
    RUN_TEST(test_a_waiting_or_cancelled_root_has_no_columns_nothing_to_find_and_no_failure);
    RUN_TEST(test_a_failed_async_scene_holds_nothing_and_completes_once);
    RUN_TEST(test_two_requests_settling_in_one_pass_both_complete_in_it);
    RUN_TEST(test_a_request_made_in_a_callback_into_a_lower_record_waits_for_the_next_pass);
#endif
    scene_unload_all();
    (void)scene_set_take(lender);
}

SUITE_REGISTER(run_scene_suite);
SUITE_READS(run_scene_suite, ASSET_ENGINE_PACK);
