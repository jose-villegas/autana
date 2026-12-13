/* framegen against the raster itself: a warp to the view a frame was drawn
 * through gives that frame back (its depth to the warp reciprocal's
 * precision), a warp to a moved camera puts the rig's card where a draw
 * through that camera does, and the render context composes that generated
 * picture. */

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "../render_examples/framegen.c"
#include "raster_rig.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "unity.h"

#include "math/scalar/mathf.h"
#include "render/context/render_context.h"
#include "render/framegen/framegen.h"
#include "render/r3d_span.h"

#define W              96
#define H              64
/* The camera's sideways step, in rig units: the card (100 nearer than the
 * wall) moves several pixels further than the wall behind it, so a warp that
 * ignored depth would misplace it. */
#define STEP           30.0F
/* Pixels nothing lands on after the step: the strip uncovered at one edge,
 * the gap behind the card's edge and stretch cracks, well under a tenth. */
#define MOST_HOLES     (W * H / 10)
/* Pixels where the warp and the draw disagree on card or wall: a pixel's
 * width along the card's two side edges, rounding either way. */
#define MOST_MISPLACED (2 * H)

/* A frame budget for the pricing test; any value works, the rule is relative. */
#define BUDGET_US      30000

static framegen_target_t target;
/* The pricing test's own, freed by the cleanup if an assertion stops it. */
static render_context_t* context;
static uint16_t* destination;
/* Frames the pricing tests have panned through: a held view is never generated. */
static int panned_frames;

static void
release_target(void) {
    framegen_target_free(&target);
    if (context != NULL) {
        render_context_release(context);
    }
    free(context);
    free(destination);
    context = NULL;
    destination = NULL;
    raster_rig_release();
}

static raster_rig_t*
open_rig(void) {
    raster_rig_t* r = raster_rig_open(raster_rig_wall_and_card, RASTER_RIG_QUADS, 0, W, H, 0);
    suite_set_test_cleanup(release_target);
    TEST_ASSERT_TRUE(framegen_target_alloc(&target, W, H));
    return r;
}

static void
test_a_warp_to_the_drawn_view_gives_the_frame_back(void) {
    raster_rig_t* r = open_rig();
    const render_view_t view = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    (void)raster_draw(&r->raster, &view);
    framegen_warp(&r->raster, &view, &view, &target);
    /* The board's reciprocal keeps MATHF_RECIP_APPROX_BITS and the word truncates,
     * so a depth may come back that fraction of itself plus one word off. */
    const uint16_t* drawn = raster_depth(&r->raster);
    for (int i = 0; i < W * H; i++) {
        const uint32_t off = (uint32_t)((float)drawn[i] * MATHF_RECIP_APPROX_RELATIVE_LIMIT) + 1U;
        TEST_ASSERT_UINT32_WITHIN(off, drawn[i], target.depth[i]);
    }
    TEST_ASSERT_EQUAL_UINT16_ARRAY(raster_color(&r->raster), target.colour, W * H);
    TEST_ASSERT_EQUAL_INT(0, framegen_fill(&r->raster, &target));
}

/* The card is the nearer quad. Facing the camera, each quad has one depth,
 * inverse to its distance: the card's is the wall's times their distances'
 * ratio. Above the midway depth is the card. */
static uint16_t
card_floor(uint16_t wall) {
    const float to_wall = -raster_rig_camera.eye.z;
    const float to_card = (float)raster_rig_card[0][2] - raster_rig_camera.eye.z;
    return (uint16_t)((float)wall * (1.0F + (to_wall / to_card)) * 0.5F);
}

static bool
on_card(uint16_t depth, uint16_t card_depth) {
    return depth > card_depth;
}

/* The view STEP to the side of the rig's camera. */
static render_view_t
stepped_view(raster_rig_t* r) {
    fixture_camera_t moved = raster_rig_camera;
    moved.eye.x += STEP;
    return render_view_fixture(&moved, &r->raster, 0);
}

static void
test_a_warp_to_a_moved_camera_puts_the_card_where_a_draw_does(void) {
    raster_rig_t* r = open_rig();
    const render_view_t drawn = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    const render_view_t now = stepped_view(r);
    (void)raster_draw(&r->raster, &now);
    uint16_t* truth = malloc(sizeof(uint16_t) * W * H);
    TEST_ASSERT_NOT_NULL(truth);
    memcpy(truth, raster_depth(&r->raster), sizeof(uint16_t) * W * H);
    (void)raster_draw(&r->raster, &drawn);
    framegen_warp(&r->raster, &drawn, &now, &target);
    /* The wall is the farthest drawn depth. */
    uint16_t wall = 0;
    for (int i = 0; i < W * H; i++) {
        wall = truth[i] != R3D_DEPTH_EMPTY && (wall == 0 || truth[i] < wall) ? truth[i] : wall;
    }
    const uint16_t card_depth = card_floor(wall);
    int holes = 0;
    int misplaced = 0;
    int card = 0;
    for (int i = 0; i < W * H; i++) {
        if (target.depth[i] == R3D_DEPTH_EMPTY) {
            holes++;
            continue;
        }
        card += on_card(truth[i], card_depth);
        misplaced += on_card(truth[i], card_depth) != on_card(target.depth[i], card_depth);
    }
    free(truth);
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, card, "the card is not in the picture");
    TEST_ASSERT_LESS_OR_EQUAL_INT(MOST_HOLES, holes);
    TEST_ASSERT_LESS_OR_EQUAL_INT(MOST_MISPLACED, misplaced);
    TEST_ASSERT_EQUAL_INT(holes, framegen_fill(&r->raster, &target));
}

/* A step toward the rig, a few percent of the way to the wall: the wall and
 * the card grow by that much, so their pixels land a little over a pixel
 * apart. */
#define APPROACH 9.0F

/* A surface the camera nears grows under the warp; its pixels still cover it,
 * with no crack line the fill would take from the frame before. */
static void
test_a_warp_toward_a_surface_leaves_no_crack(void) {
    raster_rig_t* r = open_rig();
    const render_view_t drawn = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    fixture_camera_t moved = raster_rig_camera;
    moved.eye.z += APPROACH;
    const render_view_t now = render_view_fixture(&moved, &r->raster, 0);
    (void)raster_draw(&r->raster, &drawn);
    framegen_warp(&r->raster, &drawn, &now, &target);
    TEST_ASSERT_EQUAL_INT(0, framegen_fill(&r->raster, &target));
}

/* A landed depth word in the hand-made target; the sky's is 1. */
#define LANDED_DEPTH 1000U
/* Crack lines on rows 0, either side of the fill's seam and the last, each
 * LINE_LENGTH long, the next LINE_STEP columns on: no two touch. */
#define LINE_FIRST   2
#define LINE_LENGTH  6
#define LINE_STEP    8
/* A crack along row CROSS_ROW over columns [CROSS_FIRST, CROSS_END), crossing
 * one down column CROSS_COLUMN over rows [CROSS_TOP, CROSS_BOTTOM). */
#define CROSS_ROW    10
#define CROSS_FIRST  40
#define CROSS_END    50
#define CROSS_COLUMN 45
#define CROSS_TOP    5
#define CROSS_BOTTOM 15
/* A disocclusion at (STAIR_X, STAIR_Y): STAIR_ROWS rows, its right edge
 * stepping a pixel left a row below its first two, each row two or more wide. */
#define STAIR_X      60
#define STAIR_Y      40
#define STAIR_ROWS   5
/* A 2x2 hole across the fill's seam, from this column: no pixel of it is a
 * crack, as each half judges the other's row as warped. */
#define SEAM_HOLE_X  70
#define SEAM_HOLE    2

static int
stair_end(int row) {
    return STAIR_ROWS + 3 - (row > 2 ? row : 2);
}

/* Empties `length` target pixels of row `y` from column `x`. */
static void
dig(int x, int y, int length) {
    for (int i = 0; i < length; i++) {
        target.depth[(y * W) + x + i] = R3D_DEPTH_EMPTY;
    }
}

/* `length` pixels of row `y` from column `x` kept the drawn frame's pixel. */
static void
assert_drawn(int x, int y, int length) {
    for (int i = 0; i < length; i++) {
        TEST_ASSERT_EQUAL_UINT16(0U, target.colour[(y * W) + x + i]);
    }
}

/* The pixel at (x, y) took the target's pixel at (x + dx, y + dy) as warped. */
static void
assert_took(const uint16_t* warped, int x, int y, int dx, int dy) {
    TEST_ASSERT_EQUAL_UINT16(warped[((y + dy) * W) + x + dx], target.colour[(y * W) + x]);
}

/* The rows the crack lines lie on, the l-th from column LINE_FIRST + l * LINE_STEP. */
static const int line_rows[] = {0, (H / 2) - 1, H / 2, H - 1};
#define LINES ((int)(sizeof line_rows / sizeof line_rows[0]))

/* Digs the crack lines, the crossing, the hole across the seam and the
 * staircase; returns the pixels that keep the drawn frame's. */
static int
dig_holes(void) {
    for (int l = 0; l < LINES; l++) {
        dig(LINE_FIRST + (l * LINE_STEP), line_rows[l], LINE_LENGTH);
    }
    dig(CROSS_FIRST, CROSS_ROW, CROSS_END - CROSS_FIRST);
    for (int y = CROSS_TOP; y < CROSS_BOTTOM; y++) {
        dig(CROSS_COLUMN, y, 1);
    }
    dig(SEAM_HOLE_X, (H / 2) - 1, SEAM_HOLE);
    dig(SEAM_HOLE_X, H / 2, SEAM_HOLE);
    int kept = (2 * LINE_LENGTH) + (SEAM_HOLE * SEAM_HOLE);
    for (int row = 1; row <= STAIR_ROWS; row++) {
        dig(STAIR_X + 1, STAIR_Y + row, stair_end(row) - 1);
        kept += stair_end(row) - 1;
    }
    return kept;
}

/* The fill closes a one-pixel crack from the landed pixel after or below it,
 * judged as warped on either side of its seam, and where two cracks cross
 * from the one below and after; the picture's first and last rows, a hole
 * across the seam and a disocclusion's staircase edge keep the drawn frame's
 * pixel. */
static void
test_the_fill_closes_cracks_and_keeps_the_drawn_frame_elsewhere(void) {
    raster_rig_t* r = open_rig();
    gfx_color_t* drawn = raster_color(&r->raster);
    uint16_t* warped = malloc(sizeof(uint16_t) * W * H);
    TEST_ASSERT_NOT_NULL(warped);
    for (int i = 0; i < W * H; i++) {
        drawn[i] = 0U;
        target.colour[i] = warped[i] = (uint16_t)(i + 1);
        target.depth[i] = LANDED_DEPTH;
    }
    const int kept = dig_holes();
    TEST_ASSERT_EQUAL_INT(kept, framegen_fill(&r->raster, &target));
    assert_drawn(LINE_FIRST, 0, LINE_LENGTH);
    assert_drawn(LINE_FIRST + ((LINES - 1) * LINE_STEP), H - 1, LINE_LENGTH);
    for (int x = 0; x < LINE_LENGTH; x++) {
        assert_took(warped, LINE_FIRST + LINE_STEP + x, (H / 2) - 1, 0, 1);
        assert_took(warped, LINE_FIRST + (2 * LINE_STEP) + x, H / 2, 0, 1);
    }
    assert_drawn(SEAM_HOLE_X, (H / 2) - 1, SEAM_HOLE);
    assert_drawn(SEAM_HOLE_X, H / 2, SEAM_HOLE);
    assert_took(warped, CROSS_COLUMN, CROSS_ROW, 1, 1);
    assert_took(warped, CROSS_COLUMN - 1, CROSS_ROW, 0, 1);
    assert_took(warped, CROSS_COLUMN + 1, CROSS_ROW, 0, 1);
    assert_took(warped, CROSS_COLUMN, CROSS_ROW - 1, 1, 0);
    assert_took(warped, CROSS_COLUMN, CROSS_ROW + 1, 1, 0);
    for (int row = 1; row <= STAIR_ROWS; row++) {
        assert_drawn(STAIR_X + 1, STAIR_Y + row, stair_end(row) - 1);
    }
    free(warped);
}

/* The fill completes the target where nothing landed from the drawn frame,
 * which stays in the raster as it was drawn. */
static void
test_the_fill_completes_the_target_and_keeps_the_drawn_frame(void) {
    raster_rig_t* r = open_rig();
    const render_view_t drawn = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    const render_view_t now = stepped_view(r);
    (void)raster_draw(&r->raster, &drawn);
    framegen_warp(&r->raster, &drawn, &now, &target);
    const size_t bytes = sizeof(uint16_t) * W * H;
    uint16_t* colour = malloc(bytes);
    uint16_t* depth = malloc(bytes);
    uint16_t* landed = malloc(bytes);
    TEST_ASSERT_TRUE(colour != NULL && depth != NULL && landed != NULL);
    memcpy(colour, raster_color(&r->raster), bytes);
    memcpy(depth, raster_depth(&r->raster), bytes);
    memcpy(landed, target.depth, bytes);
    const int holes = framegen_fill(&r->raster, &target);
    const bool kept =
        memcmp(colour, raster_color(&r->raster), bytes) == 0 && memcmp(depth, raster_depth(&r->raster), bytes) == 0;
    int counted = 0;
    int unfilled = 0;
    for (int i = 0; i < W * H; i++) {
        if (landed[i] == R3D_DEPTH_EMPTY) {
            counted++;
            unfilled += target.colour[i] != colour[i] || target.depth[i] != depth[i];
        }
    }
    free(colour);
    free(depth);
    free(landed);
    TEST_ASSERT_TRUE_MESSAGE(kept, "the fill changed the drawn frame");
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, holes, "the moved camera opened no holes");
    TEST_ASSERT_EQUAL_INT(counted, holes);
    TEST_ASSERT_EQUAL_INT(0, unfilled);
}

/* A context with frame generation and dynamic resolution on, its ladder one
 * step of the rig's size at BUDGET_US per shown frame. */
static render_context_t*
open_context(void) {
    context = calloc(1, sizeof(*context));
    destination = malloc(sizeof(uint16_t) * W * H);
    TEST_ASSERT_NOT_NULL(context);
    TEST_ASSERT_NOT_NULL(destination);
    *context = RENDER_CONTEXT_DEFAULT;
    const resolution_step_t size = {W, H};
    const resolution_config_t ladder = resolution_config(&size, 1, 1, BUDGET_US);
    framegen_example(context, &ladder);
    panned_frames = 0;
    return context;
}

/* The next view of a camera panning back and forth by a rig unit, so no two
 * frames in a row share a view. */
static render_view_t
panned(raster_rig_t* r) {
    fixture_camera_t moved = raster_rig_camera;
    moved.eye.x += (float)(panned_frames++ % 2);
    return render_view_fixture(&moved, &r->raster, 0);
}

/* One frame drawn or generated and composed, then given `cost_us` as its
 * measured cost: the host's own timings are not the board's. Whether it was
 * generated. */
static bool
show(render_context_t* c, raster_rig_t* r, const render_view_t* view, int32_t cost_us) {
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, RASTER_RIG_QUADS, view, 0));
    (void)render_context_compose(c, destination, NULL, NULL);
    const bool generated = framegen_example_generated(c);
    /* After compose: the context decides and prices from the costs before this frame's. */
    *(generated ? &c->generated_us : &c->drawn_us) = cost_us;
    return generated;
}

/* A frame's measured cost and whether it was generated. */
typedef struct {
    int32_t cost_us;
    bool generated;
} shown_t;

/* `steps` shown in turn under a panning camera, each generated or drawn as it says. */
static void
play(render_context_t* c, raster_rig_t* r, const shown_t* steps, size_t count) {
    for (size_t i = 0; i < count; i++) {
        const render_view_t view = panned(r);
        TEST_ASSERT_EQUAL(steps[i].generated, show(c, r, &view, steps[i].cost_us));
    }
}

/* One frame under the panning camera, as show(). */
static bool
show_panned(render_context_t* c, raster_rig_t* r, int32_t cost_us) {
    const render_view_t view = panned(r);
    return show(c, r, &view, cost_us);
}

/* A generated frame composes from its own picture: the drawn frame the
 * raster keeps, overwritten here after the warp, does not show. */
static void
test_a_generated_frame_composes_from_its_own_picture(void) {
    raster_rig_t* r = open_rig();
    render_context_t* c = open_context();
    const render_view_t drawn = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    const render_view_t now = stepped_view(r);
    TEST_ASSERT_FALSE(show(c, r, &drawn, BUDGET_US));
    const uint16_t overwritten = (uint16_t)~destination[0];
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, RASTER_RIG_QUADS, &now, 0));
    TEST_ASSERT_TRUE(framegen_example_generated(c));
    TEST_ASSERT_FALSE(c->priced); /* a generated frame does not teach the budget */
    uint16_t* kept = raster_color(&c->raster);
    for (int i = 0; i < c->raster.width * c->raster.height; i++) {
        kept[i] = overwritten;
    }
    (void)render_context_compose(c, destination, NULL, NULL);
    int shown = 0;
    for (int i = 0; i < W * H; i++) {
        shown += destination[i] == overwritten;
    }
    TEST_ASSERT_EQUAL_INT(0, shown);
    release_target();
}

/* Frame generation turned off after a generated frame: the destination
 * holds the warped picture, so the next drawn frame, its view and its
 * objects held, recomposes every row. */
static void
test_a_frame_drawn_after_generation_is_turned_off_recomposes_every_row(void) {
    raster_rig_t* r = open_rig();
    render_context_t* c = open_context();
    const render_view_t drawn = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    const render_view_t now = stepped_view(r);
    TEST_ASSERT_FALSE(show(c, r, &drawn, BUDGET_US));
    TEST_ASSERT_TRUE(show(c, r, &now, BUDGET_US));
    render_context_set_frame_generation(c, false);
    render_context_set_dynamic_resolution(c, NULL, NULL, 0);
    render_context_set_scale(c, 100);
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    settings.partial_redraw = true;
    settings.settle.frame_us = 0; /* Compare live draws and warps without refinement. */
    render_context_set_settings(c, &settings);
    render_context_set_changed(c, NULL, 0);
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, RASTER_RIG_QUADS, &drawn, 0));
    (void)render_context_compose(c, destination, NULL, NULL);
    const render_context_frame_t f = render_context_frame(c);
    TEST_ASSERT_FALSE(f.unchanged);
    TEST_ASSERT_EQUAL_INT(H, f.rows_end - f.rows_first);
    release_target();
}

/* While generation pays, however little the generated frame cost, the ladder
 * both policies price a drawn frame against keeps at most the caller's
 * target per shown frame (less what the frames learned outside the scaled
 * part): a drawn frame gets no more than a frame without generation. */
static void
test_dynamic_resolution_prices_a_drawn_frame_at_one_shown_frame(void) {
    raster_rig_t* r = open_rig();
    render_context_t* c = open_context();
    const int32_t drawn_us = FRAMEGEN_SHOWN_PER_DRAWN * BUDGET_US; /* a drawn frame that spent a pair's budget */
    const int32_t generated[] = {BUDGET_US / 4, BUDGET_US + (BUDGET_US / 2)};
    TEST_ASSERT_FALSE(show_panned(c, r, drawn_us));
    for (size_t i = 0; i < sizeof generated / sizeof generated[0]; i++) {
        TEST_ASSERT_TRUE(show_panned(c, r, generated[i]));
        render_context_set_frame_generation(c, true); /* as an app re-applying its settings each frame */
        TEST_ASSERT_FALSE(show_panned(c, r, drawn_us));
        TEST_ASSERT_TRUE(c->paying);
        TEST_ASSERT_LESS_OR_EQUAL_INT32(BUDGET_US, c->ladder.budget_us);
    }
    release_target();
}

/* Frames are generated once a generated one costs under
 * (100 - FRAMEGEN_GAIN_PERCENT)% of a drawn one, and then while it costs less:
 * one that saves less stops it, and after
 * FRAMEGEN_RETRY_DRAWN drawn frames, or a forgotten view, one is generated to
 * measure it again. The camera pans: a held one is never generated. */
static void
test_frames_are_generated_only_while_a_generated_one_costs_less(void) {
    raster_rig_t* r = open_rig();
    render_context_t* c = open_context();
    const int32_t drawn_us = BUDGET_US;
    const int32_t saves_too_little = drawn_us * (100 - FRAMEGEN_GAIN_PERCENT) / 100;
    const int32_t saves_enough = saves_too_little - 1;
    const shown_t before[] = {{drawn_us, false}, {saves_too_little, true}}, /* not measured yet: tried */
        after[] = {
            {saves_enough, true},                           /* retried, and it pays */
            {drawn_us, false},    {saves_too_little, true}, /* paying: held */
            {drawn_us, false},    {drawn_us, true},         /* saves nothing */
            {drawn_us, false},    {drawn_us, false},
        };
    play(c, r, before, sizeof before / sizeof before[0]);
    for (int i = 0; i < FRAMEGEN_RETRY_DRAWN; i++) {
        TEST_ASSERT_FALSE(show_panned(c, r, drawn_us));
    }
    play(c, r, after, sizeof after / sizeof after[0]);
    render_context_forget(c); /* measured again, as at the start */
    play(c, r, before, sizeof before / sizeof before[0]);
    release_target();
}

void
run_framegen_suite(void) {
    RUN_TEST(test_a_warp_to_the_drawn_view_gives_the_frame_back);
    RUN_TEST(test_a_warp_to_a_moved_camera_puts_the_card_where_a_draw_does);
    RUN_TEST(test_the_fill_completes_the_target_and_keeps_the_drawn_frame);
    RUN_TEST(test_a_warp_toward_a_surface_leaves_no_crack);
    RUN_TEST(test_the_fill_closes_cracks_and_keeps_the_drawn_frame_elsewhere);
    RUN_TEST(test_a_generated_frame_composes_from_its_own_picture);
    RUN_TEST(test_a_frame_drawn_after_generation_is_turned_off_recomposes_every_row);
    RUN_TEST(test_dynamic_resolution_prices_a_drawn_frame_at_one_shown_frame);
    RUN_TEST(test_frames_are_generated_only_while_a_generated_one_costs_less);
}

SUITE_REGISTER(run_framegen_suite);
