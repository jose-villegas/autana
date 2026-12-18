#include "apps/render_lab/stress/stress_preset.h"

#include <math.h>
#include <stddef.h>
#include <string.h>

#include "apps/render_lab/stress/stress_mask_generated.h"
#include "collections/bytes_write.h"
#include "core/tune.h"
#include "gfx/gfx.h"
#include "image/pixel/rgb565.h"
#include "lab/lab_view.h"
#include "math/geometry/primitive_mesh.h"
#include "math/scalar/math_const.h"
#include "math/scalar/mathi.h"
#include "math/scalar/rng.h"
#include "render/render_view.h"
#include "render/settings/render_settings.h"

/* Each preset's surface, as STRESS_PRESETS names it. */
#define STRESS_PRESET_SURFACE(id_, key_, surface_) STRESS_##id_##_SURFACE = STRESS_SURFACE_##surface_,

enum { STRESS_PRESETS(STRESS_PRESET_SURFACE) };

#define STRESS_SURFACE_OF(id_)       ((stress_surface_t)STRESS_##id_##_SURFACE)

#define STRESS_OPEN_CUTS             8
#define STRESS_OPEN_COVERAGE         60
#define STRESS_CABLE_COVERAGE        80
#define STRESS_OFFSCREEN_COVERAGE    300
#define STRESS_DEPTH_COVERAGE        90
#define STRESS_CABLE_COUNT           300
#define STRESS_CABLE_KNOTS           3
#define STRESS_DENSE_CURVE_COUNT     (2 * STRESS_CABLE_COUNT)
#define STRESS_DENSE_CURVE_KNOTS     5
#define STRESS_DENSE_FIRST_INNER     (1.0F / 2048.0F)
#define STRESS_CURVE_COPY_COUNT      64
#define STRESS_CURVE_DEPTH_COUNT     32
#define STRESS_CABLE_WIDTH_PX        2.0F
#define STRESS_HAIR_WIDTH_PX         0.5F
#define STRESS_DEPTH_WIDTH_PX        1.0F
#define STRESS_CURVE_DEPTH_Z         (-2.0F)
#define STRESS_CURVE_LIFT            0.01F
#define STRESS_CURVE_FRONT_LIFT      0.1F
#define STRESS_CURVE_FAR_FACTOR      2.82842712F
#define STRESS_CURVE_DISTANT_FACTOR  8.0F
#define STRESS_CURVE_HIDDEN_COUNT    (STRESS_CABLE_COUNT * 3 / 4)
#define STRESS_CURVE_SHORT_PX        (GFX_WIDTH * LAB_SCALE_UNIT / LAB_SCALE_DEFAULT)
#define STRESS_OCCLUSION_FAR_CUTS    24
#define STRESS_OCCLUSION_WALL_CUTS   1
#define STRESS_OCCLUSION_COVERAGE    160
#define STRESS_OCCLUSION_POSES       1
/* Railing walls: near, panels whose bars are a few pixels wide; far, panels
 * a third of a pixel wide and a pixel and a half apart. */
#define STRESS_RAILING_NEAR_COPIES   4
#define STRESS_RAILING_NEAR_COVERAGE 120
#define STRESS_RAILING_FAR_COPIES    64
#define STRESS_RAILING_FAR_COVERAGE  40

/* Shape, cuts, copies, layout, coverage percent, surface, camera, replay poses and recording. */
const stress_params_t stress_presets[STRESS_PRESET_COUNT] = {
    [STRESS_SETTLE] = {STRESS_SHAPE_PLANE, 8, 16, STRESS_LAYOUT_WALL, 60, STRESS_SURFACE_OF(SETTLE), STRESS_CAMERA, 6,
                       .hold_camera = true,
                       .settings = {{TUNE_NAME(render, partial_redraw), 1}, {TUNE_NAME(render, settle_frame_us), 1}}},
    [STRESS_SKINNED_SH_BLOBS] = {STRESS_SHAPE_PLANE, 1, STRESS_SKINNED_COPIES, STRESS_LAYOUT_WALL, 80,
                                 STRESS_SURFACE_OF(SKINNED_SH_BLOBS), STRESS_CAMERA, 6},
    [STRESS_SKINNED_SILHOUETTE_BLOBS] = {STRESS_SHAPE_PLANE, 1, STRESS_SKINNED_COPIES, STRESS_LAYOUT_WALL, 80,
                                         STRESS_SURFACE_OF(SKINNED_SILHOUETTE_BLOBS), STRESS_CAMERA, 6,
                                         .contact_shape = SCENE_CONTACT_SILHOUETTE, .contact_warp = false},
    [STRESS_SKINNED_FEET_BLOBS] = {STRESS_SHAPE_PLANE, 1, STRESS_SKINNED_COPIES, STRESS_LAYOUT_WALL, 80,
                                   STRESS_SURFACE_OF(SKINNED_FEET_BLOBS), STRESS_CAMERA, 6,
                                   .contact_shape = SCENE_CONTACT_FEET, .contact_warp = false},
    [STRESS_SKINNED_SILHOUETTE_WARPED] = {STRESS_SHAPE_PLANE, 1, STRESS_SKINNED_COPIES, STRESS_LAYOUT_WALL, 80,
                                          STRESS_SURFACE_OF(SKINNED_SILHOUETTE_WARPED), STRESS_CAMERA, 6,
                                          .contact_shape = SCENE_CONTACT_SILHOUETTE, .contact_warp = true},
    [STRESS_SKINNED_BLOB_WARPED] = {STRESS_SHAPE_PLANE, 1, STRESS_SKINNED_COPIES, STRESS_LAYOUT_WALL, 80,
                                    STRESS_SURFACE_OF(SKINNED_BLOB_WARPED), STRESS_CAMERA, 6,
                                    .contact_shape = SCENE_CONTACT_BLOB, .contact_warp = true},
    [STRESS_CONTACT_BLOBS] = {STRESS_SHAPE_PLANE, 1, STRESS_CONTACT_BLOB_COPIES, STRESS_LAYOUT_WALL, 120,
                              STRESS_SURFACE_OF(CONTACT_BLOBS), STRESS_CAMERA_NEAR, 6},
    [STRESS_OPEN] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 16, STRESS_LAYOUT_WALL, STRESS_OPEN_COVERAGE,
                     STRESS_SURFACE_OF(OPEN), STRESS_CAMERA, 6},
    [STRESS_STACK] = {STRESS_SHAPE_PLANE, 8, 8, STRESS_LAYOUT_STACK, 90, STRESS_SURFACE_OF(STACK), STRESS_CAMERA, 6},
    [STRESS_TINY_COPIES] = {STRESS_SHAPE_SPHERE, 4, 64, STRESS_LAYOUT_WALL, 40, STRESS_SURFACE_OF(TINY_COPIES),
                            STRESS_CAMERA, 6},
    [STRESS_BIG_TRIS] = {STRESS_SHAPE_PLANE, 2, 1, STRESS_LAYOUT_WALL, 100, STRESS_SURFACE_OF(BIG_TRIS), STRESS_CAMERA,
                         6},
    [STRESS_PER_FRAME] = {STRESS_SHAPE_PLANE, 24, 1, STRESS_LAYOUT_WALL, 80, STRESS_SURFACE_OF(PER_FRAME),
                          STRESS_CAMERA, 6},
    [STRESS_TWO_SIDED] = {STRESS_SHAPE_CUBE, 4, 16, STRESS_LAYOUT_WALL, 60, STRESS_SURFACE_OF(TWO_SIDED), STRESS_CAMERA,
                          6},
    [STRESS_NOISY_TINY] = {STRESS_SHAPE_CYLINDER, 16, 36, STRESS_LAYOUT_WALL, 75, STRESS_SURFACE_OF(NOISY_TINY),
                           STRESS_CAMERA, 6},
    [STRESS_MIX] = {STRESS_SHAPE_GRID, 2, 16, STRESS_LAYOUT_WALL, 80, STRESS_SURFACE_OF(MIX), STRESS_CAMERA, 6},
    [STRESS_STATIC_COPIES] = {STRESS_SHAPE_PLANE, 1, 64, STRESS_LAYOUT_WALL, 80, STRESS_SURFACE_OF(STATIC_COPIES),
                              STRESS_CAMERA, 6},
    [STRESS_UNIFORM_MID] = {STRESS_SHAPE_PLANE, 2, 1, STRESS_LAYOUT_STACK, 70, STRESS_SURFACE_OF(UNIFORM_MID),
                            STRESS_CAMERA, 4},
    [STRESS_UNIFORM_FULL] = {STRESS_SHAPE_PLANE, 2, 1, STRESS_LAYOUT_STACK, 160, STRESS_SURFACE_OF(UNIFORM_FULL),
                             STRESS_CAMERA, 4},
    [STRESS_CARD] = {STRESS_SHAPE_CARD, 16, 16, STRESS_LAYOUT_WALL, 140, STRESS_SURFACE_OF(CARD), STRESS_CAMERA, 4},
    [STRESS_CULLED] = {STRESS_SHAPE_PLANE, 16, 1, STRESS_LAYOUT_WALL, 80, STRESS_SURFACE_OF(CULLED),
                       STRESS_CAMERA_CULLED, 8},
    [STRESS_NEAR] = {STRESS_SHAPE_SPHERE, 24, 4, STRESS_LAYOUT_STACK, 80, STRESS_SURFACE_OF(NEAR), STRESS_CAMERA_NEAR,
                     6},
    [STRESS_FEW_COPIES] = {STRESS_SHAPE_SPHERE, 24, 2, STRESS_LAYOUT_WALL, 70, STRESS_SURFACE_OF(FEW_COPIES),
                           STRESS_CAMERA, 6},
    [STRESS_CURVES] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 1, STRESS_LAYOUT_WALL, STRESS_CABLE_COVERAGE,
                       STRESS_SURFACE_OF(CURVES), STRESS_CAMERA, 6, .curve_count = STRESS_CURVE_COUNT,
                       .curve_knots = STRESS_CURVE_KNOTS, .curve_z = STRESS_CURVE_LIFT},
    [STRESS_CURVE_CABLES] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 1, STRESS_LAYOUT_WALL, STRESS_CABLE_COVERAGE,
                             STRESS_SURFACE_OF(CURVE_CABLES), STRESS_CAMERA, 1, .hold_camera = true,
                             .curve_count = STRESS_CABLE_COUNT, .curve_knots = STRESS_CABLE_KNOTS,
                             .curve_width_px = STRESS_CABLE_WIDTH_PX, .curve_z = STRESS_CURVE_LIFT},
    [STRESS_CURVE_HAIRS] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 1, STRESS_LAYOUT_WALL, STRESS_CABLE_COVERAGE,
                            STRESS_SURFACE_OF(CURVE_HAIRS), STRESS_CAMERA, 1, .hold_camera = true,
                            .curve_count = STRESS_CABLE_COUNT, .curve_knots = STRESS_CABLE_KNOTS,
                            .curve_width_px = STRESS_HAIR_WIDTH_PX, .curve_z = STRESS_CURVE_LIFT},
    [STRESS_CURVE_FAR] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 1, STRESS_LAYOUT_WALL, STRESS_CABLE_COVERAGE,
                          STRESS_SURFACE_OF(CURVE_FAR), STRESS_CAMERA, 1, .hold_camera = true,
                          .curve_count = STRESS_CABLE_COUNT, .curve_knots = STRESS_CABLE_KNOTS,
                          .curve_width_px = STRESS_CABLE_WIDTH_PX, .curve_z = STRESS_CURVE_LIFT,
                          .wall_depth_factor = STRESS_CURVE_FAR_FACTOR},
    [STRESS_CURVE_DISTANT] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 1, STRESS_LAYOUT_WALL, STRESS_CABLE_COVERAGE,
                              STRESS_SURFACE_OF(CURVE_DISTANT), STRESS_CAMERA, 1, .hold_camera = true,
                              .curve_count = STRESS_CABLE_COUNT, .curve_knots = STRESS_CABLE_KNOTS,
                              .curve_width_px = STRESS_CABLE_WIDTH_PX, .curve_z = STRESS_CURVE_LIFT,
                              .wall_depth_factor = STRESS_CURVE_DISTANT_FACTOR},
    [STRESS_CURVE_INSTANCES] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, STRESS_CURVE_COPY_COUNT, STRESS_LAYOUT_WALL,
                                STRESS_OPEN_COVERAGE, STRESS_SURFACE_OF(CURVE_INSTANCES), STRESS_CAMERA, 1,
                                .hold_camera = true, .curve_count = STRESS_CABLE_COUNT,
                                .curve_knots = STRESS_CABLE_KNOTS, .curve_width_px = STRESS_CABLE_WIDTH_PX,
                                .curve_z = STRESS_CURVE_LIFT},
    [STRESS_CURVE_DEPTH_FIT] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 1, STRESS_LAYOUT_STACK, STRESS_DEPTH_COVERAGE,
                                STRESS_SURFACE_OF(CURVE_DEPTH_FIT), STRESS_CAMERA, 1, .hold_camera = true,
                                .curve_count = STRESS_CURVE_DEPTH_COUNT, .curve_knots = STRESS_CABLE_KNOTS,
                                .curve_width_px = STRESS_DEPTH_WIDTH_PX, .curve_z = STRESS_CURVE_DEPTH_Z},
    [STRESS_CURVE_OFFSCREEN] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 1, STRESS_LAYOUT_WALL, STRESS_OFFSCREEN_COVERAGE,
                                STRESS_SURFACE_OF(CURVE_OFFSCREEN), STRESS_CAMERA, 1, .hold_camera = true,
                                .curve_count = STRESS_CABLE_COUNT, .curve_knots = STRESS_CABLE_KNOTS,
                                .curve_width_px = STRESS_CABLE_WIDTH_PX, .curve_z = STRESS_CURVE_LIFT,
                                .curve_hidden_count = STRESS_CURVE_HIDDEN_COUNT},
    /* A short first segment, offscreen tails and more visible segments than draw storage. */
    [STRESS_CURVE_DENSE] = {STRESS_SHAPE_PLANE, STRESS_OPEN_CUTS, 1, STRESS_LAYOUT_WALL, STRESS_OFFSCREEN_COVERAGE,
                            STRESS_SURFACE_OF(CURVE_DENSE), STRESS_CAMERA, 1, .hold_camera = true,
                            .curve_count = STRESS_DENSE_CURVE_COUNT, .curve_knots = STRESS_DENSE_CURVE_KNOTS,
                            .curve_width_px = STRESS_CABLE_WIDTH_PX, .curve_z = STRESS_CURVE_LIFT,
                            .curve_first_inner = STRESS_DENSE_FIRST_INNER},
    [STRESS_CARVED_NEAR] = {STRESS_SHAPE_PLANE, 1, 9, STRESS_LAYOUT_WALL, 160, STRESS_SURFACE_OF(CARVED_NEAR),
                            STRESS_CAMERA_NEAR, 6},
    [STRESS_CARVED_FAR] = {STRESS_SHAPE_PLANE, 1, 64, STRESS_LAYOUT_WALL, 50, STRESS_SURFACE_OF(CARVED_FAR),
                           STRESS_CAMERA, 6},
    [STRESS_TEXTURED] = {STRESS_SHAPE_PLANE, 2, 1, STRESS_LAYOUT_WALL, 100, STRESS_SURFACE_OF(TEXTURED), STRESS_CAMERA,
                         6},
    /* stress-textured's plane, small and many, as carved-far is to carved-near:
     * its brick a few texels a pixel, so most of it picks far mip levels. */
    [STRESS_TEXTURED_FAR] = {STRESS_SHAPE_PLANE, 2, 64, STRESS_LAYOUT_WALL, 50, STRESS_SURFACE_OF(TEXTURED_FAR),
                             STRESS_CAMERA, 6},
    /* Foliage cards near, a few bushes over the whole view, and far, many small
     * ones; each cut by a MASK1 texture beside its twin, whose cards draw the
     * INDEX4 brick whole: the same cards, under a cut against a whole fill. */
    [STRESS_FOLIAGE_NEAR] = {STRESS_SHAPE_FOLIAGE, 24, 3, STRESS_LAYOUT_STACK, 120, STRESS_SURFACE_OF(FOLIAGE_NEAR),
                             STRESS_CAMERA, 6},
    [STRESS_FOLIAGE_NEAR_OPAQUE] = {STRESS_SHAPE_FOLIAGE, 24, 3, STRESS_LAYOUT_STACK, 120,
                                    STRESS_SURFACE_OF(FOLIAGE_NEAR_OPAQUE), STRESS_CAMERA, 6},
    [STRESS_FOLIAGE_FAR] = {STRESS_SHAPE_FOLIAGE, 24, 36, STRESS_LAYOUT_WALL, 70, STRESS_SURFACE_OF(FOLIAGE_FAR),
                            STRESS_CAMERA, 6},
    [STRESS_FOLIAGE_FAR_OPAQUE] = {STRESS_SHAPE_FOLIAGE, 24, 36, STRESS_LAYOUT_WALL, 70,
                                   STRESS_SURFACE_OF(FOLIAGE_FAR_OPAQUE), STRESS_CAMERA, 6},
    /* A railing near, a few panels over the view, and far, many small ones
     * whose bars are thinner than a pixel; each a card cut by the MASK1
     * railing beside its twin, whose rails and bars are drawn as geometry: the
     * card keeps every bar through its mips where thin geometry drops them. */
    [STRESS_RAILING_NEAR] = {STRESS_SHAPE_RAILING, 1, STRESS_RAILING_NEAR_COPIES, STRESS_LAYOUT_WALL,
                             STRESS_RAILING_NEAR_COVERAGE, STRESS_SURFACE_OF(RAILING_NEAR), STRESS_CAMERA, 1,
                             .hold_camera = true},
    [STRESS_RAILING_NEAR_BARS] = {STRESS_SHAPE_RAILING_BARS, 1, STRESS_RAILING_NEAR_COPIES, STRESS_LAYOUT_WALL,
                                  STRESS_RAILING_NEAR_COVERAGE, STRESS_SURFACE_OF(RAILING_NEAR_BARS), STRESS_CAMERA, 1,
                                  .hold_camera = true},
    [STRESS_RAILING_FAR] = {STRESS_SHAPE_RAILING, 1, STRESS_RAILING_FAR_COPIES, STRESS_LAYOUT_WALL,
                            STRESS_RAILING_FAR_COVERAGE, STRESS_SURFACE_OF(RAILING_FAR), STRESS_CAMERA, 1,
                            .hold_camera = true},
    [STRESS_RAILING_FAR_BARS] = {STRESS_SHAPE_RAILING_BARS, 1, STRESS_RAILING_FAR_COPIES, STRESS_LAYOUT_WALL,
                                 STRESS_RAILING_FAR_COVERAGE, STRESS_SURFACE_OF(RAILING_FAR_BARS), STRESS_CAMERA, 1,
                                 .hold_camera = true},
    [STRESS_BUTTERFLIES] = {STRESS_SHAPE_PLANE, 1, STRESS_BUTTERFLY_COPIES, STRESS_LAYOUT_WALL, 80,
                            STRESS_SURFACE_OF(BUTTERFLIES), STRESS_CAMERA, 6, .scene = STRESS_BUTTERFLY_SCENE},
    [STRESS_FEW_BUTTERFLIES] = {STRESS_SHAPE_PLANE, 1, STRESS_FEW_BUTTERFLY_COPIES, STRESS_LAYOUT_WALL, 80,
                                STRESS_SURFACE_OF(FEW_BUTTERFLIES), STRESS_CAMERA, 6, .scene = STRESS_BUTTERFLY_SCENE},
    [STRESS_RECORD] = {STRESS_SHAPE_PLANE, 24, 4, STRESS_LAYOUT_WALL, 80, STRESS_SURFACE_OF(RECORD), STRESS_CAMERA, 6,
                       true},
    [STRESS_CULL_SETUP] = {STRESS_SHAPE_CUBE, 1, 1, STRESS_LAYOUT_WALL, 10, STRESS_SURFACE_OF(CULL_SETUP),
                           STRESS_CAMERA, 6},
    /* No copies: its own pack's baked ring, culled through the tree the bake tools built. */
    [STRESS_BAKED_TREE] = {STRESS_SHAPE_PLANE, 1, 0, STRESS_LAYOUT_WALL, 100, STRESS_SURFACE_OF(BAKED_TREE),
                           STRESS_CAMERA_SWEEP, 8, .scene = STRESS_RING_SCENE},
    /* A wall of coarse planes, each triangle a few pixels past flat's side,
     * under each small-fill style the SMALL FILL menu offers past flat, at its
     * largest ceiling with no colour gate; dither's corners far apart, as one
     * colour draws flat. Then tiny copies with the small fill off, so the row
     * walk's flat fill takes the smallest. */
    [STRESS_SMALL_GRAIN] = {STRESS_SHAPE_PLANE, 3, 16, STRESS_LAYOUT_WALL, 60, STRESS_SURFACE_OF(SMALL_GRAIN),
                            STRESS_CAMERA, 6,
                            .settings = {{TUNE_NAME(render_lab, small_fill_ceiling), SMALL_FILL_CEILING_MAX},
                                         {TUNE_NAME(render_lab, small_fill_style), SMALL_FILL_GRAIN}}},
    [STRESS_SMALL_DITHER] = {STRESS_SHAPE_PLANE, 3, 16, STRESS_LAYOUT_WALL, 60, STRESS_SURFACE_OF(SMALL_DITHER),
                             STRESS_CAMERA, 6,
                             .settings = {{TUNE_NAME(render_lab, small_fill_ceiling), SMALL_FILL_CEILING_MAX},
                                          {TUNE_NAME(render_lab, small_fill_style), SMALL_FILL_DITHER}}},
    [STRESS_SMALL_OFF] = {STRESS_SHAPE_SPHERE, 4, 64, STRESS_LAYOUT_WALL, 40, STRESS_SURFACE_OF(SMALL_OFF),
                          STRESS_CAMERA, 6,
                          .settings = {{TUNE_NAME(render_lab, small_fill_ceiling), SMALL_FILL_CEILING_OFF}}},
    /* The stack, its camera skipping clusters behind drawn depth. */
    [STRESS_STACK_SKIP] = {STRESS_SHAPE_PLANE, 8, 8, STRESS_LAYOUT_STACK, 90, STRESS_SURFACE_OF(STACK_SKIP),
                           STRESS_CAMERA, 6, .skip_hidden = true},
    [STRESS_OCCLUSION_ORDER] = {STRESS_SHAPE_PLANE, STRESS_OCCLUSION_FAR_CUTS, STRESS_OCCLUSION_COPIES,
                                STRESS_LAYOUT_OCCLUDING_PAIR, STRESS_OCCLUSION_COVERAGE,
                                STRESS_SURFACE_OF(OCCLUSION_ORDER), STRESS_CAMERA, STRESS_OCCLUSION_POSES,
                                .hold_camera = true, .skip_hidden = true},
    /* One coarse sphere, its camera skipping: the triangles at its outline,
     * seen almost edge-on, are slivers whose depth plane saturates, so their
     * row walk caps depth at the vertex limit. */
    [STRESS_SLIVER_SKIP] = {STRESS_SHAPE_SPHERE, 8, 1, STRESS_LAYOUT_WALL, 90, STRESS_SURFACE_OF(SLIVER_SKIP),
                            STRESS_CAMERA, 6, .skip_hidden = true},
    /* The near carved props blending between levels through complementary
     * dither masks; the far ones sit at their coarsest and never blend. */
    [STRESS_CARVED_BLEND] = {STRESS_SHAPE_PLANE, 1, 9, STRESS_LAYOUT_WALL, 160, STRESS_SURFACE_OF(CARVED_BLEND),
                             STRESS_CAMERA_NEAR, 6, .settings = {{TUNE_NAME(render, lod_blend), RENDER_LOD_BLEND_ON}}},
};

stress_params_t
stress_copy_params(const stress_params_t* p, int copy) {
    static const int cuts[STRESS_MIX_LEVELS] = {2, 8, 24, 48};
    stress_params_t result = *p;
    if (p->shape == STRESS_SHAPE_GRID) {
        result.cuts = cuts[stress_copy_mesh(p, copy)];
    }
    if (p->layout == STRESS_LAYOUT_OCCLUDING_PAIR && copy == STRESS_OCCLUSION_WALL) {
        result.cuts = STRESS_OCCLUSION_WALL_CUTS;
    }
    return result;
}

/* The share of its cell a wall copy fills: the rest is the gap that keeps
 * copies apart, so nothing on a wall covers anything. */
#define STRESS_WALL_FILL_PERCENT     70
/* The gap from one stacked copy to the next, as a share of their size. */
#define STRESS_STACK_SPACING_PERCENT 10
#define STRESS_PERCENT               100.0F

/* A copy's colours run between these in STRESS_BANDS bands from bottom to
 * top, so a triangle's corners differ as a lit surface's would. */
static const uint8_t stress_colour_low[3] = {0x2A, 0x4F, 0x8C};
static const uint8_t stress_colour_high[3] = {0xE8, 0xB0, 0x5A};
/* A noisy copy's two colours, every channel as far apart as it goes: no
 * small-fill gate passes corners this far apart. */
static const uint8_t stress_noise_low[3] = {0, 0, 0};
static const uint8_t stress_noise_high[3] = {UINT8_MAX, UINT8_MAX, UINT8_MAX};
#define STRESS_BANDS          3
/* A per-frame copy's wave: the bands run up it once a period, and push its
 * surface out along the normal by up to this much of a unit. */
#define STRESS_WAVE_PERIOD_MS 2000
#define STRESS_WAVE_HEIGHT    0.05F

/* The unit shape's width: the plane's, cube's and cylinder's side, the sphere's diameter. */
static float
shape_span(stress_shape_t shape) {
    return shape == STRESS_SHAPE_SPHERE ? 2.0F : 1.0F;
}

/* A sphere's slices round its axis: twice its bands, so its cuts are as long as they are tall at the equator. */
static int
sphere_segments(int rings) {
    return 2 * rings;
}

/* A cylinder's side in bands no taller than its radius, so no side
 * triangle is longer than an end's slivers. */
#define STRESS_CYLINDER_STACKS 2

/* Each shape's parameters for a preset, one of them the preset's own. */
typedef struct {
    primitive_plane_t plane;
    primitive_sphere_t sphere;
    primitive_cube_t cube;
    primitive_cylinder_t cylinder;
} shapes_t;

static shapes_t
shapes_of(const stress_params_t* p) {
    return (shapes_t){
        .plane = {.subdivisions = p->cuts},
        .sphere = {.segments = sphere_segments(p->cuts), .rings = p->cuts},
        .cube = {.subdivisions = p->cuts},
        .cylinder = {.top_radius = shape_span(STRESS_SHAPE_CYLINDER) / 2.0F,
                     .bottom_radius = shape_span(STRESS_SHAPE_CYLINDER) / 2.0F,
                     .height = shape_span(STRESS_SHAPE_CYLINDER),
                     .segments = p->cuts,
                     .stacks = STRESS_CYLINDER_STACKS},
    };
}

/* The card's mask and texture are independent of any imported scene's bake closure. */
#define STRESS_CARD_HOLE_PERIOD  5
#define STRESS_CARD_TEXTURE_SEED 0xCA4D12U
#define STRESS_CARD_TEXTURE_SIZE 64
#define STRESS_CARD_COLOUR_BASE  32
#define STRESS_CARD_COLOUR_RANGE 160
#define STRESS_CARD_JITTER       0.3F

static bool
card_cell(int x, int y) {
    return rng_hash(STRESS_CARD_TEXTURE_SEED, (uint32_t)x, (uint32_t)y, 0) % STRESS_CARD_HOLE_PERIOD != 0;
}

static int
card_triangles(int cuts) {
    int count = 0;
    for (int y = 0; y < cuts; y++) {
        for (int x = 0; x < cuts; x++) {
            count += card_cell(x, y) ? 2 : 0;
        }
    }
    return count;
}

static float
card_coordinate(int at, int across, int cuts) {
    const uint32_t texel =
        rng_hash(STRESS_CARD_TEXTURE_SEED, (uint32_t)at, (uint32_t)across, 0) % STRESS_CARD_TEXTURE_SIZE;
    const float sample = ((float)texel / (float)(STRESS_CARD_TEXTURE_SIZE - 1)) - 0.5F;
    const float jitter = at == 0 || at == cuts ? 0.0F : STRESS_CARD_JITTER * sample;
    const float u = (2.0F * ((float)at + jitter) / (float)cuts) - 1.0F;
    return (0.5F * u) * fabsf(u);
}

static void
card_corner(const stress_params_t* p, const stress_buffers_t* b, int v, int x, int y) {
    const vec3f_t at = {card_coordinate(x, y, p->cuts), card_coordinate(y, x, p->cuts), 0.0F};
    b->positions[v] = at;
}

static const uint8_t quad_corners[6][2] = {{0, 0}, {1, 0}, {1, 1}, {0, 0}, {1, 1}, {0, 1}};
#define QUAD_VERTICES            6

/* A foliage card's side, as a share of the bush's unit square, and how deep
 * the bush is: its cards' centres spread over this much of a unit in z. */
#define STRESS_FOLIAGE_CARD_SIDE 0.35F
#define STRESS_FOLIAGE_DEPTH     0.5F
#define STRESS_FOLIAGE_SEED      0xF011A6EU
/* How far a card turns about the vertical either way, radians: upright, as
 * foliage cards stand, and never edge on. */
#define STRESS_FOLIAGE_YAW       1.0F
/* The hash's low bits as a share of [0, 1]. */
#define STRESS_UNIT_BITS         0xFFFFU

/* Card `card`'s draw `site`, a share of [0, 1]. */
static float
foliage_draw(int card, int site) {
    return (float)(rng_hash(STRESS_FOLIAGE_SEED, (uint32_t)card, (uint32_t)site, 0) & STRESS_UNIT_BITS)
           / (float)STRESS_UNIT_BITS;
}

/* Cards placed at random in the unit square, each turned about the vertical
 * and set at a random depth, so they overlap several deep; every card is its
 * own two triangles and six corners. */
static void
make_foliage(const stress_params_t* p, const stress_buffers_t* b) {
    const float half = 0.5F * STRESS_FOLIAGE_CARD_SIDE;
    const float reach = 0.5F - half;
    for (int card = 0; card < p->cuts; card++) {
        const vec3f_t centre = {reach * ((2.0F * foliage_draw(card, 0)) - 1.0F),
                                reach * ((2.0F * foliage_draw(card, 1)) - 1.0F),
                                STRESS_FOLIAGE_DEPTH * (foliage_draw(card, 2) - 0.5F)};
        const float turn = STRESS_FOLIAGE_YAW * ((2.0F * foliage_draw(card, 3)) - 1.0F);
        const float c = cosf(turn);
        const float s = sinf(turn);
        for (int k = 0; k < QUAD_VERTICES; k++) {
            const int v = (QUAD_VERTICES * card) + k;
            const float x = STRESS_FOLIAGE_CARD_SIDE * ((float)quad_corners[k][0] - 0.5F);
            const float y = STRESS_FOLIAGE_CARD_SIDE * ((float)quad_corners[k][1] - 0.5F);
            b->positions[v] = (vec3f_t){centre.x + (c * x), centre.y + y, centre.z - (s * x)};
            b->triangles[(2 * card) + (k / 3)][k % 3] = (uint16_t)v;
        }
    }
}

static void
make_card(const stress_params_t* p, const stress_buffers_t* b) {
    int t = 0;
    for (int cell = 0; cell < p->cuts * p->cuts; cell++) {
        const int x = cell % p->cuts;
        const int y = cell / p->cuts;
        if (!card_cell(x, y)) {
            continue;
        }
        for (int k = 0; k < 6; k++) {
            const int v = (3 * t) + k;
            card_corner(p, b, v, x + quad_corners[k][0], y + quad_corners[k][1]);
            b->triangles[t + (k / 3)][k % 3] = (uint16_t)v;
        }
        t += 2;
    }
}

/* The railing mask's texels a side, and the quads its twin draws: the two
 * rails and every bar. */
#define STRESS_RAILING_SIDE  (1 << STRESS_MASK_SIZE_LOG2)
#define STRESS_RAILING_QUADS (2 + STRESS_RAILING_BARS)

/* One card over the unit square, its corners the mask's corners. */
static void
make_railing(const stress_buffers_t* b) {
    for (int k = 0; k < QUAD_VERTICES; k++) {
        b->positions[k] = (vec3f_t){(float)quad_corners[k][0] - 0.5F, (float)quad_corners[k][1] - 0.5F, 0.0F};
        b->triangles[k / 3][k % 3] = (uint16_t)k;
    }
}

/* Texel `texel` of the railing mask's side, as a unit-square coordinate. */
static float
railing_at(int texel) {
    return ((float)texel / (float)STRESS_RAILING_SIDE) - 0.5F;
}

/* The railing card's rails and bars, each its own quad over the texels the
 * mask keeps: the geometry a railing costs undrawn as a card. */
static void
make_railing_bars(const stress_buffers_t* b) {
    const int last = STRESS_RAILING_INSET + (STRESS_RAILING_PITCH * (STRESS_RAILING_BARS - 1));
    const int bottom = STRESS_RAILING_SIDE - STRESS_RAILING_INSET - STRESS_RAILING_RAIL;
    for (int q = 0; q < STRESS_RAILING_QUADS; q++) {
        int x0 = STRESS_RAILING_INSET;
        int x1 = last + 1;
        int y0 = q == 0 ? STRESS_RAILING_INSET : bottom;
        int y1 = y0 + STRESS_RAILING_RAIL;
        if (q >= 2) {
            x0 = STRESS_RAILING_INSET + (STRESS_RAILING_PITCH * (q - 2));
            x1 = x0 + 1;
            y0 = STRESS_RAILING_INSET + STRESS_RAILING_RAIL;
            y1 = bottom;
        }
        for (int k = 0; k < QUAD_VERTICES; k++) {
            const int v = (QUAD_VERTICES * q) + k;
            b->positions[v] =
                (vec3f_t){railing_at(quad_corners[k][0] ? x1 : x0), railing_at(quad_corners[k][1] ? y1 : y0), 0.0F};
            b->triangles[(2 * q) + (k / 3)][k % 3] = (uint16_t)v;
        }
    }
}

/* The preset's shape's counts. */
static primitive_counts_t
counts_of(const stress_params_t* p) {
    const shapes_t s = shapes_of(p);
    switch (p->shape) {
        case STRESS_SHAPE_CARD: {
            const int triangles = card_triangles(p->cuts);
            return (primitive_counts_t){3 * triangles, triangles};
        }
        case STRESS_SHAPE_GRID: {
            const int triangles = 2 * p->cuts * p->cuts;
            return (primitive_counts_t){3 * triangles, triangles};
        }
        case STRESS_SHAPE_FOLIAGE: return (primitive_counts_t){QUAD_VERTICES * p->cuts, 2 * p->cuts};
        case STRESS_SHAPE_RAILING: return (primitive_counts_t){QUAD_VERTICES, 2};
        case STRESS_SHAPE_RAILING_BARS:
            return (primitive_counts_t){QUAD_VERTICES * STRESS_RAILING_QUADS, 2 * STRESS_RAILING_QUADS};
        case STRESS_SHAPE_PLANE: return primitive_plane_counts(&s.plane);
        case STRESS_SHAPE_SPHERE: return primitive_sphere_counts(&s.sphere);
        case STRESS_SHAPE_CUBE: return primitive_cube_counts(&s.cube);
        case STRESS_SHAPE_CYLINDER: return primitive_cylinder_counts(&s.cylinder);
    }
    return (primitive_counts_t){0, 0};
}

int
stress_vertex_count(const stress_params_t* p) {
    return counts_of(p).vertices;
}

int
stress_triangle_count(const stress_params_t* p) {
    return counts_of(p).triangles;
}

static void
make_mixed(const stress_params_t* p, const stress_buffers_t* b) {
    for (int t = 0; t < stress_triangle_count(p); t++) {
        const int cell = t / 2;
        for (int k = 0; k < 3; k++) {
            const int v = (3 * t) + k;
            const uint8_t* corner = quad_corners[(3 * (t % 2)) + k];
            b->positions[v] = (vec3f_t){((float)((cell % p->cuts) + corner[0]) / (float)p->cuts) - 0.5F,
                                        ((float)((cell / p->cuts) + corner[1]) / (float)p->cuts) - 0.5F, 0.0F};
            b->triangles[t][k] = (uint16_t)v;
        }
    }
}

static bool
make(const stress_params_t* p, const stress_buffers_t* b, primitive_mesh_t* m) {
    const shapes_t s = shapes_of(p);
    switch (p->shape) {
        case STRESS_SHAPE_GRID: make_mixed(p, b); break;
        case STRESS_SHAPE_CARD: make_card(p, b); break;
        case STRESS_SHAPE_FOLIAGE: make_foliage(p, b); break;
        case STRESS_SHAPE_RAILING: make_railing(b); break;
        case STRESS_SHAPE_RAILING_BARS: make_railing_bars(b); break;
        case STRESS_SHAPE_PLANE: return primitive_plane(&s.plane, m);
        case STRESS_SHAPE_SPHERE: return primitive_sphere(&s.sphere, m);
        case STRESS_SHAPE_CUBE: return primitive_cube(&s.cube, m);
        case STRESS_SHAPE_CYLINDER: return primitive_cylinder(&s.cylinder, m);
        default: return false;
    }
    m->vertex_count = stress_vertex_count(p);
    m->triangle_count = stress_triangle_count(p);
    return true;
}

/* The wave's height at a vertex `up` of the way from the shape's bottom to
 * its top, `turns` periods in: from 0 to 1, in STRESS_BANDS bands. */
static float
band(float up, float turns) {
    return 0.5F + (0.5F * cosf(MATH_TAU * ((up * (float)STRESS_BANDS) - turns)));
}

/* Banded by height, or for a noisy surface its low colour and its high by
 * turns: every triangle has two vertices in a row, so its corners differ by
 * the whole range. */
static float
shade(const stress_params_t* p, int v, vec3f_t at, float turns) {
    if (p->surface == STRESS_SURFACE_MIXED) {
        return ((v / 3) % STRESS_MIX_UNIFORM_PERIOD) == 0 || v % 3 == 0 ? 0.0F : 1.0F;
    }
    if (p->surface == STRESS_SURFACE_UNIFORM) {
        return 0.0F;
    }
    if (p->surface == STRESS_SURFACE_NOISY) {
        return (float)(v % 2);
    }
    return band((at.y / shape_span(p->shape)) + 0.5F, turns);
}

static void
colour_card(int vertex_count, const stress_buffers_t* b) {
    for (int v = 0; v < vertex_count; v++) {
        const vec3f_t at = b->positions[v];
        const int tx = (int)floorf((at.x + 0.5F) * STRESS_CARD_TEXTURE_SIZE);
        const int ty = (int)floorf((at.y + 0.5F) * STRESS_CARD_TEXTURE_SIZE);
        for (int c = 0; c < 3; c++) {
            b->colors[v][c] = (uint8_t)(STRESS_CARD_COLOUR_BASE
                                        + (rng_hash(STRESS_CARD_TEXTURE_SEED, (uint32_t)tx, (uint32_t)ty, (uint32_t)c)
                                           % STRESS_CARD_COLOUR_RANGE));
        }
    }
}

static void
colour_and_wave(const stress_params_t* p, uint32_t t_ms, int vertex_count, const stress_buffers_t* b) {
    if (p->surface == STRESS_SURFACE_CARD) {
        colour_card(vertex_count, b);
        return;
    }
    const bool per_frame = stress_per_frame(p);
    const float turns = per_frame ? (float)(t_ms % STRESS_WAVE_PERIOD_MS) / (float)STRESS_WAVE_PERIOD_MS : 0.0F;
    const bool noisy = p->surface == STRESS_SURFACE_NOISY;
    const uint8_t* low = noisy ? stress_noise_low : stress_colour_low;
    const uint8_t* high = noisy ? stress_noise_high : stress_colour_high;
    for (int v = 0; v < vertex_count; v++) {
        const float s = shade(p, v, b->positions[v], turns);
        for (int c = 0; c < 3; c++) {
            b->colors[v][c] = (uint8_t)lroundf((float)low[c] + ((float)(high[c] - low[c]) * s));
        }
        if (per_frame) {
            /* The position is the normal only on the unit sphere. */
            const vec3f_t normal = p->shape == STRESS_SHAPE_PLANE ? vec3f_unit_z() : b->positions[v];
            b->positions[v] = vec3f_add(b->positions[v], vec3f_scale(normal, STRESS_WAVE_HEIGHT * ((2.0F * s) - 1.0F)));
        }
    }
}

static void texture_uvs(const stress_params_t* p, int vertex_count, const stress_buffers_t* b);

uint32_t
stress_pose_ms(const stress_params_t* p, uint32_t duration_ms, int pose) {
    return p->hold_camera ? 0 : (uint32_t)((uint64_t)duration_ms * (uint64_t)pose / (uint64_t)p->perf_poses);
}

bool
stress_source(const stress_params_t* p, uint32_t t_ms, const stress_buffers_t* b, r3d_mesh_source_t* out) {
    primitive_mesh_t m = {b->positions, stress_vertex_count(p), b->triangles, stress_triangle_count(p), 0, 0};
    if (!make(p, b, &m)) {
        return false;
    }
    colour_and_wave(p, t_ms, m.vertex_count, b);
    if (stress_textured(p)) {
        if (b->uvs == NULL) {
            return false;
        }
        texture_uvs(p, m.vertex_count, b);
    }
    *out = (r3d_mesh_source_t){
        .positions = b->positions,
        .colors = (const uint8_t (*)[3])b->colors,
        .vertex_count = m.vertex_count,
        .triangles = (const uint16_t (*)[3])b->triangles,
        .triangle_count = m.triangle_count,
        .double_sided = p->surface == STRESS_SURFACE_TWO_SIDED,
        .uvs = (const int16_t (*)[2])b->uvs,
    };
    return true;
}

/* The arrangement's size: coverage_percent of what the camera sees across
 * the picture's short side, at the origin. */
static float
extent(const stress_params_t* p, stress_framing_t framing) {
    return 2.0F * framing.distance * framing.half_fov_short_tan * (float)p->coverage_percent / STRESS_PERCENT;
}

/* A wall's columns: the fewest that keep it no taller than it is wide. */
static int
wall_columns(const stress_params_t* p) {
    return (int)ceilf(sqrtf((float)p->copies));
}

/* A front copy's width, as a share of the arrangement's size. */
static float
copy_share(const stress_params_t* p) {
    if (p->layout != STRESS_LAYOUT_WALL) {
        return 1.0F;
    }
    return (float)STRESS_WALL_FILL_PERCENT / STRESS_PERCENT / (float)wall_columns(p);
}

transformf_t
stress_copy_place(const stress_params_t* p, int copy, stress_framing_t framing) {
    const float size = extent(p, framing);
    const float scale = size * copy_share(p) / shape_span(p->shape);
    const int layer = p->layout == STRESS_LAYOUT_OCCLUDING_PAIR ? STRESS_OCCLUSION_WALL - copy : copy;
    vec3f_t at = {0.0F, 0.0F, -(float)layer * size * (float)STRESS_STACK_SPACING_PERCENT / STRESS_PERCENT};
    if (p->layout == STRESS_LAYOUT_WALL) {
        const int columns = wall_columns(p);
        const int rows = (p->copies + columns - 1) / columns;
        const float cell = size / (float)columns;
        at = (vec3f_t){((float)(copy % columns) - (0.5F * (float)(columns - 1))) * cell,
                       ((float)(copy / columns) - (0.5F * (float)(rows - 1))) * cell, 0.0F};
    }
    if (p->wall_depth_factor > 0.0F) {
        at.z = framing.distance * (1.0F - p->wall_depth_factor);
    } else if (stress_draws_curves(p) && p->copies > 1 && copy == 0) {
        at = vec3f_scale(vec3f_unit_z(), framing.distance * STRESS_CURVE_FRONT_LIFT);
    }
    transformf_t place = transformf_identity();
    transformf_set_position(&place, at);
    if (p->shape == STRESS_SHAPE_CYLINDER) {
        /* Its axis, +y, turned to +z: the top's fan faces the camera. */
        transformf_set_rotation(&place, quatf_from_axis_angle(vec3f_unit_x(), MATH_PI * 0.5F));
    }
    transformf_set_scale(&place, (vec3f_t){scale, scale, scale});
    return place;
}

int
stress_copy_mesh(const stress_params_t* p, int copy) {
    if (p->shape == STRESS_SHAPE_GRID) {
        return copy % STRESS_MIX_LEVELS;
    }
    if (p->layout == STRESS_LAYOUT_OCCLUDING_PAIR) {
        return copy;
    }
    return stress_draws_curves(p) && copy > 0 ? 1 : 0;
}

/* A sphere's longest cut is round its equator: its circumference over its
 * segments, as long as a band is tall. A cylinder's is an end's sliver,
 * its radius, as long as a side band is tall. */
float
stress_cut_px(const stress_params_t* p, int short_px) {
    const float depth = p->wall_depth_factor > 0.0F ? p->wall_depth_factor : 1.0F;
    const float width = (float)short_px * (float)p->coverage_percent / STRESS_PERCENT * copy_share(p) / depth;
    switch (p->shape) {
        case STRESS_SHAPE_GRID:
        case STRESS_SHAPE_CARD:
        case STRESS_SHAPE_PLANE:
        case STRESS_SHAPE_CUBE: return width / (float)p->cuts;
        case STRESS_SHAPE_SPHERE: return MATH_PI * width / (float)sphere_segments(p->cuts);
        case STRESS_SHAPE_CYLINDER: return 0.5F * width;
        case STRESS_SHAPE_FOLIAGE: return STRESS_FOLIAGE_CARD_SIDE * width;
        case STRESS_SHAPE_RAILING:
        case STRESS_SHAPE_RAILING_BARS: return width;
    }
    return 0.0F;
}

/* The brick: courses STRESS_BRICK_TALL texels tall of bricks STRESS_BRICK_LONG
 * long, every other course shifted half a brick, a texel of mortar under and
 * after each; each brick takes one of the brick colours by hash. */
#define STRESS_BRICK_LONG       16
#define STRESS_BRICK_TALL       8
#define STRESS_BRICK_SEED       0xB21C7U
#define STRESS_MORTAR           0
#define STRESS_BRICK_COLOURS    (R3D_TEXTURE_COLOURS - 1)
#define STRESS_BRICK_TINT       128
#define STRESS_MORTAR_LEVEL     176
#define STRESS_BRICK_LOW        72
#define STRESS_BRICK_STEP       8
#define STRESS_TEXTURE_SIDE     (1 << STRESS_TEXTURE_SIZE_LOG2)
#define STRESS_TEXTURE_LEVELS   (STRESS_TEXTURE_SIZE_LOG2 - R3D_TEXTURE_SIZE_LOG2_MIN + 1)
#define STRESS_BRICK_TEXELS_OFF (R3D_TEXTURE_HEADER_SIZE + R3D_TEXTURE_COLOURS * R3D_TEXTURE_PALETTE_STRIDE)

static int
brick_index(int x, int y) {
    const int course = y / STRESS_BRICK_TALL;
    const int along = x + ((course % 2) * (STRESS_BRICK_LONG / 2));
    if (y % STRESS_BRICK_TALL == STRESS_BRICK_TALL - 1 || along % STRESS_BRICK_LONG == STRESS_BRICK_LONG - 1) {
        return STRESS_MORTAR;
    }
    const uint32_t brick = (uint32_t)((along / STRESS_BRICK_LONG) % (STRESS_TEXTURE_SIDE / STRESS_BRICK_LONG));
    return 1 + (int)(rng_hash(STRESS_BRICK_SEED, brick, (uint32_t)course, 0) % STRESS_BRICK_COLOURS);
}

size_t
stress_texture_bytes(stress_surface_t surface) {
    if (surface == STRESS_SURFACE_MASKED) {
        return sizeof stress_mask_ltex;
    }
    if (surface == STRESS_SURFACE_RAILING) {
        return sizeof stress_railing_ltex;
    }
    size_t bytes = STRESS_BRICK_TEXELS_OFF;
    for (int l = 0; l < STRESS_TEXTURE_LEVELS; l++) {
        bytes += r3d_texture_level_bytes(R3D_TEXTURE_INDEX4, STRESS_TEXTURE_SIZE_LOG2 - l);
    }
    return bytes;
}

/* Mortar is pale; bricks run a warm ramp. A level's texel is its 2x2
 * block's top-left in the level above, sampled from level 0. */
static void
write_brick(uint8_t* palette, uint8_t* texels) {
    for (int i = 0; i < R3D_TEXTURE_COLOURS; i++) {
        const int level = i == STRESS_MORTAR ? STRESS_MORTAR_LEVEL : STRESS_BRICK_LOW + (STRESS_BRICK_STEP * i);
        uint8_t* entry = palette + (i * R3D_TEXTURE_PALETTE_STRIDE);
        entry[0] = (uint8_t)mathi_min(level + (level / 4), UINT8_MAX);
        entry[1] = (uint8_t)level;
        entry[2] = (uint8_t)(level - (level / 4));
    }
    for (int l = 0; l < STRESS_TEXTURE_LEVELS; l++) {
        const int side = STRESS_TEXTURE_SIDE >> l;
        for (int y = 0; y < side; y++) {
            for (int x = 0; x < side; x++) {
                const int o = (y * side) + x;
                texels[o >> 1] |= (uint8_t)(brick_index(x << l, y << l) << ((o & 1) * 4));
            }
        }
        texels += r3d_texture_level_bytes(R3D_TEXTURE_INDEX4, STRESS_TEXTURE_SIZE_LOG2 - l);
    }
}

void
stress_texture_write(stress_surface_t surface, uint8_t* ltex) {
    if (surface == STRESS_SURFACE_MASKED) {
        memcpy(ltex, stress_mask_ltex, sizeof stress_mask_ltex);
        return;
    }
    if (surface == STRESS_SURFACE_RAILING) {
        memcpy(ltex, stress_railing_ltex, sizeof stress_railing_ltex);
        return;
    }
    memset(ltex, 0, stress_texture_bytes(surface));
    const uint16_t version = R3D_TEXTURE_VERSION;
    const uint16_t format = R3D_TEXTURE_INDEX4;
    memcpy(ltex + R3D_TEXTURE_AT_VERSION, &version, sizeof version);
    memcpy(ltex + R3D_TEXTURE_AT_FORMAT, &format, sizeof format);
    ltex[R3D_TEXTURE_AT_SIZE_LOG2] = STRESS_TEXTURE_SIZE_LOG2;
    ltex[R3D_TEXTURE_AT_LEVELS] = STRESS_TEXTURE_LEVELS;
    memset(ltex + R3D_TEXTURE_AT_TINT, STRESS_BRICK_TINT, R3D_TEXTURE_TINT_RGB);
    bytes_write_u32(ltex + R3D_TEXTURE_AT_PALETTE_OFF, R3D_TEXTURE_HEADER_SIZE);
    bytes_write_u32(ltex + R3D_TEXTURE_AT_TEXELS_OFF, STRESS_BRICK_TEXELS_OFF);
    write_brick(ltex + R3D_TEXTURE_HEADER_SIZE, ltex + STRESS_BRICK_TEXELS_OFF);
}

/* Each vertex's UV in 1/16 texel (R3D_TEXTURE_UV_SHIFT) from origin 0: a
 * foliage or railing card's corners span its texture once, a plane's spans the brick
 * STRESS_TEXTURE_REPEATS times from where each vertex lies on it. */
static void
texture_uvs(const stress_params_t* p, int vertex_count, const stress_buffers_t* b) {
    const int one = 1 << R3D_TEXTURE_UV_SHIFT;
    if (p->shape == STRESS_SHAPE_FOLIAGE || p->shape == STRESS_SHAPE_RAILING) {
        const int log2_side = p->surface == STRESS_SURFACE_TEXTURED ? STRESS_TEXTURE_SIZE_LOG2 : STRESS_MASK_SIZE_LOG2;
        const int side = (1 << log2_side) * one;
        for (int v = 0; v < vertex_count; v++) {
            const uint8_t* corner = quad_corners[v % QUAD_VERTICES];
            b->uvs[v][0] = (int16_t)(corner[0] * side);
            b->uvs[v][1] = (int16_t)(corner[1] * side);
        }
        return;
    }
    const float to_texels = (float)(STRESS_TEXTURE_SIDE * STRESS_TEXTURE_REPEATS * one);
    for (int v = 0; v < vertex_count; v++) {
        b->uvs[v][0] = (int16_t)lroundf((b->positions[v].x + 0.5F) * to_texels);
        b->uvs[v][1] = (int16_t)lroundf((0.5F - b->positions[v].y) * to_texels);
    }
}

/* A cable's middle hangs this much of a unit below its ends. */
#define STRESS_CURVE_SAG         0.05F
/* The cables run down the plane between these heights, in units. */
#define STRESS_CURVE_TOP         0.45F
/* The mixed-width row brings alternate cables closer down the plane. */
#define STRESS_CURVE_NEAR        0.4F
#define STRESS_CURVE_OFFSCREEN_X 0.65F
#define STRESS_CURVE_OFFSCREEN_Y 0.16F
/* Radii cycle through these fractions of a unit: where the plane spans its
 * coverage of a quarter picture, about a third of a pixel wide to three, so
 * faded and opaque ribbons both draw. */
static const float stress_curve_radius[] = {1.0F / 1024.0F, 1.0F / 512.0F, 1.0F / 256.0F, 1.0F / 128.0F};
#define STRESS_CURVE_RADII ((int)(sizeof stress_curve_radius / sizeof stress_curve_radius[0]))
/* Alternate cables' colours. */
static const uint16_t stress_curve_colour[] = {RGB565BE(0x202830), RGB565BE(0xC0A070)};
#define STRESS_CURVE_COLOURS ((int)(sizeof stress_curve_colour / sizeof stress_curve_colour[0]))

size_t
stress_curve_bytes(const stress_params_t* p) {
    return (size_t)p->curve_count * (sizeof(r3d_curve_t) + (size_t)p->curve_knots * sizeof(r3d_curve_knot_t));
}

static int16_t
ticks(float units) {
    return (int16_t)lroundf(units * (float)STRESS_TICKS_PER_UNIT);
}

/* Cable `c`'s knot `k`, and the row's box grown to hold it. */
static r3d_curve_knot_t
cable_knot(const stress_params_t* p, int c, int k, float radius, r3d_curve_t* row) {
    const float down = (float)c / (float)(p->curve_count - 1);
    const float along =
        k == 1 && p->curve_first_inner > 0.0F ? p->curve_first_inner : (float)k / (float)(p->curve_knots - 1);
    const bool legacy = p->curve_width_px == 0.0F;
    const float top = p->curve_hidden_count == 0 ? STRESS_CURVE_TOP : STRESS_CURVE_OFFSCREEN_Y;
    const float x = c < p->curve_hidden_count ? STRESS_CURVE_OFFSCREEN_X + along : along - 0.5F;
    const bool near = legacy && c % 2 == 1;
    const vec3f_t at = {x, top - (2.0F * top * down) - (4.0F * STRESS_CURVE_SAG * along * (1.0F - along)),
                        p->curve_z + (near ? STRESS_CURVE_NEAR * down : 0.0F)};
    if (legacy) {
        radius = stress_curve_radius[(c / 2) % STRESS_CURVE_RADII];
    }
    const r3d_curve_knot_t knot = {ticks(at.x), ticks(at.y), ticks(at.z), (uint16_t)mathi_max(1, ticks(radius)),
                                   stress_curve_colour[c % STRESS_CURVE_COLOURS]};
    const int16_t xyz[3] = {knot.x, knot.y, knot.z};
    for (int a = 0; a < 3; a++) {
        const int lo = xyz[a] - (int)knot.radius;
        const int hi = xyz[a] + (int)knot.radius;
        row->lo[a] = (int16_t)(k == 0 ? lo : mathi_min(row->lo[a], lo));
        row->hi[a] = (int16_t)(k == 0 ? hi : mathi_max(row->hi[a], hi));
    }
    return knot;
}

r3d_curve_set_t
stress_curves(const stress_params_t* p, void* block) {
    r3d_curve_t* rows = block;
    r3d_curve_knot_t* knots = (r3d_curve_knot_t*)(void*)(rows + p->curve_count);
    const float span = (float)p->coverage_percent / STRESS_PERCENT * copy_share(p);
    const float lift = p->copies > 1 ? STRESS_CURVE_FRONT_LIFT : 0.0F;
    const float depth = 1.0F - lift - (span * p->curve_z);
    const float radius = p->curve_width_px * depth / (2.0F * (float)STRESS_CURVE_SHORT_PX * span);
    for (int c = 0; c < p->curve_count; c++) {
        rows[c] = (r3d_curve_t){.first = (uint16_t)(c * p->curve_knots), .count = (uint16_t)p->curve_knots};
        for (int k = 0; k < p->curve_knots; k++) {
            knots[(c * p->curve_knots) + k] = cable_knot(p, c, k, radius, &rows[c]);
        }
    }
    return r3d_curve_set_at(rows, (uint16_t)p->curve_count);
}
