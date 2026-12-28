/*
 * orbit_motion_touch: a drag turns, pans or zooms by the finger's travel the
 * way the picture is held, its last stretch included; touches that land in
 * the shell's home-edge strip never steer or tap; two quick taps are a double
 * tap and a finger held still asks for home, at fast and at slow frames.
 */

#include <math.h>
#include <stdlib.h>

#include "gfx/gfx.h"
#include "input/mapping/orbit_motion_touch.h"
#include "input/touch/touch.h"
#include "input/touch/touch_fsm.h"
#include "math/scalar/units.h"
#include "suites.h"
#include "unity.h"

#define FRAME_MS     16
#define DRAG_PX      40
#define TURN_EPSILON 1.0E-5F
#define HOME_MS      1500
#define HOME_EDGE    GESTURE_EDGE_BOTTOM
#define CENTRE_X     (GFX_WIDTH / 2)
#define CENTRE_Y     (GFX_HEIGHT / 2)
#define INSIDE_STRIP (GESTURE_HOME_ZONE_DEPTH / 2)

static const viewport_t PORTRAIT = {GFX_WIDTH, GFX_HEIGHT, 0};
static const orbit_motion_touch_drag_t TURNS = {ORBIT_MOTION_TOUCH_TURN, 1.0F, 1.0F, 1.0F, HOME_MS};
static const orbit_motion_touch_drag_t PANS = {ORBIT_MOTION_TOUCH_PAN, 1.0F, 1.0F, 1.0F, HOME_MS};
static const orbit_motion_touch_drag_t ZOOMS = {ORBIT_MOTION_TOUCH_ZOOM, 1.0F, 1.0F, 1.0F, HOME_MS};

/* What a drag does in the test running; start_over() sets it turning. */
static const orbit_motion_touch_drag_t* drag_does;

static orbit_motion_input_t
step(orbit_motion_touch_t* t, const input_t* input, uint32_t dt_ms, viewport_t viewport, gesture_edge_t home_edge) {
    return orbit_motion_touch_step(t, input, dt_ms, viewport, home_edge, drag_does);
}

static void
start_over(orbit_motion_touch_t* t) {
    drag_does = &TURNS;
    orbit_motion_touch_init(t);
}

static float
per_px(void) {
    return ORBIT_MOTION_TOUCH_TURN_PER_SHORT_SIDE / (float)(GFX_WIDTH < GFX_HEIGHT ? GFX_WIDTH : GFX_HEIGHT);
}

static input_t
finger(bool pressed, bool down, bool released, int press_x, int press_y, int x, int y) {
    input_t in = {0};
    in.pressed = pressed;
    in.down = down;
    in.released = released;
    in.press.x = press_x;
    in.press.y = press_y;
    in.point.x = x;
    in.point.y = y;
    return in;
}

/* Lands at (x0, y0), moves to (x1, y1) over one frame and holds there; the
 * steering of the moving frame. */
static orbit_motion_input_t
drag_on(orbit_motion_touch_t* t, viewport_t viewport, gesture_edge_t home_edge, int x0, int y0, int x1, int y1) {
    const input_t down = finger(true, true, false, x0, y0, x0, y0);
    (void)step(t, &down, FRAME_MS, viewport, home_edge);
    const input_t moved = finger(false, true, false, x0, y0, x1, y1);
    return step(t, &moved, FRAME_MS, viewport, home_edge);
}

static orbit_motion_input_t
lift_at(orbit_motion_touch_t* t, int press_x, int press_y, int x, int y) {
    const input_t up = finger(false, false, true, press_x, press_y, x, y);
    return step(t, &up, FRAME_MS, PORTRAIT, HOME_EDGE);
}

/* A tap at the centre; whether it completed a double tap. */
static bool
tap(orbit_motion_touch_t* t) {
    const input_t down = finger(true, true, false, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y);
    (void)step(t, &down, FRAME_MS, PORTRAIT, HOME_EDGE);
    (void)lift_at(t, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y);
    return t->double_tapped;
}

static void
wait_ms(orbit_motion_touch_t* t, uint32_t ms) {
    const input_t idle = {0};
    (void)step(t, &idle, ms, PORTRAIT, HOME_EDGE);
}

void
test_orbit_motion_touch_a_drag_turns_by_its_travel_right_turning_the_eye_left_and_down_raising_it(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const orbit_motion_input_t out =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y + DRAG_PX);
    TEST_ASSERT_TRUE(out.held);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -DRAG_PX * per_px(), out.yaw_turn);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, DRAG_PX * per_px(), out.pitch_turn);
}

void
test_orbit_motion_touch_a_drag_across_the_shorter_side_turns_the_named_amount(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const int shorter = GFX_WIDTH < GFX_HEIGHT ? GFX_WIDTH : GFX_HEIGHT;
    const orbit_motion_input_t out =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X - shorter / 2, CENTRE_Y, CENTRE_X + shorter / 2, CENTRE_Y);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -ORBIT_MOTION_TOUCH_TURN_PER_SHORT_SIDE, out.yaw_turn);
}

void
test_orbit_motion_touch_a_turned_panel_steers_by_the_upright_picture(void) {
    /* A quarter turn makes the panel's x the picture's y: a drag along the
     * panel's x tilts rather than turns. */
    orbit_motion_touch_t t;
    start_over(&t);
    const viewport_t turned = {GFX_WIDTH, GFX_HEIGHT, 1};
    const orbit_motion_input_t out = drag_on(&t, turned, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, 0.0F, out.yaw_turn);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, DRAG_PX * per_px(), fabsf(out.pitch_turn));
}

void
test_orbit_motion_touch_the_home_strip_reserves_a_drag(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const orbit_motion_input_t out =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, GFX_HEIGHT - INSIDE_STRIP, CENTRE_X + DRAG_PX, CENTRE_Y);
    TEST_ASSERT_FALSE(out.held);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.yaw_turn);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.pitch_turn);
}

void
test_orbit_motion_touch_the_opposite_strip_steers_a_drag(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const orbit_motion_input_t out =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, INSIDE_STRIP, CENTRE_X + DRAG_PX, CENTRE_Y);
    TEST_ASSERT_TRUE(out.held);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -DRAG_PX * per_px(), out.yaw_turn);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, (CENTRE_Y - INSIDE_STRIP) * per_px(), out.pitch_turn);
}

void
test_orbit_motion_touch_the_left_home_strip_reserves_a_landscape_drag(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const viewport_t landscape = {GFX_WIDTH, GFX_HEIGHT, 1};
    const orbit_motion_input_t out =
        drag_on(&t, landscape, GESTURE_EDGE_LEFT, INSIDE_STRIP, CENTRE_Y, INSIDE_STRIP + DRAG_PX, CENTRE_Y);
    TEST_ASSERT_FALSE(out.held);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.yaw_turn);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.pitch_turn);
}

void
test_orbit_motion_touch_opposite_the_left_home_strip_steers_a_landscape_drag(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const viewport_t landscape = {GFX_WIDTH, GFX_HEIGHT, 1};
    const int x = GFX_WIDTH - INSIDE_STRIP;
    const orbit_motion_input_t out = drag_on(&t, landscape, GESTURE_EDGE_LEFT, x, CENTRE_Y, x - DRAG_PX, CENTRE_Y);
    TEST_ASSERT_TRUE(out.held);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, DRAG_PX * per_px(), fabsf(out.pitch_turn));
}

void
test_orbit_motion_touch_two_taps_opposite_home_are_one_double_tap(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const input_t down = finger(true, true, false, CENTRE_X, INSIDE_STRIP, CENTRE_X, INSIDE_STRIP);
    const bool doubles[] = {false, true, false};
    for (size_t i = 0; i < sizeof doubles / sizeof doubles[0]; i++) {
        (void)step(&t, &down, FRAME_MS, PORTRAIT, HOME_EDGE);
        (void)lift_at(&t, CENTRE_X, INSIDE_STRIP, CENTRE_X, INSIDE_STRIP);
        TEST_ASSERT_EQUAL_INT(doubles[i], t.double_tapped);
        wait_ms(&t, ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS / 2);
    }
}

void
test_orbit_motion_touch_a_drag_from_a_side_edge_steers_when_home_is_at_the_bottom(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const orbit_motion_input_t out =
        drag_on(&t, PORTRAIT, HOME_EDGE, INSIDE_STRIP, CENTRE_Y, INSIDE_STRIP + DRAG_PX, CENTRE_Y);
    TEST_ASSERT_TRUE(out.held);
}

void
test_orbit_motion_touch_two_quick_taps_are_one_double_tap(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    TEST_ASSERT_FALSE(tap(&t));
    wait_ms(&t, ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS / 2);
    TEST_ASSERT_TRUE(tap(&t));
    wait_ms(&t, ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS / 2);
    TEST_ASSERT_FALSE_MESSAGE(tap(&t), "a third tap starts a new pair");
}

void
test_orbit_motion_touch_taps_too_far_apart_are_not_a_double_tap(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    (void)tap(&t);
    wait_ms(&t, ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS + FRAME_MS);
    TEST_ASSERT_FALSE(tap(&t));
}

void
test_orbit_motion_touch_a_drag_between_two_taps_breaks_the_pair(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    (void)tap(&t);
    (void)drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y);
    (void)lift_at(&t, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y);
    TEST_ASSERT_FALSE(tap(&t));
}

void
test_orbit_motion_touch_a_long_press_is_not_a_tap(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    (void)tap(&t);
    const input_t down = finger(true, true, false, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y);
    (void)step(&t, &down, FRAME_MS, PORTRAIT, HOME_EDGE);
    const input_t held = finger(false, true, false, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y);
    (void)step(&t, &held, ORBIT_MOTION_TOUCH_TAP_MAX_MS + 1, PORTRAIT, HOME_EDGE);
    (void)lift_at(&t, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y);
    TEST_ASSERT_FALSE(t.double_tapped);
}

void
test_orbit_motion_touch_a_tap_within_its_slop_still_counts(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    (void)tap(&t);
    (void)drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + ORBIT_MOTION_TOUCH_TAP_SLOP_PX, CENTRE_Y);
    (void)lift_at(&t, CENTRE_X, CENTRE_Y, CENTRE_X + ORBIT_MOTION_TOUCH_TAP_SLOP_PX, CENTRE_Y);
    TEST_ASSERT_TRUE(t.double_tapped);
}

void
test_orbit_motion_touch_a_wobble_within_a_taps_slop_turns_and_zooms_nothing(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const int wobbled = CENTRE_X + ORBIT_MOTION_TOUCH_TAP_SLOP_PX;
    const orbit_motion_input_t lone = drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, wobbled, CENTRE_Y);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, lone.yaw_turn);
    (void)lift_at(&t, CENTRE_X, CENTRE_Y, wobbled, CENTRE_Y);
    const int sunk = CENTRE_Y + ORBIT_MOTION_TOUCH_TAP_SLOP_PX;
    const orbit_motion_input_t second = drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X, sunk);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, second.zoom_turn);
}

void
test_orbit_motion_touch_taps_in_the_home_strip_are_no_double_tap(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const int y = GFX_HEIGHT - INSIDE_STRIP;
    for (int i = 0; i < 2; i++) {
        const input_t down = finger(true, true, false, CENTRE_X, y, CENTRE_X, y);
        (void)step(&t, &down, FRAME_MS, PORTRAIT, HOME_EDGE);
        (void)lift_at(&t, CENTRE_X, y, CENTRE_X, y);
        TEST_ASSERT_FALSE(t.double_tapped);
    }
}

static float
zoom_per_px(void) {
    return ORBIT_MOTION_TOUCH_ZOOM_PER_SHORT_SIDE / (float)(GFX_WIDTH < GFX_HEIGHT ? GFX_WIDTH : GFX_HEIGHT);
}

void
test_orbit_motion_touch_a_tap_then_a_drag_down_zooms_in_without_turning(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    (void)tap(&t);
    const orbit_motion_input_t out =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y + DRAG_PX);
    TEST_ASSERT_TRUE(out.held);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -DRAG_PX * zoom_per_px(), out.zoom_turn);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.yaw_turn);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.pitch_turn);
}

void
test_orbit_motion_touch_a_tap_then_a_drag_up_zooms_out_and_is_no_double_tap(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    (void)tap(&t);
    const orbit_motion_input_t out = drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y - DRAG_PX);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, DRAG_PX * zoom_per_px(), out.zoom_turn);
    (void)lift_at(&t, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y - DRAG_PX);
    TEST_ASSERT_FALSE(t.double_tapped);
}

void
test_orbit_motion_touch_a_lone_drag_turns_and_never_zooms(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const orbit_motion_input_t out = drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y + DRAG_PX);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.zoom_turn);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, DRAG_PX * per_px(), out.pitch_turn);
}

void
test_orbit_motion_touch_a_second_press_in_the_home_strip_neither_zooms_nor_turns(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    (void)tap(&t);
    const int y = GFX_HEIGHT - INSIDE_STRIP;
    const orbit_motion_input_t out = drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, y, CENTRE_X, y - DRAG_PX);
    TEST_ASSERT_FALSE(out.held);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.zoom_turn);
}

static void
test_pan_on_a_turned_panel_preserves_zoom_and_the_home_strip(void) {
    const viewport_t turned = {GFX_WIDTH, GFX_HEIGHT, 1};
    orbit_motion_touch_t t;
    start_over(&t);
    drag_does = &PANS;
    const orbit_motion_input_t pan =
        drag_on(&t, turned, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y + DRAG_PX);
    const float travel = (float)DRAG_PX / GFX_WIDTH;
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -travel, pan.travel.x);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -travel, pan.travel.y);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, pan.yaw_turn);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, pan.pitch_turn);
    const int edge = GFX_HEIGHT - INSIDE_STRIP;
    TEST_ASSERT_FALSE(drag_on(&t, turned, HOME_EDGE, CENTRE_X, edge, CENTRE_X, CENTRE_Y).held);
    (void)tap(&t);
    const orbit_motion_input_t zoom =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y + DRAG_PX);
    const float expected = -DRAG_PX * ORBIT_MOTION_TOUCH_ZOOM_PER_SHORT_SIDE / GFX_WIDTH;
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, expected, zoom.zoom_turn);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, zoom.travel.y);
    start_over(&t);
    (void)tap(&t);
    const orbit_motion_input_t normal =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y + DRAG_PX);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, expected, normal.zoom_turn);
    start_over(&t);
    const orbit_motion_input_t turn =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y + DRAG_PX);
    const float angle = DRAG_PX * per_px();
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, angle, turn.pitch_turn);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -angle, turn.yaw_turn);
}

static void
test_orbit_motion_touch_a_zooming_drag_needs_no_tap_and_takes_only_the_vertical(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    drag_does = &ZOOMS;
    const orbit_motion_input_t out =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y + DRAG_PX);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -DRAG_PX * zoom_per_px(), out.zoom_turn);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.yaw_turn);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, out.pitch_turn);
    TEST_ASSERT_TRUE(vec3f_equal(vec3f_zero(), out.travel));
}

/* Each factor scales its own action, the tap-drag's zoom too. */
static void
test_orbit_motion_touch_each_action_moves_its_factor_times_as_far(void) {
    static const orbit_motion_touch_drag_t strong[] = {{ORBIT_MOTION_TOUCH_TURN, 2.0F, 3.0F, 4.0F, HOME_MS},
                                                       {ORBIT_MOTION_TOUCH_PAN, 2.0F, 3.0F, 4.0F, HOME_MS}};
    orbit_motion_touch_t t;
    start_over(&t);
    drag_does = &strong[0];
    const orbit_motion_input_t turn =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y + DRAG_PX);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, strong[0].turn * DRAG_PX * per_px(), turn.pitch_turn);
    drag_does = &strong[1];
    const orbit_motion_input_t pan = drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y + DRAG_PX);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, strong[1].pan * DRAG_PX / GFX_WIDTH, pan.travel.y);
    (void)lift_at(&t, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y + DRAG_PX);
    (void)tap(&t);
    const orbit_motion_input_t zoom =
        drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y + DRAG_PX);
    TEST_ASSERT_FLOAT_WITHIN(TURN_EPSILON, -strong[1].zoom * DRAG_PX * zoom_per_px(), zoom.zoom_turn);
}

/* Frames as fast as the panel's and as slow as a heavy scene's. */
static const uint32_t frame_times[] = {FRAME_MS, 60, 110};
#define FRAME_TIMES (sizeof frame_times / sizeof frame_times[0])
#define SAMPLE_MS   (1000 / TOUCH_POLL_HZ)
/* Idle time played after the last contact, for a late frame to see its lift. */
#define TAIL_MS     300

/* A finger down over [from_ms, to_ms), moving from the centre down `down_px` over it. */
typedef struct {
    int from_ms, to_ms, down_px;
} contact_t;

typedef struct {
    int doubles, homes;
    float pitch, zoom;
} played_t;

/* The contact down at `ms`, NULL between them. */
static const contact_t*
contact_at(const contact_t* contacts, int count, int ms) {
    for (int i = 0; i < count; i++) {
        if (ms >= contacts[i].from_ms && ms < contacts[i].to_ms) {
            return &contacts[i];
        }
    }
    return NULL;
}

/* One poll of the panel at `ms`, `on` the contact it finds; a contact has gone its whole way by its last poll. */
static void
poll(touch_fsm_t* fsm, const contact_t* on, int ms) {
    vec2i_t at = {CENTRE_X, CENTRE_Y};
    if (on != NULL) {
        const int last = on->to_ms - SAMPLE_MS - on->from_ms;
        at.y += last > 0 ? on->down_px * (ms - on->from_ms) / last : 0;
    }
    touch_fsm_update(fsm, on != NULL, on == NULL, at, (int64_t)ms * MATH_US_PER_MS);
}

/* One frame: takes what the polls gathered and adds what it steers to `played`. */
static void
play_frame(touch_fsm_t* fsm, orbit_motion_touch_t* t, uint32_t frame_ms, played_t* played) {
    input_t in = {0};
    touch_fsm_take(fsm, &in);
    const orbit_motion_input_t out = step(t, &in, frame_ms, PORTRAIT, HOME_EDGE);
    played->doubles += t->double_tapped;
    played->homes += out.reset;
    played->pitch += out.pitch_turn;
    played->zoom += out.zoom_turn;
}

/* `contacts` through the touch poller's own state machine, read by a frame
 * every `frame_ms`, the first at `phase_ms`. */
static played_t
play(const contact_t* contacts, int count, uint32_t frame_ms, int phase_ms) {
    touch_fsm_t fsm;
    touch_fsm_init(&fsm);
    orbit_motion_touch_t t;
    orbit_motion_touch_init(&t);
    played_t played = {0};
    int next_frame = phase_ms;
    const int end_ms = contacts[count - 1].to_ms + TAIL_MS;
    for (int ms = 0; ms < end_ms; ms++) {
        if (ms % SAMPLE_MS == 0) {
            poll(&fsm, contact_at(contacts, count, ms), ms);
        }
        if (ms == next_frame) {
            next_frame += (int)frame_ms;
            play_frame(&fsm, &t, frame_ms, &played);
        }
    }
    return played;
}

/* Every quick pair is seen wherever the frames fall, down to taps shorter
 * than a frame: the gap may stretch by a frame, so it is surely in time up to
 * one frame short of ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS. */
static void
test_orbit_motion_touch_a_double_tap_is_seen_at_every_frame_time_and_phase(void) {
    drag_does = &TURNS;
    for (size_t f = 0; f < FRAME_TIMES; f++) {
        const int surely_ms = ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS - (int)frame_times[f];
        for (int down_ms = 40; down_ms <= 120; down_ms += 20) {
            for (int gap_ms = 80; gap_ms <= surely_ms; gap_ms += 20) {
                const contact_t pair[] = {{0, down_ms, 0}, {down_ms + gap_ms, (2 * down_ms) + gap_ms, 0}};
                for (int phase = 0; phase < (int)frame_times[f]; phase += 5) {
                    const played_t played = play(pair, 2, frame_times[f], phase);
                    TEST_ASSERT_EQUAL_INT(1, played.doubles);
                    TEST_ASSERT_EQUAL_INT(0, played.homes);
                }
            }
        }
    }
}

static void
test_orbit_motion_touch_a_slow_pair_is_no_double_tap_at_any_frame_time(void) {
    drag_does = &TURNS;
    for (size_t f = 0; f < FRAME_TIMES; f++) {
        const int gap_ms = ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS + (int)frame_times[f] + SAMPLE_MS;
        const contact_t pair[] = {{0, 80, 0}, {80 + gap_ms, 160 + gap_ms, 0}};
        for (int phase = 0; phase < (int)frame_times[f]; phase += 5) {
            TEST_ASSERT_EQUAL_INT(0, play(pair, 2, frame_times[f], phase).doubles);
        }
    }
}

static void
test_orbit_motion_touch_a_still_finger_asks_for_home_once_and_never_early(void) {
    drag_does = &TURNS;
    for (size_t f = 0; f < FRAME_TIMES; f++) {
        const int late_ms = HOME_MS + (2 * (int)frame_times[f]);
        const contact_t early = {0, HOME_MS, 0};
        const contact_t held = {0, 3 * late_ms, 0};
        for (int phase = 0; phase < (int)frame_times[f]; phase += 5) {
            TEST_ASSERT_EQUAL_INT(0, play(&early, 1, frame_times[f], phase).homes);
            TEST_ASSERT_EQUAL_INT(1, play(&held, 1, frame_times[f], phase).homes);
        }
    }
}

/* A still finger at the centre for `ms` more, a frame at a time; whether it asked for home. */
static bool
rest(orbit_motion_touch_t* t, int ms) {
    const input_t still = finger(false, true, false, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y);
    bool home = false;
    for (int held = 0; held < ms; held += FRAME_MS) {
        home = step(t, &still, FRAME_MS, PORTRAIT, HOME_EDGE).reset || home;
    }
    return home;
}

static void
land_at_centre(orbit_motion_touch_t* t) {
    const input_t down = finger(true, true, false, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y);
    (void)step(t, &down, FRAME_MS, PORTRAIT, HOME_EDGE);
}

/* Said in time to let go, and taken back by a lift, by a move, and when home is asked for. */
static void
test_orbit_motion_touch_a_still_finger_says_home_is_coming(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    land_at_centre(&t);
    TEST_ASSERT_FALSE(rest(&t, ORBIT_MOTION_TOUCH_HOME_HINT_MS - (2 * FRAME_MS)));
    TEST_ASSERT_FALSE(t.home_coming);
    TEST_ASSERT_FALSE(rest(&t, 3 * FRAME_MS));
    TEST_ASSERT_TRUE(t.home_coming);
    TEST_ASSERT_FALSE(lift_at(&t, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y).reset);
    TEST_ASSERT_FALSE_MESSAGE(t.home_coming, "a lift takes it back");

    land_at_centre(&t);
    TEST_ASSERT_FALSE(rest(&t, HOME_MS - (2 * FRAME_MS)));
    TEST_ASSERT_TRUE(t.home_coming);
    const input_t moved = finger(false, true, false, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y);
    TEST_ASSERT_LESS_THAN_FLOAT(0.0F, step(&t, &moved, FRAME_MS, PORTRAIT, HOME_EDGE).yaw_turn);
    TEST_ASSERT_FALSE_MESSAGE(t.home_coming, "a drag takes it back");
    TEST_ASSERT_FALSE_MESSAGE(rest(&t, 2 * HOME_MS), "back where it landed it has still strayed");
    TEST_ASSERT_FALSE(t.home_coming);
    (void)lift_at(&t, CENTRE_X, CENTRE_Y, CENTRE_X, CENTRE_Y);

    land_at_centre(&t);
    TEST_ASSERT_TRUE(rest(&t, HOME_MS + FRAME_MS));
    TEST_ASSERT_FALSE(t.home_coming);
}

/* A press that landed with home off never asks, whatever changes under it, and still drags. */
static void
test_orbit_motion_touch_home_is_on_or_off_from_the_landing(void) {
    static const orbit_motion_touch_drag_t never = {ORBIT_MOTION_TOUCH_TURN, 1.0F, 1.0F, 1.0F, 0};
    orbit_motion_touch_t t;
    start_over(&t);
    drag_does = &never;
    land_at_centre(&t);
    TEST_ASSERT_FALSE(rest(&t, HOME_MS));
    drag_does = &TURNS;
    TEST_ASSERT_FALSE(rest(&t, 2 * HOME_MS));
    TEST_ASSERT_FALSE(t.home_coming);
    const input_t moved = finger(false, true, false, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y);
    TEST_ASSERT_LESS_THAN_FLOAT(0.0F, step(&t, &moved, FRAME_MS, PORTRAIT, HOME_EDGE).yaw_turn);
}

/* Held after a tap it asks for home and is no double tap. */
static void
test_orbit_motion_touch_a_long_press_right_after_a_tap_asks_for_home(void) {
    drag_does = &TURNS;
    for (size_t f = 0; f < FRAME_TIMES; f++) {
        const contact_t pair[] = {{0, 80, 0}, {200, 200 + (2 * HOME_MS), 0}};
        const played_t played = play(pair, 2, frame_times[f], 0);
        TEST_ASSERT_EQUAL_INT(1, played.homes);
        TEST_ASSERT_EQUAL_INT(0, played.doubles);
        TEST_ASSERT_EQUAL_FLOAT(0.0F, played.zoom);
    }
}

static void
test_orbit_motion_touch_a_drag_that_pauses_never_asks_for_home(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    (void)drag_on(&t, PORTRAIT, HOME_EDGE, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y);
    const input_t still = finger(false, true, false, CENTRE_X, CENTRE_Y, CENTRE_X + DRAG_PX, CENTRE_Y);
    const orbit_motion_input_t out = step(&t, &still, 2 * HOME_MS, PORTRAIT, HOME_EDGE);
    TEST_ASSERT_FALSE(out.reset);
    TEST_ASSERT_TRUE(out.held);
}

static void
test_orbit_motion_touch_a_long_press_in_the_home_strip_is_the_shells(void) {
    orbit_motion_touch_t t;
    start_over(&t);
    const int y = GFX_HEIGHT - INSIDE_STRIP;
    const input_t down = finger(true, true, false, CENTRE_X, y, CENTRE_X, y);
    const input_t still = finger(false, true, false, CENTRE_X, y, CENTRE_X, y);
    (void)step(&t, &down, FRAME_MS, PORTRAIT, HOME_EDGE);
    TEST_ASSERT_FALSE(step(&t, &still, 2 * HOME_MS, PORTRAIT, HOME_EDGE).reset);
}

/* A swipe turns by its whole travel, short of a tap's slop, however few
 * frames it lasts: one shorter than a frame arrives whole with its lift. */
static void
test_orbit_motion_touch_a_fast_swipe_loses_nothing_to_the_frame_time(void) {
    drag_does = &TURNS;
    static const int swipe_ms[] = {50, 100, 150, 300};
    const int travel_px = GFX_WIDTH / 2;
    for (size_t f = 0; f < FRAME_TIMES; f++) {
        for (size_t s = 0; s < sizeof swipe_ms / sizeof swipe_ms[0]; s++) {
            const contact_t swipe = {0, swipe_ms[s], travel_px};
            for (int phase = 0; phase < (int)frame_times[f]; phase += 5) {
                TEST_ASSERT_FLOAT_WITHIN((ORBIT_MOTION_TOUCH_TAP_SLOP_PX * per_px()) + TURN_EPSILON,
                                         (float)travel_px * per_px(), play(&swipe, 1, frame_times[f], phase).pitch);
            }
        }
    }
}

void
run_orbit_motion_touch_suite(void) {
    RUN_TEST(test_pan_on_a_turned_panel_preserves_zoom_and_the_home_strip);
    RUN_TEST(test_orbit_motion_touch_a_tap_then_a_drag_down_zooms_in_without_turning);
    RUN_TEST(test_orbit_motion_touch_a_tap_then_a_drag_up_zooms_out_and_is_no_double_tap);
    RUN_TEST(test_orbit_motion_touch_a_zooming_drag_needs_no_tap_and_takes_only_the_vertical);
    RUN_TEST(test_orbit_motion_touch_each_action_moves_its_factor_times_as_far);
    RUN_TEST(test_orbit_motion_touch_a_double_tap_is_seen_at_every_frame_time_and_phase);
    RUN_TEST(test_orbit_motion_touch_a_slow_pair_is_no_double_tap_at_any_frame_time);
    RUN_TEST(test_orbit_motion_touch_a_still_finger_asks_for_home_once_and_never_early);
    RUN_TEST(test_orbit_motion_touch_a_still_finger_says_home_is_coming);
    RUN_TEST(test_orbit_motion_touch_home_is_on_or_off_from_the_landing);
    RUN_TEST(test_orbit_motion_touch_a_long_press_right_after_a_tap_asks_for_home);
    RUN_TEST(test_orbit_motion_touch_a_drag_that_pauses_never_asks_for_home);
    RUN_TEST(test_orbit_motion_touch_a_long_press_in_the_home_strip_is_the_shells);
    RUN_TEST(test_orbit_motion_touch_a_fast_swipe_loses_nothing_to_the_frame_time);
    RUN_TEST(test_orbit_motion_touch_a_lone_drag_turns_and_never_zooms);
    RUN_TEST(test_orbit_motion_touch_a_second_press_in_the_home_strip_neither_zooms_nor_turns);
    RUN_TEST(test_orbit_motion_touch_a_drag_turns_by_its_travel_right_turning_the_eye_left_and_down_raising_it);
    RUN_TEST(test_orbit_motion_touch_a_drag_across_the_shorter_side_turns_the_named_amount);
    RUN_TEST(test_orbit_motion_touch_a_turned_panel_steers_by_the_upright_picture);
    RUN_TEST(test_orbit_motion_touch_the_home_strip_reserves_a_drag);
    RUN_TEST(test_orbit_motion_touch_the_opposite_strip_steers_a_drag);
    RUN_TEST(test_orbit_motion_touch_the_left_home_strip_reserves_a_landscape_drag);
    RUN_TEST(test_orbit_motion_touch_opposite_the_left_home_strip_steers_a_landscape_drag);
    RUN_TEST(test_orbit_motion_touch_two_taps_opposite_home_are_one_double_tap);
    RUN_TEST(test_orbit_motion_touch_a_drag_from_a_side_edge_steers_when_home_is_at_the_bottom);
    RUN_TEST(test_orbit_motion_touch_two_quick_taps_are_one_double_tap);
    RUN_TEST(test_orbit_motion_touch_taps_too_far_apart_are_not_a_double_tap);
    RUN_TEST(test_orbit_motion_touch_a_drag_between_two_taps_breaks_the_pair);
    RUN_TEST(test_orbit_motion_touch_a_long_press_is_not_a_tap);
    RUN_TEST(test_orbit_motion_touch_a_tap_within_its_slop_still_counts);
    RUN_TEST(test_orbit_motion_touch_a_wobble_within_a_taps_slop_turns_and_zooms_nothing);
    RUN_TEST(test_orbit_motion_touch_taps_in_the_home_strip_are_no_double_tap);
}

SUITE_REGISTER(run_orbit_motion_touch_suite);
