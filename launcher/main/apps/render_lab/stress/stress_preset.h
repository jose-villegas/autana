/* stress_preset: deterministic copy layouts and generated surfaces for renderer workloads. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "math/linear/transformf.h"
#include "math/linear/vec3f.h"
#include "render/curve/r3d_curve.h"
#include "render/dynamic/r3d_dynamic_mesh.h"
#include "render/texture/r3d_texture.h"
#include "scene/scene.h"

typedef enum {
    STRESS_SHAPE_PLANE,        /* primitive_plane(): a square facing the camera */
    STRESS_SHAPE_SPHERE,       /* primitive_sphere(): closed, half of it facing away */
    STRESS_SHAPE_CUBE,         /* primitive_cube(): closed, its back face facing away */
    STRESS_SHAPE_CYLINDER,     /* primitive_cylinder(): its axis toward the camera, an end's fan of slivers in view */
    STRESS_SHAPE_GRID,         /* independent triangle corners on a tessellated square */
    STRESS_SHAPE_CARD,         /* perforated square with uneven tessellation */
    STRESS_SHAPE_FOLIAGE,      /* a bush: `cuts` small square cards scattered, turned and overlapping several deep */
    STRESS_SHAPE_RAILING_BARS, /* the railing mask's rails and bars as geometry: a thin quad each */
} stress_shape_t;

typedef enum {
    STRESS_SURFACE_BANDED,    /* still colour bands up the copy, each triangle's corners close */
    STRESS_SURFACE_WAVE,      /* the bands run up it, pushing it out: the mesh made again every frame */
    STRESS_SURFACE_NOISY,     /* neighbouring vertices at opposite colours: every triangle's corners far apart */
    STRESS_SURFACE_MIXED,     /* alternating uniform and stepped triangle colours */
    STRESS_SURFACE_CARD,      /* procedural texture sampled at each corner */
    STRESS_SURFACE_UNIFORM,   /* one colour at every corner: zero colour steps, filled uniform */
    STRESS_SURFACE_STATIC,    /* the pack's own static mesh asset per copy, nothing generated */
    STRESS_SURFACE_TWO_SIDED, /* banded, and drawn from both sides: nothing faces away */
    STRESS_SURFACE_CARVED,    /* the pack's carved prop, baked with its levels of detail, each copy picking its own */
    STRESS_SURFACE_TEXTURED,  /* banded light under a generated INDEX4 brick texture (render/texture) */
    STRESS_SURFACE_CONTACT_BLOBS,    /* static floor pads with contact discs */
    STRESS_SURFACE_SKINNED_SH_BLOBS, /* animated pack skins with sampled irradiance and contact discs */
    STRESS_SURFACE_MASKED,           /* banded light, each foliage card cut by a generated MASK1 texture */
    STRESS_SURFACE_HINGED,           /* the butterfly pack's body and two wings per copy, hinges turned every frame */
    STRESS_SURFACE_RAILING,          /* banded light, each railing card cut by a generated MASK1 railing */

    STRESS_SURFACE_CURVES, /* banded, carrying thin curves the view draws (stress_curves()) */
} stress_surface_t;

typedef enum {
    STRESS_LAYOUT_WALL,           /* side by side in one plane, apart: nothing covers anything */
    STRESS_LAYOUT_STACK,          /* one behind another, each the arrangement's size: depth complexity = copies */
    STRESS_LAYOUT_OCCLUDING_PAIR, /* a far mesh, then a wall nearer: both roots reach behind the eye */
} stress_layout_t;

enum { STRESS_OCCLUSION_FAR, STRESS_OCCLUSION_WALL };

/* Copies in the occluding pair: the far mesh and the wall. */
#define STRESS_OCCLUSION_COPIES     2

/* Pack key for the hinged presets. */
#define STRESS_BUTTERFLY_SCENE      "butterfly"
/* Copies in the full hinged wall. */
#define STRESS_BUTTERFLY_COPIES     32
/* Copies in the sparse hinged wall. */
#define STRESS_FEW_BUTTERFLY_COPIES 4
#define STRESS_SKINNED_COPIES       6
#define STRESS_CONTACT_BLOB_COPIES  24

#define STRESS_SCENE                "stress"
#define STRESS_CAMERA               "camera"
#define STRESS_ORBIT_CLIP           "orbit"
#define STRESS_CAMERA_CULLED        "culled"
#define STRESS_CAMERA_NEAR          "near"
#define STRESS_CAMERA_SWEEP         "sweep"
#define STRESS_RING_SCENE           "stress_ring"

/* A tunable a preset draws under, by the name SET gives it (core/tune.h),
 * for a path only a setting selects. */
typedef struct {
    const char* name;
    int32_t value;
} stress_setting_t;

/* The most settings one preset sets; a NULL name ends a shorter list. */
#define STRESS_SETTINGS_MAX 3

typedef struct {
    stress_shape_t shape;
    int cuts; /* the shape's tessellation: subdivisions, sphere rings or cylinder segments */
    int copies;
    stress_layout_t layout;
    int coverage_percent; /* how much of the picture's short side the arrangement spans */
    stress_surface_t surface;
    const char* camera;
    int perf_poses;    /* poses the stress perf suite replays; a held camera repeats its pose */
    bool record;       /* the stress perf suite runs the frame recorder over it: its stage too */
    const char* scene; /* the pack shown: NULL is STRESS_SCENE's copy pool, another its own meshes as placed */
    scene_contact_shape_t contact_shape;
    bool contact_warp;
    bool hold_camera; /* a fixed pose in the scene and every perf sample */
    bool skip_hidden; /* its camera skips clusters behind drawn depth, as a baked family's may */
    stress_setting_t settings[STRESS_SETTINGS_MAX]; /* set on entering, put back on leaving */
    int curve_count, curve_knots;
    float curve_width_px; /* at the default short side, before any extra wall distance */
    float curve_z;        /* depth in mesh units relative to the plane */
    int curve_hidden_count;
    float curve_first_inner; /* fraction along the cable, zero for even spacing */
    float wall_depth_factor; /* zero for a wall at the origin */
} stress_params_t;

/* X(ID, key, surface): each preset, its key the scene key's suffix and its
 * menu label. stress_presets gives each its shape and layout, one row per
 * ID. The scene table and every test expand it; the render_lab tools README
 * names the option each is the loss case of. */
#define STRESS_PRESETS(X)                                                                                              \
    X(OPEN, "open", BANDED)                                                                                            \
    X(STACK, "stack", BANDED)                                                                                          \
    X(TINY_COPIES, "tiny-copies", BANDED)                                                                              \
    X(BIG_TRIS, "big-tris", BANDED)                                                                                    \
    X(PER_FRAME, "per-frame", WAVE)                                                                                    \
    X(TWO_SIDED, "two-sided", TWO_SIDED)                                                                               \
    X(NOISY_TINY, "noisy-tiny", NOISY)                                                                                 \
    X(MIX, "mix", MIXED)                                                                                               \
    X(STATIC_COPIES, "static-copies", STATIC)                                                                          \
    X(UNIFORM_MID, "uniform-mid", UNIFORM)                                                                             \
    X(UNIFORM_FULL, "uniform-full", UNIFORM)                                                                           \
    X(CARD, "card", CARD)                                                                                              \
    X(CULLED, "culled", BANDED)                                                                                        \
    X(NEAR, "near", BANDED)                                                                                            \
    X(FEW_COPIES, "few-copies", BANDED)                                                                                \
    X(CARVED_NEAR, "carved-near", CARVED)                                                                              \
    X(CARVED_FAR, "carved-far", CARVED)                                                                                \
    X(TEXTURED, "textured", TEXTURED)                                                                                  \
    X(TEXTURED_FAR, "textured-far", TEXTURED)                                                                          \
    X(FOLIAGE_NEAR, "foliage-near", MASKED)                                                                            \
    X(FOLIAGE_NEAR_OPAQUE, "foliage-near-opaque", TEXTURED)                                                            \
    X(FOLIAGE_FAR, "foliage-far", MASKED)                                                                              \
    X(FOLIAGE_FAR_OPAQUE, "foliage-far-opaque", TEXTURED)                                                              \
    X(RAILING_NEAR, "railing-near", RAILING)                                                                           \
    X(RAILING_NEAR_BARS, "railing-near-bars", BANDED)                                                                  \
    X(RAILING_FAR, "railing-far", RAILING)                                                                             \
    X(RAILING_FAR_BARS, "railing-far-bars", BANDED)                                                                    \
    X(SKINNED_SH_BLOBS, "skinned-sh-blobs", SKINNED_SH_BLOBS)                                                          \
    X(SKINNED_FEET_BLOBS, "skinned-feet-blobs", SKINNED_SH_BLOBS)                                                      \
    X(SKINNED_SILHOUETTE_WARPED, "skinned-silhouette-warped", SKINNED_SH_BLOBS)                                        \
    X(SKINNED_SILHOUETTE_BLOBS, "skinned-silhouette-blobs", SKINNED_SH_BLOBS)                                          \
    X(SKINNED_BLOB_WARPED, "skinned-blob-warped", SKINNED_SH_BLOBS)                                                    \
    X(CONTACT_BLOBS, "contact-blobs", CONTACT_BLOBS)                                                                   \
    X(BUTTERFLIES, "butterflies", HINGED)                                                                              \
    X(FEW_BUTTERFLIES, "few-butterflies", HINGED)                                                                      \
    X(RECORD, "record", WAVE)                                                                                          \
    X(CULL_SETUP, "cull-setup", BANDED)                                                                                \
    X(BAKED_TREE, "baked-tree", STATIC)                                                                                \
    X(SMALL_GRAIN, "small-grain", BANDED)                                                                              \
    X(SMALL_DITHER, "small-dither", NOISY)                                                                             \
    X(SMALL_OFF, "small-off", BANDED)                                                                                  \
    X(STACK_SKIP, "stack-skip", BANDED)                                                                                \
    X(OCCLUSION_ORDER, "occlusion-order", BANDED)                                                                      \
    X(SLIVER_SKIP, "sliver-skip", BANDED)                                                                              \
    X(CARVED_BLEND, "carved-blend", CARVED)                                                                            \
    X(SETTLE, "settle", TEXTURED)                                                                                      \
    X(CURVES, "curves", CURVES)                                                                                        \
    X(CURVE_CABLES, "curve-cables", CURVES)                                                                            \
    X(CURVE_HAIRS, "curve-hairs", CURVES)                                                                              \
    X(CURVE_FAR, "curve-far", CURVES)                                                                                  \
    X(CURVE_INSTANCES, "curve-instances", CURVES)                                                                      \
    X(CURVE_DEPTH_FIT, "curve-depth-fit", CURVES)                                                                      \
    X(CURVE_OFFSCREEN, "curve-offscreen", CURVES)                                                                      \
    X(CURVE_DISTANT, "curve-distant", CURVES)                                                                          \
    X(CURVE_DENSE, "curve-dense", CURVES)                                                                              \
    X(BATCH_COPIES, "batch-copies", STATIC)

#define STRESS_PRESET_ID(id_, ...) STRESS_##id_,

typedef enum { STRESS_PRESETS(STRESS_PRESET_ID) STRESS_PRESET_COUNT } stress_preset_t;

extern const stress_params_t stress_presets[STRESS_PRESET_COUNT];

static inline bool
stress_skinned(const stress_params_t* p) {
    return p->surface == STRESS_SURFACE_SKINNED_SH_BLOBS;
}

/* Whether a surface's mesh is made again every frame: a constant
 * expression, so a static table can read it. */
#define STRESS_SURFACE_IS_PER_FRAME(surface_) ((surface_) == STRESS_SURFACE_WAVE)
#define STRESS_SURFACE_GENERATES_FRAMES(surface_)                                                                      \
    (!STRESS_SURFACE_IS_PER_FRAME(surface_) && (surface_) != STRESS_SURFACE_HINGED)

static inline bool
stress_per_frame(const stress_params_t* p) {
    return STRESS_SURFACE_IS_PER_FRAME(p->surface);
}

/* Whether a preset shows a mesh baked into the pack rather than one it generates. */
static inline bool
stress_baked(const stress_params_t* p) {
    return p->surface == STRESS_SURFACE_STATIC || p->surface == STRESS_SURFACE_CARVED
           || p->surface == STRESS_SURFACE_HINGED;
}

/* A copy's mesh: the shape's vertex and triangle counts. */
int stress_vertex_count(const stress_params_t* p);
int stress_triangle_count(const stress_params_t* p);

/* Whether a preset draws its triangles textured. */
static inline bool
stress_textured(const stress_params_t* p) {
    return p->surface == STRESS_SURFACE_TEXTURED || p->surface == STRESS_SURFACE_MASKED
           || p->surface == STRESS_SURFACE_RAILING;
}

/* What stress_source() writes into: stress_vertex_count() positions and
 * colours, stress_triangle_count() triangles, and for a textured preset
 * stress_vertex_count() UVs (NULL otherwise). */
typedef struct {
    vec3f_t* positions;
    uint8_t (*colors)[3];
    uint16_t (*triangles)[3];
    int16_t (*uvs)[2];
} stress_buffers_t;

/* Positions are stored at this many ticks per unit: a unit shape and its
 * wave stay inside int16. */
#define STRESS_TICKS_PER_UNIT 16384

/* A copy's mesh `t_ms` into its wave, which only a per-frame preset reads:
 * the unit shape coloured as its surface says, and for a per-frame preset
 * pushed out along its normal by the wave. False when the shape cannot be
 * made. Equal arguments give equal bytes. */
bool stress_source(const stress_params_t* p, uint32_t t_ms, const stress_buffers_t* b, r3d_mesh_source_t* out);

/* Where perf pose `pose` sits along a camera clip of `duration_ms`: pose i of
 * perf_poses is i / perf_poses of the way, the poses the perf suite replays. */
uint32_t stress_pose_ms(const stress_params_t* p, uint32_t duration_ms, int pose);

/* Where the arrangement is seen from: the camera's distance from the
 * origin, which it looks at, and its lens's half field of view across the
 * picture's short side, as a tangent. */
typedef struct {
    float distance;
    float half_fov_short_tan;
} stress_framing_t;

/* Copy `copy`'s place in the arrangement's frame, whose +z faces the
 * camera: a WALL in the plane z = 0 about the origin, a STACK from z = 0
 * away from the camera, either spanning coverage_percent of what the camera
 * sees across the picture's short side at the origin. */
transformf_t stress_copy_place(const stress_params_t* p, int copy, stress_framing_t framing);

/* The longest side of a front copy's tessellation, in pixels of a picture
 * whose short side is `short_px`, seen square on: the size the preset's
 * triangles are drawn at. */
float stress_cut_px(const stress_params_t* p, int short_px);

/* The generated mesh used by a copy. Curve walls put their curves on the first copy alone. */
int stress_copy_mesh(const stress_params_t* p, int copy);

/* Mixed copies cycle through tessellations; half their triangles have equal corner colours. */
#define STRESS_MIX_LEVELS         4
#define STRESS_MIX_UNIFORM_PERIOD 2
stress_params_t stress_copy_params(const stress_params_t* p, int copy);

/* A plane repeats the brick STRESS_TEXTURE_REPEATS times. A foliage card
 * spans one brick or a perforated MASK1 disc with about 0.7 coverage.
 * The disc keeps that coverage through its mips. */
#define STRESS_TEXTURE_SIZE_LOG2 6
#define STRESS_TEXTURE_REPEATS   3
#define STRESS_MASK_SIZE_LOG2    5

/* The railing mask, STRESS_MASK_SIZE_LOG2 texels a side: a rail
 * STRESS_RAILING_RAIL texels tall STRESS_RAILING_INSET in from the top and
 * from the bottom, and between them STRESS_RAILING_BARS bars one texel wide,
 * STRESS_RAILING_PITCH apart from STRESS_RAILING_INSET in. A one-cut plane
 * draws it as a card; the bars twin draws its parts as geometry. */
#define STRESS_RAILING_BARS      8
#define STRESS_RAILING_PITCH     4
#define STRESS_RAILING_INSET     1
#define STRESS_RAILING_RAIL      2

/* The entry's bytes, and the entry written into `ltex`, that many long. */
size_t stress_texture_bytes(stress_surface_t surface);
void stress_texture_write(stress_surface_t surface, uint8_t* ltex);

/* The curves preset's thin curves: STRESS_CURVE_COUNT cables of
 * STRESS_CURVE_KNOTS knots sagging across its plane, half on it and half
 * toward the camera, from a sub-pixel width that fades to an opaque one. */
#define STRESS_CURVE_COUNT 256
#define STRESS_CURVE_KNOTS 4

static inline bool
stress_draws_curves(const stress_params_t* p) {
    return p->surface == STRESS_SURFACE_CURVES;
}

/* The bytes stress_curves() writes: the rows, their knots right after them, as an LCRV entry holds them. */
size_t stress_curve_bytes(const stress_params_t* p);

/* Writes the curves into `block`, stress_curve_bytes() long and aligned for
 * r3d_curve_t, in the mesh's position ticks; returns them as
 * r3d_curve_set_at() describes them. Equal calls give equal bytes. */
r3d_curve_set_t stress_curves(const stress_params_t* p, void* block);
