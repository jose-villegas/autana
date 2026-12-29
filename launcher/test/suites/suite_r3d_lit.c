/*
 * Portable suite: r3d_span.h's triangle fill, r3d_pipeline.h's camera,
 * culling and near clip, raster.h's two-core draw. Every mesh here is built inside the test, never a baked one.
 */

#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "r3d_quad_mesh.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "unity.h"

#include "core/memory.h"
#include "display/viewport.h"
#include "gfx/gfx.h"
#include "gfx/target/gfx_color.h"
#include "image/pixel/rgb565.h"
#include "math/linear/transformf.h"
#include "r3d_pixel_lens.h"
#include "render/path/r3d_path.h"
#include "render/r3d_lit_mesh.h"
#include "render/r3d_span_internal.h"
#include "render/raster_internal.h"
#include "render/view/raster_cull_view.h"
#include "render/view/raster_show.h"

#define W 64
#define H 48

static gfx_color_t* color;
static uint16_t* depth;
static r3d_pipeline_work_t* work;

/* The panel takes pixels big-endian: the byte swap back to the native 16 bits. */
static uint16_t
native_of(gfx_color_t stored) {
    return (uint16_t)((stored >> 8) | (stored << 8)); /* magic: swaps the two bytes of a 16-bit pixel */
}

/* The screen-door tests' own buffers, allocated per test and freed by release_fixture(). */
typedef struct {
    gfx_color_t color[W * H];
    uint16_t depth[W * H];
} door_canvas_t;

static door_canvas_t* canvases;
static uint8_t* writer_hits_base;
static uint8_t* writer_hits;

static void release_fixture(void);

static r3d_pipeline_work_t*
pipeline_work(void) {
    if (work == NULL) {
        work = calloc(1, r3d_pipeline_work_bytes());
    }
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_NOT_NULL(work);
    return work;
}

static r3d_span_target_t
fixture(void) {
    if (color == NULL) {
        color = malloc(sizeof(*color) * W * H);
    }
    if (depth == NULL) {
        depth = malloc(sizeof(*depth) * W * H);
    }
    TEST_ASSERT_NOT_NULL(color);
    TEST_ASSERT_NOT_NULL(depth);
    suite_set_test_cleanup(release_fixture);
    memset(color, 0, sizeof(*color) * W * H);
    memset(depth, 0, sizeof(*depth) * W * H);
    return r3d_span_target(color, depth, W, 0, H);
}

/* Rows [row0, row1) of the fixture's colour and depth, as a window. */
static r3d_span_target_t
fixture_rows(int row0, int row1) {
    return r3d_span_target(color + (row0 * W), depth + (row0 * W), W, row0, row1);
}

static void
draw_fixture_split(int split, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c) {
    (void)fixture();
    const r3d_span_target_t top = fixture_rows(0, split);
    const r3d_span_target_t bottom = fixture_rows(split, H);
    r3d_span_triangle(&top, a, b, c);
    r3d_span_triangle(&bottom, a, b, c);
}

static r3d_span_target_t
draw_fixture_triangle(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c) {
    const r3d_span_target_t target = fixture();
    r3d_span_triangle(&target, a, b, c);
    return target;
}

static r3d_span_vertex_t
sv(float x, float y, float z, float r, float g, float b) {
    return (r3d_span_vertex_t){r3d_span_snap(x), r3d_span_snap(y), z, r, g, b};
}

static void
grey_triangle(const float points[3][3], r3d_span_vertex_t vertices[3]) {
    for (int i = 0; i < 3; i++) {
        vertices[i] = sv(points[i][0], points[i][1], points[i][2], 9, 9, 9);
    }
}

static int
covered(void) {
    int n = 0;
    for (int i = 0; i < W * H; i++) {
        n += depth[i] != 0;
    }
    return n;
}

/* Span fill */

static void
test_two_triangles_sharing_an_edge_cover_a_square_exactly_once(void) {
    const r3d_span_vertex_t a = sv(10.3f, 7.6f, 0.5f, 255, 0, 0), b = sv(40.7f, 9.2f, 0.5f, 255, 0, 0);
    const r3d_span_vertex_t c = sv(37.1f, 41.4f, 0.5f, 255, 0, 0), d = sv(8.9f, 38.8f, 0.5f, 255, 0, 0);
    uint8_t* hits = malloc(W * H);
    TEST_ASSERT_NOT_NULL(hits);
    memset(hits, 0, W * H);

    (void)draw_fixture_triangle(&a, &b, &c);
    for (int i = 0; i < W * H; i++) {
        hits[i] += depth[i] != 0;
    }
    (void)draw_fixture_triangle(&a, &c, &d);
    for (int i = 0; i < W * H; i++) {
        hits[i] += depth[i] != 0;
        TEST_ASSERT_TRUE_MESSAGE(hits[i] <= 1, "a pixel on the shared edge was filled by both triangles");
    }

    /* Nothing inside the quad was missed either: its interior is convex, so
     * a pixel centre strictly between the edges must have been hit once. */
    int filled = 0;
    for (int i = 0; i < W * H; i++) {
        filled += hits[i];
    }
    const float subpixel_area = 0.5f * fabsf((float)((b.x - a.x) * (c.y - a.y) - (c.x - a.x) * (b.y - a.y)))
                                + 0.5f * fabsf((float)((c.x - a.x) * (d.y - a.y) - (d.x - a.x) * (c.y - a.y)));
    const float area = subpixel_area / (float)(R3D_SUBPIXEL * R3D_SUBPIXEL);
    TEST_ASSERT_INT_WITHIN((int)(area * 0.03f), (int)area, filled);
    free(hits);
}

/* A fan of triangles small enough for the flat path, meeting a large one
 * along a shared edge: every pixel inside is filled once, none twice. */
static void
test_tiny_and_large_triangles_tile_without_gaps_or_overlap(void) {
    uint8_t* hits = malloc(W * H);
    TEST_ASSERT_NOT_NULL(hits);
    memset(hits, 0, W * H);
    const float x0 = 5.3f, y0 = 4.7f, cell = 1.37f;
    int drawn = 0;
    for (int j = 0; j < 12; j++) {
        for (int i = 0; i < 20; i++) {
            const float x = x0 + (float)i * cell, y = y0 + (float)j * cell;
            const r3d_span_vertex_t p00 = sv(x, y, 0.5f, 90, 90, 90), p10 = sv(x + cell, y, 0.5f, 90, 90, 90);
            const r3d_span_vertex_t p01 = sv(x, y + cell, 0.5f, 90, 90, 90);
            const r3d_span_vertex_t p11 = sv(x + cell, y + cell, 0.5f, 90, 90, 90);
            r3d_span_target_t t = draw_fixture_triangle(&p00, &p10, &p11);
            r3d_span_triangle(&t, &p00, &p11, &p01);
            for (int k = 0; k < W * H; k++) {
                hits[k] += depth[k] != 0;
            }
            drawn++;
        }
    }
    /* The large triangle shares the fan's bottom edge. */
    const float bottom = y0 + 12.0f * cell, right = x0 + 20.0f * cell;
    const r3d_span_vertex_t la = sv(x0, bottom, 0.5f, 90, 90, 90), lb = sv(right, bottom, 0.5f, 90, 90, 90);
    const r3d_span_vertex_t lc = sv(x0, 46.0f, 0.5f, 90, 90, 90);
    (void)draw_fixture_triangle(&la, &lb, &lc);
    for (int k = 0; k < W * H; k++) {
        hits[k] += depth[k] != 0;
        TEST_ASSERT_TRUE_MESSAGE(hits[k] <= 1, "a pixel was filled by two triangles");
    }
    for (int y = (int)ceilf(y0 + 0.5f); y + 0.5f < bottom - 0.5f; y++) {
        for (int x = (int)ceilf(x0 + 0.5f); x + 0.5f < right - 0.5f; x++) {
            TEST_ASSERT_EQUAL_UINT8_MESSAGE(1, hits[y * W + x], "a pixel inside the fan was missed");
        }
    }
    TEST_ASSERT_EQUAL_INT(240, drawn);
    free(hits);
}

static void
test_the_nearer_triangle_wins_in_either_order(void) {
    const r3d_span_vertex_t fa = sv(0, 0, 0.2f, 255, 0, 0), fb = sv(60, 0, 0.2f, 255, 0, 0),
                            fc = sv(0, 45, 0.2f, 255, 0, 0);
    const r3d_span_vertex_t na = sv(0, 0, 0.8f, 0, 0, 255), nb = sv(60, 0, 0.8f, 0, 0, 255),
                            nc = sv(0, 45, 0.8f, 0, 0, 255);

    r3d_span_target_t t = draw_fixture_triangle(&fa, &fb, &fc);
    r3d_span_triangle(&t, &na, &nb, &nc);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), color[5 * W + 5]);

    t = draw_fixture_triangle(&na, &nb, &nc);
    r3d_span_triangle(&t, &fa, &fb, &fc);
    TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x0000FF), color[5 * W + 5]);
}

static void
test_a_flat_triangle_keeps_its_face_colour_and_interpolates_depth(void) {
    const r3d_span_vertex_t a = sv(4, 4, 0.2f, 0, 0, 0), b = sv(52, 4, 0.8f, 0, 0, 0), c = sv(4, 40, 0.5f, 0, 0, 0);
    const uint16_t face = RGB565BE(0x12AB34);
    r3d_span_target_t t = fixture();
    r3d_span_triangle_solid(&t, &a, &b, &c, face);
    const int near = 8 * W + 8;
    const int far = 8 * W + 40;
    TEST_ASSERT_EQUAL_HEX16(face, color[near]);
    TEST_ASSERT_EQUAL_HEX16(face, color[far]);
    TEST_ASSERT_GREATER_THAN_UINT16(depth[near], depth[far]);
}

static void
uniform_triangle_matches_solid(float left, float r, float g, float b) {
    const r3d_span_vertex_t a = sv(left, 4, 0.2F, r, g, b), b0 = sv(52, 4, 0.8F, r, g, b),
                            c = sv(left, 40, 0.5F, r, g, b);
    const r3d_span_target_t actual = fixture();
    TEST_ASSERT_GREATER_THAN_INT(actual.small_fill->ceiling, 52 - left);
    TEST_ASSERT_GREATER_THAN_INT(R3D_SPAN_SMALL_MAX_SIDE, 40 - 4);
    gfx_color_t* want_color = calloc(W * H, sizeof(*want_color));
    uint16_t* want_depth = calloc(W * H, sizeof(*want_depth));
    TEST_ASSERT_NOT_NULL(want_color);
    TEST_ASSERT_NOT_NULL(want_depth);
    const r3d_span_target_t want = r3d_span_target(want_color, want_depth, W, 0, H);
    const uint16_t face = r3d_span_pack_rgb(r, g, b);
    r3d_span_triangle(&actual, &a, &b0, &c);
    r3d_span_triangle_solid(&want, &a, &b0, &c, face);
    const bool same_color = memcmp(color, want_color, sizeof(*color) * W * H) == 0;
    const bool same_depth = memcmp(depth, want_depth, sizeof(*depth) * W * H) == 0;
    free(want_color);
    free(want_depth);
    TEST_ASSERT_GREATER_THAN_INT(0, covered());
    TEST_ASSERT_TRUE(same_color);
    TEST_ASSERT_TRUE(same_depth);
}

static void
test_a_walked_uniform_triangle_matches_solid(void) {
    uniform_triangle_matches_solid(4, 73, 127, 211);
}

static void
test_a_walked_uniform_triangle_clipped_left_matches_solid(void) {
    uniform_triangle_matches_solid(-12, 73, 127, 211);
}

static void
test_a_walked_uniform_triangle_clamps_constant_colours(void) {
    uniform_triangle_matches_solid(-12, UINT8_MAX + 17, -17, 127);
}

static void
test_a_walked_triangle_with_one_colour_level_difference_interpolates(void) {
    /* Straddling a 565 boundary makes a one-level change visible. */
    const float green = ((float)UINT8_MAX / 2.0F);
    const r3d_span_vertex_t a = sv(4, 4, 0.2F, 73, green, 211), b = sv(52, 4, 0.8F, 73, green + 1, 211),
                            c = sv(4, 40, 0.5F, 73, green, 211);
    const r3d_span_target_t target = draw_fixture_triangle(&a, &b, &c);
    TEST_ASSERT_GREATER_THAN_INT(target.small_fill->ceiling, 52 - 4);
    gfx_color_t* solid_color = calloc(W * H, sizeof(*solid_color));
    uint16_t* solid_depth = calloc(W * H, sizeof(*solid_depth));
    TEST_ASSERT_NOT_NULL(solid_color);
    TEST_ASSERT_NOT_NULL(solid_depth);
    const r3d_span_target_t solid = r3d_span_target(solid_color, solid_depth, W, 0, H);
    r3d_span_triangle_solid(&solid, &a, &b, &c, r3d_span_pack_rgb(a.r, a.g, a.b));
    const bool same_depth = memcmp(depth, solid_depth, sizeof(*depth) * W * H) == 0;
    const bool same_color = memcmp(color, solid_color, sizeof(*color) * W * H) == 0;
    free(solid_color);
    free(solid_depth);
    TEST_ASSERT_TRUE(same_depth);
    TEST_ASSERT_FALSE(same_color);
    const uint16_t first = color[5 * W + 5];
    bool different = false;
    for (int i = 0; i < W * H; i++) {
        different = different || (depth[i] != R3D_DEPTH_EMPTY && color[i] != first);
    }
    TEST_ASSERT_TRUE(different);
}

static void
test_a_tiny_solid_triangle_takes_its_face_colour(void) {
    const r3d_span_vertex_t a = sv(10.0f, 10.0f, 0.5f, 0, 0, 0), b = sv(12.6f, 10.0f, 0.5f, 0, 0, 0),
                            c = sv(10.0f, 12.6f, 0.5f, 0, 0, 0);
    const uint16_t face = RGB565BE(0x12AB34);
    r3d_span_target_t t = fixture();
    r3d_span_triangle_solid(&t, &a, &b, &c, face);
    TEST_ASSERT_GREATER_THAN_INT(0, covered());
    for (int i = 0; i < W * H; i++) {
        if (depth[i] != 0) {
            TEST_ASSERT_EQUAL_HEX16(face, color[i]);
        }
    }
}

/* Screen mask (r3d_span_screen_triangle()), a door here: a door and its complement are two draws
 * that must together be the plain draw, pixel for pixel, each pixel in one. */
typedef enum {
    DOOR_ENTRY_TRIANGLE,
    DOOR_ENTRY_SOLID,
    DOOR_ENTRIES,
} door_entry_t;

enum {
    /* The plain draw, then the door's and its complement's. */
    CANVAS_PLAIN,
    CANVAS_DOOR,
    CANVAS_REST,
    CANVASES,
    /* The door's float planes against the walk's fixed point: codes of depth, levels of a channel. */
    DOOR_DEPTH_SLACK = 2,
    DOOR_CHANNEL_SLACK = 2,
    /* A pixel well inside door_triangle(). */
    DOOR_INSIDE_X = 20,
    DOOR_INSIDE_Y = 20,
};

#define DOOR_ALL_OPEN ((uint16_t)UINT16_MAX)
#define DOOR_FACE     RGB565BE(0x12AB34)

/* Doors that close a checker, a half, one pixel's bit at each end of the tile, and all but one bit. */
static const uint16_t DOORS[] = {0x5A5A, 0x00FF, 0x8001, 0xFFFE};

/* A triangle large enough for the walk, its colours and depths all different. */
static void
door_triangle(r3d_span_vertex_t v[3]) {
    v[0] = sv(4.3F, 4.1F, 0.2F, 255, 0, 0);
    v[1] = sv(56.7F, 6.4F, 0.8F, 0, 255, 0);
    v[2] = sv(10.2F, 42.6F, 0.5F, 0, 0, 255);
}

/* A zero door selects the ordinary fill. */
static void
draw_door_entry(door_entry_t entry, const r3d_span_target_t* target, const r3d_span_vertex_t v[3], uint16_t door) {
    const uint16_t face = DOOR_FACE;
    if (door != 0) {
        const bool solid = entry == DOOR_ENTRY_SOLID;
        r3d_span_screen_triangle(target, &v[0], &v[1], &v[2], solid ? face : R3D_SPAN_FACE_NONE, door, false);
        return;
    }
    switch (entry) {
        case DOOR_ENTRY_TRIANGLE: r3d_span_triangle(target, &v[0], &v[1], &v[2]); break;
        case DOOR_ENTRY_SOLID: r3d_span_triangle_solid(target, &v[0], &v[1], &v[2], face); break;
        case DOOR_ENTRIES: break;
    }
}

static r3d_span_target_t
canvas_target(int which) {
    TEST_ASSERT_NOT_NULL(canvases);
    return r3d_span_target(canvases[which].color, canvases[which].depth, W, 0, H);
}

static void
canvases_clear(void) {
    free(canvases);
    canvases = calloc(CANVASES, sizeof *canvases);
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_NOT_NULL(canvases);
}

/* What draws the Bistro sliver. */
typedef enum { SLIVER_SHADED, SLIVER_SOLID, SLIVER_MEAN, SLIVER_KINDS } sliver_kind_t;

static void
draw_sliver(sliver_kind_t kind, const r3d_span_target_t* target, const r3d_span_vertex_t v[R3D_SPAN_CORNERS]) {
    switch (kind) {
        case SLIVER_SHADED:
            r3d_span_capped_triangle(target, &v[0], &v[1], &v[2], R3D_SPAN_FACE_NONE);
            r3d_span_triangle_write(target, &v[0], &v[1], &v[2], false);
            break;
        case SLIVER_SOLID:
            r3d_span_capped_triangle(target, &v[0], &v[1], &v[2], DOOR_FACE);
            r3d_span_triangle_write(target, &v[0], &v[1], &v[2], true);
            break;
        case SLIVER_MEAN: r3d_span_triangle_mean(target, &v[0], &v[1], &v[2]); break;
        case SLIVER_KINDS: break;
    }
}

/* `whole` held to the columns `first` up to `end`, drawing into CANVAS_DOOR and its tags into `tags`. */
static r3d_span_target_t
door_window(const r3d_span_target_t* whole, void* tags, int first, int end) {
    r3d_span_target_t window = *whole;
    window.rows.attachment[GFX_ATTACHMENT_COLOR].pixels = canvases[CANVAS_DOOR].color;
    window.rows.attachment[GFX_ATTACHMENT_DEPTH].pixels = canvases[CANVAS_DOOR].depth;
    window.rows.attachment[GFX_ATTACHMENT_FURTHER].pixels = tags;
    r3d_span_set_columns(&window, first, end);
    return window;
}

/* The sliver again in windows of columns side by side, so steep and cut at
 * once: the whole draw's colour, depth and tags, which CANVAS_PLAIN and
 * CANVAS_REST's depth hold. */
static void
check_sliver_in_windows(sliver_kind_t kind, const r3d_span_target_t* whole,
                        const r3d_span_vertex_t v[R3D_SPAN_CORNERS]) {
    static const int edges[] = {0, 7, 15, 22, W};
    for (size_t k = 0; k + 1 < sizeof edges / sizeof edges[0]; k++) {
        r3d_span_target_t window = door_window(whole, canvases[CANVAS_REST].color, edges[k], edges[k + 1]);
        draw_sliver(kind, &window, v);
    }
    TEST_ASSERT_EQUAL_MEMORY(canvases[CANVAS_PLAIN].depth, canvases[CANVAS_DOOR].depth, sizeof(uint16_t) * W * H);
    TEST_ASSERT_EQUAL_MEMORY(canvases[CANVAS_PLAIN].color, canvases[CANVAS_DOOR].color, sizeof(uint16_t) * W * H);
    TEST_ASSERT_EQUAL_MEMORY(canvases[CANVAS_REST].depth, canvases[CANVAS_REST].color, sizeof(uint16_t) * W * H);
}

static void
test_bistro_sliver_writer_matches_fill_coverage(void) {
    /* Projected corners of the sliver at frame 44 of Bistro's camera path. */
    static const r3d_span_vertex_t v[] = {
        {253, 1752, 0x1.604ae6p-2F, 200, 197, 185},
        {635, 1783, 0x1.914de6p-2F, 205, 201, 191},
        {207, 1743, 0x1.cae93ep-2F, 201, 200, 189},
    };

    enum { ORIGIN_X = 12, ORIGIN_Y = 100 };

    r3d_span_vertex_t translated[R3D_SPAN_CORNERS];
    memcpy(translated, v, sizeof translated);
    for (size_t k = 0; k < R3D_SPAN_CORNERS; k++) {
        translated[k].x -= ORIGIN_X * R3D_SUBPIXEL;
        translated[k].y -= ORIGIN_Y * R3D_SUBPIXEL;
    }

    const uint16_t mean = r3d_span_mean_rgb(&translated[0], &translated[1], &translated[2]);
    const uint16_t limit = r3d_span_depth_limit(v[2].z);
    const uint16_t tag = 1;
    const r3d_span_writer_t writer = {
        .span = raster_attachment_tag, .attachment = GFX_ATTACHMENT_FURTHER, .value = tag};
    for (sliver_kind_t kind = SLIVER_SHADED; kind < SLIVER_KINDS; kind++) {
        canvases_clear();
        r3d_span_target_t target = canvas_target(CANVAS_PLAIN);
        uint16_t* const tags = canvases[CANVAS_REST].depth;
        target.skip_hidden = true;
        target.writers = &writer;
        target.writer_count = 1;
        target.rows.count++;
        target.rows.attachment[GFX_ATTACHMENT_FURTHER] = (image_t){tags, IMAGE_U16, W, H, IMAGE_PITCH(IMAGE_U16, W)};
        draw_sliver(kind, &target, translated);
        int covered = 0;
        for (int i = 0; i < W * H; i++) {
            const uint16_t z = canvases[CANVAS_PLAIN].depth[i];
            TEST_ASSERT_LESS_OR_EQUAL_UINT16(limit, z);
            TEST_ASSERT_EQUAL_UINT16(z != R3D_DEPTH_EMPTY ? tag : 0, tags[i]);
            if (z != R3D_DEPTH_EMPTY && kind != SLIVER_SHADED) {
                TEST_ASSERT_EQUAL_HEX16(kind == SLIVER_SOLID ? DOOR_FACE : mean, canvases[CANVAS_PLAIN].color[i]);
            }
            covered += z != R3D_DEPTH_EMPTY;
        }
        TEST_ASSERT_GREATER_THAN_INT(0, covered);
        check_sliver_in_windows(kind, &target, translated);
    }
}

static unsigned
channel_gap(unsigned a, unsigned b) {
    return a > b ? a - b : b - a;
}

static void
assert_colours_close(uint16_t want_be, uint16_t got_be) {
    const uint16_t want = native_of(want_be);
    const uint16_t got = native_of(got_be);
    TEST_ASSERT_LESS_OR_EQUAL_UINT(DOOR_CHANNEL_SLACK, channel_gap(rgb565_r5(want), rgb565_r5(got)));
    TEST_ASSERT_LESS_OR_EQUAL_UINT(DOOR_CHANNEL_SLACK, channel_gap(rgb565_g6(want), rgb565_g6(got)));
    TEST_ASSERT_LESS_OR_EQUAL_UINT(DOOR_CHANNEL_SLACK, channel_gap(rgb565_b5(want), rgb565_b5(got)));
}

/* Pixel `i`, filled by a plain draw, as `from` filled it: the same depth, and
 * the face colour or a close one. */
static void
check_door_pixel(door_entry_t entry, int i, const door_canvas_t* from) {
    TEST_ASSERT_INT_WITHIN(DOOR_DEPTH_SLACK, canvases[CANVAS_PLAIN].depth[i], from->depth[i]);
    if (entry == DOOR_ENTRY_SOLID) {
        TEST_ASSERT_EQUAL_HEX16(DOOR_FACE, from->color[i]);
    } else {
        assert_colours_close(canvases[CANVAS_PLAIN].color[i], from->color[i]);
    }
}

/* A pixel fills through the door only where its bit is open, and through the complement only where it is not. */
static void
check_door_bit(bool bit_open, bool in_door, bool in_rest) {
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, in_door && !bit_open ? 1 : 0, "a door filled a pixel whose bit is set");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, in_rest && bit_open ? 1 : 0, "the complement filled an open pixel of the door");
}

/* Draws `entry` plain, through `door` and through its complement, and checks the
 * pixels. Returns how many pixels the door itself filled. */
static int
check_door_partition(door_entry_t entry, uint16_t door) {
    canvases_clear();
    r3d_span_vertex_t v[3];
    door_triangle(v);
    const r3d_span_target_t plain = canvas_target(CANVAS_PLAIN);
    const uint16_t rest_door = (uint16_t)~door;
    draw_door_entry(entry, &plain, v, 0);
    const r3d_span_target_t through = canvas_target(CANVAS_DOOR);
    const r3d_span_target_t rest = canvas_target(CANVAS_REST);
    draw_door_entry(entry, &through, v, door);
    draw_door_entry(entry, &rest, v, rest_door);
    int plain_covered = 0;
    int door_covered = 0;
    for (int y = 0; y < H; y++) {
        for (int x = 0; x < W; x++) {
            const int i = (y * W) + x;
            const bool want = canvases[CANVAS_PLAIN].depth[i] != R3D_DEPTH_EMPTY;
            const bool in_door = canvases[CANVAS_DOOR].depth[i] != R3D_DEPTH_EMPTY;
            const bool in_rest = canvases[CANVAS_REST].depth[i] != R3D_DEPTH_EMPTY;
            TEST_ASSERT_FALSE_MESSAGE(in_door && in_rest, "a pixel was filled through both a door and its complement");
            TEST_ASSERT_EQUAL_INT_MESSAGE(want, in_door || in_rest,
                                          "the two doors did not fill what a plain draw fills");
            plain_covered += (int)want;
            door_covered += (int)in_door;
            check_door_bit(((door >> R3D_SPAN_SCREEN_BIT(x, y)) & 1U) != 0, in_door, in_rest);
            if (want) {
                check_door_pixel(entry, i, in_door ? &canvases[CANVAS_DOOR] : &canvases[CANVAS_REST]);
            }
        }
    }
    TEST_ASSERT_GREATER_THAN_INT(0, plain_covered);
    return door_covered;
}

static void
check_every_door_partitions(door_entry_t entry) {
    for (size_t d = 0; d < sizeof DOORS / sizeof DOORS[0]; d++) {
        (void)check_door_partition(entry, DOORS[d]);
    }
    TEST_ASSERT_GREATER_THAN_INT(0, check_door_partition(entry, DOORS[0]));
    TEST_ASSERT_GREATER_THAN_INT(0, check_door_partition(entry, (uint16_t)~DOORS[0]));
}

static void
test_a_door_and_its_complement_together_fill_what_a_plain_triangle_fills_once(void) {
    check_every_door_partitions(DOOR_ENTRY_TRIANGLE);
}

static void
test_a_door_and_its_complement_split_a_solid_triangle_in_its_face_colour(void) {
    check_every_door_partitions(DOOR_ENTRY_SOLID);
}

static void
test_a_mask_drawing_every_pixel_of_its_tile_fills_what_a_plain_triangle_fills(void) {
    for (int entry = 0; entry < DOOR_ENTRIES; entry++) {
        canvases_clear();
        r3d_span_vertex_t v[3];
        door_triangle(v);
        const r3d_span_target_t plain = canvas_target(CANVAS_PLAIN);
        const r3d_span_target_t open = canvas_target(CANVAS_DOOR);
        draw_door_entry((door_entry_t)entry, &plain, v, 0);
        draw_door_entry((door_entry_t)entry, &open, v, DOOR_ALL_OPEN);
        for (int i = 0; i < W * H; i++) {
            TEST_ASSERT_EQUAL_INT(canvases[CANVAS_PLAIN].depth[i] != R3D_DEPTH_EMPTY,
                                  canvases[CANVAS_DOOR].depth[i] != R3D_DEPTH_EMPTY);
        }
        TEST_ASSERT_NOT_EQUAL_UINT16(R3D_DEPTH_EMPTY, canvases[CANVAS_DOOR].depth[(DOOR_INSIDE_Y * W) + DOOR_INSIDE_X]);
    }
}

/* Nearest possible depth already there: the door's open pixels lose the depth test as a plain draw's do. */
static void
test_a_door_over_nearer_depth_leaves_that_depth_and_colour(void) {
    canvases_clear();
    r3d_span_vertex_t v[3];
    door_triangle(v);
    for (int i = 0; i < W * H; i++) {
        canvases[CANVAS_DOOR].depth[i] = R3D_DEPTH_NEAREST;
    }
    const r3d_span_target_t target = canvas_target(CANVAS_DOOR);
    draw_door_entry(DOOR_ENTRY_TRIANGLE, &target, v, DOORS[0]);
    for (int i = 0; i < W * H; i++) {
        TEST_ASSERT_EQUAL_HEX16(R3D_DEPTH_NEAREST, canvases[CANVAS_DOOR].depth[i]);
        TEST_ASSERT_EQUAL_HEX16(0, canvases[CANVAS_DOOR].color[i]);
    }
}

/* A writer that counts the pixels it is handed into the current hit buffer. */
static void
count_writer_span(const r3d_span_writer_t* writer, const gfx_target_t* rows, int y, int x_first, int x_last, int32_t z,
                  int32_t dz) {
    (void)writer;
    (void)rows;
    (void)z;
    (void)dz;
    for (int x = x_first; x <= x_last; x++) {
        writer_hits[(y * W) + x]++;
    }
}

static void
test_writers_run_only_over_the_pixels_a_door_leaves_open(void) {
    canvases_clear();
    writer_hits_base = calloc(2, (size_t)W * H);
    TEST_ASSERT_NOT_NULL(writer_hits_base);
    r3d_span_vertex_t v[3];
    door_triangle(v);
    const r3d_span_writer_t writer = {
        .span = count_writer_span, .attachment = 0, .step = R3D_SPAN_STEP_NONE, .value = 0};
    r3d_span_target_t plain = canvas_target(CANVAS_PLAIN);
    r3d_span_target_t through = canvas_target(CANVAS_DOOR);
    plain.writers = through.writers = &writer;
    plain.writer_count = through.writer_count = 1;
    uint8_t* const plain_hits = writer_hits_base;
    uint8_t* const door_hits = writer_hits_base + (W * H);
    for (int solid = 0; solid <= 1; solid++) {
        memset(writer_hits_base, 0, (size_t)2 * W * H);
        writer_hits = plain_hits;
        r3d_span_triangle_write(&plain, &v[0], &v[1], &v[2], solid != 0);
        writer_hits = door_hits;
        r3d_span_screen_triangle(&through, &v[0], &v[1], &v[2], R3D_SPAN_FACE_NONE, DOORS[0], true);
        int written = 0;
        int skipped = 0;
        for (int y = 0; y < H; y++) {
            for (int x = 0; x < W; x++) {
                const int i = (y * W) + x;
                const bool open = ((DOORS[0] >> R3D_SPAN_SCREEN_BIT(x, y)) & 1U) != 0;
                TEST_ASSERT_EQUAL_UINT8_MESSAGE(open ? plain_hits[i] : 0, door_hits[i],
                                                "a writer ran over a pixel a door closes, or missed an open one");
                written += door_hits[i];
                skipped += (!open && plain_hits[i] != 0) ? 1 : 0;
            }
        }
        TEST_ASSERT_GREATER_THAN_INT(0, written);
        TEST_ASSERT_GREATER_THAN_INT(0, skipped);
    }
}

static void
test_a_window_of_rows_matches_the_same_rows_of_a_full_draw(void) {
    const r3d_span_vertex_t a = sv(3.2f, -20.0f, 0.3f, 10, 200, 30), b = sv(70.0f, 12.5f, 0.9f, 250, 20, 90);
    const r3d_span_vertex_t c = sv(-5.0f, 60.0f, 0.6f, 90, 90, 250);

    (void)draw_fixture_triangle(&a, &b, &c);
    gfx_color_t* whole = malloc(sizeof(*whole) * W * H);
    TEST_ASSERT_NOT_NULL(whole);
    memcpy(whole, color, sizeof(*whole) * W * H);

    gfx_color_t* band_color = malloc(sizeof(*band_color) * W * 16);
    uint16_t* band_depth = malloc(sizeof(*band_depth) * W * 16);
    TEST_ASSERT_NOT_NULL(band_color);
    TEST_ASSERT_NOT_NULL(band_depth);
    memset(band_color, 0, sizeof(*band_color) * W * 16);
    memset(band_depth, 0, sizeof(*band_depth) * W * 16);
    const r3d_span_target_t band = r3d_span_target(band_color, band_depth, W, 16, 32);
    r3d_span_triangle(&band, &a, &b, &c);
    TEST_ASSERT_EQUAL_MEMORY(whole + 16 * W, band_color, sizeof(*band_color) * W * 16);
    free(band_depth);
    free(band_color);
    free(whole);
}

static void
test_colours_stay_within_the_vertex_range_even_at_the_edges(void) {
    const r3d_span_vertex_t a = sv(0.4f, 0.4f, 0.5f, 255, 255, 255), b = sv(63.6f, 1.0f, 0.5f, 255, 255, 255);
    const r3d_span_vertex_t c = sv(2.0f, 47.6f, 0.5f, 0, 0, 0);
    (void)draw_fixture_triangle(&a, &b, &c);
    for (int i = 0; i < W * H; i++) {
        if (depth[i] == 0) {
            continue;
        }
        const uint16_t native = native_of(color[i]);
        const int r = native >> 11, g = (native >> 5) & 63, b5 = native & 31;
        /* A wrapped channel would show as a colour whose channels disagree. */
        TEST_ASSERT_INT_WITHIN(1, r, b5);
        TEST_ASSERT_INT_WITHIN(2, r * 2, g);
    }
}

/* Edges on pixel-centre lines: a centre exactly on the left or top edge is
 * inside, one exactly on the right or bottom edge is not. */
static void
test_an_axis_aligned_square_fills_exactly_the_centres_inside_it(void) {
    const r3d_span_vertex_t a = sv(10.5f, 5.5f, 0.5f, 90, 90, 90), b = sv(30.5f, 5.5f, 0.5f, 90, 90, 90);
    const r3d_span_vertex_t c = sv(30.5f, 25.5f, 0.5f, 90, 90, 90), d = sv(10.5f, 25.5f, 0.5f, 90, 90, 90);
    r3d_span_target_t t = draw_fixture_triangle(&a, &b, &c);
    r3d_span_triangle(&t, &a, &c, &d);
    for (int y = 0; y < H; y++) {
        for (int x = 0; x < W; x++) {
            const bool inside = x >= 10 && x < 30 && y >= 5 && y < 25;
            TEST_ASSERT_EQUAL_MESSAGE(inside, depth[y * W + x] != 0, "a pixel's centre was judged on the wrong side");
        }
    }
}

/* Small enough for the one-colour path: that colour and depth are the
 * average of the three corners'. */
static void
test_a_tiny_triangle_takes_the_average_of_its_corners(void) {
    const r3d_span_vertex_t a = sv(20.2f, 10.2f, 0.2f, 255, 0, 0), b = sv(22.8f, 10.2f, 0.5f, 0, 255, 0);
    const r3d_span_vertex_t c = sv(21.5f, 11.9f, 0.8f, 0, 0, 255);
    (void)draw_fixture_triangle(&a, &b, &c);
    TEST_ASSERT_GREATER_THAN_INT(0, covered());
    for (int i = 0; i < W * H; i++) {
        if (depth[i] != 0) {
            TEST_ASSERT_EQUAL_HEX16(RGB565BE(0x555555), color[i]);
            TEST_ASSERT_UINT16_WITHIN(1, R3D_DEPTH_NEAREST / 2, depth[i]);
        }
    }
}

/* Slivers whose depth falls steeply along a span: extrapolated to the
 * span's last pixel, the depth leaves its range, and a wrapped value would
 * put that pixel in front of everything. */
static void
test_a_steep_sliver_puts_no_pixel_nearer_than_its_nearest_corner(void) {
    static const float slivers[][3][6] = {
        {{24.3595695f, 36.5131073f, 0.548884869f, 0, 0, 0},
         {68.97229f, 47.5016022f, 0.159555957f, 255, 255, 255},
         {68.3385162f, 48.167408f, 0.398059934f, 0, 0, 0}},
        {{13.4072399f, 38.8770714f, 0.0348051414f, 255, 255, 255},
         {36.4059906f, 54.54039f, 0.211613521f, 0, 0, 0},
         {-2.3143692f, 29.7081623f, 0.675357819f, 0, 0, 0}},
    };
    for (int i = 0; i < 2; i++) {
        r3d_span_vertex_t v[3];
        for (int k = 0; k < 3; k++) {
            const float* f = slivers[i][k];
            v[k] = sv(f[0], f[1], f[2], f[3], f[4], f[5]);
        }
        const float nearest = fmaxf(v[0].z, fmaxf(v[1].z, v[2].z));
        (void)draw_fixture_triangle(&v[0], &v[1], &v[2]);
        for (int p = 0; p < W * H; p++) {
            TEST_ASSERT_TRUE_MESSAGE(depth[p] <= nearest * (float)R3D_DEPTH_NEAREST + 256.0f,
                                     "a pixel came out nearer than any corner");
        }
    }
}

static uint32_t
next_random(uint32_t* state) {
    *state = (*state * 1664525u) + 1013904223u;
    return *state >> 8; /* magic: the generator's low byte is its weakest, so it is dropped */
}

/* A subpixel position in [lo, lo + span), landing on a pixel centre or a
 * pixel edge one time in four so the ties are exercised. */
static int32_t
random_subpixel(uint32_t* state, float lo, float span) {
    const int32_t v = r3d_span_snap(lo + (span * (float)(next_random(state) % 10000u) / 10000.0f));
    return next_random(state) % 4u == 0 ? v & ~7 : v;
}

/* The textbook rule, written apart from r3d_span: with the triangle turned
 * to wind positive, a centre is inside when it is inside every edge, or on
 * one that is a top or a left edge. */
static bool
reference_inside(const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c, int x, int y) {
    const int64_t px = ((int64_t)x * R3D_SUBPIXEL) + (R3D_SUBPIXEL / 2);
    const int64_t py = ((int64_t)y * R3D_SUBPIXEL) + (R3D_SUBPIXEL / 2);
    const r3d_span_vertex_t* v[3] = {a, b, c};
    const int64_t area =
        (((int64_t)b->x - a->x) * ((int64_t)c->y - a->y)) - (((int64_t)b->y - a->y) * ((int64_t)c->x - a->x));
    if (area == 0) {
        return false;
    }
    if (area < 0) {
        v[1] = c;
        v[2] = b;
    }
    for (int k = 0; k < 3; k++) {
        const r3d_span_vertex_t* p = v[k];
        const r3d_span_vertex_t* q = v[(k + 1) % 3];
        const int64_t dx = (int64_t)q->x - p->x;
        const int64_t dy = (int64_t)q->y - p->y;
        const int64_t w = (dx * (py - p->y)) - (dy * (px - p->x));
        const bool top_left = dy < 0 || (dy == 0 && dx > 0);
        if (w < 0 || (w == 0 && !top_left)) {
            return false;
        }
    }
    return true;
}

/* Triangles from a fraction of a pixel to forty, so both the centre-by-
 * centre path and the row walk are taken, each drawn as two windows of rows:
 * every pixel is covered exactly when the reference says so. */
static void
test_every_triangle_covers_exactly_the_centres_the_top_left_rule_gives(void) {
    uint32_t state = 12345u;
    int mismatches = 0;
    int split_differs = 0;
    gfx_color_t* whole_color = malloc(sizeof(*whole_color) * W * H);
    uint16_t* whole_depth = malloc(sizeof(*whole_depth) * W * H);
    TEST_ASSERT_NOT_NULL(whole_color);
    TEST_ASSERT_NOT_NULL(whole_depth);
    for (int i = 0; i < 2000; i++) {
        const float size = 0.3f * powf(2.0f, (float)(next_random(&state) % 800u) / 100.0f);
        const float cx = -4.0f + (float)(next_random(&state) % (unsigned)(W + 8));
        const float cy = -4.0f + (float)(next_random(&state) % (unsigned)(H + 8));
        r3d_span_vertex_t v[3];
        for (int k = 0; k < 3; k++) {
            v[k] = sv(0, 0, 0.5f, 90, 90, 90);
            v[k].x = random_subpixel(&state, cx - size, 2.0f * size);
            v[k].y = random_subpixel(&state, cy - size, 2.0f * size);
        }
        const int split = (int)(next_random(&state) % (unsigned)(H + 1));
        (void)draw_fixture_triangle(&v[0], &v[1], &v[2]);
        memcpy(whole_color, color, sizeof(*color) * W * H);
        memcpy(whole_depth, depth, sizeof(*depth) * W * H);
        draw_fixture_split(split, &v[0], &v[1], &v[2]);
        for (int y = 0; y < H; y++) {
            for (int x = 0; x < W; x++) {
                const int p = (y * W) + x;
                mismatches += (depth[p] != 0) != reference_inside(&v[0], &v[1], &v[2], x, y);
                split_differs += depth[p] != whole_depth[p] || color[p] != whole_color[p];
            }
        }
    }
    free(whole_color);
    free(whole_depth);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, split_differs, "a window of rows drew a pixel unlike the whole draw");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, mismatches, "a pixel's coverage disagrees with the top-left rule");
}

static void
channels_of(gfx_color_t c, int out[3]) {
    const uint16_t native = rgb565_swap(c);
    out[0] = (int)rgb565_r5(native);
    out[1] = (int)rgb565_g6(native);
    out[2] = (int)rgb565_b5(native);
}

/* A small triangle with a random colour and depth at each corner, and the
 * range its channels span. */
typedef struct {
    r3d_span_vertex_t v[3];
    int lo[3], hi[3];
    bool solid;
} shaded_t;

static shaded_t
random_shaded(uint32_t* state, float cx, float cy, float size) {
    shaded_t t = {.lo = {255, 255, 255}, .hi = {0, 0, 0}};
    for (int k = 0; k < 3; k++) {
        const int rgb[3] = {(int)(next_random(state) % 256u), (int)(next_random(state) % 256u),
                            (int)(next_random(state) % 256u)};
        t.v[k] = sv(0, 0, 0.1f + (0.8f * (float)(next_random(state) % 1000u) / 1000.0f), (float)rgb[0], (float)rgb[1],
                    (float)rgb[2]);
        t.v[k].x = random_subpixel(state, cx - size, 2.0f * size);
        t.v[k].y = random_subpixel(state, cy - size, 2.0f * size);
        for (int ch = 0; ch < 3; ch++) {
            t.lo[ch] = rgb[ch] < t.lo[ch] ? rgb[ch] : t.lo[ch];
            t.hi[ch] = rgb[ch] > t.hi[ch] ? rgb[ch] : t.hi[ch];
        }
    }
    t.solid = next_random(state) % 4u == 0;
    return t;
}

#define SHADED_FACE RGB565BE(0x336699)

static void
draw_shaded(const r3d_span_target_t* target, const shaded_t* t) {
    if (t->solid) {
        r3d_span_triangle_solid(target, &t->v[0], &t->v[1], &t->v[2], SHADED_FACE);
    } else {
        r3d_span_triangle(target, &t->v[0], &t->v[1], &t->v[2]);
    }
}

/* 565 keeps each channel's top bits, and the fixed-point planes may round
 * one step past a corner. */
static bool
within_corners(gfx_color_t c, const shaded_t* t) {
    static const int drop[3] = {3, 2, 3};
    int got[3];
    channels_of(c, got);
    bool inside = true;
    for (int ch = 0; ch < 3; ch++) {
        inside = inside && got[ch] >= (t->lo[ch] >> drop[ch]) - 1 && got[ch] <= (t->hi[ch] >> drop[ch]) + 1;
    }
    return inside;
}

/* Triangles one to five pixels across with a colour and a depth at each
 * corner, the sizes where the one-colour, centre-by-centre and walked paths
 * meet: drawn as two windows they match the whole draw, and no channel
 * leaves its corners' range. */
static void
test_small_shaded_triangles_keep_their_planes_in_range_in_any_window(void) {
    uint32_t state = 4242u;
    int shaded = 0;
    gfx_color_t* whole_color = malloc(sizeof(*whole_color) * W * H);
    uint16_t* whole_depth = malloc(sizeof(*whole_depth) * W * H);
    TEST_ASSERT_NOT_NULL(whole_color);
    TEST_ASSERT_NOT_NULL(whole_depth);
    for (int i = 0; i < 1000; i++) {
        const float size = 0.5f + (2.0f * (float)(next_random(&state) % 1000u) / 1000.0f);
        const float cx = 4.0f + (float)(next_random(&state) % (unsigned)(W - 8));
        const float cy = 4.0f + (float)(next_random(&state) % (unsigned)(H - 8));
        const shaded_t tri = random_shaded(&state, cx, cy, size);
        const int split = (int)cy + (int)(next_random(&state) % 5u) - 2;
        r3d_span_target_t t = fixture();
        draw_shaded(&t, &tri);
        memcpy(whole_color, color, sizeof(*color) * W * H);
        memcpy(whole_depth, depth, sizeof(*depth) * W * H);
        t = fixture();
        t = fixture_rows(0, split);
        draw_shaded(&t, &tri);
        t = fixture_rows(split, H);
        draw_shaded(&t, &tri);
        shaded += !r3d_span_extent(&tri.v[0], &tri.v[1], &tri.v[2]).flat && covered() > 0;
        TEST_ASSERT_EQUAL_MEMORY_MESSAGE(whole_depth, depth, sizeof(*depth) * W * H, "a window drew another depth");
        TEST_ASSERT_EQUAL_MEMORY_MESSAGE(whole_color, color, sizeof(*color) * W * H, "a window drew another colour");
        for (int p = 0; p < W * H; p++) {
            const bool right = depth[p] == 0 || (tri.solid ? color[p] == SHADED_FACE : within_corners(color[p], &tri));
            TEST_ASSERT_TRUE_MESSAGE(right, "a pixel left its corners' colours");
        }
    }
    free(whole_color);
    free(whole_depth);
    TEST_ASSERT_GREATER_THAN_INT(100, shaded);
}

#define GRID_LINES_MAX 160

/* Grid lines on half pixels from -3 to hi + 3, half a pixel to six apart,
 * mostly under two. */
static int
grid_lines(uint32_t* state, float hi, float* out) {
    int n = 0;
    float v = -3.0f;
    while (n < GRID_LINES_MAX - 1 && v < hi + 3.0f) {
        out[n++] = v;
        const uint32_t r = next_random(state);
        v += 0.5f * (float)(1 + (r % 4u == 0 ? r % 12u : r % 3u));
    }
    out[n++] = v; /* the first line past hi + 3, so the grid covers it */
    return n;
}

/* Half the corners stay on their grid lines; the rest move by up to a
 * fifth of the narrowest cell, so every cell stays convex. */
static void
jittered_grid(uint32_t* state, const float* xs, int nx, const float* ys, int ny, r3d_span_vertex_t* grid) {
    for (int j = 0; j < ny; j++) {
        for (int i = 0; i < nx; i++) {
            const float jitter = next_random(state) % 2u == 0 ? 0.0f : 0.2f * 0.5f;
            const float jx = jitter * (((float)(next_random(state) % 200u) / 100.0f) - 1.0f);
            const float jy = jitter * (((float)(next_random(state) % 200u) / 100.0f) - 1.0f);
            grid[(j * nx) + i] = sv(xs[i] + jx, ys[j] + jy, 0.5f, 90, 90, 90);
        }
    }
}

/* Draws one triangle alone and adds its pixels to hits; returns true when
 * its bounding box holds at most 2 x 2 centres and it covered one. */
static bool
draw_counting(const r3d_span_vertex_t* const tri[3], uint8_t* hits) {
    (void)draw_fixture_triangle(tri[0], tri[1], tri[2]);
    for (int p = 0; p < W * H; p++) {
        hits[p] += depth[p] != 0;
    }
    const recti_t centres = r3d_span_extent_limits(tri[0], tri[1], tri[2], 0, 0).centres;
    return centres.w <= 2 && centres.h <= 2 && covered() > 0;
}

/* A mesh whose cells run from half a pixel to six, so triangles tested
 * centre by centre share edges with walked ones, and whose unjittered
 * corners sit on half pixels, so edges run through centres: every pixel is
 * filled by exactly one triangle. */
static void
test_a_mesh_of_small_and_large_triangles_fills_every_pixel_exactly_once(void) {
    uint32_t state = 777u;
    float* xs = malloc(sizeof(float) * GRID_LINES_MAX);
    float* ys = malloc(sizeof(float) * GRID_LINES_MAX);
    TEST_ASSERT_NOT_NULL(xs);
    TEST_ASSERT_NOT_NULL(ys);
    const int nx = grid_lines(&state, (float)W, xs);
    const int ny = grid_lines(&state, (float)H, ys);
    r3d_span_vertex_t* grid = malloc(sizeof(*grid) * (size_t)(nx * ny));
    uint8_t* hits = calloc(W * H, 1);
    TEST_ASSERT_NOT_NULL(grid);
    TEST_ASSERT_NOT_NULL(hits);
    jittered_grid(&state, xs, nx, ys, ny, grid);
    int small = 0;
    for (int j = 0; j + 1 < ny; j++) {
        for (int i = 0; i + 1 < nx; i++) {
            const r3d_span_vertex_t* p00 = &grid[(j * nx) + i];
            const r3d_span_vertex_t* p01 = p00 + nx;
            const bool other_diagonal = next_random(&state) % 2u == 0;
            const r3d_span_vertex_t* const first[3] = {p00, p00 + 1, other_diagonal ? p01 : p01 + 1};
            const r3d_span_vertex_t* const second[3] = {other_diagonal ? p00 + 1 : p00, p01 + 1, p01};
            small += draw_counting(first, hits);
            small += draw_counting(second, hits);
        }
    }
    for (int p = 0; p < W * H; p++) {
        TEST_ASSERT_EQUAL_UINT8_MESSAGE(1, hits[p], "a pixel was missed or filled twice");
    }
    TEST_ASSERT_GREATER_THAN_INT(100, small);
    free(grid);
    free(hits);
    free(xs);
    free(ys);
}

static r3d_span_vertex_t
random_vertex(uint32_t* state, float cx, float cy, float radius, float z_lo, float z_span) {
    const float r = (float)(next_random(state) % 256u), g = (float)(next_random(state) % 256u);
    const float b = (float)(next_random(state) % 256u);
    const float z = z_lo + (z_span * (float)(next_random(state) % 1000u) / 1000.0f);
    return (r3d_span_vertex_t){random_subpixel(state, cx - radius, 2.0f * radius),
                               random_subpixel(state, cy - radius, 2.0f * radius),
                               z,
                               r,
                               g,
                               b};
}

/* Anything from half a pixel to thirty across; mostly at depths within a
 * few steps of each other, one in eight steeply sloped, one in eight at the
 * far end of the depth range. */
static void
random_overlapping_triangle(uint32_t* state, r3d_span_vertex_t v[3]) {
    const float radius = 0.5f + (float)(next_random(state) % 300u) / 10.0f;
    const float cx = (float)(next_random(state) % (W + 16u)) - 8.0f;
    const float cy = (float)(next_random(state) % (H + 16u)) - 8.0f;
    const uint32_t kind = next_random(state) % 8u;
    const float z_lo = kind == 0 ? 0.05f : (kind == 1 ? 1e-7f : 0.5f);
    const float z_span = kind == 0 ? 0.9f : (kind == 1 ? 2e-5f : 0.002f);
    for (int k = 0; k < 3; k++) {
        v[k] = random_vertex(state, cx, cy, radius, z_lo, z_span);
    }
}

/* Draws into both halves of the rows, as two windows. */
static void
draw_in_two_windows(gfx_color_t* to_color, uint16_t* to_depth, const r3d_span_vertex_t v[3]) {
    const int split = H / 2 - 3;
    const r3d_span_target_t top = r3d_span_target(to_color, to_depth, W, 0, split);
    const r3d_span_target_t bottom = r3d_span_target(to_color + (split * W), to_depth + (split * W), W, split, H);
    r3d_span_triangle(&top, &v[0], &v[1], &v[2]);
    r3d_span_triangle(&bottom, &v[0], &v[1], &v[2]);
}

/* The fills a window's columns cut. */
typedef enum { CUT_SHADED, CUT_SOLID, CUT_CAPPED, CUT_COVERED, CUT_FILLS } cut_fill_t;

/* A picture holds CUT_LAYERS triangles, then starts over, so nearer ones do not hide the rest. */
enum { CUT_TRIANGLES = 1600, CUT_LAYERS = 80, CUT_COVERAGE = 100 };

/* `v` by `fill`, then its tag wherever it drew. */
static void
draw_cut_fill(cut_fill_t fill, r3d_span_target_t* target, const r3d_span_vertex_t v[3]) {
    const uint16_t face = DOOR_FACE;
    target->skip_hidden = fill == CUT_CAPPED;
    switch (fill) {
        case CUT_SHADED: r3d_span_triangle(target, &v[0], &v[1], &v[2]); break;
        case CUT_SOLID: r3d_span_triangle_solid(target, &v[0], &v[1], &v[2], face); break;
        case CUT_CAPPED: r3d_span_capped_triangle(target, &v[0], &v[1], &v[2], R3D_SPAN_FACE_NONE); break;
        case CUT_COVERED: r3d_span_triangle_cover(target, &v[0], &v[1], &v[2], face, CUT_COVERAGE); return;
        case CUT_FILLS: return;
    }
    r3d_span_triangle_write(target, &v[0], &v[1], &v[2], fill == CUT_SOLID);
}

/* Triangles over each other, drawn whole and into three windows of columns
 * side by side: the same colour, depth and tags after each. A whole draw
 * cuts no triangle; the windows do. */
static void
test_windows_of_columns_match_a_whole_draw_which_cuts_no_triangle(void) {
    static const int edges[] = {0, 21, 40, W}; /* odd, even, none a tile's */

    enum { WINDOWS = sizeof edges / sizeof edges[0] - 1 };

    canvases_clear();
    const r3d_span_writer_t tag = {.span = raster_attachment_tag, .attachment = GFX_ATTACHMENT_FURTHER, .value = 1};
    r3d_span_target_t whole = canvas_target(CANVAS_PLAIN);
    whole.writers = &tag;
    whole.writer_count = 1;
    whole.rows.count++;
    whole.rows.attachment[GFX_ATTACHMENT_FURTHER] =
        (image_t){canvases[CANVAS_REST].color, IMAGE_U16, W, H, IMAGE_PITCH(IMAGE_U16, W)};
    r3d_span_target_t window[WINDOWS];
    for (int k = 0; k < WINDOWS; k++) {
        window[k] = door_window(&whole, canvases[CANVAS_REST].depth, edges[k], edges[k + 1]);
    }
    uint32_t state = 4242u;
#if R3D_PATHS
    uint64_t cut = 0;
#endif
    for (int i = 0; i < CUT_TRIANGLES; i++) {
        if (i % CUT_LAYERS == 0) {
            memset(canvases, 0, CANVASES * sizeof *canvases);
        }
        r3d_span_vertex_t v[3];
        random_overlapping_triangle(&state, v);
        const cut_fill_t fill = (cut_fill_t)(i % CUT_FILLS);
#if R3D_PATHS
        const uint64_t before = r3d_path_hits("span.walk.checked");
#endif
        draw_cut_fill(fill, &whole, v);
#if R3D_PATHS
        /* A capped fill takes the checked walk uncut too, where it is steep. */
        if (fill != CUT_CAPPED) {
            TEST_ASSERT_EQUAL_UINT64_MESSAGE(before, r3d_path_hits("span.walk.checked"), "a whole draw cut a triangle");
        }
#endif
        for (int k = 0; k < WINDOWS; k++) {
            draw_cut_fill(fill, &window[k], v);
        }
#if R3D_PATHS
        cut += fill != CUT_CAPPED ? r3d_path_hits("span.walk.checked") - before : 0;
#endif
        TEST_ASSERT_EQUAL_MEMORY(canvases[CANVAS_PLAIN].depth, canvases[CANVAS_DOOR].depth, sizeof(uint16_t) * W * H);
        TEST_ASSERT_EQUAL_MEMORY(canvases[CANVAS_PLAIN].color, canvases[CANVAS_DOOR].color, sizeof(uint16_t) * W * H);
        TEST_ASSERT_EQUAL_MEMORY(canvases[CANVAS_REST].color, canvases[CANVAS_REST].depth, sizeof(uint16_t) * W * H);
    }
#if R3D_PATHS
    TEST_ASSERT_GREATER_THAN_UINT64(0, cut);
#endif
}

/* Overlapping triangles drawn in turn: each pixel holds what
 * the nearest triangle there would draw alone, so skipping a triangle whose
 * every pixel is already nearer never loses one it would have won. */
static void
test_a_triangle_drawn_over_nearer_depth_writes_exactly_what_it_would_alone(void) {
    uint32_t state = 4242u;
    r3d_span_target_t t = fixture();
    (void)t;
    gfx_color_t* alone_color = malloc(sizeof(*alone_color) * W * H);
    uint16_t* alone_depth = malloc(sizeof(*alone_depth) * W * H);
    gfx_color_t* want_color = calloc(W * H, sizeof(*want_color));
    uint16_t* want_depth = calloc(W * H, sizeof(*want_depth));
    TEST_ASSERT_NOT_NULL(alone_color);
    TEST_ASSERT_NOT_NULL(alone_depth);
    TEST_ASSERT_NOT_NULL(want_color);
    TEST_ASSERT_NOT_NULL(want_depth);
    for (int i = 0; i < 600; i++) {
        r3d_span_vertex_t v[3];
        random_overlapping_triangle(&state, v);
        memset(alone_color, 0, sizeof(*alone_color) * W * H);
        memset(alone_depth, 0, sizeof(*alone_depth) * W * H);
        draw_in_two_windows(alone_color, alone_depth, v);
        for (int p = 0; p < W * H; p++) {
            if (alone_depth[p] > want_depth[p]) {
                want_depth[p] = alone_depth[p];
                want_color[p] = alone_color[p];
            }
        }
        draw_in_two_windows(color, depth, v);
    }
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want_depth, depth, W * H);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want_color, color, W * H);
    free(alone_color);
    free(alone_depth);
    free(want_color);
    free(want_depth);
}

/* A dropped triangle is one whose bounding box already holds depth at least
 * as near as any it would write. The canvas below is any size, allocated
 * for one test; a split of 0 draws in one window, any other in two windows
 * meeting at that row. */

typedef struct {
    gfx_color_t* color;
    uint16_t* depth;
    uint16_t* alone; /* depth_alone()'s copy */
    int w, h;
} canvas_t;

static canvas_t canvas;

static void
release_canvas(void) {
    memory_free(canvas.color);
    memory_free(canvas.depth);
    memory_free(canvas.alone);
    canvas = (canvas_t){0};
    release_fixture();
}

static canvas_t*
canvas_open(int w, int h) {
    const size_t pixels = (size_t)w * (size_t)h;
    canvas = (canvas_t){memory_alloc(sizeof(gfx_color_t) * pixels, MEMORY_APP),
                        memory_alloc(sizeof(uint16_t) * pixels, MEMORY_APP),
                        memory_alloc(sizeof(uint16_t) * pixels, MEMORY_APP), w, h};
    TEST_ASSERT_NOT_NULL(canvas.color);
    TEST_ASSERT_NOT_NULL(canvas.depth);
    TEST_ASSERT_NOT_NULL(canvas.alone);
    suite_set_test_cleanup(release_canvas);
    return &canvas;
}

static void
canvas_fill(const canvas_t* c, uint16_t z) {
    for (int p = 0; p < c->w * c->h; p++) {
        c->depth[p] = z;
        c->color[p] = 0;
    }
}

static void
canvas_draw(const canvas_t* c, int split, const r3d_span_vertex_t v[3]) {
    const int first_end = split == 0 ? c->h : split;
    const r3d_span_target_t top = r3d_span_target(c->color, c->depth, c->w, 0, first_end);
    r3d_span_triangle(&top, &v[0], &v[1], &v[2]);
    if (split != 0) {
        const size_t offset = (size_t)split * (size_t)c->w;
        const r3d_span_target_t bottom = r3d_span_target(c->color + offset, c->depth + offset, c->w, split, c->h);
        r3d_span_triangle(&bottom, &v[0], &v[1], &v[2]);
    }
}

/* Draws v on an empty canvas and returns a copy of the depth it left. */
static const uint16_t*
depth_alone(const canvas_t* c, int split, const r3d_span_vertex_t v[3]) {
    canvas_fill(c, R3D_DEPTH_EMPTY);
    canvas_draw(c, split, v);
    memcpy(c->alone, c->depth, sizeof(uint16_t) * (size_t)(c->w * c->h));
    return c->alone;
}

/* Far outside the screen on both sides, its depth rising steeply across
 * it: the plane at its far box corners is far past any 32-bit sum. */
static void
test_a_guard_band_sliver_draws_its_centres_in_one_window_or_two(void) {
    const canvas_t* c = canvas_open(GFX_WIDTH, GFX_HEIGHT);
    const r3d_span_vertex_t v[3] = {sv(-500.0f, 501.0f, 0.5f, 200, 100, 50), sv(501.0f, -500.0f, 0.5f, 200, 100, 50),
                                    sv(-499.0f, 503.0f, 1.0f, 200, 100, 50)};
    const int splits[2] = {0, c->h / 2};
    for (int s = 0; s < 2; s++) {
        canvas_fill(c, R3D_DEPTH_EMPTY);
        canvas_draw(c, splits[s], v);
        int inside = 0;
        for (int y = 0; y < c->h; y++) {
            for (int x = 0; x < c->w; x++) {
                const bool want = reference_inside(&v[0], &v[1], &v[2], x, y);
                inside += want;
                TEST_ASSERT_EQUAL_MESSAGE(want, c->depth[(y * c->w) + x] != R3D_DEPTH_EMPTY,
                                          "the sliver's centres differ from the rule");
            }
        }
        TEST_ASSERT_GREATER_THAN_INT(0, inside);
    }
}

/* Over depth one step below the greatest the triangle writes, exactly its
 * pixels at that depth are drawn; at it or above, nothing changes. A bound
 * too cautious by any amount passes too: a tie keeps the pixel already
 * there, so it cannot be seen. */
static void
assert_the_bound_is_exact(const canvas_t* c, int split, const r3d_span_vertex_t v[3]) {
    const uint16_t* alone = depth_alone(c, split, v);
    uint16_t most = 0;
    for (int p = 0; p < c->w * c->h; p++) {
        most = alone[p] > most ? alone[p] : most;
    }
    TEST_ASSERT_GREATER_THAN_UINT16(1, most);
    for (int step = -1; step <= 1; step++) {
        const uint16_t under = (uint16_t)(most + step);
        canvas_fill(c, under);
        canvas_draw(c, split, v);
        for (int p = 0; p < c->w * c->h; p++) {
            const uint16_t want = step < 0 && alone[p] == most ? most : under;
            TEST_ASSERT_EQUAL_HEX16_MESSAGE(want, c->depth[p], "a pixel at the greatest depth was lost or changed");
        }
    }
}

static void
test_the_bound_is_the_greatest_depth_whichever_way_the_plane_slopes(void) {
    const canvas_t* c = canvas_open(W, H);
    static const float points[][3][3] = {
        {{8.3f, 4.2f, 0.3f}, {56.6f, 4.2f, 0.3f}, {31.7f, 44.1f, 0.8f}},
        {{8.3f, 44.1f, 0.3f}, {56.6f, 44.1f, 0.3f}, {31.7f, 4.2f, 0.8f}},
        {{4.2f, 6.3f, 0.3f}, {4.2f, 42.6f, 0.3f}, {60.1f, 24.4f, 0.8f}},
        {{60.1f, 6.3f, 0.3f}, {60.1f, 42.6f, 0.3f}, {4.2f, 24.4f, 0.8f}},
        {{10.2f, 10.2f, 0.3f}, {13.1f, 10.4f, 0.5f}, {11.0f, 12.1f, 0.8f}},
    };
    r3d_span_vertex_t triangle[3];
    for (size_t i = 0; i < sizeof points / sizeof points[0]; i++) {
        grey_triangle(points[i], triangle);
        assert_the_bound_is_exact(c, 0, triangle);
        assert_the_bound_is_exact(c, c->h / 2, triangle);
    }
}

/* A sliver whose plane, stepped at the clamped slope, goes below zero at
 * a span's first centre: the clamped start lifts the whole span. */
static void
test_a_span_start_clamped_up_from_below_zero_still_bounds_the_span(void) {
    const canvas_t* c = canvas_open(W, H);
    const r3d_span_vertex_t v[3] = {sv(57.3446f, 10.1488f, 0.005989f, 9, 9, 9),
                                    sv(-39.1719f, 20.6818f, 0.001197f, 9, 9, 9),
                                    sv(57.3209f, 10.2917f, 0.851835f, 9, 9, 9)};
    assert_the_bound_is_exact(c, 0, v);
    assert_the_bound_is_exact(c, c->h / 2, v);
}

/* Every pixel at the nearest depth but one the triangle covers: that one
 * pixel is enough to draw the triangle. */
static void
assert_one_open_pixel_is_drawn(const canvas_t* c, int split, const r3d_span_vertex_t v[3], int p) {
    canvas_fill(c, R3D_DEPTH_NEAREST);
    c->depth[p] = R3D_DEPTH_EMPTY;
    canvas_draw(c, split, v);
    TEST_ASSERT_NOT_EQUAL_MESSAGE(R3D_DEPTH_EMPTY, c->depth[p], "the one pixel left open was not drawn");
}

/* The covered pixels farthest in each direction: the box's own edges. */
static void
assert_each_extreme_pixel_is_found(const canvas_t* c, int split, const r3d_span_vertex_t v[3]) {
    const uint16_t* alone = depth_alone(c, split, v);
    int extreme[4] = {-1, -1, -1, -1}; /* leftmost, rightmost, topmost, bottommost */
    for (int p = 0; p < c->w * c->h; p++) {
        if (alone[p] == R3D_DEPTH_EMPTY) {
            continue;
        }
        const int x = p % c->w;
        extreme[0] = extreme[0] < 0 || x < extreme[0] % c->w ? p : extreme[0];
        extreme[1] = extreme[1] < 0 || x > extreme[1] % c->w ? p : extreme[1];
        extreme[2] = extreme[2] < 0 ? p : extreme[2];
        extreme[3] = p;
    }
    TEST_ASSERT_GREATER_OR_EQUAL_INT(0, extreme[0]);
    for (int e = 0; e < 4; e++) {
        assert_one_open_pixel_is_drawn(c, split, v, extreme[e]);
    }
}

static void
test_one_open_pixel_anywhere_in_the_box_draws_the_triangle(void) {
    const canvas_t* c = canvas_open(W, H);
    /* Edges on pixel edges, so the box's last row and column are covered. */
    static const float points[][3][3] = {
        {{4.0f, 4.0f, 0.5f}, {40.0f, 4.0f, 0.5f}, {40.0f, 30.0f, 0.6f}},
        {{4.0f, 4.0f, 0.5f}, {4.0f, 30.0f, 0.5f}, {40.0f, 30.0f, 0.6f}},
        {{-20.0f, 5.0f, 0.5f}, {(float)W + 20.0f, 8.0f, 0.6f}, {10.0f, (float)H + 10.0f, 0.4f}},
        {{-900.0f, -800.0f, 0.5f}, {900.0f, 10.0f, 0.6f}, {-800.0f, 900.0f, 0.4f}},
    };
    r3d_span_vertex_t triangle[3];
    for (size_t i = 0; i < sizeof points / sizeof points[0]; i++) {
        grey_triangle(points[i], triangle);
        assert_each_extreme_pixel_is_found(c, 0, triangle);
        assert_each_extreme_pixel_is_found(c, c->h / 2, triangle);
    }
}

/* One window's rows all hidden say nothing about the other window's. */
static void
test_a_triangle_hidden_in_one_window_still_draws_in_the_other(void) {
    const canvas_t* c = canvas_open(W, H);
    const int split = c->h / 2;
    const r3d_span_vertex_t v[3] = {sv(6.3f, 3.1f, 0.5f, 9, 9, 9), sv(58.2f, 9.7f, 0.6f, 9, 9, 9),
                                    sv(20.4f, 44.9f, 0.4f, 9, 9, 9)};
    const uint16_t* alone = depth_alone(c, split, v);
    for (int hidden_top = 0; hidden_top < 2; hidden_top++) {
        canvas_fill(c, R3D_DEPTH_EMPTY);
        const int from = hidden_top ? 0 : split * c->w;
        const int to = hidden_top ? split * c->w : c->w * c->h;
        for (int p = from; p < to; p++) {
            c->depth[p] = R3D_DEPTH_NEAREST;
        }
        canvas_draw(c, split, v);
        for (int p = 0; p < c->w * c->h; p++) {
            const uint16_t want = p >= from && p < to ? R3D_DEPTH_NEAREST : alone[p];
            TEST_ASSERT_EQUAL_HEX16_MESSAGE(want, c->depth[p], "the open window was not drawn as alone");
        }
    }
}

static void
draw_wall(const canvas_t* c, float z) {
    const r3d_span_vertex_t a[3] = {sv(0.0f, 0.0f, z, 9, 9, 9), sv((float)c->w, 0.0f, z, 9, 9, 9),
                                    sv((float)c->w, (float)c->h, z, 9, 9, 9)};
    const r3d_span_vertex_t b[3] = {sv(0.0f, 0.0f, z, 9, 9, 9), sv((float)c->w, (float)c->h, z, 9, 9, 9),
                                    sv(0.0f, (float)c->h, z, 9, 9, 9)};
    canvas_draw(c, 0, a);
    canvas_draw(c, 0, b);
}

/* The cheap exit has to be taken, not only be safe: a plane whose nearest
 * corner is behind a wall is reported hidden, and one reaching past the
 * wall at its far corner is not. Planes are 16.8, one step a column. */
static void
test_a_plane_behind_a_wall_is_hidden_and_one_reaching_past_it_is_not(void) {
    const canvas_t* c = canvas_open(W, H);
    canvas_fill(c, R3D_DEPTH_EMPTY);
    draw_wall(c, 0.9f);
    const int32_t wall = c->depth[0];
    const r3d_span_target_t t = r3d_span_target(c->color, c->depth, c->w, 0, c->h);
    const recti_t box = {5, 3, 10, 6};
    const int32_t step = 1 << R3D_DEPTH_SHIFT;
    TEST_ASSERT_EQUAL_INT32(wall - 1, r3d_span_plane_bound((wall - 10) * step, step, 0, box));
    TEST_ASSERT_TRUE(r3d_span_hidden(&t, r3d_span_plane_bound((wall - 10) * step, step, 0, box), box));
    TEST_ASSERT_TRUE(r3d_span_hidden(&t, r3d_span_plane_bound((wall - 5) * step, 0, step, box), box));
    TEST_ASSERT_TRUE(r3d_span_hidden(&t, wall, box));
    TEST_ASSERT_EQUAL_INT32(wall + 4, r3d_span_plane_bound((wall - 5) * step, step, 0, box));
    TEST_ASSERT_FALSE(r3d_span_hidden(&t, r3d_span_plane_bound((wall - 5) * step, step, 0, box), box));
    TEST_ASSERT_FALSE(r3d_span_hidden(&t, wall + 1, box));
    /* One pixel of the box farther than the bound is enough. */
    c->depth[(recti_bottom(box) - 1) * c->w + (recti_right(box) - 1)] = (uint16_t)(wall - 2);
    TEST_ASSERT_FALSE(r3d_span_hidden(&t, wall - 1, box));
}

/* A start clamped up from below zero lifts its span by the shortfall. */
static void
test_a_plane_below_zero_at_a_corner_is_bounded_by_its_lift(void) {
    const recti_t box = {0, 0, 11, 1};
    const int32_t step = 1 << R3D_DEPTH_SHIFT;
    TEST_ASSERT_EQUAL_INT32(10, r3d_span_plane_bound(-3 * step, step, 0, box));
    TEST_ASSERT_EQUAL_INT32(R3D_DEPTH_NEAREST, r3d_span_plane_bound(INT32_MAX, INT32_MAX, INT32_MAX, box));
}

/* A span skips its clamps only when the plane is inside the range at every
 * centre of the box: checked against each centre, with planes small enough
 * that a corner often lands on 0, on the range's top, or one past either. */
static void
test_a_plane_is_in_range_exactly_when_every_centre_of_its_box_is(void) {
    uint32_t state = 0x1a2b3c4du;
    int inside = 0;
    int outside = 0;
    for (int i = 0; i < 20000; i++) {
        const int x0 = (int)(next_random(&state) % 20u), y0 = (int)(next_random(&state) % 20u);
        const recti_t box = {x0, y0, 1 + (int)(next_random(&state) % 12u), 1 + (int)(next_random(&state) % 12u)};
        const int32_t top = (int32_t)(next_random(&state) % 320u) - 32;
        const int32_t dx = (int32_t)(next_random(&state) % 41u) - 20;
        const int32_t dy = (int32_t)(next_random(&state) % 41u) - 20;
        bool every = true;
        for (int y = box.y; y < recti_bottom(box); y++) {
            for (int x = box.x; x < recti_right(box); x++) {
                const int32_t v = top + (dx * (x - box.x)) + (dy * (y - box.y));
                every = every && v >= 0 && v <= 255;
            }
        }
        inside += every;
        outside += !every;
        TEST_ASSERT_EQUAL_MESSAGE(every, r3d_span_plane_in_range(top, dx, dy, 255, box),
                                  "the range check disagrees with the box's centres");
    }
    TEST_ASSERT_GREATER_THAN_INT(1000, inside);
    TEST_ASSERT_GREATER_THAN_INT(1000, outside);
    /* Past any 32-bit sum at the far corner. */
    const recti_t wide = {0, 0, 1000, 1000};
    TEST_ASSERT_FALSE(r3d_span_plane_in_range(0, INT32_MAX / 2, INT32_MAX / 2, INT32_MAX, wide));
}

/* Behind a nearer wall, a triangle leaves both buffers as they were. */
static void
test_triangles_behind_a_nearer_wall_leave_colour_and_depth_untouched(void) {
    const canvas_t* c = canvas_open(W, H);
    canvas_fill(c, R3D_DEPTH_EMPTY);
    draw_wall(c, 0.9f);
    memcpy(c->alone, c->depth, sizeof(uint16_t) * (size_t)(c->w * c->h));
    gfx_color_t* colour = malloc(sizeof(gfx_color_t) * (size_t)(c->w * c->h));
    TEST_ASSERT_NOT_NULL(colour);
    memcpy(colour, c->color, sizeof(gfx_color_t) * (size_t)(c->w * c->h));
    for (int i = 0; i < 10; i++) {
        const float x = 2.3f + (4.9f * (float)i);
        const r3d_span_vertex_t v[3] = {sv(x, 3.1f, 0.2f, 99, 9, 9), sv(x + 11.2f, 20.6f, 0.4f, 9, 99, 9),
                                        sv(x + 1.7f, 41.3f, 0.3f, 9, 9, 99)};
        canvas_draw(c, c->h / 2, v);
    }
    const bool same = memcmp(colour, c->color, sizeof(gfx_color_t) * (size_t)(c->w * c->h)) == 0;
    free(colour);
    TEST_ASSERT_TRUE_MESSAGE(same, "a triangle behind the wall changed the colour");
    TEST_ASSERT_EQUAL_HEX16_ARRAY(c->alone, c->depth, c->w * c->h);
}

/* A tall sliver at most two centres wide, cut so one window holds one or
 * two of its rows: each window draws exactly the whole triangle's pixels,
 * colour and depth, whatever path its full height takes. */
static void
test_a_window_holding_a_few_rows_of_a_tall_sliver_draws_them_as_the_whole_does(void) {
    const r3d_span_vertex_t a = sv(10.4f, 0.2f, 0.2f, 255, 0, 0), b = sv(12.4f, 0.2f, 0.9f, 0, 255, 0);
    const r3d_span_vertex_t c = sv(11.4f, 20.0f, 0.5f, 0, 0, 255);
    (void)draw_fixture_triangle(&a, &b, &c);
    gfx_color_t* whole_color = malloc(sizeof(*whole_color) * W * H);
    uint16_t* whole_depth = malloc(sizeof(*whole_depth) * W * H);
    TEST_ASSERT_NOT_NULL(whole_color);
    TEST_ASSERT_NOT_NULL(whole_depth);
    memcpy(whole_color, color, sizeof(*color) * W * H);
    memcpy(whole_depth, depth, sizeof(*depth) * W * H);
    for (int split = 1; split <= 3; split++) {
        draw_fixture_split(split, &a, &b, &c);
        TEST_ASSERT_EQUAL_HEX16_ARRAY_MESSAGE(whole_depth, depth, W * H, "a window changed a pixel's depth");
        TEST_ASSERT_EQUAL_HEX16_ARRAY_MESSAGE(whole_color, color, W * H, "a window changed a pixel's colour");
    }
    free(whole_color);
    free(whole_depth);
}

/* A lit mesh seen through a view whose screen position is a vertex's own
 * x and y in subpixels over its z in ticks, centred on the origin. */
typedef struct {
    int16_t positions[9][3];
    uint8_t colors[9][3];
    uint16_t triangles[8][3];
    r3d_lit_cluster_t cluster;
    r3d_lit_node_t node;
} screen_mesh_t;

static screen_mesh_t* window_edge_mesh;

static r3d_lit_mesh_t
screen_mesh(screen_mesh_t* m, int vertices, int triangles) {
    for (int v = 0; v < vertices; v++) {
        m->colors[v][0] = m->colors[v][1] = m->colors[v][2] = 200;
    }
    m->cluster = (r3d_lit_cluster_t){0,
                                     (uint16_t)vertices,
                                     0,
                                     (uint16_t)triangles,
                                     {{-INT16_MAX, -INT16_MAX, -8}, {INT16_MAX, INT16_MAX, 8}},
                                     true,
                                     0,
                                     0};
    m->node = (r3d_lit_node_t){{{-INT16_MAX, -INT16_MAX, -8}, {INT16_MAX, INT16_MAX, 8}}, 0, 1, true};
    return (r3d_lit_mesh_t){.positions = m->positions,
                            .colors = m->colors,
                            .triangles = m->triangles,
                            .clusters = &m->cluster,
                            .nodes = &m->node,
                            .vertex_count = vertices,
                            .triangle_count = triangles,
                            .cluster_count = 1,
                            .node_count = 1,
                            .position_scale = 1};
}

/* Transforms the mesh with cluster rows and draws it as two windows. */
static void
draw_screen_mesh(const r3d_lit_mesh_t* mesh, int split) {
    struct {
        r3d_lens_t lens;
        r3d_span_target_t target;
    }* const work = malloc(sizeof *work);

    TEST_ASSERT_NOT_NULL(work);
    work->lens = r3d_pixel_lens(W, H);
    const uint16_t visible[1] = {0};
    r3d_pipeline_vertex_t cs[9];
    r3d_pipeline_rows_t rows[1];
    r3d_pipeline_transform(mesh, &work->lens, visible, 1, cs, rows, false);
    (void)fixture();
    work->target = fixture_rows(0, split);
    r3d_pipeline_draw(mesh, &work->lens, visible, 1, cs, rows, &work->target, pipeline_work());
    work->target = fixture_rows(split, H);
    r3d_pipeline_draw(mesh, &work->lens, visible, 1, cs, rows, &work->target, pipeline_work());
    free(work);
}

/* Whether the reference says the same of a centre nudged a subpixel either
 * way: a centre that close to an edge moves with a clip's rounding. */
static bool
robustly(const r3d_span_vertex_t v[3], int x, int y, bool* inside) {
    *inside = reference_inside(&v[0], &v[1], &v[2], x, y);
    for (int k = 0; k < 4; k++) {
        r3d_span_vertex_t moved[3] = {v[0], v[1], v[2]};
        for (int i = 0; i < 3; i++) {
            moved[i].x += (k == 0) - (k == 1);
            moved[i].y += (k == 2) - (k == 3);
        }
        if (reference_inside(&moved[0], &moved[1], &moved[2], x, y) != *inside) {
            return false;
        }
    }
    return true;
}

/* One, two, then all three corners in front but too far off screen to
 * snap: the triangle is rebuilt and clipped, and still fills the centres
 * it covers, drawn through cluster rows into two windows. */
static void
test_a_triangle_with_corners_past_the_snap_range_fills_its_centres(void) {
    static const int16_t near_corners[3][2] = {{85, 66}, {971, 158}, {323, 713}};
    static const int16_t far_corners[3][2] = {{-30400, -28800}, {31200, 485}, {254, 31800}};
    for (int far = 1; far <= 3; far++) {
        screen_mesh_t m;
        r3d_span_vertex_t reference[3];
        for (int k = 0; k < 3; k++) {
            const int16_t* xy = k < far ? far_corners[k] : near_corners[k];
            m.positions[k][0] = xy[0];
            m.positions[k][1] = xy[1];
            m.positions[k][2] = 1;
            reference[k] = sv(0, 0, 0.5f, 0, 0, 0);
            reference[k].x = xy[0];
            reference[k].y = xy[1];
        }
        m.triangles[0][0] = 0;
        m.triangles[0][1] = 1;
        m.triangles[0][2] = 2;
        const r3d_lit_mesh_t mesh = screen_mesh(&m, 3, 1);
        draw_screen_mesh(&mesh, H / 2 + 1);
        int filled = 0;
        for (int y = 0; y < H; y++) {
            for (int x = 0; x < W; x++) {
                bool inside;
                if (robustly(reference, x, y, &inside)) {
                    TEST_ASSERT_EQUAL_MESSAGE(inside, depth[(y * W) + x] != 0,
                                              "a far-cornered triangle's pixel is wrong");
                }
                filled += depth[(y * W) + x] != 0;
            }
        }
        TEST_ASSERT_GREATER_THAN_INT(0, filled);
    }
}

/* A triangle around the single centre at pixel (x, y), drawn through
 * r3d_pipeline_draw into the window of rows [row0, row1): whether it covered
 * that pixel and wrote its depth. */
static void
draw_around_one_centre(screen_mesh_t* m, int x, int y, int row0, int row1) {
    const int cx = (x * R3D_SUBPIXEL) + (R3D_SUBPIXEL / 2);
    const int cy = (y * R3D_SUBPIXEL) + (R3D_SUBPIXEL / 2);
    const int16_t corners[3][2] = {{(int16_t)(cx - 3), (int16_t)(cy - 3)},
                                   {(int16_t)(cx + 4), (int16_t)(cy - 3)},
                                   {(int16_t)cx, (int16_t)(cy + 4)}};
    for (int k = 0; k < 3; k++) {
        m->positions[k][0] = corners[k][0];
        m->positions[k][1] = corners[k][1];
        m->positions[k][2] = 1;
        m->triangles[0][k] = (uint16_t)k;
    }
    const r3d_lit_mesh_t mesh = screen_mesh(m, 3, 1);
    const r3d_lens_t lens = r3d_pixel_lens(W, H);
    const uint16_t visible[1] = {0};
    r3d_pipeline_vertex_t cs[3];
    r3d_pipeline_rows_t rows[1];
    r3d_pipeline_transform(&mesh, &lens, visible, 1, cs, rows, false);
    (void)fixture();
    const r3d_span_target_t window = fixture_rows(row0, row1);
    r3d_pipeline_draw(&mesh, &lens, visible, 1, cs, rows, &window, pipeline_work());
    TEST_ASSERT_EQUAL_INT_MESSAGE(1, covered(), "a one-centre triangle at a window edge was dropped");
    TEST_ASSERT_NOT_EQUAL(0, depth[(y * W) + x]);
}

/* A triangle around a single centre at each edge of a window: the cull that
 * drops triangles holding no centre keeps it. */
static void
test_a_triangle_whose_only_centre_is_at_a_window_edge_is_drawn(void) {
    enum { row0 = 10, row1 = 30 };

    suite_set_test_cleanup(release_fixture);
    screen_mesh_t* const mesh_data = window_edge_mesh = malloc(sizeof(*mesh_data));
    TEST_ASSERT_NOT_NULL(mesh_data);
    static const int spots[4][2] = {{0, 15}, {W - 1, 15}, {20, row0}, {20, row1 - 1}};
    for (int i = 0; i < 4; i++) {
        draw_around_one_centre(mesh_data, spots[i][0], spots[i][1], row0, row1);
    }
}

/* A slanted quad, its corners at these pixels and depths in ticks, as one
 * cluster of two triangles, transformed with its rows. */
static const float SLANTED_QUAD[4][3] = {{8.25f, 6.5f, 2}, {56.5f, 8.75f, 3}, {54.0f, 40.25f, 4}, {6.75f, 42.0f, 2}};

static r3d_lit_mesh_t
slanted_quad(screen_mesh_t* m, r3d_pipeline_vertex_t cs[4], r3d_pipeline_rows_t* rows) {
    static const uint16_t corners[2][3] = {{0, 2, 1}, {0, 3, 2}};
    for (int k = 0; k < 4; k++) {
        const float z = SLANTED_QUAD[k][2];
        m->positions[k][0] = (int16_t)(SLANTED_QUAD[k][0] * R3D_SUBPIXEL * z);
        m->positions[k][1] = (int16_t)(SLANTED_QUAD[k][1] * R3D_SUBPIXEL * z);
        m->positions[k][2] = (int16_t)z;
    }
    memcpy(m->triangles, corners, sizeof corners);
    const r3d_lit_mesh_t mesh = screen_mesh(m, 4, 2);
    const r3d_lens_t lens = r3d_pixel_lens(W, H);
    const uint16_t visible[1] = {0};
    r3d_pipeline_transform(&mesh, &lens, visible, 1, cs, rows, true);
    return mesh;
}

#if R3D_PATHS
/* A mesh beside a window of columns changes no pixel wherever it is dropped,
 * so the counters tell: with rows its cluster goes no further, without them
 * each of its triangles stops at the first test. */
static void
test_a_mesh_beside_a_window_is_dropped_before_its_fill(void) {
    /* Every column; then right of the quad, so it lies on the left; then left of it. */
    static const int windows[][2] = {{0, W}, {58, W}, {0, 6}};
    screen_mesh_t m;
    r3d_pipeline_vertex_t cs[4];
    r3d_pipeline_rows_t rows;
    const r3d_lit_mesh_t mesh = slanted_quad(&m, cs, &rows);
    const uint16_t visible[1] = {0};
    const r3d_lens_t lens = r3d_pixel_lens(W, H);
    for (size_t k = 0; k < sizeof windows / sizeof windows[0]; k++) {
        const bool whole = k == 0;
        r3d_span_target_t target = fixture();
        r3d_span_set_columns(&target, windows[k][0], windows[k][1]);
        const uint64_t clusters = r3d_path_hits("draw.clusters_in_window");
        r3d_pipeline_draw(&mesh, &lens, visible, 1, cs, &rows, &target, pipeline_work());
        TEST_ASSERT_EQUAL_UINT64(whole ? 1 : 0, r3d_path_hits("draw.clusters_in_window") - clusters);
        const uint64_t triangles = r3d_path_hits("draw.triangles_in_window");
        r3d_pipeline_draw(&mesh, &lens, visible, 1, cs, NULL, &target, pipeline_work());
        TEST_ASSERT_EQUAL_UINT64(whole ? mesh.triangle_count : 0,
                                 r3d_path_hits("draw.triangles_in_window") - triangles);
        TEST_ASSERT_EQUAL(whole, covered() > 0);
    }
}
#endif

/* Every depth a cluster's fill writes stays at or below the limit its rows carry. */
static void
test_a_cluster_writes_no_depth_nearer_than_its_limit(void) {
    screen_mesh_t m;
    r3d_pipeline_vertex_t cs[4];
    r3d_pipeline_rows_t rows;
    const r3d_lit_mesh_t mesh = slanted_quad(&m, cs, &rows);
    r3d_span_target_t target = fixture();
    target.skip_hidden = true;
    const uint16_t visible[1] = {0};
    const r3d_lens_t lens = r3d_pixel_lens(W, H);
    r3d_pipeline_draw(&mesh, &lens, visible, 1, cs, &rows, &target, pipeline_work());
    int nearest = R3D_DEPTH_EMPTY;
    for (int i = 0; i < W * H; i++) {
        nearest = depth[i] > nearest ? depth[i] : nearest;
    }
    TEST_ASSERT_GREATER_THAN_INT(R3D_DEPTH_EMPTY, nearest);
    TEST_ASSERT_LESS_OR_EQUAL_INT(rows.depth, nearest);
}

/* Over depth nearer than its limit at every pixel of its box, a cluster is
 * hidden and its draw changes nothing; one pixel at the limit, where a tag
 * writer would match its depth, keeps it. Pixels outside its box do not count. */
static void
test_a_cluster_behind_drawn_depth_is_hidden_and_draws_nothing(void) {
    screen_mesh_t m;
    r3d_pipeline_vertex_t cs[4];
    r3d_pipeline_rows_t rows;
    const r3d_lit_mesh_t mesh = slanted_quad(&m, cs, &rows);
    const r3d_span_target_t target = fixture();
    for (int i = 0; i < W * H; i++) {
        depth[i] = (uint16_t)(rows.depth + 1);
    }
    depth[0] = R3D_DEPTH_EMPTY; /* outside the quad's box */
    TEST_ASSERT_TRUE(r3d_pipeline_cluster_hidden(&rows, &target));
    const uint16_t visible[1] = {0};
    const r3d_lens_t lens = r3d_pixel_lens(W, H);
    r3d_pipeline_draw(&mesh, &lens, visible, 1, cs, &rows, &target, pipeline_work());
    for (int i = 0; i < W * H; i++) {
        TEST_ASSERT_EQUAL_MESSAGE(0, color[i], "a hidden cluster drew a pixel");
    }

    const int inside = (24 * W) + 32;
    depth[inside] = rows.depth;
    TEST_ASSERT_FALSE(r3d_pipeline_cluster_hidden(&rows, &target));
}

/* A cluster with a vertex behind the near plane has no box to test: never hidden. */
static void
test_an_unbounded_cluster_is_never_hidden(void) {
    screen_mesh_t m;
    r3d_pipeline_vertex_t cs[4];
    r3d_pipeline_rows_t rows;
    const r3d_lit_mesh_t mesh = slanted_quad(&m, cs, &rows);
    m.positions[3][2] = -1; /* behind the near plane */
    const r3d_lens_t lens = r3d_pixel_lens(W, H);
    const uint16_t visible[1] = {0};
    r3d_pipeline_transform(&mesh, &lens, visible, 1, cs, &rows, true);
    TEST_ASSERT_TRUE(rows.unbounded);
    const r3d_span_target_t target = fixture();
    for (int i = 0; i < W * H; i++) {
        depth[i] = R3D_DEPTH_NEAREST;
    }
    TEST_ASSERT_FALSE(r3d_pipeline_cluster_hidden(&rows, &target));
}

/* A target taller than the fixture's, for triangles that run far down. */
static gfx_color_t* tall_color;
static uint16_t* tall_depth;

static void
release_tall(void) {
    release_fixture();
    free(tall_color);
    tall_color = NULL;
    free(tall_depth);
    tall_depth = NULL;
}

/* This sliver saturates its depth step. */
#define SLIVER_BOTTOM_ROW 400
#define SLIVER_NEAR_Z     0.25F
#define SLIVER_FAR_Z      0.125F
#define SLIVER_RIGHT_X    (22.0F + (1.0F / R3D_SUBPIXEL))

/* The uncapped plane reaches R3D_DEPTH_NEAREST at this pixel. */
#define SLIVER_WITNESS_X  21
#define SLIVER_WITNESS_Y  299

/* Over depth one above the triangle's limit everywhere, a capped draw of a
 * sliver changes neither colour nor depth: the same as skipping its cluster. */
static void
test_a_sliver_over_depth_above_its_limit_draws_nothing(void) {
    const int rows = SLIVER_BOTTOM_ROW + 1;
    tall_color = calloc((size_t)W * rows, sizeof(*tall_color));
    tall_depth = malloc(sizeof(*tall_depth) * W * rows);
    suite_set_test_cleanup(release_tall);
    TEST_ASSERT_NOT_NULL(tall_color);
    TEST_ASSERT_NOT_NULL(tall_depth);
    const uint16_t limit = r3d_span_depth_limit(SLIVER_NEAR_Z);
    const uint16_t above = (uint16_t)(limit + 1);
    for (int i = 0; i < W * rows; i++) {
        tall_depth[i] = above;
    }
    const r3d_span_vertex_t v[3] = {sv(20.0F, 0.0F, SLIVER_FAR_Z, 9, 9, 9),
                                    sv(22.0F, (float)SLIVER_BOTTOM_ROW, SLIVER_NEAR_Z, 9, 9, 9),
                                    sv(SLIVER_RIGHT_X, (float)SLIVER_BOTTOM_ROW, SLIVER_FAR_Z, 9, 9, 9)};
    r3d_span_target_t target = r3d_span_target(tall_color, tall_depth, W, 0, rows);
    target.skip_hidden = true;
    r3d_span_capped_triangle(&target, &v[0], &v[1], &v[2], R3D_SPAN_FACE_NONE);
    TEST_ASSERT_EQUAL_HEX16_MESSAGE(above, tall_depth[(SLIVER_WITNESS_Y * W) + SLIVER_WITNESS_X],
                                    "the sliver wrote depth past its limit");
    TEST_ASSERT_EACH_EQUAL_HEX16_MESSAGE(above, tall_depth, W * rows, "the sliver changed a depth");
    for (int i = 0; i < W * rows; i++) {
        TEST_ASSERT_EQUAL_HEX16_MESSAGE(0, native_of(tall_color[i]), "the sliver coloured a pixel");
    }
    const r3d_pipeline_rows_t carried = {.x0 = (int16_t)(20 * R3D_SUBPIXEL),
                                         .y0 = 0,
                                         .x1 = (int16_t)v[2].x,
                                         .y1 = (int16_t)(SLIVER_BOTTOM_ROW * R3D_SUBPIXEL),
                                         .depth = limit};
    TEST_ASSERT_TRUE(r3d_pipeline_cluster_hidden(&carried, &target));
}

/* The hidden test's box: a cluster spanning these subpixels holds the pixel
 * columns and rows below. */
#define EDGE_FIRST_COL 10
#define EDGE_END_COL   20
#define EDGE_FIRST_ROW 5
#define EDGE_END_ROW   15

static r3d_pipeline_rows_t
edge_rows(void) {
    return (r3d_pipeline_rows_t){.x0 = (int16_t)(EDGE_FIRST_COL * R3D_SUBPIXEL),
                                 .y0 = (int16_t)(EDGE_FIRST_ROW * R3D_SUBPIXEL),
                                 .x1 = (int16_t)(EDGE_END_COL * R3D_SUBPIXEL),
                                 .y1 = (int16_t)(EDGE_END_ROW * R3D_SUBPIXEL),
                                 .depth = 1000};
}

/* Whether the cluster is hidden with every pixel of the target nearer than
 * its limit but one that is not, at (x, y). */
static bool
hidden_but_for(const r3d_pipeline_rows_t* rows, const r3d_span_target_t* target, int x, int y) {
    const uint16_t nearer = (uint16_t)(rows->depth + 1);
    for (int i = 0; i < W * H; i++) {
        depth[i] = nearer;
    }
    depth[(y * W) + x] = rows->depth;
    return r3d_pipeline_cluster_hidden(rows, target);
}

/* A not-nearer pixel in any outermost row or column of the box keeps the
 * cluster; the same pixel one step outside does not count. */
static void
test_a_not_nearer_pixel_on_the_box_edge_keeps_the_cluster_and_just_outside_does_not(void) {
    const r3d_pipeline_rows_t rows = edge_rows();
    const r3d_span_target_t target = fixture();
    for (int y = EDGE_FIRST_ROW - 1; y <= EDGE_END_ROW; y++) {
        for (int x = EDGE_FIRST_COL - 1; x <= EDGE_END_COL; x++) {
            const bool inside = x >= EDGE_FIRST_COL && x < EDGE_END_COL && y >= EDGE_FIRST_ROW && y < EDGE_END_ROW;
            const bool hidden = hidden_but_for(&rows, &target, x, y);
            char message[64];
            snprintf(message, sizeof message, "pixel (%d, %d) %s the box", x, y, inside ? "in" : "outside");
            TEST_ASSERT_EQUAL_MESSAGE(!inside, hidden, message);
        }
    }
    TEST_ASSERT_FALSE(hidden_but_for(&rows, &target, EDGE_FIRST_COL, EDGE_FIRST_ROW));
    depth[(EDGE_FIRST_ROW * W) + EDGE_FIRST_COL] = R3D_DEPTH_EMPTY;
    TEST_ASSERT_FALSE(r3d_pipeline_cluster_hidden(&rows, &target));
}

/* A window of rows narrower than the cluster tests only its own rows of the
 * box: a not-nearer pixel in the box's rows outside the window is not seen. */
#define EDGE_WINDOW_FIRST_ROW 8
#define EDGE_WINDOW_END_ROW   12

static void
test_a_row_window_narrower_than_the_cluster_tests_the_clipped_box(void) {
    const r3d_pipeline_rows_t rows = edge_rows();
    (void)fixture();
    const r3d_span_target_t window = fixture_rows(EDGE_WINDOW_FIRST_ROW, EDGE_WINDOW_END_ROW);
    const int column = (EDGE_FIRST_COL + EDGE_END_COL) / 2;
    for (int y = EDGE_FIRST_ROW; y < EDGE_END_ROW; y++) {
        const bool in_window = y >= EDGE_WINDOW_FIRST_ROW && y < EDGE_WINDOW_END_ROW;
        char message[64];
        snprintf(message, sizeof message, "row %d, %s the window", y, in_window ? "in" : "outside");
        TEST_ASSERT_EQUAL_MESSAGE(!in_window, hidden_but_for(&rows, &window, column, y), message);
    }
    TEST_ASSERT_FALSE(hidden_but_for(&rows, &window, EDGE_FIRST_COL, EDGE_WINDOW_FIRST_ROW));
    TEST_ASSERT_FALSE(hidden_but_for(&rows, &window, EDGE_END_COL - 1, EDGE_WINDOW_END_ROW - 1));
    TEST_ASSERT_TRUE(hidden_but_for(&rows, &window, EDGE_FIRST_COL - 1, EDGE_WINDOW_FIRST_ROW));
    TEST_ASSERT_TRUE(hidden_but_for(&rows, &window, EDGE_END_COL, EDGE_WINDOW_END_ROW - 1));
}

/* Triangles as large as the span's range allows, every depth a capped fill
 * writes at or below the limit of their nearest vertex, which saturates at the
 * nearest depth for an inverse depth of one. Every other one is a sliver
 * running the range's length across the window, its far end a few subpixels
 * wide: the shape whose plane the float set-up carries furthest. */
#define LARGE_TRIANGLES   600
#define LARGE_SEED        0x2545F491u
#define SLIVER_WIDTH_MAX  3
#define NEAREST_EVERY     3
#define INVERSE_DEPTH_MAX 1000

static int32_t
random_within(uint32_t* state, int32_t lo, int32_t hi) {
    return lo + (int32_t)(next_random(state) % (uint32_t)(hi - lo + 1));
}

static void
large_triangle(uint32_t* state, int n, r3d_span_vertex_t v[3]) {
    const int32_t reach = R3D_SPAN_RANGE - 1;
    const int32_t window_x = W * R3D_SUBPIXEL;
    for (int k = 0; k < 3; k++) {
        v[k] = (r3d_span_vertex_t){random_within(state, -reach, reach),
                                   random_within(state, -reach, reach),
                                   (float)random_within(state, 1, INVERSE_DEPTH_MAX) / (float)INVERSE_DEPTH_MAX,
                                   9,
                                   9,
                                   9};
    }
    if (n % 2 == 1) {
        v[0].x = random_within(state, 0, window_x);
        v[0].y = -reach;
        v[1].x = random_within(state, 0, window_x);
        v[1].y = reach;
        v[2].x = v[1].x + random_within(state, 1, SLIVER_WIDTH_MAX);
        v[2].y = reach;
    }
    if (n % NEAREST_EVERY == 0) {
        v[n % 3].z = 1.0F;
    }
}

static void
test_large_steep_triangles_write_no_depth_past_their_limit(void) {
    uint32_t state = LARGE_SEED;
    int written = 0;
    int saturated = 0;
    for (int n = 0; n < LARGE_TRIANGLES; n++) {
        r3d_span_vertex_t v[3];
        large_triangle(&state, n, v);
        const uint16_t limit = r3d_span_depth_limit(fmaxf(v[0].z, fmaxf(v[1].z, v[2].z)));
        saturated += limit == R3D_DEPTH_NEAREST;
        const int row0 = random_within(&state, 0, H / 2);
        (void)fixture();
        r3d_span_target_t window = fixture_rows(row0, row0 + (H / 2));
        window.skip_hidden = true;
        r3d_span_capped_triangle(&window, &v[0], &v[1], &v[2], R3D_SPAN_FACE_NONE);
        r3d_span_capped_triangle(&window, &v[0], &v[2], &v[1], R3D_SPAN_FACE_NONE);
        for (int i = 0; i < W * H; i++) {
            TEST_ASSERT_LESS_OR_EQUAL_UINT16_MESSAGE(limit, depth[i], "a fill wrote depth past its limit");
            written += depth[i] != R3D_DEPTH_EMPTY;
        }
    }
    TEST_ASSERT_GREATER_THAN_INT(0, written);
    TEST_ASSERT_GREATER_THAN_INT(0, saturated);
}

/* A fan whose outer corners sit just inside and just past the fast path's
 * reach, so rebuilt, clipped triangles share edges across the screen with
 * fast ones: each drawn alone, together they fill every pixel once. */
static void
test_rebuilt_and_fast_triangles_sharing_edges_fill_every_pixel_once(void) {
    static const float radius[8] = {900.0f, 950.0f, 1500.0f, 980.0f, 991.9f, 992.1f, 1900.0f, 991.0f};
    screen_mesh_t m;
    const int centre_x = 32 * R3D_SUBPIXEL + 5;
    const int centre_y = 24 * R3D_SUBPIXEL + 3;
    m.positions[8][0] = (int16_t)centre_x;
    m.positions[8][1] = (int16_t)centre_y;
    m.positions[8][2] = 1;
    for (int k = 0; k < 8; k++) {
        const float angle = 0.785398f * (float)k + 0.3f;
        m.positions[k][0] = (int16_t)((float)centre_x + (radius[k] * (float)R3D_SUBPIXEL * cosf(angle)));
        m.positions[k][1] = (int16_t)((float)centre_y + (radius[k] * (float)R3D_SUBPIXEL * sinf(angle)));
        m.positions[k][2] = 1;
        m.triangles[k][0] = 8;
        m.triangles[k][1] = (uint16_t)k;
        m.triangles[k][2] = (uint16_t)((k + 1) % 8);
    }
    r3d_lit_mesh_t mesh = screen_mesh(&m, 9, 8);
    uint8_t* hits = calloc(W * H, 1);
    TEST_ASSERT_NOT_NULL(hits);
    for (int k = 0; k < 8; k++) {
        m.cluster.triangle_first = (uint16_t)k;
        m.cluster.triangle_count = 1;
        draw_screen_mesh(&mesh, H / 2);
        for (int p = 0; p < W * H; p++) {
            hits[p] += depth[p] != 0;
        }
    }
    for (int p = 0; p < W * H; p++) {
        TEST_ASSERT_EQUAL_UINT8_MESSAGE(1, hits[p], "a pixel was missed or filled twice along a shared edge");
    }
    free(hits);
}

/* Camera and pipeline */

static const int16_t quad_positions[][3] = {{-100, -100, 0}, {100, -100, 0}, {100, 100, 0}, {-100, 100, 0}};
static const uint16_t quad_front[][3] = {{0, 1, 2}, {0, 2, 3}};
static const uint16_t quad_back[][3] = {{0, 2, 1}, {0, 3, 2}};

static const r3d_lit_node_t quad_node = {{{-100, -100, 0}, {100, 100, 0}}, 0, 1, true};

/* A mesh lit by its vertices, or by `face_colors` alone when given. */
static r3d_lit_mesh_t
quad_mesh(const uint16_t (*triangles)[3], bool double_sided, const uint16_t* face_colors, r3d_lit_cluster_t* cluster) {
    *cluster = (r3d_lit_cluster_t){0, 4, 0, 2, {{-100, -100, 0}, {100, 100, 0}}, double_sided, 0, 0};
    return r3d_quad_mesh(quad_positions, triangles, face_colors, cluster, &quad_node);
}

static int
draw_quad_mesh(const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, const r3d_span_target_t* target) {
    uint16_t visible[1];
    const int count = r3d_pipeline_cull(mesh, lens, NULL, visible, pipeline_work(), NULL);
    r3d_pipeline_vertex_t cs[4];
    r3d_pipeline_transform(mesh, lens, visible, count, cs, NULL, false);
    r3d_pipeline_draw(mesh, lens, visible, count, cs, NULL, target, pipeline_work());
    return count;
}

/* The quad faces +z; this camera stands on +z looking back at it. */
static int
draw_quad_with(const uint16_t (*triangles)[3], bool double_sided, const uint16_t* face_colors) {
    r3d_lit_cluster_t cluster;
    const r3d_lit_mesh_t mesh = quad_mesh(triangles, double_sided, face_colors, &cluster);
    r3d_lens_t lens;
    const render_view_t frame_view =
        render_view_fixture_at(&(fixture_camera_t){{0, 0, -400}, {0, 0, 1}, 0.5f, 1.0f}, (viewport_t){W, H, 0});
    r3d_lens_init(&lens, &frame_view, 1);
    const r3d_span_target_t t = fixture();
    (void)draw_quad_mesh(&mesh, &lens, &t);
    return covered();
}

static int
draw_quad(const uint16_t (*triangles)[3], bool double_sided) {
    return draw_quad_with(triangles, double_sided, NULL);
}

/* 200 units across at 400 away, 48 pixels per unit of tangent: 24 pixels
 * square about the centre. */
static void
test_a_counter_clockwise_face_toward_the_camera_is_drawn(void) {
    TEST_ASSERT_EQUAL_INT(24 * 24, draw_quad(quad_front, false));
    for (int y = 12; y < 36; y++) {
        for (int x = 20; x < 44; x++) {
            TEST_ASSERT_NOT_EQUAL(0, depth[y * W + x]);
        }
    }
}

/* The 24-pixel square, framed for the full W by H and rendered at half the
 * width: half as many columns, the same rows, and still centred. */
static void
test_a_lens_fitted_to_half_the_width_keeps_the_view(void) {
    r3d_lit_cluster_t cluster;
    r3d_lit_mesh_t* mesh = suite_test_calloc(1, sizeof *mesh);
    *mesh = quad_mesh(quad_front, false, NULL, &cluster);
    r3d_lens_t lens;
    const render_view_t frame_view =
        render_view_fixture_at(&(fixture_camera_t){{0, 0, -400}, {0, 0, 1}, 0.5f, 1.0f}, (viewport_t){W, H, 0});
    r3d_lens_init(&lens, &frame_view, 1);
    r3d_lens_fit(&lens, W / 2, H);
    (void)fixture();
    const r3d_span_target_t t = r3d_span_target(color, depth, W / 2, 0, H);
    (void)draw_quad_mesh(mesh, &lens, &t);
    TEST_ASSERT_EQUAL_INT(12 * 24, covered());
    for (int y = 12; y < 36; y++) {
        for (int x = 10; x < 22; x++) {
            TEST_ASSERT_NOT_EQUAL(0, depth[(y * (W / 2)) + x]);
        }
    }
}

static void
test_a_face_turned_away_is_culled_unless_double_sided(void) {
    TEST_ASSERT_EQUAL_INT(0, draw_quad(quad_back, false));
    TEST_ASSERT_EQUAL_INT(draw_quad(quad_front, false), draw_quad(quad_back, true));
}

static void
test_a_cluster_behind_the_camera_is_culled(void) {
    r3d_lit_cluster_t cluster;
    const r3d_lit_mesh_t mesh = quad_mesh(quad_front, false, NULL, &cluster);
    r3d_lens_t lens;
    const render_view_t frame_view =
        render_view_fixture_at(&(fixture_camera_t){{0, 0, -400}, {0, 0, -1}, 0.5f, 1.0f}, (viewport_t){W, H, 0});
    r3d_lens_init(&lens, &frame_view, 1);
    uint16_t visible[1];
    TEST_ASSERT_EQUAL_INT(0, r3d_pipeline_cull(&mesh, &lens, NULL, visible, pipeline_work(), NULL));
}

/* A floor running from behind the camera to far ahead, seen from above it
 * with its near half behind the near plane. */
static void
draw_floor(const uint16_t* face_colors) {
    static const int16_t floor_positions[][3] = {
        {-1000, 0, -1000}, {1000, 0, -1000}, {1000, 0, 3000}, {-1000, 0, 3000}};
    r3d_lit_cluster_t cluster = {0, 4, 0, 2, {{-1000, 0, -1000}, {1000, 0, 3000}}, false, 0, 0};
    static const r3d_lit_node_t floor_node = {{{-1000, 0, -1000}, {1000, 0, 3000}}, 0, 1, true};
    const r3d_lit_mesh_t mesh = r3d_quad_mesh(floor_positions, NULL, face_colors, &cluster, &floor_node);

    r3d_lens_t lens;
    const render_view_t frame_view =
        render_view_fixture_at(&(fixture_camera_t){{0, 50, 0}, {0, 0, 1}, 0.5f, 1.0f}, (viewport_t){W, H, 0});
    r3d_lens_init(&lens, &frame_view, 1);
    const r3d_span_target_t t = fixture();
    TEST_ASSERT_EQUAL_INT(1, draw_quad_mesh(&mesh, &lens, &t));
}

/* The near clip keeps the part in front and nothing lands above the horizon row. */
static void
test_a_floor_crossing_the_near_plane_draws_only_below_the_horizon(void) {
    draw_floor(NULL);
    for (int y = 0; y < H / 2; y++) {
        for (int x = 0; x < W; x++) {
            TEST_ASSERT_EQUAL_UINT16(0, depth[y * W + x]);
        }
    }
    /* The floor's far edge sits at row 24.8 and it is wider than the view
     * from row 26 down. */
    for (int y = 26; y < H; y++) {
        for (int x = 0; x < W; x++) {
            TEST_ASSERT_NOT_EQUAL_MESSAGE(0, depth[y * W + x], "a pixel of the floor was missed");
        }
    }
}

static void
expect_only_these_two_colours(uint16_t first, uint16_t second, int* first_count, int* second_count) {
    *first_count = *second_count = 0;
    for (int i = 0; i < W * H; i++) {
        if (depth[i] == 0) {
            continue;
        }
        TEST_ASSERT_TRUE_MESSAGE(color[i] == first || color[i] == second, "a pixel took a colour no face carries");
        *first_count += color[i] == first;
        *second_count += color[i] == second;
    }
}

static void
test_a_mesh_with_face_colours_draws_each_triangle_in_its_own(void) {
    static const uint16_t faces[2] = {RGB565BE(0x2040E0), RGB565BE(0xE0A020)};
    TEST_ASSERT_EQUAL_INT(24 * 24, draw_quad_with(quad_front, false, faces));
    int first, second;
    expect_only_these_two_colours(faces[0], faces[1], &first, &second);
    TEST_ASSERT_GREATER_THAN_INT(0, first);
    TEST_ASSERT_GREATER_THAN_INT(0, second);
    TEST_ASSERT_EQUAL_INT(24 * 24, first + second);
}

static void
test_face_colours_survive_a_triangle_clipped_by_the_near_plane(void) {
    static const uint16_t faces[2] = {RGB565BE(0x2040E0), RGB565BE(0xE0A020)};
    draw_floor(faces);
    int first, second;
    expect_only_these_two_colours(faces[0], faces[1], &first, &second);
    TEST_ASSERT_GREATER_THAN_INT(0, first);
    TEST_ASSERT_GREATER_THAN_INT(0, second);
    for (int y = 26; y < H; y++) {
        for (int x = 0; x < W; x++) {
            TEST_ASSERT_NOT_EQUAL_MESSAGE(0, depth[y * W + x], "a pixel of the floor was missed");
        }
    }
}

/* A point up and to the right of the view axis lands up and to the right in
 * the upright picture, whichever way the panel is turned. */
static void
test_a_point_up_and_right_lands_up_and_right_in_every_quarter(void) {
    for (int quarter = 0; quarter < 4; quarter++) {
        const viewport_t viewport = {W, H, quarter};
        r3d_lens_t lens;
        const render_view_t frame_view =
            render_view_fixture_at(&(fixture_camera_t){{0, 0, 0}, {0, 0, 1}, 0.5f, 1.0f}, viewport);
        r3d_lens_init(&lens, &frame_view, 1);
        const vec2f_t screen = projectf_screen(&lens.project, mat4f_apply(&lens.m, (vec3f_t){30.0F, 20.0F, 100.0F}));
        const vec2i_t upright =
            viewport_physical_to_upright(viewport, (vec2i_t){(int)floorf(screen.x), (int)floorf(screen.y)});

        /* The lens fits the shorter upright axis: tan = 0.5 spans half of it. */
        const int upright_width = (quarter & 1) ? H : W, upright_height = (quarter & 1) ? W : H;
        const float per_unit = (float)(W < H ? W : H) / (2.0f * 0.5f) / 100.0f;
        TEST_ASSERT_INT_WITHIN(1, (int)((float)upright_width / 2.0f + 30.0f * per_unit), upright.x);
        TEST_ASSERT_INT_WITHIN(1, (int)((float)upright_height / 2.0f - 20.0f * per_unit), upright.y);
    }
}

/* A small mesh assembled in a test, one cluster per part, every cluster
 * under a single leaf. */
#define PARTS_MAX 12

typedef struct {
    int16_t positions[PARTS_MAX * 4][3];
    uint8_t colors[PARTS_MAX * 4][3];
    uint16_t triangles[PARTS_MAX * 2][3];
    r3d_lit_cluster_t clusters[PARTS_MAX];
    r3d_lit_node_t node;
    r3d_lit_mesh_t mesh;
} parts_t;

static parts_t* shared_parts;
static parts_t* other_parts; /* a second mesh, for a test of two */

/* The mesh buffer `held` points at, taken on first use. */
static parts_t*
parts_buffer(parts_t** held) {
    if (*held == NULL) {
        *held = malloc(sizeof(**held));
    }
    TEST_ASSERT_NOT_NULL(*held);
    suite_set_test_cleanup(release_fixture);
    return *held;
}

static void
parts_begin(parts_t* p) {
    memset(p, 0, sizeof *p);
    p->mesh = (r3d_lit_mesh_t){.positions = p->positions,
                               .colors = p->colors,
                               .triangles = p->triangles,
                               .clusters = p->clusters,
                               .nodes = &p->node,
                               .node_count = 1,
                               .position_scale = 1};
}

/* A fan of n = 3 or 4 corners in engine coordinates. */
static void
parts_add(parts_t* p, const int16_t corners[][3], int n, const uint8_t rgb[][3], bool double_sided) {
    r3d_lit_mesh_t* m = &p->mesh;
    TEST_ASSERT_TRUE(m->cluster_count < PARTS_MAX && (n == 3 || n == 4));
    const uint16_t first = (uint16_t)m->vertex_count;
    r3d_lit_cluster_t* c = &p->clusters[m->cluster_count++];
    *c = (r3d_lit_cluster_t){
        first, (uint16_t)n, (uint16_t)m->triangle_count, (uint16_t)(n - 2), box3s_empty(), double_sided, 0, 0};
    for (int i = 0; i < n; i++) {
        memcpy(p->positions[first + i], corners[i], sizeof p->positions[0]);
        memcpy(p->colors[first + i], rgb[i], sizeof p->colors[0]);
        c->bounds = box3s_extend(c->bounds, vec3s_from_array(corners[i]));
    }
    for (int t = 0; t < n - 2; t++) {
        uint16_t* tri = p->triangles[m->triangle_count++];
        tri[0] = first;
        tri[1] = (uint16_t)(first + t + 1);
        tri[2] = (uint16_t)(first + t + 2);
    }
    m->vertex_count += n;

    p->node = (r3d_lit_node_t){box3s_empty(), 0, (uint8_t)m->cluster_count, true};
    for (int i = 0; i < m->cluster_count; i++) {
        p->node.bounds = box3s_union(p->node.bounds, p->clusters[i].bounds);
    }
}

/* A rectangle in the plane z, facing +z. */
static void
parts_add_rect(parts_t* p, int x0, int y0, int x1, int y1, int z, uint8_t shade) {
    const int16_t corners[4][3] = {{(int16_t)x0, (int16_t)y0, (int16_t)z},
                                   {(int16_t)x1, (int16_t)y0, (int16_t)z},
                                   {(int16_t)x1, (int16_t)y1, (int16_t)z},
                                   {(int16_t)x0, (int16_t)y1, (int16_t)z}};
    const uint8_t rgb[4][3] = {{shade, 40, 200}, {shade, 90, 150}, {shade, 140, 100}, {shade, 190, 50}};
    parts_add(p, corners, 4, rgb, false);
}

static fixture_camera_t
camera_down_plus_z(float eye_y, float eye_z, float near_z) {
    return (fixture_camera_t){{0, eye_y, eye_z}, {0, 0, 1}, 0.5f, near_z};
}

/* The lens raster_draw() makes of camera_down_plus_z() for a W by H
 * raster of a mesh at position scale 1. */
static r3d_lens_t
look_down_plus_z(float eye_y, float eye_z, float near_z) {
    const fixture_camera_t camera = camera_down_plus_z(eye_y, eye_z, near_z);
    r3d_lens_t lens;
    const render_view_t frame_view = render_view_fixture_at(&camera, (viewport_t){W, H, 0});
    r3d_lens_init(&lens, &frame_view, 1);
    return lens;
}

/* Cull, transform and draw every cluster into `t`; with `use_rows`, the
 * draw skips clusters by their rows. */
static void
draw_parts(const parts_t* p, const r3d_lens_t* lens, const r3d_span_target_t* t, bool use_rows) {
    uint16_t* visible = malloc(sizeof(*visible) * PARTS_MAX);
    r3d_pipeline_vertex_t* cs = malloc(sizeof(*cs) * PARTS_MAX * 4);
    r3d_pipeline_rows_t* rows = malloc(sizeof(*rows) * PARTS_MAX);
    TEST_ASSERT_NOT_NULL(visible);
    TEST_ASSERT_NOT_NULL(cs);
    TEST_ASSERT_NOT_NULL(rows);
    const int count = r3d_pipeline_cull(&p->mesh, lens, NULL, visible, pipeline_work(), NULL);
    r3d_pipeline_transform(&p->mesh, lens, visible, count, cs, use_rows ? rows : NULL, false);
    r3d_pipeline_draw(&p->mesh, lens, visible, count, cs, use_rows ? rows : NULL, t, pipeline_work());
    free(rows);
    free(cs);
    free(visible);
}

/* One corner 50 away, in front of the camera but behind a near plane at
 * 100; the other two 300 away. The near plane cuts the triangle into a
 * quad whose corners are all on screen. */
static const int16_t cut_corners[3][3] = {{0, 60, 50}, {-80, -40, 300}, {80, -40, 300}};
static const int16_t cut_corners_reversed[3][3] = {{0, 60, 50}, {80, -40, 300}, {-80, -40, 300}};
static const uint8_t cut_colors[3][3] = {{0, 128, 128}, {255, 128, 128}, {255, 128, 128}};

static int
draw_cut(const int16_t corners[3][3], bool double_sided) {
    parts_t* const p = parts_buffer(&shared_parts);
    parts_begin(p);
    parts_add(p, corners, 3, cut_colors, double_sided);
    const r3d_lens_t lens = look_down_plus_z(0, 0, 100.0f);
    const r3d_span_target_t t = fixture();
    draw_parts(p, &lens, &t, false);
    return covered();
}

/* The cut corners land at (24.32, 4.8) and (39.68, 4.8), the far ones at
 * (19.2, 30.4) and (44.8, 30.4): a trapezoid of 524 pixels. */
static void
test_a_triangle_cut_by_the_near_plane_draws_the_whole_quad_left_in_front(void) {
    TEST_ASSERT_INT_WITHIN(21, 524, draw_cut(cut_corners, false));
}

/* Where the plane cuts, the colour is a fifth of the way from the near
 * corner's to the far ones': red 51 there, rising to 255 at the far edge. */
static void
test_colour_along_the_near_cut_is_interpolated_to_the_cut(void) {
    draw_cut(cut_corners, false);
    int first_row = -1;
    for (int i = 0; i < W * H && first_row < 0; i++) {
        first_row = depth[i] != 0 ? i / W : -1;
    }
    TEST_ASSERT_TRUE(first_row >= 0);
    for (int x = 0; x < W; x++) {
        const int i = first_row * W + x;
        if (depth[i] != 0) {
            const uint16_t native = native_of(color[i]);
            TEST_ASSERT_INT_WITHIN_MESSAGE(2, 51 >> 3, native >> 11, "the cut edge does not carry the cut's colour");
        }
    }
}

static void
test_a_double_sided_triangle_cut_by_the_near_plane_draws_from_behind(void) {
    const int front = draw_cut(cut_corners, false);
    TEST_ASSERT_EQUAL_INT(0, draw_cut(cut_corners_reversed, false));
    TEST_ASSERT_EQUAL_INT(front, draw_cut(cut_corners_reversed, true));
}

/* The native colour at the centre of the quad draw_quad_with() frames, `mesh`
 * drawn there. */
static uint16_t
quad_centre_colour(const r3d_lit_mesh_t* mesh) {
    r3d_lens_t lens;
    const render_view_t frame_view =
        render_view_fixture_at(&(fixture_camera_t){{0, 0, -400}, {0, 0, 1}, 0.5f, 1.0f}, (viewport_t){W, H, 0});
    r3d_lens_init(&lens, &frame_view, 1);
    const r3d_span_target_t t = fixture();
    (void)draw_quad_mesh(mesh, &lens, &t);
    TEST_ASSERT_NOT_EQUAL(0, depth[((H / 2) * W) + (W / 2)]);
    return native_of(color[((H / 2) * W) + (W / 2)]);
}

static const uint8_t quad_green[4][3] = {{0, 255, 0}, {0, 255, 0}, {0, 255, 0}, {0, 255, 0}};

/* Seen from behind, a double-sided cluster shows its back colours, and from
 * in front its front ones; without back colours it shows the front ones both
 * ways. */
static void
test_a_double_sided_face_seen_from_behind_shows_its_back_colours(void) {
    r3d_lit_cluster_t cluster;
    r3d_lit_mesh_t green = quad_mesh(quad_front, false, NULL, &cluster);
    green.colors = quad_green;
    const uint16_t want_back = quad_centre_colour(&green);
    r3d_lit_mesh_t mesh = quad_mesh(quad_front, true, NULL, &cluster);
    const uint16_t want_front = quad_centre_colour(&mesh);
    TEST_ASSERT_NOT_EQUAL(want_front, want_back);
    mesh.triangles = quad_back;
    TEST_ASSERT_EQUAL_HEX16(want_front, quad_centre_colour(&mesh));
    mesh.back_colors = quad_green;
    mesh.back_count = 4;
    TEST_ASSERT_EQUAL_HEX16(want_back, quad_centre_colour(&mesh));
    mesh.triangles = quad_front;
    TEST_ASSERT_EQUAL_HEX16(want_front, quad_centre_colour(&mesh));
}

/* A flat mesh's double-sided cluster seen from behind fills with its back
 * face colours. */
static void
test_a_double_sided_flat_face_seen_from_behind_fills_with_its_back_face_colours(void) {
    const uint16_t red[2] = {RGB565BE(0xFF0000), RGB565BE(0xFF0000)};
    const uint16_t blue[2] = {RGB565BE(0x0000FF), RGB565BE(0x0000FF)};
    r3d_lit_cluster_t cluster;
    const r3d_lit_mesh_t reference = quad_mesh(quad_front, false, blue, &cluster);
    const uint16_t want = quad_centre_colour(&reference);
    r3d_lit_mesh_t mesh = quad_mesh(quad_back, true, red, &cluster);
    mesh.back_face_colors = blue;
    mesh.back_count = 2;
    TEST_ASSERT_EQUAL_HEX16(want, quad_centre_colour(&mesh));
}

/* The near plane's cut learns a triangle's facing only once projected: one
 * seen from behind still fills with its back colours, every pixel. */
static void
test_a_double_sided_triangle_cut_by_the_near_plane_shows_its_back_colours_from_behind(void) {
    static const uint8_t back[3][3] = {{0, 255, 0}, {0, 255, 0}, {0, 255, 0}};
    parts_t* const p = parts_buffer(&shared_parts);
    parts_begin(p);
    parts_add(p, cut_corners, 3, back, false);
    const r3d_lens_t lens = look_down_plus_z(0, 0, 100.0f);
    r3d_span_target_t t = fixture();
    draw_parts(p, &lens, &t, false);
    const int front = covered();
    uint16_t want = 0;
    for (int i = 0; i < W * H && want == 0; i++) {
        want = depth[i] != 0 ? native_of(color[i]) : 0;
    }
    parts_begin(p);
    parts_add(p, cut_corners_reversed, 3, cut_colors, true);
    p->mesh.back_colors = back;
    p->mesh.back_count = 3;
    t = fixture();
    draw_parts(p, &lens, &t, false);
    TEST_ASSERT_EQUAL_INT(front, covered());
    for (int i = 0; i < W * H; i++) {
        if (depth[i] != 0) {
            TEST_ASSERT_EQUAL_HEX16(want, native_of(color[i]));
        }
    }
}

/* Rectangles at several heights over a floor that reaches behind the
 * camera, so one cluster has no bounded rows. */
static void
build_floor_and_rects(parts_t* p) {
    parts_begin(p);
    static const int16_t floor_corners[4][3] = {{-1000, 0, -1000}, {1000, 0, -1000}, {1000, 0, 3000}, {-1000, 0, 3000}};
    static const uint8_t floor_rgb[4][3] = {{200, 200, 200}, {200, 200, 200}, {60, 60, 60}, {60, 60, 60}};
    parts_add(p, floor_corners, 4, floor_rgb, false);
    parts_add_rect(p, -20, 83, 20, 98, 100, 250);
    parts_add_rect(p, -30, 58, 0, 73, 100, 180);
    parts_add_rect(p, 0, 28, 30, 43, 100, 120);
    parts_add_rect(p, -20, 3, 20, 18, 100, 60);
}

static void
test_drawing_a_window_with_cluster_rows_matches_a_full_draw(void) {
    parts_t* const p = parts_buffer(&shared_parts);
    build_floor_and_rects(p);
    const r3d_lens_t lens = look_down_plus_z(50, 0, 1.0f);
    const r3d_span_target_t full = fixture();
    draw_parts(p, &lens, &full, false);

    gfx_color_t* band_color = malloc(sizeof(gfx_color_t) * W * H);
    uint16_t* band_depth = malloc(sizeof(uint16_t) * W * H);
    TEST_ASSERT_NOT_NULL(band_color);
    TEST_ASSERT_NOT_NULL(band_depth);
    static const int windows[][2] = {{0, 8}, {8, 16}, {16, 24}, {24, 32}, {32, 40}, {40, 48}, {5, 13}, {29, 43}};
    for (int w = 0; w < (int)(sizeof windows / sizeof windows[0]); w++) {
        const int row0 = windows[w][0], row1 = windows[w][1];
        memset(band_color, 0, sizeof(gfx_color_t) * W * H);
        memset(band_depth, 0, sizeof(uint16_t) * W * H);
        const r3d_span_target_t band = r3d_span_target(band_color, band_depth, W, row0, row1);
        draw_parts(p, &lens, &band, true);
        TEST_ASSERT_EQUAL_HEX16_ARRAY_MESSAGE(color + row0 * W, band_color, (row1 - row0) * W,
                                              "a window drawn with cluster rows lost something");
    }
    free(band_depth);
    free(band_color);
}

/* Each triangle reaches over one side of the screen; at 100 away a unit is
 * 0.48 pixels. */
static void
test_a_triangle_over_any_side_of_the_screen_is_drawn(void) {
    static const int16_t over[4][3][3] = {
        {{50, 0, 100}, {100, -20, 100}, {100, 20, 100}},
        {{-50, 0, 100}, {-100, 20, 100}, {-100, -20, 100}},
        {{0, 20, 100}, {20, 80, 100}, {-20, 80, 100}},
        {{0, -20, 100}, {-20, -80, 100}, {20, -80, 100}},
    };
    static const int16_t beyond_right[3][3] = {{80, 0, 100}, {120, -20, 100}, {120, 20, 100}};
    static const uint8_t white[3][3] = {{255, 255, 255}, {255, 255, 255}, {255, 255, 255}};
    parts_t* const p = parts_buffer(&shared_parts);
    const r3d_lens_t lens = look_down_plus_z(0, 0, 1.0f);
    for (int side = 0; side < 4; side++) {
        parts_begin(p);
        parts_add(p, over[side], 3, white, true);
        const r3d_span_target_t t = fixture();
        draw_parts(p, &lens, &t, false);
        TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, covered(), "a triangle reaching over a side was dropped");
    }
    parts_begin(p);
    parts_add(p, beyond_right, 3, white, true);
    const r3d_span_target_t t = fixture();
    draw_parts(p, &lens, &t, false);
    TEST_ASSERT_EQUAL_INT(0, covered());
}

/* Frame */

#define SKY RGB565BE(0x80C0F0)

/* A wall on the left half and a stack of small rectangles on the right:
 * the rectangles hold most of the triangles, so as the eye rises the row
 * the two cores split at moves down the picture with them. */
static void
build_wall_and_stack(parts_t* p) {
    parts_begin(p);
    static const int16_t wall[4][3] = {{-1000, -1000, 100}, {0, -1000, 100}, {0, 1000, 100}, {-1000, 1000, 100}};
    static const uint8_t wall_rgb[4][3] = {{250, 20, 20}, {20, 250, 20}, {20, 20, 250}, {200, 200, 20}};
    parts_add(p, wall, 4, wall_rgb, false);
    for (int i = 0; i < 8; i++) {
        const int x = 20 + (i % 2) * 90, y = 100 + i * 12;
        parts_add_rect(p, x, y, x + 60, y + 10, 0, (uint8_t)(30 * i));
    }
}

/* One draw of every visible cluster into a full-height target, upscaled,
 * with the clear colour wherever nothing was drawn. */
static void
reference_frame(const parts_t* p, const r3d_lens_t* lens, gfx_color_t* upscaled) {
    const r3d_span_target_t full = fixture();
    draw_parts(p, lens, &full, false);
    for (int y = 0; y < H; y++) {
        for (int x = 0; x < W; x++) {
            const gfx_color_t c = depth[y * W + x] != 0 ? color[y * W + x] : SKY;
            for (int k = 0; k < 4; k++) {
                upscaled[(2 * y + k / 2) * 2 * W + 2 * x + k % 2] = c;
            }
        }
    }
}

/* A raster's one mesh, as the instance it is. */
#define ONE_MESH(m) .instances = &(const r3d_instance_t){(m), NULL, NULL, NULL, false}, .instance_count = 1

/* The buffers a frame test works in: freed by the cleanup, so a failed
 * assertion leaves nothing behind in the arena. */
static struct {
    raster_t* raster;
    raster_buffers_t* carved;
    void* scratch;
    uint16_t* want;
    uint16_t* destination;
    uint16_t* color; /* copies of what was drawn */
    mat4f_t* models; /* placed copies' model matrices */
    r3d_instance_t* instances;
    uint16_t* depth;
} frame_held;

typedef struct {
    const char* at;
    size_t size;
} span_of_bytes_t;

static void
test_the_frame_workspace_is_aligned(void) {
    const r3d_lit_mesh_t mesh = {.vertex_count = 1, .cluster_count = 1};
    for (int width = 1; width <= 2; width++) {
        for (int height = 1; height <= 2; height++) {
            for (int destination = 0; destination <= 3; destination++) {
                raster_t raster = {ONE_MESH(&mesh), .width = width, .height = height, .destination_width = destination,
                                   .destination_height = destination};
                raster.scratch = malloc(raster_scratch_bytes(&raster));
                TEST_ASSERT_NOT_NULL(raster.scratch);
                const raster_buffers_t b = raster_carve(&raster);
                TEST_ASSERT_EQUAL_UINT32(0, (uintptr_t)b.work[0] % _Alignof(r3d_span_target_t));
                TEST_ASSERT_EQUAL_UINT32(0, (uintptr_t)b.work[1] % _Alignof(r3d_span_target_t));
                TEST_ASSERT_EQUAL_UINT32(0, (uintptr_t)b.draw % _Alignof(r3d_span_target_t));
                free(raster.scratch);
            }
        }
    }
}

static void
test_the_frame_carves_its_scratch_without_overlap(void) {
    parts_t* const p = parts_buffer(&shared_parts);
    build_wall_and_stack(p);
    const r3d_lit_mesh_t empty = {0};
    const r3d_instance_t instances[] = {{&p->mesh, NULL, NULL, NULL, false}, {&empty, NULL, NULL, NULL, false}};
    raster_t* const raster = frame_held.raster = calloc(1, sizeof(*raster));
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_NOT_NULL(raster);
    raster->instances = instances;
    raster->instance_count = sizeof(instances) / sizeof(instances[0]);
    raster->width = W;
    raster->height = H;
    const size_t bytes = raster_scratch_bytes(raster);
    char* scratch = frame_held.scratch = malloc(bytes);
    TEST_ASSERT_NOT_NULL(scratch);
    raster->scratch = scratch;
    raster_buffers_t* const b = frame_held.carved = malloc(sizeof(*b));
    TEST_ASSERT_NOT_NULL(b);
    *b = raster_carve(raster);
    const span_of_bytes_t parts[] = {
        {(const char*)b->cs, sizeof(r3d_pipeline_vertex_t) * (size_t)p->mesh.vertex_count},
        {(const char*)b->rows, sizeof(r3d_pipeline_rows_t) * (size_t)p->mesh.cluster_count},
        {(const char*)b->depth_near, raster_culled_bytes(raster)},
        {(const char*)b->work[0], r3d_pipeline_work_bytes()},
        {(const char*)b->work[1], r3d_pipeline_work_bytes()},
        {(const char*)b->draw, bytes - (size_t)((const char*)b->draw - scratch)},
        {(const char*)gfx_target_color(&b->picture, 0), sizeof(uint16_t) * W * H},
        {(const char*)gfx_target_depth(&b->picture, 0), sizeof(uint16_t) * W * H},
    };
    size_t total = 0;
    for (size_t i = 0; i < sizeof parts / sizeof parts[0]; i++) {
        TEST_ASSERT_TRUE_MESSAGE(parts[i].at >= scratch && parts[i].at + parts[i].size <= scratch + bytes,
                                 "a working array reaches outside the scratch");
        for (size_t j = 0; j < i; j++) {
            TEST_ASSERT_TRUE_MESSAGE(parts[i].at + parts[i].size <= parts[j].at
                                         || parts[j].at + parts[j].size <= parts[i].at,
                                     "two working arrays overlap");
        }
        total += parts[i].size;
    }
    const char* const maps = (const char*)gfx_target_depth(&b->picture, 0) + sizeof(uint16_t) * W * H;
    TEST_ASSERT_TRUE((const char*)b->upscale == maps);
    const size_t padding = (size_t)((const char*)b->work[0] - maps);
    TEST_ASSERT_TRUE(padding < _Alignof(r3d_span_target_t));
    TEST_ASSERT_EQUAL_UINT32((uint32_t)bytes, (uint32_t)(total + padding));
    TEST_ASSERT_EQUAL_UINT32(0, (uintptr_t)gfx_target_color(&b->picture, 0) % 4);
    TEST_ASSERT_EQUAL_UINT32(0, (uintptr_t)gfx_target_depth(&b->picture, 0) % 4);
    /* The census holds its head, every drawn instance's slot and the kept
     * copies, and takes whole cache ways, so the parts after it keep the
     * cache sets they have without it. */
    const raster_lengths_t lengths = raster_lengths(raster);
    const r3d_batch_draw_t* copies = b->copies;
    TEST_ASSERT_TRUE((const char*)b->culled == (const char*)b->depth_near + RASTER_CULLED_AT);
    TEST_ASSERT_TRUE((const char*)copies >= (const char*)(b->culled + lengths.culled));
    TEST_ASSERT_TRUE((const char*)b->order >= (const char*)(copies + lengths.copies));
    TEST_ASSERT_TRUE((const char*)(b->order + lengths.ordered_instances) <= (const char*)b->cs);
    TEST_ASSERT_EQUAL_UINT32(0, (uint32_t)(((const char*)b->cs - (const char*)b->depth_near) % RASTER_CACHE_WAY));
    raster->width /= 2;
    raster->height /= 2;
    const raster_buffers_t smaller = raster_carve(raster);
    TEST_ASSERT_TRUE(b->culled == smaller.culled && b->depth_near == smaller.depth_near && b->copies == smaller.copies
                     && b->order == smaller.order);
}

/* The view and the reference at one eye height, each in a frame of its own
 * that is gone before the draw it serves runs. */
static __attribute__((noinline)) render_view_t*
view_down_plus_z(float eye_height, const raster_t* raster) {
    render_view_t* view = malloc(sizeof *view);
    TEST_ASSERT_NOT_NULL(view);
    const fixture_camera_t camera = camera_down_plus_z(eye_height, -400, 1.0f);
    *view = render_view_fixture(&camera, raster, 0);
    return view;
}

static __attribute__((noinline)) void
reference_down_plus_z(const parts_t* p, float eye_height, gfx_color_t* want) {
    const r3d_lens_t lens = look_down_plus_z(eye_height, -400, 1.0f);
    reference_frame(p, &lens, want);
}

/* One eye height of the two-core frame: drawn over stale pixels, upscaled and
 * checked against one full draw. */
static void
check_two_core_frame_at(const parts_t* p, raster_t* raster, float eye_height, gfx_color_t* upscaled,
                        gfx_color_t* want) {
    render_view_t* view = view_down_plus_z(eye_height, raster);
    for (int i = 0; i < W * H; i++) {
        raster_color(raster)[i] = 0xBEEF;
    }
    raster_draw(raster, view);
    raster_upscale(raster, upscaled, raster->destination_width, raster->destination_height);
    free(view);
    reference_down_plus_z(p, eye_height, want);
    TEST_ASSERT_EQUAL_HEX16_ARRAY_MESSAGE(want, upscaled, 4 * W * H, "the upscaled frame differs from one full draw");
}

/* The same frame with nothing to upscale into: the raster's own colour target
 * holds every other pixel of the upscaled reference. */
static void
check_unscaled_frame(const parts_t* p, raster_t* raster, gfx_color_t* want) {
    render_view_t* view = view_down_plus_z(150.0f, raster);
    raster_draw(raster, view);
    free(view);
    reference_down_plus_z(p, 150.0f, want);
    for (int y = 0; y < H; y++) {
        for (int x = 0; x < W; x++) {
            TEST_ASSERT_EQUAL_HEX16(want[2 * y * 2 * W + 2 * x], raster_color(raster)[y * W + x]);
        }
    }
}

/* Split between the cores at whatever row balances them, then upscaled: the
 * same picture as one full draw upscaled, over a colour target left full of
 * stale pixels. */
static void
test_the_two_core_frame_matches_one_full_draw(void) {
    parts_t* const p = parts_buffer(&shared_parts);
    build_wall_and_stack(p);
    gfx_color_t* upscaled = malloc(sizeof(gfx_color_t) * 4 * W * H);
    gfx_color_t* want = malloc(sizeof(gfx_color_t) * 4 * W * H);
    raster_t raster = {
        ONE_MESH(&p->mesh),         .width = W, .height = H, .clear = SKY, .upscaled = true, .destination_width = 2 * W,
        .destination_height = 2 * H};
    char* scratch = malloc(raster_scratch_bytes(&raster));
    TEST_ASSERT_NOT_NULL(upscaled);
    TEST_ASSERT_NOT_NULL(want);
    TEST_ASSERT_NOT_NULL(scratch);
    raster.scratch = scratch;

    static const float eye_heights[] = {-100.0f, 0.0f, 150.0f, 230.0f, 300.0f};
    for (int e = 0; e < (int)(sizeof eye_heights / sizeof eye_heights[0]); e++) {
        check_two_core_frame_at(p, &raster, eye_heights[e], upscaled, want);
    }

    /* With nothing to upscale into, the raster clears its own colour target. */
    raster.upscaled = false;
    check_unscaled_frame(p, &raster, want);
    free(scratch);
    free(want);
    free(upscaled);
}

/* A raster of `instances` drawn as `W` by `H`, upscaled to twice that, with
 * its buffers. */
static raster_t
census_raster(const r3d_instance_t* instances, int count) {
    raster_t raster = {.instances = instances,
                       .instance_count = count,
                       .width = W,
                       .height = H,
                       .clear = SKY,
                       .upscaled = true,
                       .destination_width = 2 * W,
                       .destination_height = 2 * H};
    frame_held.scratch = malloc(raster_scratch_bytes(&raster));
    frame_held.want = malloc(sizeof(uint16_t) * 2 * (size_t)W * H);
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_NOT_NULL(frame_held.scratch);
    TEST_ASSERT_NOT_NULL(frame_held.want);
    raster.scratch = frame_held.scratch;
    return raster;
}

/* census_raster() of `instance`, set to the wall and stack alone. */
static raster_t
wall_and_stack_raster(r3d_instance_t* instance) {
    parts_t* const p = parts_buffer(&shared_parts);
    build_wall_and_stack(p);
    *instance = (r3d_instance_t){.mesh = &p->mesh};
    return census_raster(instance, 1);
}

static void
record_skipped_cluster(void* state, int entry, int cluster, unsigned slice) {
    unsigned* skipped = state;
    (void)cluster;
    skipped[slice] |= 1U << entry;
}

static void
expect_near_part_hides_far_part(bool roots_behind_eye) {
    enum { EYE_Z = -400, FAR_ROOT_Z = EYE_Z - 20, NEAR_ROOT_Z = EYE_Z - 40 };

    parts_t* const far = parts_buffer(&shared_parts);
    parts_begin(far);
    parts_add_rect(far, -50, -50, 50, 50, 100, 200);
    parts_t* const near = parts_buffer(&other_parts);
    parts_begin(near);
    parts_add_rect(near, -300, -300, 300, 300, 0, 100);
    if (roots_behind_eye) {
        far->node.bounds.lo.z = FAR_ROOT_Z;
        near->node.bounds.lo.z = NEAR_ROOT_Z;
    }
    const r3d_instance_t instances[] = {{.mesh = &far->mesh}, {.mesh = &near->mesh}};
    unsigned skipped[2] = {0};
    const raster_attachment_t observer = {.hidden_skipped = record_skipped_cluster, .state = skipped};
    const raster_attachment_t* const attachments[] = {&observer};
    raster_t raster = {.instances = instances,
                       .instance_count = 2,
                       .width = W,
                       .height = H,
                       .attachments = attachments,
                       .attachment_count = 1};
    frame_held.scratch = malloc(raster_scratch_bytes(&raster));
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_NOT_NULL(frame_held.scratch);
    raster.scratch = frame_held.scratch;
    const fixture_camera_t camera = camera_down_plus_z(0, EYE_Z, 1.0f);
    render_view_t view = render_view_fixture(&camera, &raster, 0);
    view.skip_hidden = true;
    const raster_stats_t stats = raster_draw(&raster, &view);
    TEST_ASSERT_EQUAL_INT(2, stats.clusters);
    TEST_ASSERT_EQUAL_UINT(1U, skipped[0] | skipped[1]);
}

static void
test_a_near_part_hides_a_far_part_listed_first(void) {
    expect_near_part_hides_far_part(false);
}

static void
test_overlapping_roots_behind_the_eye_still_sort_near_first(void) {
    expect_near_part_hides_far_part(true);
}

static void
test_backdrop_surrounding_eye_sorts_after_foreground(void) {
    enum { EYE_Z = -400, BACKDROP_ROOT_Z = EYE_Z - 20 };

    parts_t* const backdrop = parts_buffer(&shared_parts);
    parts_begin(backdrop);
    parts_add_rect(backdrop, -50, -50, 50, 50, 100, 200);
    backdrop->node.bounds.lo.z = BACKDROP_ROOT_Z;
    parts_t* const foreground = parts_buffer(&other_parts);
    parts_begin(foreground);
    parts_add_rect(foreground, -50, -50, 50, 50, 0, 100);
    const r3d_instance_t instances[] = {{.mesh = &backdrop->mesh, .backdrop = true}, {.mesh = &foreground->mesh}};
    raster_t raster = census_raster(instances, sizeof instances / sizeof instances[0]);
    const fixture_camera_t camera = camera_down_plus_z(0, EYE_Z, 1.0f);
    render_view_t view = render_view_fixture(&camera, &raster, 0);
    view.skip_hidden = true;
    const raster_stats_t stats = raster_census(&raster, &view);
    TEST_ASSERT_EQUAL_INT(2, stats.clusters);
    const raster_instance_order_t* order = raster_census_head(&raster)->order;
    TEST_ASSERT_EQUAL_INT(1, order[0].entry);
}

static void
expect_bulk_after_small_part(int bulk_count, int small_count) {
    parts_t* const bulk = parts_buffer(&shared_parts);
    parts_begin(bulk);
    parts_add_rect(bulk, -50, -50, 50, 50, 200, 200);
    parts_add_rect(bulk, -50, -50, 50, 50, 0, 200);
    parts_add_rect(bulk, -50, -50, 50, 50, 200, 200);
    parts_add_rect(bulk, -50, -50, 50, 50, 50, 200);
    if (bulk_count == 5) {
        parts_add_rect(bulk, -50, -50, 50, 50, 200, 200);
    }
    parts_t* const small = parts_buffer(&other_parts);
    parts_begin(small);
    if (small_count == 2) {
        parts_add_rect(small, -50, -50, 50, 50, 400, 100);
    }
    parts_add_rect(small, -50, -50, 50, 50, 150, 100);
    const r3d_instance_t instances[] = {{.mesh = &bulk->mesh}, {.mesh = &small->mesh}};
    raster_t raster = census_raster(instances, sizeof instances / sizeof instances[0]);
    const fixture_camera_t camera = camera_down_plus_z(0, -400, 1.0f);
    render_view_t view = render_view_fixture(&camera, &raster, 0);
    view.skip_hidden = true;
    const raster_stats_t stats = raster_census(&raster, &view);
    TEST_ASSERT_EQUAL_INT(bulk_count + small_count, stats.clusters);
    const raster_instance_order_t* order = raster_census_head(&raster)->order;
    TEST_ASSERT_EQUAL_INT(1, order[0].entry);
}

static void
test_two_near_boxes_do_not_pull_far_bulk_before_one_box(void) {
    expect_bulk_after_small_part(5, 1);
}

static void
test_nearest_of_two_boxes_precedes_upper_median_of_four(void) {
    expect_bulk_after_small_part(4, 2);
}

static void
expect_equal_depths_keep_census_order(int count) {
    parts_t* const part = parts_buffer(&shared_parts);
    parts_begin(part);
    parts_add_rect(part, -50, -50, 50, 50, 100, 200);
    r3d_instance_t* instances = frame_held.instances = malloc((size_t)count * sizeof(*instances));
    TEST_ASSERT_NOT_NULL(instances);
    for (int i = 0; i < count; i++) {
        instances[i] = (r3d_instance_t){.mesh = &part->mesh};
    }
    raster_t raster = census_raster(instances, count);
    const fixture_camera_t camera = camera_down_plus_z(0, -400, 1.0f);
    render_view_t view = render_view_fixture(&camera, &raster, 0);
    view.skip_hidden = true;
    const raster_stats_t stats = raster_census(&raster, &view);
    TEST_ASSERT_EQUAL_INT(count, stats.clusters);
    const raster_instance_order_t* order = raster_census_head(&raster)->order;
    for (int i = 0; i < count; i++) {
        TEST_ASSERT_EQUAL_INT(i, order[i].entry);
    }
}

static void
test_census_without_hidden_skip_has_no_instance_order(void) {
    parts_t* const part = parts_buffer(&shared_parts);
    parts_begin(part);
    parts_add_rect(part, -50, -50, 50, 50, 100, 200);
    const r3d_instance_t instances[] = {{.mesh = &part->mesh}, {.mesh = &part->mesh}};
    raster_t raster = census_raster(instances, sizeof instances / sizeof instances[0]);
    const fixture_camera_t camera = camera_down_plus_z(0, -400, 1.0f);
    const render_view_t view = render_view_fixture(&camera, &raster, 0);
    (void)raster_census(&raster, &view);
    TEST_ASSERT_NULL(raster_census_head(&raster)->order);
}

static void
test_equal_depths_keep_census_order_at_the_sort_boundary(void) {
    expect_equal_depths_keep_census_order(RASTER_INSERTION_SORT_MAX);
    release_fixture();
    expect_equal_depths_keep_census_order(RASTER_INSERTION_SORT_MAX + 1);
}

static void
test_cull_off_keeps_every_cluster(void) {
    r3d_instance_t instance;
    raster_t raster = wall_and_stack_raster(&instance);
    const r3d_lit_mesh_t* const mesh = instance.mesh;
    const fixture_camera_t camera = camera_down_plus_z(10000.0f, -400, 1.0f);
    const render_view_t view = render_view_fixture(&camera, &raster, 0);
    const raster_stats_t on = raster_draw(&raster, &view);
    render_settings_t cull_off = RENDER_SETTINGS_DEFAULT;
    cull_off.cull = false;
    raster.settings = &cull_off;
    const raster_stats_t off = raster_draw(&raster, &view);
    TEST_ASSERT_LESS_THAN_INT(mesh->cluster_count, on.clusters);
    TEST_ASSERT_EQUAL_INT(mesh->cluster_count, off.clusters);
    int triangles = 0;
    for (int i = 0; i < mesh->cluster_count; i++) {
        triangles += mesh->clusters[i].triangle_count;
    }
    TEST_ASSERT_EQUAL_INT(triangles, off.triangles);
}

/* The raster at size `z` of `sizes`, drawn directly and then from a census
 * taken at the next size: the same picture, depth and survivors. */
/* `camera`'s view of `raster` into `out`, in a frame popped before the census runs. */
static __attribute__((noinline)) void
census_view_into(render_view_t* out, const fixture_camera_t* camera, const raster_t* raster) {
    *out = render_view_fixture(camera, raster, 0);
}

/* The census at `size`, its view on the heap: the census's steered cull
 * counts against the main task like raster_draw()'s chain, the suite's
 * deepest stack. */
static __attribute__((noinline)) raster_stats_t
census_at(raster_t* raster, const fixture_camera_t* camera, const int size[2]) {
    raster->width = size[0];
    raster->height = size[1];
    render_view_t* census_view = malloc(sizeof *census_view);
    TEST_ASSERT_NOT_NULL(census_view);
    census_view_into(census_view, camera, raster);
    const raster_stats_t stats = raster_census(raster, census_view);
    free(census_view);
    return stats;
}

static void
expect_census_draw_matches(raster_t* raster, const fixture_camera_t* camera, const int sizes[][2], int z) {
    uint16_t* want = frame_held.want;
    raster->width = sizes[z][0];
    raster->height = sizes[z][1];
    const size_t drawn = (size_t)raster->width * (size_t)raster->height;
    memset(raster_color(raster), 0xEE, sizeof(uint16_t) * drawn); /* upscaling never clears */
    const render_view_t frame_view = render_view_fixture(camera, raster, 0);
    const raster_stats_t direct = raster_draw(raster, &frame_view);
    memcpy(want, raster_color(raster), sizeof(*want) * drawn);
    memcpy(want + drawn, raster_depth(raster), sizeof(*want) * drawn);

    const raster_stats_t counted = census_at(raster, camera, sizes[(z + 1) % 3]); /* at another size */
    raster->width = sizes[z][0];
    raster->height = sizes[z][1];
    memset(raster_color(raster), 0xEE, sizeof(uint16_t) * drawn);
    raster_draw_culled(raster, &frame_view);

    TEST_ASSERT_GREATER_THAN_INT(0, direct.clusters);
    TEST_ASSERT_EQUAL_INT(direct.clusters, counted.clusters);
    TEST_ASSERT_EQUAL_INT(direct.triangles, counted.triangles);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want, raster_color(raster), drawn);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want + drawn, raster_depth(raster), drawn);
}

/* Every size of the table, from eyes that cull different parts. */
static void
expect_census_draws_match_at_any_size(raster_t* raster) {
    static const float eye_heights[] = {-100.0f, 150.0f, 300.0f};
    static const int sizes[][2] = {{W, H}, {W / 2, H}, {W, H / 2 + 3}};
    for (int e = 0; e < (int)(sizeof eye_heights / sizeof eye_heights[0]); e++) {
        const fixture_camera_t camera = camera_down_plus_z(eye_heights[e], -400, 1.0f);
        for (int z = 0; z < 3; z++) {
            expect_census_draw_matches(raster, &camera, sizes, z);
        }
    }
}

/* The census tests' second instance of a mesh, moved so it keeps its own
 * list; the caller frees it. On the heap so the deepest draw chain does not
 * carry it on the stack. */
static mat4f_t*
census_moved(void) {
    transformf_t pose = transformf_identity();
    transformf_set_position(&pose, (vec3f_t){-120.0F, 40.0F, 0.0F});
    mat4f_t* model = malloc(sizeof(*model));
    TEST_ASSERT_NOT_NULL(model);
    *model = transformf_compute_matrix(&pose);
    return model;
}

/* Culled once at one size and drawn at another, two instances (the second
 * moved, so each keeps its own list): the same picture, depth and survivors
 * as raster_draw() at the drawn size, from eyes that cull different parts. */
static void
test_a_census_list_draws_what_raster_draw_draws_at_any_size(void) {
    parts_t* const p = parts_buffer(&shared_parts);
    build_wall_and_stack(p);
    mat4f_t* const moved = census_moved();
    const r3d_instance_t instances[] = {{&p->mesh, NULL, NULL, NULL, false}, {&p->mesh, moved, NULL, NULL, false}};
    raster_t raster = census_raster(instances, 2);
    expect_census_draws_match_at_any_size(&raster);
    free(moved);
}

/* A census that moves the depth scale makes the next draw redraw every row,
 * even with rows kept from a partial draw and a second census that kept the
 * new scale: the kept rows hold depth at the old one. */
static void
test_a_census_that_moves_the_depth_scale_redraws_every_row(void) {
    r3d_instance_t instance;
    raster_t raster = wall_and_stack_raster(&instance);
    const fixture_camera_t far = camera_down_plus_z(150.0f, -400, 1.0f);
    const render_view_t far_view = render_view_fixture(&far, &raster, 0);
    (void)raster_draw(&raster, &far_view);
    const float far_near = raster_depth_near(&raster);
    raster.first_row = H / 4;
    raster.end_row = H / 2;
    const fixture_camera_t near = camera_down_plus_z(150.0f, -40, 1.0f);
    const render_view_t near_view = render_view_fixture(&near, &raster, 0);
    (void)raster_census(&raster, &near_view);
    TEST_ASSERT_NOT_EQUAL_FLOAT(far_near, raster_depth_near(&raster));
    (void)raster_census(&raster, &near_view);
    raster_draw_culled(&raster, &near_view);
    TEST_ASSERT_TRUE(raster_drew_every_row(&raster));
}

/* Each instance's list is as long as its own mesh's clusters: three
 * instances of two meshes, the smaller first, so the list's length and the
 * third one's start both depend on every mesh's own count. */
static void
test_a_census_list_steps_by_each_instances_own_mesh(void) {
    parts_t* const wall = parts_buffer(&shared_parts);
    build_wall_and_stack(wall);
    parts_t* const floor = parts_buffer(&other_parts);
    build_floor_and_rects(floor);
    TEST_ASSERT_TRUE(wall->mesh.cluster_count != floor->mesh.cluster_count);
    mat4f_t* const moved = census_moved();
    const r3d_instance_t instances[] = {{&floor->mesh, NULL, NULL, NULL, false},
                                        {&wall->mesh, NULL, NULL, NULL, false},
                                        {&wall->mesh, moved, NULL, NULL, false}};
    raster_t raster = census_raster(instances, 3);
    TEST_ASSERT_EQUAL_UINT32(3 + floor->mesh.cluster_count + (2 * wall->mesh.cluster_count),
                             (uint32_t)raster_culled_length(&raster));
    expect_census_draws_match_at_any_size(&raster);
    free(moved);
}

enum { BATCH_COPIES = 6 };

/* A large mesh and copies of a small one: the copies fit one batch beside
 * the buffers sized for the large mesh, and draw the same picture and depth
 * as one fork/join per instance (render.batched off). */
static void
test_batched_copies_draw_what_one_instance_at_a_time_draws(void) {
    struct {
        raster_t raster;
        render_view_t view;
        r3d_instance_t instances[1 + BATCH_COPIES];
        raster_cull_frame_t frame;
    }* const work = calloc(1, sizeof(*work));

    TEST_ASSERT_NOT_NULL(work);
    parts_t* const wall = parts_buffer(&shared_parts);
    build_wall_and_stack(wall);
    parts_t* const card = parts_buffer(&other_parts);
    parts_begin(card);
    parts_add_rect(card, 0, 0, 40, 30, -20, 200);
    TEST_ASSERT_TRUE(BATCH_COPIES * card->mesh.vertex_count <= wall->mesh.vertex_count);
    mat4f_t* models = frame_held.models = malloc(sizeof(*models) * BATCH_COPIES);
    TEST_ASSERT_NOT_NULL(models);
    work->instances[0].mesh = &wall->mesh;
    for (int i = 0; i < BATCH_COPIES; i++) {
        transformf_t pose = transformf_identity();
        transformf_set_position(&pose, (vec3f_t){-300.0F + (90.0F * (float)i), 60.0F * (float)(i % 3), 0.0F});
        models[i] = transformf_compute_matrix(&pose);
        work->instances[1 + i] = (r3d_instance_t){&card->mesh, &models[i], NULL, NULL, false};
    }
    work->raster = census_raster(work->instances, 1 + BATCH_COPIES);
    uint16_t* const want = frame_held.color = malloc(sizeof(*want) * 2 * W * H);
    TEST_ASSERT_NOT_NULL(want);
    const fixture_camera_t camera = camera_down_plus_z(150.0f, -400, 1.0f);
    work->view = render_view_fixture(&camera, &work->raster, 0);
    work->view.skip_hidden = true;
    render_settings_t one_at_a_time = RENDER_SETTINGS_DEFAULT;
    one_at_a_time.batched = false;
    work->raster.settings = &one_at_a_time;
    (void)raster_census(&work->raster, &work->view); /* batches run over its drawn list */
    TEST_ASSERT_EQUAL_INT(1 + BATCH_COPIES, raster_batch_count(&work->raster));
    raster_draw(&work->raster, &work->view);
    memcpy(want, raster_color(&work->raster), sizeof(*want) * W * H);
    memcpy(want + (W * H), raster_depth(&work->raster), sizeof(*want) * W * H);
    work->raster.settings = NULL;
    /* The visible cards share the first batch. The culled card sorts last. */
    TEST_ASSERT_EQUAL_INT(BATCH_COPIES - 1, raster_batch_end(&work->raster, 0));
    TEST_ASSERT_EQUAL_INT(3, raster_batch_count(&work->raster));
    raster_draw(&work->raster, &work->view);
    raster_cull_frame_compose(&work->frame, &work->raster, false);
    TEST_ASSERT_EQUAL_INT(raster_batch_count(&work->raster), work->frame.transform_batches);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want, raster_color(&work->raster), W * H);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(want + (W * H), raster_depth(&work->raster), W * H);
    free(work);
}

static void
test_batch_count_keeps_empty_batches_and_the_clearing_draw(void) {
    parts_t* const p = parts_buffer(&shared_parts);
    build_wall_and_stack(p);
    const r3d_instance_t instances[] = {{.mesh = &p->mesh}, {.mesh = &p->mesh}};
    raster_t raster = census_raster(instances, 2);
    const fixture_camera_t camera = camera_down_plus_z(10000.0F, -400, 1.0F);
    const render_view_t view = render_view_fixture(&camera, &raster, 0);
    render_settings_t one_at_a_time = RENDER_SETTINGS_DEFAULT;
    one_at_a_time.batched = false;
    raster.settings = &one_at_a_time;
    const raster_stats_t stats = raster_draw(&raster, &view);
    TEST_ASSERT_EQUAL_INT(0, stats.clusters);
    TEST_ASSERT_EQUAL_INT(2, raster_batch_count(&raster));
    const r3d_batch_t empty = {0};
    const r3d_batch_draw_t batch = {.instance = {.mesh = &p->mesh}, .batch = &empty};
    raster.instance_count = 0;
    raster.batch_count = 1;
    raster.batches = &batch;
    (void)raster_draw(&raster, &view);
    TEST_ASSERT_EQUAL_INT(1, raster_batch_count(&raster));
}

/* A destination the raster's own size is a copy of it, taking
 * the clear colour wherever nothing was drawn. */
static void
test_a_destination_of_the_same_size_is_a_copy(void) {
    parts_t* const p = parts_buffer(&shared_parts);
    build_wall_and_stack(p);
    gfx_color_t* destination = frame_held.destination = malloc(sizeof(gfx_color_t) * W * H);
    gfx_color_t* want = frame_held.want = malloc(sizeof(gfx_color_t) * 4 * W * H);
    char* scratch = frame_held.scratch = malloc(raster_scratch_bytes(
        &(raster_t){ONE_MESH(&p->mesh), .width = W, .height = H, .destination_width = W, .destination_height = H}));
    TEST_ASSERT_NOT_NULL(destination);
    TEST_ASSERT_NOT_NULL(want);
    TEST_ASSERT_NOT_NULL(scratch);
    raster_t raster = {ONE_MESH(&p->mesh),     .width = W,       .height = H,
                       .clear = SKY,           .upscaled = true, .destination_width = W,
                       .destination_height = H};
    raster.scratch = scratch;

    const fixture_camera_t camera = camera_down_plus_z(150.0f, -400, 1.0f);
    const r3d_lens_t lens = look_down_plus_z(150.0f, -400, 1.0f);
    const render_view_t frame_view = render_view_fixture(&camera, &raster, 0);
    raster_draw(&raster, &frame_view);
    raster_upscale(&raster, destination, raster.destination_width, raster.destination_height);
    reference_frame(p, &lens, want);
    int sky = 0;
    for (int y = 0; y < H; y++) {
        for (int x = 0; x < W; x++) {
            TEST_ASSERT_EQUAL_HEX16(want[2 * y * 2 * W + 2 * x], destination[y * W + x]);
            sky += destination[y * W + x] == SKY;
        }
    }
    TEST_ASSERT_TRUE_MESSAGE(sky > 0 && sky < W * H, "the view shows both the parts and the clear colour");
}

static int
nearest_source_index(int destination, int destination_size, int source_size) {
    const int numerator = destination * (source_size - 1);
    return (numerator + (destination_size - 1) / 2) / (destination_size - 1);
}

static void
test_a_fractional_destination_upscales_a_drawn_frame(void) {
    enum { OUT_W = 3 * W / 2, OUT_H = 3 * H / 2 };

    parts_t* const p = parts_buffer(&shared_parts);
    build_wall_and_stack(p);
    uint16_t* destination = frame_held.destination = malloc(sizeof(*destination) * OUT_W * OUT_H);
    uint16_t* drawn = frame_held.color = malloc(sizeof(*drawn) * W * H);
    uint16_t* drawn_depth = frame_held.depth = malloc(sizeof(*drawn_depth) * W * H);
    raster_t raster = {
        ONE_MESH(&p->mesh),         .width = W, .height = H, .clear = SKY, .upscaled = true, .destination_width = OUT_W,
        .destination_height = OUT_H};
    raster.scratch = frame_held.scratch = malloc(raster_scratch_bytes(&raster));
    TEST_ASSERT_NOT_NULL(destination);
    TEST_ASSERT_NOT_NULL(drawn);
    TEST_ASSERT_NOT_NULL(drawn_depth);
    TEST_ASSERT_NOT_NULL(raster.scratch);

    const fixture_camera_t camera = camera_down_plus_z(150.0f, -400, 1.0f);
    const render_view_t frame_view = render_view_fixture(&camera, &raster, 0);
    raster_draw(&raster, &frame_view);
    memcpy(drawn, raster_color(&raster), sizeof(*drawn) * W * H);
    memcpy(drawn_depth, raster_depth(&raster), sizeof(*drawn_depth) * W * H);
    raster_upscale(&raster, destination, raster.destination_width, raster.destination_height);
    for (int y = 0; y < OUT_H; y++) {
        for (int x = 0; x < OUT_W; x++) {
            const int source_x = nearest_source_index(x, OUT_W, W);
            const int source_y = nearest_source_index(y, OUT_H, H);
            const int source = source_y * W + source_x;
            TEST_ASSERT_EQUAL_HEX16(drawn_depth[source] == R3D_DEPTH_EMPTY ? SKY : drawn[source],
                                    destination[y * OUT_W + x]);
        }
    }
}

/* Views of the depth */

typedef struct {
    r3d_instance_t instance;
    raster_t raster;
    r3d_lit_mesh_t mesh; /* nothing to draw: its scratch is colour and depth */
} shown_t;

static shown_t* shown;

static void
release_shown(void) {
    if (shown != NULL) {
        free(shown->raster.scratch);
        free(shown);
        shown = NULL;
    }
}

/* A raster of `width` by `height` with nothing drawn and a clear colour that
 * is no grey. */
static raster_t*
shown_frame(int width, int height) {
    release_shown();
    shown = calloc(1, sizeof *shown);
    TEST_ASSERT_NOT_NULL(shown);
    suite_set_test_cleanup(release_shown);
    const size_t count = (size_t)width * (size_t)height;
    shown->raster.width = width;
    shown->raster.height = height;
    shown->raster.clear = SKY;
    shown->instance = (r3d_instance_t){&shown->mesh, NULL, NULL, NULL, false};
    shown->raster.instances = &shown->instance;
    shown->raster.instance_count = 1;
    shown->raster.scratch = calloc(1, raster_scratch_bytes(&shown->raster));
    TEST_ASSERT_NOT_NULL(shown->raster.scratch);
    memset(raster_color(&shown->raster), 0xA5, count * sizeof(uint16_t));
    return &shown->raster;
}

static void
show_view(raster_t* raster, raster_attachment_t view) {
    const raster_attachment_t* attached[] = {&view};
    raster->attachments = attached;
    raster->attachment_count = 1;
    raster_show(raster);
    raster->attachments = NULL;
    raster->attachment_count = 0;
}

static void
fill_depth(const raster_t* f, uint16_t d) {
    for (int i = 0; i < f->width * f->height; i++) {
        raster_depth(f)[i] = d;
    }
}

static uint16_t*
depth_at(const raster_t* f, int x, int y) {
    return &raster_depth(f)[y * f->width + x];
}

static uint16_t
color_at(const raster_t* f, int x, int y) {
    return raster_color(f)[y * f->width + x];
}

/* A pixel's red channel, 0..31, the panel's byte swap undone. */
static int
level(uint16_t px) {
    return rgb565_swap(px) >> 11;
}

static bool
is_grey(uint16_t px) {
    const uint16_t n = rgb565_swap(px);
    return (n >> 11) == (n & 31) && (n >> 11) == ((n >> 5) & 63) / 2;
}

#define LEVEL_MAX 31
#define WHITE     0xFFFF

/* Every pixel of the tile whose first pixel is (x0, y0), clipped to the raster. */
static void
assert_tile_is(const raster_t* f, int x0, int y0, uint16_t want, const char* what) {
    for (int y = y0; y < y0 + RASTER_TILE && y < f->height; y++) {
        for (int x = x0; x < x0 + RASTER_TILE && x < f->width; x++) {
            TEST_ASSERT_EQUAL_HEX16_MESSAGE(want, color_at(f, x, y), what);
        }
    }
}

/* A tile shows the farthest depth in it, which is the smaller value. */
static void
test_a_tile_holds_its_minimum_depth_not_its_maximum(void) {
    raster_t* f = shown_frame(3 * RASTER_TILE, RASTER_TILE);
    fill_depth(f, 40000);
    for (int y = 0; y < RASTER_TILE; y++) {
        for (int x = RASTER_TILE; x < 2 * RASTER_TILE; x++) {
            *depth_at(f, x, y) = 10000;
        }
    }
    *depth_at(f, 3, 3) = 10000; /* one far pixel in the first tile, the rest near */
    show_view(f, raster_depth_tiles_view(NULL));

    const uint16_t far_tile = color_at(f, RASTER_TILE, 0);
    const uint16_t near_tile = color_at(f, 2 * RASTER_TILE, 0);
    TEST_ASSERT_TRUE_MESSAGE(level(far_tile) < level(near_tile), "the farther tile is not darker");
    assert_tile_is(f, 0, 0, far_tile, "a tile with one far pixel does not take that pixel's depth");
    assert_tile_is(f, 2 * RASTER_TILE, 0, near_tile, "a uniform near tile changed");
}

/* One empty pixel, wherever in the tile, is a hole a cull must not skip. */
static void
test_one_empty_pixel_empties_its_tile_at_any_position_and_only_its_tile(void) {
    const int w = 3 * RASTER_TILE;
    const int h = 3 * RASTER_TILE;
    const int last = RASTER_TILE - 1;
    const int corners[][2] = {{0, 0}, {last, last}, {last, 0}, {0, last}};
    for (int c = 0; c < 4; c++) {
        raster_t* f = shown_frame(w, h);
        fill_depth(f, 30000);
        *depth_at(f, RASTER_TILE + corners[c][0], RASTER_TILE + corners[c][1]) = R3D_DEPTH_EMPTY;
        show_view(f, raster_depth_tiles_view(NULL));

        for (int ty = 0; ty < 3; ty++) {
            for (int tx = 0; tx < 3; tx++) {
                const int x0 = tx * RASTER_TILE;
                const int y0 = ty * RASTER_TILE;
                const bool holed = tx == 1 && ty == 1;
                TEST_ASSERT_TRUE_MESSAGE(holed == (color_at(f, x0, y0) == SKY),
                                         "an empty pixel emptied a neighbour, or missed its own tile");
                assert_tile_is(f, x0, y0, color_at(f, x0, y0), "a tile is not one colour");
            }
        }
    }
}

/* A raster that is no multiple of the tile ends in narrower and shorter
 * tiles, which are tiles like the others and read nothing outside the raster. */
static void
test_the_partial_tiles_at_the_right_and_bottom_are_reduced_within_the_frame(void) {
    const int w = (2 * RASTER_TILE) + 4;
    const int h = RASTER_TILE + 3;
    raster_t* f = shown_frame(w, h);
    fill_depth(f, 50000);
    *depth_at(f, w - 1, h - 1) = 20000; /* the last pixel of the corner tile */
    for (int y = 0; y < RASTER_TILE; y++) {
        for (int x = 2 * RASTER_TILE; x < w; x++) {
            *depth_at(f, x, y) = 60000; /* the right tile, nearest */
        }
    }
    show_view(f, raster_depth_tiles_view(NULL));

    const uint16_t corner = color_at(f, w - 1, h - 1);
    assert_tile_is(f, 2 * RASTER_TILE, RASTER_TILE, corner, "the corner tile did not take its last pixel's depth");
    const uint16_t right = color_at(f, w - 1, 0);
    assert_tile_is(f, 2 * RASTER_TILE, 0, right, "the right tile is not one colour");
    TEST_ASSERT_TRUE_MESSAGE(level(corner) < level(right), "the corner tile is not the farther");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, level(corner), "the farthest tile is not black");
    for (int ty = 0; ty < 2; ty++) {
        for (int tx = 0; tx < 2; tx++) {
            const uint16_t mid = color_at(f, tx * RASTER_TILE, ty * RASTER_TILE);
            TEST_ASSERT_TRUE_MESSAGE(level(mid) > level(corner) && level(mid) < level(right),
                                     "a whole tile is not between the extremes");
            assert_tile_is(f, tx * RASTER_TILE, ty * RASTER_TILE, mid, "a partial tile spilled into a whole one");
        }
    }

    *depth_at(f, w - 1, h - 1) = R3D_DEPTH_EMPTY;
    show_view(f, raster_depth_tiles_view(NULL));
    assert_tile_is(f, 2 * RASTER_TILE, RASTER_TILE, SKY, "an empty pixel in a partial tile left it drawn");
    TEST_ASSERT_TRUE_MESSAGE(color_at(f, 0, h - 1) != SKY, "the empty pixel reached the bottom-left tile");
}

/* Nearest brightest, farthest darkest, whichever way the depth runs across
 * the picture. */
static void
test_the_nearest_depth_is_the_brightest_and_the_farthest_the_darkest(void) {
    for (int reversed = 0; reversed < 2; reversed++) {
        raster_t* f = shown_frame(64, 1);
        for (int x = 0; x < 64; x++) {
            *depth_at(f, x, 0) = (uint16_t)(1000 + ((reversed ? 63 - x : x) * 900));
        }
        show_view(f, raster_depth_view(NULL));
        const int far_x = reversed ? 63 : 0;
        const int near_x = 63 - far_x;
        TEST_ASSERT_EQUAL_INT_MESSAGE(0, level(color_at(f, far_x, 0)), "the farthest pixel is not black");
        TEST_ASSERT_EQUAL_INT_MESSAGE(LEVEL_MAX, level(color_at(f, near_x, 0)), "the nearest pixel is not white");
        const int step = reversed ? -1 : 1;
        for (int x = 0; x < 63; x++) {
            TEST_ASSERT_TRUE_MESSAGE(level(color_at(f, x + 1, 0)) * step >= level(color_at(f, x, 0)) * step,
                                     "a nearer pixel is darker than a farther one");
        }
    }
}

/* Nothing to stretch over is a fixed grey, not a division by zero, and empty
 * is a colour no grey is. */
static void
test_a_frame_of_one_depth_is_one_grey_and_empty_is_no_grey(void) {
    raster_t* f = shown_frame(16, 4);
    fill_depth(f, 777);
    *depth_at(f, 5, 2) = R3D_DEPTH_EMPTY;
    show_view(f, raster_depth_view(NULL));
    const uint16_t grey = color_at(f, 0, 0);
    TEST_ASSERT_EQUAL_HEX16_MESSAGE(WHITE, grey, "a frame of one depth is not the nearest end of the ramp");
    for (int i = 0; i < 16 * 4; i++) {
        TEST_ASSERT_EQUAL_HEX16(i == (2 * 16) + 5 ? SKY : grey, raster_color(f)[i]);
    }
    TEST_ASSERT_FALSE_MESSAGE(is_grey(SKY), "the clear colour used here is a grey");

    f = shown_frame(256, 1);
    for (int x = 0; x < 256; x++) {
        *depth_at(f, x, 0) = (uint16_t)(1 + (x * 200));
    }
    show_view(f, raster_depth_view(NULL));
    for (int x = 0; x < 256; x++) {
        TEST_ASSERT_TRUE_MESSAGE(is_grey(color_at(f, x, 0)), "a drawn depth is not a grey");
        TEST_ASSERT_TRUE_MESSAGE(color_at(f, x, 0) != SKY, "a drawn depth reads as empty");
    }
}

/* The range the grey is stretched over is the drawn pixels'. */
static void
test_the_range_ignores_empty_pixels_and_survives_none_or_one_drawn(void) {
    raster_t* f = shown_frame(8, 8);
    *depth_at(f, 1, 1) = 30000;
    *depth_at(f, 6, 6) = 60000;
    show_view(f, raster_depth_view(NULL));
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, level(color_at(f, 1, 1)), "the empty pixels stretched the range");
    TEST_ASSERT_EQUAL_INT(LEVEL_MAX, level(color_at(f, 6, 6)));
    TEST_ASSERT_EQUAL_HEX16(SKY, color_at(f, 0, 0));

    f = shown_frame(8, 8);
    show_view(f, raster_depth_view(NULL));
    for (int i = 0; i < 64; i++) {
        TEST_ASSERT_EQUAL_HEX16(SKY, raster_color(f)[i]);
    }
    show_view(f, raster_depth_tiles_view(NULL));
    for (int i = 0; i < 64; i++) {
        TEST_ASSERT_EQUAL_HEX16(SKY, raster_color(f)[i]);
    }

    f = shown_frame(8, 8);
    *depth_at(f, 3, 4) = 4242;
    show_view(f, raster_depth_view(NULL));
    TEST_ASSERT_EQUAL_HEX16_MESSAGE(WHITE, color_at(f, 3, 4),
                                    "a single drawn pixel is not the nearest end of the ramp");
    TEST_ASSERT_EQUAL_HEX16(SKY, color_at(f, 4, 4));
}

/* The view of pixel i in the upscaled picture. */
static uint16_t
upscaled_at(const uint16_t* upscaled, int i) {
    return upscaled[((i / W) * 2 * 2 * W) + ((i % W) * 2)];
}

/* The views are read from the depth the render left and add nothing to it,
 * and the shaded one is the render untouched. */
static void
test_show_reads_the_depth_of_the_frame_just_rendered_and_leaves_it_alone(void) {
    parts_t* const p = parts_buffer(&shared_parts);
    build_wall_and_stack(p);
    const r3d_instance_t instance = {.mesh = &p->mesh};
    suite_set_test_cleanup(release_fixture);
    raster_t* const raster = frame_held.raster = calloc(1, sizeof(*raster));
    TEST_ASSERT_NOT_NULL(raster);
    raster->instances = &instance;
    raster->instance_count = 1;
    raster->width = W;
    raster->height = H;
    raster->clear = SKY;
    raster->upscaled = true;
    raster->destination_width = 2 * W;
    raster->destination_height = 2 * H;
    raster->scratch = frame_held.scratch = malloc(raster_scratch_bytes(raster));
    gfx_color_t* upscaled = frame_held.destination = malloc(sizeof(*upscaled) * 4 * W * H);
    uint16_t* depth_before = frame_held.depth = malloc(sizeof(*depth_before) * W * H);
    uint16_t* shaded = frame_held.color = malloc(sizeof(*shaded) * W * H);
    TEST_ASSERT_NOT_NULL(raster->scratch);
    TEST_ASSERT_NOT_NULL(upscaled);
    TEST_ASSERT_NOT_NULL(depth_before);
    TEST_ASSERT_NOT_NULL(shaded);

    static const float eye_heights[] = {-100.0f, 150.0f, 300.0f};
    uint16_t first_depth_sum = 0;
    for (int e = 0; e < 3; e++) {
        const fixture_camera_t camera = camera_down_plus_z(eye_heights[e], -400, 1.0f);
        const render_view_t frame_view = render_view_fixture(&camera, raster, 0);
        raster_draw(raster, &frame_view);
        memcpy(depth_before, raster_depth(raster), sizeof(uint16_t) * W * H);
        memcpy(shaded, raster_color(raster), sizeof(uint16_t) * W * H);

        raster_show(raster);
        TEST_ASSERT_EQUAL_HEX16_ARRAY_MESSAGE(shaded, raster_color(raster), W * H,
                                              "the shaded view changed the render");

        show_view(raster, raster_depth_view(NULL));
        raster_upscale(raster, upscaled, raster->destination_width, raster->destination_height);
        TEST_ASSERT_EQUAL_HEX16_ARRAY_MESSAGE(depth_before, raster_depth(raster), W * H,
                                              "showing the depth changed it");
        int drawn = 0;
        uint16_t depth_sum = 0;
        for (int i = 0; i < W * H; i++) {
            const uint16_t d = depth_before[i];
            const uint16_t c = upscaled_at(upscaled, i);
            TEST_ASSERT_TRUE_MESSAGE((d == R3D_DEPTH_EMPTY) == (c == SKY),
                                     "empty in the depth but not in the lens, or the reverse");
            TEST_ASSERT_TRUE_MESSAGE(d == R3D_DEPTH_EMPTY || is_grey(c), "a drawn pixel is not a grey");
            drawn += d != R3D_DEPTH_EMPTY;
            depth_sum = (uint16_t)(depth_sum + d);
            if (i + 1 < W * H && (i + 1) % W != 0 && d != R3D_DEPTH_EMPTY && depth_before[i + 1] > d) {
                TEST_ASSERT_TRUE_MESSAGE(level(upscaled_at(upscaled, i + 1)) >= level(c),
                                         "the grey does not follow the depth");
            }
        }
        TEST_ASSERT_TRUE_MESSAGE(drawn > 0, "the frame drew nothing");
        if (e == 0) {
            first_depth_sum = depth_sum;
        } else {
            TEST_ASSERT_TRUE_MESSAGE(depth_sum != first_depth_sum, "the eye moved and the depth did not");
        }
    }
}

static void
release_fixture(void) {
    free(canvases);
    canvases = NULL;
    free(writer_hits_base);
    writer_hits_base = NULL;
    writer_hits = NULL;
    free(work);
    work = NULL;
    free(shared_parts);
    shared_parts = NULL;
    free(other_parts);
    other_parts = NULL;
    free(window_edge_mesh);
    window_edge_mesh = NULL;
    free(frame_held.raster);
    free(frame_held.carved);
    free(frame_held.scratch);
    free(frame_held.want);
    free(frame_held.destination);
    free(frame_held.color);
    free(frame_held.models);
    free(frame_held.instances);
    free(frame_held.depth);
    memset(&frame_held, 0, sizeof frame_held);
    free(depth);
    depth = NULL;
    free(color);
    color = NULL;
}

/* The splits of one mesh's clusters, as one part. */
static int
transform_split_of(const r3d_lit_mesh_t* mesh, const uint16_t* clusters, int count, int first_permille) {
    const r3d_pipeline_part_t part = {mesh, clusters, count, NULL};
    const int total = r3d_pipeline_vertex_count(&part, 1);
    return r3d_pipeline_transform_split(&part, 1, total, first_permille);
}

/* A bounded cluster spanning rows y0 to y1, in pixels. */
static r3d_pipeline_rows_t
pixel_rows(int y0, int y1) {
    return (r3d_pipeline_rows_t){.y0 = (int16_t)(y0 * R3D_SUBPIXEL), .y1 = (int16_t)(y1 * R3D_SUBPIXEL)};
}

static const r3d_pipeline_rows_t UNBOUNDED_ROWS = {.unbounded = true};

static int
draw_split_of(const r3d_lit_mesh_t* mesh, const uint16_t* clusters, const r3d_pipeline_rows_t* rows, int count,
              int height, int top_permille) {
    const r3d_pipeline_part_t part = {mesh, clusters, count, rows};
    return r3d_pipeline_draw_split(&part, 1, NULL, height, top_permille, NULL);
}

static void
test_parts_split_as_their_clusters_in_order(void) {
    const r3d_lit_cluster_t clusters[] = {{.vertex_count = 1, .triangle_count = 1},
                                          {.vertex_count = 10, .triangle_count = 3}};
    const r3d_lit_mesh_t mesh = {.clusters = clusters};
    const uint16_t both[] = {0, 1};
    const r3d_pipeline_rows_t rows[] = {pixel_rows(0, 9), pixel_rows(40, 49)};
    const r3d_pipeline_part_t halves[] = {{&mesh, &both[0], 1, rows}, {&mesh, &both[1], 1, rows}};
    const int total = r3d_pipeline_vertex_count(halves, 2);
    for (int permille = 0; permille <= JOB_SHARE_PERMILLE; permille += JOB_SHARE_PERMILLE / 8) {
        TEST_ASSERT_EQUAL_INT(transform_split_of(&mesh, both, 2, permille),
                              r3d_pipeline_transform_split(halves, 2, total, permille));
        TEST_ASSERT_EQUAL_INT(draw_split_of(&mesh, both, rows, 2, 640, permille),
                              r3d_pipeline_draw_split(halves, 2, NULL, 640, permille, NULL));
    }
}

static void
test_draw_weight_sums_triangle_rows_across_parts(void) {
    enum { HEIGHT = 12, BOUNDED_ROWS = 4, FIRST_ROW = 2, TOP_ROWS = 2, BOTTOM_ROWS = 3 };

    enum { BOUNDED_TRIANGLES = 7, UNBOUNDED_TRIANGLES = 2, TOP_TRIANGLES = 3, BOTTOM_TRIANGLES = 5 };

    const r3d_lit_cluster_t clusters[] = {{.triangle_count = BOUNDED_TRIANGLES},
                                          {.triangle_count = UNBOUNDED_TRIANGLES},
                                          {.triangle_count = TOP_TRIANGLES},
                                          {.triangle_count = BOTTOM_TRIANGLES}};
    const r3d_lit_mesh_t mesh = {.clusters = clusters};
    const uint16_t visible[] = {0, 1, 2, 3};
    const r3d_pipeline_rows_t rows[] = {
        pixel_rows(FIRST_ROW, FIRST_ROW + BOUNDED_ROWS - 1),
        UNBOUNDED_ROWS,
        pixel_rows(-TOP_ROWS, TOP_ROWS - 1),
        pixel_rows(HEIGHT - BOTTOM_ROWS, HEIGHT + BOTTOM_ROWS),
    };
    const r3d_pipeline_part_t parts[] = {{&mesh, visible, 2, rows}, {&mesh, visible + 2, 2, rows}};
    int weight;
    (void)r3d_pipeline_draw_split(parts, 2, NULL, HEIGHT, JOB_SHARE_EVEN, &weight);
    TEST_ASSERT_EQUAL_INT(BOUNDED_TRIANGLES * BOUNDED_ROWS + UNBOUNDED_TRIANGLES * HEIGHT + TOP_TRIANGLES * TOP_ROWS
                              + BOTTOM_TRIANGLES * BOTTOM_ROWS,
                          weight);
}

static void
test_a_batch_below_the_fork_vertices_transforms_without_forking(void) {
    const int below_threshold = (JOB_FORK_JOIN_NS - 1) / R3D_TRANSFORM_SPLIT_VERTEX_NS;
    const r3d_lit_cluster_t clusters[] = {
        {.vertex_count = below_threshold + 1}, {.vertex_count = below_threshold}, {.vertex_count = 1}};
    const r3d_lit_mesh_t mesh = {.clusters = clusters};
    const uint16_t visible[] = {1, 2};
    const r3d_pipeline_part_t parts[] = {{&mesh, &visible[0], 1, NULL}, {&mesh, &visible[1], 1, NULL}};
    TEST_ASSERT_FALSE(job_fork_pays(r3d_pipeline_vertex_count(parts, 1), R3D_TRANSFORM_SPLIT_VERTEX_NS));
    TEST_ASSERT_TRUE(job_fork_pays(r3d_pipeline_vertex_count(parts, 2), R3D_TRANSFORM_SPLIT_VERTEX_NS));
}

static void
test_the_transform_split_is_the_shortest_prefix_holding_its_share_of_the_vertices(void) {
    const r3d_lit_cluster_t clusters[] = {
        {.vertex_count = 1}, {.vertex_count = 1}, {.vertex_count = 10}, {.vertex_count = 10}};
    const r3d_lit_mesh_t mesh = {.clusters = clusters};
    const uint16_t visible[] = {0, 1, 2, 3};
    TEST_ASSERT_EQUAL_INT(3, transform_split_of(&mesh, visible, 4, JOB_SHARE_EVEN));
    TEST_ASSERT_EQUAL_INT(1, transform_split_of(&mesh, &visible[2], 1, JOB_SHARE_EVEN));
    TEST_ASSERT_EQUAL_INT(0, transform_split_of(&mesh, visible, 0, JOB_SHARE_EVEN));
    /* 2 of 22 vertices hold a twentieth; 12 of 22 fall short of nine tenths. */
    TEST_ASSERT_EQUAL_INT(2, transform_split_of(&mesh, visible, 4, JOB_SHARE_PERMILLE / 20));
    TEST_ASSERT_EQUAL_INT(4, transform_split_of(&mesh, visible, 4, JOB_SHARE_PERMILLE * 9 / 10));
}

static void
test_the_draw_split_of_no_work_is_the_middle_row(void) {
    const r3d_lit_cluster_t clusters[] = {{.triangle_count = 0}};
    const r3d_lit_mesh_t mesh = {.clusters = clusters};
    const uint16_t visible[] = {0};
    const r3d_pipeline_rows_t rows[] = {pixel_rows(0, 99)};
    TEST_ASSERT_EQUAL_INT(50, draw_split_of(&mesh, visible, rows, 1, 100, JOB_SHARE_EVEN));
    TEST_ASSERT_EQUAL_INT(50, draw_split_of(&mesh, visible, rows, 0, 100, JOB_SHARE_EVEN));
}

static void
test_the_draw_split_falls_inside_the_rows_the_work_covers(void) {
    const r3d_lit_cluster_t clusters[] = {{.triangle_count = 10}};
    const r3d_lit_mesh_t mesh = {.clusters = clusters};
    const uint16_t visible[] = {0};
    const r3d_pipeline_rows_t top[] = {pixel_rows(0, 9)};
    const int split = draw_split_of(&mesh, visible, top, 1, 100, JOB_SHARE_EVEN);
    TEST_ASSERT_TRUE(split >= 1 && split <= 9);

    const r3d_pipeline_rows_t beyond[] = {pixel_rows(-50, 500)};
    const int middle = draw_split_of(&mesh, visible, beyond, 1, 100, JOB_SHARE_EVEN);
    TEST_ASSERT_TRUE(middle >= 48 && middle <= 52);

    const r3d_pipeline_rows_t unbounded[] = {UNBOUNDED_ROWS};
    TEST_ASSERT_EQUAL_INT(middle, draw_split_of(&mesh, visible, unbounded, 1, 100, JOB_SHARE_EVEN));
}

static void
test_draw_split_accumulates_bounded_uneven_buckets(void) {
    const r3d_lit_cluster_t clusters[] = {{.triangle_count = 1}, {.triangle_count = 3}};
    const r3d_lit_mesh_t mesh = {.clusters = clusters};
    const uint16_t visible[] = {0, 1};
    const r3d_pipeline_rows_t rows[] = {pixel_rows(0, 9), pixel_rows(40, 49)};
    const int height = 640;
    TEST_ASSERT_EQUAL_INT(10, draw_split_of(&mesh, visible, rows, 2, height, JOB_SHARE_PERMILLE / 4));
    TEST_ASSERT_EQUAL_INT(43, draw_split_of(&mesh, visible, rows, 2, height, JOB_SHARE_EVEN));
    TEST_ASSERT_EQUAL_INT(46, draw_split_of(&mesh, visible, rows, 2, height, JOB_SHARE_PERMILLE * 3 / 4));
}

static void
test_draw_split_interpolates_the_requested_share_and_clamps_rows(void) {
    const r3d_lit_cluster_t clusters[] = {{.triangle_count = 10}};
    const r3d_lit_mesh_t mesh = {.clusters = clusters};
    const uint16_t visible[] = {0};
    const r3d_pipeline_rows_t rows[] = {UNBOUNDED_ROWS};
    const int height = 640;
    TEST_ASSERT_EQUAL_INT(height / 4, draw_split_of(&mesh, visible, rows, 1, height, JOB_SHARE_PERMILLE / 4));
    TEST_ASSERT_EQUAL_INT(height / 2, draw_split_of(&mesh, visible, rows, 1, height, JOB_SHARE_EVEN));
    TEST_ASSERT_EQUAL_INT(height / 3, draw_split_of(&mesh, visible, rows, 1, height, JOB_SHARE_PERMILLE / 3));
    TEST_ASSERT_EQUAL_INT(1, draw_split_of(&mesh, visible, rows, 1, height, 0));
    TEST_ASSERT_EQUAL_INT(height - 1, draw_split_of(&mesh, visible, rows, 1, height, JOB_SHARE_PERMILLE));
}

#undef RUN_TEST
#define RUN_TEST(func)                                                                                                 \
    do {                                                                                                               \
        suite_run_test_timed(func, #func, __LINE__);                                                                   \
        release_fixture();                                                                                             \
    } while (0)

static void
run_r3d_lit_suite(void) {
    RUN_TEST(test_draw_split_accumulates_bounded_uneven_buckets);
    RUN_TEST(test_draw_split_interpolates_the_requested_share_and_clamps_rows);
    RUN_TEST(test_two_triangles_sharing_an_edge_cover_a_square_exactly_once);
    RUN_TEST(test_tiny_and_large_triangles_tile_without_gaps_or_overlap);
    RUN_TEST(test_the_nearer_triangle_wins_in_either_order);
    RUN_TEST(test_a_flat_triangle_keeps_its_face_colour_and_interpolates_depth);
    RUN_TEST(test_a_walked_uniform_triangle_matches_solid);
    RUN_TEST(test_a_walked_uniform_triangle_clipped_left_matches_solid);
    RUN_TEST(test_a_walked_uniform_triangle_clamps_constant_colours);
    RUN_TEST(test_a_walked_triangle_with_one_colour_level_difference_interpolates);
    RUN_TEST(test_a_tiny_solid_triangle_takes_its_face_colour);
    RUN_TEST(test_a_door_and_its_complement_together_fill_what_a_plain_triangle_fills_once);
    RUN_TEST(test_bistro_sliver_writer_matches_fill_coverage);
    RUN_TEST(test_a_door_and_its_complement_split_a_solid_triangle_in_its_face_colour);
    RUN_TEST(test_a_mask_drawing_every_pixel_of_its_tile_fills_what_a_plain_triangle_fills);
    RUN_TEST(test_a_door_over_nearer_depth_leaves_that_depth_and_colour);
    RUN_TEST(test_writers_run_only_over_the_pixels_a_door_leaves_open);
    RUN_TEST(test_a_window_of_rows_matches_the_same_rows_of_a_full_draw);
    RUN_TEST(test_colours_stay_within_the_vertex_range_even_at_the_edges);
    RUN_TEST(test_an_axis_aligned_square_fills_exactly_the_centres_inside_it);
    RUN_TEST(test_a_tiny_triangle_takes_the_average_of_its_corners);
    RUN_TEST(test_a_steep_sliver_puts_no_pixel_nearer_than_its_nearest_corner);
    RUN_TEST(test_every_triangle_covers_exactly_the_centres_the_top_left_rule_gives);
    RUN_TEST(test_small_shaded_triangles_keep_their_planes_in_range_in_any_window);
    RUN_TEST(test_a_mesh_of_small_and_large_triangles_fills_every_pixel_exactly_once);
    RUN_TEST(test_windows_of_columns_match_a_whole_draw_which_cuts_no_triangle);
    RUN_TEST(test_a_triangle_drawn_over_nearer_depth_writes_exactly_what_it_would_alone);
    RUN_TEST(test_a_guard_band_sliver_draws_its_centres_in_one_window_or_two);
    RUN_TEST(test_the_bound_is_the_greatest_depth_whichever_way_the_plane_slopes);
    RUN_TEST(test_a_span_start_clamped_up_from_below_zero_still_bounds_the_span);
    RUN_TEST(test_one_open_pixel_anywhere_in_the_box_draws_the_triangle);
    RUN_TEST(test_a_triangle_hidden_in_one_window_still_draws_in_the_other);
    RUN_TEST(test_a_plane_behind_a_wall_is_hidden_and_one_reaching_past_it_is_not);
    RUN_TEST(test_a_plane_below_zero_at_a_corner_is_bounded_by_its_lift);
    RUN_TEST(test_a_plane_is_in_range_exactly_when_every_centre_of_its_box_is);
    RUN_TEST(test_triangles_behind_a_nearer_wall_leave_colour_and_depth_untouched);
    RUN_TEST(test_a_window_holding_a_few_rows_of_a_tall_sliver_draws_them_as_the_whole_does);
    RUN_TEST(test_a_triangle_with_corners_past_the_snap_range_fills_its_centres);
    RUN_TEST(test_a_triangle_whose_only_centre_is_at_a_window_edge_is_drawn);
#if R3D_PATHS
    RUN_TEST(test_a_mesh_beside_a_window_is_dropped_before_its_fill);
#endif
    RUN_TEST(test_a_cluster_writes_no_depth_nearer_than_its_limit);
    RUN_TEST(test_a_cluster_behind_drawn_depth_is_hidden_and_draws_nothing);
    RUN_TEST(test_an_unbounded_cluster_is_never_hidden);
    RUN_TEST(test_a_sliver_over_depth_above_its_limit_draws_nothing);
    RUN_TEST(test_a_not_nearer_pixel_on_the_box_edge_keeps_the_cluster_and_just_outside_does_not);
    RUN_TEST(test_a_row_window_narrower_than_the_cluster_tests_the_clipped_box);
    RUN_TEST(test_large_steep_triangles_write_no_depth_past_their_limit);
    RUN_TEST(test_rebuilt_and_fast_triangles_sharing_edges_fill_every_pixel_once);

    RUN_TEST(test_a_counter_clockwise_face_toward_the_camera_is_drawn);
    RUN_TEST(test_a_lens_fitted_to_half_the_width_keeps_the_view);
    RUN_TEST(test_a_face_turned_away_is_culled_unless_double_sided);
    RUN_TEST(test_a_cluster_behind_the_camera_is_culled);
    RUN_TEST(test_a_floor_crossing_the_near_plane_draws_only_below_the_horizon);
    RUN_TEST(test_a_mesh_with_face_colours_draws_each_triangle_in_its_own);
    RUN_TEST(test_face_colours_survive_a_triangle_clipped_by_the_near_plane);
    RUN_TEST(test_a_point_up_and_right_lands_up_and_right_in_every_quarter);
    RUN_TEST(test_a_triangle_cut_by_the_near_plane_draws_the_whole_quad_left_in_front);
    RUN_TEST(test_colour_along_the_near_cut_is_interpolated_to_the_cut);
    RUN_TEST(test_a_double_sided_triangle_cut_by_the_near_plane_draws_from_behind);
    RUN_TEST(test_a_double_sided_face_seen_from_behind_shows_its_back_colours);
    RUN_TEST(test_a_double_sided_flat_face_seen_from_behind_fills_with_its_back_face_colours);
    RUN_TEST(test_a_double_sided_triangle_cut_by_the_near_plane_shows_its_back_colours_from_behind);
    RUN_TEST(test_drawing_a_window_with_cluster_rows_matches_a_full_draw);
    RUN_TEST(test_a_triangle_over_any_side_of_the_screen_is_drawn);

    RUN_TEST(test_the_frame_workspace_is_aligned);
    RUN_TEST(test_the_frame_carves_its_scratch_without_overlap);
    RUN_TEST(test_the_two_core_frame_matches_one_full_draw);
    RUN_TEST(test_cull_off_keeps_every_cluster);
    RUN_TEST(test_a_near_part_hides_a_far_part_listed_first);
    RUN_TEST(test_overlapping_roots_behind_the_eye_still_sort_near_first);
    RUN_TEST(test_backdrop_surrounding_eye_sorts_after_foreground);
    RUN_TEST(test_two_near_boxes_do_not_pull_far_bulk_before_one_box);
    RUN_TEST(test_nearest_of_two_boxes_precedes_upper_median_of_four);
    RUN_TEST(test_equal_depths_keep_census_order_at_the_sort_boundary);
    RUN_TEST(test_census_without_hidden_skip_has_no_instance_order);
    RUN_TEST(test_a_census_list_draws_what_raster_draw_draws_at_any_size);
    RUN_TEST(test_a_census_list_steps_by_each_instances_own_mesh);
    RUN_TEST(test_a_census_that_moves_the_depth_scale_redraws_every_row);
    RUN_TEST(test_batched_copies_draw_what_one_instance_at_a_time_draws);
    RUN_TEST(test_batch_count_keeps_empty_batches_and_the_clearing_draw);
    RUN_TEST(test_a_destination_of_the_same_size_is_a_copy);
    RUN_TEST(test_a_fractional_destination_upscales_a_drawn_frame);
    RUN_TEST(test_a_tile_holds_its_minimum_depth_not_its_maximum);
    RUN_TEST(test_one_empty_pixel_empties_its_tile_at_any_position_and_only_its_tile);
    RUN_TEST(test_the_partial_tiles_at_the_right_and_bottom_are_reduced_within_the_frame);
    RUN_TEST(test_the_nearest_depth_is_the_brightest_and_the_farthest_the_darkest);
    RUN_TEST(test_a_frame_of_one_depth_is_one_grey_and_empty_is_no_grey);
    RUN_TEST(test_the_range_ignores_empty_pixels_and_survives_none_or_one_drawn);
    RUN_TEST(test_show_reads_the_depth_of_the_frame_just_rendered_and_leaves_it_alone);
    RUN_TEST(test_a_batch_below_the_fork_vertices_transforms_without_forking);
    RUN_TEST(test_the_transform_split_is_the_shortest_prefix_holding_its_share_of_the_vertices);
    RUN_TEST(test_parts_split_as_their_clusters_in_order);
    RUN_TEST(test_draw_weight_sums_triangle_rows_across_parts);
    RUN_TEST(test_the_draw_split_of_no_work_is_the_middle_row);
    RUN_TEST(test_the_draw_split_falls_inside_the_rows_the_work_covers);
}

#undef RUN_TEST

SUITE_REGISTER(run_r3d_lit_suite);
