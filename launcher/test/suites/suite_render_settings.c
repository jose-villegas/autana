/*
 * Portable suite: render_settings_t, the choices a render context draws
 * with: its default, the development override on top of it, and a pack's
 * render entry, read only when it holds every field and no other.
 */

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "raster_rig.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "test_alloc.h"
#include "test_pack.h"
#include "unity.h"

#include "asset/asset_table_format.h"
#include "core/tune.h"
#include "render/context/render_context.h"
#include "render/settings/render_settings.h"
#include "shell/shell_system.h"

#define W           48
#define H           32

/* The rig's card, mirrored through the rig's camera on z: behind it. */
#define CARD_REACH  40
#define CARD_BEHIND (-500)
static const int16_t behind_card[4][3] = {{-CARD_REACH, -CARD_REACH, CARD_BEHIND},
                                          {CARD_REACH, -CARD_REACH, CARD_BEHIND},
                                          {CARD_REACH, CARD_REACH, CARD_BEHIND},
                                          {-CARD_REACH, CARD_REACH, CARD_BEHIND}};
/* The rig's wall and the card behind the camera, so culling shows in what a frame kept. */
static const int16_t (*const wall_and_behind[RASTER_RIG_QUADS])[3] = {raster_rig_wall, behind_card};

static render_context_t* contexts;
#define CONTEXTS 2

static void
release_contexts(void) {
    for (int i = 0; contexts != NULL && i < CONTEXTS; i++) {
        render_context_release(&contexts[i]);
    }
    free(contexts);
    contexts = NULL;
}

static void
release_all(void) {
    release_contexts();
    (void)tune_reset(tune_shared(), TUNE_NAME(render, cull));
    (void)tune_reset(tune_shared(), TUNE_NAME(render, depth_fit));
    (void)tune_reset(tune_shared(), TUNE_NAME(render, curves));
    (void)tune_reset(tune_shared(), TUNE_NAME(render, batched));
    (void)tune_reset(tune_shared(), TUNE_NAME(render, lod_coverage_permille));
    raster_rig_release();
}

static raster_rig_t*
open_rig(void) {
    raster_rig_t* r = raster_rig_open(wall_and_behind, RASTER_RIG_QUADS, 0, W, H, 0);
    suite_set_test_cleanup(release_all);
    TEST_ASSERT_TRUE(CARD_BEHIND < raster_rig_camera.eye.z);
    return r;
}

/* CONTEXTS default contexts at full size, too big for the device stack. */
static render_context_t*
open_contexts(void) {
    suite_set_test_cleanup(release_all);
    contexts = malloc(CONTEXTS * sizeof *contexts);
    TEST_ASSERT_NOT_NULL(contexts);
    for (int i = 0; i < CONTEXTS; i++) {
        contexts[i] = RENDER_CONTEXT_DEFAULT;
        render_context_set_scale(&contexts[i], 100);
    }
    return contexts;
}

static int
clusters_of(const raster_rig_t* r, int quad) {
    return r->quad[quad].mesh.cluster_count;
}

static raster_stats_t
draw(render_context_t* c, raster_rig_t* r) {
    const render_view_t view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, RASTER_RIG_QUADS, &view, 0));
    return c->frame.stats;
}

/* Field by field: the struct has padding, whose bytes mean nothing. */
static void
assert_settings(const render_settings_t* expected, const render_settings_t* actual) {
#define ASSERT_FIELD(field, type, valid) TEST_ASSERT_TRUE_MESSAGE(expected->field == actual->field, #field);
    RENDER_SETTINGS_FIELDS(ASSERT_FIELD)
#undef ASSERT_FIELD
}

static void
assert_same_frame(const render_context_t* a, const render_context_t* b) {
    TEST_ASSERT_EQUAL_INT(a->frame.stats.clusters, b->frame.stats.clusters);
    TEST_ASSERT_EQUAL_INT(a->frame.stats.triangles, b->frame.stats.triangles);
    const size_t pixels = (size_t)a->raster.width * (size_t)a->raster.height;
    TEST_ASSERT_EQUAL_MEMORY(raster_color(&a->raster), raster_color(&b->raster), pixels * sizeof(gfx_color_t));
    TEST_ASSERT_EQUAL_MEMORY(raster_depth(&a->raster), raster_depth(&b->raster), pixels * sizeof(uint16_t));
}

/* What TUNE_OVERRIDE(owner, what, 1) is in a release build. */
TUNE_CONSTANT(released, knob, TUNE_UNSET, TUNE_UNSET, 1);

static render_settings_t
cull_off(void) {
    render_settings_t off = RENDER_SETTINGS_DEFAULT;
    off.cull = false;
    return off;
}

#define SHIPPED_FAR_LEVEL 4 /* the first mip level the default draws untextured */

/* The shipped default draws mip level SHIPPED_FAR_LEVEL on in one colour a triangle, not 0 (off): a
 * texture's far levels read no texels unless a pack or knob says otherwise. */
static void
test_the_default_far_level_is_four(void) {
    TEST_ASSERT_EQUAL_INT(SHIPPED_FAR_LEVEL, RENDER_SETTINGS_DEFAULT.texture.far_level);
}

static void
test_the_default_dithers_the_light_of_textures(void) {
    TEST_ASSERT_TRUE(RENDER_SETTINGS_DEFAULT.texture.light_dither);
}

static __attribute__((noinline)) void
assert_default_settings(const render_context_t* c, const raster_rig_t* r) {
    /* Before settings, the raster always culled, fitted depth and batched;
     * partial redraw draws the same picture; LOD switches at once, as it did.
     * Thin curves draw wherever a mesh carries them. */
    const render_settings_t on = {.cull = true,
                                  .depth_fit = true,
                                  .curves = true,
                                  .batched = true,
                                  .partial_redraw = true,
                                  .lod = {.tolerance_px = 2.0F,
                                          .hysteresis_px = 0.5F,
                                          .coverage_permille = 250,
                                          .pick_every = 4,
                                          .triangle_budget = 0,
                                          .blend = RENDER_LOD_BLEND_SWITCH,
                                          .blend_px = 0.25F,
                                          .far = true},
                                  .anim = {.mid_px = (RENDER_SETTINGS_DEFAULT.anim.mid_px),
                                           .far_px = (RENDER_SETTINGS_DEFAULT.anim.far_px),
                                           .mid_every = (RENDER_SETTINGS_DEFAULT.anim.mid_every),
                                           .far_every = (RENDER_SETTINGS_DEFAULT.anim.far_every),
                                           .hysteresis_px = (RENDER_SETTINGS_DEFAULT.anim.hysteresis_px)},
                                  .texture = RENDER_SETTINGS_DEFAULT.texture,
                                  /* Small fill keeps the smooth picture exact, as the camera's default did. */
                                  .small_fill = SMALL_FILL_SMOOTH,
                                  .settle = RENDER_SETTINGS_DEFAULT.settle};
    assert_settings(&on, &RENDER_SETTINGS_DEFAULT);
    const render_settings_t bare = raster_settings(&r->raster);
    assert_settings(&on, &bare);
    assert_settings(&on, render_context_settings(c));
}

static void
test_the_default_is_every_setting_on_as_the_raster_drew_before(void) {
    raster_rig_t* r = open_rig();
    render_context_t* c = open_contexts();
    assert_default_settings(&c[0], r);
    /* Culled: the card behind the camera keeps nothing. */
    TEST_ASSERT_EQUAL_INT(clusters_of(r, 0), draw(&c[0], r).clusters);
}

static void
test_release_returns_the_settings_to_the_default(void) {
    render_context_t* c = open_contexts();
    const render_settings_t off = cull_off();
    render_context_set_settings(&c[0], &off);
    render_context_release(&c[0]);
    assert_settings(&RENDER_SETTINGS_DEFAULT, render_context_settings(&c[0]));
}

static void
test_the_call_and_the_knob_each_take_effect_the_next_frame(void) {
    raster_rig_t* r = open_rig();
    render_context_t* c = open_contexts();
    const int kept = clusters_of(r, 0) + clusters_of(r, 1);
    for (int i = 0; i < CONTEXTS; i++) {
        TEST_ASSERT_EQUAL_INT(clusters_of(r, 0), draw(&c[i], r).clusters);
    }
    const render_settings_t off = cull_off();
    render_context_set_settings(&c[0], &off);
    TEST_ASSERT_EQUAL_INT(kept, draw(&c[0], r).clusters);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, cull), 0));
    TEST_ASSERT_EQUAL_INT(kept, draw(&c[1], r).clusters);
    assert_same_frame(&c[0], &c[1]);
}

/* The override never writes the caller's value, so a reset brings that value
 * back, not the default. */
static void
test_an_override_beats_the_callers_value_until_a_reset_brings_it_back(void) {
    raster_rig_t* r = open_rig();
    render_context_t* c = open_contexts();
    const render_settings_t off = cull_off();
    render_context_set_settings(&c[0], &off);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, cull), 1));
    TEST_ASSERT_EQUAL_INT(clusters_of(r, 0), draw(&c[0], r).clusters);
    assert_settings(&off, render_context_settings(&c[0]));
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(render, cull)));
    TEST_ASSERT_EQUAL_INT(clusters_of(r, 0) + clusters_of(r, 1), draw(&c[0], r).clusters);
}

/* Whether every field of `s` is on but field `off`, which is off; SIZE_MAX for none. */
static void
assert_only_off(render_settings_t s, size_t off) {
    const bool fields[] = {s.cull, s.depth_fit, s.curves, s.batched};
    for (size_t f = 0; f < sizeof fields / sizeof fields[0]; f++) {
        TEST_ASSERT_EQUAL(f != off, fields[f]);
    }
}

static void
test_each_field_and_each_knob_reach_only_their_own_slot(void) {
    static const char* const knobs[] = {TUNE_NAME(render, cull), TUNE_NAME(render, depth_fit),
                                        TUNE_NAME(render, curves), TUNE_NAME(render, batched)};
    render_settings_t set;
    bool* const fields[] = {&set.cull, &set.depth_fit, &set.curves, &set.batched};
    _Static_assert(sizeof fields / sizeof fields[0] == sizeof knobs / sizeof knobs[0], "a field per knob");
    for (size_t k = 0; k < sizeof knobs / sizeof knobs[0]; k++) {
        set = RENDER_SETTINGS_DEFAULT;
        set.curves = true;
        *fields[k] = false;
        assert_only_off(render_settings_tuned(&set), k);
        TEST_ASSERT_TRUE(tune_set(tune_shared(), knobs[k], 1));
        assert_only_off(render_settings_tuned(&set), SIZE_MAX);
        set = RENDER_SETTINGS_DEFAULT;
        set.curves = true;
        TEST_ASSERT_TRUE(tune_set(tune_shared(), knobs[k], 0));
        assert_only_off(render_settings_tuned(&set), k);
        TEST_ASSERT_TRUE(tune_reset(tune_shared(), knobs[k]));
    }
}

static void
test_a_release_build_carries_no_override(void) {
    TEST_ASSERT_EQUAL_INT(TUNE_UNSET, knob);
    TEST_ASSERT_EQUAL_INT(0, tune_override(knob, 0));
    TEST_ASSERT_EQUAL_INT(1, tune_override(knob, 1));
}

/* The partial redraw knob turns it on or off whatever the caller set, and a
 * reset gives the caller's value back. */
static void
test_the_partial_redraw_knob_overrides_the_callers_value(void) {
    render_settings_t set = RENDER_SETTINGS_DEFAULT;
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, partial_redraw), 1));
    TEST_ASSERT_TRUE(render_settings_tuned(&set).partial_redraw);
    set.partial_redraw = true;
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, partial_redraw), 0));
    TEST_ASSERT_FALSE(render_settings_tuned(&set).partial_redraw);
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(render, partial_redraw)));
    TEST_ASSERT_TRUE(render_settings_tuned(&set).partial_redraw);
}

/* The coverage cap's knob changes that field of what a draw uses and no other, and a reset gives the caller's
 * value back. */
static void
test_the_coverage_knob_overrides_only_the_coverage_cap(void) {
    render_settings_t set = RENDER_SETTINGS_DEFAULT;
    set.lod = (render_lod_settings_t){3.0F, 0.25F, 100, 2, 7, RENDER_LOD_BLEND_ON, 0.5F, true};
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, lod_coverage_permille), 500));
    render_settings_t used = render_settings_tuned(&set);
    TEST_ASSERT_EQUAL_INT(500, used.lod.coverage_permille);
    TEST_ASSERT_EQUAL_FLOAT(3.0F, used.lod.tolerance_px);
    TEST_ASSERT_EQUAL_FLOAT(0.25F, used.lod.hysteresis_px);
    TEST_ASSERT_EQUAL_INT(2, used.lod.pick_every);
    TEST_ASSERT_EQUAL_INT(7, used.lod.triangle_budget);
    TEST_ASSERT_TRUE(used.lod.far);
    TEST_ASSERT_EQUAL_INT(100, set.lod.coverage_permille);
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(render, lod_coverage_permille)));
    used = render_settings_tuned(&set);
    TEST_ASSERT_EQUAL_INT(100, used.lod.coverage_permille);
}

/* The small fill is the caller's alone: tuning other knobs keeps it whole. */
static void
test_tuned_settings_keep_the_callers_small_fill(void) {
    render_settings_t set = RENDER_SETTINGS_DEFAULT;
    set.small_fill = SMALL_FILL_FAST_DITHER;
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, lod_coverage_permille), 500));
    const render_settings_t used = render_settings_tuned(&set);
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(render, lod_coverage_permille)));
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_FAST_DITHER.ceiling, used.small_fill.ceiling);
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_FAST_DITHER.gate, used.small_fill.gate);
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_DITHER, used.small_fill.style);
}

/* Each texture knob changes its own field of what a draw uses and no other; 0 is a value, not
 * unset; the bend knob counts RENDER_TEXTURE_BEND_STEPS to the texel; a reset gives the caller's back. */
#define CALLER_DIVIDE_PX 7
#define CALLER_BEND      3.0F
#define CALLER_FAR_LEVEL 3
#define KNOB_BEND_STEPS  (3 * RENDER_TEXTURE_BEND_STEPS / 2)

/* A level knob at 0 sets its field, `level` in `expected`, to 0 and no other; its reset gives the caller's back. */
static void
assert_level_knob(const render_settings_t* set, render_settings_t* expected, const char* knob, int* level) {
    const int caller = *level;
    TEST_ASSERT_TRUE(tune_set(tune_shared(), knob, 0));
    *level = 0;
    render_settings_t used = render_settings_tuned(set);
    assert_settings(expected, &used);
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), knob));
    *level = caller;
}

static void
test_each_texture_knob_overrides_only_its_own_field(void) {
    render_settings_t set = RENDER_SETTINGS_DEFAULT;
    set.texture = (render_texture_settings_t){CALLER_DIVIDE_PX, CALLER_BEND, CALLER_FAR_LEVEL, true};
    render_settings_t expected = set;
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, texture_divide_px), 0));
    expected.texture.divide_px = 0;
    render_settings_t used = render_settings_tuned(&set);
    assert_settings(&expected, &used);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, texture_bend_steps), KNOB_BEND_STEPS));
    expected.texture.affine_bend = (float)KNOB_BEND_STEPS / RENDER_TEXTURE_BEND_STEPS;
    used = render_settings_tuned(&set);
    assert_settings(&expected, &used);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, texture_bend_steps), 0));
    expected.texture.affine_bend = 0.0F;
    used = render_settings_tuned(&set);
    assert_settings(&expected, &used);
    assert_level_knob(&set, &expected, TUNE_NAME(render, texture_far_level), &expected.texture.far_level);
    TEST_ASSERT_TRUE(tune_set(tune_shared(), TUNE_NAME(render, texture_light_dither), 0));
    expected.texture.light_dither = false;
    used = render_settings_tuned(&set);
    assert_settings(&expected, &used);
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(render, texture_light_dither)));
    expected.texture.light_dither = true;
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(render, texture_divide_px)));
    expected.texture.divide_px = CALLER_DIVIDE_PX;
    used = render_settings_tuned(&set);
    assert_settings(&expected, &used);
    TEST_ASSERT_TRUE(tune_reset(tune_shared(), TUNE_NAME(render, texture_bend_steps)));
    used = render_settings_tuned(&set);
    assert_settings(&set, &used);
    TEST_ASSERT_EQUAL_FLOAT(CALLER_BEND, used.texture.affine_bend);
}

enum { FIELDS = RENDER_SETTINGS_FIELD_COUNT, ROW_BYTES = ASSET_TABLE_NAME_SIZE + sizeof(int16_t), PACK_BYTES = 1024 };

/* Every field's row name in struct order, then one no field has. */
#define FIELD_NAME(field, type, valid) #field,
static const char* const field_names[FIELDS + 1] = {RENDER_SETTINGS_FIELDS(FIELD_NAME) "fog"};
#undef FIELD_NAME
#define STEP (1 << RENDER_SETTINGS_FRAC_BITS)

/* Opens into `opened` a pack whose render entry has the first `rows` of
 * field_names, row i holding `values[i]`, with `frac` fractional bits; free
 * `*raw` with test_free_aligned(). */
static void
open_entry(int rows, const int16_t* values, int frac, asset_pack_t* opened, void** raw) {
    uint8_t* bytes = test_alloc_aligned(PACK_BYTES, ASSET_PACK_BASE_ALIGN, raw);
    TEST_ASSERT_NOT_NULL(bytes);
    test_pack_t pack = test_pack_begin(bytes, PACK_BYTES, 1);
    uint8_t* entry = test_pack_add(&pack, RENDER_SETTINGS_ENTRY, ASSET_TABLE_ASSET,
                                   ASSET_TABLE_HEADER_SIZE + ((uint32_t)rows * ROW_BYTES));
    test_pack_put16(entry, ASSET_TABLE_VERSION);
    test_pack_put16(entry + ASSET_TABLE_AT_ROWS, rows);
    test_pack_put16(entry + ASSET_TABLE_AT_COLUMNS, 1);
    entry[ASSET_TABLE_AT_FRAC_BITS] = (uint8_t)frac;
    for (int i = 0; i < rows; i++) {
        uint8_t* row = entry + ASSET_TABLE_HEADER_SIZE + (i * ROW_BYTES);
        memcpy(row, field_names[i], strlen(field_names[i]));
        test_pack_put16(row + ASSET_TABLE_NAME_SIZE, values[i]);
    }
    TEST_ASSERT_EQUAL(ASSET_OK, asset_pack_open(opened, bytes, test_pack_finish(&pack)));
}

/* render_settings_read() of open_entry()'s pack; `out` starts all on. */
static asset_status_t
read_entry(int rows, const int16_t* values, int frac, render_settings_t* out) {
    void* raw = NULL;
    asset_pack_t opened;
    open_entry(rows, values, frac, &opened, &raw);
    *out = RENDER_SETTINGS_DEFAULT;
    const asset_status_t status = render_settings_read(&opened, out);
    test_free_aligned(raw);
    return status;
}

static void
test_a_packs_render_entry_reads_every_field(void) {
    const int16_t values[FIELDS] = {0,
                                    1,
                                    1,
                                    0,
                                    1,
                                    (3 * STEP) + (STEP / 2),
                                    STEP / 4,
                                    100,
                                    2,
                                    12000,
                                    RENDER_LOD_BLEND_ON,
                                    STEP / 2,
                                    0,
                                    (int16_t)(RENDER_SETTINGS_DEFAULT.anim.mid_px * STEP),
                                    (int16_t)(RENDER_SETTINGS_DEFAULT.anim.far_px * STEP),
                                    (RENDER_SETTINGS_DEFAULT.anim.mid_every),
                                    (RENDER_SETTINGS_DEFAULT.anim.far_every),
                                    (int16_t)(RENDER_SETTINGS_DEFAULT.anim.hysteresis_px * STEP),
                                    RENDER_TEXTURE_DIVIDE_PX_MAX,
                                    STEP / 4,
                                    RENDER_TEXTURE_LEVEL_MAX,
                                    0,
                                    SMALL_FILL_CEILING_MAX,
                                    SMALL_FILL_GATE_MAX,
                                    SMALL_FILL_DITHER,
                                    RENDER_SETTINGS_DEFAULT.settle.frame_us,
                                    RENDER_SETTLE_HOLD_MIN};
    render_settings_t read;
    TEST_ASSERT_EQUAL(ASSET_OK, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    TEST_ASSERT_FALSE(read.cull);
    TEST_ASSERT_TRUE(read.depth_fit);
    TEST_ASSERT_TRUE(read.curves);
    TEST_ASSERT_FALSE(read.batched);
    TEST_ASSERT_TRUE(read.partial_redraw);
    TEST_ASSERT_EQUAL_FLOAT(3.5F, read.lod.tolerance_px);
    TEST_ASSERT_EQUAL_FLOAT(0.25F, read.lod.hysteresis_px);
    TEST_ASSERT_EQUAL_INT(100, read.lod.coverage_permille);
    TEST_ASSERT_EQUAL_INT(2, read.lod.pick_every);
    TEST_ASSERT_EQUAL_INT(12000, read.lod.triangle_budget); /* an int is held as itself, past 2047 */
    TEST_ASSERT_EQUAL_INT(RENDER_LOD_BLEND_ON, read.lod.blend);
    TEST_ASSERT_EQUAL_FLOAT(0.5F, read.lod.blend_px);
    TEST_ASSERT_FALSE(read.lod.far);
    TEST_ASSERT_EQUAL_INT(RENDER_TEXTURE_DIVIDE_PX_MAX, read.texture.divide_px);
    TEST_ASSERT_EQUAL_FLOAT(0.25F, read.texture.affine_bend);
    TEST_ASSERT_EQUAL_INT(RENDER_TEXTURE_LEVEL_MAX, read.texture.far_level);
    TEST_ASSERT_FALSE(read.texture.light_dither);
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_CEILING_MAX, read.small_fill.ceiling);
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_GATE_MAX, read.small_fill.gate);
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_DITHER, read.small_fill.style);
    TEST_ASSERT_EQUAL_INT(RENDER_SETTINGS_DEFAULT.settle.frame_us, read.settle.frame_us);
    TEST_ASSERT_EQUAL_INT(RENDER_SETTLE_HOLD_MIN, read.settle.hold_frames);
}

/* Rows by place: the lod pick fields through far, then the anim fields (mid_px, far_px, mid_every, far_every, hysteresis_px),
 * the texture fields (divide_px, affine_bend, far_level, light_dither), then the small fill (ceiling, gate, style), then settle (frame_us, hold_frames). */
enum {
    SETTLE_ROWS = 2,
    SMALL_FILL_ROWS = 3,
    TEXTURE_ROWS = 4,
    ANIM_ROWS = 5,
    MID_PX_ROW = FIELDS - SETTLE_ROWS - SMALL_FILL_ROWS - TEXTURE_ROWS - ANIM_ROWS,
    FAR_ROW = MID_PX_ROW - 1,
    BLEND_PX_ROW = FAR_ROW - 1,
    BLEND_ROW = BLEND_PX_ROW - 1,
    TRIANGLE_BUDGET_ROW = BLEND_ROW - 1,
    PICK_EVERY_ROW = TRIANGLE_BUDGET_ROW - 1,
    FAR_PX_ROW = MID_PX_ROW + 1,
    MID_EVERY_ROW,
    FAR_EVERY_ROW,
    HYSTERESIS_PX_ROW,
    DIVIDE_PX_ROW,
    AFFINE_BEND_ROW,
    FAR_LEVEL_ROW,
    LIGHT_DITHER_ROW,
    CEILING_ROW,
    GATE_ROW,
    STYLE_ROW,
    SETTLE_FRAME_ROW,
    SETTLE_HOLD_ROW,
};

/* Rows of zeros but for the intervals whose least is one: lod.pick_every and
 * the anim intervals (RENDER_ANIM_EVERY_MIN). */
static void
zero_rows(int16_t values[FIELDS]) {
    memset(values, 0, sizeof(int16_t) * FIELDS);
    values[PICK_EVERY_ROW] = 1;
    values[MID_EVERY_ROW] = RENDER_ANIM_EVERY_MIN;
    values[FAR_EVERY_ROW] = RENDER_ANIM_EVERY_MIN;
    values[SETTLE_HOLD_ROW] = RENDER_SETTLE_HOLD_MIN;
}

static void
test_a_blend_outside_its_values_or_range_is_refused_unread(void) {
    int16_t values[FIELDS];
    zero_rows(values);
    values[BLEND_PX_ROW] = (int16_t)(RENDER_LOD_BLEND_PX_MAX * STEP);
    render_settings_t read;
    TEST_ASSERT_EQUAL(ASSET_OK, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    values[BLEND_ROW] = RENDER_LOD_BLEND_COUNT;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    values[BLEND_ROW] = -1;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    values[BLEND_ROW] = 0;
    values[BLEND_PX_ROW] = 0;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    values[BLEND_PX_ROW] = (int16_t)(RENDER_LOD_BLEND_PX_MAX * STEP) + 1;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
}

/* A pick spread over no frames, or past RENDER_LOD_PICK_EVERY_MAX, is refused. */
static void
test_a_pick_every_outside_its_range_is_refused_unread(void) {
    int16_t values[FIELDS];
    zero_rows(values);
    values[BLEND_PX_ROW] = STEP;
    render_settings_t read;
    values[PICK_EVERY_ROW] = RENDER_LOD_PICK_EVERY_MAX;
    TEST_ASSERT_EQUAL(ASSET_OK, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    TEST_ASSERT_EQUAL_INT(RENDER_LOD_PICK_EVERY_MAX, read.lod.pick_every);
    values[PICK_EVERY_ROW] = RENDER_LOD_PICK_EVERY_MAX + 1;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    values[PICK_EVERY_ROW] = 0;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
}

/* Pixel limits apply to every animation threshold, including the hysteresis band. */
static void
test_anim_pixel_ranges_refuse_negative_and_above_max(void) {
    int16_t values[FIELDS];
    zero_rows(values);
    values[BLEND_PX_ROW] = STEP;
    const int rows[] = {MID_PX_ROW, FAR_PX_ROW, HYSTERESIS_PX_ROW};
    render_settings_t read;
    TEST_ASSERT_EQUAL(ASSET_OK, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    for (size_t i = 0; i < sizeof rows / sizeof rows[0]; i++) {
        const int row = rows[i];
        values[row] = -1;
        TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
        values[row] = 0;
    }
    /* The TABL encoding cannot represent the upper limit; exercise its typed predicate. */
    const float value = (float)RENDER_ANIM_PIXELS_MAX + 1.0F / STEP;
#define CHECK_MAX(field, type, valid)                                                                                  \
    if (strcmp(#field, field_names[MID_PX_ROW]) == 0 || strcmp(#field, field_names[FAR_PX_ROW]) == 0                   \
        || strcmp(#field, field_names[HYSTERESIS_PX_ROW]) == 0) {                                                      \
        TEST_ASSERT_FALSE(valid);                                                                                      \
    }
    RENDER_SETTINGS_FIELDS(CHECK_MAX)
#undef CHECK_MAX
}

/* An anim interval of none, or past RENDER_ANIM_EVERY_MAX, is refused: a pose every 0th frame has no meaning. */
static void
test_an_anim_interval_outside_its_range_is_refused_unread(void) {
    int16_t values[FIELDS];
    zero_rows(values);
    values[BLEND_PX_ROW] = STEP;
    render_settings_t read;
    TEST_ASSERT_EQUAL(ASSET_OK, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    for (int row = MID_EVERY_ROW; row <= FAR_EVERY_ROW; row++) {
        values[row] = RENDER_ANIM_EVERY_MIN - 1;
        TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
        values[row] = RENDER_ANIM_EVERY_MAX + 1;
        TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
        values[row] = RENDER_ANIM_EVERY_MAX;
    }
    TEST_ASSERT_EQUAL(ASSET_OK, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
}

/* A divide spacing, affine bend or far level below 0 or past its max is refused; each limit itself
 * reads. */
static void
test_a_texture_setting_outside_its_range_is_refused_unread(void) {
    int16_t values[FIELDS];
    zero_rows(values);
    values[BLEND_PX_ROW] = STEP;
    values[DIVIDE_PX_ROW] = RENDER_TEXTURE_DIVIDE_PX_MAX;
    values[AFFINE_BEND_ROW] = (int16_t)(RENDER_TEXTURE_BEND_MAX * STEP);
    values[FAR_LEVEL_ROW] = RENDER_TEXTURE_LEVEL_MAX;
    render_settings_t read;
    TEST_ASSERT_EQUAL(ASSET_OK, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
    const int rows[] = {DIVIDE_PX_ROW, AFFINE_BEND_ROW, FAR_LEVEL_ROW};
    for (size_t i = 0; i < sizeof rows / sizeof rows[0]; i++) {
        const int16_t kept = values[rows[i]];
        values[rows[i]] = -1;
        TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
        values[rows[i]] = (int16_t)(kept + 1);
        TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
        values[rows[i]] = kept;
    }
}

/* A small-fill ceiling, gate or style below 0 or past its limit is refused; each limit itself reads. */
static void
test_a_small_fill_setting_outside_its_range_is_refused_unread(void) {
    int16_t values[FIELDS];
    zero_rows(values);
    values[BLEND_PX_ROW] = STEP;
    const int rows[] = {CEILING_ROW, GATE_ROW, STYLE_ROW};
    const int16_t limits[] = {SMALL_FILL_CEILING_MAX, SMALL_FILL_GATE_MAX, SMALL_FILL_STYLE_COUNT - 1};
    render_settings_t read;
    for (size_t i = 0; i < sizeof rows / sizeof rows[0]; i++) {
        values[rows[i]] = limits[i];
        TEST_ASSERT_EQUAL(ASSET_OK, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
        values[rows[i]] = -1;
        TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
        values[rows[i]] = (int16_t)(limits[i] + 1);
        TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &read));
        values[rows[i]] = 0;
    }
}

static void
test_an_entry_missing_a_field_with_another_or_fixed_point_is_refused_unread(void) {
    static const int16_t values[FIELDS + 1] = {0};
    render_settings_t read;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS - 1, values, RENDER_SETTINGS_FRAC_BITS, &read));
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS + 1, values, RENDER_SETTINGS_FRAC_BITS, &read));
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, read_entry(FIELDS, values, 0, &read));
    assert_settings(&RENDER_SETTINGS_DEFAULT, &read);
}

static void
test_a_pack_without_the_entry_reads_not_found(void) {
    void* raw = NULL;
    uint8_t* bytes = test_alloc_aligned(PACK_BYTES, ASSET_PACK_BASE_ALIGN, &raw);
    TEST_ASSERT_NOT_NULL(bytes);
    test_pack_t pack = test_pack_begin(bytes, PACK_BYTES, 1);
    (void)test_pack_add(&pack, "ridge", ASSET_TABLE_ASSET, ASSET_TABLE_HEADER_SIZE);
    asset_pack_t opened;
    render_settings_t read = RENDER_SETTINGS_DEFAULT;
    asset_status_t status = asset_pack_open(&opened, bytes, test_pack_finish(&pack));
    if (status == ASSET_OK) {
        status = render_settings_read(&opened, &read);
    }
    test_free_aligned(raw);
    TEST_ASSERT_EQUAL(ASSET_ERR_NOT_FOUND, status);
}

/* The shell's render system, as registered. */
static const shell_system_t*
render_system(void) {
    shell_system_t* const real = shell_system_swap_for_test(NULL);
    shell_system_swap_for_test(real);
    const shell_system_t* system = real;
    while (system != NULL && strcmp(system->name, "render") != 0) {
        system = system->next;
    }
    TEST_ASSERT_NOT_NULL(system);
    TEST_ASSERT_NOT_NULL(system->app_enter);
    return system;
}

static void
test_an_app_starts_with_its_packs_settings_and_with_none_or_a_stale_one_the_default(void) {
    int16_t values[FIELDS];
    zero_rows(values);
    values[BLEND_PX_ROW] = STEP;
    const render_settings_t off = {.settle.hold_frames = RENDER_SETTLE_HOLD_MIN,
                                   .lod = {.pick_every = 1, .blend_px = 1.0F},
                                   .anim = {.mid_every = RENDER_ANIM_EVERY_MIN, .far_every = RENDER_ANIM_EVERY_MIN}};
    void* raw = NULL;
    asset_pack_t opened;
    open_entry(FIELDS, values, RENDER_SETTINGS_FRAC_BITS, &opened, &raw);
    render_system()->app_enter(&opened);
    test_free_aligned(raw);
    assert_settings(&off, render_context_settings(render_context_main()));
    /* A pack built before the last field existed: its other rows are not read either. */
    open_entry(FIELDS - 1, values, RENDER_SETTINGS_FRAC_BITS, &opened, &raw);
    render_system()->app_enter(&opened);
    test_free_aligned(raw);
    assert_settings(&RENDER_SETTINGS_DEFAULT, render_context_settings(render_context_main()));
    render_context_set_settings(render_context_main(), &off);
    render_system()->app_enter(NULL);
    assert_settings(&RENDER_SETTINGS_DEFAULT, render_context_settings(render_context_main()));
}

void
suite_render_settings(void) {
    RUN_TEST(test_anim_pixel_ranges_refuse_negative_and_above_max);
    RUN_TEST(test_the_default_is_every_setting_on_as_the_raster_drew_before);
    RUN_TEST(test_the_default_far_level_is_four);
    RUN_TEST(test_the_default_dithers_the_light_of_textures);
    RUN_TEST(test_release_returns_the_settings_to_the_default);
    RUN_TEST(test_the_call_and_the_knob_each_take_effect_the_next_frame);
    RUN_TEST(test_an_override_beats_the_callers_value_until_a_reset_brings_it_back);
    RUN_TEST(test_each_field_and_each_knob_reach_only_their_own_slot);
    RUN_TEST(test_the_coverage_knob_overrides_only_the_coverage_cap);
    RUN_TEST(test_each_texture_knob_overrides_only_its_own_field);
    RUN_TEST(test_the_partial_redraw_knob_overrides_the_callers_value);
    RUN_TEST(test_a_release_build_carries_no_override);
    RUN_TEST(test_a_packs_render_entry_reads_every_field);
    RUN_TEST(test_a_blend_outside_its_values_or_range_is_refused_unread);
    RUN_TEST(test_a_pick_every_outside_its_range_is_refused_unread);
    RUN_TEST(test_an_anim_interval_outside_its_range_is_refused_unread);
    RUN_TEST(test_a_texture_setting_outside_its_range_is_refused_unread);
    RUN_TEST(test_a_small_fill_setting_outside_its_range_is_refused_unread);
    RUN_TEST(test_tuned_settings_keep_the_callers_small_fill);
    RUN_TEST(test_an_entry_missing_a_field_with_another_or_fixed_point_is_refused_unread);
    RUN_TEST(test_a_pack_without_the_entry_reads_not_found);
    RUN_TEST(test_an_app_starts_with_its_packs_settings_and_with_none_or_a_stale_one_the_default);
}

SUITE_REGISTER(suite_render_settings);
