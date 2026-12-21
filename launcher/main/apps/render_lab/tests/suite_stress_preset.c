/*
 * Portable suite: stress_preset.h. Every preset's mesh must be whole and
 * repeat byte for byte, fit a dynamic mesh, and move only when the preset
 * says so; and each preset must sit in the corner it is named for, by the
 * renderer's own limits at the size render_lab draws at.
 */

#include <float.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "suites.h"
#include "test_pack.h"
#include "testkit/cleanup.h"
#include "testkit/suite.h"
#include "unity.h"

#include "anim/anim_binding.h"
#include "anim/anim_transform.h"
#include "apps/render_lab/render_lab_view.h"
#include "apps/render_lab/stress/scene_stress.h"
#include "apps/render_lab/stress/stress_preset.h"
#include "asset/asset_store.h"
#include "collections/bits.h"
#include "core/memory.h"
#include "core/tune.h"
#include "gfx/gfx.h"
#include "image/pixel/rgb565.h"
#include "kinematics/hinge/hinge.h"
#include "lab/lab_view.h"
#include "lab/test/lab_perf_quarters.h"
#include "math/scalar/math_const.h"
#include "math/scalar/mathi.h"
#include "render/curve/r3d_curve.h"
#include "render/dynamic/r3d_dynamic_mesh.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_span.h"
#include "render/r3d_span_internal.h"
#include "render/view/r3d_pipeline_count.h"
#include "scene/camera/camera.h"
#include "scene/director/director.h"
#include "scene/renderer/renderer.h"
#include "scene/scene.h"
#include "scene/scene_shell.h"
#include "scene/transform/transform.h"

/* Any framing: a preset is laid out in proportion to it. */
static const stress_framing_t framing = {10.0F, 0.5F};
/* Another, nearer and wider, to hold a layout to that proportion. */
static const stress_framing_t other_framing = {3.0F, 1.25F};

/* The picture's short side at render_lab's default render scale. */
#define DEFAULT_SHORT_PX          (GFX_WIDTH * LAB_SCALE_UNIT / LAB_SCALE_DEFAULT)

/* A per-frame wave's quarter period in: far enough along that every vertex moves. */
#define WAVE_LATER_MS             500
/* Steps through a wave period and past its wrap, each a frame's time. */
#define WAVE_STEP_MS              16
#define WAVE_STEPS                160
/* Buffer sets a test can hold: two builds of one copy to compare. */
#define FIXTURE_SETS              2
#define TEST_NEAR_Z               0.5F
#define STRESS_TEST_MS_PER_SECOND 1000.0F
#define CULLED_SWEEP_MIN          0.05F
#define CULLED_SWEEP_MAX          0.85F
#define NEAR_BEHIND_MIN           100
#define NEAR_CLIPPED_MIN          100

typedef struct {
    stress_buffers_t at[FIXTURE_SETS];
    void* mesh_block;
    r3d_pipeline_vertex_t* projected;
    uint16_t* clusters;
    r3d_pipeline_count_walk_t* walk;
    r3d_dynamic_mesh_t mesh;
    handle_t pack;
    bool pack_loaded;
    anim_node_tracks_t path;
    uint32_t duration_ms;
} fixture_t;

static fixture_t f;

static void
fixture_end(void) {
    for (int i = 0; i < FIXTURE_SETS; i++) {
        memory_free(f.at[i].positions);
        memory_free(f.at[i].colors);
        memory_free(f.at[i].triangles);
        memory_free(f.at[i].uvs);
    }
    memory_free(f.mesh_block);
    memory_free(f.projected);
    memory_free(f.clusters);
    memory_free(f.walk);
    if (f.pack_loaded) {
        asset_store_release(f.pack);
    }
    memset(&f, 0, sizeof f);
}

/* `sets` buffer sets for preset `p`'s copy, FIXTURE_SETS only where a test
 * compares two builds: outside an app, PSRAM holds one set of the largest
 * mix copy, not two. */
static bool
fixture_begin(const stress_params_t* p, int sets) {
    if (stress_baked(p)) {
        return false;
    }
    suite_add_test_cleanup(fixture_end);
    const size_t vertices = (size_t)stress_vertex_count(p);
    const size_t triangles = (size_t)stress_triangle_count(p);
    for (int i = 0; i < sets; i++) {
        f.at[i] =
            (stress_buffers_t){memory_alloc(sizeof(vec3f_t) * vertices, MEMORY_PSRAM),
                               memory_alloc(sizeof(uint8_t[3]) * vertices, MEMORY_PSRAM),
                               memory_alloc(sizeof(uint16_t[3]) * triangles, MEMORY_PSRAM),
                               stress_textured(p) ? memory_alloc(sizeof(int16_t[2]) * vertices, MEMORY_PSRAM) : NULL};
        TEST_ASSERT_NOT_NULL(f.at[i].positions);
        TEST_ASSERT_NOT_NULL(f.at[i].colors);
        TEST_ASSERT_NOT_NULL(f.at[i].triangles);
    }
    return true;
}

static void
release(void) {
    suite_run_test_cleanup();
}

static bool
same_source(const r3d_mesh_source_t* a, const r3d_mesh_source_t* b) {
    return a->vertex_count == b->vertex_count && a->triangle_count == b->triangle_count
           && memcmp(a->positions, b->positions, sizeof(vec3f_t) * (size_t)a->vertex_count) == 0
           && memcmp(a->colors, b->colors, sizeof(uint8_t[3]) * (size_t)a->vertex_count) == 0
           && memcmp(a->triangles, b->triangles, sizeof(uint16_t[3]) * (size_t)a->triangle_count) == 0;
}

static void
test_settle_holds_a_textured_small_triangle_scene_with_partial_redraw(void) {
    const stress_params_t* p = &stress_presets[STRESS_SETTLE];
    TEST_ASSERT_TRUE(p->hold_camera);
    TEST_ASSERT_TRUE(stress_textured(p));
    TEST_ASSERT_GREATER_THAN_INT(1, p->cuts);
    TEST_ASSERT_FALSE(stress_per_frame(p));
    bool partial = false;
    bool one_band = false;
    for (int i = 0; i < STRESS_SETTINGS_MAX && p->settings[i].name != NULL; i++) {
        if (strcmp(p->settings[i].name, TUNE_NAME(render, partial_redraw)) == 0) {
            partial = p->settings[i].value == 1;
        }
        if (strcmp(p->settings[i].name, TUNE_NAME(render, settle_frame_us)) == 0) {
            one_band = p->settings[i].value == 1;
        }
    }
    TEST_ASSERT_TRUE(partial);
    TEST_ASSERT_TRUE(one_band);
    for (int i = 0; i < p->perf_poses; i++) {
        TEST_ASSERT_EQUAL_UINT32(0, stress_pose_ms(p, WAVE_LATER_MS, i));
    }
}

/* stress_presets fills each ID STRESS_PRESETS names: a missed row would be all zeros.
 * Hinged copies use their own pack; a pack without copies shows its placed meshes. */
static void
test_every_preset_has_its_row(void) {
    for (int i = 0; i < STRESS_PRESET_COUNT; i++) {
        TEST_ASSERT_GREATER_THAN_INT(0, stress_presets[i].cuts);
        TEST_ASSERT_GREATER_THAN_INT(0, stress_presets[i].perf_poses);
        TEST_ASSERT_GREATER_THAN_INT(0, stress_presets[i].coverage_percent);
        if (stress_presets[i].surface == STRESS_SURFACE_HINGED) {
            TEST_ASSERT_GREATER_THAN_INT(0, stress_presets[i].copies);
            TEST_ASSERT_EQUAL_STRING(STRESS_BUTTERFLY_SCENE, stress_presets[i].scene);
        } else {
            TEST_ASSERT_TRUE((stress_presets[i].copies > 0) != (stress_presets[i].scene != NULL));
        }
    }
}

static bool
fixture_pair(const stress_params_t* p, uint32_t later_ms, r3d_mesh_source_t pair[FIXTURE_SETS]) {
    if (!fixture_begin(p, FIXTURE_SETS)) {
        return false;
    }
    TEST_ASSERT_TRUE(stress_source(p, 0, &f.at[0], &pair[0]));
    TEST_ASSERT_TRUE(stress_source(p, later_ms, &f.at[1], &pair[1]));
    return true;
}

static void
test_every_preset_mesh_is_whole_and_repeats(void) {
    for (int i = 0; i < STRESS_PRESET_COUNT; i++) {
        const stress_params_t* p = &stress_presets[i];
        r3d_mesh_source_t pair[FIXTURE_SETS];
        if (!fixture_pair(p, 0, pair)) {
            continue;
        }
        TEST_ASSERT_EQUAL_INT(stress_vertex_count(p), pair[0].vertex_count);
        TEST_ASSERT_EQUAL_INT(stress_triangle_count(p), pair[0].triangle_count);
        for (int t = 0; t < pair[0].triangle_count; t++) {
            for (int k = 0; k < 3; k++) {
                TEST_ASSERT_LESS_THAN_INT(pair[0].vertex_count, pair[0].triangles[t][k]);
            }
        }
        TEST_ASSERT_TRUE(same_source(&pair[0], &pair[1]));
        release();
    }
}

/* One dynamic mesh holds a copy, in as many clusters as its triangles fill. */
static void
mesh_fixture(const stress_params_t* p) {
    fixture_begin(p, 1);
    r3d_mesh_source_t source;
    TEST_ASSERT_TRUE(stress_source(p, 0, &f.at[0], &source));
    r3d_dynamic_capacity_t capacity = r3d_dynamic_capacity_for(source.vertex_count, source.triangle_count);
    capacity.textured = source.uvs != NULL;
    const size_t bytes = r3d_dynamic_mesh_bytes(capacity);
    f.mesh_block = memory_alloc(bytes, MEMORY_PSRAM);
    TEST_ASSERT_NOT_NULL(f.mesh_block);
    TEST_ASSERT_TRUE(r3d_dynamic_mesh_init(&f.mesh, f.mesh_block, bytes, capacity, STRESS_TICKS_PER_UNIT));
    TEST_ASSERT_TRUE(r3d_dynamic_mesh_build(&f.mesh, &source));
}

static void
assert_mesh_fits(const stress_params_t* p) {
    mesh_fixture(p);
    const int triangles = stress_triangle_count(p);
    const int clusters = (triangles + R3D_DYNAMIC_CLUSTER_TRIANGLES - 1) / R3D_DYNAMIC_CLUSTER_TRIANGLES;
    TEST_ASSERT_EQUAL_INT(clusters, f.mesh.built_clusters);
    release();
}

static void
test_every_preset_mesh_fits_a_dynamic_mesh(void) {
    for (int i = 0; i < STRESS_PRESET_COUNT; i++) {
        if (!stress_baked(&stress_presets[i])) {
            assert_mesh_fits(&stress_presets[i]);
        }
    }
}

/* A per-frame preset's mesh fits its dynamic mesh at every step of its wave, past the period's wrap. */
static void
test_a_per_frame_mesh_fits_all_through_its_wave(void) {
    const stress_params_t* p = &stress_presets[STRESS_PER_FRAME];
    fixture_begin(p, 1);
    const r3d_dynamic_capacity_t capacity = r3d_dynamic_capacity_for(stress_vertex_count(p), stress_triangle_count(p));
    const size_t bytes = r3d_dynamic_mesh_bytes(capacity);
    f.mesh_block = memory_alloc(bytes, MEMORY_PSRAM);
    TEST_ASSERT_NOT_NULL(f.mesh_block);
    r3d_dynamic_mesh_t mesh;
    TEST_ASSERT_TRUE(r3d_dynamic_mesh_init(&mesh, f.mesh_block, bytes, capacity, STRESS_TICKS_PER_UNIT));
    for (int step = 0; step < WAVE_STEPS; step++) {
        r3d_mesh_source_t source;
        TEST_ASSERT_TRUE(stress_source(p, (uint32_t)(step * WAVE_STEP_MS), &f.at[0], &source));
        TEST_ASSERT_TRUE(r3d_dynamic_mesh_build(&mesh, &source));
    }
    release();
}

/* A per-frame preset's mesh moves with time; a still one's never does. */
static void
test_only_a_per_frame_preset_moves(void) {
    for (int i = 0; i < STRESS_PRESET_COUNT; i++) {
        const stress_params_t* p = &stress_presets[i];
        r3d_mesh_source_t pair[FIXTURE_SETS];
        if (!fixture_pair(p, WAVE_LATER_MS, pair)) {
            continue;
        }
        TEST_ASSERT_EQUAL(!stress_per_frame(p), same_source(&pair[0], &pair[1]));
        release();
    }
    TEST_ASSERT_TRUE(stress_per_frame(&stress_presets[STRESS_PER_FRAME]));
}

/* A copy's square on, in the plane it stands in: its centre and half width. */
typedef struct {
    float x, y, z, half;
} copy_box_t;

static copy_box_t
copy_box(const stress_params_t* p, int copy) {
    const transformf_t place = stress_copy_place(p, copy, framing);
    const float unit_half = p->shape == STRESS_SHAPE_SPHERE ? 1.0F : 0.5F;
    return (copy_box_t){place.position.x, place.position.y, place.position.z, unit_half * place.scale.x};
}

static bool
apart(copy_box_t a, copy_box_t b) {
    return fabsf(a.x - b.x) >= a.half + b.half || fabsf(a.y - b.y) >= a.half + b.half;
}

/* Open: copies side by side, none over another and all in view, so there is nothing to hide or cull. */
static void
test_open_has_nothing_to_hide_or_cull(void) {
    const stress_params_t* p = &stress_presets[STRESS_OPEN];
    const float seen = framing.distance * framing.half_fov_short_tan;
    for (int i = 0; i < p->copies; i++) {
        const copy_box_t a = copy_box(p, i);
        TEST_ASSERT_EQUAL_FLOAT(0.0F, a.z);
        TEST_ASSERT_TRUE(fabsf(a.x) + a.half <= seen && fabsf(a.y) + a.half <= seen);
        for (int j = i + 1; j < p->copies; j++) {
            TEST_ASSERT_TRUE(apart(a, copy_box(p, j)));
        }
    }
}

/* Every preset fills the same share of the picture however the camera frames it, so its triangles keep their size. */
static void
test_every_layout_scales_with_its_framing(void) {
    const float seen = framing.distance * framing.half_fov_short_tan;
    const float other_seen = other_framing.distance * other_framing.half_fov_short_tan;
    for (int i = 0; i < STRESS_PRESET_COUNT; i++) {
        const stress_params_t* p = &stress_presets[i];
        for (int copy = 0; copy < p->copies; copy++) {
            const transformf_t a = stress_copy_place(p, copy, framing);
            const transformf_t b = stress_copy_place(p, copy, other_framing);
            TEST_ASSERT_FLOAT_WITHIN(FLT_EPSILON, a.scale.x / seen, b.scale.x / other_seen);
            TEST_ASSERT_FLOAT_WITHIN(FLT_EPSILON, a.position.x / seen, b.position.x / other_seen);
            TEST_ASSERT_FLOAT_WITHIN(FLT_EPSILON, a.position.y / seen, b.position.y / other_seen);
        }
    }
}

/* A wall whose copies do not fill its last row still keeps every copy apart and in view. */
static void
test_a_ragged_wall_keeps_copies_apart(void) {
    stress_params_t p = stress_presets[STRESS_OPEN];
    p.copies = 5; /* 3 columns, the second row short */
    const float seen = framing.distance * framing.half_fov_short_tan;
    for (int i = 0; i < p.copies; i++) {
        const copy_box_t a = copy_box(&p, i);
        TEST_ASSERT_TRUE(fabsf(a.x) + a.half <= seen && fabsf(a.y) + a.half <= seen);
        for (int j = i + 1; j < p.copies; j++) {
            TEST_ASSERT_TRUE(apart(a, copy_box(&p, j)));
        }
    }
}

/* Stack: every copy the same square, each further from the camera: depth complexity is the copy count. */
static void
test_stack_puts_every_copy_behind_the_last(void) {
    const stress_params_t* p = &stress_presets[STRESS_STACK];
    TEST_ASSERT_GREATER_THAN_INT(1, p->copies);
    const copy_box_t front = copy_box(p, 0);
    for (int i = 1; i < p->copies; i++) {
        const copy_box_t b = copy_box(p, i);
        TEST_ASSERT_EQUAL_FLOAT(front.x, b.x);
        TEST_ASSERT_EQUAL_FLOAT(front.y, b.y);
        TEST_ASSERT_EQUAL_FLOAT(front.half, b.half);
        TEST_ASSERT_LESS_THAN_FLOAT(copy_box(p, i - 1).z, b.z);
    }
}

/* Tiny copies: many copies whose triangles are small enough to be filled flat at the default size. */
static void
test_tiny_copies_are_many_and_drawn_flat(void) {
    const stress_params_t* p = &stress_presets[STRESS_TINY_COPIES];
    TEST_ASSERT_GREATER_THAN_INT(stress_presets[STRESS_OPEN].copies, p->copies);
    TEST_ASSERT_LESS_OR_EQUAL_FLOAT((float)R3D_SPAN_SMALL_MAX_SIDE, stress_cut_px(p, DEFAULT_SHORT_PX));
}

/* Big tris: one copy of a few triangles, each past the largest small-fill ceiling. */
static void
test_big_tris_are_past_every_small_fill(void) {
    const stress_params_t* p = &stress_presets[STRESS_BIG_TRIS];
    TEST_ASSERT_EQUAL_INT(1, p->copies);
    TEST_ASSERT_GREATER_OR_EQUAL_FLOAT((float)SMALL_FILL_CEILING_MAX, stress_cut_px(p, DEFAULT_SHORT_PX));
}

/* Two-sided: a closed cube drawn from both sides, so backface culling has
 * half of it facing away and may skip none; only this preset is two-sided. */
static void
test_two_sided_is_a_closed_shape_drawn_from_both_sides(void) {
    for (int i = 0; i < STRESS_PRESET_COUNT; i++) {
        const stress_params_t* p = &stress_presets[i];
        if (!fixture_begin(p, 1)) {
            continue;
        }
        r3d_mesh_source_t source;
        TEST_ASSERT_TRUE(stress_source(p, 0, &f.at[0], &source));
        TEST_ASSERT_EQUAL(i == STRESS_TWO_SIDED, source.double_sided);
        release();
    }
    TEST_ASSERT_EQUAL_INT(STRESS_SHAPE_CUBE, stress_presets[STRESS_TWO_SIDED].shape);
}

/* The widest per-channel spread of a triangle's corners, in RGB565 units, packed and measured as the small-fill
 * gate does. */
static int
corner_spread(const r3d_mesh_source_t* s, int t) {
    unsigned low[3] = {UINT32_MAX, UINT32_MAX, UINT32_MAX};
    unsigned high[3] = {0, 0, 0};
    for (int k = 0; k < 3; k++) {
        const uint8_t* c = s->colors[s->triangles[t][k]];
        const uint16_t packed = rgb565_swap(r3d_span_pack_rgb(c[0], c[1], c[2]));
        const unsigned channels[3] = {rgb565_r5(packed), rgb565_g6(packed), rgb565_b5(packed)};
        for (int ch = 0; ch < 3; ch++) {
            low[ch] = channels[ch] < low[ch] ? channels[ch] : low[ch];
            high[ch] = channels[ch] > high[ch] ? channels[ch] : high[ch];
        }
    }
    int widest = 0;
    for (int ch = 0; ch < 3; ch++) {
        widest = (int)(high[ch] - low[ch]) > widest ? (int)(high[ch] - low[ch]) : widest;
    }
    return widest;
}

/* Noisy tiny: slivers the small-fill gate tests, each spread past the
 * gate at every side a sliver can take, so the test is paid for and always
 * fails. A fan's slivers run from its centre to two rim points
 * 2pi/segments apart, so the narrowest, at 45 degrees, is still
 * cos(pi/4 - pi/segments) of the radius across. */
static void
test_noisy_tiny_slivers_are_gated_and_fail_the_gate(void) {
    const stress_params_t* p = &stress_presets[STRESS_NOISY_TINY];
    const float radius = stress_cut_px(p, DEFAULT_SHORT_PX);
    const int widest = (int)ceilf(radius);
    const int narrowest = (int)floorf(radius * cosf((MATH_PI / 4.0F) - (MATH_PI / (float)p->cuts)));
    r3d_span_small_fill_t gate;
    r3d_span_small_fill_resolve(&gate, SMALL_FILL_FAST);
    TEST_ASSERT_GREATER_THAN_INT(R3D_SPAN_SMALL_MAX_SIDE, narrowest);
    TEST_ASSERT_LESS_OR_EQUAL_INT(gate.ceiling, widest);
    fixture_begin(p, 1);
    r3d_mesh_source_t source;
    TEST_ASSERT_TRUE(stress_source(p, 0, &f.at[0], &source));
    for (int t = 0; t < source.triangle_count; t++) {
        for (int side = narrowest; side <= widest; side++) {
            TEST_ASSERT_GREATER_THAN_INT(gate.spread[side], corner_spread(&source, t));
        }
    }
    release();
}

/* Every mix copy alternates uniform and stepped triangles. The scene builds
 * the copies' meshes from its own arena, which run_stress_perf_suite draws. */
static void
test_mixed_copies_split_colour_modes(void) {
    for (int copy = 0; copy < STRESS_MIX_LEVELS; copy++) {
        const stress_params_t p = stress_copy_params(&stress_presets[STRESS_MIX], copy);
        fixture_begin(&p, 1);
        r3d_mesh_source_t source;
        TEST_ASSERT_TRUE(stress_source(&p, 0, &f.at[0], &source));
        int uniform = 0;
        for (int t = 0; t < source.triangle_count; t++) {
            const uint16_t* tri = source.triangles[t];
            uniform += memcmp(source.colors[tri[0]], source.colors[tri[1]], sizeof source.colors[0]) == 0
                       && memcmp(source.colors[tri[0]], source.colors[tri[2]], sizeof source.colors[0]) == 0;
        }
        TEST_ASSERT_EQUAL_INT(source.triangle_count / STRESS_MIX_UNIFORM_PERIOD, uniform);
        release();
    }
}

static void
test_uniform_presets_have_equal_corner_colours_and_large_coverage(void) {
    const stress_preset_t presets[] = {STRESS_UNIFORM_MID, STRESS_UNIFORM_FULL};
    for (int i = 0; i < (int)(sizeof presets / sizeof presets[0]); i++) {
        const stress_params_t* p = &stress_presets[presets[i]];
        fixture_begin(p, 1);
        r3d_mesh_source_t source;
        TEST_ASSERT_TRUE(stress_source(p, 0, &f.at[0], &source));
        for (int t = 0; t < source.triangle_count; t++) {
            TEST_ASSERT_EQUAL_INT(0, corner_spread(&source, t));
        }
        TEST_ASSERT_EQUAL_INT(1, p->copies);
        TEST_ASSERT_EQUAL_INT(STRESS_LAYOUT_STACK, p->layout);
        TEST_ASSERT_GREATER_THAN_FLOAT((float)SMALL_FILL_CEILING_MAX, stress_cut_px(p, DEFAULT_SHORT_PX));
        release();
    }
    TEST_ASSERT_GREATER_THAN_INT(stress_presets[STRESS_UNIFORM_MID].coverage_percent,
                                 stress_presets[STRESS_UNIFORM_FULL].coverage_percent);
}

static void
counted_fixture(const stress_params_t* p) {
    mesh_fixture(p);
    f.projected = memory_alloc(sizeof *f.projected * (size_t)f.mesh.mesh.vertex_count, MEMORY_PSRAM);
    f.clusters = memory_alloc(sizeof *f.clusters * (size_t)f.mesh.mesh.cluster_count, MEMORY_PSRAM);
    TEST_ASSERT_NOT_NULL(f.projected);
    TEST_ASSERT_NOT_NULL(f.clusters);
    f.walk = memory_alloc(sizeof *f.walk, MEMORY_PSRAM);
    TEST_ASSERT_NOT_NULL(f.walk);
}

static r3d_pipeline_counts_t
count_copies(const stress_params_t* p, const render_view_t* view) {
    r3d_pipeline_counts_t counts = {0};
    for (int copy = 0; copy < p->copies; copy++) {
        transformf_t place = stress_copy_place(p, copy, framing);
        const mat4f_t model = transformf_matrix(&place);
        r3d_lens_t lens;
        r3d_lens_init(&lens, view, STRESS_TICKS_PER_UNIT);
        r3d_lens_place(&lens, &model, STRESS_TICKS_PER_UNIT);
        const int kept = r3d_pipeline_cull_counted(&f.mesh.mesh, &lens, NULL, NULL, f.clusters, f.walk, &counts);
        r3d_pipeline_transform(&f.mesh.mesh, &lens, f.clusters, kept, f.projected, NULL, false);
        r3d_pipeline_count_triangles(&f.mesh.mesh, &lens, f.clusters, kept, f.projected, &counts, NULL);
    }
    return counts;
}

static void
test_card_has_holes_colour_steps_and_scene_size_bins(void) {
    const stress_params_t* p = &stress_presets[STRESS_CARD];
    counted_fixture(p);
    TEST_ASSERT_LESS_THAN_INT(2 * p->cuts * p->cuts, stress_triangle_count(p));
    r3d_mesh_source_t source;
    TEST_ASSERT_TRUE(stress_source(p, 0, &f.at[0], &source));
    int stepped = 0;
    for (int t = 0; t < source.triangle_count; t++) {
        stepped += corner_spread(&source, t) > SMALL_FILL_GATE_FAST;
    }
    TEST_ASSERT_GREATER_THAN_INT(source.triangle_count / 2, stepped);
    const transformf_t pose = transformf_looking((vec3f_t){0, 0, framing.distance}, vec3f_back(), vec3f_unit_y());
    const render_view_t view = render_view_make(
        &pose, framing.half_fov_short_tan, TEST_NEAR_Z,
        (viewport_t){DEFAULT_SHORT_PX, GFX_HEIGHT * LAB_SCALE_UNIT / LAB_SCALE_DEFAULT, DISPLAY_PORTRAIT});
    const r3d_pipeline_counts_t counts = count_copies(p, &view);
    for (int bin = 0; bin < R3D_SIZES_BINS; bin++) {
        TEST_ASSERT_GREATER_THAN_INT(0, counts.triangles_sized[R3D_SIZES_SHADED][bin]);
    }
    release();
}

static void
camera_fixture(const stress_params_t* p) {
    counted_fixture(p);
    f.pack = asset_store_load(STRESS_SCENE);
    f.pack_loaded = !handle_is_none(f.pack);
    TEST_ASSERT_TRUE(f.pack_loaded);
    const asset_pack_t* pack = asset_store_loaded(f.pack);
    TEST_ASSERT_NOT_NULL(pack);
    const char* clip = strcmp(p->camera, STRESS_CAMERA) == 0 ? STRESS_ORBIT_CLIP : p->camera;
    anim_tracks_t tracks;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, anim_tracks_from_pack(pack, clip, &tracks, NULL));
    TEST_ASSERT_EQUAL_INT(ASSET_OK, anim_tracks_find_node(&tracks, name_hash(STRESS_CAMERA), &f.path));
    f.duration_ms = tracks.clip.duration_ms;
}

static r3d_pipeline_counts_t
count_pose(const stress_params_t* p, int pose_index, int quarter) {
    const uint32_t t_ms = stress_pose_ms(p, f.duration_ms, pose_index);
    const float seconds = (float)t_ms / STRESS_TEST_MS_PER_SECOND;
    const transformf_t pose = anim_transform_sample(&f.path, seconds);
    const render_view_t view =
        render_view_make(&pose, framing.half_fov_short_tan, TEST_NEAR_Z,
                         (viewport_t){DEFAULT_SHORT_PX, GFX_HEIGHT * LAB_SCALE_UNIT / LAB_SCALE_DEFAULT, quarter});
    return count_copies(p, &view);
}

static void
test_culled_fraction_sweeps_from_visible_to_mostly_off_frustum(void) {
    const stress_params_t* p = &stress_presets[STRESS_CULLED];
    camera_fixture(p);
    for (int quarter = 0; quarter < (int)LAB_PERF_QUARTER_COUNT; quarter++) {
        float low = 1.0F;
        float high = 0.0F;
        for (int i = 0; i < p->perf_poses; i++) {
            const r3d_pipeline_counts_t counts = count_pose(p, i, lab_perf_quarters[quarter].quarter);
            if (counts.clusters_tested == 0) {
                continue;
            }
            const float fraction = (float)counts.clusters_off_frustum / (float)counts.clusters_tested;
            low = fminf(low, fraction);
            high = fmaxf(high, fraction);
        }
        TEST_ASSERT_LESS_THAN_FLOAT(CULLED_SWEEP_MIN, low);
        TEST_ASSERT_GREATER_THAN_FLOAT(CULLED_SWEEP_MAX, high);
    }
    release();
}

static void
test_near_plane_sweeps_behind_and_clipped_triangles(void) {
    const stress_params_t* p = &stress_presets[STRESS_NEAR];
    camera_fixture(p);
    for (int quarter = 0; quarter < (int)LAB_PERF_QUARTER_COUNT; quarter++) {
        const r3d_pipeline_counts_t first = count_pose(p, 0, lab_perf_quarters[quarter].quarter);
        TEST_ASSERT_EQUAL_INT(0, first.triangles_behind);
        TEST_ASSERT_EQUAL_INT(0, first.triangles_clipped);
        int behind = 0;
        int clipped = 0;
        for (int i = 0; i < p->perf_poses; i++) {
            const r3d_pipeline_counts_t counts = count_pose(p, i, lab_perf_quarters[quarter].quarter);
            behind = counts.triangles_behind > behind ? counts.triangles_behind : behind;
            clipped = counts.triangles_clipped > clipped ? counts.triangles_clipped : clipped;
        }
        TEST_ASSERT_GREATER_OR_EQUAL_INT(NEAR_BEHIND_MIN, behind);
        TEST_ASSERT_GREATER_OR_EQUAL_INT(NEAR_CLIPPED_MIN, clipped);
    }
    release();
}

/* Foliage depth is sampled on this grid over the bush's unit square. */
#define FOLIAGE_SAMPLES    32
/* The cards overlap: where any covers a sample, this many on average. */
#define FOLIAGE_MEAN_DEPTH 2.0F
/* The mask keeps about 0.7 of a card: between these shares. */
#define FOLIAGE_KEPT_LEAST 0.6F
#define FOLIAGE_KEPT_MOST  0.8F

/* Whether (x, y) is inside triangle t of `src`, seen down z, either winding. */
static bool
covers(const r3d_mesh_source_t* src, int t, float x, float y) {
    const vec3f_t* p[3];
    for (int k = 0; k < 3; k++) {
        p[k] = &src->positions[src->triangles[t][k]];
    }
    float sign = 0.0F;
    for (int k = 0; k < 3; k++) {
        const vec3f_t* u = p[k];
        const vec3f_t* w = p[(k + 1) % 3];
        const float side = ((w->x - u->x) * (y - u->y)) - ((w->y - u->y) * (x - u->x));
        if (side * sign < 0.0F) {
            return false;
        }
        sign = side != 0.0F ? side : sign;
    }
    return true;
}

/* Each foliage preset's twin differs only by its surface, an INDEX4
 * texture for the MASK1 one: their draw costs differ by the mask alone. */
static void
test_foliage_presets_differ_from_their_twins_by_the_mask_alone(void) {
    const int pairs[][2] = {{STRESS_FOLIAGE_NEAR, STRESS_FOLIAGE_NEAR_OPAQUE},
                            {STRESS_FOLIAGE_FAR, STRESS_FOLIAGE_FAR_OPAQUE}};
    for (size_t i = 0; i < sizeof pairs / sizeof pairs[0]; i++) {
        stress_params_t masked = stress_presets[pairs[i][0]];
        TEST_ASSERT_EQUAL_INT(STRESS_SURFACE_MASKED, masked.surface);
        TEST_ASSERT_EQUAL_INT(STRESS_SHAPE_FOLIAGE, masked.shape);
        TEST_ASSERT_EQUAL_INT(STRESS_SURFACE_TEXTURED, stress_presets[pairs[i][1]].surface);
        masked.surface = stress_presets[pairs[i][1]].surface;
        TEST_ASSERT_EQUAL_MEMORY(&stress_presets[pairs[i][1]], &masked, sizeof masked);
    }
    /* Near cards fill more of the picture than far ones. */
    const int short_px = DEFAULT_SHORT_PX;
    TEST_ASSERT_GREATER_THAN_FLOAT(stress_cut_px(&stress_presets[STRESS_FOLIAGE_FAR], short_px),
                                   stress_cut_px(&stress_presets[STRESS_FOLIAGE_NEAR], short_px));
}

/* stress-textured-far is stress-textured's plane, many and small: the same
 * shape, surface and camera, its copies drawn smaller than the one plane. */
static void
test_the_textured_far_twin_differs_by_its_copies_and_size_alone(void) {
    const stress_params_t* near = &stress_presets[STRESS_TEXTURED];
    stress_params_t far = stress_presets[STRESS_TEXTURED_FAR];
    TEST_ASSERT_GREATER_THAN_INT(near->copies, far.copies);
    TEST_ASSERT_GREATER_THAN_FLOAT(stress_cut_px(&far, DEFAULT_SHORT_PX), stress_cut_px(near, DEFAULT_SHORT_PX));
    far.copies = near->copies;
    far.coverage_percent = near->coverage_percent;
    TEST_ASSERT_EQUAL_MEMORY(near, &far, sizeof far);
}

/* Cards of `source` over sample (sx, sy) of a FOLIAGE_SAMPLES grid on the unit square. */
static int
cards_over(const r3d_mesh_source_t* source, int sx, int sy) {
    const float x = (((float)sx + 0.5F) / FOLIAGE_SAMPLES) - 0.5F;
    const float y = (((float)sy + 0.5F) / FOLIAGE_SAMPLES) - 0.5F;
    int depth = 0;
    for (int t = 0; t < source->triangle_count; t++) {
        depth += covers(source, t, x, y) ? 1 : 0;
    }
    return depth;
}

/* The corners of the texture, `side` in UV units, that card `card`'s two
 * triangles reach, one bit each; every UV is at a corner. */
static int
card_corners(int card, int side) {
    int corners = 0;
    for (int t = 2 * card; t < (2 * card) + 2; t++) {
        for (int k = 0; k < 3; k++) {
            const int16_t* uv = f.mesh.uvs[f.mesh.mesh.triangles[t][k]];
            TEST_ASSERT_TRUE(uv[0] == 0 || uv[0] == side);
            TEST_ASSERT_TRUE(uv[1] == 0 || uv[1] == side);
            corners |= 1 << ((uv[0] != 0 ? 1 : 0) + (uv[1] != 0 ? 2 : 0));
        }
    }
    return corners;
}

/* A bush's cards overlap several deep, and each card's UVs span its
 * texture from corner to corner. */
static void
test_foliage_cards_overlap_and_span_their_texture_corner_to_corner(void) {
    const stress_params_t* p = &stress_presets[STRESS_FOLIAGE_NEAR];
    mesh_fixture(p);
    r3d_mesh_source_t source;
    TEST_ASSERT_TRUE(stress_source(p, 0, &f.at[0], &source));
    int covered = 0;
    int layers = 0;
    for (int sy = 0; sy < FOLIAGE_SAMPLES; sy++) {
        for (int sx = 0; sx < FOLIAGE_SAMPLES; sx++) {
            const int depth = cards_over(&source, sx, sy);
            covered += depth > 0 ? 1 : 0;
            layers += depth;
        }
    }
    TEST_ASSERT_GREATER_THAN_INT(0, covered);
    TEST_ASSERT_GREATER_OR_EQUAL_FLOAT(FOLIAGE_MEAN_DEPTH, (float)layers / (float)covered);

    /* Every cluster is textured on the source's UVs, and a card's two
     * triangles reach all four corners of its texture. */
    const int side = (1 << STRESS_MASK_SIZE_LOG2) << R3D_TEXTURE_UV_SHIFT;
    TEST_ASSERT_NOT_NULL(f.mesh.uvs);
    for (int card = 0; card < p->cuts; card++) {
        TEST_ASSERT_EQUAL_INT(0xF, card_corners(card, side));
    }
    release();
}

/* Kept texels of `t`'s level `level`, `side` texels a side. */
static int
kept_texels(const r3d_texture_t* t, int level, int side) {
    int kept = 0;
    for (int o = 0; o < side * side; o++) {
        kept += bits8_get(t->texels[level], (size_t)o) ? 1 : 0;
    }
    return kept;
}

/* `surface`'s generated mask, written into `ltex` and opened into `t`: a
 * MASK1 texture with every mip down to the format's smallest. */
static void
open_mask(stress_surface_t surface, uint8_t** ltex, r3d_texture_t** t) {
    const size_t bytes = stress_texture_bytes(surface);
    *ltex = memory_alloc(bytes, MEMORY_PSRAM);
    *t = memory_alloc(sizeof **t, MEMORY_PSRAM);
    TEST_ASSERT_NOT_NULL(*ltex);
    TEST_ASSERT_NOT_NULL(*t);
    stress_texture_write(surface, *ltex);
    const asset_view_t view = {*ltex, (uint32_t)bytes};
    TEST_ASSERT_EQUAL(ASSET_OK, r3d_texture_from_asset(&view, *t));
    TEST_ASSERT_EQUAL_UINT8(R3D_TEXTURE_MASK1, (*t)->format);
    TEST_ASSERT_EQUAL_INT(STRESS_MASK_SIZE_LOG2 - R3D_TEXTURE_MASK1_SIZE_LOG2_MIN + 1, (*t)->levels);
}

static void
test_foliage_mask_opens_as_mask1_and_keeps_about_0_7_of_a_card(void) {
    uint8_t* ltex = NULL;
    r3d_texture_t* t = NULL;
    open_mask(STRESS_SURFACE_MASKED, &ltex, &t);
    const int side = 1 << STRESS_MASK_SIZE_LOG2;
    const float share = (float)kept_texels(t, 0, side) / (float)(side * side);
    TEST_ASSERT_GREATER_THAN_FLOAT(FOLIAGE_KEPT_LEAST, share);
    TEST_ASSERT_LESS_THAN_FLOAT(FOLIAGE_KEPT_MOST, share);
    for (int l = 1; l < t->levels; l++) {
        const int s = side >> l;
        TEST_ASSERT_FLOAT_WITHIN(0.5F, share * (float)(s * s), (float)kept_texels(t, l, s));
    }
    memory_free(t);
    memory_free(ltex);
}

/* Float rounding of the twin's quad corners, in texels of area. */
#define TEST_RAILING_AREA_TEXELS 0.01F

/* The railing card spans its mask once, and its bars twin's quads cover
 * exactly the texels the mask keeps: the twin is the card as geometry. */
static void
test_railing_card_spans_its_mask_and_its_bars_cover_the_kept_texels(void) {
    uint8_t* ltex = NULL;
    r3d_texture_t* t = NULL;
    open_mask(STRESS_SURFACE_RAILING, &ltex, &t);
    const int side = 1 << STRESS_MASK_SIZE_LOG2;
    const int kept = kept_texels(t, 0, side);
    memory_free(t);
    memory_free(ltex);

    const stress_preset_t pairs[][2] = {{STRESS_RAILING_NEAR, STRESS_RAILING_NEAR_BARS},
                                        {STRESS_RAILING_FAR, STRESS_RAILING_FAR_BARS}};
    for (size_t pair = 0; pair < sizeof pairs / sizeof pairs[0]; pair++) {
        const stress_params_t* plane = &stress_presets[pairs[pair][0]];
        const stress_params_t* twin = &stress_presets[pairs[pair][1]];
        TEST_ASSERT_EQUAL_INT(STRESS_SURFACE_RAILING, plane->surface);
        TEST_ASSERT_TRUE(plane->hold_camera && twin->hold_camera);
        TEST_ASSERT_EQUAL_STRING(plane->camera, twin->camera);
        TEST_ASSERT_EQUAL_INT(plane->perf_poses, twin->perf_poses);
        TEST_ASSERT_EQUAL_INT(plane->copies, twin->copies);
        for (int copy = 0; copy < plane->copies; copy++) {
            const transformf_t a = stress_copy_place(plane, copy, framing);
            const transformf_t b = stress_copy_place(twin, copy, framing);
            const mat4f_t card_model = transformf_compute_matrix(&a);
            const mat4f_t bars_model = transformf_compute_matrix(&b);
            TEST_ASSERT_EQUAL_MEMORY(card_model.m, bars_model.m, sizeof card_model.m);
        }

        r3d_mesh_source_t card;
        TEST_ASSERT_TRUE(fixture_begin(plane, 1));
        TEST_ASSERT_TRUE(stress_source(plane, 0, &f.at[0], &card));
        int low = INT32_MAX;
        int high = INT32_MIN;
        for (int v = 0; v < card.vertex_count; v++) {
            for (int axis = 0; axis < 2; axis++) {
                low = mathi_min(low, f.at[0].uvs[v][axis]);
                high = mathi_max(high, f.at[0].uvs[v][axis]);
            }
        }
        TEST_ASSERT_EQUAL_INT(0, low);
        TEST_ASSERT_EQUAL_INT(side << R3D_TEXTURE_UV_SHIFT, high);
        release();

        r3d_mesh_source_t bars;
        TEST_ASSERT_TRUE(fixture_begin(twin, 1));
        TEST_ASSERT_TRUE(stress_source(twin, 0, &f.at[0], &bars));
        float area = 0.0F;
        for (int i = 0; i < bars.triangle_count; i++) {
            const vec3f_t a = bars.positions[bars.triangles[i][0]];
            const vec3f_t b = bars.positions[bars.triangles[i][1]];
            const vec3f_t c = bars.positions[bars.triangles[i][2]];
            area += 0.5F * fabsf(((b.x - a.x) * (c.y - a.y)) - ((c.x - a.x) * (b.y - a.y)));
        }
        TEST_ASSERT_FLOAT_WITHIN(TEST_RAILING_AREA_TEXELS, (float)kept, area * (float)(side * side));
        release();
    }
}

#define TEST_BUTTERFLY_PARTS 3
#define TEST_TIP_X           0.035F
#define TEST_TIP_Z           (22.0F * TEST_TIP_X / 58.0F)
#define TEST_ANGLE           0.5F
#define TEST_TOLERANCE       0.000001F
#define TEST_WIDTH           96
#define TEST_HEIGHT          96
#define TEST_CAMERA_TIME_MS  1300
#define TEST_BODY_SCALE      100.0F
static uint16_t* pixels;
static uint16_t* held;
static memory_take_fn butterfly_take;

static void
butterfly_fixture_end(void) {
    scene_unload_all();
    (void)scene_set_take(butterfly_take);
    free(pixels);
    free(held);
    pixels = NULL;
    held = NULL;
}

static entity_t
butterfly_fixture(void) {
    scene_unload_all();
    butterfly_take = scene_set_take(NULL);
    suite_set_test_cleanup(butterfly_fixture_end);
    const entity_t root = scene_load(STRESS_BUTTERFLY_SCENE);
    TEST_ASSERT_EQUAL_INT(PENDING_READY, scene_state(root));
    return root;
}

static entity_t
butterfly_body(entity_t root, int index) {
    char name[ASSET_NAME_MAX];
    TEST_ASSERT_TRUE(snprintf(name, sizeof name, "slot_%02d", index) >= 0);
    return entity_find(root, name_hash(name));
}

static void
test_hinged_presets_match_pack_capacity_and_plane_metrics(void) {
    const entity_t root = butterfly_fixture();
    int capacity = 0;
    while (!handle_is_none(butterfly_body(root, capacity))) {
        capacity++;
    }
    const stress_preset_t presets[] = {STRESS_BUTTERFLIES, STRESS_FEW_BUTTERFLIES};
    for (size_t i = 0; i < sizeof presets / sizeof presets[0]; i++) {
        const stress_params_t* p = &stress_presets[presets[i]];
        TEST_ASSERT_TRUE(stress_baked(p));
        TEST_ASSERT_EQUAL_STRING(STRESS_BUTTERFLY_SCENE, p->scene);
        TEST_ASSERT_LESS_OR_EQUAL_INT(capacity, p->copies);
        TEST_ASSERT_EQUAL_INT(STRESS_SHAPE_PLANE, p->shape);
        TEST_ASSERT_EQUAL_INT(4, stress_vertex_count(p));
        TEST_ASSERT_EQUAL_INT(2, stress_triangle_count(p));
        const float rows = ceilf(sqrtf((float)p->copies));
        const float expected = (float)DEFAULT_SHORT_PX * (float)p->coverage_percent / (100.0F * rows) * 0.7F;
        TEST_ASSERT_FLOAT_WITHIN(TEST_TOLERANCE, expected, stress_cut_px(p, DEFAULT_SHORT_PX));
    }
    release();
}

static void
test_butterfly_pool_has_parented_wings(void) {
    const entity_t root = butterfly_fixture();
    int parts = 0;
    for (entity_t e = entity_next(root, ENTITY_NONE); !handle_is_none(e); e = entity_next(root, e)) {
        parts += renderer_mesh(e) != NULL;
    }
    TEST_ASSERT_EQUAL_INT(STRESS_BUTTERFLY_COPIES * TEST_BUTTERFLY_PARTS, parts);
    for (int i = 0; i < STRESS_BUTTERFLY_COPIES; i++) {
        const entity_t body = butterfly_body(root, i);
        TEST_ASSERT_FALSE(handle_is_none(body));
        int children = 0;
        TEST_ASSERT_NOT_NULL(renderer_mesh(body));
        int triangles = renderer_mesh(body)->triangle_count;
        for (entity_t e = entity_next(root, ENTITY_NONE); !handle_is_none(e); e = entity_next(root, e)) {
            if (handle_equal(entity_parent(e), body)) {
                children++;
                TEST_ASSERT_NOT_NULL(renderer_mesh(e));
                triangles += renderer_mesh(e)->triangle_count;
            }
        }
        TEST_ASSERT_EQUAL_INT(TEST_BUTTERFLY_PARTS - 1, children);
        TEST_ASSERT_GREATER_THAN_INT(0, triangles);
    }
    release();
}

/* Rim x coordinates identify the traced leading edge and hindwing independently of vertex order. */
#define TEST_LEADING_INNER_X 0.009051724F
#define TEST_LEADING_OUTER_X 0.031982759F
#define TEST_HIND_INNER_X    0.001810345F
#define TEST_HIND_OUTER_X    0.018103448F
#define TEST_RIM_POINTS      2

static void
test_wing_leading_edge_is_forward_in_body_frame(void) {
    const entity_t root = butterfly_fixture();
    const entity_t wings[] = {entity_find(root, name_hash("slot_00_wing_l")),
                              entity_find(root, name_hash("slot_00_wing_r"))};
    for (size_t side = 0; side < sizeof wings / sizeof wings[0]; side++) {
        const r3d_lit_mesh_t* mesh = renderer_mesh(wings[side]);
        TEST_ASSERT_NOT_NULL(mesh);
        const transformf_t rest = transform_local(wings[side]);
        float leading = FLT_MAX;
        float hind = -FLT_MAX;
        int leading_points = 0;
        int hind_points = 0;
        const float tick = 1.0F / (float)mesh->position_scale;
        for (int v = 0; v < mesh->vertex_count; v++) {
            const vec3f_t point = {(float)mesh->positions[v][0] * tick, (float)mesh->positions[v][1] * tick,
                                   (float)mesh->positions[v][2] * tick};
            const float x = fabsf(point.x);
            const vec3f_t in_body = vec3f_add(rest.position, quatf_rotate(rest.rotation, point));
            const float forward = vec3f_dot(in_body, vec3f_up());
            if (fabsf(x - TEST_LEADING_INNER_X) <= tick || fabsf(x - TEST_LEADING_OUTER_X) <= tick) {
                leading = fminf(leading, forward);
                leading_points++;
            }
            if (fabsf(x - TEST_HIND_INNER_X) <= tick || fabsf(x - TEST_HIND_OUTER_X) <= tick) {
                hind = fmaxf(hind, forward);
                hind_points++;
            }
        }
        TEST_ASSERT_EQUAL_INT(TEST_RIM_POINTS, leading_points);
        TEST_ASSERT_EQUAL_INT(TEST_RIM_POINTS, hind_points);
        TEST_ASSERT_GREATER_THAN_FLOAT_MESSAGE(hind, leading, "forewing leading edge must face body forward");
    }
    release();
}

static vec3f_t
butterfly_tip(entity_t wing) {
    const transformf_t world = transform_world(wing);
    return vec3f_add(world.position, quatf_rotate(world.rotation, (vec3f_t){-(world.scale.x * TEST_TIP_X),
                                                                            (world.scale.y * TEST_TIP_Z), 0.0F}));
}

static void
pose_wing(entity_t wing, const transformf_t* rest, vec3f_t axis, float angle) {
    const hinge_t hinge = {.rest = *rest, .axis = axis, .min = -STRESS_FLAP_LIMIT, .max = STRESS_FLAP_LIMIT};
    transform_set_local(wing, hinge_pose(&hinge, angle));
}

/* Keep per-angle transform temporaries out of the fixture's stack frame. */
static __attribute__((noinline)) void
check_butterfly_hinge_angle(entity_t left, entity_t right, const transformf_t* rests, float angle) {
    pose_wing(left, &rests[0], vec3f_up(), angle);
    pose_wing(right, &rests[1], vec3f_down(), angle);
    const vec3f_t l = butterfly_tip(left);
    const vec3f_t r = butterfly_tip(right);
    angle = mathf_clamp(angle, -STRESS_FLAP_LIMIT, STRESS_FLAP_LIMIT);
    TEST_ASSERT_FLOAT_WITHIN(TEST_TOLERANCE, -TEST_TIP_X * cosf(angle), l.x);
    TEST_ASSERT_FLOAT_WITHIN(TEST_TOLERANCE, TEST_TIP_X * sinf(angle), l.z);
    TEST_ASSERT_FLOAT_WITHIN(TEST_TOLERANCE, TEST_TIP_Z, l.y);
    TEST_ASSERT_FLOAT_WITHIN(TEST_TOLERANCE, -l.x, r.x);
    TEST_ASSERT_FLOAT_WITHIN(TEST_TOLERANCE, l.y, r.y);
    if (angle > 0.0F) {
        TEST_ASSERT_GREATER_THAN_FLOAT(0.0F, l.z);
        TEST_ASSERT_GREATER_THAN_FLOAT(0.0F, r.z);
    }
}

static void
test_hinge_angles_raise_mirrored_tips_within_shipped_limits(void) {
    const entity_t root = butterfly_fixture();
    const entity_t left = entity_find(root, name_hash("slot_00_wing_l"));
    const entity_t right = entity_find(root, name_hash("slot_00_wing_r"));
    const transformf_t rests[] = {transform_local(left), transform_local(right)};
    const float angles[] = {0.0F, TEST_ANGLE, -TEST_ANGLE, 2.0F * STRESS_FLAP_LIMIT, -2.0F * STRESS_FLAP_LIMIT};
    for (size_t i = 0; i < sizeof angles / sizeof angles[0]; i++) {
        check_butterfly_hinge_angle(left, right, rests, angles[i]);
    }
    release();
}

static void
test_two_seeks_and_flap_renders_at_same_time_match_bytes(void) {
    const entity_t root = butterfly_fixture();
    for (int i = 1; i < STRESS_BUTTERFLY_COPIES; i++) {
        entity_set_enabled(butterfly_body(root, i), false);
    }
    const entity_t camera = entity_find(root, name_hash("camera"));
    TEST_ASSERT_TRUE(camera_activate(camera));
    const entity_t wings[] = {entity_find(root, name_hash("slot_00_wing_l")),
                              entity_find(root, name_hash("slot_00_wing_r"))};
    transformf_t* const rests = malloc(sizeof wings / sizeof wings[0] * sizeof *rests);
    TEST_ASSERT_NOT_NULL(rests);
    rests[0] = transform_local(wings[0]);
    rests[1] = transform_local(wings[1]);
    transformf_t body = transformf_identity();
    transformf_set_scale(&body, (vec3f_t){TEST_BODY_SCALE, TEST_BODY_SCALE, TEST_BODY_SCALE});
    transformf_set_rotation(&body, quatf_from_axis_angle(vec3f_unit_y(), MATH_PI));
    transform_set_local(butterfly_body(root, 0), body);
    const size_t bytes = sizeof *pixels * TEST_WIDTH * TEST_HEIGHT;
    pixels = malloc(bytes);
    held = malloc(bytes);
    TEST_ASSERT_NOT_NULL(pixels);
    TEST_ASSERT_NOT_NULL(held);
    const scene_target_t target = {pixels, TEST_WIDTH, TEST_HEIGHT, NULL, NULL};
    for (int render = 0; render < 2; render++) {
        TEST_ASSERT_GREATER_THAN_UINT32(0, director_duration_ms(camera));
        director_seek(camera, TEST_CAMERA_TIME_MS);
        const float angle = TEST_ANGLE;
        pose_wing(wings[0], &rests[0], vec3f_up(), angle);
        pose_wing(wings[1], &rests[1], vec3f_down(), angle);
        (void)scene_compose(0, 0, &target);
        if (render == 0) {
            memcpy(held, pixels, bytes);
        } else {
            TEST_ASSERT_EQUAL_MEMORY(held, pixels, bytes);
        }
    }
    bool visible = false;
    for (int i = 1; i < TEST_WIDTH * TEST_HEIGHT; i++) {
        visible = visible || pixels[i] != pixels[0];
    }
    TEST_ASSERT_TRUE_MESSAGE(visible, "the deterministic frame must contain the butterfly");
    free(rests);
    release();
}

static void
test_contact_blob_preset_is_static_floor_work(void) {
    bool found = false;
    for (int i = 0; i < STRESS_PRESET_COUNT; i++) {
        const stress_params_t* p = &stress_presets[i];
        if (p->surface == STRESS_SURFACE_CONTACT_BLOBS) {
            found = true;
            TEST_ASSERT_EQUAL_INT(STRESS_CONTACT_BLOB_COPIES, p->copies);
            TEST_ASSERT_FALSE(stress_skinned(p));
            TEST_ASSERT_FALSE(stress_per_frame(p));
            TEST_ASSERT_EQUAL_INT(STRESS_SHAPE_PLANE, p->shape);
            TEST_ASSERT_GREATER_THAN_INT(STRESS_SKINNED_COPIES, p->copies);
        }
    }
    TEST_ASSERT_TRUE(found);
}

/* Curves: the set an LCRV entry would carry, so r3d_curve_set_from_asset()
 * takes it whole; on the plane and toward the camera; and at the default
 * size some ribbons under R3D_CURVE_MIN_WIDTH_PX, which fade, and some over. */
static void
test_curves_are_a_whole_set_near_and_far_faded_and_opaque(void) {
    const stress_params_t* p = &stress_presets[STRESS_CURVES];
    TEST_ASSERT_TRUE(stress_draws_curves(p));
    const size_t bytes = R3D_CURVE_HEADER_SIZE + stress_curve_bytes(p);
    uint8_t* entry = calloc(1, bytes);
    TEST_ASSERT_NOT_NULL(entry);
    const r3d_curve_set_t made = stress_curves(p, entry + R3D_CURVE_HEADER_SIZE);
    TEST_ASSERT_EQUAL_INT(STRESS_CURVE_COUNT, made.curve_count);
    test_pack_put16(entry + R3D_CURVE_AT_COUNT, STRESS_CURVE_COUNT);
    test_pack_put16(entry + R3D_CURVE_AT_KNOT_COUNT, STRESS_CURVE_COUNT * STRESS_CURVE_KNOTS);
    test_pack_put16(entry + R3D_CURVE_AT_VERSION, R3D_CURVE_VERSION);
    r3d_curve_set_t read;
    TEST_ASSERT_EQUAL_INT(ASSET_OK, r3d_curve_set_from_asset((asset_view_t){entry, (uint32_t)bytes}, &read));
    const float px_per_tick = stress_cut_px(p, DEFAULT_SHORT_PX) * (float)p->cuts / (float)STRESS_TICKS_PER_UNIT;
    int z_lo = INT16_MAX;
    int z_hi = INT16_MIN;
    float width_lo = FLT_MAX;
    float width_hi = 0.0F;
    for (int k = 0; k < STRESS_CURVE_COUNT * STRESS_CURVE_KNOTS; k++) {
        const r3d_curve_knot_t* knot = &read.knots[k];
        z_lo = z_lo < knot->z ? z_lo : knot->z;
        z_hi = z_hi > knot->z ? z_hi : knot->z;
        width_lo = fminf(width_lo, 2.0F * (float)knot->radius * px_per_tick);
        width_hi = fmaxf(width_hi, 2.0F * (float)knot->radius * px_per_tick);
    }
    free(entry);
    TEST_ASSERT_GREATER_THAN_INT(0, z_lo);
    TEST_ASSERT_GREATER_THAN_INT(STRESS_TICKS_PER_UNIT / 4, z_hi);
    TEST_ASSERT_LESS_THAN_FLOAT(R3D_CURVE_MIN_WIDTH_PX, width_lo);
    TEST_ASSERT_GREATER_THAN_FLOAT(R3D_CURVE_MIN_WIDTH_PX, width_hi);
}

#define STRESS_CURVE_TEST_ROW(id_, key_, surface_) [STRESS_##id_] = (key_),

static const stress_params_t*
curve_preset_named(const char* key) {
    static const char* const keys[] = {STRESS_PRESETS(STRESS_CURVE_TEST_ROW)};
    for (int i = 0; i < STRESS_PRESET_COUNT; i++) {
        if (strcmp(keys[i], key) == 0) {
            return &stress_presets[i];
        }
    }
    return NULL;
}

#define CURVE_WIDTH_TOLERANCE    0.06F
#define CURVE_FAR_AREA_SHARE     (1.0F / 8.0F)
#define CURVE_DISTANT_AREA_SHARE (1.0F / 64.0F)
#define CURVE_AREA_TOLERANCE     0.005F
#define CURVE_TEST_KNOTS         3

typedef struct {
    const char* key;
    int curves, copies, coverage;
    stress_layout_t layout;
    float width_px;
    int offscreen;
    float area_share;
} curve_workload_t;

static void
check_curve_carriers(const stress_params_t* p, transformf_t place) {
    int carriers = 0;
    for (int copy = 0; copy < p->copies; copy++) {
        carriers += stress_copy_mesh(p, copy) == 0 ? 1 : 0;
        if (copy > 0) {
            TEST_ASSERT_TRUE(stress_copy_place(p, copy, framing).position.z < place.position.z);
        }
    }
    TEST_ASSERT_TRUE(carriers == 1);
}

static void
check_curve_knots(const stress_params_t* p, r3d_curve_set_t set, transformf_t place, const curve_workload_t* expected) {
    int offscreen = 0;
    for (int c = 0; c < set.curve_count; c++) {
        const r3d_curve_t* row = &set.curves[c];
        const r3d_curve_knot_t* knots = &set.knots[row->first];
        TEST_ASSERT_TRUE(row->count == CURVE_TEST_KNOTS && row->first == c * CURVE_TEST_KNOTS);
        TEST_ASSERT_TRUE(knots[1].y < knots[0].y && knots[1].y < knots[2].y);
        const float unit = place.scale.x / STRESS_TICKS_PER_UNIT;
        const float depth = framing.distance - place.position.z - (unit * (float)knots[1].z);
        const float half_view = framing.half_fov_short_tan * depth;
        const float width = (float)knots[1].radius * unit * DEFAULT_SHORT_PX / half_view;
        TEST_ASSERT_TRUE(fabsf(width - expected->width_px) < CURVE_WIDTH_TOLERANCE);
        offscreen += (unit * (float)row->lo[0]) > half_view || (unit * (float)row->hi[0]) < -half_view
                     || (unit * (float)row->lo[1]) > half_view || (unit * (float)row->hi[1]) < -half_view;
    }
    TEST_ASSERT_TRUE(offscreen == expected->offscreen);
    if (p == &stress_presets[STRESS_CURVE_DEPTH_FIT]) {
        TEST_ASSERT_TRUE(set.curves[0].hi[2] < -(STRESS_TICKS_PER_UNIT / 2));
    }
}

static void
test_curve_presets_build_their_target_workloads(void) {
    static const curve_workload_t expected[] = {
        {"curve-cables", 300, 1, 80, STRESS_LAYOUT_WALL, 2.0F, 0, 0.0F},
        {"curve-hairs", 300, 1, 80, STRESS_LAYOUT_WALL, 0.5F, 0, 0.0F},
        {"curve-far", 300, 1, 80, STRESS_LAYOUT_WALL, 2.0F * 0.35355339F, 0, CURVE_FAR_AREA_SHARE},
        {"curve-distant", 300, 1, 80, STRESS_LAYOUT_WALL, 2.0F / 8.0F, 0, CURVE_DISTANT_AREA_SHARE},
        {"curve-instances", 300, 64, 60, STRESS_LAYOUT_WALL, 2.0F, 0, 0.0F},
        {"curve-depth-fit", 32, 1, 90, STRESS_LAYOUT_STACK, 1.0F, 0, 0.0F},
        {"curve-offscreen", 300, 1, 300, STRESS_LAYOUT_WALL, 2.0F, 225, 0.0F},
    };

    const stress_params_t* cables = curve_preset_named(expected[0].key);
    TEST_ASSERT_NOT_NULL_MESSAGE(cables, expected[0].key);
    const size_t cable_bytes = stress_curve_bytes(cables);
    void* cable_block = memory_alloc(cable_bytes, MEMORY_PSRAM);
    TEST_ASSERT_NOT_NULL_MESSAGE(cable_block, expected[0].key);
    (void)stress_curves(cables, cable_block);
    const transformf_t cable_place = stress_copy_place(cables, 0, framing);
    for (size_t i = 0; i < sizeof expected / sizeof expected[0]; i++) {
        const stress_params_t* p = curve_preset_named(expected[i].key);
        TEST_ASSERT_NOT_NULL_MESSAGE(p, expected[i].key);
        TEST_ASSERT_TRUE(stress_draws_curves(p));
        TEST_ASSERT_TRUE(p->copies == expected[i].copies);
        TEST_ASSERT_TRUE(p->coverage_percent == expected[i].coverage);
        TEST_ASSERT_TRUE(p->layout == expected[i].layout);
        TEST_ASSERT_TRUE(p->shape == STRESS_SHAPE_PLANE);
        TEST_ASSERT_TRUE(p->hold_camera);
        TEST_ASSERT_TRUE(stress_pose_ms(p, 1000, 0) == 0);

        const transformf_t place = stress_copy_place(p, 0, framing);
        check_curve_carriers(p, place);

        void* block = memory_alloc(stress_curve_bytes(p), MEMORY_PSRAM);
        TEST_ASSERT_NOT_NULL_MESSAGE(block, expected[i].key);
        const r3d_curve_set_t set = stress_curves(p, block);
        TEST_ASSERT_TRUE(set.curve_count == expected[i].curves);
        check_curve_knots(p, set, place, &expected[i]);
        if (expected[i].area_share > 0.0F) {
            TEST_ASSERT_TRUE(place.scale.x == cable_place.scale.x);
            TEST_ASSERT_TRUE(place.position.z < cable_place.position.z);
            TEST_ASSERT_TRUE(stress_curve_bytes(p) == cable_bytes);
            TEST_ASSERT_TRUE(memcmp(cable_block, block, cable_bytes) == 0);
            const float ratio = stress_cut_px(p, DEFAULT_SHORT_PX) / stress_cut_px(cables, DEFAULT_SHORT_PX);
            TEST_ASSERT_TRUE(fabsf((ratio * ratio) - expected[i].area_share) < CURVE_AREA_TOLERANCE);
        }
        memory_free(block);
    }
    memory_free(cable_block);
}

static void
run_stress_mask_suite(void) {
    RUN_TEST(test_foliage_mask_opens_as_mask1_and_keeps_about_0_7_of_a_card);
    RUN_TEST(test_railing_card_spans_its_mask_and_its_bars_cover_the_kept_texels);
}

SUITE_REGISTER(run_stress_mask_suite);

static void
run_stress_curve_suite(void) {
    RUN_TEST(test_curve_presets_build_their_target_workloads);
}

SUITE_REGISTER(run_stress_curve_suite);

void
run_stress_preset_suite(void) {
    RUN_TEST(test_contact_blob_preset_is_static_floor_work);
    RUN_TEST(test_hinged_presets_match_pack_capacity_and_plane_metrics);
    RUN_TEST(test_wing_leading_edge_is_forward_in_body_frame);
    RUN_TEST(test_butterfly_pool_has_parented_wings);
    RUN_TEST(test_hinge_angles_raise_mirrored_tips_within_shipped_limits);
    RUN_TEST(test_two_seeks_and_flap_renders_at_same_time_match_bytes);
    RUN_TEST(test_culled_fraction_sweeps_from_visible_to_mostly_off_frustum);
    RUN_TEST(test_near_plane_sweeps_behind_and_clipped_triangles);
    RUN_TEST(test_card_has_holes_colour_steps_and_scene_size_bins);
    RUN_TEST(test_uniform_presets_have_equal_corner_colours_and_large_coverage);
    RUN_TEST(test_mixed_copies_split_colour_modes);
    RUN_TEST(test_settle_holds_a_textured_small_triangle_scene_with_partial_redraw);
    RUN_TEST(test_every_preset_has_its_row);
    RUN_TEST(test_every_preset_mesh_is_whole_and_repeats);
    RUN_TEST(test_every_preset_mesh_fits_a_dynamic_mesh);
    RUN_TEST(test_a_per_frame_mesh_fits_all_through_its_wave);
    RUN_TEST(test_only_a_per_frame_preset_moves);
    RUN_TEST(test_every_layout_scales_with_its_framing);
    RUN_TEST(test_a_ragged_wall_keeps_copies_apart);
    RUN_TEST(test_open_has_nothing_to_hide_or_cull);
    RUN_TEST(test_stack_puts_every_copy_behind_the_last);
    RUN_TEST(test_tiny_copies_are_many_and_drawn_flat);
    RUN_TEST(test_big_tris_are_past_every_small_fill);
    RUN_TEST(test_two_sided_is_a_closed_shape_drawn_from_both_sides);
    RUN_TEST(test_noisy_tiny_slivers_are_gated_and_fail_the_gate);
    RUN_TEST(test_foliage_presets_differ_from_their_twins_by_the_mask_alone);
    RUN_TEST(test_the_textured_far_twin_differs_by_its_copies_and_size_alone);
    RUN_TEST(test_foliage_cards_overlap_and_span_their_texture_corner_to_corner);
    RUN_TEST(test_curves_are_a_whole_set_near_and_far_faded_and_opaque);
}

SUITE_REGISTER(run_stress_preset_suite);

SUITE_READS(run_stress_preset_suite, STRESS_SCENE, STRESS_BUTTERFLY_SCENE);
