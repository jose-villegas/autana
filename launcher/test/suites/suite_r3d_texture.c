#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "asset/asset_pack.h"
#include "collections/bits.h"
#include "collections/bytes.h"
#include "collections/bytes_write.h"
#include "core/memory.h"
#include "image/pixel/bayer.h"
#include "image/pixel/rgb565.h"
#include "math/scalar/mathi.h"
#include "math/scalar/rng.h"
#include "r3d_pixel_lens.h"
#include "raster_rig.h"
#include "render/lod/r3d_lod.h"
#include "render/path/r3d_path.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_span.h"
#include "render/r3d_span_internal.h"
#include "render/texture/r3d_span_textured_internal.h"
#include "render/texture/r3d_texture.h"
#include "render/texture/r3d_texture_scale.h"
#include "render/texture/r3d_texture_tint.h"
#include "suites.h"
#include "test_alloc.h"
#include "test_pack.h"
#include "unity.h"

#define SIDE         48
#define PIXELS       (SIDE * SIDE)
#define TARGETS      3 /* each a colour and a depth buffer */
#define TEX_LOG2     3
#define TEX_SIDE     (1 << TEX_LOG2)
#define TEX_LEVELS   3
#define PALETTE_OFF  R3D_TEXTURE_HEADER_SIZE
#define TEXELS_OFF   (PALETTE_OFF + (R3D_TEXTURE_COLOURS * R3D_TEXTURE_PALETTE_STRIDE))
#define TEX_BYTES    (TEXELS_OFF + 32 + 8 + 2)
#define RANDOM_SEED  4111U
#define RANDOM_TRIS  300
#define WHITE_INDEX  15
#define MEAN_INDEX   8 /* i * 16 == R3D_TEXTURE_ONE */
#define TINT_GREY    128
#define NEAR_DEPTH   0.5F
#define DEPTH_SPREAD 64

static uint16_t* buffers; /* colour then depth, twice */
static uint8_t* ltex;
static r3d_texture_t* texture;
static uint8_t* mask_ltex;          /* a MASK1 entry, when a test builds one */
static r3d_texture_t* mask_texture; /* ... and what it opens to */
static bool* marks;                 /* the pixels mark_won() saw won, SIDE a row */

static void
cleanup(void) {
    free(buffers);
    free(ltex);
    free(texture);
    free(mask_ltex);
    free(mask_texture);
    free(marks);
    buffers = NULL;
    ltex = NULL;
    texture = NULL;
    mask_ltex = NULL;
    mask_texture = NULL;
    marks = NULL;
}

/* An 8x8 INDEX4 texture with two mips: texel (x, y) of level 0 holds
 * index (x + y) & 15, each mip the index of its level; colour i is i * 16
 * in every channel, 15 being 1.0 white. */
static void
write_ltex(uint8_t* b) {
    memset(b, 0, TEX_BYTES);
    bytes_write_u16(b + R3D_TEXTURE_AT_VERSION, R3D_TEXTURE_VERSION);
    bytes_write_u16(b + R3D_TEXTURE_AT_FORMAT, R3D_TEXTURE_INDEX4);
    b[R3D_TEXTURE_AT_SIZE_LOG2] = TEX_LOG2;
    b[R3D_TEXTURE_AT_LEVELS] = TEX_LEVELS;
    b[R3D_TEXTURE_AT_TINT] = TINT_GREY;
    b[R3D_TEXTURE_AT_TINT + 1] = TINT_GREY;
    b[R3D_TEXTURE_AT_TINT + 2] = TINT_GREY;
    bytes_write_u32(b + R3D_TEXTURE_AT_PALETTE_OFF, PALETTE_OFF);
    bytes_write_u32(b + R3D_TEXTURE_AT_TEXELS_OFF, TEXELS_OFF);
    for (int i = 0; i < R3D_TEXTURE_COLOURS; i++) {
        const uint8_t level = i == WHITE_INDEX ? R3D_TEXTURE_ONE : (uint8_t)(i * 16);
        memset(b + PALETTE_OFF + (i * R3D_TEXTURE_PALETTE_STRIDE), level, 3);
    }
    uint8_t* at = b + TEXELS_OFF;
    for (int l = 0; l < TEX_LEVELS; l++) {
        const int side = TEX_SIDE >> l;
        for (int y = 0; y < side; y++) {
            for (int x = 0; x < side; x++) {
                const int o = (y * side) + x;
                const int index = l == 0 ? (x + y) & 15 : l;
                at[o >> 1] |= (uint8_t)(index << ((o & 1) * 4));
            }
        }
        at += (side * side) / 2;
    }
}

static void
fixture(void) {
    buffers = calloc((size_t)PIXELS * 2 * TARGETS, sizeof *buffers);
    ltex = malloc(TEX_BYTES);
    texture = malloc(sizeof *texture);
    suite_set_test_cleanup(cleanup);
    TEST_ASSERT_NOT_NULL(buffers);
    TEST_ASSERT_NOT_NULL(ltex);
    TEST_ASSERT_NOT_NULL(texture);
    write_ltex(ltex);
    const asset_view_t view = {ltex, TEX_BYTES};
    TEST_ASSERT_EQUAL(ASSET_OK, r3d_texture_from_asset(&view, texture));
}

static r3d_span_target_t
target_at(int which) {
    uint16_t* color = buffers + (which * 2 * PIXELS);
    return r3d_span_target(color, color + PIXELS, SIDE, 0, SIDE);
}

static void
clear(void) {
    memset(buffers, 0, sizeof(*buffers) * PIXELS * 2 * TARGETS);
}

static r3d_span_vertex_t
vertex(float x, float y, float z, float grey) {
    return (r3d_span_vertex_t){r3d_span_snap(x), r3d_span_snap(y), z, grey, grey, grey};
}

/* The triangle over the target's top-left half, every corner `grey`, drawn
 * into target `which` with the corners' `uv`, levels from `far_level` on
 * drawn untextured (0: none). */
static void
draw_corner_far(int which, float grey, const vec2f_t uv[3], int far_level) {
    r3d_span_target_t target = target_at(which);
    target.texture_far_level = (uint8_t)far_level;
    const r3d_span_vertex_t a = vertex(0, 0, 0.5F, grey), b = vertex(SIDE, 0, 0.5F, grey),
                            c = vertex(0, SIDE, 0.5F, grey);
    r3d_span_textured_triangle(&target, &a, &b, &c, uv, texture);
}

static void
draw_corner(int which, float grey, const vec2f_t uv[3]) {
    draw_corner_far(which, grey, uv, 0);
}

#if R3D_PATHS
static void
test_a_hidden_texture_skips_the_row_walk(void) {
    fixture();
    clear();
    r3d_span_target_t target = target_at(0);
    target.skip_hidden = true;
    const r3d_span_vertex_t a = vertex(0, 0, 0.5F, 128), b = vertex(SIDE, 0, 0.5F, 128), c = vertex(0, SIDE, 0.5F, 128);
    const vec2f_t uv[3] = {0};
    uint16_t* depth = buffers + PIXELS;
    for (int i = 0; i < PIXELS; i++) {
        depth[i] = R3D_DEPTH_NEAREST;
    }
    const uint64_t before = r3d_path_hits("texture.affine");
    r3d_span_textured_triangle(&target, &a, &b, &c, uv, texture);
    TEST_ASSERT_EQUAL_UINT(0, r3d_path_hits("texture.affine") - before);
    depth[0] = R3D_DEPTH_EMPTY;
    r3d_span_textured_triangle(&target, &a, &b, &c, uv, texture);
    TEST_ASSERT_EQUAL_UINT(1, r3d_path_hits("texture.affine") - before);
    TEST_ASSERT_GREATER_THAN_UINT16(R3D_DEPTH_EMPTY, depth[0]);
}
#endif

static void
random_triangle(rng_t* random, r3d_span_vertex_t v[3], vec2f_t uv[3]) {
    for (int k = 0; k < 3; k++) {
        v[k] = (r3d_span_vertex_t){(int32_t)rng_below(random, (SIDE + 16) * R3D_SUBPIXEL) - (8 * R3D_SUBPIXEL),
                                   (int32_t)rng_below(random, (SIDE + 16) * R3D_SUBPIXEL) - (8 * R3D_SUBPIXEL),
                                   NEAR_DEPTH + ((float)rng_below(random, DEPTH_SPREAD) / 4096.0F),
                                   (float)rng_below(random, 256),
                                   (float)rng_below(random, 256),
                                   (float)rng_below(random, 256)};
        uv[k] = (vec2f_t){(float)rng_below(random, 64) - 32.0F, (float)rng_below(random, 64) - 32.0F};
    }
}

/* Every pixel a plain fill draws a textured fill draws, and no other: the
 * same edges decide coverage. Depth stays in a narrow band, as a sliver's
 * steeper depth step is clamped by the plain fill (its STEP_MAX) and can
 * leave it writing depth 0. */
static void
test_textured_covers_what_plain_covers(void) {
    fixture();
    rng_t random;
    rng_seed(&random, RANDOM_SEED);
    for (int t = 0; t < RANDOM_TRIS; t++) {
        r3d_span_vertex_t v[3];
        vec2f_t uv[3];
        random_triangle(&random, v, uv);
        clear();
        const r3d_span_target_t plain = target_at(0);
        const r3d_span_target_t textured = target_at(1);
        r3d_span_triangle(&plain, &v[0], &v[1], &v[2]);
        r3d_span_textured_triangle(&textured, &v[0], &v[1], &v[2], uv, texture);
        for (int i = 0; i < PIXELS; i++) {
            TEST_ASSERT_EQUAL_MESSAGE(buffers[PIXELS + i] != R3D_DEPTH_EMPTY,
                                      buffers[(3 * PIXELS) + i] != R3D_DEPTH_EMPTY, "coverage differs");
        }
    }
}

/* Two triangles sharing an edge, each filled alone, cover their square with
 * no pixel in both and none missed: the square a plain fill of both covers. */
static void
test_shared_edge_neither_cracks_nor_overlaps(void) {
    fixture();
    const vec2f_t uv[3] = {{0, 0}, {8, 0}, {8, 8}};
    const r3d_span_vertex_t a = vertex(3.3F, 2.7F, 0.5F, 100), b = vertex(41.1F, 5.2F, 0.5F, 100),
                            c = vertex(38.6F, 44.9F, 0.5F, 100), d = vertex(1.4F, 40.3F, 0.5F, 100);
    clear();
    const r3d_span_target_t first = target_at(0);
    const r3d_span_target_t second = target_at(1);
    r3d_span_textured_triangle(&first, &a, &b, &c, uv, texture);
    r3d_span_textured_triangle(&second, &a, &c, &d, uv, texture);
    bool* covered = calloc(PIXELS, sizeof *covered);
    TEST_ASSERT_NOT_NULL(covered);
    int overlap = 0;
    int textured = 0;
    for (int i = 0; i < PIXELS; i++) {
        const bool one = buffers[PIXELS + i] != R3D_DEPTH_EMPTY;
        const bool two = buffers[(3 * PIXELS) + i] != R3D_DEPTH_EMPTY;
        overlap += one && two;
        covered[i] = one || two;
        textured += covered[i];
    }
    clear();
    const r3d_span_target_t plain = target_at(0);
    r3d_span_triangle(&plain, &a, &b, &c);
    r3d_span_triangle(&plain, &a, &c, &d);
    int mismatched = 0;
    for (int i = 0; i < PIXELS; i++) {
        mismatched += covered[i] != (buffers[PIXELS + i] != R3D_DEPTH_EMPTY);
    }
    free(covered);
    TEST_ASSERT_GREATER_THAN(0, textured);
    TEST_ASSERT_EQUAL(0, overlap);
    TEST_ASSERT_EQUAL(0, mismatched);
}

/* One texel a pixel along x, constant v, under the brightest light: each
 * pixel shows the texel under its centre, its colour index times the mean
 * grey's albedo, within the colormap's last level. */
static void
test_affine_samples_the_texel_under_each_centre(void) {
    fixture();
    const float grey = 255.0F;
    const vec2f_t uv[3] = {{0, 0.5F}, {SIDE, 0.5F}, {0, 0.5F}};
    clear();
    draw_corner(0, grey, uv);
    for (int x = 0; x < SIDE / 2; x++) {
        const int index = x & (TEX_SIDE - 1);
        const int expected = index == WHITE_INDEX ? 255 : mathi_min((index * 16 * 255) / R3D_TEXTURE_ONE, 255);
        const uint16_t native = rgb565_swap(buffers[x]);
        TEST_ASSERT_INT_WITHIN(1, expected >> 3, (int)rgb565_r5(native));
        TEST_ASSERT_INT_WITHIN(1, expected >> 2, (int)rgb565_g6(native));
    }
}

/* Four texels a pixel picks level 2, whose texels all hold index 2. */
static void
test_minified_triangle_takes_the_matching_level(void) {
    fixture();
    const vec2f_t uv[3] = {{0, 0}, {4 * SIDE, 0}, {0, 4 * SIDE}};
    clear();
    draw_corner(0, UINT8_MAX, uv);
    const int expected = (2 * 16 * 255) / R3D_TEXTURE_ONE;
    TEST_ASSERT_INT_WITHIN(1, expected >> 2, (int)rgb565_g6(rgb565_swap(buffers[(4 * SIDE) + 4])));
}

/* The fixture's level 2: a minified corner's uv, four texels a pixel, its
 * level 2 texels all index 2, at bytes from LEVEL_2_OFF. */
#define LEVEL_2       2
#define LEVEL_2_OFF   (TEXELS_OFF + 32 + 8)
#define LEVEL_2_BYTES 2
#define FAR_GREY      180.0F /* a light between levels, so the dither shows */
#define DARK_INDEX    1      /* a colour far from the mean */
static const vec2f_t minified[3] = {{0, 0}, {4 * SIDE, 0}, {0, 4 * SIDE}};

/* Corner greys apart, so their mean is none of them. */
#define FAR_GREY_A 60.0F
#define FAR_GREY_B 120.0F
#define FAR_GREY_C 240.0F

/* A level from far_level on draws one colour, its corners' mean, over the
 * pixels the solid fill covers, and reads no texel: its texels are made dark
 * first. */
static void
test_a_far_level_draws_flat_in_its_corners_mean(void) {
    fixture();
    clear();
    const r3d_span_vertex_t a = vertex(0, 0, 0.5F, FAR_GREY_A), b = vertex(SIDE, 0, 0.5F, FAR_GREY_B),
                            c = vertex(0, SIDE, 0.5F, FAR_GREY_C);
    const float mean = (FAR_GREY_A + FAR_GREY_B + FAR_GREY_C) / 3.0F; /* magic: three corners */
    r3d_span_target_t solid = target_at(1);
    r3d_span_triangle_solid(&solid, &a, &b, &c, r3d_span_pack_rgb(mean, mean, mean));
    memset(ltex + LEVEL_2_OFF, (DARK_INDEX << 4) | DARK_INDEX, LEVEL_2_BYTES); /* magic: two INDEX4 texels a byte */
    r3d_span_target_t far = target_at(0);
    far.texture_far_level = LEVEL_2;
    r3d_span_textured_triangle(&far, &a, &b, &c, minified, texture);
    TEST_ASSERT_EQUAL_UINT16_ARRAY(buffers + (2 * PIXELS), buffers, 2 * PIXELS);
}

/* A sliver tall enough that the solid fill's clamped depth step overshoots
 * its nearest vertex, its u, v steep enough to pick a level from LEVEL_2. */
#define FAR_SLIVER_ROWS   401
#define FAR_SLIVER_COLS   32
#define FAR_SLIVER_NEAR_Z 0.25F
#define FAR_SLIVER_FAR_Z  0.125F
#define FAR_SLIVER_RIGHT  (22.0F + (1.0F / R3D_SUBPIXEL))

/* A far triangle over depth above its vertex limit changes no pixel. */
static void
test_a_far_level_sliver_is_capped(void) {
    fixture();
    const int pixels = FAR_SLIVER_COLS * FAR_SLIVER_ROWS;
    uint16_t* color = calloc((size_t)pixels, sizeof *color);
    uint16_t* depth = malloc(sizeof *depth * (size_t)pixels);
    TEST_ASSERT_NOT_NULL(color);
    TEST_ASSERT_NOT_NULL(depth);
    const uint16_t above = (uint16_t)(r3d_span_depth_limit(FAR_SLIVER_NEAR_Z) + 1);
    for (int i = 0; i < pixels; i++) {
        depth[i] = above;
    }
    r3d_span_target_t target = r3d_span_target(color, depth, FAR_SLIVER_COLS, 0, FAR_SLIVER_ROWS);
    target.texture_far_level = LEVEL_2;
    target.skip_hidden = true;
    const float bottom = (float)(FAR_SLIVER_ROWS - 1);
    const r3d_span_vertex_t a = vertex(20.0F, 0.0F, FAR_SLIVER_FAR_Z, FAR_GREY),
                            b = vertex(22.0F, bottom, FAR_SLIVER_NEAR_Z, FAR_GREY),
                            c = vertex(FAR_SLIVER_RIGHT, bottom, FAR_SLIVER_FAR_Z, FAR_GREY);
    const vec2f_t uv[3] = {{0, 0}, {0, 10.0F * bottom}, {SIDE, 10.0F * bottom}};
    r3d_span_textured_triangle(&target, &a, &b, &c, uv, texture);
    bool changed = false;
    for (int i = 0; i < pixels; i++) {
        changed = changed || depth[i] != above || color[i] != 0;
    }
    free(color);
    free(depth);
    TEST_ASSERT_FALSE_MESSAGE(changed, "a capped far sliver changed a pixel");
}

static void with_marking_writer(r3d_span_target_t* target, r3d_span_writer_t* writer);

static void
test_sliver_writes_constant_depth(void) {
    fixture();

    enum { RIGHT = 2924, BOTTOM = 5853, TOP = 2196, WIDTH = RIGHT / R3D_SUBPIXEL + 1, ROWS = 8 };

    const float z = 0x1.0ca10cp-1F;
    const r3d_span_vertex_t a = {.x = RIGHT, .y = BOTTOM, .z = z};
    const r3d_span_vertex_t b = {.x = 1654, .y = 4021, .z = z};
    const r3d_span_vertex_t c = {.x = 386, .y = TOP, .z = z};
    const vec2f_t uv[R3D_SPAN_CORNERS] = {{0, 0}, {1, 0}, {0, 1}};

    enum { SAMPLE_X = 62, SAMPLE_Y = 192 };

    const uint16_t expected = (uint16_t)(z * R3D_DEPTH_NEAREST);
    uint16_t* pixels = calloc(2 * WIDTH * ROWS, sizeof *pixels);
    TEST_ASSERT_NOT_NULL(pixels);
    uint16_t sample = R3D_DEPTH_EMPTY;
    uint16_t wrong_depth = expected;
    for (int first = TOP / R3D_SUBPIXEL; first <= BOTTOM / R3D_SUBPIXEL; first += ROWS) {
        uint16_t* depth = pixels + WIDTH * ROWS;
        memset(depth, 0, WIDTH * ROWS * sizeof *depth);
        const r3d_span_target_t target = r3d_span_target(pixels, depth, WIDTH, first, first + ROWS);
        r3d_span_textured_triangle(&target, &a, &b, &c, uv, texture);
        if (SAMPLE_Y >= first && SAMPLE_Y < first + ROWS) {
            sample = depth[(SAMPLE_Y - first) * WIDTH + SAMPLE_X];
        }
        for (int i = 0; i < WIDTH * ROWS; i++) {
            if (depth[i] != R3D_DEPTH_EMPTY && depth[i] != expected) {
                wrong_depth = depth[i];
            }
        }
    }
    free(pixels);
    TEST_ASSERT_EQUAL_UINT16(expected, sample);
    TEST_ASSERT_EQUAL_UINT16(expected, wrong_depth);
}

enum { GENTLE_LEFT = 2, GENTLE_TOP = 3, GENTLE_LEG = 12, GENTLE_DEPTH_SLACK = 2 };

static void
assert_gentle_pixels(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c, bool tagged) {
    const float centre = 0.5F;
    const float left = r3d_span_pixels(a->x);
    const float top = r3d_span_pixels(a->y);
    for (int y = 0; y < SIDE; y++) {
        for (int x = 0; x < SIDE; x++) {
            const int at = (y * SIDE) + x;
            const bool covered = x >= GENTLE_LEFT && y >= GENTLE_TOP && x + y < GENTLE_LEFT + GENTLE_TOP + GENTLE_LEG;
            if (covered) {
                const float u = (x + centre - left) / GENTLE_LEG;
                const float v = (y + centre - top) / GENTLE_LEG;
                const float z = a->z + (u * (b->z - a->z)) + (v * (c->z - a->z));
                TEST_ASSERT_UINT16_WITHIN(GENTLE_DEPTH_SLACK, (uint16_t)(z * R3D_DEPTH_NEAREST), buffers[PIXELS + at]);
            } else {
                TEST_ASSERT_EQUAL_UINT16(R3D_DEPTH_EMPTY, buffers[PIXELS + at]);
            }
            if (tagged) {
                TEST_ASSERT_EQUAL(covered, marks[at]);
            }
        }
    }
}

static void
test_gentle_triangle_draws_the_expected_depth_plane(void) {
    fixture();

    enum { TEXTURED, SCREEN, WRITER };

    const float offset = 0.25F;
    const float inverse_z = 0.5F;
    const float dz_x = 1.0F / 32.0F, dz_y = 1.0F / 64.0F;
    const r3d_span_vertex_t a = vertex(GENTLE_LEFT + offset, GENTLE_TOP + offset, inverse_z, FAR_GREY);
    const r3d_span_vertex_t b =
        vertex(GENTLE_LEFT + GENTLE_LEG + offset, GENTLE_TOP + offset, inverse_z + dz_x, FAR_GREY);
    const r3d_span_vertex_t c =
        vertex(GENTLE_LEFT + offset, GENTLE_TOP + GENTLE_LEG + offset, inverse_z + dz_y, FAR_GREY);
    const vec2f_t uv[R3D_SPAN_CORNERS] = {{0, 0}, {TEX_SIDE, 0}, {0, TEX_SIDE}};
    for (int mode = TEXTURED; mode <= WRITER; mode++) {
        clear();
        r3d_span_target_t target = target_at(0);
        r3d_span_writer_t writer;
        if (mode == WRITER) {
            r3d_span_triangle(&target, &a, &b, &c);
            with_marking_writer(&target, &writer);
        }
        switch (mode) {
            case TEXTURED: r3d_span_textured_triangle(&target, &a, &b, &c, uv, texture); break;
            case SCREEN: r3d_span_screen_triangle(&target, &a, &b, &c, R3D_SPAN_FACE_NONE, UINT16_MAX, false); break;
            case WRITER: r3d_span_triangle_write(&target, &a, &b, &c, false); break;
        }
        assert_gentle_pixels(&a, &b, &c, mode == WRITER);
    }
}

/* far_level 0, or one past the triangle's level, reads its texels: the same
 * pixels either way, unlike far_level at its level, which draws untextured. */
static void
test_a_level_before_far_level_reads_its_texels(void) {
    fixture();
    clear();
    draw_corner_far(0, FAR_GREY, minified, 0);
    draw_corner_far(1, FAR_GREY, minified, LEVEL_2 + 1);
    TEST_ASSERT_EQUAL_UINT16_ARRAY(buffers, buffers + (2 * PIXELS), 2 * PIXELS);
    draw_corner_far(2, FAR_GREY, minified, LEVEL_2);
    TEST_ASSERT_FALSE_MESSAGE(memcmp(buffers, buffers + (4 * PIXELS), PIXELS * sizeof *buffers) == 0,
                              "the far level drew its texels");
}

/* A picture that always draws reads its texels from far_level on too: plain, it is blank. */
static void
test_a_far_level_of_a_texture_that_always_draws_reads_its_texels(void) {
    fixture();
    texture->always = true;
    clear();
    draw_corner_far(0, FAR_GREY, minified, 0);
    draw_corner_far(1, FAR_GREY, minified, LEVEL_2);
    TEST_ASSERT_EQUAL_UINT16_ARRAY(buffers, buffers + (2 * PIXELS), 2 * PIXELS);
}

/* Moved texels draw what the entry's did, and the entry is no longer read:
 * wiped after the move, the triangle still draws the same pixels. */
static void
test_moved_texels_draw_without_the_entry(void) {
    fixture();
    const vec2f_t uv[3] = {{0, 0}, {SIDE, 0}, {0, SIDE}};
    clear();
    draw_corner(0, UINT8_MAX, uv);
    const size_t bytes = r3d_texture_texel_bytes(texture);
    uint8_t* moved = malloc(bytes);
    TEST_ASSERT_NOT_NULL(moved);
    TEST_ASSERT_EQUAL_PTR(moved + bytes, r3d_texture_move_texels(texture, moved));
    memset(ltex, 0, TEX_BYTES);
    draw_corner(1, UINT8_MAX, uv);
    free(moved);
    TEST_ASSERT_EQUAL_UINT16_ARRAY(buffers, buffers + (2 * PIXELS), 2 * PIXELS);
}

/* A texel at the material's mean (MEAN_INDEX) draws the vertex
 * colour itself: averaged over a 4x4 dither tile, within one level. */
static int
tile_green(void) {
    int sum = 0;
    for (int y = 4; y < 8; y++) {
        for (int x = 4; x < 8; x++) {
            sum += (int)rgb565_g6(rgb565_swap(buffers[(y * SIDE) + x]));
        }
    }
    return sum;
}

static void
test_texel_at_the_mean_draws_the_vertex_colour(void) {
    fixture();
    const float grey = 100.0F;
    /* Texel (7, 1) holds MEAN_INDEX, whose colour is R3D_TEXTURE_ONE. */
    const vec2f_t uv[3] = {{7.5F, 1.5F}, {7.5F, 1.5F}, {7.5F, 1.5F}};
    clear();
    _Static_assert(MEAN_INDEX * 16 == R3D_TEXTURE_ONE, "MEAN_INDEX's colour is the mean");
    draw_corner(0, grey, uv);
    const int tile = BAYER4_SIDE * BAYER4_SIDE;
    const int expected = ((int)grey * (int)RGB565_G6_MAX / UINT8_MAX) * tile;
    const int level_g6 = ((int)RGB565_G6_MAX / (R3D_TEXTURE_LIGHT_LEVELS - 1)) + 1;
    TEST_ASSERT_INT_WITHIN(level_g6 * tile, expected, tile_green());
}

static void
test_entry_rejects_bad_headers(void) {
    fixture();
    r3d_texture_t* t = texture;
    const asset_view_t view = {ltex, TEX_BYTES};
    ltex[R3D_TEXTURE_AT_FORMAT] = R3D_TEXTURE_MASK1 + 1;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, r3d_texture_from_asset(&view, t));
    write_ltex(ltex);
    ltex[R3D_TEXTURE_AT_LEVELS] = TEX_LOG2 + 1;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, r3d_texture_from_asset(&view, t));
    write_ltex(ltex);
    const asset_view_t short_view = {ltex, TEX_BYTES - 1};
    TEST_ASSERT_EQUAL(ASSET_ERR_BOUNDS, r3d_texture_from_asset(&short_view, t));
    TEST_ASSERT_NULL(t->texels[0]);
    ltex[R3D_TEXTURE_AT_VERSION] = 2;
    TEST_ASSERT_EQUAL(ASSET_ERR_VERSION, r3d_texture_from_asset(&view, t));
}

#define MASK_LOG2          4
#define MASK_SIDE          (1 << MASK_LOG2)
#define MASK_X_STEP        5 /* texel (x, y) is kept when (5x + 3y) % 7 < 4: unlike its transpose */
#define MASK_Y_STEP        3
#define MASK_MODULUS       7
#define MASK_KEPT_BELOW    4
#define MASK_PALETTE_BYTES (R3D_TEXTURE_MASK1_COLOURS * R3D_TEXTURE_PALETTE_STRIDE)
#define MASK_BIG_LOG2      5 /* a two-level texture: 32 texels a side, then 16 */
#define BG_COLOUR          0x1234
#define BG_DEPTH           100 /* far behind any drawn pixel */
#define BRIGHTEST          255.0F
#define COVERED_MIN        100  /* pixels a test needs covered to tell its draws apart */
#define MASK_LEVEL_1_STEP  2.5F /* texels a pixel steps: level 1 at 2 to under 4 */
#define MASK_FILL_STEP     7    /* texel byte i of a moved texture holds i * 7 + 1 */
#define MASK_GUARD         0xA5
#define FACE_COLOUR_LEFT   0x07E0 /* a face colour a scene triangle draws, panel-order green */
#define FACE_COLOUR_RIGHT  0x001F

/* A MASK1 entry sized to fit exactly: the header, a palette whose colour 1 is
 * the mean, and zeroed texels of `levels` levels from a side of 1 << `log2`.
 * With `palette_last` the texels come first and the palette ends the entry.
 * Sets `*size`. */
static uint8_t*
mask_entry(int log2, int levels, bool palette_last, uint32_t* size) {
    uint32_t texel_bytes = 0;
    for (int l = 0; l < levels; l++) {
        texel_bytes += r3d_texture_level_bytes(R3D_TEXTURE_MASK1, log2 - l);
    }
    *size = R3D_TEXTURE_HEADER_SIZE + MASK_PALETTE_BYTES + texel_bytes;
    mask_ltex = calloc(1, *size);
    suite_set_test_cleanup(cleanup);
    TEST_ASSERT_NOT_NULL(mask_ltex);
    const uint32_t palette_off = palette_last ? R3D_TEXTURE_HEADER_SIZE + texel_bytes : R3D_TEXTURE_HEADER_SIZE;
    const uint32_t texels_off = palette_last ? R3D_TEXTURE_HEADER_SIZE : R3D_TEXTURE_HEADER_SIZE + MASK_PALETTE_BYTES;
    bytes_write_u16(mask_ltex + R3D_TEXTURE_AT_VERSION, R3D_TEXTURE_VERSION);
    bytes_write_u16(mask_ltex + R3D_TEXTURE_AT_FORMAT, R3D_TEXTURE_MASK1);
    mask_ltex[R3D_TEXTURE_AT_SIZE_LOG2] = (uint8_t)log2;
    mask_ltex[R3D_TEXTURE_AT_LEVELS] = (uint8_t)levels;
    memset(mask_ltex + R3D_TEXTURE_AT_TINT, TINT_GREY, R3D_TEXTURE_TINT_RGB);
    bytes_write_u32(mask_ltex + R3D_TEXTURE_AT_PALETTE_OFF, palette_off);
    bytes_write_u32(mask_ltex + R3D_TEXTURE_AT_TEXELS_OFF, texels_off);
    memset(mask_ltex + palette_off + R3D_TEXTURE_PALETTE_STRIDE, R3D_TEXTURE_ONE, R3D_TEXTURE_TINT_RGB);
    return mask_ltex;
}

static asset_status_t
mask_open(uint32_t size) {
    mask_texture = malloc(sizeof *mask_texture);
    TEST_ASSERT_NOT_NULL(mask_texture);
    const asset_view_t view = {mask_ltex, size};
    return r3d_texture_from_asset(&view, mask_texture);
}

static void
test_mask1_entry_opens_with_its_format_levels_and_texels(void) {
    uint32_t size;
    (void)mask_entry(MASK_BIG_LOG2, 2, false, &size);
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    const uint32_t first = (1U << (2 * MASK_BIG_LOG2)) / R3D_TEXTURE_MASK1_PER_BYTE;
    const uint32_t second = (1U << (2 * (MASK_BIG_LOG2 - 1))) / R3D_TEXTURE_MASK1_PER_BYTE;
    TEST_ASSERT_EQUAL_UINT8(R3D_TEXTURE_MASK1, mask_texture->format);
    TEST_ASSERT_EQUAL_UINT8(MASK_BIG_LOG2, mask_texture->size_log2);
    TEST_ASSERT_EQUAL_UINT8(2, mask_texture->levels);
    TEST_ASSERT_EQUAL_PTR(mask_ltex + R3D_TEXTURE_HEADER_SIZE + MASK_PALETTE_BYTES, mask_texture->texels[0]);
    TEST_ASSERT_EQUAL_PTR(mask_texture->texels[0] + first, mask_texture->texels[1]);
    TEST_ASSERT_EQUAL_UINT32(first + second, (uint32_t)r3d_texture_texel_bytes(mask_texture));
    TEST_ASSERT_EQUAL_INT(R3D_TEXTURE_MASK1_COLOURS, r3d_texture_colours(R3D_TEXTURE_MASK1));
}

/* A side of 3 is a whole INDEX4 level but under MASK1's 4, where a level's
 * rows stop being whole bytes; 4 opens. */
static void
test_mask1_level_0_side_below_4_is_refused(void) {
    uint32_t size;
    (void)mask_entry(R3D_TEXTURE_MASK1_SIZE_LOG2_MIN, 1, false, &size);
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    cleanup();
    (void)mask_entry(R3D_TEXTURE_MASK1_SIZE_LOG2_MIN - 1, 1, false, &size);
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, mask_open(size));
    TEST_ASSERT_NULL(mask_texture->texels[0]);
}

/* Level 0 is 16 wide; a third level is 4, a fourth 2. */
static void
test_mask1_last_level_below_4_is_refused(void) {
    uint32_t size;
    const int levels_to_4 = MASK_LOG2 - R3D_TEXTURE_MASK1_SIZE_LOG2_MIN + 1;
    (void)mask_entry(MASK_LOG2, levels_to_4, false, &size);
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    cleanup();
    (void)mask_entry(MASK_LOG2, levels_to_4 + 1, false, &size);
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, mask_open(size));
}

/* Texels last, so the entry ends where they do: its exact size opens, one
 * byte less refuses. MASK1's 8 texels a byte size it, not INDEX4's 2. */
static void
test_mask1_texels_running_one_byte_past_the_entry_are_refused(void) {
    uint32_t size;
    (void)mask_entry(MASK_LOG2, 1, false, &size);
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    const asset_view_t short_view = {mask_ltex, size - 1};
    TEST_ASSERT_EQUAL(ASSET_ERR_BOUNDS, r3d_texture_from_asset(&short_view, mask_texture));
    TEST_ASSERT_NULL(mask_texture->texels[0]);
}

/* Palette last: the entry's final bytes are exactly the 2 colours, 8 bytes
 * where a 16-colour check wants 64. */
static void
test_mask1_palette_of_two_entries_fitting_exactly_opens(void) {
    uint32_t size;
    (void)mask_entry(MASK_LOG2, 1, true, &size);
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    TEST_ASSERT_EQUAL_UINT8(R3D_TEXTURE_MASK1, mask_texture->format);
    const asset_view_t short_view = {mask_ltex, size - 1};
    TEST_ASSERT_EQUAL(ASSET_ERR_BOUNDS, r3d_texture_from_asset(&short_view, mask_texture));
}

static bool
mask_kept(int x, int y) {
    return ((x * MASK_X_STEP) + (y * MASK_Y_STEP)) % MASK_MODULUS < MASK_KEPT_BELOW;
}

/* The MASK1 texture of one MASK_SIDE level whose texel (x, y) is mask_kept(),
 * opened into mask_texture; returns its entry's size. */
static uint32_t
mask_texture_open(void) {
    uint32_t size;
    uint8_t* b = mask_entry(MASK_LOG2, 1, false, &size);
    uint8_t* texels = b + R3D_TEXTURE_HEADER_SIZE + MASK_PALETTE_BYTES;
    for (int y = 0; y < MASK_SIDE; y++) {
        for (int x = 0; x < MASK_SIDE; x++) {
            const int o = (y * MASK_SIDE) + x;
            if (mask_kept(x, y)) {
                bits8_set(texels, (size_t)o);
            }
        }
    }
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    return size;
}

/* Colour and depth of every pixel of target `which` as a draw found them. */
static void
background(int which) {
    for (int i = 0; i < PIXELS; i++) {
        buffers[(which * 2 * PIXELS) + i] = BG_COLOUR;
        buffers[(which * 2 * PIXELS) + PIXELS + i] = BG_DEPTH;
    }
}

/* The corner triangle drawn plain, into target `which`. */
static void
plain_corner(int which) {
    const r3d_span_target_t plain = target_at(which);
    const r3d_span_vertex_t a = vertex(0, 0, 0.5F, BRIGHTEST), b = vertex(SIDE, 0, 0.5F, BRIGHTEST),
                            c = vertex(0, SIDE, 0.5F, BRIGHTEST);
    r3d_span_triangle(&plain, &a, &b, &c);
}

/* The corner triangle of draw_corner(), filled with `tex`, uv in pixels so a
 * texel is a pixel. */
static void
draw_masked_stepping(const r3d_span_target_t* target, float texels_a_pixel) {
    const float reach = texels_a_pixel * SIDE;
    const vec2f_t uv[3] = {{0, 0}, {reach, 0}, {0, reach}};
    const r3d_span_vertex_t a = vertex(0, 0, 0.5F, BRIGHTEST), b = vertex(SIDE, 0, 0.5F, BRIGHTEST),
                            c = vertex(0, SIDE, 0.5F, BRIGHTEST);
    r3d_span_textured_triangle(target, &a, &b, &c, uv, mask_texture);
}

static void
draw_masked(const r3d_span_target_t* target) {
    draw_masked_stepping(target, 1.0F);
}

/* Over a pixel a texel, a hole keeps its pixel's colour and depth; a kept
 * texel writes the plain fill's depth and colour 1 at the lit level. The
 * pixels it changes are the plain triangle's, those the pattern keeps. */
static void
test_mask1_holes_keep_the_pixel_and_kept_texels_draw_colour_1(void) {
    fixture();
    mask_texture_open();
    background(0);
    const r3d_span_target_t masked = target_at(0);
    draw_masked(&masked);
    plain_corner(1);
    const uint16_t lit = mask_texture->colormap[R3D_TEXTURE_LIGHT_LEVELS - 1][1];
    TEST_ASSERT_NOT_EQUAL(BG_COLOUR, lit);
    int kept = 0;
    int holes = 0;
    for (int y = 0; y < SIDE; y++) {
        for (int x = 0; x < SIDE; x++) {
            const int i = (y * SIDE) + x;
            const bool covered = buffers[(3 * PIXELS) + i] != R3D_DEPTH_EMPTY;
            if (covered && mask_kept(x % MASK_SIDE, y % MASK_SIDE)) {
                kept++;
                TEST_ASSERT_EQUAL_HEX16_MESSAGE(buffers[(3 * PIXELS) + i], buffers[PIXELS + i], "a kept pixel's depth");
                TEST_ASSERT_EQUAL_HEX16_MESSAGE(lit, buffers[i], "a kept pixel's colour");
            } else {
                holes += covered;
                TEST_ASSERT_EQUAL_HEX16_MESSAGE(BG_DEPTH, buffers[PIXELS + i], "a pixel left as it was: depth");
                TEST_ASSERT_EQUAL_HEX16_MESSAGE(BG_COLOUR, buffers[i], "a pixel left as it was: colour");
            }
        }
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, kept, "no pixel kept: the pattern tells nothing");
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, holes, "no covered pixel cut: the pattern tells nothing");
}

/* A writer that notes each pixel whose depth is the span's own: the pixels
 * the fill won. */
static void
mark_won(const r3d_span_writer_t* writer, const gfx_target_t* rows, int y, int x_first, int x_last, int32_t z,
         int32_t dz) {
    (void)writer;
    const uint16_t* depth = gfx_target_depth(rows, y);
    for (int x = x_first; x <= x_last; x++, z += dz) {
        if ((uint16_t)(z >> R3D_DEPTH_SHIFT) == depth[x]) {
            marks[(y * SIDE) + x] = true;
        }
    }
}

static void
with_marking_writer(r3d_span_target_t* target, r3d_span_writer_t* writer) {
    marks = calloc(PIXELS, sizeof *marks);
    TEST_ASSERT_NOT_NULL(marks);
    *writer = (r3d_span_writer_t){.span = mark_won, .step = R3D_SPAN_STEP_NONE};
    target->writers = writer;
    target->writer_count = 1;
}

static int
marked_pixels(void) {
    int n = 0;
    for (int i = 0; i < PIXELS; i++) {
        n += marks[i];
    }
    return n;
}

/* Two inclusive edges meet at a pixel centre. Float cancellation can
 * put that sample nearer than the nearest vertex. */
static const r3d_span_vertex_t STEEP_SLIVER[R3D_SPAN_CORNERS] = {
    {5794, 10063, 0.12F, FAR_GREY, FAR_GREY, FAR_GREY},
    {328, 328, 0.44F, FAR_GREY, FAR_GREY, FAR_GREY},
    {-1719, -3318, 0.23F, FAR_GREY, FAR_GREY, FAR_GREY},
};

static void
test_a_steep_screen_sliver_respects_the_mask_and_depth_limit(void) {
    fixture();
    const r3d_span_vertex_t* a = &STEEP_SLIVER[0];
    const uint16_t limit = r3d_span_depth_limit(STEEP_SLIVER[1].z);
    const uint16_t checkerboard = 0xA5A5;
    for (int winding = 0; winding < 2; winding++) {
        const r3d_span_vertex_t* b = &STEEP_SLIVER[1 + winding];
        const r3d_span_vertex_t* c = &STEEP_SLIVER[2 - winding];
        clear();
        r3d_span_target_t full = target_at(1);
        full.skip_hidden = true;
        r3d_span_screen_triangle(&full, a, b, c, R3D_SPAN_FACE_NONE, UINT16_MAX, false);
        int kept = 0, cut = 0;
        for (int inverse = 0; inverse < 2; inverse++) {
            memset(buffers, 0, 2 * PIXELS * sizeof(*buffers));
            r3d_span_target_t masked = target_at(0);
            masked.skip_hidden = true;
            const uint16_t mask = inverse ? (uint16_t)~checkerboard : checkerboard;
            r3d_span_screen_triangle(&masked, a, b, c, R3D_SPAN_FACE_NONE, mask, false);
            r3d_span_writer_t writer;
            with_marking_writer(&masked, &writer);
            r3d_span_screen_triangle(&masked, a, b, c, R3D_SPAN_FACE_NONE, mask, true);
            for (int i = 0; i < PIXELS; i++) {
                const uint16_t full_z = buffers[3 * PIXELS + i];
                const bool open = ((mask >> R3D_SPAN_SCREEN_BIT(i % SIDE, i / SIDE)) & 1U) != 0;
                TEST_ASSERT_LESS_OR_EQUAL_UINT16(limit, full_z);
                TEST_ASSERT_EQUAL_UINT16(open ? full_z : R3D_DEPTH_EMPTY, buffers[PIXELS + i]);
                TEST_ASSERT_EQUAL(open && full_z != R3D_DEPTH_EMPTY, marks[i]);
                kept += open && full_z != R3D_DEPTH_EMPTY;
                cut += !open && full_z != R3D_DEPTH_EMPTY;
            }
            free(marks);
            marks = NULL;
        }
        TEST_ASSERT_GREATER_THAN_INT(0, kept);
        TEST_ASSERT_GREATER_THAN_INT(0, cut);
    }
}

enum { AFFINE, DIVIDED, MASKED, LEVELLED, TEXTURE_MODES };

static void
check_steep_texture_mode(int winding, int mode) {
    const r3d_span_vertex_t* a = &STEEP_SLIVER[0];
    const r3d_span_vertex_t* b = &STEEP_SLIVER[1 + winding];
    const r3d_span_vertex_t* c = &STEEP_SLIVER[2 - winding];
    const uint16_t limit = r3d_span_depth_limit(STEEP_SLIVER[1].z);
    clear();
    r3d_span_target_t target = target_at(0);
    target.skip_hidden = true;
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    const float extent = mode == LEVELLED ? TEX_SIDE : 1.0F / (float)R3D_SPAN_RANGE;
    const vec2f_t uv[R3D_SPAN_CORNERS] = {{0, extent}, {winding ? extent : 0, 0}, {winding ? 0 : extent, 0}};
    r3d_span_set_texture(&target, &(render_texture_settings_t){
                                      .divide_px = mode == DIVIDED ? R3D_SPAN_SCREEN_SIDE : 0,
                                  });
    r3d_span_texture_setup_t setup = {0};
    TEST_ASSERT_TRUE(
        r3d_span_textured_fill_with(&target, a, b, c, uv, mode == MASKED ? mask_texture : texture, &setup));
    TEST_ASSERT_EQUAL(mode == DIVIDED, setup.divide > 0);
    if (mode != MASKED) {
        TEST_ASSERT_EQUAL(mode == LEVELLED, setup.sampler.mask < TEX_SIDE - 1);
    }
    int drawn = 0;
    for (int i = 0; i < PIXELS; i++) {
        const uint16_t z = buffers[PIXELS + i];
        TEST_ASSERT_LESS_OR_EQUAL_UINT16(limit, z);
        TEST_ASSERT_EQUAL(z != R3D_DEPTH_EMPTY, marks[i]);
        drawn += z != R3D_DEPTH_EMPTY;
    }
    TEST_ASSERT_GREATER_THAN_INT(0, drawn);
    free(marks);
    marks = NULL;
}

static void
test_steep_texture_walkers_and_writers_respect_the_depth_limit(void) {
    fixture();
    mask_texture_open();
    for (int winding = 0; winding < 2; winding++) {
        for (int mode = AFFINE; mode < TEXTURE_MODES; mode++) {
            check_steep_texture_mode(winding, mode);
        }
    }
}

/* The writer follows an INDEX4 span: it marks the pixels whose depth the fill
 * changed, all of the triangle and no other. */
static void
test_writers_follow_an_index4_textured_triangle_over_what_it_filled(void) {
    fixture();
    background(0);
    r3d_span_target_t target = target_at(0);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    const vec2f_t uv[3] = {{0, 0}, {SIDE, 0}, {0, SIDE}};
    const r3d_span_vertex_t a = vertex(0, 0, 0.5F, BRIGHTEST), b = vertex(SIDE, 0, 0.5F, BRIGHTEST),
                            c = vertex(0, SIDE, 0.5F, BRIGHTEST);
    r3d_span_textured_triangle(&target, &a, &b, &c, uv, texture);
    for (int i = 0; i < PIXELS; i++) {
        TEST_ASSERT_EQUAL_MESSAGE(buffers[PIXELS + i] != BG_DEPTH, marks[i], "a pixel's mark against the fill");
    }
    TEST_ASSERT_GREATER_THAN(PIXELS / 4, marked_pixels());
}

/* The writer follows a MASK1 span over only what it drew: the kept pixels,
 * none of the holes, which keep the depth they had. */
static void
test_writers_follow_a_mask1_triangle_over_its_kept_pixels_only(void) {
    fixture();
    mask_texture_open();
    background(0);
    r3d_span_target_t target = target_at(0);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    draw_masked(&target);
    plain_corner(1);
    int covered = 0;
    for (int y = 0; y < SIDE; y++) {
        for (int x = 0; x < SIDE; x++) {
            const int i = (y * SIDE) + x;
            const bool in_triangle = buffers[(3 * PIXELS) + i] != R3D_DEPTH_EMPTY;
            covered += in_triangle;
            TEST_ASSERT_EQUAL_MESSAGE(in_triangle && mask_kept(x % MASK_SIDE, y % MASK_SIDE), marks[i],
                                      "a pixel's mark against the pattern");
        }
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, marked_pixels(), "nothing marked");
    TEST_ASSERT_LESS_THAN_MESSAGE(covered, marked_pixels(), "the holes were marked");
}

/* Where the pixel's stored depth already equals the card's quantised depth, a
 * hole is still not handed to a writer: the plain fill leaves the very depths
 * the card then writes, and only the kept covered pixels are marked. */
static void
test_writers_skip_mask1_holes_where_the_depth_ties(void) {
    fixture();
    mask_texture_open();
    background(0);
    plain_corner(0);
    r3d_span_target_t target = target_at(0);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    draw_masked(&target);
    int kept = 0;
    int holes = 0;
    for (int y = 0; y < SIDE; y++) {
        for (int x = 0; x < SIDE; x++) {
            const int i = (y * SIDE) + x;
            const bool in_triangle = buffers[PIXELS + i] != BG_DEPTH;
            const bool is_kept = mask_kept(x % MASK_SIDE, y % MASK_SIDE);
            kept += in_triangle && is_kept;
            holes += in_triangle && !is_kept;
            TEST_ASSERT_EQUAL_MESSAGE(in_triangle && is_kept, marks[i], "a pixel's mark against the pattern");
        }
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, kept, "no kept pixel: the pattern tells nothing");
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, holes, "no covered hole: the pattern tells nothing");
}

/* Depth falling along x and rising down y, a triangle reaching past every
 * side of the target so its spans are clipped: the writer's depth step and
 * each run's first depth must be the fill's own, for the marks to match what
 * the fill wrote. */
#define SLOPE_NEAR  0.25F
#define SLOPE_FAR   0.75F
#define SLOPE_REACH 16

static void
sloped_triangle_marks_what_it_wrote(const r3d_texture_t* tex) {
    background(0);
    r3d_span_target_t target = target_at(0);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    const r3d_span_vertex_t a = vertex(-SLOPE_REACH, -SLOPE_REACH, SLOPE_NEAR, BRIGHTEST),
                            b = vertex(SIDE + SLOPE_REACH, 0, SLOPE_FAR, BRIGHTEST),
                            c = vertex(0, SIDE + SLOPE_REACH, SLOPE_FAR, BRIGHTEST);
    const vec2f_t uv[3] = {{0, 0}, {SIDE, 0}, {0, SIDE}};
    r3d_span_textured_triangle(&target, &a, &b, &c, uv, tex);
    int drawn = 0;
    for (int i = 0; i < PIXELS; i++) {
        const bool wrote = buffers[PIXELS + i] != BG_DEPTH;
        drawn += wrote;
        TEST_ASSERT_EQUAL_MESSAGE(wrote, marks[i], "a pixel's mark against what the fill wrote");
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(PIXELS / 8, drawn, "too little drawn: the slope tells nothing");
}

static void
test_writers_follow_a_sloped_clipped_index4_triangle(void) {
    fixture();
    sloped_triangle_marks_what_it_wrote(texture);
}

static void
test_writers_follow_a_sloped_clipped_mask1_triangle(void) {
    fixture();
    mask_texture_open();
    sloped_triangle_marks_what_it_wrote(mask_texture);
}

static uint16_t
depth_of(int which, int i) {
    return buffers[(which * 2 * PIXELS) + PIXELS + i];
}

/* At a texel a pixel each pixel shows the texel at (x, y): the pattern is
 * not its own transpose, and no covered pixel may follow (y, x). */
static void
test_mask1_pixel_shows_the_pattern_at_x_y_not_y_x(void) {
    fixture();
    mask_texture_open();
    background(0);
    const r3d_span_target_t masked = target_at(0);
    draw_masked(&masked);
    plain_corner(1);
    int told_apart = 0;
    for (int y = 0; y < SIDE; y++) {
        for (int x = 0; x < SIDE; x++) {
            if (depth_of(1, (y * SIDE) + x) == R3D_DEPTH_EMPTY) {
                continue;
            }
            const int u = x % MASK_SIDE;
            const int v = y % MASK_SIDE;
            TEST_ASSERT_EQUAL_MESSAGE(mask_kept(u, v), depth_of(0, (y * SIDE) + x) != BG_DEPTH,
                                      "a pixel against the texel at (x, y)");
            told_apart += mask_kept(u, v) != mask_kept(v, u);
        }
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, told_apart, "the pattern is too like its transpose to tell");
}

/* Level 0 keeps every texel, level 1 cuts every one: a pixel a texel draws
 * the whole triangle, two and a half draw none, as the level it steps picks. */
static void
test_mask1_each_level_draws_its_own_texels(void) {
    fixture();
    uint32_t size;
    uint8_t* b = mask_entry(MASK_LOG2, 2, false, &size);
    memset(b + R3D_TEXTURE_HEADER_SIZE + MASK_PALETTE_BYTES, UINT8_MAX,
           (MASK_SIDE * MASK_SIDE) / R3D_TEXTURE_MASK1_PER_BYTE);
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    background(0);
    background(1);
    const r3d_span_target_t one = target_at(0);
    const r3d_span_target_t two_and_a_half = target_at(1);
    draw_masked_stepping(&one, 1.0F);
    draw_masked_stepping(&two_and_a_half, MASK_LEVEL_1_STEP);
    plain_corner(2);
    int covered = 0;
    for (int i = 0; i < PIXELS; i++) {
        const bool in_triangle = depth_of(2, i) != R3D_DEPTH_EMPTY;
        covered += in_triangle;
        TEST_ASSERT_EQUAL_MESSAGE(in_triangle, depth_of(0, i) != BG_DEPTH, "at a texel a pixel: level 0 keeps all");
        TEST_ASSERT_EQUAL_MESSAGE(false, depth_of(1, i) != BG_DEPTH, "at 2.5 texels a pixel: level 1 cuts all");
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered, "the triangle covers too little to tell");
}

/* A kept texel draws palette colour 1 at the light level, its channels the
 * tint times the palette's, scaled to the tint's luminance. */
static void
test_mask1_kept_colour_is_palette_colour_1_lit_by_the_tint(void) {
    fixture();
    uint32_t size;
    uint8_t* b = mask_entry(MASK_LOG2, 1, false, &size);
    const uint8_t tint[R3D_TEXTURE_TINT_RGB] = {200, 120, 40};
    const uint8_t albedo[R3D_TEXTURE_TINT_RGB] = {64, 128, 192};
    memcpy(b + R3D_TEXTURE_AT_TINT, tint, sizeof tint);
    memcpy(b + R3D_TEXTURE_HEADER_SIZE + R3D_TEXTURE_PALETTE_STRIDE, albedo, sizeof albedo);
    memset(b + R3D_TEXTURE_HEADER_SIZE + MASK_PALETTE_BYTES, UINT8_MAX,
           (MASK_SIDE * MASK_SIDE) / R3D_TEXTURE_MASK1_PER_BYTE);
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    const int tint_luma =
        ((R3D_TEXTURE_LUMA_R * tint[0]) + (R3D_TEXTURE_LUMA_G * tint[1]) + (R3D_TEXTURE_LUMA_B * tint[2]))
        >> R3D_TEXTURE_LUMA_SHIFT;
    const int levels[] = {0, R3D_TEXTURE_LIGHT_LEVELS / 2, R3D_TEXTURE_LIGHT_LEVELS - 1};
    for (size_t k = 0; k < sizeof levels / sizeof levels[0]; k++) {
        int want[R3D_TEXTURE_TINT_RGB];
        for (int c = 0; c < (int)R3D_TEXTURE_TINT_RGB; c++) {
            want[c] = mathi_min((tint[c] * albedo[c] * levels[k] * UINT8_MAX)
                                    / (R3D_TEXTURE_ONE * (R3D_TEXTURE_LIGHT_LEVELS - 1) * tint_luma),
                                UINT8_MAX);
        }
        const uint16_t native = rgb565_swap(mask_texture->colormap[levels[k]][1]);
        TEST_ASSERT_INT_WITHIN_MESSAGE(1, want[0] >> 3, (int)rgb565_r5(native), "red of colour 1");
        TEST_ASSERT_INT_WITHIN_MESSAGE(1, want[1] >> 2, (int)rgb565_g6(native), "green of colour 1");
        TEST_ASSERT_INT_WITHIN_MESSAGE(1, want[2] >> 3, (int)rgb565_b5(native), "blue of colour 1");
    }
    background(0);
    const r3d_span_target_t target = target_at(0);
    draw_masked(&target);
    int drawn = 0;
    for (int i = 0; i < PIXELS; i++) {
        if (depth_of(0, i) != BG_DEPTH) {
            drawn++;
            TEST_ASSERT_EQUAL_HEX16(mask_texture->colormap[R3D_TEXTURE_LIGHT_LEVELS - 1][1], buffers[i]);
        }
    }
    TEST_ASSERT_GREATER_THAN(COVERED_MIN, drawn);
}

/* Each level's texels are copied whole, back to back, and the texture points
 * at the copy. */
static void
test_mask1_moved_texels_copy_every_level_exactly(void) {
    uint32_t size;
    uint8_t* b = mask_entry(MASK_BIG_LOG2, 2, false, &size);
    uint8_t* texels = b + R3D_TEXTURE_HEADER_SIZE + MASK_PALETTE_BYTES;
    const size_t first = ((size_t)1 << (2 * MASK_BIG_LOG2)) / R3D_TEXTURE_MASK1_PER_BYTE;
    const size_t total = first + (first / 4);
    for (size_t i = 0; i < total; i++) {
        texels[i] = (uint8_t)((i * MASK_FILL_STEP) + 1);
    }
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
    TEST_ASSERT_EQUAL_UINT32(total, (uint32_t)r3d_texture_texel_bytes(mask_texture));
    uint8_t* spare = suite_test_calloc((2 * total) + 1, sizeof *spare);
    memcpy(spare, texels, total);
    uint8_t* moved = spare + total;
    moved[total] = MASK_GUARD;
    TEST_ASSERT_EQUAL_PTR(moved + total, r3d_texture_move_texels(mask_texture, moved));
    TEST_ASSERT_EQUAL_PTR(moved, mask_texture->texels[0]);
    TEST_ASSERT_EQUAL_PTR(moved + first, mask_texture->texels[1]);
    TEST_ASSERT_EQUAL_MEMORY(spare, moved, total);
    TEST_ASSERT_EQUAL_UINT8(MASK_GUARD, moved[total]);
}

/* A mesh's texturing: the LUVS entry, the pack holding its LTEX sibling, and
 * a scene of flat triangles seen at their own pixels, drawn through the
 * pipeline. */
#define MESH_ID           "m"
#define LUVS_BYTES_MAX    160
#define PACK_BYTES        1024
#define UV_PAIR_BYTES     (2 * sizeof(int16_t))
#define READ_VERTICES     4
#define READ_UVS          6 /* the vertices', then the second cluster's two on chart 1 */
#define READ_CLUSTERS     2
#define READ_TRIANGLES    10 /* three bytes of triangle codes, the last one part full */
#define READ_LAST         9  /* the second cluster's last triangle, the one on a chart */
#define READ_CHART_OFFSET 2  /* the second cluster's first vertex, 2, reads chart 1 at 4 */
#define UV_U_UNITS        3  /* 1/16 texel */
#define UV_V_UNITS        5
#define SCENE_VERTICES    3
#define SCENE_TRIANGLES   2
#define SCENE_LIGHT       200
#define SCENE_Z           2.0F
#define BEHIND_Z          (-2.0F)
#define UV_SPAN_UNITS     (TEX_SIDE << R3D_TEXTURE_UV_SHIFT) /* one texture side along a triangle's legs */
#define LEFT_COLUMNS      (SIDE / 2)
#define DISTINCT_MORE     3

typedef struct {
    int16_t positions[SCENE_VERTICES * SCENE_TRIANGLES][3];
    uint8_t colors[SCENE_VERTICES * SCENE_TRIANGLES][3];
    uint16_t triangles[SCENE_TRIANGLES][3];
    int16_t uvs[R3D_TEXTURE_CHARTS * SCENE_VERTICES * SCENE_TRIANGLES][2]; /* chart 0's, then chart 1's */
    r3d_lit_cluster_t cluster;
    r3d_lit_node_t node;
    r3d_pipeline_vertex_t cs[SCENE_VERTICES * SCENE_TRIANGLES];
    r3d_pipeline_rows_t rows[1];
    r3d_lit_mesh_t mesh;
    r3d_texture_t material[R3D_TEXTURE_CHARTS]; /* one a chart at most, as a mesh here has no more */
    r3d_texture_t* decoy;                       /* R3D_TEXTURE_NONE + 1 textures, for a draw that wrongly reads one */
    uint16_t face_colors[SCENE_TRIANGLES];
    r3d_mesh_texturing_t texturing;
    uint8_t luvs[LUVS_BYTES_MAX];
    uint8_t* pack_base;
    void* pack_raw;
    asset_pack_t pack;
    r3d_pipeline_work_t* work;
} scene_t;

static scene_t* scene;

static void
scene_cleanup(void) {
    if (scene != NULL) {
        free(scene->work);
        if (scene->decoy != NULL) {
            memory_free(scene->decoy);
        }
        test_free_aligned(scene->pack_raw);
    }
    free(scene);
    scene = NULL;
    cleanup();
}

/* An LUVS entry's sections, each as the reader exposes it. */
typedef struct {
    uint32_t vertices, uv_count, clusters, triangles;
    const int16_t (*uvs)[2];
    const int32_t* shifts;
    const uint8_t (*materials)[R3D_TEXTURE_CHARTS];
    const uint8_t* codes;
    uint16_t material_count; /* 0 reads as one */
} luvs_parts_t;

/* The LUVS entry of one material: the layout docs/assets/formats/LUVS.md
 * gives, the sections packed one after another; returns its size. */
static uint32_t
write_luvs(uint8_t* b, const luvs_parts_t* in) {
    const uint32_t uvs_off = R3D_TEXTURE_UVS_HEADER_SIZE;
    const uint32_t shifts_off = uvs_off + (in->uv_count * UV_PAIR_BYTES);
    const uint32_t clusters_off = shifts_off + (in->clusters * sizeof(int32_t));
    const uint32_t triangles_off = clusters_off + (in->clusters * R3D_TEXTURE_CHARTS);
    const uint32_t code_bytes =
        (in->triangles + R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE - 1U) / R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE;
    memset(b, 0, LUVS_BYTES_MAX);
    bytes_write_u16(b + R3D_TEXTURE_UVS_AT_VERSION, R3D_TEXTURE_UVS_VERSION);
    bytes_write_u16(b + R3D_TEXTURE_UVS_AT_MATERIAL_COUNT, in->material_count != 0 ? in->material_count : 1);
    bytes_write_u32(b + R3D_TEXTURE_UVS_AT_VERTEX_COUNT, in->vertices);
    bytes_write_u32(b + R3D_TEXTURE_UVS_AT_CLUSTER_COUNT, in->clusters);
    bytes_write_u32(b + R3D_TEXTURE_UVS_AT_TRIANGLE_COUNT, in->triangles);
    bytes_write_u32(b + R3D_TEXTURE_UVS_AT_UV_COUNT, in->uv_count);
    bytes_write_u32(b + R3D_TEXTURE_UVS_AT_UVS_OFF, uvs_off);
    bytes_write_u32(b + R3D_TEXTURE_UVS_AT_SHIFTS_OFF, shifts_off);
    bytes_write_u32(b + R3D_TEXTURE_UVS_AT_CLUSTERS_OFF, clusters_off);
    bytes_write_u32(b + R3D_TEXTURE_UVS_AT_TRIANGLES_OFF, triangles_off);
    memcpy(b + uvs_off, in->uvs, in->uv_count * UV_PAIR_BYTES);
    memcpy(b + shifts_off, in->shifts, in->clusters * sizeof(int32_t));
    memcpy(b + clusters_off, in->materials, in->clusters * R3D_TEXTURE_CHARTS);
    memcpy(b + triangles_off, in->codes, code_bytes);
    return triangles_off + code_bytes;
}

/* Triangle `t`'s `code` placed in a code byte. */
static uint8_t
code_at(int t, unsigned code) {
    return (uint8_t)(code << (((unsigned)t % R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE) * R3D_TEXTURE_UVS_CODE_BITS));
}

/* The scene and a pack of the one LTEX the mesh "m" names. */
static scene_t*
scene_fixture_of(const uint8_t* entry, uint32_t entry_bytes, const uint8_t* second, uint32_t second_bytes) {
    scene = calloc(1, sizeof *scene);
    suite_set_test_cleanup(scene_cleanup);
    TEST_ASSERT_NOT_NULL(scene);
    scene->work = malloc(r3d_pipeline_work_bytes());
    TEST_ASSERT_NOT_NULL(scene->work);
    scene->pack_base = test_alloc_aligned(PACK_BYTES, ASSET_PACK_BASE_ALIGN, &scene->pack_raw);
    TEST_ASSERT_NOT_NULL(scene->pack_base);
    test_pack_t built = test_pack_begin(scene->pack_base, PACK_BYTES, second == NULL ? 1 : 2);
    memcpy(test_pack_add(&built, MESH_ID R3D_TEXTURE_MATERIAL_SUFFIX "0", R3D_TEXTURE_ASSET, entry_bytes), entry,
           entry_bytes);
    if (second != NULL) {
        memcpy(test_pack_add(&built, MESH_ID R3D_TEXTURE_MATERIAL_SUFFIX "1", R3D_TEXTURE_ASSET, second_bytes), second,
               second_bytes);
    }
    const uint32_t total = test_pack_finish(&built);
    TEST_ASSERT_EQUAL(ASSET_OK, asset_pack_open(&scene->pack, scene->pack_base, total));
    return scene;
}

static scene_t*
scene_fixture(void) {
    fixture();
    return scene_fixture_of(ltex, TEX_BYTES, NULL, 0);
}

/* The scene whose material 0 is the INDEX4 texture and material 1 the MASK1
 * one of mask_texture_open(). */
static scene_t*
scene_fixture_pair(void) {
    fixture();
    const uint32_t size = mask_texture_open();
    return scene_fixture_of(ltex, TEX_BYTES, mask_ltex, size);
}

/* The same scene whose material is the MASK1 texture of mask_texture_open(). */
static scene_t*
scene_fixture_mask(void) {
    fixture();
    const uint32_t size = mask_texture_open();
    return scene_fixture_of(mask_ltex, size, NULL, 0);
}

static asset_status_t
open_texturing(scene_t* s, uint32_t size, const r3d_lit_mesh_t* mesh) {
    const asset_view_t view = {s->luvs, size};
    return r3d_texture_texturing_from_asset(&view, &s->pack, MESH_ID, mesh, s->material, R3D_TEXTURE_CHARTS,
                                            &s->texturing);
}

static void
corner(scene_t* s, int k, float x, float y, float z) {
    s->positions[k][0] = (int16_t)(x * R3D_SUBPIXEL * z);
    s->positions[k][1] = (int16_t)(y * R3D_SUBPIXEL * z);
    s->positions[k][2] = (int16_t)z;
    memset(s->colors[k], SCENE_LIGHT, sizeof s->colors[k]);
}

/* The mesh's UVs: on chart 0 the texture's first side along each
 * triangle's legs, on chart 1 `chart_1_sides` of them. */
static void
leg_uvs(scene_t* s, int triangles, int chart_1_sides) {
    for (int t = 0; t < triangles; t++) {
        for (int chart = 0; chart < R3D_TEXTURE_CHARTS; chart++) {
            const int16_t span = (int16_t)(chart == 0 ? UV_SPAN_UNITS : UV_SPAN_UNITS * chart_1_sides);
            const int16_t uv[SCENE_VERTICES][2] = {{0, 0}, {span, 0}, {0, span}};
            memcpy(s->uvs[(chart * triangles * SCENE_VERTICES) + (t * SCENE_VERTICES)], uv, sizeof uv);
        }
        for (int k = 0; k < SCENE_VERTICES; k++) {
            s->triangles[t][k] = (uint16_t)((t * SCENE_VERTICES) + k);
        }
    }
}

/* Builds the one-cluster mesh of `triangles` triangles whose corners are set,
 * with its texturing read from an LUVS entry of triangle codes `codes`; the
 * cluster's charts name the materials `chart_materials`, of `material_count`. */
static void
scene_mesh_with(scene_t* s, int triangles, uint8_t codes, const uint8_t chart_materials[R3D_TEXTURE_CHARTS],
                uint16_t material_count) {
    const int vertices = triangles * SCENE_VERTICES;
    const box3s_t reach = {{-INT16_MAX, -INT16_MAX, -8}, {INT16_MAX, INT16_MAX, 8}};
    s->cluster = (r3d_lit_cluster_t){0, (uint16_t)vertices, 0, (uint16_t)triangles, reach, true, 0, 0};
    s->node = (r3d_lit_node_t){reach, 0, 1, true};
    s->mesh = (r3d_lit_mesh_t){.positions = s->positions,
                               .colors = s->colors,
                               .triangles = s->triangles,
                               .clusters = &s->cluster,
                               .nodes = &s->node,
                               .vertex_count = vertices,
                               .triangle_count = triangles,
                               .cluster_count = 1,
                               .node_count = 1,
                               .position_scale = 1};
    const int32_t shifts[1] = {vertices};
    uint8_t materials[1][R3D_TEXTURE_CHARTS];
    memcpy(materials[0], chart_materials, R3D_TEXTURE_CHARTS);
    const luvs_parts_t parts = {(uint32_t)vertices,
                                (uint32_t)(R3D_TEXTURE_CHARTS * vertices),
                                1,
                                (uint32_t)triangles,
                                s->uvs,
                                shifts,
                                materials,
                                &codes,
                                material_count};
    const uint32_t size = write_luvs(s->luvs, &parts);
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &s->mesh));
    s->mesh.texturing = &s->texturing;
}

static void
scene_mesh(scene_t* s, int triangles, uint8_t codes, int charts) {
    const uint8_t chart_materials[R3D_TEXTURE_CHARTS] = {0, charts > 1 ? 0 : R3D_TEXTURE_NONE};
    scene_mesh_with(s, triangles, codes, chart_materials, 1);
}

/* Draws the scene into target `which`, with its texturing or plain. */
static void
draw_scene_into(scene_t* s, const r3d_span_target_t* target, bool textured) {
    const r3d_lens_t lens = r3d_pixel_lens(SIDE, SIDE);
    const uint16_t visible[1] = {0};
    r3d_pipeline_transform(&s->mesh, &lens, visible, 1, s->cs, s->rows, target->skip_hidden);
    s->mesh.texturing = textured ? &s->texturing : NULL;
    r3d_pipeline_draw(&s->mesh, &lens, visible, 1, s->cs, s->rows, target, s->work);
}

static void
draw_scene(scene_t* s, int which, bool textured) {
    const r3d_span_target_t target = target_at(which);
    draw_scene_into(s, &target, textured);
}

static const uint16_t*
colours_of(int which) {
    return buffers + (which * 2 * PIXELS);
}

static const uint16_t*
depths_of(int which) {
    return colours_of(which) + PIXELS;
}

static int
distinct_colours(int which) {
    bool* seen = calloc((size_t)UINT16_MAX + 1, sizeof *seen);
    TEST_ASSERT_NOT_NULL(seen);
    int n = 0;
    for (int i = 0; i < PIXELS; i++) {
        const uint16_t c = colours_of(which)[i];
        if (depths_of(which)[i] != R3D_DEPTH_EMPTY && !seen[c]) {
            seen[c] = true;
            n++;
        }
    }
    free(seen);
    return n;
}

/* An entry for READ_VERTICES vertices in READ_CLUSTERS clusters and
 * READ_TRIANGLES triangles: the first cluster, vertices 0-1 and triangles
 * 0-4, on chart 0 alone; the second, vertices 2-3 and triangles 5-9, on two
 * charts; every triangle plain but READ_LAST, on the second cluster's chart
 * 1. */
static const r3d_lit_cluster_t read_clusters[READ_CLUSTERS] = {
    {.vertex_first = 0, .vertex_count = 2, .triangle_first = 0, .triangle_count = 5},
    {.vertex_first = 2, .vertex_count = 2, .triangle_first = 5, .triangle_count = 5}};

static uint32_t
write_read_entry(scene_t* s) {
    const int16_t uvs[READ_UVS][2] = {{0, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}, {UV_U_UNITS, UV_V_UNITS}};
    const int32_t shifts[READ_CLUSTERS] = {0, READ_CHART_OFFSET};
    const uint8_t materials[READ_CLUSTERS][R3D_TEXTURE_CHARTS] = {{0, R3D_TEXTURE_NONE}, {0, 0}};
    uint8_t codes[3] = {0};
    codes[READ_LAST / R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE] = code_at(READ_LAST, 2);
    const luvs_parts_t parts = {READ_VERTICES, READ_UVS, READ_CLUSTERS, READ_TRIANGLES, uvs, shifts, materials,
                                codes,         0};
    return write_luvs(s->luvs, &parts);
}

static r3d_lit_mesh_t
read_mesh(void) {
    return (r3d_lit_mesh_t){.clusters = read_clusters,
                            .vertex_count = READ_VERTICES,
                            .cluster_count = READ_CLUSTERS,
                            .triangle_count = READ_TRIANGLES};
}

static void
test_luvs_entry_opens_and_exposes_its_codes_and_uvs(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
    TEST_ASSERT_EQUAL(1, s->texturing.material_count);
    TEST_ASSERT_EQUAL_PTR(s->material, s->texturing.materials);
    TEST_ASSERT_EQUAL_UINT8(0, s->texturing.cluster_material[0][0]);
    TEST_ASSERT_EQUAL_UINT8(R3D_TEXTURE_NONE, s->texturing.cluster_material[0][1]);
    TEST_ASSERT_EQUAL_UINT8(0, s->texturing.cluster_material[1][1]);
    for (int t = 0; t < READ_TRIANGLES; t++) {
        TEST_ASSERT_EQUAL_MESSAGE(t == READ_LAST ? 2U : R3D_TEXTURE_PLAIN, r3d_texture_triangle_code(&s->texturing, t),
                                  "a triangle code");
    }
    /* Chart 1 reads the vertex's UV past its shift, in 1/16 texel; chart 0
     * reads the vertex's own. */
    const vec2f_t on_1 = r3d_texture_uv(&s->texturing, 1, 1, READ_VERTICES - 1);
    TEST_ASSERT_EQUAL_FLOAT((float)UV_U_UNITS / (1 << R3D_TEXTURE_UV_SHIFT), on_1.x);
    TEST_ASSERT_EQUAL_FLOAT((float)UV_V_UNITS / (1 << R3D_TEXTURE_UV_SHIFT), on_1.y);
    const vec2f_t on_0 = r3d_texture_uv(&s->texturing, 1, 0, READ_VERTICES - 1);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, on_0.x);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, on_0.y);
}

static void
expect_refused(scene_t* s, uint32_t size, const r3d_lit_mesh_t* mesh, asset_status_t expected, const char* why) {
    memset(&s->texturing, 0xFF, sizeof s->texturing);
    TEST_ASSERT_EQUAL_MESSAGE(expected, open_texturing(s, size, mesh), why);
    TEST_ASSERT_NULL_MESSAGE(s->texturing.uvs, why);
    TEST_ASSERT_NULL_MESSAGE(s->texturing.cluster_material, why);
    TEST_ASSERT_NULL_MESSAGE(s->texturing.cluster_shift, why);
    TEST_ASSERT_NULL_MESSAGE(s->texturing.triangle_code, why);
    TEST_ASSERT_NULL_MESSAGE(s->texturing.materials, why);
    TEST_ASSERT_EQUAL_MESSAGE(0, s->texturing.material_count, why);
}

static void
test_luvs_entry_is_refused_when_its_counts_do_not_match_the_mesh(void) {
    scene_t* s = scene_fixture();
    const uint32_t size = write_read_entry(s);
    r3d_lit_mesh_t mesh = read_mesh();
    mesh.triangle_count++;
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "triangle count");
    mesh = read_mesh();
    mesh.vertex_count++;
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "vertex count");
    mesh = read_mesh();
    mesh.cluster_count++;
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "cluster count");
}

static void
test_luvs_entry_must_end_exactly_after_its_triangle_codes(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    expect_refused(s, size + 1, &mesh, ASSET_ERR_BOUNDS, "one byte more");
    expect_refused(s, size - 1, &mesh, ASSET_ERR_BOUNDS, "one byte less");
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
}

static void
test_luvs_cluster_material_past_the_count_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    const uint32_t clusters_off = bytes_read_u32(s->luvs + R3D_TEXTURE_UVS_AT_CLUSTERS_OFF);
    s->luvs[clusters_off + 1] = 1; /* one material: index 1 is past it, NONE is not */
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "material index");
}

/* Where each section of the read entry starts, and the bytes a test edits. */
static uint32_t
header_word(const scene_t* s, uint32_t at) {
    return bytes_read_u32(s->luvs + at);
}

static void
test_luvs_code_naming_chart_1_of_a_one_chart_cluster_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    s->luvs[header_word(s, R3D_TEXTURE_UVS_AT_TRIANGLES_OFF)] = code_at(0, 2);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "a code naming chart 1 of a cluster with one chart");
}

static void
test_luvs_chart_1_after_a_chart_with_no_material_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    s->luvs[header_word(s, R3D_TEXTURE_UVS_AT_CLUSTERS_OFF) + R3D_TEXTURE_CHARTS] = R3D_TEXTURE_NONE;
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "chart 1 after a chart with no material");
}

static void
test_luvs_chart_1_uvs_past_the_entrys_are_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    bytes_write_u32(s->luvs + header_word(s, R3D_TEXTURE_UVS_AT_SHIFTS_OFF) + sizeof(int32_t), READ_CHART_OFFSET + 1);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "chart 1's UVs one past the entry's");
}

/* The shift that puts the second cluster's chart 1 `moved` UVs from where the
 * entry has them. */
static void
shift_cluster_1(scene_t* s, int32_t moved) {
    bytes_write_u32(s->luvs + header_word(s, R3D_TEXTURE_UVS_AT_SHIFTS_OFF) + sizeof(int32_t),
                    (uint32_t)(int32_t)(READ_CHART_OFFSET + moved));
}

static void
test_luvs_negative_shift_of_a_two_chart_cluster_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    shift_cluster_1(s, -(int32_t)(read_clusters[1].vertex_first + READ_CHART_OFFSET + 1));
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "chart 1's UVs one before the entry's");
}

static void
test_luvs_chart_1_uvs_fitting_the_entry_exactly_at_each_end_open(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    TEST_ASSERT_EQUAL_UINT32(READ_UVS,
                             read_clusters[1].vertex_first + READ_CHART_OFFSET + read_clusters[1].vertex_count);
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
    shift_cluster_1(s, -(int32_t)(read_clusters[1].vertex_first + READ_CHART_OFFSET));
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
}

static void
test_luvs_one_chart_cluster_opens_with_a_shift_out_of_range(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    const int32_t far = 1000;
    bytes_write_u32(s->luvs + header_word(s, R3D_TEXTURE_UVS_AT_SHIFTS_OFF), (uint32_t)far);
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
    bytes_write_u32(s->luvs + header_word(s, R3D_TEXTURE_UVS_AT_SHIFTS_OFF), (uint32_t)-far);
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
}

/* Triangle `t`'s code byte, set to `code` with its neighbours' bits cleared. */
static void
set_code(scene_t* s, int t, unsigned code) {
    uint8_t* byte =
        s->luvs + header_word(s, R3D_TEXTURE_UVS_AT_TRIANGLES_OFF) + (t / R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE);
    *byte = code_at(t, code);
}

/* The read entry with no triangle on a chart, to set one code in. */
static uint32_t
write_plain_entry(scene_t* s) {
    const uint32_t size = write_read_entry(s);
    for (int t = 0; t < READ_TRIANGLES; t += R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE) {
        set_code(s, t, R3D_TEXTURE_PLAIN);
    }
    return size;
}

static void
test_luvs_code_3_in_a_two_chart_cluster_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_plain_entry(s);
    set_code(s, 7, R3D_TEXTURE_CHARTS + 1);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "code 3 in a cluster with two charts");
}

static void
test_luvs_bad_code_in_the_second_cluster_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_plain_entry(s);
    set_code(s, read_clusters[1].triangle_first, R3D_TEXTURE_CHARTS + 1);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "a bad code in cluster 1");
}

static void
test_luvs_bad_code_on_the_last_partly_packed_triangle_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    TEST_ASSERT_NOT_EQUAL(0, READ_TRIANGLES % R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE);
    const uint32_t size = write_plain_entry(s);
    set_code(s, READ_TRIANGLES - 1, R3D_TEXTURE_CHARTS + 1);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "a bad code on the last triangle");
}

static void
test_luvs_codes_up_to_the_clusters_last_chart_open(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_plain_entry(s);
    set_code(s, 0, 1);
    set_code(s, read_clusters[1].triangle_first, R3D_TEXTURE_CHARTS);
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
}

/* The read entry with chart `chart` of cluster `c` naming material `k`. */
static uint32_t
write_naming(scene_t* s, int c, int chart, uint8_t k) {
    const uint32_t size = write_read_entry(s);
    s->luvs[header_word(s, R3D_TEXTURE_UVS_AT_CLUSTERS_OFF) + (c * R3D_TEXTURE_CHARTS) + chart] = k;
    return size;
}

static void
test_luvs_chart_0_naming_the_material_count_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_naming(s, 0, 0, 1);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "chart 0 of cluster 0 naming material 1 of 1");
}

static void
test_luvs_second_clusters_chart_0_naming_the_material_count_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_naming(s, 1, 0, 1);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "chart 0 of cluster 1 naming material 1 of 1");
}

static void
test_luvs_second_clusters_chart_1_naming_the_material_count_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_naming(s, 1, 1, 1);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "chart 1 of cluster 1 naming material 1 of 1");
}

static void
test_luvs_material_one_below_the_count_opens_on_every_chart(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_naming(s, 1, 1, 0);
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
    TEST_ASSERT_EQUAL_UINT8(0, s->texturing.cluster_material[0][0]);
    TEST_ASSERT_EQUAL_UINT8(0, s->texturing.cluster_material[1][0]);
    TEST_ASSERT_EQUAL_UINT8(0, s->texturing.cluster_material[1][1]);
}

static void
test_luvs_with_fewer_uvs_than_vertices_is_refused(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_plain_entry(s);
    s->luvs[header_word(s, R3D_TEXTURE_UVS_AT_CLUSTERS_OFF) + R3D_TEXTURE_CHARTS + 1] = R3D_TEXTURE_NONE;
    TEST_ASSERT_EQUAL(ASSET_OK, open_texturing(s, size, &mesh));
    bytes_write_u32(s->luvs + R3D_TEXTURE_UVS_AT_UV_COUNT, READ_VERTICES - 1);
    expect_refused(s, size, &mesh, ASSET_ERR_FORMAT, "one UV fewer than vertices");
}

/* The read entry with the section offset at `at` set to `value`. */
static void
expect_offset_refused(scene_t* s, uint32_t at, uint32_t value, const char* why) {
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    bytes_write_u32(s->luvs + at, value);
    expect_refused(s, size, &mesh, ASSET_ERR_BOUNDS, why);
}

/* Past the written entry, aligned for every section. */
#define PAST_ENTRY 76U

static void
test_luvs_misaligned_uvs_offset_is_refused(void) {
    scene_t* s = scene_fixture();
    (void)write_read_entry(s);
    expect_offset_refused(s, R3D_TEXTURE_UVS_AT_UVS_OFF, header_word(s, R3D_TEXTURE_UVS_AT_UVS_OFF) + 1,
                          "UVs at an odd byte");
}

static void
test_luvs_misaligned_shifts_offset_is_refused(void) {
    scene_t* s = scene_fixture();
    (void)write_read_entry(s);
    expect_offset_refused(s, R3D_TEXTURE_UVS_AT_SHIFTS_OFF, header_word(s, R3D_TEXTURE_UVS_AT_SHIFTS_OFF) + 2,
                          "shifts off a 4-byte boundary");
}

static void
test_luvs_uvs_offset_inside_the_header_is_refused(void) {
    expect_offset_refused(scene_fixture(), R3D_TEXTURE_UVS_AT_UVS_OFF, 0, "UVs over the header");
}

static void
test_luvs_shifts_offset_inside_the_header_is_refused(void) {
    expect_offset_refused(scene_fixture(), R3D_TEXTURE_UVS_AT_SHIFTS_OFF, 0, "shifts over the header");
}

static void
test_luvs_clusters_offset_inside_the_header_is_refused(void) {
    expect_offset_refused(scene_fixture(), R3D_TEXTURE_UVS_AT_CLUSTERS_OFF, 0, "cluster materials over the header");
}

static void
test_luvs_triangles_offset_inside_the_header_is_refused(void) {
    expect_offset_refused(scene_fixture(), R3D_TEXTURE_UVS_AT_TRIANGLES_OFF, 0, "triangle codes over the header");
}

static void
test_luvs_uvs_running_past_the_entry_are_refused(void) {
    expect_offset_refused(scene_fixture(), R3D_TEXTURE_UVS_AT_UVS_OFF, PAST_ENTRY, "UVs past the entry");
}

static void
test_luvs_shifts_running_past_the_entry_are_refused(void) {
    expect_offset_refused(scene_fixture(), R3D_TEXTURE_UVS_AT_SHIFTS_OFF, PAST_ENTRY, "shifts past the entry");
}

static void
test_luvs_cluster_materials_running_past_the_entry_are_refused(void) {
    expect_offset_refused(scene_fixture(), R3D_TEXTURE_UVS_AT_CLUSTERS_OFF, PAST_ENTRY,
                          "cluster materials past the entry");
}

static void
test_luvs_triangle_codes_running_past_the_entry_are_refused(void) {
    expect_offset_refused(scene_fixture(), R3D_TEXTURE_UVS_AT_TRIANGLES_OFF, PAST_ENTRY,
                          "triangle codes past the entry");
}

static void
test_luvs_names_a_material_the_pack_lacks(void) {
    scene_t* s = scene_fixture();
    const r3d_lit_mesh_t mesh = read_mesh();
    const uint32_t size = write_read_entry(s);
    const asset_view_t view = {s->luvs, size};
    memset(&s->texturing, 0xFF, sizeof s->texturing);
    TEST_ASSERT_EQUAL(ASSET_ERR_NOT_FOUND,
                      r3d_texture_texturing_from_asset(&view, &s->pack, "other", &mesh, s->material, R3D_TEXTURE_CHARTS,
                                                       &s->texturing));
    TEST_ASSERT_NULL(s->texturing.uvs);
    TEST_ASSERT_NULL(s->texturing.triangle_code);
}

/* One cluster of two disjoint triangles, the left one in the left half,
 * each drawn as its code in `codes` says; chart 1 maps `chart_1_sides`
 * texture sides along the legs. */
static void
place_two_triangles(scene_t* s, int chart_1_sides) {
    const float left[3][2] = {{2, 4}, {22, 4}, {12, 40}};
    const float right[3][2] = {{26, 4}, {46, 4}, {36, 40}};
    for (int k = 0; k < SCENE_VERTICES; k++) {
        corner(s, k, left[k][0], left[k][1], SCENE_Z);
        corner(s, SCENE_VERTICES + k, right[k][0], right[k][1], SCENE_Z);
    }
    leg_uvs(s, SCENE_TRIANGLES, chart_1_sides);
}

static void
two_triangles(scene_t* s, uint8_t codes, int chart_1_sides) {
    place_two_triangles(s, chart_1_sides);
    scene_mesh(s, SCENE_TRIANGLES, codes, R3D_TEXTURE_CHARTS);
}

/* Pixels of target 1 that differ from target 0's plain draw, in the left
 * half and the right. */
static void
differing(int* left, int* right) {
    *left = 0;
    *right = 0;
    for (int i = 0; i < PIXELS; i++) {
        TEST_ASSERT_EQUAL_MESSAGE(depths_of(0)[i] != R3D_DEPTH_EMPTY, depths_of(1)[i] != R3D_DEPTH_EMPTY, "coverage");
        const bool differs = colours_of(0)[i] != colours_of(1)[i];
        (*((i % SIDE) < LEFT_COLUMNS ? left : right)) += differs;
    }
}

static void
expect_drawn_textured(bool marked, int differing_pixels, const char* which) {
    if (marked) {
        TEST_ASSERT_GREATER_THAN_MESSAGE(0, differing_pixels, which);
    } else {
        TEST_ASSERT_EQUAL_MESSAGE(0, differing_pixels, which);
    }
}

#if R3D_PATHS
static void
test_a_cluster_without_charts_uses_the_plain_loop(void) {
    scene_t* s = scene_fixture();
    place_two_triangles(s, 1);
    const uint8_t none[R3D_TEXTURE_CHARTS] = {R3D_TEXTURE_NONE, R3D_TEXTURE_NONE};
    scene_mesh_with(s, SCENE_TRIANGLES, 0, none, 1);
    for (int skip = 0; skip <= 1; skip++) {
        clear();
        draw_scene(s, 0, false);
        r3d_span_target_t target = target_at(1);
        target.skip_hidden = skip != 0;
        const uint64_t before = r3d_path_hits("draw.plain_clusters");
        draw_scene_into(s, &target, true);
        TEST_ASSERT_EQUAL_UINT(1, r3d_path_hits("draw.plain_clusters") - before);
        TEST_ASSERT_EQUAL_HEX16_ARRAY(colours_of(0), colours_of(1), PIXELS);
        TEST_ASSERT_EQUAL_HEX16_ARRAY(depths_of(0), depths_of(1), PIXELS);
    }
}

/* With the mesh's tiles plain, a cluster leaves the plain loop only for a
 * chart whose material always draws, on either chart. */
static void
test_with_tiles_plain_only_a_cluster_with_a_picture_leaves_the_plain_loop(void) {
    static const struct {
        uint8_t charts[R3D_TEXTURE_CHARTS];
        unsigned plain;
    } clusters[] = {{{0, R3D_TEXTURE_NONE}, 1}, {{0, 0}, 1}, {{1, R3D_TEXTURE_NONE}, 0}, {{1, 0}, 0}, {{0, 1}, 0}};

    scene_t* s = scene_fixture_pair();
    place_two_triangles(s, 1);
    for (size_t k = 0; k < sizeof clusters / sizeof clusters[0]; k++) {
        const uint8_t codes =
            clusters[k].charts[1] == R3D_TEXTURE_NONE ? code_at(0, 1) | code_at(1, 1) : code_at(0, 1) | code_at(1, 2);
        scene_mesh_with(s, SCENE_TRIANGLES, codes, clusters[k].charts, 2);
        clear();
        draw_scene(s, 0, false);
        s->mesh.tiles_plain = true;
        const uint64_t before = r3d_path_hits("draw.plain_clusters");
        draw_scene(s, 1, true);
        TEST_ASSERT_EQUAL_UINT(clusters[k].plain, r3d_path_hits("draw.plain_clusters") - before);
        if (clusters[k].plain != 0) {
            TEST_ASSERT_EQUAL_HEX16_ARRAY(colours_of(0), colours_of(1), PIXELS);
            TEST_ASSERT_EQUAL_HEX16_ARRAY(depths_of(0), depths_of(1), PIXELS);
        }
    }
}
#endif

/* An unmarked cluster, one without charts and a marked one draw together as
 * each does alone: a draw's place in one never carries into the next. */
static void
test_a_draw_goes_from_plain_clusters_back_to_a_textured_one(void) {
    scene_t* s = scene_fixture();
    two_triangles(s, code_at(0, R3D_TEXTURE_PLAIN) | code_at(1, 1), 1);
    const uint8_t materials[][R3D_TEXTURE_CHARTS] = {
        {0, R3D_TEXTURE_NONE}, {R3D_TEXTURE_NONE, R3D_TEXTURE_NONE}, {0, R3D_TEXTURE_NONE}};
    const uint16_t triangle[] = {0, 0, 1};
    const uint16_t order[] = {0, 1, 2};
    const int32_t shifts[] = {0, 0, 0};
    r3d_lit_cluster_t clusters[] = {s->cluster, s->cluster, s->cluster};
    const int count = (int)(sizeof clusters / sizeof clusters[0]);
    const r3d_lens_t lens = r3d_pixel_lens(SIDE, SIDE);
    r3d_pipeline_transform(&s->mesh, &lens, order, 1, s->cs, s->rows, false);
    for (int i = 0; i < count; i++) {
        clusters[i].triangle_first = triangle[i];
        clusters[i].triangle_count = 1;
    }
    s->mesh.clusters = clusters;
    s->texturing.cluster_material = materials;
    s->texturing.cluster_shift = shifts;
    clear();
    const r3d_span_target_t apart = target_at(0);
    for (int i = 0; i < count; i++) {
        r3d_pipeline_draw(&s->mesh, &lens, &order[i], 1, s->cs, NULL, &apart, s->work);
    }
    const r3d_span_target_t together = target_at(1);
    r3d_pipeline_draw(&s->mesh, &lens, order, count, s->cs, NULL, &together, s->work);
    TEST_ASSERT_GREATER_THAN(1, distinct_colours(0));
    TEST_ASSERT_EQUAL_HEX16_ARRAY(colours_of(0), colours_of(1), PIXELS);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(depths_of(0), depths_of(1), PIXELS);
}

static void
test_only_triangles_on_a_chart_draw_textured(void) {
    const unsigned codes[][SCENE_TRIANGLES] = {
        {1, R3D_TEXTURE_PLAIN}, {R3D_TEXTURE_PLAIN, 2}, {R3D_TEXTURE_PLAIN, R3D_TEXTURE_PLAIN}};
    for (size_t m = 0; m < sizeof codes / sizeof codes[0]; m++) {
        scene_t* s = scene_fixture();
        two_triangles(s, code_at(0, codes[m][0]) | code_at(1, codes[m][1]), 1);
        clear();
        draw_scene(s, 0, false);
        draw_scene(s, 1, true);
        int left, right;
        differing(&left, &right);
        expect_drawn_textured(codes[m][0] != R3D_TEXTURE_PLAIN, left, "the left triangle");
        expect_drawn_textured(codes[m][1] != R3D_TEXTURE_PLAIN, right, "the right triangle");
        scene_cleanup();
    }
}

/* A triangle on chart 1 reads chart 1's UVs: drawn on chart 1 it matches
 * itself drawn on chart 0 with the same UVs, and not chart 0's own. */
static void
test_a_triangle_on_chart_1_draws_with_chart_1s_uvs(void) {
    const int sides = 2;
    scene_t* s = scene_fixture();
    two_triangles(s, code_at(0, 2), sides);
    clear();
    draw_scene(s, 0, true);
    scene_mesh(s, SCENE_TRIANGLES, code_at(0, 1), R3D_TEXTURE_CHARTS);
    draw_scene(s, 1, true);
    for (int k = 0; k < SCENE_TRIANGLES * SCENE_VERTICES; k++) {
        for (int i = 0; i < 2; i++) {
            s->uvs[k][i] = (int16_t)(s->uvs[k][i] * sides);
        }
    }
    scene_mesh(s, SCENE_TRIANGLES, code_at(0, 1), R3D_TEXTURE_CHARTS);
    draw_scene(s, 2, true);
    int differs_from_chart_0 = 0;
    for (int i = 0; i < PIXELS; i++) {
        TEST_ASSERT_EQUAL_HEX16_MESSAGE(colours_of(2)[i], colours_of(0)[i], "chart 1 against the same UVs on chart 0");
        differs_from_chart_0 += colours_of(0)[i] != colours_of(1)[i];
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, differs_from_chart_0, "chart 1 drew chart 0's UVs");
}

static void
test_near_clipped_textured_triangle_keeps_its_coverage_and_its_pattern(void) {
    scene_t* s = scene_fixture();
    /* Two corners in front, one behind the near plane. */
    corner(s, 0, 8, 20, SCENE_Z);
    corner(s, 1, 40, 20, SCENE_Z);
    corner(s, 2, 0, 0, BEHIND_Z);
    leg_uvs(s, 1, 1);
    scene_mesh(s, 1, 1, 1);
    clear();
    draw_scene(s, 0, false);
    draw_scene(s, 1, true);
    int covered = 0;
    int differs = 0;
    for (int i = 0; i < PIXELS; i++) {
        const bool plain = depths_of(0)[i] != R3D_DEPTH_EMPTY;
        TEST_ASSERT_EQUAL_MESSAGE(plain, depths_of(1)[i] != R3D_DEPTH_EMPTY,
                                  "the clipped draws cover different pixels");
        covered += plain;
        differs += colours_of(0)[i] != colours_of(1)[i];
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered, "the clipped triangle covers too little to tell");
    TEST_ASSERT_GREATER_THAN_MESSAGE(covered / 2, differs, "the part in front is not textured");
    TEST_ASSERT_GREATER_THAN_MESSAGE(distinct_colours(0) + DISTINCT_MORE, distinct_colours(1),
                                     "the clipped triangle's UVs do not vary across it");
}

/* The perspective-divided fill. A floor triangle, its apex far at the top
 * and its base near, carries UVs that are the per-pixel truth only when u and
 * v divide by depth: divide_px 1 with no bend allowed is that truth. */
#define FLOOR_Z_NEAR      0.9F
#define FLOOR_Z_STEEP     0.2F  /* a depth ratio of 4.5 */
#define FLOOR_U_TEXELS    16.0F /* across the base, level 0's texels */
#define FLOOR_V_TEXELS    64.0F /* down the floor: 1.5 texels a row, still level 0 */
#define TRUTH_DIVIDE_PX   1
#define TRUTH_BEND        0.0F
#define DIVIDED_MISS_DIV  10    /* the dividing fill misses at most 1/10 of the floor's pixels */
#define AFFINE_MISS_TIMES 3     /* and affine misses over 3 times what it does */
#define TILES_FAR         60000 /* whole tiles of the test texture; 1/16 texel still exact in a float */

static render_texture_settings_t
settings_of(int divide_px, float bend) {
    /* every level reads its texels */
    return (render_texture_settings_t){divide_px, bend, 0, true};
}

#define FLOOR_SPAN 44 /* the floor's width and height in pixels */
#define FLOOR_X0   2
#define FLOOR_Y0   2

/* The floor over a w by h box: the apex at the top middle, the base along
 * the bottom, its UVs scaled with the size, so the texels a pixel stay the same. */
static void
floor_triangle_sized(r3d_span_vertex_t v[3], vec2f_t uv[3], float z_far, vec2f_t shift, int w, int h) {
    v[0] = vertex(FLOOR_X0 + ((float)w / 2), FLOOR_Y0, z_far, UINT8_MAX);
    v[1] = vertex(FLOOR_X0 + (float)w, FLOOR_Y0 + (float)h, FLOOR_Z_NEAR, UINT8_MAX);
    v[2] = vertex(FLOOR_X0, FLOOR_Y0 + (float)h, FLOOR_Z_NEAR, UINT8_MAX);
    const float u = FLOOR_U_TEXELS * (float)w / FLOOR_SPAN;
    const float t = FLOOR_V_TEXELS * (float)h / FLOOR_SPAN;
    uv[0] = (vec2f_t){(u / 2) + shift.x, shift.y};
    uv[1] = (vec2f_t){u + shift.x, t + shift.y};
    uv[2] = (vec2f_t){shift.x, t + shift.y};
}

/* A w by h floor, its apex at depth z_far, drawn with `tex` into target
 * `which` with `settings`. */
static void
draw_floor_sized(int which, const r3d_texture_t* tex, render_texture_settings_t settings, float z_far, vec2f_t shift,
                 int w, int h) {
    r3d_span_vertex_t v[3];
    vec2f_t uv[3];
    floor_triangle_sized(v, uv, z_far, shift, w, h);
    r3d_span_target_t target = target_at(which);
    r3d_span_set_texture(&target, &settings);
    r3d_span_textured_triangle(&target, &v[0], &v[1], &v[2], uv, tex);
}

/* The INDEX4 floor, its apex at depth z_far, drawn into target `which` with `settings`. */
static void
draw_floor(int which, render_texture_settings_t settings, float z_far, vec2f_t shift) {
    draw_floor_sized(which, texture, settings, z_far, shift, FLOOR_SPAN, FLOOR_SPAN);
}

static int
colours_differing(int a, int b) {
    int n = 0;
    for (int i = 0; i < PIXELS; i++) {
        n += colours_of(a)[i] != colours_of(b)[i];
    }
    return n;
}

static int
covered_pixels(int which) {
    int n = 0;
    for (int i = 0; i < PIXELS; i++) {
        n += depths_of(which)[i] != R3D_DEPTH_EMPTY;
    }
    return n;
}

static void
test_a_steep_floor_dividing_samples_near_the_per_pixel_truth_and_affine_does_not(void) {
    fixture();
    clear();
    const vec2f_t none = vec2f_zero();
    draw_floor(0, settings_of(TRUTH_DIVIDE_PX, TRUTH_BEND), FLOOR_Z_STEEP, none);
    draw_floor(1, RENDER_SETTINGS_DEFAULT.texture, FLOOR_Z_STEEP, none);
    draw_floor(2, settings_of(0, RENDER_SETTINGS_DEFAULT.texture.affine_bend), FLOOR_Z_STEEP, none);
    const int covered = covered_pixels(0);
    const int divided = colours_differing(0, 1);
    const int affine = colours_differing(0, 2);
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered, "the floor covers too little to tell");
    TEST_ASSERT_LESS_OR_EQUAL_MESSAGE(covered / DIVIDED_MISS_DIV, divided, "dividing strays from the truth");
    TEST_ASSERT_GREATER_THAN_MESSAGE(AFFINE_MISS_TIMES * divided, affine, "affine is not measurably farther");
}

/* One footprint, the bend estimate's two sides. The estimate is the texels
 * the triangle spans times its depth spread, against the bend allowed times
 * 4 times the far depth: with the base spanning about FLOOR_V_TEXELS texels
 * and 8 texels allowed it passes where z_far is about FLOOR_Z_NEAR / 1.5. */
#define LIMIT_BEND   8.0F
#define Z_FAR_MILD   0.66F /* just over the limit: bends too little to divide */
#define Z_FAR_BENT   0.54F /* just under it: divides */
#define DIVIDE_PX_16 16

static void
test_a_floor_divides_only_past_the_bend_the_setting_allows(void) {
    fixture();
    clear();
    const vec2f_t none = vec2f_zero();
    draw_floor(0, settings_of(0, LIMIT_BEND), Z_FAR_MILD, none);
    draw_floor(1, settings_of(DIVIDE_PX_16, LIMIT_BEND), Z_FAR_MILD, none);
    draw_floor(2, settings_of(0, LIMIT_BEND), Z_FAR_BENT, none);
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered_pixels(0), "the floor covers too little to tell");
    TEST_ASSERT_EQUAL_MESSAGE(0, colours_differing(0, 1), "a bend under the allowance divided");
    clear();
    draw_floor(0, settings_of(0, LIMIT_BEND), Z_FAR_BENT, none);
    draw_floor(1, settings_of(DIVIDE_PX_16, LIMIT_BEND), Z_FAR_BENT, none);
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, colours_differing(0, 1), "a bend over the allowance stepped affine");
}

/* The steep floor with its UVs times COARSE_UV_TIMES reads level 1, which the
 * test fills with a pattern. The bend is measured in the read level's texels:
 * by default it divides. */
#define COARSE_UV_TIMES 2.0F
#define COARSE_LEVEL    1

static void
draw_coarse_floor(int which, render_texture_settings_t settings) {
    r3d_span_vertex_t v[3];
    vec2f_t uv[3];
    floor_triangle_sized(v, uv, FLOOR_Z_STEEP, vec2f_zero(), FLOOR_SPAN, FLOOR_SPAN);
    for (int i = 0; i < 3; i++) {
        uv[i] = vec2f_scale(uv[i], COARSE_UV_TIMES);
    }
    r3d_span_target_t target = target_at(which);
    r3d_span_set_texture(&target, &settings);
    r3d_span_textured_triangle(&target, &v[0], &v[1], &v[2], uv, texture);
}

static void
test_a_floor_reading_a_coarse_level_divides_when_it_bends(void) {
    fixture();
    /* Level 0's first rows as level 1's texels: a pattern at the coarse level. */
    const int side = TEX_SIDE >> COARSE_LEVEL;
    memcpy((uint8_t*)texture->texels[COARSE_LEVEL], texture->texels[0], (size_t)(side * side) / 2);
    clear();
    draw_coarse_floor(0, settings_of(0, RENDER_SETTINGS_DEFAULT.texture.affine_bend));
    draw_coarse_floor(1, RENDER_SETTINGS_DEFAULT.texture);
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered_pixels(0), "the floor covers too little to tell");
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, colours_differing(0, 1), "a bent floor reading a coarse level stepped affine");
}

/* divide_px 0 steps affine, whatever the depth: the colours are what the
 * same UVs give with no depth spread at all. */
static void
test_divide_px_0_draws_the_same_at_any_depth(void) {
    fixture();
    clear();
    const vec2f_t none = vec2f_zero();
    draw_floor(0, settings_of(0, 0.0F), FLOOR_Z_STEEP, none);
    draw_floor(1, settings_of(0, 0.0F), FLOOR_Z_NEAR, none);
    draw_floor(2, settings_of(DIVIDE_PX_16, 0.0F), FLOOR_Z_STEEP, none);
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered_pixels(0), "the floor covers too little to tell");
    TEST_ASSERT_EQUAL(0, colours_differing(0, 1));
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, colours_differing(0, 2), "the same floor does not divide when asked");
}

/* Greys whose light lies above and below the middle of two levels. */
#define LIGHT_GREY_UP   180.0F
#define LIGHT_GREY_DOWN 175.0F
#define LIGHT_ONE       256 /* a light level in the 8.8 the span steps */
static const float light_greys[] = {LIGHT_GREY_UP, LIGHT_GREY_DOWN};
#define LIGHT_GREYS (sizeof light_greys / sizeof light_greys[0])

/* The light level `grey` asks for, in 1/LIGHT_ONE of a level. */
static int
light_of(float grey) {
    return (int)(grey * (float)((R3D_TEXTURE_LIGHT_LEVELS - 1) * LIGHT_ONE) / (float)UINT8_MAX);
}

/* One texel under one light: dithered, each pixel is the level the Bayer
 * threshold at its place picks of the two around the light; plain, every
 * pixel is the nearest one. */
static void
test_constant_light_dithers_between_two_levels_and_plain_light_takes_the_nearest(void) {
    fixture();
    const vec2f_t uv[3] = {{7.5F, 1.5F}, {7.5F, 1.5F}, {7.5F, 1.5F}}; /* a MEAN_INDEX texel */
    for (size_t k = 0; k < LIGHT_GREYS; k++) {
        const int light = light_of(light_greys[k]);
        const int low = light / LIGHT_ONE;
        const uint16_t two[] = {texture->colormap[low][MEAN_INDEX], texture->colormap[low + 1][MEAN_INDEX]};
        TEST_ASSERT_NOT_EQUAL_MESSAGE(two[0], two[1], "the two levels look alike");
        const uint16_t nearest = two[light % LIGHT_ONE >= LIGHT_ONE / 2];
        clear();
        draw_corner(0, light_greys[k], uv);
        r3d_span_target_t plain = target_at(1);
        plain.texture_plain_light = true;
        const r3d_span_vertex_t a = vertex(0, 0, 0.5F, light_greys[k]), b = vertex(SIDE, 0, 0.5F, light_greys[k]),
                                c = vertex(0, SIDE, 0.5F, light_greys[k]);
        r3d_span_textured_triangle(&plain, &a, &b, &c, uv, texture);
        int seen[2] = {0};
        for (int i = 0; i < PIXELS; i++) {
            if (depths_of(0)[i] == R3D_DEPTH_EMPTY) {
                continue;
            }
            const int threshold = bayer4x4[(i / SIDE) % BAYER4_SIDE][(i % SIDE) % BAYER4_SIDE];
            const bool up = (light % LIGHT_ONE) + (threshold * LIGHT_ONE / BAYER4_LEVELS) >= LIGHT_ONE;
            seen[up]++;
            TEST_ASSERT_EQUAL_HEX16_MESSAGE(two[up], colours_of(0)[i], "a dithered pixel");
            TEST_ASSERT_EQUAL_HEX16_MESSAGE(nearest, colours_of(1)[i], "a plain pixel");
        }
        TEST_ASSERT_GREATER_THAN_MESSAGE(0, mathi_min(seen[0], seen[1]), "the dither drew one level");
        TEST_ASSERT_EQUAL_UINT16_ARRAY_MESSAGE(depths_of(0), depths_of(1), PIXELS, "plain light moved a depth");
    }
}

/* Target `which`'s drawn pixels whose colour is not one of `row`'s. */
static int
pixels_off_row(int which, const uint16_t row[R3D_TEXTURE_COLOURS]) {
    int off = 0;
    for (int i = 0; i < PIXELS; i++) {
        bool found = depths_of(which)[i] == R3D_DEPTH_EMPTY;
        for (int colour = 0; colour < R3D_TEXTURE_COLOURS; colour++) {
            found = found || colours_of(which)[i] == row[colour];
        }
        off += !found;
    }
    return off;
}

/* The fills with a walk of their own, a dividing INDEX4 floor and a MASK1
 * one, take plain light too: every pixel is of the nearest level's row. */
static void
test_plain_light_reaches_the_dividing_and_the_mask1_fill(void) {
    fixture();
    mask_texture_open();
    const r3d_texture_t* textures[] = {texture, mask_texture};
    const int light = light_of(LIGHT_GREY_UP);
    r3d_span_vertex_t v[3];
    vec2f_t uv[3];
    floor_triangle_sized(v, uv, FLOOR_Z_STEEP, vec2f_zero(), FLOOR_SPAN, FLOOR_SPAN);
    for (int i = 0; i < 3; i++) {
        v[i].r = v[i].g = v[i].b = LIGHT_GREY_UP;
    }
    for (size_t k = 0; k < sizeof textures / sizeof textures[0]; k++) {
        const uint16_t* nearest = textures[k]->colormap[(light + (LIGHT_ONE / 2)) / LIGHT_ONE];
        clear();
        for (int plain = 0; plain < 2; plain++) {
            r3d_span_target_t target = target_at(plain);
            target.texture_plain_light = plain != 0;
            r3d_span_textured_triangle(&target, &v[0], &v[1], &v[2], uv, textures[k]);
        }
        TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered_pixels(1), "the floor covers too little to tell");
        TEST_ASSERT_GREATER_THAN_MESSAGE(0, pixels_off_row(0, nearest), "the dither drew one level");
        TEST_ASSERT_EQUAL_MESSAGE(0, pixels_off_row(1, nearest), "a plain pixel off the nearest level");
    }
}

/* What r3d_texture_segment_px() returns as the bend grows by doubling,
 * for a triangle of `side` pixels: affine first, then the longest segments,
 * shortening to divide_px for a strong bend. */
#define SEG_BEND_ALLOWED 1.0F
#define SEG_Z_NEAR       2.0F
#define SEG_Z_FAR        1.0F
#define SEG_EXTENT_FIRST (1.0F / 16.0F)
#define SEG_EXTENT_LAST  16384.0F
#define SEG_DIVIDE_PX    4
#define SEG_SIDE_WIDE    (4.0F * RENDER_TEXTURE_DIVIDE_PX_MAX)

static void
test_the_segment_grows_past_divide_px_for_a_mild_bend_and_no_further_than_the_max(void) {
    int last = 0;
    bool affine = false, grown = false, capped = false, held = false;
    for (float e = SEG_EXTENT_FIRST; e <= SEG_EXTENT_LAST; e *= 2.0F) {
        const int px = r3d_texture_segment_px(SEG_DIVIDE_PX, SEG_BEND_ALLOWED, e, SEG_Z_NEAR, SEG_Z_FAR, SEG_SIDE_WIDE);
        TEST_ASSERT_LESS_OR_EQUAL(RENDER_TEXTURE_DIVIDE_PX_MAX, px);
        if (px == 0) {
            TEST_ASSERT_FALSE_MESSAGE(grown || held, "affine again after a bend that divided");
            affine = true;
        } else {
            TEST_ASSERT_GREATER_OR_EQUAL(SEG_DIVIDE_PX, px);
            TEST_ASSERT_TRUE_MESSAGE(last == 0 || px <= last, "a stronger bend took a longer segment");
            grown |= px > SEG_DIVIDE_PX && px < RENDER_TEXTURE_DIVIDE_PX_MAX;
            capped |= px == RENDER_TEXTURE_DIVIDE_PX_MAX;
            held |= px == SEG_DIVIDE_PX;
        }
        last = px != 0 ? px : last;
    }
    TEST_ASSERT_TRUE_MESSAGE(affine, "no bend was small enough to step affine");
    TEST_ASSERT_TRUE_MESSAGE(grown, "no mild bend grew the segment");
    TEST_ASSERT_TRUE_MESSAGE(capped, "a mild bend did not reach the max");
    TEST_ASSERT_TRUE_MESSAGE(held, "a strong bend left divide_px");
}

/* A divide_px that cannot double within the max stays, and 0 is affine at any bend. */
static void
test_the_segment_stays_put_when_it_cannot_double_and_divide_px_0_is_affine(void) {
    const int stays = (RENDER_TEXTURE_DIVIDE_PX_MAX / 2) + 1;
    for (float e = SEG_EXTENT_FIRST; e <= SEG_EXTENT_LAST; e *= 2.0F) {
        TEST_ASSERT_EQUAL(0, r3d_texture_segment_px(0, SEG_BEND_ALLOWED, e, SEG_Z_NEAR, SEG_Z_FAR, SEG_SIDE_WIDE));
        const int px = r3d_texture_segment_px(stays, SEG_BEND_ALLOWED, e, SEG_Z_NEAR, SEG_Z_FAR, SEG_SIDE_WIDE);
        TEST_ASSERT_TRUE(px == 0 || px == stays);
    }
}

/* A span of exactly n pixels, so its last segment is n mod divide long: a
 * target n wide under a triangle that covers it, the span's last pixel
 * against the per-pixel truth. */
#define SPAN_ROWS          24
#define SPAN_DIVIDE_PX     8
#define SPAN_LAST_MISS_DIV 8 /* of the rows' last pixels, at most 1/8 stray from the truth */

static void
span_triangle(r3d_span_vertex_t v[3], vec2f_t uv[3]) {
    v[0] = vertex(-50, -40, 0.1F, UINT8_MAX);
    v[1] = vertex(150, -40, 0.5F, UINT8_MAX);
    v[2] = vertex(20, 80, FLOOR_Z_NEAR, UINT8_MAX);
    uv[0] = (vec2f_t){-60, -20};
    uv[1] = (vec2f_t){180, -20};
    uv[2] = (vec2f_t){24, 40};
}

static int
last_pixels_straying(int n, int divide_px) {
    const size_t pixels = (size_t)n * SPAN_ROWS;
    uint16_t* both = calloc(pixels * 4, sizeof *both); /* colour and depth, truth and dividing */
    TEST_ASSERT_NOT_NULL(both);
    r3d_span_vertex_t v[3];
    vec2f_t uv[3];
    span_triangle(v, uv);
    for (int k = 0; k < 2; k++) {
        uint16_t* color = both + (k * 2 * pixels);
        r3d_span_target_t target = r3d_span_target(color, color + pixels, n, 0, SPAN_ROWS);
        const render_texture_settings_t settings = settings_of(k == 0 ? TRUTH_DIVIDE_PX : divide_px, TRUTH_BEND);
        r3d_span_set_texture(&target, &settings);
        r3d_span_textured_triangle(&target, &v[0], &v[1], &v[2], uv, texture);
    }
    int straying = 0;
    for (int y = 0; y < SPAN_ROWS; y++) {
        const size_t last = ((size_t)y * (size_t)n) + (size_t)n - 1;
        TEST_ASSERT_NOT_EQUAL(R3D_DEPTH_EMPTY, both[pixels + last]);
        straying += both[last] != both[(2 * pixels) + last];
    }
    free(both);
    return straying;
}

static void
test_a_spans_last_pixel_matches_the_truth_at_every_length_around_a_segment(void) {
    fixture();
    const int lengths[] = {1, SPAN_DIVIDE_PX, SPAN_DIVIDE_PX + 1, (2 * SPAN_DIVIDE_PX) - 1};
    for (size_t i = 0; i < sizeof lengths / sizeof lengths[0]; i++) {
        TEST_ASSERT_LESS_OR_EQUAL_MESSAGE(SPAN_ROWS / SPAN_LAST_MISS_DIV,
                                          last_pixels_straying(lengths[i], SPAN_DIVIDE_PX),
                                          "a span's last pixel strays from the truth");
    }
}

/* A MASK1 entry of two levels whose level 1 keeps the texels mask_kept() does,
 * opened into mask_texture; level 0 stays all holes. */
static void
mask_two_levels_open(void) {
    uint32_t size;
    uint8_t* b = mask_entry(MASK_BIG_LOG2, 2, false, &size);
    uint8_t* level_1 =
        b + R3D_TEXTURE_HEADER_SIZE + MASK_PALETTE_BYTES + r3d_texture_level_bytes(R3D_TEXTURE_MASK1, MASK_BIG_LOG2);
    const int side = 1 << (MASK_BIG_LOG2 - 1);
    for (int y = 0; y < side; y++) {
        for (int x = 0; x < side; x++) {
            if (mask_kept(x, y)) {
                bits8_set(level_1, (size_t)((y * side) + x));
            }
        }
    }
    TEST_ASSERT_EQUAL(ASSET_OK, mask_open(size));
}

/* A MASK1 triangle whose level is at far_level is cut as at far_level 0: the
 * holes keep their pixel's colour and depth, not the plain fill's. */
static void
test_a_mask1_triangle_at_the_far_level_keeps_its_holes(void) {
    fixture();
    mask_two_levels_open();
    background(0);
    background(1);
    background(2);
    r3d_span_target_t off = target_at(0);
    r3d_span_target_t far = target_at(1);
    off.texture_far_level = 0;
    far.texture_far_level = 1;
    draw_masked_stepping(&off, MASK_LEVEL_1_STEP);
    draw_masked_stepping(&far, MASK_LEVEL_1_STEP);
    plain_corner(2);
    int drawn = 0;
    int covered = 0;
    for (int i = 0; i < PIXELS; i++) {
        drawn += depths_of(0)[i] != BG_DEPTH;
        covered += depths_of(2)[i] != BG_DEPTH;
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, drawn, "nothing kept: the pattern tells nothing");
    TEST_ASSERT_LESS_THAN_MESSAGE(covered, drawn, "no hole: the pattern tells nothing");
    TEST_ASSERT_EQUAL_UINT16_ARRAY_MESSAGE(colours_of(0), colours_of(1), PIXELS, "a far MASK1 colour differs");
    TEST_ASSERT_EQUAL_UINT16_ARRAY_MESSAGE(depths_of(0), depths_of(1), PIXELS, "a far MASK1 depth differs");
}

#define NEARER_DEPTH     0xF000 /* in front of every depth a test triangle draws */
#define NEARER_FIRST_COL 8      /* the columns of a prefilled nearer stripe */
#define NEARER_LAST_COL  19

/* Target `which` as a window's background: colour BG_COLOUR, depth BG_DEPTH,
 * but a stripe of columns already nearer than any triangle. */
static void
background_with_nearer_stripe(int which) {
    background(which);
    uint16_t* depth = buffers + (which * 2 * PIXELS) + PIXELS;
    for (int y = 0; y < SIDE; y++) {
        for (int x = NEARER_FIRST_COL; x <= NEARER_LAST_COL; x++) {
            depth[(y * SIDE) + x] = NEARER_DEPTH;
        }
    }
}

/* The writer follows a far INDEX4 triangle over the pixels the far fill drew
 * and no other: those drawn at the triangle's depth, none behind the nearer
 * stripe the depth test rejected. */
static void
test_writers_mark_exactly_the_pixels_a_far_fill_drew(void) {
    fixture();
    background_with_nearer_stripe(0);
    background_with_nearer_stripe(1);
    r3d_span_target_t target = target_at(0);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    target.texture_far_level = LEVEL_2;
    const r3d_span_vertex_t a = vertex(0, 0, 0.5F, BRIGHTEST), b = vertex(SIDE, 0, 0.5F, BRIGHTEST),
                            c = vertex(0, SIDE, 0.5F, BRIGHTEST);
    r3d_span_textured_triangle(&target, &a, &b, &c, minified, texture);
    plain_corner(1);
    int marked = 0;
    int rejected = 0;
    for (int y = 0; y < SIDE; y++) {
        for (int x = 0; x < SIDE; x++) {
            const int i = (y * SIDE) + x;
            const bool far_drew = colours_of(0)[i] != BG_COLOUR;
            rejected += depths_of(0)[i] == NEARER_DEPTH && x < SIDE - y;
            TEST_ASSERT_EQUAL_MESSAGE(far_drew, marks[i], "a pixel's mark against the far fill");
            if (far_drew) {
                marked++;
                TEST_ASSERT_EQUAL_HEX16_MESSAGE(depths_of(1)[i], depths_of(0)[i], "a far pixel's depth");
            }
        }
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(PIXELS / 4, marked, "too little drawn: the triangle tells nothing");
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, rejected, "no rejected pixel: the stripe tells nothing");
}

/* A narrow steep triangle drawn whole, and again through row windows as
 * draw_slice cuts them: the bend estimate is judged on the whole triangle, so
 * every pixel agrees. WINDOW_BEND allows what a window seeing only a few
 * rows would take for affine, had it judged by its own box. */
#define WINDOW_Z_FAR      0.05F
#define WINDOW_Z_NEAR     0.95F
#define WINDOW_Z_SIDE     0.5F /* the base slants in depth too, so a span bends along its row */
#define WINDOW_V_TEXELS   12.0F
#define WINDOW_BEND       12.0F
#define WINDOW_DIVIDE_PX  4
#define WINDOWS_MAX       3
#define WINDOW_NARROW_ROW 40 /* the last window: few rows of a triangle some 45 tall */

static void
window_triangle(r3d_span_vertex_t v[3], vec2f_t uv[3]) {
    v[0] = vertex(13.2F, 1.1F, WINDOW_Z_FAR, UINT8_MAX);
    v[1] = vertex(20.3F, 46.7F, WINDOW_Z_NEAR, UINT8_MAX);
    v[2] = vertex(14.0F, 46.7F, WINDOW_Z_SIDE, UINT8_MAX);
    uv[0] = vec2f_zero();
    uv[1] = (vec2f_t){0.75F, WINDOW_V_TEXELS};
    uv[2] = (vec2f_t){0.0625F, WINDOW_V_TEXELS};
}

static void
assert_row_windows_match(const r3d_span_vertex_t v[3], const vec2f_t uv[3], const char* colour_failure) {
    clear();
    const render_texture_settings_t settings = settings_of(WINDOW_DIVIDE_PX, WINDOW_BEND);
    r3d_span_target_t whole = target_at(0);
    r3d_span_set_texture(&whole, &settings);
    r3d_span_textured_triangle(&whole, &v[0], &v[1], &v[2], uv, texture);
    const int cuts[][WINDOWS_MAX + 1] = {{0, SIDE / 2, SIDE, SIDE}, {0, 4, WINDOW_NARROW_ROW, SIDE}};
    for (size_t c = 0; c < sizeof cuts / sizeof cuts[0]; c++) {
        memset(buffers + (2 * PIXELS), 0, sizeof(*buffers) * 2 * PIXELS);
        for (int w = 0; w < WINDOWS_MAX; w++) {
            const int row0 = cuts[c][w];
            const int row1 = cuts[c][w + 1];
            if (row0 == row1) {
                continue;
            }
            uint16_t* color = buffers + (2 * PIXELS) + ((size_t)row0 * SIDE);
            r3d_span_target_t window = r3d_span_target(color, color + PIXELS, SIDE, row0, row1);
            r3d_span_set_texture(&window, &settings);
            r3d_span_textured_triangle(&window, &v[0], &v[1], &v[2], uv, texture);
        }
        TEST_ASSERT_GREATER_THAN_MESSAGE(0, covered_pixels(0), "the triangle draws nothing");
        TEST_ASSERT_EQUAL_UINT16_ARRAY_MESSAGE(buffers, buffers + (2 * PIXELS), PIXELS, colour_failure);
        TEST_ASSERT_EQUAL_UINT16_ARRAY_MESSAGE(depths_of(0), depths_of(1), PIXELS, "a window's depth differs");
    }
}

static void
test_row_windows_draw_the_pixels_the_whole_target_does(void) {
    fixture();
    r3d_span_vertex_t v[3];
    vec2f_t uv[3];
    window_triangle(v, uv);
    assert_row_windows_match(v, uv, "a dividing window's colour differs");
}

static void
test_row_window_planes_match_the_whole_canvas_through_clipping(void) {
    fixture();
    static const int offsets[][2] = {{0, 0}, {3, -4}, {-2, 1}, {-2, -4}};
    static const vec2f_t uv[3] = {{0, 0}, {TEX_SIDE, 0}, {0, TEX_SIDE}};
    static const vec2f_t single_texel[3] = {{TEX_SIDE - 1, 0}, {TEX_SIDE - 1, 0}, {TEX_SIDE - 1, 0}};
    for (size_t i = 0; i < sizeof offsets / sizeof offsets[0]; i++) {
        const int x = offsets[i][0];
        const int y = offsets[i][1];
        const r3d_span_vertex_t v[3] = {
            vertex(x + 2.2F, y + 1.1F, WINDOW_Z_FAR, 32.5F),
            vertex(x + 43.3F, y + 35.7F, WINDOW_Z_NEAR, 223.75F),
            vertex(x + 0.6F, y + 46.7F, WINDOW_Z_SIDE, 127.25F),
        };
        assert_row_windows_match(v, uv, "a window's colour differs");
        assert_row_windows_match(v, single_texel, "a window's light differs");
    }
}

/* A triangle far taller than a narrow target, its depth bending mildly:
 * judged on its whole box the segments grow to the max, judged on a short
 * window's box they stop shorter, so a window that took its own box would
 * step its pixels apart from the whole's. Its u and v run half a texel a
 * pixel, so the bend estimate's extent is half the side. */
#define TALL_COLUMNS    16
#define TALL_ROWS_ALL   96
#define TALL_X_LEFT     (-10)
#define TALL_X_RIGHT    42
#define TALL_Y_TOP      (-20)
#define TALL_Y_BOTTOM   140
#define TALL_SIDE       (TALL_Y_BOTTOM - TALL_Y_TOP) /* the whole box's longer side */
#define TALL_Z_FAR      0.1F
#define TALL_Z_NEAR     0.9F
#define TALL_Z_MID      0.5F
#define TALL_TEXEL_STEP 0.5F
#define TALL_BEND       8.0F
#define TALL_WINDOW     4 /* a window's rows, the few a slice of a two-core draw holds */

static void
tall_triangle(r3d_span_vertex_t v[3], vec2f_t uv[3]) {
    v[0] = vertex(TALL_X_LEFT, TALL_Y_TOP, TALL_Z_FAR, UINT8_MAX);
    v[1] = vertex(TALL_X_RIGHT, TALL_Y_BOTTOM, TALL_Z_NEAR, UINT8_MAX);
    v[2] = vertex(TALL_X_LEFT, TALL_Y_BOTTOM, TALL_Z_MID, UINT8_MAX);
    const vec2f_t corner[3] = {{TALL_X_LEFT, TALL_Y_TOP}, {TALL_X_RIGHT, TALL_Y_BOTTOM}, {TALL_X_LEFT, TALL_Y_BOTTOM}};
    for (int i = 0; i < 3; i++) {
        uv[i] = (vec2f_t){corner[i].x * TALL_TEXEL_STEP, corner[i].y * TALL_TEXEL_STEP};
    }
}

static int
tall_segment_px(float side) {
    return r3d_texture_segment_px(WINDOW_DIVIDE_PX, TALL_BEND, TALL_TEXEL_STEP * side, TALL_Z_NEAR, TALL_Z_FAR, side);
}

static void
test_short_windows_of_a_tall_mildly_bent_triangle_draw_the_whole_ones_pixels(void) {
    /* The whole's side and a short window's take other segments, or the draws could not tell. */
    TEST_ASSERT_EQUAL(RENDER_TEXTURE_DIVIDE_PX_MAX, tall_segment_px((float)TALL_SIDE));
    TEST_ASSERT_NOT_EQUAL(tall_segment_px((float)TALL_SIDE), tall_segment_px((float)TALL_COLUMNS));
    fixture();
    const size_t pixels = (size_t)TALL_COLUMNS * TALL_ROWS_ALL;
    /* Colour and depth, whole then windows. */
    uint16_t* const both = suite_test_calloc(pixels * 4, sizeof *both);
    r3d_span_vertex_t v[3];
    vec2f_t uv[3];
    tall_triangle(v, uv);
    const render_texture_settings_t settings = settings_of(WINDOW_DIVIDE_PX, TALL_BEND);
    r3d_span_target_t whole = r3d_span_target(both, both + pixels, TALL_COLUMNS, 0, TALL_ROWS_ALL);
    r3d_span_set_texture(&whole, &settings);
    r3d_span_textured_triangle(&whole, &v[0], &v[1], &v[2], uv, texture);
    uint16_t* windows = both + (2 * pixels);
    for (int row0 = 0; row0 < TALL_ROWS_ALL; row0 += TALL_WINDOW) {
        uint16_t* color = windows + ((size_t)row0 * TALL_COLUMNS);
        r3d_span_target_t window = r3d_span_target(color, color + pixels, TALL_COLUMNS, row0, row0 + TALL_WINDOW);
        r3d_span_set_texture(&window, &settings);
        r3d_span_textured_triangle(&window, &v[0], &v[1], &v[2], uv, texture);
    }
    int covered = 0;
    for (size_t i = 0; i < pixels; i++) {
        covered += both[pixels + i] != R3D_DEPTH_EMPTY;
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered, "the triangle covers too little to tell");
    TEST_ASSERT_EQUAL_UINT16_ARRAY_MESSAGE(both, windows, pixels, "a window's colour differs");
    TEST_ASSERT_EQUAL_UINT16_ARRAY_MESSAGE(both + pixels, windows + pixels, pixels, "a window's depth differs");
}

/* A dividing sliver reaching far past the target, its corners in raw
 * subpixels: measured from a window's own origin, its planes round apart
 * from the whole target's and one pixel samples the next texel. */
static const r3d_span_vertex_t FAR_REACHING[3] = {
    {-23, -18, 0.124F, UINT8_MAX, UINT8_MAX, UINT8_MAX},
    {237, 339, 0.423F, UINT8_MAX, UINT8_MAX, UINT8_MAX},
    {574, 717, 0.152F, UINT8_MAX, UINT8_MAX, UINT8_MAX},
};
static const vec2f_t FAR_REACHING_UV[3] = {{7.8125F, -1.125F}, {6.375F, 5.75F}, {2.0F, -7.3125F}};

static void
test_four_row_windows_of_a_dividing_triangle_sample_the_whole_ones_texels(void) {
    fixture();
    clear();
    texture->levels = 1; /* the sliver's steep planes would pick a mip of one index; level 0 tells texels apart */
    const render_texture_settings_t settings = RENDER_SETTINGS_DEFAULT.texture;
    r3d_span_target_t whole = target_at(0);
    r3d_span_set_texture(&whole, &settings);
    r3d_span_textured_triangle(&whole, &FAR_REACHING[0], &FAR_REACHING[1], &FAR_REACHING[2], FAR_REACHING_UV, texture);
    for (int row0 = 0; row0 < SIDE; row0 += TALL_WINDOW) {
        uint16_t* color = buffers + (2 * PIXELS) + ((size_t)row0 * SIDE);
        r3d_span_target_t window = r3d_span_target(color, color + PIXELS, SIDE, row0, row0 + TALL_WINDOW);
        r3d_span_set_texture(&window, &settings);
        r3d_span_textured_triangle(&window, &FAR_REACHING[0], &FAR_REACHING[1], &FAR_REACHING[2], FAR_REACHING_UV,
                                   texture);
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, covered_pixels(0), "the sliver draws nothing");
    TEST_ASSERT_EQUAL_UINT16_ARRAY_MESSAGE(buffers, buffers + (2 * PIXELS), PIXELS, "a window's colour differs");
}

/* The longer side of the w by h floor's unclipped box, in pixel centres. */
static int
floor_side(int w, int h) {
    r3d_span_vertex_t v[3];
    vec2f_t uv[3];
    floor_triangle_sized(v, uv, FLOOR_Z_STEEP, vec2f_zero(), w, h);
    const recti_t whole = r3d_span_extent_limits(&v[0], &v[1], &v[2], 0, 0).centres;
    return mathi_max(whole.w, whole.h);
}

/* A strongly bent floor w by h, drawn with divide_px 0 and with `divide_px`:
 * how many pixels of the two draws differ. */
static int
divide_px_changes(int w, int h, int divide_px) {
    clear();
    draw_floor_sized(0, texture, settings_of(0, TRUTH_BEND), FLOOR_Z_STEEP, vec2f_zero(), w, h);
    draw_floor_sized(1, texture, settings_of(divide_px, TRUTH_BEND), FLOOR_Z_STEEP, vec2f_zero(), w, h);
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered_pixels(0), "the floor covers too little to tell");
    return colours_differing(0, 1);
}

/* A box no longer than divide_px on its longer side steps affine, one pixel
 * longer divides: the gate is the longer side, the width or the height. */
#define GATE_LONG  24
#define GATE_SHORT 14

static void
gate_on_the_longer_side(int w, int h, bool width_is_longer) {
    fixture();
    const int side = floor_side(w, h);
    const int w_over = w + (width_is_longer ? 1 : 0);
    const int h_over = h + (width_is_longer ? 0 : 1);
    TEST_ASSERT_EQUAL_MESSAGE(side + 1, floor_side(w_over, h_over),
                              "one pixel on the longer side grows the box by one");
    TEST_ASSERT_EQUAL_MESSAGE(0, divide_px_changes(w, h, side), "a box exactly divide_px long divided");
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, divide_px_changes(w_over, h_over, side),
                                     "a box one pixel past divide_px stepped affine");
}

static void
test_a_triangle_whose_width_is_divide_px_steps_affine_and_one_pixel_wider_divides(void) {
    gate_on_the_longer_side(GATE_LONG, GATE_SHORT, true);
}

static void
test_a_triangle_whose_height_is_divide_px_steps_affine_and_one_pixel_taller_divides(void) {
    gate_on_the_longer_side(GATE_SHORT, GATE_LONG, false);
}

/* The texture repeats: a dividing triangle a whole number of tiles away,
 * either way, draws the same pixels, as it divides from its own tile. An
 * An affine one steps from u and v as given. */
static void
test_a_triangle_whole_tiles_away_draws_the_same_pixels(void) {
    fixture();
    const float tile = (float)TEX_SIDE;
    const vec2f_t shifts[] = {
        {tile * TILES_FAR, tile * TILES_FAR}, {-tile * TILES_FAR, -tile * TILES_FAR}, {tile * TILES_FAR, -tile}};
    const render_texture_settings_t settings =
        settings_of(RENDER_SETTINGS_DEFAULT.texture.divide_px, RENDER_SETTINGS_DEFAULT.texture.affine_bend);
    for (size_t s = 0; s < sizeof shifts / sizeof shifts[0]; s++) {
        clear();
        draw_floor(0, settings, FLOOR_Z_STEEP, vec2f_zero());
        draw_floor(1, settings, FLOOR_Z_STEEP, shifts[s]);
        TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, covered_pixels(0), "the floor covers too little to tell");
        TEST_ASSERT_EQUAL_MESSAGE(0, colours_differing(0, 1), "a far tile draws other pixels");
    }
}

/* MASK1 never divides: a strongly bent one draws the same with divide_px 0
 * and the default, as the affine walk, showing kept and cut pixels. */
static void
test_a_bent_mask1_triangle_draws_the_same_at_any_divide_px(void) {
    fixture();
    mask_texture_open();
    background(0);
    background(1);
    draw_floor_sized(0, mask_texture, settings_of(0, TRUTH_BEND), FLOOR_Z_STEEP, vec2f_zero(), FLOOR_SPAN, FLOOR_SPAN);
    draw_floor_sized(1, mask_texture, settings_of(DIVIDE_PX_16, TRUTH_BEND), FLOOR_Z_STEEP, vec2f_zero(), FLOOR_SPAN,
                     FLOOR_SPAN);
    TEST_ASSERT_EQUAL_MESSAGE(0, colours_differing(0, 1), "divide_px changed a MASK1 triangle");
    TEST_ASSERT_EQUAL_MESSAGE(0, memcmp(depths_of(0), depths_of(1), PIXELS * sizeof(uint16_t)), "its depths changed");
    int kept = 0;
    for (int i = 0; i < PIXELS; i++) {
        kept += depths_of(0)[i] != BG_DEPTH;
    }
    clear();
    draw_floor(2, settings_of(0, TRUTH_BEND), FLOOR_Z_STEEP, vec2f_zero());
    const int covered = covered_pixels(2);
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, kept, "no pixel kept: the pattern tells nothing");
    TEST_ASSERT_LESS_THAN_MESSAGE(covered, kept, "no hole cut: the pattern tells nothing");
}

/* A textured floor drawn through the raster: its settings reach every
 * slice's fill. The floor runs from 100 to 900 in front of the camera. */
#define RIG_W         48
#define RIG_H         32
#define RIG_FLOOR_Y   (-40)
#define RIG_FLOOR_X   60
#define RIG_Z_NEAR    (-200)
#define RIG_Z_FAR     600
#define RIG_U_UNITS   (12 << R3D_TEXTURE_UV_SHIFT) /* texels across, in 1/16 */
#define RIG_V_UNITS   (16 << R3D_TEXTURE_UV_SHIFT)
#define RIG_CODE_BOTH 0x5U /* both triangles on chart 0: code 1 in each 2-bit place */
static const int16_t rig_floor[4][3] = {{-RIG_FLOOR_X, RIG_FLOOR_Y, RIG_Z_NEAR},
                                        {RIG_FLOOR_X, RIG_FLOOR_Y, RIG_Z_NEAR},
                                        {RIG_FLOOR_X, RIG_FLOOR_Y, RIG_Z_FAR},
                                        {-RIG_FLOOR_X, RIG_FLOOR_Y, RIG_Z_FAR}};
static const int16_t (*const rig_floors[1])[3] = {rig_floor};
/* Its corners' light, a ramp: most pixels lie between two light levels. */
static const uint8_t rig_light[4][3] = {{60, 60, 60}, {100, 100, 100}, {180, 180, 180}, {140, 140, 140}};

/* What the rig's one quad is textured with, held in the rig's own room. */
typedef struct {
    r3d_mesh_texturing_t texturing;
    int16_t uvs[4][2];
    uint8_t cluster_material[1][R3D_TEXTURE_CHARTS];
    int32_t cluster_shift[1];
    uint8_t codes[1];
} rig_texturing_t;

static void
rig_cleanup(void) {
    raster_rig_release();
    cleanup();
}

/* The rig's pixels that differ between its floor drawn with `a` and with
 * `b`, its UVs `scale` times RIG_U_UNITS and RIG_V_UNITS. */
static int
rig_pixels_differing(int scale, render_texture_settings_t a, render_texture_settings_t b) {
    fixture();
    raster_rig_t* r = raster_rig_open(rig_floors, 1, 0, RIG_W, RIG_H, sizeof(rig_texturing_t));
    suite_set_test_cleanup(rig_cleanup);
    rig_texturing_t* t = (rig_texturing_t*)r->own;
    const int16_t u = (int16_t)(RIG_U_UNITS * scale);
    const int16_t v = (int16_t)(RIG_V_UNITS * scale);
    const int16_t uvs[4][2] = {{0, 0}, {u, 0}, {u, v}, {0, v}};
    memcpy(t->uvs, uvs, sizeof uvs);
    t->cluster_material[0][0] = 0;
    t->cluster_material[0][1] = R3D_TEXTURE_NONE;
    t->codes[0] = RIG_CODE_BOTH;
    const r3d_lit_mesh_t* quad = &r->quad[0].mesh;
    t->texturing = (r3d_mesh_texturing_t){t->uvs,
                                          t->cluster_material,
                                          t->cluster_shift,
                                          t->codes,
                                          texture,
                                          1,
                                          (uint32_t)quad->vertex_count,
                                          (uint32_t)quad->cluster_count,
                                          (uint32_t)quad->triangle_count,
                                          (uint32_t)quad->vertex_count};
    r->quad[0].mesh.texturing = &t->texturing;
    r->quad[0].mesh.colors = rig_light;
    const size_t pixels = (size_t)RIG_W * RIG_H;
    gfx_color_t* drawn[2];
    render_settings_t set = RENDER_SETTINGS_DEFAULT;
    r->raster.settings = &set;
    for (int k = 0; k < 2; k++) {
        set.texture = k == 0 ? a : b;
        const render_view_t view = render_view_fixture(&raster_rig_camera, &r->raster, 0);
        (void)raster_draw(&r->raster, &view);
        drawn[k] = malloc(pixels * sizeof *drawn[k]);
        TEST_ASSERT_NOT_NULL(drawn[k]);
        memcpy(drawn[k], raster_color(&r->raster), pixels * sizeof *drawn[k]);
    }
    int differing = 0;
    for (size_t i = 0; i < pixels; i++) {
        differing += drawn[0][i] != drawn[1][i];
    }
    free(drawn[0]);
    free(drawn[1]);
    return differing;
}

static void
test_the_rasters_texture_settings_reach_the_fill(void) {
    const float bend = RENDER_SETTINGS_DEFAULT.texture.affine_bend;
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, rig_pixels_differing(1, settings_of(0, bend), settings_of(DIVIDE_PX_16, bend)),
                                     "the raster's divide_px does not reach the textured fill");
}

/* The floor's UVs this many times longer: it minifies past level 1, so
 * part of it picks RIG_FAR_LEVEL, a far level whatever the default is. */
#define RIG_FAR_SCALE 8
#define RIG_FAR_LEVEL 2

static void
test_the_rasters_far_level_reaches_the_fill(void) {
    render_texture_settings_t far = settings_of(0, RENDER_SETTINGS_DEFAULT.texture.affine_bend);
    far.far_level = RIG_FAR_LEVEL;
    TEST_ASSERT_GREATER_THAN_MESSAGE(
        0, rig_pixels_differing(RIG_FAR_SCALE, settings_of(0, RENDER_SETTINGS_DEFAULT.texture.affine_bend), far),
        "the raster's far_level does not reach the textured fill");
}

static void
test_the_rasters_light_dither_reaches_the_fill(void) {
    render_texture_settings_t plain = settings_of(0, RENDER_SETTINGS_DEFAULT.texture.affine_bend);
    plain.light_dither = false;
    TEST_ASSERT_GREATER_THAN_MESSAGE(
        0, rig_pixels_differing(1, settings_of(0, RENDER_SETTINGS_DEFAULT.texture.affine_bend), plain),
        "the raster's light_dither does not reach the textured fill");
}

/* r3d_span_set_texture() keeps the settings' exact values in its bytes. */
static void
test_set_texture_keeps_divide_px_and_the_bend_in_steps_and_rounds_a_fine_bend_up(void) {
    r3d_span_target_t t = {0};
    r3d_span_set_texture(&t,
                         &(render_texture_settings_t){RENDER_TEXTURE_DIVIDE_PX_MAX, RENDER_TEXTURE_BEND_MAX, 0, true});
    TEST_ASSERT_FALSE(t.texture_plain_light);
    TEST_ASSERT_EQUAL_UINT8(RENDER_TEXTURE_DIVIDE_PX_MAX, t.texture_divide_px);
    TEST_ASSERT_EQUAL_UINT8((int)(RENDER_TEXTURE_BEND_MAX * RENDER_TEXTURE_BEND_STEPS), t.texture_bend_steps);
    r3d_span_set_texture(&t, &(render_texture_settings_t){1, 1.0F / (2.0F * RENDER_TEXTURE_BEND_STEPS), 0, true});
    TEST_ASSERT_EQUAL_UINT8(1, t.texture_bend_steps);
    r3d_span_set_texture(&t, &(render_texture_settings_t){0, 1.0F / (4.0F * RENDER_TEXTURE_BEND_STEPS), 0, true});
    TEST_ASSERT_EQUAL_UINT8(0, t.texture_bend_steps);
    TEST_ASSERT_EQUAL_UINT8(0, t.texture_divide_px);
    r3d_span_set_texture(&t, &(render_texture_settings_t){.far_level = RENDER_TEXTURE_LEVEL_MAX});
    TEST_ASSERT_EQUAL_UINT8(RENDER_TEXTURE_LEVEL_MAX, t.texture_far_level);
    TEST_ASSERT_TRUE(t.texture_plain_light);
}

/* Both triangles on chart 0, a MASK1 texture, the target with a writer: the
 * mesh draws textured, as it does with no writer, and the writer marks the
 * pixels that draw won, which are fewer than the plain triangles cover. */
static void
test_a_mask1_chart_draws_textured_under_a_writer_marking_only_kept_pixels(void) {
    scene_t* s = scene_fixture_mask();
    two_triangles(s, code_at(0, 1) | code_at(1, 1), 1);
    clear();
    draw_scene(s, 0, false);
    background(1);
    draw_scene(s, 1, true);
    background(2);
    r3d_span_target_t target = target_at(2);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    draw_scene_into(s, &target, true);
    const int plain = covered_pixels(0);
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, plain, "the triangles cover too little to tell");
    int drawn = 0;
    for (int i = 0; i < PIXELS; i++) {
        TEST_ASSERT_EQUAL_HEX16_MESSAGE(colours_of(1)[i], colours_of(2)[i],
                                        "the writer's draw is not the textured one");
        TEST_ASSERT_EQUAL_HEX16_MESSAGE(depths_of(1)[i], depths_of(2)[i], "the writer's draw is not the textured one");
        TEST_ASSERT_EQUAL_MESSAGE(depths_of(1)[i] != BG_DEPTH, marks[i], "a pixel's mark against what was drawn");
        drawn += depths_of(1)[i] != BG_DEPTH;
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, drawn, "nothing drawn");
    TEST_ASSERT_LESS_THAN_MESSAGE(plain, drawn, "no hole cut: it drew plain");
    TEST_ASSERT_EQUAL_INT(drawn, marked_pixels());
}

/* A writer changes no pixel of an INDEX4 chart, and marks all it covers. */
static void
test_an_index4_chart_draws_textured_under_a_writer(void) {
    scene_t* s = scene_fixture();
    two_triangles(s, code_at(0, 1) | code_at(1, 1), 1);
    clear();
    draw_scene(s, 0, false);
    draw_scene(s, 1, true);
    r3d_span_target_t target = target_at(2);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    draw_scene_into(s, &target, true);
    int textured_differs = 0;
    for (int i = 0; i < PIXELS; i++) {
        TEST_ASSERT_EQUAL_HEX16_MESSAGE(colours_of(1)[i], colours_of(2)[i], "a writer changed a colour");
        TEST_ASSERT_EQUAL_HEX16_MESSAGE(depths_of(1)[i], depths_of(2)[i], "a writer changed a depth");
        textured_differs += colours_of(1)[i] != colours_of(0)[i];
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, textured_differs, "the draw is not textured: the test tells nothing");
    TEST_ASSERT_EQUAL_INT(covered_pixels(0), marked_pixels());
}

/* Whether target `a` and `b` hold the same colour and depth in columns
 * [from, to). */
static void
expect_columns_equal(int a, int b, int from, int to, const char* why) {
    for (int y = 0; y < SIDE; y++) {
        for (int x = from; x < to; x++) {
            const int i = (y * SIDE) + x;
            TEST_ASSERT_EQUAL_HEX16_MESSAGE(colours_of(a)[i], colours_of(b)[i], why);
            TEST_ASSERT_EQUAL_HEX16_MESSAGE(depths_of(a)[i], depths_of(b)[i], why);
        }
    }
}

/* Pixels of columns [from, to) of target `which` that differ from the background. */
static int
drawn_in_columns(int which, int from, int to) {
    int n = 0;
    for (int y = 0; y < SIDE; y++) {
        for (int x = from; x < to; x++) {
            n += depths_of(which)[(y * SIDE) + x] != BG_DEPTH;
        }
    }
    return n;
}

static int
marked_in_columns(int from, int to) {
    int n = 0;
    for (int y = 0; y < SIDE; y++) {
        for (int x = from; x < to; x++) {
            n += marks[(y * SIDE) + x];
        }
    }
    return n;
}

/* The mixed mesh: the left triangle on an INDEX4 chart, the right on a MASK1
 * one; target 0 drawn plain, target 1 textured, outside a blend. */
static scene_t*
mixed_scene_drawn(void) {
    scene_t* s = scene_fixture_pair();
    place_two_triangles(s, 1);
    const uint8_t chart_materials[R3D_TEXTURE_CHARTS] = {0, 1};
    scene_mesh_with(s, SCENE_TRIANGLES, (uint8_t)(code_at(0, 1) | code_at(1, 2)), chart_materials, 2);
    background(0);
    draw_scene(s, 0, false);
    background(1);
    draw_scene(s, 1, true);
    return s;
}

/* The left triangle on chart 0, an INDEX4 material; the right on chart 1, a
 * MASK1 one. A writer changes neither, and marks only the pixels they drew. */
static void
test_under_a_writer_a_mask1_triangle_is_cut_and_an_index4_one_is_whole(void) {
    scene_t* s = mixed_scene_drawn();
    background(2);
    r3d_span_target_t target = target_at(2);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    draw_scene_into(s, &target, true);
    expect_columns_equal(2, 1, 0, SIDE, "the writer's draw is not the textured one");
    int left_textured = 0;
    for (int i = 0; i < PIXELS; i++) {
        left_textured += (i % SIDE) < LEFT_COLUMNS && colours_of(1)[i] != colours_of(0)[i];
        TEST_ASSERT_EQUAL_MESSAGE(depths_of(2)[i] != BG_DEPTH, marks[i], "a pixel's mark against what was drawn");
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, left_textured, "the INDEX4 chart is not textured without a writer");
    const int right_plain = drawn_in_columns(0, LEFT_COLUMNS, SIDE);
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, marked_in_columns(LEFT_COLUMNS, SIDE), "the MASK1 triangle drew nothing");
    TEST_ASSERT_LESS_THAN_MESSAGE(right_plain, marked_in_columns(LEFT_COLUMNS, SIDE), "the MASK1 triangle is not cut");
    TEST_ASSERT_EQUAL_INT(drawn_in_columns(0, 0, LEFT_COLUMNS), marked_in_columns(0, LEFT_COLUMNS));
}

/* `s` drawn with a writer, textured, marks and draws what it marks and draws
 * plain: target 0 plain, target 1 textured, `message` when they differ. */
static void
expect_writer_pass_draws_plain(scene_t* s, const char* message) {
    background(0);
    r3d_span_target_t plain = target_at(0);
    r3d_span_writer_t plain_writer;
    with_marking_writer(&plain, &plain_writer);
    draw_scene_into(s, &plain, false);
    const int plain_marks = marked_pixels();
    memset(marks, 0, PIXELS * sizeof *marks);
    background(1);
    r3d_span_target_t textured = target_at(1);
    textured.writers = &plain_writer;
    textured.writer_count = 1;
    draw_scene_into(s, &textured, true);
    TEST_ASSERT_GREATER_THAN_MESSAGE(COVERED_MIN, plain_marks, "the plain draw covers too little to tell");
    TEST_ASSERT_EQUAL_INT(plain_marks, marked_pixels());
    expect_columns_equal(1, 0, 0, SIDE, message);
}

/* A cluster that names no material draws plain even where a triangle's code
 * names a chart: the material it would read is a MASK1 decoy that would cut. */
static void
test_under_a_writer_a_cluster_with_no_material_draws_plain(void) {
    scene_t* s = scene_fixture_pair();
    place_two_triangles(s, 1);
    const uint8_t chart_materials[R3D_TEXTURE_CHARTS] = {0, 1};
    scene_mesh_with(s, SCENE_TRIANGLES, (uint8_t)(code_at(0, 2) | code_at(1, 2)), chart_materials, 2);
    const uint32_t at = header_word(s, R3D_TEXTURE_UVS_AT_CLUSTERS_OFF);
    s->luvs[at] = R3D_TEXTURE_NONE;
    s->luvs[at + 1] = R3D_TEXTURE_NONE;
    s->decoy = memory_alloc(((size_t)R3D_TEXTURE_NONE + 1) * sizeof *s->decoy, MEMORY_PSRAM);
    TEST_ASSERT_NOT_NULL(s->decoy);
    memset(s->decoy, 0, ((size_t)R3D_TEXTURE_NONE + 1) * sizeof *s->decoy);
    s->decoy[R3D_TEXTURE_NONE] = s->material[1];
    s->texturing.materials = s->decoy;
    expect_writer_pass_draws_plain(s, "a cluster with no material did not draw plain");
}

/* A mesh with no vertex colours has nothing to light a texture with: its
 * triangles on a MASK1 chart draw as the plain face-coloured ones. */
static void
test_under_a_writer_a_mesh_with_no_vertex_colours_draws_plain(void) {
    scene_t* s = scene_fixture_pair();
    place_two_triangles(s, 1);
    const uint8_t chart_materials[R3D_TEXTURE_CHARTS] = {0, 1};
    scene_mesh_with(s, SCENE_TRIANGLES, (uint8_t)(code_at(0, 2) | code_at(1, 2)), chart_materials, 2);
    s->mesh.colors = NULL;
    s->face_colors[0] = FACE_COLOUR_LEFT;
    s->face_colors[1] = FACE_COLOUR_RIGHT;
    s->mesh.face_colors = s->face_colors;
    expect_writer_pass_draws_plain(s, "a mesh with no vertex colours did not draw plain");
}

/* A band that draws half of each 4x4 tile, and a morph weight halfway to the
 * targets: a blend that changes a plain draw. */
#define HALF_BAND   ((uint8_t)((R3D_LOD_DITHER_LEVELS / 2) << R3D_LOD_DITHER_SHIFT))
#define HALF_WEIGHT ((uint8_t)(R3D_LOD_MORPH_ONE / 2))

/* `s` drawn textured into target `which` as a cluster in a blend: `blend` its
 * dither band with `dither`, else its morph weight. */
static void
draw_blended_into(scene_t* s, int which, uint8_t blend, bool dither) {
    const r3d_lens_t lens = r3d_pixel_lens(SIDE, SIDE);
    const uint16_t visible[1] = {0};
    const r3d_span_target_t target = target_at(which);
    r3d_pipeline_transform(&s->mesh, &lens, visible, 1, s->cs, s->rows, false);
    s->rows[0].blend = blend;
    s->mesh.texturing = &s->texturing;
    r3d_pipeline_draw_blended(&s->mesh, &lens, visible, 1, s->cs, s->rows, &target, s->work, dither);
}

/* A cut is coverage: in a morph a MASK1 chart draws textured and whole, never
 * as a solid quad; an INDEX4 chart draws plain until the blend ends. */
static void
test_in_a_morph_a_mask1_chart_is_cut_and_an_index4_one_is_plain(void) {
    scene_t* s = mixed_scene_drawn();
    background(2);
    draw_blended_into(s, 2, HALF_WEIGHT, false);
    expect_columns_equal(2, 0, 0, LEFT_COLUMNS, "the INDEX4 triangle in a morph is not the plain one");
    expect_columns_equal(2, 1, LEFT_COLUMNS, SIDE, "the MASK1 triangle in a morph is not the textured one");
    TEST_ASSERT_LESS_THAN_MESSAGE(drawn_in_columns(0, LEFT_COLUMNS, SIDE), drawn_in_columns(2, LEFT_COLUMNS, SIDE),
                                  "the MASK1 triangle in a morph is not cut");
}

/* In a dither band the MASK1 chart still draws whole and cut, its band not
 * applied; the INDEX4 one draws plain through the band, some of its pixels. */
static void
test_in_a_dither_band_a_mask1_chart_draws_whole_and_cut(void) {
    scene_t* s = mixed_scene_drawn();
    background(2);
    draw_blended_into(s, 2, HALF_BAND, true);
    expect_columns_equal(2, 1, LEFT_COLUMNS, SIDE, "the MASK1 triangle in a band is not the whole textured one");
    TEST_ASSERT_LESS_THAN_MESSAGE(drawn_in_columns(0, LEFT_COLUMNS, SIDE), drawn_in_columns(2, LEFT_COLUMNS, SIDE),
                                  "the MASK1 triangle in a band is not cut");
    int banded = 0;
    for (int y = 0; y < SIDE; y++) {
        for (int x = 0; x < LEFT_COLUMNS; x++) {
            const int i = (y * SIDE) + x;
            if (depths_of(2)[i] != BG_DEPTH) {
                TEST_ASSERT_EQUAL_HEX16_MESSAGE(colours_of(0)[i], colours_of(2)[i],
                                                "the INDEX4 triangle in a band is not plain");
                banded++;
            }
        }
    }
    TEST_ASSERT_GREATER_THAN_MESSAGE(0, banded, "the INDEX4 triangle's band drew nothing");
    TEST_ASSERT_LESS_THAN_MESSAGE(drawn_in_columns(0, 0, LEFT_COLUMNS), banded,
                                  "the INDEX4 triangle drew past its band");
}

/* The mixed mesh's left triangle is a picture standing in for geometry: its
 * INDEX4 material always draws. Under a writer, in a blend and with the
 * mesh's tiles plain it draws as it does textured. */
static void
test_an_index4_picture_draws_under_a_writer_in_a_blend_and_with_tiles_plain(void) {
    scene_t* s = mixed_scene_drawn();
    s->material[0].always = true;
    background(2);
    r3d_span_target_t target = target_at(2);
    r3d_span_writer_t writer;
    with_marking_writer(&target, &writer);
    draw_scene_into(s, &target, true);
    expect_columns_equal(2, 1, 0, SIDE, "a picture under a writer is not the textured one");
    background(2);
    draw_blended_into(s, 2, HALF_WEIGHT, false);
    expect_columns_equal(2, 1, 0, SIDE, "a picture in a morph is not the textured one");
    background(2);
    draw_blended_into(s, 2, HALF_BAND, true);
    expect_columns_equal(2, 1, 0, SIDE, "a picture in a dither band is not the whole textured one");
    background(2);
    s->mesh.tiles_plain = true;
    draw_scene(s, 2, true);
    expect_columns_equal(2, 1, 0, SIDE, "a picture beside plain tiles is not the textured one");
}

/* With its tiles plain a mesh still draws its MASK1 chart cut; its INDEX4 tile draws as the plain mesh does. */
static void
test_with_tiles_plain_a_tile_is_plain_and_a_mask1_triangle_is_cut(void) {
    scene_t* s = mixed_scene_drawn();
    background(2);
    s->mesh.tiles_plain = true;
    draw_scene(s, 2, true);
    expect_columns_equal(2, 0, 0, LEFT_COLUMNS, "the tile is not the plain one");
    expect_columns_equal(2, 1, LEFT_COLUMNS, SIDE, "the MASK1 triangle is not the textured one");
}

/* An entry's byte marks a picture that always draws; a MASK1 one does without it, and another value is refused. */
static void
test_an_entry_marks_a_texture_that_always_draws(void) {
    fixture();
    asset_view_t view = {.data = ltex, .size = TEX_BYTES};
    TEST_ASSERT_EQUAL(ASSET_OK, r3d_texture_from_asset(&view, texture));
    TEST_ASSERT_FALSE(texture->always);
    ltex[R3D_TEXTURE_AT_ALWAYS] = 1;
    TEST_ASSERT_EQUAL(ASSET_OK, r3d_texture_from_asset(&view, texture));
    TEST_ASSERT_TRUE(texture->always);
    ltex[R3D_TEXTURE_AT_ALWAYS] = 2;
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, r3d_texture_from_asset(&view, texture));
    ltex[R3D_TEXTURE_AT_ALWAYS] = 0;
    const uint32_t mask_bytes = mask_texture_open();
    view = (asset_view_t){.data = mask_ltex, .size = mask_bytes};
    TEST_ASSERT_EQUAL(ASSET_OK, r3d_texture_from_asset(&view, texture));
    TEST_ASSERT_TRUE(texture->always);
}

/* Whether mesh MESH_ID always draws textures follows its materials' formats and marks; a mesh with no
 * LUVS does not, and a material whose header is malformed is reported. */
static void
test_a_mesh_always_draws_textures_when_its_luvs_names_such_a_material(void) {
    fixture();
    const uint32_t mask_bytes = mask_texture_open();
    const uint32_t uvs_bytes = R3D_TEXTURE_UVS_HEADER_SIZE;
    for (int material = 0; material <= 3; material++) {
        void* raw;
        uint8_t* base = test_alloc_aligned(PACK_BYTES, ASSET_PACK_BASE_ALIGN, &raw);
        TEST_ASSERT_NOT_NULL(base);
        test_pack_t built = test_pack_begin(base, PACK_BYTES, 2);
        uint8_t* uvs = test_pack_add(&built, MESH_ID R3D_TEXTURE_UVS_NAME_SUFFIX, R3D_TEXTURE_UVS_ASSET, uvs_bytes);
        bytes_write_u16(uvs + R3D_TEXTURE_UVS_AT_VERSION, R3D_TEXTURE_UVS_VERSION);
        bytes_write_u16(uvs + R3D_TEXTURE_UVS_AT_MATERIAL_COUNT, 1);
        const bool cut = material == 1;
        uint8_t* entry = test_pack_add(&built, MESH_ID R3D_TEXTURE_MATERIAL_SUFFIX "0", R3D_TEXTURE_ASSET,
                                       cut ? mask_bytes : TEX_BYTES);
        memcpy(entry, cut ? mask_ltex : ltex, cut ? mask_bytes : TEX_BYTES);
        if (material == 2) {
            bytes_write_u16(entry + R3D_TEXTURE_AT_VERSION, R3D_TEXTURE_VERSION + 1);
        }
        entry[R3D_TEXTURE_AT_ALWAYS] = material == 3;
        asset_pack_t pack;
        TEST_ASSERT_EQUAL(ASSET_OK, asset_pack_open(&pack, base, test_pack_finish(&built)));
        bool cuts = true;
        TEST_ASSERT_EQUAL(material == 2 ? ASSET_ERR_VERSION : ASSET_OK, r3d_texture_mesh_always(&pack, MESH_ID, &cuts));
        TEST_ASSERT_EQUAL(cut || material == 3, cuts);
        TEST_ASSERT_EQUAL(ASSET_OK, r3d_texture_mesh_always(&pack, "other", &cuts));
        TEST_ASSERT_FALSE(cuts);
        test_free_aligned(raw);
    }
}

/* Tints (r3d_texture_tint.h): one material, a triangle a hue. Each
 * triangle has its own three corners in its colour, on chart 0. */
#define TINT_TRIANGLES_MAX 24
#define TINT_CODES_ALL     0x55U                          /* code 1, chart 0, in each 2-bit place */
#define TINT_DARK_GREY     10                             /* a corner under R3D_TEXTURE_TINT_DARK */
#define TINT_MID_LEVEL     (R3D_TEXTURE_LIGHT_LEVELS / 2) /* under where a saturated hue clips */
#define TINT_MID_GREY      (R3D_TEXTURE_COLOURS / 2)
#define TINT_SIDE          16 /* a triangle's two square sides, ticks */

typedef struct {
    r3d_lit_mesh_t mesh;
    r3d_mesh_texturing_t* texturing;
    r3d_texture_t* material; /* the texturing's one */
    int16_t (*positions)[3];
    const r3d_texture_tints_t* tints;
} tint_case_t;

/* `c` over `count` triangles in `colours`, its tints not yet made. */
static void
tint_case_open(tint_case_t* c, const uint8_t (*colours)[3], int count) {
    static uint8_t palette[R3D_TEXTURE_COLOURS * R3D_TEXTURE_PALETTE_STRIDE];
    for (int i = 0; i < R3D_TEXTURE_COLOURS; i++) {
        memset(&palette[i * R3D_TEXTURE_PALETTE_STRIDE], i * R3D_TEXTURE_COLOURS, R3D_TEXTURE_TINT_RGB);
    }
    uint8_t (*corner)[3] = suite_test_calloc((size_t)count * 3, sizeof *corner);
    uint16_t (*triangle)[3] = suite_test_calloc((size_t)count, sizeof *triangle);
    int16_t (*position)[3] = suite_test_calloc((size_t)count * 3, sizeof *position);
    r3d_lit_cluster_t* cluster = suite_test_calloc(1, sizeof *cluster);
    uint8_t* codes = suite_test_calloc((size_t)count, sizeof *codes);
    uint8_t (*charts)[R3D_TEXTURE_CHARTS] = suite_test_calloc(1, sizeof *charts);
    for (int t = 0; t < count; t++) {
        for (int k = 0; k < 3; k++) {
            memcpy(corner[(t * 3) + k], colours[t], sizeof corner[0]);
            triangle[t][k] = (uint16_t)((t * 3) + k);
        }
        position[(t * 3) + 1][0] = TINT_SIDE;
        position[(t * 3) + 2][1] = TINT_SIDE;
    }
    memset(codes, TINT_CODES_ALL, (size_t)count);
    memset(charts[0], R3D_TEXTURE_NONE, sizeof charts[0]);
    charts[0][0] = 0;
    *cluster = (r3d_lit_cluster_t){.vertex_count = (uint16_t)(count * 3), .triangle_count = (uint16_t)count};
    c->positions = position;
    c->mesh = (r3d_lit_mesh_t){.positions = (const int16_t (*)[3])position,
                               .position_scale = 1,
                               .colors = (const uint8_t (*)[3])corner,
                               .triangles = (const uint16_t (*)[3])triangle,
                               .clusters = cluster,
                               .vertex_count = count * 3,
                               .triangle_count = count,
                               .cluster_count = 1};
    r3d_texture_t* material = suite_test_calloc(1, sizeof *material);
    *material = (r3d_texture_t){.format = R3D_TEXTURE_INDEX4, .size_log2 = 1, .levels = 1, .palette = palette};
    c->texturing = suite_test_calloc(1, sizeof *c->texturing);
    *c->texturing = (r3d_mesh_texturing_t){.cluster_material = (const uint8_t (*)[R3D_TEXTURE_CHARTS])charts,
                                           .triangle_code = codes,
                                           .materials = material,
                                           .material_count = 1};
    c->material = material;
    c->tints = NULL;
}

/* `c` over `count` triangles in `colours`, its tints made. */
static void
tint_case(tint_case_t* c, const uint8_t (*colours)[3], int count) {
    tint_case_open(c, colours, count);
    void* scratch = suite_test_calloc(1, r3d_texture_tints_scratch_bytes(c->texturing, &c->mesh));
    const size_t bytes = r3d_texture_tints_group(c->texturing, &c->mesh, scratch);
    c->tints = bytes == 0 ? NULL : r3d_texture_tints_make(c->texturing, &c->mesh, scratch, suite_test_calloc(1, bytes));
}

/* Triangle `t`'s tint: 0 for its material, else 1 + its tint. */
static unsigned
tint_of(const tint_case_t* c, int t) {
    TEST_ASSERT_NOT_NULL(c->tints);
    return c->tints->row[t];
}

static int
tint_count(const tint_case_t* c) {
    return c->tints == NULL ? 0 : c->tints->first[1] - c->tints->first[0];
}

/* Channel `k` (0 red, 1 green, 2 blue) of the mid grey palette colour at
 * mid light in triangle `t`'s tint, in 5 bits (green halved). */
static unsigned
tint_channel(const tint_case_t* c, int t, int k) {
    TEST_ASSERT_NOT_EQUAL(0, tint_of(c, t));
    const r3d_texture_t* copy = &c->tints->tinted[tint_of(c, t) - 1];
    const uint16_t native = rgb565_swap(copy->colormap[TINT_MID_LEVEL][TINT_MID_GREY]);
    const unsigned channel[3] = {rgb565_r5(native), rgb565_g6(native) >> 1, rgb565_b5(native)};
    return channel[k];
}

/* Red and blue triangles, interleaved, on one material take a tint each,
 * each lit in its own hue. */
static void
test_two_hues_on_a_material_take_a_tint_each(void) {
    uint8_t colours[6][3];
    for (int t = 0; t < 6; t++) {
        const uint8_t red[3] = {200, 40, 40};
        const uint8_t blue[3] = {40, 60, 200};
        memcpy(colours[t], t % 2 == 0 ? red : blue, sizeof colours[t]);
    }
    tint_case_t c;
    tint_case(&c, (const uint8_t (*)[3])colours, 6);
    TEST_ASSERT_EQUAL_INT(2, tint_count(&c));
    TEST_ASSERT_NOT_EQUAL(tint_of(&c, 0), tint_of(&c, 1));
    for (int t = 2; t < 6; t++) {
        TEST_ASSERT_EQUAL_UINT(tint_of(&c, t % 2), tint_of(&c, t));
    }
    TEST_ASSERT_GREATER_THAN(tint_channel(&c, 0, 2), tint_channel(&c, 0, 0));
    TEST_ASSERT_GREATER_THAN(tint_channel(&c, 1, 0), tint_channel(&c, 1, 2));
}

/* `c` over TINT_TRIANGLES_MAX triangles whose colours run evenly from
 * `from` to `to`, its tints made. */
static void
tint_case_run(tint_case_t* c, const uint8_t from[3], const uint8_t to[3]) {
    uint8_t colours[TINT_TRIANGLES_MAX][3];
    for (int t = 0; t < TINT_TRIANGLES_MAX; t++) {
        for (int k = 0; k < 3; k++) {
            colours[t][k] = (uint8_t)(from[k] + (((to[k] - from[k]) * t) / (TINT_TRIANGLES_MAX - 1)));
        }
    }
    tint_case(c, (const uint8_t (*)[3])colours, TINT_TRIANGLES_MAX);
}

/* Many triangles in one hue, green this time, share one green tint. */
static void
test_one_hue_takes_one_tint(void) {
    tint_case_t c;
    tint_case_run(&c, (const uint8_t[3]){40, 180, 50}, (const uint8_t[3]){40, 181, 50});
    TEST_ASSERT_EQUAL_INT(1, tint_count(&c));
    TEST_ASSERT_GREATER_THAN(tint_channel(&c, 0, 0), tint_channel(&c, 0, 1));
    TEST_ASSERT_GREATER_THAN(tint_channel(&c, 0, 2), tint_channel(&c, 0, 1));
}

/* More hues than R3D_TEXTURE_TINTS take no more tints than that. */
static void
test_a_material_takes_at_most_its_tints(void) {
    tint_case_t c;
    tint_case_run(&c, (const uint8_t[3]){60, 120, 250}, (const uint8_t[3]){244, 120, 66});
    TEST_ASSERT_GREATER_THAN(1, tint_count(&c));
    TEST_ASSERT_LESS_OR_EQUAL(R3D_TEXTURE_TINTS, tint_count(&c));
}

/* A triangle darker than R3D_TEXTURE_TINT_DARK keeps its material; with
 * only dark ones the textures take no tints. */
static void
test_a_dark_triangle_keeps_its_material(void) {
    const uint8_t colours[3][3] = {
        {TINT_DARK_GREY, TINT_DARK_GREY, TINT_DARK_GREY}, {200, 40, 40}, {TINT_DARK_GREY, 0, 0}};
    tint_case_t c;
    tint_case(&c, colours, 3);
    TEST_ASSERT_EQUAL_UINT(0, tint_of(&c, 0));
    TEST_ASSERT_NOT_EQUAL(0, tint_of(&c, 1));
    TEST_ASSERT_EQUAL_UINT(0, tint_of(&c, 2));
    tint_case_t dark;
    tint_case(&dark, colours, 1);
    TEST_ASSERT_NULL(dark.tints);
}

/* `c`'s tints made with its groups merged up to `limit`; the groups left. */
static int
tint_merged(tint_case_t* c, float limit) {
    void* scratch = suite_test_calloc(1, r3d_texture_tints_scratch_bytes(c->texturing, &c->mesh));
    TEST_ASSERT_NOT_EQUAL(0, r3d_texture_tints_group(c->texturing, &c->mesh, scratch));
    r3d_texture_tints_price(c->texturing, &c->mesh, scratch);
    const int priced = r3d_texture_tints_left(c->texturing, scratch, limit);
    const int left = r3d_texture_tints_merge(c->texturing, scratch, limit);
    TEST_ASSERT_EQUAL_INT(priced, left);
    c->tints = r3d_texture_tints_make(c->texturing, &c->mesh, scratch,
                                      suite_test_calloc(1, r3d_texture_tints_bytes(c->texturing, &c->mesh, 1 + left)));
    return left;
}

/* The least limit that leaves `count` groups or fewer. */
static float
tint_limit(const tint_case_t* c, int count) {
    void* scratch = suite_test_calloc(1, r3d_texture_tints_scratch_bytes(c->texturing, &c->mesh));
    (void)r3d_texture_tints_group(c->texturing, &c->mesh, scratch);
    r3d_texture_tints_price(c->texturing, &c->mesh, scratch);
    float limit = 1.0F;
    while (r3d_texture_tints_left(c->texturing, scratch, limit) > count) {
        limit *= 1.1F;
    }
    return limit;
}

/* Below every cost each group keeps its tint, as without merging. */
static void
test_a_merge_under_every_cost_changes_no_tint(void) {
    const uint8_t colours[4][3] = {{200, 40, 40}, {40, 60, 200}, {190, 60, 40}, {40, 180, 50}};
    tint_case_t whole;
    tint_case(&whole, colours, 4);
    tint_case_t c;
    tint_case_open(&c, colours, 4);
    TEST_ASSERT_EQUAL_INT(tint_count(&whole), tint_merged(&c, -1.0F));
    for (int t = 0; t < 4; t++) {
        TEST_ASSERT_EQUAL_UINT(tint_of(&whole, t), tint_of(&c, t));
        for (int k = 0; k < 3; k++) {
            TEST_ASSERT_EQUAL_UINT(tint_channel(&whole, t, k), tint_channel(&c, t, k));
        }
    }
}

/* Two reds and a blue: the reds share a tint first, the blue keeps its own. */
static void
test_the_nearest_hues_merge_first(void) {
    const uint8_t colours[3][3] = {{200, 40, 40}, {40, 60, 200}, {190, 60, 40}};
    tint_case_t c;
    tint_case_open(&c, colours, 3);
    TEST_ASSERT_EQUAL_INT(2, tint_merged(&c, tint_limit(&c, 2)));
    TEST_ASSERT_EQUAL_UINT(tint_of(&c, 0), tint_of(&c, 2));
    TEST_ASSERT_NOT_EQUAL(tint_of(&c, 0), tint_of(&c, 1));
    TEST_ASSERT_GREATER_THAN(tint_channel(&c, 1, 0), tint_channel(&c, 1, 2));
}

/* Of two hues as far from the material's own, the small triangle's gives way,
 * whichever of the two it is, and draws the material. */
static void
test_the_larger_area_keeps_its_hue(void) {
    const uint8_t colours[2][3] = {{200, 40, 40}, {40, 60, 200}};
    for (int large = 0; large < 2; large++) {
        tint_case_t c;
        tint_case_open(&c, colours, 2);
        memset(c.material->tint, 128, sizeof c.material->tint);
        c.positions[(large * 3) + 1][0] = TINT_SIDE * 100;
        c.positions[(large * 3) + 2][1] = TINT_SIDE * 100;
        TEST_ASSERT_EQUAL_INT(1, tint_merged(&c, tint_limit(&c, 1)));
        TEST_ASSERT_NOT_EQUAL(0, tint_of(&c, large));
        TEST_ASSERT_EQUAL_UINT(0, tint_of(&c, 1 - large));
    }
}

/* Past every cost no tint is left: every triangle draws its material. */
static void
test_a_merge_over_every_cost_leaves_the_material(void) {
    const uint8_t colours[2][3] = {{200, 40, 40}, {40, 60, 200}};
    tint_case_t c;
    tint_case_open(&c, colours, 2);
    TEST_ASSERT_EQUAL_INT(0, tint_merged(&c, tint_limit(&c, 0)));
    TEST_ASSERT_EQUAL_UINT(0, tint_of(&c, 0));
    TEST_ASSERT_EQUAL_UINT(0, tint_of(&c, 1));
    TEST_ASSERT_EQUAL_size_t(0, r3d_texture_tints_bytes(c.texturing, &c.mesh, 0));
}

/* A mesh with no vertex colours takes no tints. */
static void
test_a_mesh_without_vertex_colours_takes_no_tints(void) {
    const uint8_t colours[1][3] = {{200, 40, 40}};
    tint_case_t c;
    tint_case_open(&c, colours, 1);
    c.mesh.colors = NULL;
    TEST_ASSERT_EQUAL_size_t(0, r3d_texture_tints_scratch_bytes(c.texturing, &c.mesh));
}

/* A mesh with no INDEX4 material, or none with a palette, takes no scratch. */
static void
test_a_mesh_without_an_index4_palette_takes_no_scratch(void) {
    const uint8_t colours[1][3] = {{200, 40, 40}};
    tint_case_t c;
    tint_case_open(&c, colours, 1);
    TEST_ASSERT_NOT_EQUAL(0, r3d_texture_tints_scratch_bytes(c.texturing, &c.mesh));
    c.material->format = R3D_TEXTURE_MASK1;
    TEST_ASSERT_EQUAL_size_t(0, r3d_texture_tints_scratch_bytes(c.texturing, &c.mesh));
    c.material->format = R3D_TEXTURE_INDEX4;
    c.material->palette = NULL;
    TEST_ASSERT_EQUAL_size_t(0, r3d_texture_tints_scratch_bytes(c.texturing, &c.mesh));
}

/* Opens the fixture's entry again with `scale` in its header. */
static asset_status_t
open_scaled(int scale, r3d_texture_t* out) {
    ltex[R3D_TEXTURE_AT_SCALE] = (uint8_t)scale;
    const asset_view_t view = {ltex, TEX_BYTES};
    return r3d_texture_from_asset(&view, out);
}

/* Each palette channel shifted down by the scale lights as the unscaled one. */
static void
test_a_scaled_palette_lights_as_the_unscaled_one(void) {
    fixture();
    r3d_texture_t* scaled = suite_test_calloc(1, sizeof *scaled);
    uint8_t* palette = suite_test_calloc(TEXELS_OFF - PALETTE_OFF, 1);
    memcpy(palette, ltex + PALETTE_OFF, TEXELS_OFF - PALETTE_OFF);
    for (int scale = 0; scale <= 4; scale++) {
        for (size_t i = 0; i < TEXELS_OFF - PALETTE_OFF; i++) {
            ltex[PALETTE_OFF + i] = (uint8_t)(palette[i] >> scale);
        }
        TEST_ASSERT_EQUAL(ASSET_OK, open_scaled(scale, scaled));
        TEST_ASSERT_EQUAL_MEMORY(texture->colormap, scaled->colormap, sizeof scaled->colormap);
    }
}

/* A scale carries a colour past twice the mean, and white clamps. */
static void
test_a_scale_carries_a_colour_past_twice_the_mean(void) {
    fixture();
    const int level = R3D_TEXTURE_LIGHT_LEVELS / 8;
    memset(ltex + PALETTE_OFF + R3D_TEXTURE_PALETTE_STRIDE, UINT8_MAX, R3D_TEXTURE_TINT_RGB);
    r3d_texture_t* scaled = suite_test_calloc(1, sizeof *scaled);
    for (int scale = 0; scale <= R3D_TEXTURE_SCALE_MAX; scale++) {
        TEST_ASSERT_EQUAL(ASSET_OK, open_scaled(scale, scaled));
        const int lit = ((UINT8_MAX << scale) * level * UINT8_MAX) / (R3D_TEXTURE_ONE * (R3D_TEXTURE_LIGHT_LEVELS - 1));
        const uint16_t native = rgb565_swap(scaled->colormap[level][1]);
        TEST_ASSERT_INT_WITHIN(1, mathi_min(lit, UINT8_MAX) >> 2, (int)rgb565_g6(native));
    }
}

/* Lighting a scaled texture again, or a copy of it, keeps its scale. */
static void
test_a_scaled_texture_keeps_its_scale_when_lit_again(void) {
    fixture();
    r3d_texture_t* scaled = suite_test_calloc(1, sizeof *scaled);
    TEST_ASSERT_EQUAL(ASSET_OK, open_scaled(1, scaled));
    r3d_texture_t* copy = suite_test_calloc(1, sizeof *copy);
    *copy = *scaled;
    r3d_texture_light(copy, ltex + R3D_TEXTURE_AT_TINT);
    TEST_ASSERT_TRUE(memcmp(texture->colormap, copy->colormap, sizeof copy->colormap) != 0);
    TEST_ASSERT_EQUAL_MEMORY(scaled->colormap, copy->colormap, sizeof copy->colormap);
}

/* A scale past the last, or a byte set after it, is refused. */
static void
test_a_scale_past_the_last_and_the_reserved_bytes_are_refused(void) {
    fixture();
    TEST_ASSERT_EQUAL(ASSET_OK, open_scaled(R3D_TEXTURE_SCALE_MAX, texture));
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, open_scaled(R3D_TEXTURE_SCALE_MAX + 1, texture));
    TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, open_scaled(UINT8_MAX, texture));
    for (int i = 0; i < (int)R3D_TEXTURE_RESERVED_BYTES; i++) {
        ltex[R3D_TEXTURE_AT_RESERVED + i] = 1;
        TEST_ASSERT_EQUAL(ASSET_ERR_FORMAT, open_scaled(0, texture));
        ltex[R3D_TEXTURE_AT_RESERVED + i] = 0;
    }
    TEST_ASSERT_EQUAL(ASSET_OK, open_scaled(0, texture));
}

void
run_r3d_texture_suite(void) {
#if R3D_PATHS
    RUN_TEST(test_a_hidden_texture_skips_the_row_walk);
#endif
    RUN_TEST(test_textured_covers_what_plain_covers);
    RUN_TEST(test_shared_edge_neither_cracks_nor_overlaps);
    RUN_TEST(test_affine_samples_the_texel_under_each_centre);
    RUN_TEST(test_minified_triangle_takes_the_matching_level);
    RUN_TEST(test_a_far_level_draws_flat_in_its_corners_mean);
    RUN_TEST(test_a_far_level_sliver_is_capped);
    RUN_TEST(test_a_steep_screen_sliver_respects_the_mask_and_depth_limit);
    RUN_TEST(test_steep_texture_walkers_and_writers_respect_the_depth_limit);
    RUN_TEST(test_gentle_triangle_draws_the_expected_depth_plane);
    RUN_TEST(test_sliver_writes_constant_depth);
    RUN_TEST(test_a_level_before_far_level_reads_its_texels);
    RUN_TEST(test_a_far_level_of_a_texture_that_always_draws_reads_its_texels);
    RUN_TEST(test_a_mask1_triangle_at_the_far_level_keeps_its_holes);
    RUN_TEST(test_writers_mark_exactly_the_pixels_a_far_fill_drew);
    RUN_TEST(test_moved_texels_draw_without_the_entry);
    RUN_TEST(test_texel_at_the_mean_draws_the_vertex_colour);
    RUN_TEST(test_entry_rejects_bad_headers);
    RUN_TEST(test_a_scaled_palette_lights_as_the_unscaled_one);
    RUN_TEST(test_a_scale_carries_a_colour_past_twice_the_mean);
    RUN_TEST(test_a_scaled_texture_keeps_its_scale_when_lit_again);
    RUN_TEST(test_a_scale_past_the_last_and_the_reserved_bytes_are_refused);
    RUN_TEST(test_mask1_entry_opens_with_its_format_levels_and_texels);
    RUN_TEST(test_mask1_level_0_side_below_4_is_refused);
    RUN_TEST(test_mask1_last_level_below_4_is_refused);
    RUN_TEST(test_mask1_texels_running_one_byte_past_the_entry_are_refused);
    RUN_TEST(test_mask1_palette_of_two_entries_fitting_exactly_opens);
    RUN_TEST(test_mask1_holes_keep_the_pixel_and_kept_texels_draw_colour_1);
    RUN_TEST(test_writers_follow_an_index4_textured_triangle_over_what_it_filled);
    RUN_TEST(test_writers_follow_a_mask1_triangle_over_its_kept_pixels_only);
    RUN_TEST(test_writers_skip_mask1_holes_where_the_depth_ties);
    RUN_TEST(test_writers_follow_a_sloped_clipped_index4_triangle);
    RUN_TEST(test_writers_follow_a_sloped_clipped_mask1_triangle);
    RUN_TEST(test_mask1_pixel_shows_the_pattern_at_x_y_not_y_x);
    RUN_TEST(test_mask1_each_level_draws_its_own_texels);
    RUN_TEST(test_mask1_kept_colour_is_palette_colour_1_lit_by_the_tint);
    RUN_TEST(test_mask1_moved_texels_copy_every_level_exactly);
    RUN_TEST(test_luvs_entry_opens_and_exposes_its_codes_and_uvs);
    RUN_TEST(test_luvs_entry_is_refused_when_its_counts_do_not_match_the_mesh);
    RUN_TEST(test_luvs_entry_must_end_exactly_after_its_triangle_codes);
    RUN_TEST(test_luvs_cluster_material_past_the_count_is_refused);
    RUN_TEST(test_luvs_code_naming_chart_1_of_a_one_chart_cluster_is_refused);
    RUN_TEST(test_luvs_chart_1_after_a_chart_with_no_material_is_refused);
    RUN_TEST(test_luvs_chart_1_uvs_past_the_entrys_are_refused);
    RUN_TEST(test_luvs_negative_shift_of_a_two_chart_cluster_is_refused);
    RUN_TEST(test_luvs_chart_1_uvs_fitting_the_entry_exactly_at_each_end_open);
    RUN_TEST(test_luvs_one_chart_cluster_opens_with_a_shift_out_of_range);
    RUN_TEST(test_luvs_code_3_in_a_two_chart_cluster_is_refused);
    RUN_TEST(test_luvs_bad_code_in_the_second_cluster_is_refused);
    RUN_TEST(test_luvs_bad_code_on_the_last_partly_packed_triangle_is_refused);
    RUN_TEST(test_luvs_codes_up_to_the_clusters_last_chart_open);
    RUN_TEST(test_luvs_chart_0_naming_the_material_count_is_refused);
    RUN_TEST(test_luvs_second_clusters_chart_0_naming_the_material_count_is_refused);
    RUN_TEST(test_luvs_second_clusters_chart_1_naming_the_material_count_is_refused);
    RUN_TEST(test_luvs_material_one_below_the_count_opens_on_every_chart);
    RUN_TEST(test_luvs_with_fewer_uvs_than_vertices_is_refused);
    RUN_TEST(test_luvs_misaligned_uvs_offset_is_refused);
    RUN_TEST(test_luvs_misaligned_shifts_offset_is_refused);
    RUN_TEST(test_luvs_uvs_offset_inside_the_header_is_refused);
    RUN_TEST(test_luvs_shifts_offset_inside_the_header_is_refused);
    RUN_TEST(test_luvs_clusters_offset_inside_the_header_is_refused);
    RUN_TEST(test_luvs_triangles_offset_inside_the_header_is_refused);
    RUN_TEST(test_luvs_uvs_running_past_the_entry_are_refused);
    RUN_TEST(test_luvs_shifts_running_past_the_entry_are_refused);
    RUN_TEST(test_luvs_cluster_materials_running_past_the_entry_are_refused);
    RUN_TEST(test_luvs_triangle_codes_running_past_the_entry_are_refused);
    RUN_TEST(test_luvs_names_a_material_the_pack_lacks);
#if R3D_PATHS
    RUN_TEST(test_a_cluster_without_charts_uses_the_plain_loop);
    RUN_TEST(test_with_tiles_plain_only_a_cluster_with_a_picture_leaves_the_plain_loop);
#endif
    RUN_TEST(test_a_draw_goes_from_plain_clusters_back_to_a_textured_one);
    RUN_TEST(test_only_triangles_on_a_chart_draw_textured);
    RUN_TEST(test_a_triangle_on_chart_1_draws_with_chart_1s_uvs);
    RUN_TEST(test_near_clipped_textured_triangle_keeps_its_coverage_and_its_pattern);
    RUN_TEST(test_a_steep_floor_dividing_samples_near_the_per_pixel_truth_and_affine_does_not);
    RUN_TEST(test_a_floor_divides_only_past_the_bend_the_setting_allows);
    RUN_TEST(test_a_floor_reading_a_coarse_level_divides_when_it_bends);
    RUN_TEST(test_divide_px_0_draws_the_same_at_any_depth);
    RUN_TEST(test_constant_light_dithers_between_two_levels_and_plain_light_takes_the_nearest);
    RUN_TEST(test_plain_light_reaches_the_dividing_and_the_mask1_fill);
    RUN_TEST(test_the_segment_grows_past_divide_px_for_a_mild_bend_and_no_further_than_the_max);
    RUN_TEST(test_the_segment_stays_put_when_it_cannot_double_and_divide_px_0_is_affine);
    RUN_TEST(test_a_spans_last_pixel_matches_the_truth_at_every_length_around_a_segment);
    RUN_TEST(test_row_windows_draw_the_pixels_the_whole_target_does);
    RUN_TEST(test_row_window_planes_match_the_whole_canvas_through_clipping);
    RUN_TEST(test_short_windows_of_a_tall_mildly_bent_triangle_draw_the_whole_ones_pixels);
    RUN_TEST(test_four_row_windows_of_a_dividing_triangle_sample_the_whole_ones_texels);
    RUN_TEST(test_a_triangle_whose_width_is_divide_px_steps_affine_and_one_pixel_wider_divides);
    RUN_TEST(test_a_triangle_whose_height_is_divide_px_steps_affine_and_one_pixel_taller_divides);
    RUN_TEST(test_a_triangle_whole_tiles_away_draws_the_same_pixels);
    RUN_TEST(test_a_bent_mask1_triangle_draws_the_same_at_any_divide_px);
    RUN_TEST(test_the_rasters_texture_settings_reach_the_fill);
    RUN_TEST(test_the_rasters_far_level_reaches_the_fill);
    RUN_TEST(test_the_rasters_light_dither_reaches_the_fill);
    RUN_TEST(test_set_texture_keeps_divide_px_and_the_bend_in_steps_and_rounds_a_fine_bend_up);
    RUN_TEST(test_a_mask1_chart_draws_textured_under_a_writer_marking_only_kept_pixels);
    RUN_TEST(test_an_index4_chart_draws_textured_under_a_writer);
    RUN_TEST(test_under_a_writer_a_mask1_triangle_is_cut_and_an_index4_one_is_whole);
    RUN_TEST(test_under_a_writer_a_cluster_with_no_material_draws_plain);
    RUN_TEST(test_under_a_writer_a_mesh_with_no_vertex_colours_draws_plain);
    RUN_TEST(test_in_a_morph_a_mask1_chart_is_cut_and_an_index4_one_is_plain);
    RUN_TEST(test_in_a_dither_band_a_mask1_chart_draws_whole_and_cut);
    RUN_TEST(test_an_index4_picture_draws_under_a_writer_in_a_blend_and_with_tiles_plain);
    RUN_TEST(test_with_tiles_plain_a_tile_is_plain_and_a_mask1_triangle_is_cut);
    RUN_TEST(test_an_entry_marks_a_texture_that_always_draws);
    RUN_TEST(test_a_mesh_always_draws_textures_when_its_luvs_names_such_a_material);
    RUN_TEST(test_two_hues_on_a_material_take_a_tint_each);
    RUN_TEST(test_one_hue_takes_one_tint);
    RUN_TEST(test_a_material_takes_at_most_its_tints);
    RUN_TEST(test_a_dark_triangle_keeps_its_material);
    RUN_TEST(test_a_merge_under_every_cost_changes_no_tint);
    RUN_TEST(test_the_nearest_hues_merge_first);
    RUN_TEST(test_the_larger_area_keeps_its_hue);
    RUN_TEST(test_a_merge_over_every_cost_leaves_the_material);
    RUN_TEST(test_a_mesh_without_vertex_colours_takes_no_tints);
    RUN_TEST(test_a_mesh_without_an_index4_palette_takes_no_scratch);
}

SUITE_REGISTER(run_r3d_texture_suite);
