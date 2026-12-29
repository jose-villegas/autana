#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "collections/bits.h"
#include "image/pixel/rgb565.h"
#include "math/scalar/rng.h"
#include "render/curve/r3d_curve_draw.h"
#include "render/curve/r3d_curve_lod.h"
#include "render/lod/r3d_lod.h"
#include "render/path/r3d_path.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_span_internal.h"
#include "render/raster.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "unity.h"

#define SIZE                32
#define PIXELS              (SIZE * SIZE)
#define MID                 (SIZE / 2)
#define SCALE               100
#define FAR_Z               500
#define RED                 RGB565BE(0xFF0000)
#define BLUE                RGB565BE(0x0000FF)
#define BACKGROUND          RGB565BE(0x102030)
#define SEGMENT_HALF_LENGTH 40
#define FADE_RADIUS         1
#define WIDE_RADIUS         15
#define TEST_NEAR           1.0F
#define SKIP_KNOTS          10
#define SKIP_DEPTH_FACTOR   10
#define FADE_SHARE          102
#define VIEW_DISTANCE       400
#define ABOVE_AXIS          60

static gfx_color_t* color;
static uint16_t* depth;

static void
cleanup(void) {
    free(color);
    free(depth);
    color = NULL;
    depth = NULL;
}

static r3d_span_target_t
fixture(void) {
    if (color == NULL) {
        color = malloc(PIXELS * sizeof(*color));
        depth = malloc(PIXELS * sizeof(*depth));
    }
    suite_set_test_cleanup(cleanup);
    TEST_ASSERT_NOT_NULL(color);
    TEST_ASSERT_NOT_NULL(depth);
    for (int i = 0; i < PIXELS; i++) {
        color[i] = BACKGROUND;
        depth[i] = 0;
    }
    r3d_span_target_t target = r3d_span_target(color, depth, SIZE, 0, SIZE);
    target.clear = BACKGROUND;
    return target;
}

static r3d_lens_t
lens(void) {
    r3d_lens_t result = {.m = mat4f_identity(), .width = SIZE, .height = SIZE, .depth_near = TEST_NEAR};
    result.project = (projectf_t){1, -1, MID, MID + 0.5F, TEST_NEAR};
    result.m.m[0][0] = SCALE;
    result.m.m[1][1] = SCALE;
    return result;
}

/* Both passes, as the raster draws them: opaque segments, then faded ones. */
static void
draw_set(r3d_curve_set_t set, const r3d_lens_t* camera, const r3d_span_target_t* target) {
    const size_t capacity = r3d_curve_knot_count(set) - (size_t)set.curve_count;
    r3d_curve_segment_t* segments = malloc(capacity * (sizeof(*segments) + sizeof(uint16_t)));
    TEST_ASSERT_NOT_NULL(segments);
    raster_curve_storage_t storage = {0};
    r3d_curve_clip_t clip = {.next = &storage.clipped[0]};
    const r3d_curve_prepare_t setup = {.lens = camera, .radius_scale = r3d_curve_radius_scale(camera), .clip = &clip};
    int count = 0;
    for (int i = 0; i < set.curve_count; i++) {
        count += r3d_curve_prepare(set, i, &setup, segments + count, set.curves[i].count - 1);
    }
    uint16_t* order = (uint16_t*)(segments + capacity);
    r3d_curve_draw_list_t list = {segments, order, 0};
    r3d_curve_order(&list, (const int[]){0, count}, (const int[]){count, 0});
    r3d_curve_draw_list(&list, target);
    raster_curve_storage_free(&storage);
    free(segments);
}

static void
draw(const r3d_span_target_t* target, const r3d_curve_knot_t* knots, int count) {
    const r3d_curve_t curve = {
        .count = (uint16_t)count, .lo = {INT16_MIN, INT16_MIN, INT16_MIN}, .hi = {INT16_MAX, INT16_MAX, INT16_MAX}};
    const r3d_curve_set_t curves = {&curve, knots, 1};
    const r3d_lens_t camera = lens();
    draw_set(curves, &camera, target);
}

static int
changed(void) {
    int count = 0;
    for (int i = 0; i < PIXELS; i++) {
        count += color[i] != BACKGROUND;
    }
    return count;
}

static void
test_curve_subpixel_fade(void) {
    const r3d_span_target_t target = fixture();
    const r3d_curve_knot_t knots[] = {{-SEGMENT_HALF_LENGTH, 0, FAR_Z, FADE_RADIUS, RED},
                                      {SEGMENT_HALF_LENGTH, 0, FAR_Z, FADE_RADIUS, RED}};
    draw(&target, knots, 2);
    TEST_ASSERT_EQUAL_HEX16(rgb565be_mix(BACKGROUND, RED, FADE_SHARE), color[MID * SIZE + MID]);
    TEST_ASSERT_EQUAL_INT((2 * SEGMENT_HALF_LENGTH * SCALE / FAR_Z) + 1, changed());
    for (int i = 0; i < PIXELS; i++) {
        if (i / SIZE != MID) {
            TEST_ASSERT_EQUAL_HEX16(BACKGROUND, color[i]);
        }
        /* Over empty depth a faded pixel takes its depth, or the picture would show the clear colour there. */
        TEST_ASSERT_EQUAL(color[i] != BACKGROUND, depth[i] != 0);
    }
}

static void
test_curve_wide_segment(void) {
    const r3d_span_target_t target = fixture();
    const r3d_curve_knot_t knots[] = {{-SEGMENT_HALF_LENGTH, 0, FAR_Z, WIDE_RADIUS, RED},
                                      {SEGMENT_HALF_LENGTH, 0, FAR_Z, WIDE_RADIUS, RED}};
    draw(&target, knots, 2);
    for (int y = MID - 2; y <= MID + 2; y++) {
        TEST_ASSERT_EQUAL_HEX16(RED, color[y * SIZE + MID]);
        TEST_ASSERT_GREATER_THAN_UINT16(0, depth[y * SIZE + MID]);
    }
    TEST_ASSERT_EQUAL_HEX16(BACKGROUND, color[(MID - 4) * SIZE + MID]);
}

static void
test_curve_occlusion(void) {
    const r3d_span_target_t target = fixture();
    for (int i = 0; i < PIXELS; i++) {
        depth[i] = R3D_DEPTH_NEAREST;
    }
    const r3d_curve_knot_t knots[] = {{-SEGMENT_HALF_LENGTH, 0, FAR_Z, FADE_RADIUS, RED},
                                      {SEGMENT_HALF_LENGTH, 0, FAR_Z, FADE_RADIUS, RED}};
    draw(&target, knots, 2);
    TEST_ASSERT_EQUAL_INT(0, changed());
    for (int y = 0; y < SIZE; y++) {
        for (int x = MID; x < SIZE; x++) {
            depth[y * SIZE + x] = 0;
        }
    }
    draw(&target, knots, 2);
    TEST_ASSERT_GREATER_THAN_INT(0, changed());
    for (int y = 0; y < SIZE; y++) {
        for (int x = 0; x < MID; x++) {
            TEST_ASSERT_EQUAL_HEX16(BACKGROUND, color[y * SIZE + x]);
        }
    }
}

static void
test_curve_end_on(void) {
    const r3d_span_target_t target = fixture();
    const r3d_curve_knot_t knots[] = {{0, 0, FAR_Z, FADE_RADIUS, RED}, {0, 0, FAR_Z * 2, FADE_RADIUS, RED}};
    draw(&target, knots, 2);
    TEST_ASSERT_GREATER_THAN_INT(0, changed());
    TEST_ASSERT_LESS_OR_EQUAL_INT(2, changed());
    TEST_ASSERT_NOT_EQUAL(RED, color[MID * SIZE + MID - 1]);
}

/* A pole tapering away from the camera shows its near end: one square, not a wedge narrowing to the far radius. */
static void
test_curve_end_on_taper_draws_the_near_square(void) {
    const r3d_span_target_t target = fixture();
    const r3d_curve_knot_t knots[] = {{0, 0, FAR_Z, WIDE_RADIUS, RED}, {0, 0, FAR_Z * 3, WIDE_RADIUS, RED}};
    draw(&target, knots, 2);
    const int half = WIDE_RADIUS * SCALE / FAR_Z;
    const int corner = half - 1;
    for (int y = MID - corner; y <= MID + corner; y++) {
        for (int x = MID - corner; x <= MID + corner; x++) {
            TEST_ASSERT_EQUAL_HEX16(RED, color[(y * SIZE) + x]);
            TEST_ASSERT_EQUAL_UINT16(depth[(MID * SIZE) + MID], depth[(y * SIZE) + x]);
        }
    }
    TEST_ASSERT_EQUAL_HEX16(BACKGROUND, color[(MID * SIZE) + MID + half + 1]);
}

static void
test_curve_near_crossing(void) {
    const r3d_span_target_t target = fixture();
    const r3d_curve_knot_t knots[] = {{0, 0, -FAR_Z, 0, BLUE}, {SEGMENT_HALF_LENGTH, 0, FAR_Z, FADE_RADIUS, RED}};
    draw(&target, knots, 2);
    TEST_ASSERT_GREATER_THAN_INT(0, changed());
    for (int i = 0; i < PIXELS; i++) {
        if (i / SIZE < MID - 1 || i / SIZE > MID + 1 || i % SIZE < MID) {
            TEST_ASSERT_EQUAL_HEX16(BACKGROUND, color[i]);
        }
    }
}

/* A copy of the fixture's colour and depth, to draw again and compare. */
typedef struct {
    gfx_color_t* color;
    uint16_t* depth;
} picture_t;

static picture_t
picture_new(void) {
    const picture_t picture = {malloc(PIXELS * sizeof(*color)), malloc(PIXELS * sizeof(*depth))};
    TEST_ASSERT_NOT_NULL(picture.color);
    TEST_ASSERT_NOT_NULL(picture.depth);
    return picture;
}

static void
picture_keep(const picture_t* picture) {
    memcpy(picture->color, color, PIXELS * sizeof(*color));
    memcpy(picture->depth, depth, PIXELS * sizeof(*depth));
}

static void
picture_expect(const picture_t* picture) {
    TEST_ASSERT_EQUAL_MEMORY(picture->color, color, PIXELS * sizeof(*color));
    TEST_ASSERT_EQUAL_MEMORY(picture->depth, depth, PIXELS * sizeof(*depth));
}

static void
picture_free(picture_t picture) {
    free(picture.color);
    free(picture.depth);
}

/* Draws `segment` into the fixture as two bands of rows, each its own target. */
static __attribute__((noinline)) void
draw_segment_halves(const r3d_curve_segment_t* segment) {
    for (int first = 0; first < SIZE; first += MID) {
        r3d_span_target_t target =
            r3d_span_target(color + first * SIZE, depth + first * SIZE, SIZE, first, first + MID);
        target.clear = BACKGROUND;
        r3d_curve_draw_segment(segment, &target);
    }
}

static void
test_curve_cover_solid_parity(void) {
    const r3d_span_target_t target = fixture();
    const picture_t expected = picture_new();
    for (int size = 1; size < MID; size++) {
        const r3d_span_vertex_t a = {MID * R3D_SUBPIXEL, MID * R3D_SUBPIXEL, 0.5F, UINT8_MAX, 0, 0};
        r3d_span_vertex_t b = a, c = a;
        b.x += size * R3D_SUBPIXEL;
        c.y += size * R3D_SUBPIXEL;
        (void)fixture();
        r3d_span_triangle_solid(&target, &a, &b, &c, RED);
        picture_keep(&expected);
        (void)fixture();
        r3d_span_triangle_cover(&target, &a, &b, &c, RED, R3D_SPAN_COVERAGE_FULL);
        picture_expect(&expected);
    }
    picture_free(expected);
}

enum { LINE_CASES = 5 };

/* Ends at pixel centres, so a line covers every major pixel from one end to the other. */
static const int line_cases[LINE_CASES][4] = {
    {12, 4, 16, 26}, {10, 4, 10, 24}, {4, 4, 20, 20}, {8, 26, 12, 6}, {14, 6, 8, 26}};

static void
line_ends(const int example[4], r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS]) {
    for (int i = 0; i < R3D_SPAN_LINE_ENDS; i++) {
        ends[i] =
            (r3d_span_ribbon_vertex_t){(int16_t)((example[2 * i] * R3D_SUBPIXEL) + (R3D_SUBPIXEL / 2)),
                                       (int16_t)((example[(2 * i) + 1] * R3D_SUBPIXEL) + (R3D_SUBPIXEL / 2)), 0.5F};
    }
}

static void
test_a_line_draws_one_pixel_per_major_axis_step(void) {
    const gfx_color_t paint = rgb565be_mix(BACKGROUND, RED, FADE_SHARE);
    for (int i = 0; i < LINE_CASES; i++) {
        const int* example = line_cases[i];
        const int lo = mathi_min(example[1], example[3]);
        const int hi = mathi_max(example[1], example[3]);
        for (int transpose = 0; transpose < 2; transpose++) {
            const r3d_span_target_t target = fixture();
            r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS];
            const int coordinates[] = {example[transpose], example[!transpose], example[2 + transpose],
                                       example[2 + !transpose]};
            line_ends(coordinates, ends);
            r3d_span_line(&target, ends, RED, FADE_SHARE, transpose);
            TEST_ASSERT_EQUAL_INT(hi - lo + 1, changed());
            for (int major = 0; major < SIZE; major++) {
                int drawn = 0;
                for (int minor = 0; minor < SIZE; minor++) {
                    const int pixel = transpose ? minor * SIZE + major : major * SIZE + minor;
                    drawn += color[pixel] == paint;
                }
                TEST_ASSERT_EQUAL_INT(major >= lo && major <= hi, drawn);
            }
            TEST_ASSERT_EQUAL_HEX16(paint, color[coordinates[1] * SIZE + coordinates[0]]);
            TEST_ASSERT_EQUAL_HEX16(paint, color[coordinates[3] * SIZE + coordinates[2]]);
        }
    }
}

static r3d_curve_segment_t
line_segment_of(const int example[4]) {
    r3d_curve_segment_t line = {.right = SIZE,
                                .end_row = SIZE,
                                .count = R3D_SPAN_LINE_ENDS,
                                .color = RED,
                                .coverage = FADE_SHARE,
                                .depth = UINT16_MAX / 2};
    line_ends(example, line.corners);
    return line;
}

static void
test_a_faded_line_blends_over_clear_and_drawn_pixels(void) {
    const r3d_span_target_t target = fixture();
    r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS];
    line_ends(line_cases[1], ends);
    const int empty = line_cases[1][1] * SIZE + line_cases[1][0];
    const int drawn = empty + SIZE;
    const int occluded = drawn + SIZE;
    const uint16_t incoming = (uint16_t)((int32_t)(ends[0].z * (float)R3D_SPAN_DEPTH_MAX) >> R3D_DEPTH_SHIFT);
    const uint16_t behind = incoming - 1;
    color[empty] = color[drawn] = color[occluded] = BLUE;
    depth[drawn] = behind;
    depth[occluded] = incoming;

    r3d_span_line(&target, ends, RED, FADE_SHARE, false);

    TEST_ASSERT_EQUAL_UINT16(rgb565be_mix(BACKGROUND, RED, FADE_SHARE), color[empty]);
    TEST_ASSERT_EQUAL_UINT16(incoming, depth[empty]);
    TEST_ASSERT_EQUAL_UINT16(rgb565be_mix(BLUE, RED, FADE_SHARE), color[drawn]);
    TEST_ASSERT_EQUAL_UINT16(behind, depth[drawn]);
    TEST_ASSERT_EQUAL_UINT16(BLUE, color[occluded]);
    TEST_ASSERT_EQUAL_UINT16(incoming, depth[occluded]);
}

static void
test_a_line_drawn_in_two_bands_equals_the_whole_line(void) {
    const picture_t whole = picture_new();
    for (int i = 0; i < LINE_CASES; i++) {
        const r3d_curve_segment_t line = line_segment_of(line_cases[i]);
        const r3d_span_target_t target = fixture();
        r3d_span_line(&target, line.corners, RED, FADE_SHARE, false);
        picture_keep(&whole);
        (void)fixture();
        draw_segment_halves(&line);
        picture_expect(&whole);
    }
    picture_free(whole);
}

static const float column_cases[][4] = {
    {4.5F, 4.0F, 20.5F, 12.0F},     {4.5F, 18.0F, 20.5F, 10.0F},    {4.5F, 8.0F, 20.5F, 16.0F},
    {4.5F, 16.0F, 20.5F, 8.0F},     {2.25F, 6.5F, 29.75F, 19.25F},  {2.25F, 19.25F, 29.75F, 6.5F},
    {0.5F, 15.0F, 31.5F, 16.0625F}, {0.5F, 16.0625F, 31.5F, 15.0F}, {4.0F, 0.0F, 20.0F, 0.0F},
    {4.0F, 31.5F, 20.0F, 31.5F},    {5.5F, 8.125F, 12.5F, 8.75F},
};

static const unsigned line_coverages[] = {FADE_SHARE, R3D_SPAN_COVERAGE_OPAQUE};

static void
column_ends(const float example[4], bool transpose, r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS]) {
    const int minor = transpose;
    for (int i = 0; i < R3D_SPAN_LINE_ENDS; i++) {
        ends[i] = (r3d_span_ribbon_vertex_t){(int16_t)r3d_span_snap(example[2 * i + minor]),
                                             (int16_t)r3d_span_snap(example[2 * i + !minor]), (float)(i + 1) / 4.0F};
    }
}

static r3d_span_target_t
line_band(int first, int end) {
    r3d_span_target_t band = r3d_span_target(color + first * SIZE, depth + first * SIZE, SIZE, first, end);
    band.clear = BACKGROUND;
    return band;
}

static void
check_masked_line_band(const picture_t* whole, const r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS],
                       unsigned coverage, bool columns, int first, int end) {
    (void)fixture();
    for (int p = 0; p < PIXELS; p++) {
        if (p / SIZE < first || p / SIZE >= end) {
            color[p] = BLUE;
        }
    }
    const r3d_span_target_t band = line_band(first, end);
    r3d_span_line(&band, ends, RED, coverage, columns);
    for (int p = 0; p < PIXELS; p++) {
        const bool inside = p / SIZE >= first && p / SIZE < end;
        TEST_ASSERT_EQUAL_HEX16(inside ? whole->color[p] : BLUE, color[p]);
        TEST_ASSERT_EQUAL_HEX16(inside ? whole->depth[p] : R3D_DEPTH_EMPTY, depth[p]);
    }
}

static void
test_lines_in_bands_match_the_masked_picture(void) {
    static const int bands[][2] = {{0, 1}, {4, 5}, {5, 6}, {8, 9}, {8, 16}, {15, 16}, {16, 23}, {31, SIZE}};

    static const struct {
        unsigned coverage;
        bool columns;
    } variants[] = {
        {FADE_SHARE, true},
        {R3D_SPAN_COVERAGE_OPAQUE, true},
        {FADE_SHARE, false},
        {R3D_SPAN_COVERAGE_OPAQUE, false},
    };

    const picture_t whole = picture_new();
    for (size_t i = 0; i < sizeof(column_cases) / sizeof(column_cases[0]); i++) {
        for (size_t v = 0; v < sizeof(variants) / sizeof(variants[0]); v++) {
            const bool columns = variants[v].columns;
            const unsigned coverage = variants[v].coverage;
            r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS];
            column_ends(column_cases[i], !columns, ends);
            const r3d_span_target_t target = fixture();
            r3d_span_line(&target, ends, RED, coverage, columns);
            TEST_ASSERT_GREATER_THAN_INT(0, changed());
            picture_keep(&whole);
            for (size_t b = 0; b < sizeof(bands) / sizeof(bands[0]); b++) {
                check_masked_line_band(&whole, ends, coverage, columns, bands[b][0], bands[b][1]);
            }
        }
    }
    picture_free(whole);
}

static void
test_column_lines_match_across_two_bands(void) {
    static const int cuts[] = {1, 5, 8, 16, 23, SIZE - 1};
    const picture_t whole = picture_new();
    for (size_t i = 0; i < sizeof(column_cases) / sizeof(column_cases[0]); i++) {
        r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS];
        column_ends(column_cases[i], false, ends);
        for (size_t c = 0; c < sizeof(line_coverages) / sizeof(line_coverages[0]); c++) {
            const r3d_span_target_t target = fixture();
            r3d_span_line(&target, ends, RED, line_coverages[c], true);
            picture_keep(&whole);
            for (size_t b = 0; b < sizeof(cuts) / sizeof(cuts[0]); b++) {
                (void)fixture();
                const r3d_span_target_t top = line_band(0, cuts[b]);
                const r3d_span_target_t bottom = line_band(cuts[b], SIZE);
                r3d_span_line(&top, ends, RED, line_coverages[c], true);
                r3d_span_line(&bottom, ends, RED, line_coverages[c], true);
                picture_expect(&whole);
            }
        }
    }
    picture_free(whole);
}

static void
test_reversing_line_ends_keeps_color_and_depth(void) {
    const picture_t whole = picture_new();
    for (size_t i = 0; i < sizeof(column_cases) / sizeof(column_cases[0]); i++) {
        for (int axis = 0; axis < 2; axis++) {
            r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS];
            column_ends(column_cases[i], axis, ends);
            const r3d_span_target_t target = fixture();
            r3d_span_line(&target, ends, RED, FADE_SHARE, !axis);
            TEST_ASSERT_GREATER_THAN_INT(0, changed());
            picture_keep(&whole);
            (void)fixture();
            r3d_span_line(&target, (const r3d_span_ribbon_vertex_t[]){ends[1], ends[0]}, RED, FADE_SHARE, !axis);
            picture_expect(&whole);
        }
    }
    picture_free(whole);
}

static void
test_column_line_coverage_threshold_respects_depth(void) {
    enum { FARTHER, EQUAL, NEARER, EMPTY, SAMPLES };

    const int example[] = {0, MID, SAMPLES - 1, MID};
    r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS];
    line_ends(example, ends);
    const uint16_t incoming = (uint16_t)(ends[0].z * R3D_DEPTH_NEAREST);
    const uint16_t initial[] = {incoming - 1, incoming, incoming + 1, R3D_DEPTH_EMPTY};
    const unsigned coverages[] = {FADE_SHARE, R3D_SPAN_COVERAGE_FULL, R3D_SPAN_COVERAGE_OPAQUE};
    for (size_t i = 0; i < sizeof(coverages) / sizeof(coverages[0]); i++) {
        const r3d_span_target_t target = fixture();
        for (int x = 0; x < SAMPLES; x++) {
            depth[MID * SIZE + x] = initial[x];
            color[MID * SIZE + x] = BLUE;
        }
        const unsigned coverage = coverages[i];
        r3d_span_line(&target, ends, RED, coverage, true);
        const bool solid = coverage > R3D_SPAN_COVERAGE_FULL;
        TEST_ASSERT_EQUAL_HEX16(solid ? RED : rgb565be_mix(BLUE, RED, (uint8_t)coverage), color[MID * SIZE + FARTHER]);
        TEST_ASSERT_EQUAL_HEX16(solid ? incoming : initial[FARTHER], depth[MID * SIZE + FARTHER]);
        TEST_ASSERT_EQUAL_HEX16(solid ? RED : rgb565be_mix(BACKGROUND, RED, (uint8_t)coverage),
                                color[MID * SIZE + EMPTY]);
        TEST_ASSERT_EQUAL_HEX16(incoming, depth[MID * SIZE + EMPTY]);
        for (int x = EQUAL; x <= NEARER; x++) {
            TEST_ASSERT_EQUAL_HEX16(BLUE, color[MID * SIZE + x]);
            TEST_ASSERT_EQUAL_HEX16(initial[x], depth[MID * SIZE + x]);
        }
    }
}

static void
test_short_column_lines_cover_their_endpoint_pixels(void) {
    enum { MAX_COLUMNS = 3 };

    for (int n = 1; n <= MAX_COLUMNS; n++) {
        for (int offset = 0; offset <= R3D_SPAN_HALF_PIXEL; offset += R3D_SPAN_HALF_PIXEL) {
            const r3d_span_target_t target = fixture();
            const r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS] = {
                {MID * R3D_SUBPIXEL + offset, MID * R3D_SUBPIXEL + offset, 0.5F},
                {(MID + n - 1) * R3D_SUBPIXEL + offset, MID * R3D_SUBPIXEL + offset, 0.5F},
            };
            r3d_span_line(&target, ends, RED, R3D_SPAN_COVERAGE_OPAQUE, true);
            TEST_ASSERT_EQUAL_INT(n, changed());
            const int first = MID - (offset == 0);
            for (int p = 0; p < PIXELS; p++) {
                const bool on_line = p / SIZE == MID && p % SIZE >= first && p % SIZE < first + n;
                TEST_ASSERT_EQUAL_HEX16(on_line ? RED : BACKGROUND, color[p]);
                TEST_ASSERT_EQUAL_HEX16(on_line ? (uint16_t)(ends[0].z * R3D_DEPTH_NEAREST) : R3D_DEPTH_EMPTY,
                                        depth[p]);
            }
        }
    }
}

static void
test_clipped_row_lines_match_a_wider_picture(void) {
    enum { ROW_WIDTH = SIZE / 2, WIDE_SIZE = 3 * ROW_WIDTH, PAST = 4 };

    static const float cases[][4] = {
        {2.5F, -PAST, SIZE - 2.5F, PAST},
        {2.5F, ROW_WIDTH - PAST, SIZE - 2.5F, ROW_WIDTH + PAST},
        {2.5F, -PAST, SIZE - 2.5F, ROW_WIDTH + PAST},
        {2.5F, ROW_WIDTH + PAST, SIZE - 2.5F, ROW_WIDTH - PAST},
    };
    uint16_t* buffers = calloc(2 * WIDE_SIZE * SIZE, sizeof(*buffers));
    TEST_ASSERT_NOT_NULL(buffers);
    uint16_t* wide_depth = buffers + WIDE_SIZE * SIZE;
    r3d_span_target_t wide = r3d_span_target(buffers, wide_depth, WIDE_SIZE, 0, SIZE);
    wide.clear = BACKGROUND;
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        (void)fixture();
        r3d_span_target_t target = r3d_span_target(color, depth, ROW_WIDTH, 0, SIZE);
        target.clear = BACKGROUND;
        r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS];
        column_ends(cases[i], true, ends);
        r3d_span_line(&target, ends, RED, FADE_SHARE, false);
        for (int p = 0; p < WIDE_SIZE * SIZE; p++) {
            buffers[p] = BACKGROUND;
            wide_depth[p] = R3D_DEPTH_EMPTY;
        }
        for (int k = 0; k < R3D_SPAN_LINE_ENDS; k++) {
            ends[k].x += ROW_WIDTH * R3D_SUBPIXEL;
        }
        r3d_span_line(&wide, ends, RED, FADE_SHARE, false);
        for (int y = 0; y < SIZE; y++) {
            TEST_ASSERT_EQUAL_HEX16_ARRAY(buffers + y * WIDE_SIZE + ROW_WIDTH, color + y * ROW_WIDTH, ROW_WIDTH);
            TEST_ASSERT_EQUAL_HEX16_ARRAY(wide_depth + y * WIDE_SIZE + ROW_WIDTH, depth + y * ROW_WIDTH, ROW_WIDTH);
        }
    }
    free(buffers);
}

static void
test_a_line_behind_nearer_depth_leaves_those_pixels(void) {
    const r3d_span_target_t target = fixture();
    for (int i = 0; i < MID * SIZE; i++) {
        depth[i] = UINT16_MAX;
    }
    r3d_span_ribbon_vertex_t ends[R3D_SPAN_LINE_ENDS];
    line_ends(line_cases[1], ends);
    r3d_span_line(&target, ends, RED, R3D_SPAN_COVERAGE_OPAQUE, false);
    TEST_ASSERT_EQUAL_INT(line_cases[1][3] - MID + 1, changed());
    for (int y = 0; y < MID; y++) {
        TEST_ASSERT_EQUAL_UINT16(BACKGROUND, color[(y * SIZE) + line_cases[1][0]]);
    }
}

#if R3D_PATHS
static void
test_a_segment_behind_everything_in_its_box_is_skipped(void) {
    const r3d_curve_segment_t line = line_segment_of(line_cases[1]);
    const int on_line = (line_cases[1][1] * SIZE) + line_cases[1][0];
    for (int open = 0; open < 2; open++) {
        const r3d_span_target_t target = fixture();
        for (int i = 0; i < PIXELS; i++) {
            depth[i] = line.depth + 1;
        }
        if (open) {
            depth[on_line] = R3D_DEPTH_EMPTY;
        }
        const uint64_t before = r3d_path_hits("curve.segments_hidden");
        r3d_curve_draw_segment(&line, &target);
        TEST_ASSERT_EQUAL_INT(open, changed());
        TEST_ASSERT_EQUAL_UINT(1 - open, r3d_path_hits("curve.segments_hidden") - before);
    }
}
#endif

/* The line projects onto the edge between two columns and draws in the right one, the only one open. */
static void
test_a_line_on_a_pixel_edge_shows_through_its_column(void) {
    const r3d_curve_knot_t knots[] = {
        {0, (int16_t)(SIZE * FAR_Z / SCALE), FAR_Z, FADE_RADIUS, RED},
        {0, (int16_t)(-SIZE * FAR_Z / SCALE), FAR_Z, FADE_RADIUS, RED},
    };
    const r3d_span_target_t target = fixture();
    for (int i = 0; i < PIXELS; i++) {
        depth[i] = i % SIZE == MID ? R3D_DEPTH_EMPTY : UINT16_MAX;
    }
    draw(&target, knots, 2);
    TEST_ASSERT_EQUAL_INT(SIZE, changed());
}

/* Past both edges and deeper at one end: a pixel's depth is the segment's own at that row, not the clipped ends'. */
static void
test_a_clipped_tilted_line_steps_its_depth(void) {
    enum { NEAR_END_Z = FAR_Z / 2, FAR_END_Z = 2 * FAR_Z, ROUNDING = 2 };

    const float near_depth = R3D_DEPTH_NEAREST * TEST_NEAR / NEAR_END_Z;
    const float far_depth = R3D_DEPTH_NEAREST * TEST_NEAR / FAR_END_Z;
    for (int side = -1; side <= 1; side += 2) {
        /* Each end projects SIZE rows from the axis. */
        const r3d_curve_knot_t knots[] = {
            {0, (int16_t)(side * SIZE * NEAR_END_Z / SCALE), NEAR_END_Z, FADE_RADIUS, RED},
            {0, (int16_t)(-side * SIZE * FAR_END_Z / SCALE), FAR_END_Z, FADE_RADIUS, RED},
        };
        const r3d_span_target_t target = fixture();
        draw(&target, knots, 2);
        for (int y = 0; y < SIZE; y++) {
            const float from_near = 0.5F - ((float)(side * (y - MID)) / (2 * SIZE));
            const float expected = near_depth + ((far_depth - near_depth) * from_near);
            TEST_ASSERT_FLOAT_WITHIN(ROUNDING, expected, depth[(y * SIZE) + MID]);
        }
    }
}

#if R3D_PATHS
static void
test_coarse_shallow_segment_draws_one_pixel_per_column(void) {
    enum { BEYOND = SIZE * FAR_Z / SCALE, RISE = BEYOND / 4 };

    const r3d_curve_knot_t knots[] = {{-BEYOND, -RISE, FAR_Z, FADE_RADIUS, RED},
                                      {BEYOND, RISE, FAR_Z, FADE_RADIUS, RED}};
    const r3d_curve_t curve = {.count = sizeof knots / sizeof knots[0]};
    const r3d_lens_t camera = lens();
    const r3d_curve_prepare_t setup = {
        .lens = &camera, .radius_scale = r3d_curve_radius_scale(&camera), .tolerance_px = R3D_CURVE_MIN_WIDTH_PX};
    r3d_curve_segment_t segment;
    TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare((r3d_curve_set_t){&curve, knots, 1}, 0, &setup, &segment, 1));
    TEST_ASSERT_EQUAL_INT(R3D_SPAN_LINE_ENDS, segment.count);

    const r3d_span_target_t target = fixture();
    r3d_curve_draw_segment(&segment, &target);
    for (int x = 0; x < SIZE; x++) {
        const float slope = (float)RISE / BEYOND;
        const int expected = (int)(camera.project.cy + (x + 0.5F - camera.project.cx) * slope);
        for (int y = 0; y < SIZE; y++) {
            TEST_ASSERT_EQUAL_INT(y == expected, color[y * SIZE + x] != BACKGROUND);
        }
    }
    const picture_t whole = picture_new();
    picture_keep(&whole);
    (void)fixture();
    draw_segment_halves(&segment);
    picture_expect(&whole);
    picture_free(whole);

    const r3d_curve_knot_t top[] = {{-BEYOND, 0, FAR_Z, FADE_RADIUS, RED}, {BEYOND, 0, FAR_Z, FADE_RADIUS, RED}};
    r3d_lens_t top_camera = camera;
    top_camera.project.cy = 0.0F;
    r3d_curve_prepare_t top_setup = setup;
    top_setup.lens = &top_camera;
    TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare((r3d_curve_set_t){&curve, top, 1}, 0, &top_setup, &segment, 1));
    TEST_ASSERT_EQUAL_INT(R3D_SPAN_LINE_ENDS, segment.count);
    (void)fixture();
    r3d_curve_draw_segment(&segment, &target);
    TEST_ASSERT_EQUAL_INT(SIZE, changed());
    for (int x = 0; x < SIZE; x++) {
        TEST_ASSERT_NOT_EQUAL(BACKGROUND, color[x]);
    }
}

enum { EXACT_Z = 8, EXACT_SCALE = 2, KNOTS_PER_PIXEL = EXACT_Z / EXACT_SCALE };

static r3d_lens_t
exact_segment_lens(void) {
    r3d_lens_t camera = lens();
    camera.m.m[0][0] = camera.m.m[1][1] = EXACT_SCALE;
    camera.project.cx = MID + 0.5F;
    return camera;
}

static void
test_segment_chooses_lines_only_within_the_width_and_length_limits(void) {
    enum {
        AT_LEAST = KNOTS_PER_PIXEL / 2,
        OVER_LEAST = AT_LEAST + 1,
        WIDE = KNOTS_PER_PIXEL,
        ABOVE_VIEW = -MID * KNOTS_PER_PIXEL - 3
    };

    static const struct {
        int16_t ax, ay, bx, by;
        uint16_t ar, br;
        float tolerance;
        bool line;
    } cases[] = {
        {0, 0, 16, 0, AT_LEAST, AT_LEAST, R3D_CURVE_MIN_WIDTH_PX, true},
        {0, 0, 16, 0, AT_LEAST, AT_LEAST, R3D_CURVE_MIN_WIDTH_PX - 0x1p-24F, false},
        {0, 0, 16, 0, AT_LEAST, AT_LEAST, 0.0F, false},
        {0, 0, 16, 0, OVER_LEAST, AT_LEAST, R3D_CURVE_MIN_WIDTH_PX, false},
        {0, 0, 16, 0, AT_LEAST, OVER_LEAST, R3D_CURVE_MIN_WIDTH_PX, false},
        {0, 0, 16, 0, OVER_LEAST, OVER_LEAST, R3D_CURVE_MIN_WIDTH_PX, false},
        {0, 0, KNOTS_PER_PIXEL - 1, 0, AT_LEAST, AT_LEAST, R3D_CURVE_MIN_WIDTH_PX, false},
        {0, 0, KNOTS_PER_PIXEL, 0, AT_LEAST, AT_LEAST, R3D_CURVE_MIN_WIDTH_PX, true},
        {0, 0, 0, 16, AT_LEAST, AT_LEAST, 0.0F, true},
        {0, 0, 0, 16, OVER_LEAST, AT_LEAST, 0.0F, false},
        {0, 0, 0, 16, AT_LEAST, OVER_LEAST, 0.0F, false},
        {0, 0, 0, 16, OVER_LEAST, OVER_LEAST, 1.5F * R3D_CURVE_MIN_WIDTH_PX, true},
        {0, ABOVE_VIEW, 16, ABOVE_VIEW, WIDE, WIDE, 2 * R3D_CURVE_MIN_WIDTH_PX, false},
    };

    const r3d_lens_t camera = exact_segment_lens();
    const r3d_curve_t curve = {.count = R3D_SPAN_LINE_ENDS};
    const r3d_span_target_t target = fixture();
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        const r3d_curve_knot_t knots[] = {{cases[i].ax, cases[i].ay, EXACT_Z, cases[i].ar, RED},
                                          {cases[i].bx, cases[i].by, EXACT_Z, cases[i].br, RED}};
        const r3d_curve_prepare_t setup = {
            .lens = &camera,
            .radius_scale = EXACT_SCALE,
            .tolerance_px = cases[i].tolerance,
        };
        r3d_curve_segment_t segment;
        TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare((r3d_curve_set_t){&curve, knots, 1}, 0, &setup, &segment, 1));
        TEST_ASSERT_EQUAL_INT(cases[i].line, segment.count == R3D_SPAN_LINE_ENDS);
        if (cases[i].ay == ABOVE_VIEW) {
            r3d_curve_draw_segment(&segment, &target);
            TEST_ASSERT_GREATER_THAN_INT(0, changed());
            for (int p = SIZE; p < PIXELS; p++) {
                TEST_ASSERT_EQUAL_HEX16(BACKGROUND, color[p]);
            }
        }
    }
}

static void
test_transposed_segments_have_the_same_coverage(void) {
    enum { LONG = 4 * KNOTS_PER_PIXEL, SHORT = 3 * KNOTS_PER_PIXEL, RADIUS = 1 };

    const r3d_lens_t camera = exact_segment_lens();
    const r3d_curve_prepare_t setup = {
        .lens = &camera,
        .radius_scale = EXACT_SCALE,
        .tolerance_px = R3D_CURVE_MIN_WIDTH_PX,
    };
    const r3d_curve_t curve = {.count = R3D_SPAN_LINE_ENDS};
    static const r3d_curve_knot_t horizontal[] = {{0, 0, EXACT_Z, RADIUS, RED}, {LONG, SHORT, EXACT_Z, RADIUS, RED}};
    static const r3d_curve_knot_t vertical[] = {{0, 0, EXACT_Z, RADIUS, RED}, {SHORT, LONG, EXACT_Z, RADIUS, RED}};
    r3d_curve_segment_t a, b;
    TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare((r3d_curve_set_t){&curve, horizontal, 1}, 0, &setup, &a, 1));
    TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare((r3d_curve_set_t){&curve, vertical, 1}, 0, &setup, &b, 1));
    TEST_ASSERT_EQUAL_INT(R3D_SPAN_LINE_ENDS, a.count);
    TEST_ASSERT_EQUAL_INT(R3D_SPAN_LINE_ENDS, b.count);
    TEST_ASSERT_EQUAL_UINT(a.coverage, b.coverage);
    const float ink = (2.0F * RADIUS * EXACT_SCALE / EXACT_Z) / R3D_CURVE_MIN_WIDTH_PX;
    const float ratio = (float)(5 * KNOTS_PER_PIXEL) / LONG;
    TEST_ASSERT_EQUAL_UINT((unsigned)lroundf(ink * ratio * R3D_SPAN_COVERAGE_FULL), a.coverage);
}

static void
test_near_wide_segment_keeps_its_quad_and_pixels(void) {
    enum { NEAR_Z = FAR_Z / 2, REACH = SEGMENT_HALF_LENGTH / 2 };

    const r3d_curve_knot_t knots[] = {{-REACH, 0, NEAR_Z, WIDE_RADIUS, RED}, {REACH, 0, NEAR_Z, WIDE_RADIUS, RED}};
    const r3d_curve_t curve = {.count = sizeof knots / sizeof knots[0]};
    const r3d_curve_set_t set = {&curve, knots, 1};
    const r3d_lens_t camera = lens();
    r3d_curve_prepare_t setup = {.lens = &camera, .radius_scale = r3d_curve_radius_scale(&camera)};
    const r3d_span_target_t target = fixture();
    r3d_curve_segment_t segment;
    TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare(set, 0, &setup, &segment, 1));
    TEST_ASSERT_TRUE(segment.quad);
    r3d_curve_draw_segment(&segment, &target);
    TEST_ASSERT_GREATER_THAN_INT(0, changed());
    const picture_t expected = picture_new();
    picture_keep(&expected);

    (void)fixture();
    setup.tolerance_px = 2 * R3D_CURVE_MIN_WIDTH_PX;
    TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare(set, 0, &setup, &segment, 1));
    TEST_ASSERT_TRUE(segment.quad);
    r3d_curve_draw_segment(&segment, &target);
    picture_expect(&expected);
    picture_free(expected);
}

enum { RIBBON_CORNERS = 4 };

typedef struct {
    r3d_curve_knot_t knots[2];
    float x[RIBBON_CORNERS], y[RIBBON_CORNERS];
    unsigned share;
} ribbon_case_t;

static __attribute__((noinline)) void
expect_ribbon_quad(const ribbon_case_t* example) {
    const r3d_span_target_t target = fixture();
    r3d_lens_t camera = lens();

    enum { NEAR = 100 };

    camera.project.near_z = NEAR;
    const r3d_curve_t row = {
        .count = 2, .lo = {INT16_MIN, INT16_MIN, INT16_MIN}, .hi = {INT16_MAX, INT16_MAX, INT16_MAX}};
    raster_curve_storage_t storage = {0};
    r3d_curve_clip_t clip = {.next = &storage.clipped[0]};
    const r3d_curve_prepare_t setup = {.lens = &camera, .radius_scale = r3d_curve_radius_scale(&camera), .clip = &clip};
    r3d_curve_segment_t segment;
    TEST_ASSERT_EQUAL_INT(1, r3d_curve_prepare((r3d_curve_set_t){&row, example->knots, 1}, 0, &setup, &segment, 1));
    r3d_span_vertex_t corners[RIBBON_CORNERS];
    for (int j = 0; j < RIBBON_CORNERS; j++) {
        corners[j] = (r3d_span_vertex_t){.x = (int32_t)lroundf(example->x[j] * R3D_SUBPIXEL),
                                         .y = (int32_t)lroundf(example->y[j] * R3D_SUBPIXEL),
                                         .z = segment.corners[j].z};
    }
    const unsigned share = segment.coverage > R3D_SPAN_COVERAGE_FULL ? R3D_SPAN_COVERAGE_FULL : example->share;
    for (int j = 2; j < RIBBON_CORNERS; j++) {
        r3d_span_triangle_cover(&target, &corners[0], &corners[j - 1], &corners[j], RED, share);
    }
    uint16_t* expected = malloc(PIXELS * sizeof(*expected));
    TEST_ASSERT_NOT_NULL(expected);
    memcpy(expected, depth, PIXELS * sizeof(*expected));
    (void)fixture();
    const uint64_t rows_before = r3d_path_hits("curve.rows");
    R3D_PATH_CURVES(true);
    r3d_curve_draw_segment(&segment, &target);
    R3D_PATH_CURVES(false);
    const bool matches_fan = memcmp(expected, depth, PIXELS * sizeof(*expected)) == 0;
    const int changed_pixels = changed();
    const uint16_t paint = rgb565be_mix(BACKGROUND, RED, (uint8_t)share);
    bool matches_color = true;
    for (int j = 0; j < PIXELS; j++) {
        matches_color &= color[j] == (expected[j] != R3D_DEPTH_EMPTY ? paint : BACKGROUND);
    }
    memcpy(expected, depth, PIXELS * sizeof(*expected));
    /* Cutting the same ribbon at the slice seam keeps its full-frame depth origin. */
    (void)fixture();
    const uint64_t slice_rows_before = r3d_path_hits("curve.rows");
    R3D_PATH_CURVES(true);
    draw_segment_halves(&segment);
    R3D_PATH_CURVES(false);
    const bool matches_slices = memcmp(expected, depth, PIXELS * sizeof(*expected)) == 0;
    raster_curve_storage_free(&storage);
    free(expected);
    TEST_ASSERT_GREATER_THAN_INT(0, changed_pixels);
    TEST_ASSERT_TRUE_MESSAGE(matches_fan, "ribbon depth differs from its fan");
    TEST_ASSERT_TRUE_MESSAGE(matches_color, "ribbon colour differs from its fan");
    TEST_ASSERT_TRUE(matches_slices);
    TEST_ASSERT_EQUAL_UINT(segment.end_row - segment.first_row, slice_rows_before - rows_before);
    TEST_ASSERT_EQUAL_UINT(segment.end_row - segment.first_row, r3d_path_hits("curve.rows") - slice_rows_before);
}

static void
test_ribbon_quads_match_triangle_coverage(void) {
    enum { THICK = 3, REACH = SEGMENT_HALF_LENGTH * SCALE / FAR_Z };

    const float cy = MID + 0.5F;
    const float diagonal = sqrtf(2.0F) * THICK;
    const unsigned near_share = 4 * R3D_SPAN_COVERAGE_FULL / 5;

    const ribbon_case_t cases[] = {
        {{{-SEGMENT_HALF_LENGTH, 0, FAR_Z, WIDE_RADIUS, RED}, {SEGMENT_HALF_LENGTH, 0, FAR_Z, WIDE_RADIUS, RED}},
         {MID - REACH - THICK, MID - REACH - THICK, MID + REACH + THICK, MID + REACH + THICK},
         {cy + THICK, cy - THICK, cy - THICK, cy + THICK},
         R3D_SPAN_COVERAGE_FULL},
        {{{0, -SEGMENT_HALF_LENGTH, FAR_Z, WIDE_RADIUS, RED}, {0, SEGMENT_HALF_LENGTH, FAR_Z, WIDE_RADIUS, RED}},
         {MID - THICK, MID + THICK, MID + THICK, MID - THICK},
         {cy - REACH - THICK, cy - REACH - THICK, cy + REACH + THICK, cy + REACH + THICK},
         R3D_SPAN_COVERAGE_FULL},
        {{{-SEGMENT_HALF_LENGTH, -SEGMENT_HALF_LENGTH, FAR_Z, WIDE_RADIUS, RED},
          {SEGMENT_HALF_LENGTH, SEGMENT_HALF_LENGTH, FAR_Z, WIDE_RADIUS, RED}},
         {MID - REACH - diagonal, MID - REACH, MID + REACH + diagonal, MID + REACH},
         {cy - REACH, cy - REACH - diagonal, cy + REACH, cy + REACH + diagonal},
         R3D_SPAN_COVERAGE_FULL},
        {{{0, 0, FAR_Z, WIDE_RADIUS, RED}, {0, 0, 2 * FAR_Z, WIDE_RADIUS, RED}},
         {MID - THICK, MID - THICK, MID + THICK, MID + THICK},
         {cy + THICK, cy - THICK, cy - THICK, cy + THICK},
         R3D_SPAN_COVERAGE_FULL},
        {{{-20, 0, 0, FADE_RADIUS, RED}, {20, 0, FAR_Z, FADE_RADIUS, RED}},
         {MID - 13, MID - 13, MID + 4.5F, MID + 4.5F},
         {cy + 1, cy - 1, cy - 0.5F, cy + 0.5F},
         near_share},
    };

    const unsigned count = sizeof(cases) / sizeof(cases[0]);
    r3d_path_forget();
    for (unsigned i = 0; i < count; i++) {
        expect_ribbon_quad(&cases[i]);
    }
    TEST_ASSERT_GREATER_THAN_UINT(count, r3d_path_hits("curve.ribbon_quads"));
}

/* A sub-pixel segment of `knots` past both edges draws the one line or the one ribbon `lines` says, SIZE pixels. */
static void
expect_sub_pixel_segment(const r3d_curve_knot_t knots[2], int lines) {
    const r3d_span_target_t target = fixture();
    r3d_path_forget();
    R3D_PATH_CURVES(true);
    draw(&target, knots, 2);
    R3D_PATH_CURVES(false);
    TEST_ASSERT_EQUAL_UINT(lines, r3d_path_hits("curve.lines"));
    TEST_ASSERT_EQUAL_UINT(1 - lines, r3d_path_hits("curve.ribbons"));
    TEST_ASSERT_GREATER_OR_EQUAL_INT(SIZE, changed());
}

static void
test_a_steep_sub_pixel_segment_draws_as_a_line_and_a_shallow_one_as_a_ribbon(void) {
    enum { BEYOND = 4 * SIZE * FAR_Z / SCALE };

    const r3d_curve_knot_t steep[] = {{0, -BEYOND, FAR_Z, FADE_RADIUS, RED}, {0, BEYOND, FAR_Z, FADE_RADIUS, RED}};
    expect_sub_pixel_segment(steep, 1);
    for (int y = 0; y < SIZE; y++) {
        TEST_ASSERT_NOT_EQUAL(BACKGROUND, color[(y * SIZE) + MID]);
    }
    const r3d_curve_knot_t shallow[] = {{-BEYOND, 0, FAR_Z, FADE_RADIUS, RED}, {BEYOND, 0, FAR_Z, FADE_RADIUS, RED}};
    expect_sub_pixel_segment(shallow, 0);
}

static void
test_shared_knot_projects_once(void) {
    const r3d_curve_knot_t knots[] = {{-SEGMENT_HALF_LENGTH, 0, FAR_Z, WIDE_RADIUS, RED},
                                      {0, 0, FAR_Z, WIDE_RADIUS, RED},
                                      {0, SEGMENT_HALF_LENGTH, FAR_Z, WIDE_RADIUS, RED}};
    const int knot_count = sizeof(knots) / sizeof(knots[0]);
    const r3d_curve_t curve = {.count = knot_count};
    const r3d_lens_t camera = lens();
    r3d_path_forget();
    r3d_curve_segment_t segments[sizeof(knots) / sizeof(knots[0]) - 1];
    raster_curve_storage_t storage = {0};
    r3d_curve_clip_t clip = {.next = &storage.clipped[0]};
    const r3d_curve_prepare_t setup = {.lens = &camera, .radius_scale = r3d_curve_radius_scale(&camera), .clip = &clip};
    const int prepared = r3d_curve_prepare((r3d_curve_set_t){&curve, knots, 1}, 0, &setup, segments, knot_count - 1);
    raster_curve_storage_free(&storage);
    TEST_ASSERT_EQUAL_INT(knot_count - 1, prepared);
    TEST_ASSERT_EQUAL_UINT(knot_count, r3d_path_hits("curve.projection_divisions"));
}
#endif

static void
test_curve_joint(void) {
    const r3d_span_target_t target = fixture();
    const r3d_curve_knot_t knots[] = {{-SEGMENT_HALF_LENGTH, 0, FAR_Z, WIDE_RADIUS, RED},
                                      {0, 0, FAR_Z, WIDE_RADIUS, RED},
                                      {0, SEGMENT_HALF_LENGTH, FAR_Z, WIDE_RADIUS, RED}};
    draw(&target, knots, 3);
    TEST_ASSERT_EQUAL_HEX16(RED, color[MID * SIZE + MID]);
}

static void
test_curve_skip_knots(void) {
    const r3d_span_target_t target = fixture();
    r3d_curve_knot_t knots[SKIP_KNOTS];
    for (int i = 0; i < SKIP_KNOTS; i++) {
        knots[i] = (r3d_curve_knot_t){(int16_t)i, 0, FAR_Z * SKIP_DEPTH_FACTOR, FADE_RADIUS, RED};
    }
    draw(&target, knots, SKIP_KNOTS);
    gfx_color_t* expected = malloc(PIXELS * sizeof(*expected));
    TEST_ASSERT_NOT_NULL(expected);
    memcpy(expected, color, PIXELS * sizeof(*color));
    (void)fixture();
    const r3d_curve_knot_t ends[] = {knots[0], knots[SKIP_KNOTS - 1]};
    draw(&target, ends, 2);
    TEST_ASSERT_EQUAL_MEMORY(expected, color, PIXELS * sizeof(*color));
    TEST_ASSERT_GREATER_THAN_INT(0, changed());
    free(expected);
}

/* A curve above the camera's axis draws in the picture's upper rows, as the mesh path puts a vertex there:
 * the lens comes from a real view, not a hand-built one. */
static void
test_curve_above_the_axis_draws_above_the_middle(void) {
    const r3d_span_target_t target = fixture();
    const render_view_t view = render_view_fixture_at(
        &(fixture_camera_t){{0, 0, -VIEW_DISTANCE}, {0, 0, 1}, 0.5F, 1.0F}, (viewport_t){SIZE, SIZE, 0});
    r3d_lens_t camera;
    r3d_lens_init(&camera, &view, 1);
    const r3d_curve_knot_t knots[2] = {{-SEGMENT_HALF_LENGTH, ABOVE_AXIS, 0, WIDE_RADIUS, RED},
                                       {SEGMENT_HALF_LENGTH, ABOVE_AXIS, 0, WIDE_RADIUS, RED}};
    const r3d_curve_t curve = {
        .count = 2, .lo = {INT16_MIN, INT16_MIN, INT16_MIN}, .hi = {INT16_MAX, INT16_MAX, INT16_MAX}};
    const r3d_curve_set_t curves = {&curve, knots, 1};
    draw_set(curves, &camera, &target);
    TEST_ASSERT_GREATER_THAN_INT(0, changed());
    for (int i = MID * SIZE; i < PIXELS; i++) {
        TEST_ASSERT_EQUAL_HEX16(BACKGROUND, color[i]);
    }
}

/* Sets `curve`'s box to the one its knots' radii reach. */
static void
fit_box(r3d_curve_t* curve, const r3d_curve_knot_t* knots) {
    for (int axis = 0; axis < 3; axis++) {
        curve->lo[axis] = INT16_MAX;
        curve->hi[axis] = INT16_MIN;
    }
    for (int k = curve->first; k < curve->first + curve->count; k++) {
        const int16_t p[3] = {knots[k].x, knots[k].y, knots[k].z};
        for (int axis = 0; axis < 3; axis++) {
            const int lo = p[axis] - (int)knots[k].radius;
            const int hi = p[axis] + (int)knots[k].radius;
            curve->lo[axis] = (int16_t)(lo < curve->lo[axis] ? lo : curve->lo[axis]);
            curve->hi[axis] = (int16_t)(hi > curve->hi[axis] ? hi : curve->hi[axis]);
        }
    }
}

/* Each core draws its own rows and skips the curves and ribbons outside them: two halves drawn apart give the
 * picture one whole target gives, for curves with boxes of their own crossing and grazing the seam. */
static void
test_curve_slices_match_the_whole_picture(void) {
    r3d_span_target_t target = fixture();
    const r3d_curve_knot_t knots[] = {{-SEGMENT_HALF_LENGTH, -SEGMENT_HALF_LENGTH, FAR_Z, WIDE_RADIUS, RED},
                                      {SEGMENT_HALF_LENGTH, SEGMENT_HALF_LENGTH, FAR_Z, WIDE_RADIUS, RED},
                                      {-SEGMENT_HALF_LENGTH, -FADE_RADIUS, FAR_Z, FADE_RADIUS, BLUE},
                                      {SEGMENT_HALF_LENGTH, -FADE_RADIUS, FAR_Z, FADE_RADIUS, BLUE}};
    r3d_curve_t curves[] = {{0, 2, {0}, {0}}, {2, 2, {0}, {0}}};
    for (int c = 0; c < 2; c++) {
        fit_box(&curves[c], knots);
    }
    const r3d_curve_set_t set = {curves, knots, 2};
    const r3d_lens_t camera = lens();
    draw_set(set, &camera, &target);
    gfx_color_t* expected = malloc(PIXELS * sizeof(*expected));
    TEST_ASSERT_NOT_NULL(expected);
    memcpy(expected, color, PIXELS * sizeof(*color));
    fixture();
    target = r3d_span_target(color, depth, SIZE, 0, MID);
    target.clear = BACKGROUND;
    draw_set(set, &camera, &target);
    target = r3d_span_target(color + (MID * SIZE), depth + (MID * SIZE), SIZE, MID, SIZE);
    target.clear = BACKGROUND;
    draw_set(set, &camera, &target);
    TEST_ASSERT_EQUAL_MEMORY(expected, color, PIXELS * sizeof(*color));
    TEST_ASSERT_GREATER_THAN_INT(0, changed());
    free(expected);
}

static void
test_snap_half_subpixel_for_both_signs(void) {
    const float edge = 0.5F / R3D_SUBPIXEL;
    const float epsilon = edge / 4.0F;
    TEST_ASSERT_EQUAL_INT(0, r3d_span_snap(edge - epsilon));
    TEST_ASSERT_EQUAL_INT(1, r3d_span_snap(edge));
    TEST_ASSERT_EQUAL_INT(1, r3d_span_snap(edge + epsilon));
    TEST_ASSERT_EQUAL_INT(0, r3d_span_snap(-edge + epsilon));
    TEST_ASSERT_EQUAL_INT(0, r3d_span_snap(-edge));
    TEST_ASSERT_EQUAL_INT(-1, r3d_span_snap(-edge - epsilon));
    TEST_ASSERT_EQUAL_INT(0, r3d_span_snap(nextafterf(edge, 0.0F)));
    TEST_ASSERT_EQUAL_INT(-1, r3d_span_snap(nextafterf(-edge, -INFINITY)));
}

static void
test_knot_errors_use_each_curves_own_offsets_at_int16_extremes(void) {
    enum { ENDS = 2, TAPER = 3, RADIUS_ERROR = 80 };

    const r3d_curve_t rows[] = {{.count = ENDS}, {.first = ENDS, .count = TAPER}};
    const r3d_curve_knot_t knots[] = {
        {.x = INT16_MIN, .y = INT16_MAX},
        {.x = INT16_MAX, .y = INT16_MIN},
        {.x = INT16_MIN, .y = INT16_MIN, .z = INT16_MIN, .radius = RADIUS_ERROR},
        {.x = -1, .y = -1, .z = -1, .radius = 2 * RADIUS_ERROR},
        {.x = INT16_MAX, .y = INT16_MAX, .z = INT16_MAX, .radius = RADIUS_ERROR},
    };
    uint16_t errors[ENDS + TAPER] = {0};
    r3d_curve_knot_errors((r3d_curve_set_t){rows, knots, sizeof(rows) / sizeof(rows[0])}, errors);
    const uint16_t expected[] = {R3D_CURVE_ERROR_KEEP, R3D_CURVE_ERROR_KEEP, R3D_CURVE_ERROR_KEEP, RADIUS_ERROR,
                                 R3D_CURVE_ERROR_KEEP};
    TEST_ASSERT_EQUAL_UINT16_ARRAY(expected, errors, sizeof(expected) / sizeof(expected[0]));
}

static void
test_ribbon_rejections_and_collinear_corners_match_the_fan(void) {
    enum { SUB = R3D_SUBPIXEL, FAR = 4 * SUB, NEAR = 2 * SUB, TALL = 20 * SUB };

    const r3d_span_ribbon_vertex_t cases[][R3D_SPAN_RIBBON_CORNERS] = {
        {{NEAR, NEAR, 0.5F}, {FAR, NEAR, 0.5F}, {FAR, FAR, 0.75F}, {NEAR, FAR, 0.75F}},
        {{NEAR, NEAR, 0.5F}, {TALL, TALL, 0.5F}, {NEAR, TALL, 0.5F}, {TALL, NEAR, 0.5F}},
        {{NEAR, TALL, 0.125F}, {NEAR, NEAR, 0.125F}, {NEAR + SUB, NEAR, 1.0F}, {NEAR + SUB, TALL, 1.0F}},
        {{NEAR, NEAR, 0.5F}, {FAR, NEAR, 0.5F}, {TALL, NEAR, 0.5F}, {NEAR, TALL, 0.5F}},
    };
    const unsigned share = R3D_SPAN_COVERAGE_FULL / 2;
    const int case_count = sizeof(cases) / sizeof(cases[0]);
    for (int i = 0; i < case_count; i++) {
        const r3d_span_target_t target = fixture();
        const int last = i == 0 ? FAR : TALL;
        const int right = i == 2 ? NEAR + SUB : last;
        const recti_t bounds = r3d_span_centres(NEAR, NEAR, right, last);
        r3d_curve_segment_t segment = {.left = bounds.x,
                                       .right = recti_right(bounds),
                                       .first_row = bounds.y,
                                       .end_row = recti_bottom(bounds),
                                       .color = RED,
                                       .coverage = share,
                                       .count = R3D_SPAN_RIBBON_CORNERS,
                                       .depth = UINT16_MAX};
        memcpy(segment.corners, cases[i], sizeof(segment.corners));
        r3d_curve_draw_segment(&segment, &target);
        uint16_t* expected = malloc(2 * PIXELS * sizeof(*expected));
        TEST_ASSERT_NOT_NULL(expected);
        memcpy(expected, color, PIXELS * sizeof(*color));
        memcpy(expected + PIXELS, depth, PIXELS * sizeof(*depth));
        (void)fixture();
        const bool accepted = r3d_span_ribbon(&target, cases[i], bounds, RED, share);
        const bool drew_early = changed() != 0;
        (void)fixture();
        segment.quad = true;
        r3d_curve_draw_segment(&segment, &target);
        const bool matches_color = memcmp(expected, color, PIXELS * sizeof(*color)) == 0;
        const bool matches_depth = memcmp(expected + PIXELS, depth, PIXELS * sizeof(*depth)) == 0;
        free(expected);
        TEST_ASSERT_EQUAL_INT_MESSAGE(i == case_count - 1, accepted, "ribbon acceptance");
        TEST_ASSERT_EQUAL_INT(accepted, drew_early);
        TEST_ASSERT_TRUE(matches_color);
        TEST_ASSERT_TRUE(matches_depth);
    }
}

static void
test_knot_errors_preserve_endpoints_and_clamp_a_child(void) {
    enum { KNOTS = 4, STEP = 10, BEND = 10, CHILD_BEND = 9 };

    const r3d_curve_t curve = {.count = KNOTS};
    r3d_curve_knot_t knots[KNOTS] = {{0}, {.x = STEP, .y = BEND}, {.x = 2 * STEP, .y = -CHILD_BEND}, {.x = 3 * STEP}};
    const r3d_curve_set_t set = {&curve, knots, 1};
    uint16_t errors[KNOTS] = {0};
    uint16_t repeat[KNOTS] = {0};
    r3d_curve_knot_errors(set, errors);
    r3d_curve_knot_errors(set, repeat);
    TEST_ASSERT_EQUAL_UINT16(R3D_CURVE_ERROR_KEEP, errors[0]);
    TEST_ASSERT_EQUAL_UINT16(R3D_CURVE_ERROR_KEEP, errors[KNOTS - 1]);
    TEST_ASSERT_EQUAL_UINT16(BEND, errors[1]);
    TEST_ASSERT_EQUAL_UINT16(errors[1], errors[2]);
    TEST_ASSERT_EQUAL_MEMORY(errors, repeat, sizeof errors);
    for (int i = 0; i < KNOTS; i++) {
        knots[i].y = 0;
        knots[i].radius = (uint16_t)(i * STEP);
    }
    r3d_curve_knot_errors(set, errors);
    TEST_ASSERT_EQUAL_UINT16(0, errors[1]);
    TEST_ASSERT_EQUAL_UINT16(0, errors[2]);
    knots[1].radius += BEND;
    r3d_curve_knot_errors(set, errors);
    TEST_ASSERT_EQUAL_UINT16(BEND, errors[1]);
}

static void
check_radius_cuts(const r3d_curve_knot_t* knots, const uint16_t* errors, int count, int max_radius) {
    for (int threshold = 1; threshold <= max_radius; threshold++) {
        int first = 0;
        for (int last = 1; last < count; last++) {
            if (errors[last] < threshold) {
                continue;
            }
            for (int k = first + 1; k < last; k++) {
                const int span = last - first;
                const int chord = knots[first].radius * (last - k) + knots[last].radius * (k - first);
                TEST_ASSERT_LESS_THAN_INT(threshold * span, abs(knots[k].radius * span - chord));
            }
            first = last;
        }
        TEST_ASSERT_EQUAL_INT(count - 1, first);
    }
}

static void
test_knot_errors_keep_every_split_ancestor_on_random_radius_runs(void) {
    enum { KNOTS = 19, SEEDS = 32, MAX_RADIUS = 64 };

    const r3d_curve_t curve = {.count = KNOTS};
    for (unsigned seed = 1; seed <= SEEDS; seed++) {
        r3d_curve_knot_t knots[KNOTS] = {0};
        uint16_t errors[KNOTS] = {0};
        uint16_t repeated[KNOTS] = {0};
        rng_t random;
        rng_seed(&random, seed);
        for (int k = 0; k < KNOTS; k++) {
            knots[k].x = (int16_t)k;
            knots[k].radius = (uint16_t)rng_below(&random, MAX_RADIUS);
        }
        const r3d_curve_set_t set = {&curve, knots, 1};
        r3d_curve_knot_errors(set, errors);
        r3d_curve_knot_errors(set, repeated);
        TEST_ASSERT_EQUAL_MEMORY(errors, repeated, sizeof errors);
        check_radius_cuts(knots, errors, KNOTS, MAX_RADIUS);
    }
}

static void
test_curve_pick_holds_both_bits_in_the_band_and_keeps_instances_independent(void) {
    enum { CURVES = 2, KNOTS = 5, EXTENT = 10, INNER_ERROR = 10, SMALL_CURVE = 1, INNER_BIT = CURVES + 1 };

    const r3d_curve_t curves[CURVES] = {{.count = 3, .lo = {-EXTENT, 0, 0}, .hi = {EXTENT, 0, 0}},
                                        {.first = 3, .count = 2, .lo = {-EXTENT / 2, 0, 0}, .hi = {EXTENT / 2, 0, 0}}};
    const uint16_t errors[KNOTS] = {R3D_CURVE_ERROR_KEEP, INNER_ERROR, R3D_CURVE_ERROR_KEEP, R3D_CURVE_ERROR_KEEP,
                                    R3D_CURVE_ERROR_KEEP};
    const r3d_lit_mesh_t mesh = {.curves = curves, .curve_count = CURVES, .curve_errors = errors};
    r3d_lens_t camera = lens();
    camera.m = mat4f_identity();
    camera.focal_x = camera.focal_y = 1.0F;
    const render_lod_settings_t lod = {.tolerance_px = 1.0F, .hysteresis_px = 0.2F};
    uint32_t near[R3D_LOD_CURVE_WORDS(CURVES, KNOTS)] = {0};
    uint32_t far[R3D_LOD_CURVE_WORDS(CURVES, KNOTS)] = {0};
    camera.m.m[2][3] = 5.0F;
    r3d_lod_pick_curves(&mesh, &camera, &lod, near, NULL);
    TEST_ASSERT_EQUAL_UINT(0, near[0]);
    camera.m.m[2][3] = 30.0F;
    r3d_lod_pick_curves(&mesh, &camera, &lod, far, NULL);
    TEST_ASSERT_TRUE(bits32_get(far, SMALL_CURVE));
    TEST_ASSERT_TRUE(bits32_get(far, INNER_BIT));
    TEST_ASSERT_FALSE(bits32_get(far, CURVES));
    camera.m.m[2][3] = 15.0F;
    r3d_lod_pick_curves(&mesh, &camera, &lod, near, NULL);
    r3d_lod_pick_curves(&mesh, &camera, &lod, far, NULL);
    TEST_ASSERT_FALSE(bits32_get(near, SMALL_CURVE));
    TEST_ASSERT_TRUE(bits32_get(far, SMALL_CURVE));
    camera.m.m[2][3] = 30.0F;
    r3d_lod_pick_curves(&mesh, &camera, &lod, far, NULL);
    camera.m.m[2][3] = 20.0F;
    r3d_lod_pick_curves(&mesh, &camera, &lod, near, NULL);
    r3d_lod_pick_curves(&mesh, &camera, &lod, far, NULL);
    TEST_ASSERT_FALSE(bits32_get(near, INNER_BIT));
    TEST_ASSERT_TRUE(bits32_get(far, INNER_BIT));
}

/* One curve of three knots seen head-on from NEAREST ticks off its box, so
 * a size or error meets a limit with no rounding: NEAREST is a power of two,
 * and a curve of half-length R is R + NEAREST from the eye. enter is 3 px and
 * leave 5 px (tolerance 4, hysteresis 1). */
enum {
    PICK_NEAREST = 4,
    PICK_TOLERANCE = 4,
    PICK_HYSTERESIS = 1,
    PICK_ENTER = PICK_TOLERANCE - PICK_HYSTERESIS,
    PICK_LEAVE = PICK_TOLERANCE + PICK_HYSTERESIS,
    PICK_KNOTS = 3,
    PICK_DROP_BIT = 0,
    PICK_SKIP_BIT = 1 + 1,
    PICK_BIG_HALF = 60,
};

/* One pick of a mesh with a single curve of half-length `half` and inner
 * error `error`, from the state bits `before`, into `histogram` if not NULL;
 * the bits after. */
static uint32_t
pick_into(int half, uint16_t error, uint32_t before, r3d_lod_histogram_t* histogram) {
    const r3d_curve_t curve = {.count = PICK_KNOTS, .lo = {(int16_t)-half, 0, 0}, .hi = {(int16_t)half, 0, 0}};
    const uint16_t errors[PICK_KNOTS] = {R3D_CURVE_ERROR_KEEP, error, R3D_CURVE_ERROR_KEEP};
    const r3d_lit_mesh_t mesh = {.curves = &curve, .curve_count = 1, .curve_errors = errors};
    r3d_lens_t camera = lens();
    camera.m = mat4f_identity();
    camera.focal_x = camera.focal_y = 1.0F;
    camera.m.m[2][3] = (float)(half + PICK_NEAREST);
    const render_lod_settings_t lod = {.tolerance_px = PICK_TOLERANCE, .hysteresis_px = PICK_HYSTERESIS};
    uint32_t state[R3D_LOD_CURVE_WORDS(1, PICK_KNOTS)] = {before};
    r3d_lod_pick_curves(&mesh, &camera, &lod, state, histogram);
    return state[0];
}

static uint32_t
pick_one(int half, uint16_t error, uint32_t before) {
    return pick_into(half, error, before, NULL);
}

/* A size or error s px at PICK_NEAREST ticks is s / PICK_NEAREST px per tick. */
static int
ticks_at(int pixels) {
    return pixels * PICK_NEAREST;
}

/* The histogram after one pick of pick_one()'s curve with no state set. */
static r3d_lod_histogram_t
pick_histogram(int half, uint16_t error) {
    r3d_lod_histogram_t histogram = {.unit = 1.0F};
    (void)pick_into(half, error, 0, &histogram);
    return histogram;
}

/* The histogram bin a projected size of `pixels` falls in. */
static int
bin_of(float pixels) {
    int bin = 0;
    while (bin + 1 < R3D_LOD_BINS && r3d_lod_bin_edge(bin + 1) <= pixels) {
        bin++;
    }
    return bin;
}

static void
test_curve_pick_counts_each_segment_as_two_triangles_in_the_histogram(void) {
    enum { SEGMENTS = PICK_KNOTS - 1, EXTENT_PX = 8, SKIP_PX = 2, PAST_EXTENT_PX = 16 };

    const int segment = R3D_CURVE_SEGMENT_TRIANGLES;

    /* The inner knot skips at 2 px, one segment; the curve drops at 8 px, the other. */
    r3d_lod_histogram_t h = pick_histogram(ticks_at(EXTENT_PX) / 2, (uint16_t)ticks_at(SKIP_PX));
    TEST_ASSERT_EQUAL_INT(SEGMENTS * segment, h.finest);
    TEST_ASSERT_EQUAL_INT(segment, h.saves[bin_of(SKIP_PX)]);
    TEST_ASSERT_EQUAL_INT(segment, h.saves[bin_of(EXTENT_PX)]);

    /* An error past the curve's own size never skips first: both segments go with the curve. */
    h = pick_histogram(ticks_at(EXTENT_PX) / 2, (uint16_t)ticks_at(PAST_EXTENT_PX));
    TEST_ASSERT_EQUAL_INT(SEGMENTS * segment, h.saves[bin_of(EXTENT_PX)]);
    TEST_ASSERT_EQUAL_INT(0, h.saves[bin_of(PAST_EXTENT_PX)]);

    /* A kept knot saves nothing of its own. */
    h = pick_histogram(ticks_at(EXTENT_PX) / 2, R3D_CURVE_ERROR_KEEP);
    TEST_ASSERT_EQUAL_INT(SEGMENTS * segment, h.saves[bin_of(EXTENT_PX)]);
}

static void
test_curve_drop_limit_is_enter_when_clear_and_leave_when_set_and_inclusive(void) {
    const uint32_t dropped = BITS32_MASK(PICK_DROP_BIT);
    /* size = 2 * half / PICK_NEAREST px; half = size * PICK_NEAREST / 2 */
    const int on_enter = ticks_at(PICK_ENTER) / 2;
    const int on_leave = ticks_at(PICK_LEAVE) / 2;
    TEST_ASSERT_BITS(dropped, dropped, pick_one(on_enter, R3D_CURVE_ERROR_KEEP, 0));
    TEST_ASSERT_BITS(dropped, 0, pick_one(on_enter + 1, R3D_CURVE_ERROR_KEEP, 0));
    TEST_ASSERT_BITS(dropped, 0, pick_one(on_leave, R3D_CURVE_ERROR_KEEP, 0));
    TEST_ASSERT_BITS(dropped, dropped, pick_one(on_leave, R3D_CURVE_ERROR_KEEP, dropped));
    TEST_ASSERT_BITS(dropped, 0, pick_one(on_leave + 1, R3D_CURVE_ERROR_KEEP, dropped));
}

static void
test_knot_skip_limit_is_enter_when_clear_and_leave_when_set_and_inclusive(void) {
    const uint32_t skipped = BITS32_MASK(PICK_SKIP_BIT);
    const int on_enter = ticks_at(PICK_ENTER);
    const int on_leave = ticks_at(PICK_LEAVE);
    TEST_ASSERT_BITS(skipped, skipped, pick_one(PICK_BIG_HALF, (uint16_t)on_enter, 0));
    TEST_ASSERT_BITS(skipped, 0, pick_one(PICK_BIG_HALF, (uint16_t)(on_enter + 1), 0));
    TEST_ASSERT_BITS(skipped, 0, pick_one(PICK_BIG_HALF, (uint16_t)on_leave, 0));
    TEST_ASSERT_BITS(skipped, skipped, pick_one(PICK_BIG_HALF, (uint16_t)on_leave, skipped));
    TEST_ASSERT_BITS(skipped, 0, pick_one(PICK_BIG_HALF, (uint16_t)(on_leave + 1), skipped));
}

/* A box the int16 corners make as large as a curve gets, so its size in ticks
 * (twice the half-diagonal) is above KEEP, and a view that scales ticks to
 * KEEP * px_per_tick under the leave limit but the curve's size over the
 * enter limit: were KEEP not special-cased, its knot would be skipped. */
static void
test_knot_marked_keep_is_never_skipped_even_when_set(void) {
    enum { HALF = INT16_MAX, KEEP_NEAREST = 4096, BIG_TOLERANCE = 10, BIG_HYSTERESIS = 9 };

    const r3d_curve_t curve = {.count = PICK_KNOTS, .lo = {-HALF, -HALF, -HALF}, .hi = {HALF, HALF, HALF}};
    const uint16_t errors[PICK_KNOTS] = {R3D_CURVE_ERROR_KEEP, R3D_CURVE_ERROR_KEEP, R3D_CURVE_ERROR_KEEP};
    const r3d_lit_mesh_t mesh = {.curves = &curve, .curve_count = 1, .curve_errors = errors};
    const float radius = mathf_sqrt(3.0F) * (float)HALF;
    r3d_lens_t camera = lens();
    camera.m = mat4f_identity();
    camera.focal_x = camera.focal_y = 1.0F;
    camera.m.m[2][3] = radius + (float)KEEP_NEAREST;
    const render_lod_settings_t lod = {.tolerance_px = BIG_TOLERANCE, .hysteresis_px = BIG_HYSTERESIS};
    const float leave = BIG_TOLERANCE + BIG_HYSTERESIS;
    const float enter = BIG_TOLERANCE - BIG_HYSTERESIS;
    TEST_ASSERT_TRUE((float)R3D_CURVE_ERROR_KEEP / (float)KEEP_NEAREST <= leave);
    TEST_ASSERT_TRUE(2.0F * radius / (float)KEEP_NEAREST > enter);
    uint32_t state[R3D_LOD_CURVE_WORDS(1, PICK_KNOTS)] = {BITS32_MASK(PICK_SKIP_BIT)};
    r3d_lod_pick_curves(&mesh, &camera, &lod, state, NULL);
    TEST_ASSERT_EQUAL_UINT32(0, state[0]);
}

static void
test_curve_returning_from_dropped_recomputes_its_knot_bits_in_the_same_pick(void) {
    const uint32_t dropped = BITS32_MASK(PICK_DROP_BIT);
    const uint32_t skipped = BITS32_MASK(PICK_SKIP_BIT);
    /* Dropped, with a stale skip bit; now big and the error above the limit. */
    const uint32_t after = pick_one(PICK_BIG_HALF, (uint16_t)ticks_at(PICK_LEAVE + 1), dropped | skipped);
    TEST_ASSERT_EQUAL_UINT32(0, after);
}

#undef RUN_TEST
#define RUN_TEST(test)                                                                                                 \
    do {                                                                                                               \
        suite_run_test_timed(test, #test, __LINE__);                                                                   \
        cleanup();                                                                                                     \
    } while (0)

static void
run_r3d_curve_suite(void) {
    RUN_TEST(test_snap_half_subpixel_for_both_signs);
    RUN_TEST(test_knot_errors_use_each_curves_own_offsets_at_int16_extremes);
    RUN_TEST(test_ribbon_rejections_and_collinear_corners_match_the_fan);
    RUN_TEST(test_knot_errors_preserve_endpoints_and_clamp_a_child);
    RUN_TEST(test_knot_errors_keep_every_split_ancestor_on_random_radius_runs);
    RUN_TEST(test_curve_pick_holds_both_bits_in_the_band_and_keeps_instances_independent);
    RUN_TEST(test_curve_pick_counts_each_segment_as_two_triangles_in_the_histogram);
    RUN_TEST(test_curve_drop_limit_is_enter_when_clear_and_leave_when_set_and_inclusive);
    RUN_TEST(test_knot_skip_limit_is_enter_when_clear_and_leave_when_set_and_inclusive);
    RUN_TEST(test_knot_marked_keep_is_never_skipped_even_when_set);
    RUN_TEST(test_curve_returning_from_dropped_recomputes_its_knot_bits_in_the_same_pick);
    RUN_TEST(test_curve_subpixel_fade);
    RUN_TEST(test_curve_wide_segment);
    RUN_TEST(test_curve_occlusion);
    RUN_TEST(test_curve_end_on);
    RUN_TEST(test_curve_end_on_taper_draws_the_near_square);
    RUN_TEST(test_curve_near_crossing);
    RUN_TEST(test_curve_cover_solid_parity);
    RUN_TEST(test_a_line_draws_one_pixel_per_major_axis_step);
    RUN_TEST(test_a_faded_line_blends_over_clear_and_drawn_pixels);
    RUN_TEST(test_a_line_drawn_in_two_bands_equals_the_whole_line);
    RUN_TEST(test_lines_in_bands_match_the_masked_picture);
    RUN_TEST(test_column_lines_match_across_two_bands);
    RUN_TEST(test_reversing_line_ends_keeps_color_and_depth);
    RUN_TEST(test_column_line_coverage_threshold_respects_depth);
    RUN_TEST(test_short_column_lines_cover_their_endpoint_pixels);
    RUN_TEST(test_clipped_row_lines_match_a_wider_picture);
    RUN_TEST(test_a_line_behind_nearer_depth_leaves_those_pixels);
#if R3D_PATHS
    RUN_TEST(test_a_segment_behind_everything_in_its_box_is_skipped);
#endif
    RUN_TEST(test_a_line_on_a_pixel_edge_shows_through_its_column);
    RUN_TEST(test_a_clipped_tilted_line_steps_its_depth);
#if R3D_PATHS
    RUN_TEST(test_coarse_shallow_segment_draws_one_pixel_per_column);
    RUN_TEST(test_segment_chooses_lines_only_within_the_width_and_length_limits);
    RUN_TEST(test_transposed_segments_have_the_same_coverage);
    RUN_TEST(test_near_wide_segment_keeps_its_quad_and_pixels);
    RUN_TEST(test_ribbon_quads_match_triangle_coverage);
    RUN_TEST(test_a_steep_sub_pixel_segment_draws_as_a_line_and_a_shallow_one_as_a_ribbon);
    RUN_TEST(test_shared_knot_projects_once);
#endif
    RUN_TEST(test_curve_joint);
    RUN_TEST(test_curve_skip_knots);
    RUN_TEST(test_curve_above_the_axis_draws_above_the_middle);
    RUN_TEST(test_curve_slices_match_the_whole_picture);
}

SUITE_REGISTER(run_r3d_curve_suite);
