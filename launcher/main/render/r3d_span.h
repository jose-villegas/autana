/*
 * r3d_span: a depth-tested, Gouraud-shaded (Gouraud 1971) triangle
 * filled into a caller's window of rows. Coverage is the top-left rule on
 * 1/16-pixel positions, decided in integers: triangles sharing an edge never
 * both fill or both miss a pixel. Depth is inverse depth in (0, 1], larger
 * nearer.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "build/build_variant.h"
#include "gfx/target/gfx_target.h"
#include "image/pixel/bayer.h"
#include "render/render_view.h"
#include "render/settings/render_settings.h"

/* Largest bounding-box side, in pixel centres, always filled flat; the small_fill gate and style apply only above it. */
#define R3D_SPAN_SMALL_MAX_SIDE 4

/* Resolved once per frame and shared read-only by row workers. */
typedef struct {
    uint8_t ceiling;
    uint8_t style; /* a small_fill_style_t, a byte so row workers read a small struct */
    uint8_t spread[SMALL_FILL_CEILING_MAX + 1];
} r3d_span_small_fill_t;

extern const r3d_span_small_fill_t r3d_span_small_fill_default;
void r3d_span_small_fill_resolve(r3d_span_small_fill_t* resolved, render_small_fill_settings_t fill);

typedef struct r3d_span_writer r3d_span_writer_t;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
typedef struct r3d_hidden_slice r3d_hidden_slice_t;
#endif

/* A fill's face colour by value, in the target's format, or this for the
 * vertex colours: never a pointer, so no caller's frame holds it in memory. */
#define R3D_SPAN_FACE_NONE UINT32_MAX

/* Where a triangle is filled: a render target whose colour is the panel's
 * own format, RGB565 with its two bytes swapped, so a framebuffer can be its
 * colour as it is, and whose depth is R3D_DEPTH_EMPTY where nothing was
 * drawn; and what a further attachment writes beside them. */
typedef struct r3d_span_target {
    const r3d_span_writer_t* writers; /* writer_count of them; none: colour and depth only */
    uint16_t writer_count;
    uint16_t clear;   /* the colour behind empty depth, which a coverage fill mixes over */
    bool skip_hidden; /* enable hidden-cluster tests and bound fill and writer depth */
    /* The draw's render_texture_settings_t: divide_px, affine_bend in
     * 1/RENDER_TEXTURE_BEND_STEPS texel, far_level and light_dither off. */
    uint8_t texture_divide_px;
    uint8_t texture_bend_steps;
    uint8_t texture_far_level : 7;
    bool texture_plain_light  : 1; /* a textured pixel takes its nearest light level */

    const r3d_span_small_fill_t* small_fill;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    const r3d_hidden_slice_t* hidden;
#endif

    int first_column; /* the window's first column; its attachments' width ends it, their pitch still a whole row's */

    union {
        gfx_target_t rows;
        GFX_TARGET_STORAGE(GFX_ATTACHMENTS_MAX) rows_storage;
    };
} r3d_span_target_t;

static inline int
r3d_span_first_column(const r3d_span_target_t* target) {
    return target->first_column;
}

static inline int
r3d_span_end_column(const r3d_span_target_t* target) {
    return target->rows.attachment[GFX_ATTACHMENT_COLOR].width;
}

/* Narrows `target` to columns [first, end) of its rows, the end as its
 * attachments' width. A shaded or solid triangle that starts inside them is
 * filled as in a whole draw; one the first column cuts takes a slower walk. */
static inline void
r3d_span_set_columns(r3d_span_target_t* target, int first, int end) {
    target->first_column = first;
    for (int i = 0; i < target->rows.count; i++) {
        target->rows.attachment[i].width = end;
    }
}

/* The screen mask's bit for pixel (x, y): its place in a 4x4 tile at absolute coordinates. */
#define R3D_SPAN_SCREEN_SIDE BAYER4_SIDE
#define R3D_SPAN_SCREEN_BIT(x, y)                                                                                      \
    ((((y) & (R3D_SPAN_SCREEN_SIDE - 1)) * R3D_SPAN_SCREEN_SIDE) + ((x) & (R3D_SPAN_SCREEN_SIDE - 1)))

_Static_assert(GFX_ATTACHMENTS_FURTHER_MAX <= UINT16_MAX, "attachment writers fit their count");
_Static_assert(RENDER_TEXTURE_DIVIDE_PX_MAX <= UINT8_MAX, "texture.divide_px fits its byte");
_Static_assert(RENDER_TEXTURE_BEND_MAX* RENDER_TEXTURE_BEND_STEPS <= UINT8_MAX, "texture.affine_bend fits its byte");
_Static_assert(RENDER_TEXTURE_LEVEL_MAX < 1 << 7, "texture.far_level fits its bits");

/* Sets `target`'s textured fill to `texture`. */
static inline void
r3d_span_set_texture(r3d_span_target_t* target, const render_texture_settings_t* texture) {
    target->texture_divide_px = (uint8_t)texture->divide_px;
    target->texture_bend_steps = (uint8_t)((texture->affine_bend * (float)RENDER_TEXTURE_BEND_STEPS) + 0.5F);
    target->texture_far_level = (uint8_t)texture->far_level;
    target->texture_plain_light = !texture->light_dither;
}

/* Colour and depth alone, rows [row0, row1) `width` wide, each buffer
 * starting at row0. */
static inline r3d_span_target_t
r3d_span_target(gfx_color_t* color, uint16_t* depth, int width, int row0, int row1) {
    r3d_span_target_t target = {.small_fill = &r3d_span_small_fill_default};
    const render_texture_settings_t texture = RENDER_SETTINGS_DEFAULT.texture;
    r3d_span_set_texture(&target, &texture);
    gfx_target_of_color_depth(&target.rows, color, depth, width, row1 - row0, row0);
    assert(target.rows.attachment[GFX_ATTACHMENT_DEPTH].pitch == target.rows.attachment[GFX_ATTACHMENT_COLOR].pitch);
    return target;
}

/* A further attachment's part in a fill, chosen once per draw: after each
 * span's colour and depth, `span` is called with the span's depth, 16.8 at
 * x_first and stepping dz a pixel, so it can find the pixels this triangle
 * won (depth == z >> R3D_DEPTH_SHIFT) and write its own there. A map that
 * needs more than depth and a value per draw, such as normals, rebuilds it in
 * its resolve. */
/* What a writer adds to its value for each part it draws. */
typedef enum {
    R3D_SPAN_STEP_NONE,     /* one value for the whole draw */
    R3D_SPAN_STEP_CLUSTER,  /* the drawn cluster's index */
    R3D_SPAN_STEP_TRIANGLE, /* the drawn triangle's index */
} r3d_span_step_t;

struct r3d_span_writer {
    void (*span)(const r3d_span_writer_t* writer, const gfx_target_t* rows, int y, int x_first, int x_last, int32_t z,
                 int32_t dz);
    int attachment;       /* the index it writes, in `rows` */
    r3d_span_step_t step; /* what is added to `value` per draw */
    uint32_t value;       /* what this draw writes, in the attachment's own meaning */
};

/* The depth encoding: inverse depth scaled to 16 bits, so a larger value is
 * nearer. A cleared buffer holds R3D_DEPTH_EMPTY, infinitely far, which no
 * drawn pixel can equal. */
#define R3D_DEPTH_EMPTY    0
#define R3D_DEPTH_NEAREST  UINT16_MAX
/* A span walks depth as 16.8: the 16-bit depth is z >> R3D_DEPTH_SHIFT. */
#define R3D_DEPTH_SHIFT    8

#define R3D_SUBPIXEL_SHIFT 4
#define R3D_SUBPIXEL       (1 << R3D_SUBPIXEL_SHIFT)
/* Every coordinate r3d_span_triangle() takes is inside +-R3D_SPAN_RANGE
 * subpixels (1024 pixels), which keeps each edge's arithmetic in 32 bits. */
#define R3D_SPAN_RANGE     (1 << 14)

typedef struct {
    int32_t x, y;  /* screen position in subpixels; pixel i's centre is at R3D_SUBPIXEL i + R3D_SUBPIXEL / 2 */
    float z;       /* inverse depth, (0, 1] */
    float r, g, b; /* 0..255 */
} r3d_span_vertex_t;

void r3d_span_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                       const r3d_span_vertex_t* c);
void r3d_span_triangle_solid(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                             const r3d_span_vertex_t* c, uint16_t color);

/* The solid fill in one colour, the corners' mean, capped as
 * r3d_span_capped_triangle() when target->skip_hidden, then the target's
 * writers over it. */
void r3d_span_triangle_mean(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                            const r3d_span_vertex_t* c);

/* Either fill, `face` R3D_SPAN_FACE_NONE or its colour, writing no depth nearer than
 * r3d_span_depth_limit() of the nearest vertex: what a skip of whole clusters
 * behind drawn depth relies on. */
void r3d_span_capped_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                              const r3d_span_vertex_t* c, uint32_t face);

/* Right after either fill of the same triangle into the same target: its
 * writers over the pixels it covers. `solid` must say whether that fill used a
 * face colour: the small-triangle choice depends on it, and the writers must
 * take the same path as the fill, including the vertex limit when target->skip_hidden.
 * A caller with no writers never calls it, so the fill itself carries none
 * of their cost. */
void r3d_span_triangle_write(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                             const r3d_span_vertex_t* c, bool solid);

#define R3D_SPAN_COVERAGE_FULL   UINT8_MAX
#define R3D_SPAN_COVERAGE_OPAQUE (R3D_SPAN_COVERAGE_FULL + 1U)
#define R3D_SPAN_RIBBON_CORNERS  4
#define R3D_SPAN_LINE_ENDS       2

typedef struct {
    int16_t x, y;
    float z;
} r3d_span_ribbon_vertex_t;

/* Walks rows of a convex ribbon. False leaves exceptional geometry for the triangle fill. */
bool r3d_span_ribbon(const r3d_span_target_t* target, const r3d_span_ribbon_vertex_t corners[R3D_SPAN_RIBBON_CORNERS],
                     recti_t box, uint16_t color, unsigned coverage);

/* A fixed-point line between subpixel ends (Bresenham 1965, here a DDA), reaching half a pixel past each end. Draws
 * one pixel per row or column within the target's window, stepping depth between the ends.
 * Coverage follows r3d_span_triangle_cover(), with R3D_SPAN_COVERAGE_OPAQUE for solid pixels. */
void r3d_span_line(const r3d_span_target_t* target, const r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS],
                   uint16_t color, unsigned coverage, bool columns);

/* `color` mixed by `coverage` over what is behind it, where depth tested; the depth stays, but an empty pixel
 * takes the mix over target->clear and the triangle's depth, so it is shown. */
void r3d_span_triangle_cover(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                             const r3d_span_vertex_t* c, uint16_t color, unsigned coverage);
/* Either fill, or with `write` the target's writers, through a screen mask:
 * bit R3D_SPAN_SCREEN_BIT(x, y) set draws that pixel, a clear bit skips it.
 * With target->skip_hidden, steep slivers respect their vertex limit.
 * The fast fills test no mask. */
void r3d_span_screen_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                              const r3d_span_vertex_t* c, uint32_t face, uint16_t mask, bool write);

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Whether the fill's quantized colour planes have no steps. */
bool r3d_span_uniform(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c);
#endif
