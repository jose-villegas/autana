/*
 * Portable suite: the finger on a demo's path (lab_path_t.orbit). A probe
 * lab's path places the capybara scene's camera on a track, looking at a
 * target that moves as it plays, as a demo does. A drag mid-play takes the
 * camera off the track to orbit the target at its distance while it moves,
 * and a double tap puts it back on the track; once the path has ended a drag
 * turns the camera from where the path left it, a released drag comes to
 * rest, and a double tap plays the path again from its start. A room keeps
 * the eye inside its walls, however far a zoom reaches.
 */

#include <math.h>
#include <string.h>

#include "suites.h"
#include "testkit/cleanup.h"
#include "unity.h"

#include "app/app.h"
#include "apps/render_lab/capybara_content.h"
#include "apps/render_lab/tests/scene_suite.h"
#include "display/display.h"
#include "gfx/gfx.h"
#include "input/input.h"
#include "input/mapping/orbit_motion_touch.h"
#include "lab/lab.h"
#include "math/linear/affine2x.h"
#include "math/scalar/units.h"
#include "scene/camera/camera.h"
#include "scene/transform/transform.h"

#define FRAME_MS       16U
#define PATH_MS        3000U
#define CAMERA_NAME    "camera"
#define DRAG_PX        40
#define DRAG_FRAMES    4
#define CENTRE_X       (GFX_WIDTH / 2)
#define CENTRE_Y       (GFX_HEIGHT / 2)
/* The fastest fling a drag here makes comes to rest within this. */
#define REST_MS        6000U
#define POSE_EPSILON   1.0E-3F
#define FACING_EPSILON 1.0E-4F
/* A zoom drags this far up the picture, a frame at a time: far past any wall. */
#define ZOOM_PX        (GFX_HEIGHT / 4)
#define ZOOM_FRAMES    8

/* The target runs from TARGET_FROM to TARGET_END over the path; the track
 * stands TRACK_OFFSET from it. */
static const vec3f_t TARGET_FROM = {-1.0F, 0.35F, 0.0F};
static const vec3f_t TARGET_END = {0.0F, 0.35F, 0.0F};
static const vec3f_t TRACK_OFFSET = {0.0F, 0.65F, -2.2F};
/* A room whose -z wall stands just behind where the track leaves the camera. */
static const box3f_t ROOM = {{-3.0F, -1.0F, -2.5F}, {3.0F, 3.0F, 3.0F}};
static const lab_orbit_reach_t REACH = {
    .pitch_min = 5.0F * MATH_RADIANS_PER_DEGREE, .zoom_in = 0.5F, .zoom_out = 1.5F, .near_clearance = 2.0F};

typedef struct {
    scene_suite_t loaded;
    entity_t camera;
    uint32_t path_ms;
    bool held;
    int seeks;
    uint32_t seek_ms;
    int plays;
    lab_path_orbit_t orbit;
} probe_t;

static probe_t probe;

static vec3f_t
target_at(uint32_t t_ms) {
    const float run = (float)(t_ms < PATH_MS ? t_ms : PATH_MS) / (float)PATH_MS;
    return vec3f_add(TARGET_FROM, vec3f_scale(vec3f_sub(TARGET_END, TARGET_FROM), run));
}

static vec3f_t
track_at(uint32_t t_ms) {
    return vec3f_add(target_at(t_ms), TRACK_OFFSET);
}

/* Places the camera on the track and moves the target, every update, as a demo does. */
static void
place_camera(void) {
    probe.orbit.target = target_at(probe.path_ms);
    transformf_t eye = transform_local(probe.camera);
    eye.position = track_at(probe.path_ms);
    transformf_look_at(&eye, probe.orbit.target, vec3f_unit_y());
    transform_set_local(probe.camera, eye);
}

static void
probe_enter(const lab_scene_t* self) {
    (void)self;
    probe.loaded = scene_suite_load(CAPYBARA_SCENE);
    probe.camera = entity_find(probe.loaded.scene, name_hash(CAMERA_NAME));
    (void)camera_activate(probe.camera);
    probe.path_ms = 0;
    probe.held = false;
    place_camera();
}

static void
probe_frame(uint32_t dt_ms) {
    (void)dt_ms;
}

static void
probe_exit(void) {
    scene_suite_release(&probe.loaded);
}

static void
probe_update(uint32_t dt_ms) {
    if (!probe.held) {
        probe.path_ms += dt_ms;
    }
    place_camera();
}

static bool
probe_seek(uint32_t t_ms) {
    probe.seeks++;
    probe.seek_ms = t_ms;
    probe.path_ms = t_ms;
    probe.held = true;
    place_camera();
    return true;
}

static void
probe_play(void) {
    probe.plays++;
    probe.held = false;
}

static lab_path_t
probe_path(void) {
    return (lab_path_t){.scene = probe.loaded.scene,
                        .entity = probe.camera,
                        .seek = probe_seek,
                        .play = probe_play,
                        .duration_ms = PATH_MS,
                        .at_ms = probe.path_ms,
                        .held = probe.held,
                        .orbit = &probe.orbit};
}

static const lab_scene_t probe_scene = {
    .key = "demo-end",
    .family = "Demo end",
    .name = "Demo end",
    .enter = probe_enter,
    .frame = probe_frame,
    .update = probe_update,
    .exit = probe_exit,
    .path = probe_path,
};

static const lab_scene_t* const probe_scenes[] = {&probe_scene};

LAB_VIEW(demo_end_view, "demo_end_probe");
static lab_t probe_lab = {
    .view = &demo_end_view,
    .console_word = "demoend",
    .scenes = probe_scenes,
    .scene_count = 1,
};
LAB_REGISTER(probe_lab);
static const app_t probe_app = {.name = "Demo End Lab", LAB_APP_CALLBACKS(probe_lab)};

static void
release_fixture(void) {
    probe_app.exit();
}

static void
fixture(void) {
    probe = (probe_t){.orbit = {.reach = REACH, .room = box3f_empty()}};
    probe_app.enter();
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_FALSE_MESSAGE(handle_is_none(probe.camera), "the capybara scene or its camera did not load");
}

/* The panel pixel `dx` right of and `dy` below the centre of the picture as
 * the shell holds it: a gesture means the same at every quarter turn. */
static vec2i_t
held_at(int dx, int dy) {
    const affine2x_t turn = affine2x_quarter_turn(display_quarter_now(), GFX_WIDTH, GFX_HEIGHT);
    const affine2x_t axes = {turn.x_axis, turn.y_axis, {0, 0}};
    const vec2i_t along = affine2x_map_pixel(&axes, (vec2i_t){dx, dy});
    return (vec2i_t){CENTRE_X + along.x, CENTRE_Y + along.y};
}

/* A finger pressed at the centre, now `dx`, `dy` from it as the picture is held. */
static input_t
finger(bool pressed, bool down, bool released, int dx, int dy) {
    input_t in = {0};
    in.pressed = pressed;
    in.down = down;
    in.released = released;
    in.press = held_at(0, 0);
    in.point = held_at(dx, dy);
    return in;
}

static void
step(const input_t* input) {
    probe_app.update(FRAME_MS, input);
}

static void
idle(uint32_t ms) {
    const input_t none = {0};
    for (uint32_t t = 0; t < ms; t += FRAME_MS) {
        step(&none);
    }
}

static void
play_to_the_end(void) {
    idle(PATH_MS + FRAME_MS);
    TEST_ASSERT_TRUE(lab_path_ended(&probe_lab));
}

/* Lands at the centre and moves right DRAG_PX a frame for DRAG_FRAMES; still held. */
static void
drag_right(void) {
    const input_t down = finger(true, true, false, 0, 0);
    step(&down);
    for (int i = 1; i <= DRAG_FRAMES; i++) {
        const input_t moved = finger(false, true, false, i * DRAG_PX, 0);
        step(&moved);
    }
}

static void
lift(int dx) {
    const input_t up = finger(false, false, true, dx, 0);
    step(&up);
}

static void
tap(void) {
    const input_t down = finger(true, true, false, 0, 0);
    step(&down);
    lift(0);
}

/* Lets a tap before it pass for one of its own. */
static void
double_tap(void) {
    idle(ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS + FRAME_MS);
    tap();
    tap();
}

/* A tap, then a second press dragged up: a zoom out, still held. */
static void
zoom_out(void) {
    tap();
    const input_t down = finger(true, true, false, 0, 0);
    step(&down);
    for (int i = 1; i <= ZOOM_FRAMES; i++) {
        input_t moved = finger(false, true, false, 0, -(i * ZOOM_PX));
        step(&moved);
    }
}

static vec3f_t
eye_now(void) {
    return transform_local(probe.camera).position;
}

static void
expect_at(vec3f_t expected, const char* message) {
    const vec3f_t at = eye_now();
    TEST_ASSERT_FLOAT_WITHIN_MESSAGE(POSE_EPSILON, expected.x, at.x, message);
    TEST_ASSERT_FLOAT_WITHIN_MESSAGE(POSE_EPSILON, expected.y, at.y, message);
    TEST_ASSERT_FLOAT_WITHIN_MESSAGE(POSE_EPSILON, expected.z, at.z, message);
}

static float
distance_to_target(void) {
    return vec3f_length(vec3f_sub(eye_now(), probe.orbit.target));
}

/* How nearly the camera's +z, which faces what it looks at, points at the target: 1 is exactly. */
static float
facing_target(void) {
    const transformf_t pose = transform_local(probe.camera);
    const vec3f_t ahead = quatf_rotate(pose.rotation, vec3f_unit_z());
    return vec3f_dot(vec3f_normalize(ahead), vec3f_normalize(vec3f_sub(probe.orbit.target, pose.position)));
}

static void
test_the_ended_path_keeps_the_camera_where_it_left_it(void) {
    fixture();
    play_to_the_end();
    idle(FRAME_MS * 4);
    expect_at(track_at(PATH_MS), "the orbit starts where the path ended");
}

static void
test_a_drag_at_the_end_turns_the_camera_about_the_target(void) {
    fixture();
    play_to_the_end();
    drag_right();
    TEST_ASSERT_FALSE_MESSAGE(fabsf(eye_now().x - track_at(PATH_MS).x) < POSE_EPSILON, "the drag turned the camera");
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, vec3f_length(TRACK_OFFSET), distance_to_target());
    TEST_ASSERT_FLOAT_WITHIN(FACING_EPSILON, 1.0F, facing_target());
}

static void
test_a_released_drag_comes_to_rest(void) {
    fixture();
    play_to_the_end();
    drag_right();
    lift(DRAG_FRAMES * DRAG_PX);
    idle(REST_MS);
    const transformf_t rested = transform_local(probe.camera);
    TEST_ASSERT_EQUAL_FLOAT(0.0F, probe_lab.state.path_orbit.motion.velocity.yaw);
    idle(FRAME_MS);
    const transformf_t after = transform_local(probe.camera);
    TEST_ASSERT_EQUAL_MEMORY(&rested, &after, sizeof rested);
}

static void
test_a_double_tap_at_the_end_plays_the_path_again(void) {
    fixture();
    play_to_the_end();
    drag_right();
    lift(DRAG_FRAMES * DRAG_PX);
    double_tap();
    TEST_ASSERT_EQUAL_INT(1, probe.seeks);
    TEST_ASSERT_EQUAL_UINT32(0, probe.seek_ms);
    TEST_ASSERT_EQUAL_INT(1, probe.plays);
    TEST_ASSERT_FALSE(lab_path_ended(&probe_lab));
    TEST_ASSERT_FALSE(probe_lab.state.off_track);
    idle(FRAME_MS);
    expect_at(track_at(probe.path_ms), "the path places its camera again");
}

static void
test_a_drag_mid_play_orbits_the_moving_target_at_its_distance(void) {
    fixture();
    idle(FRAME_MS);
    drag_right();
    TEST_ASSERT_TRUE_MESSAGE(probe_lab.state.off_track, "the drag took the camera off the track");
    const float distance = distance_to_target();
    const vec3f_t target = probe.orbit.target;
    lift(DRAG_FRAMES * DRAG_PX);
    idle(PATH_MS / 2);
    TEST_ASSERT_FALSE_MESSAGE(fabsf(probe.orbit.target.x - target.x) < POSE_EPSILON, "the target moved on");
    TEST_ASSERT_FALSE_MESSAGE(fabsf(eye_now().x - track_at(probe.path_ms).x) < POSE_EPSILON, "off the track");
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, distance, distance_to_target());
    TEST_ASSERT_FLOAT_WITHIN(FACING_EPSILON, 1.0F, facing_target());
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, probe.seeks, "the path played on");
}

static void
test_a_double_tap_mid_play_puts_the_camera_back_on_the_track(void) {
    fixture();
    idle(FRAME_MS);
    drag_right();
    lift(DRAG_FRAMES * DRAG_PX);
    double_tap();
    TEST_ASSERT_FALSE(probe_lab.state.off_track);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, probe.seeks, "it plays on from where it was");
    expect_at(track_at(probe.path_ms), "back on the track at the path's time");
    idle(FRAME_MS);
    expect_at(track_at(probe.path_ms), "the track keeps the camera");
}

/* However far the zoom reaches, the eye stops its near clearance inside the
 * wall behind it, still facing the target. */
static void
test_a_room_keeps_the_zoom_inside_its_walls(void) {
    fixture();
    probe.orbit.room = ROOM;
    play_to_the_end();
    zoom_out();
    const float margin = REACH.near_clearance * camera_lens(probe.camera)->near_z;
    TEST_ASSERT_GREATER_THAN_FLOAT_MESSAGE(vec3f_length(TRACK_OFFSET), distance_to_target(), "the zoom went out");
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, ROOM.lo.z + margin, eye_now().z);
    TEST_ASSERT_FLOAT_WITHIN(FACING_EPSILON, 1.0F, facing_target());
}

/* A seek that holds the path at its end, as "pose" does, leaves it the camera. */
static void
test_a_path_held_at_its_end_keeps_its_camera(void) {
    fixture();
    TEST_ASSERT_TRUE(lab_seek_path(&probe_lab, PATH_MS - FRAME_MS));
    idle(2 * FRAME_MS);
    TEST_ASSERT_FALSE(lab_path_ended(&probe_lab));
    drag_right();
    TEST_ASSERT_FALSE(probe_lab.state.off_track);
    expect_at(track_at(PATH_MS - FRAME_MS), "the held path still holds the camera");
}

void
run_demo_end_suite(void) {
    RUN_TEST(test_the_ended_path_keeps_the_camera_where_it_left_it);
    RUN_TEST(test_a_drag_at_the_end_turns_the_camera_about_the_target);
    RUN_TEST(test_a_released_drag_comes_to_rest);
    RUN_TEST(test_a_double_tap_at_the_end_plays_the_path_again);
    RUN_TEST(test_a_drag_mid_play_orbits_the_moving_target_at_its_distance);
    RUN_TEST(test_a_double_tap_mid_play_puts_the_camera_back_on_the_track);
    RUN_TEST(test_a_room_keeps_the_zoom_inside_its_walls);
    RUN_TEST(test_a_path_held_at_its_end_keeps_its_camera);
}

SUITE_REGISTER(run_demo_end_suite);
SUITE_READS(run_demo_end_suite, CAPYBARA_SCENE);
