/*
 * Portable suite: the finger on a lab's scenes. Three probe scenes stand for
 * the three kinds: a path that seeks itself and plays once about a subject
 * (the capybara's camera on a track), a director's flight with no subject
 * (the stress scene's swing), and a fitted orbit round an animated subject.
 * In each a drag pauses the scene on the frame shown, its clocks and its
 * update() with it, and turns the camera; a double tap lets it go on from
 * that moment, the path's camera back on its track, and replays a path that
 * has ended. A wobbling tap and a swipe from the home edge do nothing, and a
 * pose a seek holds stays held.
 */

#include <math.h>
#include <string.h>

#include "suites.h"
#include "testkit/cleanup.h"
#include "unity.h"

#include "app/app.h"
#include "apps/render_lab/capybara_content.h"
#include "apps/render_lab/stress/stress_preset.h"
#include "apps/render_lab/tests/scene_suite.h"
#include "display/display.h"
#include "gfx/gfx.h"
#include "input/input.h"
#include "input/mapping/orbit_motion_touch.h"
#include "input/touch/gesture.h"
#include "lab/lab.h"
#include "math/linear/affine2x.h"
#include "math/scalar/units.h"
#include "render/r3d_lit_mesh.h"
#include "scene/animator/animator.h"
#include "scene/camera/camera.h"
#include "scene/director/director.h"
#include "scene/renderer/renderer.h"
#include "scene/scene_internal.h"
#include "scene/scene_shell.h"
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
/* A tap's wobble: the most a finger strays without dragging. */
#define WOBBLE_PX      ORBIT_MOTION_TOUCH_TAP_SLOP_PX
/* The picture's side the frames are drawn at: small, since no test reads it. */
#define PICTURE_PX     32
/* How far ahead of its camera the flight's orbit turns, and how long it flies first. */
#define AHEAD          4.0F
#define FLOWN_MS       (20U * FRAME_MS)
#define HOME_PITCH     (15.0F * MATH_RADIANS_PER_DEGREE)

#define TRACK_KEY      "demo-end"
#define FLIGHT_KEY     "demo-flight"
#define FITTED_KEY     "demo-fitted"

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
    entity_t subject;
    int updates;
    uint32_t path_ms;
    bool held;
    int seeks;
    uint32_t seek_ms;
    int plays;
    lab_path_orbit_t orbit;
    lab_orbit_t fitted;
    bool camera_taken; /* the app holds the camera */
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
    probe.updates++;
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
                        .orbit = &probe.orbit};
}

/* The stress scene's camera, flown by its director. */
static void
flight_enter(const lab_scene_t* self) {
    (void)self;
    probe.loaded = scene_suite_load(STRESS_SCENE);
    probe.camera = entity_find(probe.loaded.scene, name_hash(STRESS_CAMERA));
    (void)camera_activate(probe.camera);
    probe.orbit.ahead = AHEAD;
}

static lab_path_t
flight_path(void) {
    return (lab_path_t){.scene = probe.loaded.scene, .entity = probe.camera, .orbit = &probe.orbit};
}

static void
count_update(uint32_t dt_ms) {
    (void)dt_ms;
    probe.updates++;
}

/* The capybara playing its first clip, its camera fitted round it. */
static void
fitted_enter(const lab_scene_t* self) {
    (void)self;
    probe.loaded = scene_suite_load(CAPYBARA_SCENE);
    probe.camera = entity_find(probe.loaded.scene, name_hash(CAMERA_NAME));
    probe.subject = entity_find(probe.loaded.scene, name_hash(CAPYBARA_SUBJECT));
    (void)camera_activate(probe.camera);
    (void)animator_play(probe.subject, 0, 0);
    const lab_orbit_frame_t frame = {.home_pitch = HOME_PITCH, .reach = REACH};
    TEST_ASSERT_TRUE(lab_orbit_fit(&probe.fitted, probe.camera,
                                   r3d_lit_mesh_bounding_sphere(renderer_mesh(probe.subject)), &frame, 1.0F));
}

static lab_orbit_t*
fitted_orbit(void) {
    return &probe.fitted;
}

static lab_path_t
fitted_path(void) {
    return (lab_path_t){.scene = probe.loaded.scene, .entity = probe.subject};
}

/* A probe scene; the rest are its path and orbit. */
#define PROBE_SCENE(key_, name_, enter_, update_, ...)                                                                 \
    {.key = key_,                                                                                                      \
     .family = name_,                                                                                                  \
     .name = name_,                                                                                                    \
     .enter = enter_,                                                                                                  \
     .frame = probe_frame,                                                                                             \
     .update = update_,                                                                                                \
     .exit = probe_exit,                                                                                               \
     __VA_ARGS__}

static const lab_scene_t track_scene =
    PROBE_SCENE(TRACK_KEY, "Demo end", probe_enter, probe_update, .path = probe_path);
static const lab_scene_t flight_scene =
    PROBE_SCENE(FLIGHT_KEY, "Demo flight", flight_enter, count_update, .path = flight_path);
static const lab_scene_t fitted_scene =
    PROBE_SCENE(FITTED_KEY, "Demo fitted", fitted_enter, count_update, .orbit = fitted_orbit, .path = fitted_path);

static const lab_scene_t* const probe_scenes[] = {&track_scene, &flight_scene, &fitted_scene};

static bool
camera_taken(void) {
    return probe.camera_taken;
}

LAB_VIEW(demo_end_view, "demo_end_probe");
static lab_t probe_lab = {
    .view = &demo_end_view,
    .console_word = "demoend",
    .scenes = probe_scenes,
    .scene_count = sizeof probe_scenes / sizeof probe_scenes[0],
    .hooks = {.camera_taken = camera_taken},
};
LAB_REGISTER(probe_lab);
static const app_t probe_app = {.name = "Demo End Lab", LAB_APP_CALLBACKS(probe_lab)};

static void
release_fixture(void) {
    probe_app.exit();
    scene_unload_all();
}

static void
fixture_on(const char* key) {
    probe = (probe_t){.orbit = {.reach = REACH}};
    probe_lab.start_key = key;
    probe_app.enter();
    suite_set_test_cleanup(release_fixture);
    TEST_ASSERT_FALSE_MESSAGE(handle_is_none(probe.camera), "the probe's scene or its camera did not load");
}

static void
fixture(void) {
    fixture_on(TRACK_KEY);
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

/* A frame as the shell makes it: the lab's update, then the scenes' clocks and the draw. */
static void
step(const input_t* input) {
    probe_app.update(FRAME_MS, input);
    scene_render(FRAME_MS, 0, PICTURE_PX, PICTURE_PX);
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

/* Lands at the centre. */
static void
land(void) {
    const input_t down = finger(true, true, false, 0, 0);
    step(&down);
}

/* Moves the held finger `dx` right of the centre. */
static void
slide(int dx) {
    const input_t moved = finger(false, true, false, dx, 0);
    step(&moved);
}

static void
lift(int dx) {
    const input_t up = finger(false, false, true, dx, 0);
    step(&up);
}

/* Lands at the centre and moves right DRAG_PX a frame for DRAG_FRAMES; still held. */
static void
drag_right(void) {
    land();
    for (int i = 1; i <= DRAG_FRAMES; i++) {
        slide(i * DRAG_PX);
    }
}

static void
tap(void) {
    land();
    lift(0);
}

static void
swipe(void) {
    drag_right();
    lift(DRAG_FRAMES * DRAG_PX);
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
    land();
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
distance_to(vec3f_t point) {
    return vec3f_length(vec3f_sub(eye_now(), point));
}

/* How nearly the camera's +z, which faces what it looks at, points at `point`: 1 is exactly. */
static float
facing(vec3f_t point) {
    const transformf_t pose = transform_local(probe.camera);
    const vec3f_t ahead = quatf_rotate(pose.rotation, vec3f_unit_z());
    return vec3f_dot(vec3f_normalize(ahead), vec3f_normalize(vec3f_sub(point, pose.position)));
}

static void
expect_orbiting(vec3f_t point, float distance) {
    TEST_ASSERT_FLOAT_WITHIN_MESSAGE(POSE_EPSILON, distance, distance_to(point), "at its distance");
    TEST_ASSERT_FLOAT_WITHIN_MESSAGE(FACING_EPSILON, 1.0F, facing(point), "facing it");
}

static void
test_the_ended_path_keeps_the_camera_where_it_left_it(void) {
    fixture();
    play_to_the_end();
    idle(FRAME_MS * 4);
    expect_at(track_at(PATH_MS), "where the path ended");
}

static void
test_a_drag_at_the_end_turns_the_camera_about_the_target(void) {
    fixture();
    play_to_the_end();
    drag_right();
    TEST_ASSERT_FALSE_MESSAGE(fabsf(eye_now().x - track_at(PATH_MS).x) < POSE_EPSILON, "the drag turned the camera");
    expect_orbiting(probe.orbit.target, vec3f_length(TRACK_OFFSET));
}

static void
test_a_released_drag_comes_to_rest(void) {
    fixture();
    swipe();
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
    swipe();
    double_tap();
    TEST_ASSERT_EQUAL_INT(1, probe.seeks);
    TEST_ASSERT_EQUAL_UINT32(0, probe.seek_ms);
    TEST_ASSERT_EQUAL_INT(1, probe.plays);
    TEST_ASSERT_FALSE(lab_path_ended(&probe_lab));
    idle(FRAME_MS);
    expect_at(track_at(probe.path_ms), "the path places its camera again");
}

static void
test_a_double_tap_at_the_end_replays_with_no_drag_before_it(void) {
    fixture();
    play_to_the_end();
    double_tap();
    TEST_ASSERT_EQUAL_INT(1, probe.plays);
    TEST_ASSERT_FALSE(lab_path_ended(&probe_lab));
}

/* Nothing moves from the frame the drag lands on until the double tap, and
 * further swipes keep turning the camera. */
static void
test_a_drag_mid_play_pauses_the_path_and_orbits_its_target(void) {
    fixture();
    idle(FLOWN_MS);
    const input_t down = finger(true, true, false, 0, 0);
    step(&down);
    const uint32_t shown_ms = probe.path_ms;
    const vec3f_t target = probe.orbit.target;
    for (int swipes = 0; swipes < 2; swipes++) {
        const vec3f_t before = eye_now();
        const int updates = probe.updates;
        const input_t moved = finger(false, true, false, DRAG_PX, 0);
        step(&moved);
        lift(DRAG_PX);
        idle(PATH_MS);
        TEST_ASSERT_EQUAL_INT_MESSAGE(updates, probe.updates, "the scene's update stands still");
        TEST_ASSERT_EQUAL_UINT32_MESSAGE(shown_ms, probe.path_ms, "on the frame the drag found");
        TEST_ASSERT_GREATER_THAN_FLOAT_MESSAGE(POSE_EPSILON, distance_to(before), "the swipe turned the camera");
        expect_orbiting(target, vec3f_length(TRACK_OFFSET));
        step(&down);
    }
}

static void
test_a_double_tap_mid_play_goes_on_from_the_paused_moment(void) {
    fixture();
    idle(FLOWN_MS);
    swipe();
    const uint32_t paused_ms = probe.path_ms;
    double_tap();
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, probe.seeks, "it plays on from where it was");
    TEST_ASSERT_EQUAL_UINT32(paused_ms + FRAME_MS, probe.path_ms);
    expect_at(track_at(probe.path_ms), "back on the track at the path's time");
    idle(FRAME_MS);
    expect_at(track_at(probe.path_ms), "the track keeps the camera");
}

static void
test_a_zoom_pauses_the_path(void) {
    fixture();
    idle(FLOWN_MS);
    zoom_out();
    const uint32_t paused_ms = probe.path_ms;
    idle(FRAME_MS);
    TEST_ASSERT_EQUAL_UINT32(paused_ms, probe.path_ms);
    TEST_ASSERT_GREATER_THAN_FLOAT(vec3f_length(TRACK_OFFSET), distance_to(probe.orbit.target));
}

/* A lone tap, wobbling as fingers do, pauses nothing and moves nothing. */
static void
test_a_single_tap_does_nothing(void) {
    fixture();
    idle(FLOWN_MS);
    const uint32_t tapped_ms = probe.path_ms;
    const input_t down = finger(true, true, false, 0, 0);
    const input_t wobble = finger(false, true, false, WOBBLE_PX, 0);
    step(&down);
    step(&wobble);
    lift(WOBBLE_PX);
    TEST_ASSERT_EQUAL_UINT32(tapped_ms + (3U * FRAME_MS), probe.path_ms);
    expect_at(track_at(probe.path_ms), "the camera stays on its track");
}

/* A swipe up from the home edge is the shell's: the scene plays on. */
static void
test_a_swipe_from_the_home_edge_is_not_the_labs(void) {
    fixture();
    idle(FLOWN_MS);
    const uint32_t swiped_ms = probe.path_ms;
    const int height = (display_quarter_now() & 1) != 0 ? GFX_WIDTH : GFX_HEIGHT;
    const int strip = (height - GESTURE_HOME_ZONE_DEPTH) / 2;
    input_t touch = finger(true, true, false, 0, strip);
    touch.press = touch.point;
    step(&touch);
    touch.pressed = false;
    touch.point = held_at(0, 0);
    step(&touch);
    TEST_ASSERT_EQUAL_UINT32(swiped_ms + (2U * FRAME_MS), probe.path_ms);
    expect_at(track_at(probe.path_ms), "the camera stays on its track");
}

/* However far the zoom reaches, the eye stops its near clearance inside the
 * wall behind it, still facing the target. */
static void
test_a_room_keeps_the_zoom_inside_its_walls(void) {
    fixture();
    probe.orbit.room = &ROOM;
    play_to_the_end();
    zoom_out();
    const float margin = REACH.near_clearance * camera_lens(probe.camera)->near_z;
    TEST_ASSERT_GREATER_THAN_FLOAT_MESSAGE(vec3f_length(TRACK_OFFSET), distance_to(probe.orbit.target),
                                           "the zoom went out");
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, ROOM.lo.z + margin, eye_now().z);
    TEST_ASSERT_FLOAT_WITHIN(FACING_EPSILON, 1.0F, facing(probe.orbit.target));
}

/* A pose a seek holds, as "pose <ms>" does, can be looked round, and the
 * double tap puts it back without letting it play. */
static void
test_the_finger_never_releases_a_held_pose(void) {
    fixture();
    TEST_ASSERT_TRUE(lab_seek_path(&probe_lab, PATH_MS - FRAME_MS));
    swipe();
    expect_orbiting(probe.orbit.target, vec3f_length(TRACK_OFFSET));
    double_tap();
    idle(2 * FRAME_MS);
    TEST_ASSERT_TRUE(probe.held);
    TEST_ASSERT_EQUAL_INT(0, probe.plays);
    TEST_ASSERT_EQUAL_INT(1, probe.seeks);
    TEST_ASSERT_EQUAL_UINT32(PATH_MS - FRAME_MS, probe.path_ms);
    expect_at(track_at(PATH_MS - FRAME_MS), "the held pose has its camera back");
}

/* "pose <ms>" takes a scene the finger paused, camera and all. */
static void
test_a_seek_takes_over_from_the_finger(void) {
    fixture();
    idle(FLOWN_MS);
    swipe();
    TEST_ASSERT_TRUE(lab_console(&probe_lab, "pose 1000"));
    idle(REST_MS);
    expect_at(track_at(1000), "the camera is the pose's");
    TEST_ASSERT_TRUE(lab_console(&probe_lab, "pose play"));
    idle(FRAME_MS);
    TEST_ASSERT_EQUAL_UINT32(1000 + FRAME_MS, probe.path_ms);
}

/* Where the camera was when the drag found it; static, off the stack under the skinning chain. */
static transformf_t found;

static __attribute__((noinline)) vec3f_t
point_ahead(void) {
    found = transform_local(probe.camera);
    return vec3f_add(found.position, vec3f_scale(quatf_rotate(found.rotation, vec3f_unit_z()), AHEAD));
}

static __attribute__((noinline)) void
expect_back(void) {
    const transformf_t back = transform_local(probe.camera);
    TEST_ASSERT_EQUAL_MEMORY_MESSAGE(&found, &back, sizeof found, "the camera is where the flight left it");
}

/* With no subject the camera turns about the point ahead of where the drag
 * found it, and the director's clock stands until the double tap. */
static void
test_a_directors_flight_pauses_about_the_point_ahead(void) {
    fixture_on(FLIGHT_KEY);
    idle(FLOWN_MS);
    land();
    const vec3f_t point = point_ahead();
    const uint32_t shown_ms = director_time_ms(probe.camera);
    TEST_ASSERT_GREATER_THAN_UINT32(0, shown_ms);
    slide(DRAG_PX);
    lift(DRAG_PX);
    idle(REST_MS);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(shown_ms, director_time_ms(probe.camera), "the flight stands still");
    TEST_ASSERT_GREATER_THAN_FLOAT(POSE_EPSILON, distance_to(found.position));
    expect_orbiting(point, AHEAD);

    tap();
    land();
    const input_t up = finger(false, false, true, 0, 0);
    probe_app.update(FRAME_MS, &up);
    expect_back();
    scene_render(FRAME_MS, 0, PICTURE_PX, PICTURE_PX);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(shown_ms + FRAME_MS, director_time_ms(probe.camera), "and it flies on");
}

static void
test_a_held_flight_stays_held(void) {
    fixture_on(FLIGHT_KEY);
    TEST_ASSERT_TRUE(lab_seek_path(&probe_lab, FLOWN_MS));
    const vec3f_t posed = eye_now();
    swipe();
    double_tap();
    idle(FLOWN_MS);
    TEST_ASSERT_FALSE(director_playing(probe.camera));
    TEST_ASSERT_EQUAL_UINT32(FLOWN_MS, director_time_ms(probe.camera));
    expect_at(posed, "the held pose has its camera back");
}

/* Leaving a paused scene lets time go on for the next one. */
static void
test_the_next_scene_is_not_paused(void) {
    fixture_on(FLIGHT_KEY);
    swipe();
    probe_app.exit();
    probe_app.enter();
    idle(FLOWN_MS);
    TEST_ASSERT_EQUAL_UINT32(FLOWN_MS, director_time_ms(probe.camera));
}

static void
test_a_fitted_orbit_pauses_its_subject_and_a_double_tap_brings_both_back(void) {
    fixture_on(FITTED_KEY);
    idle(FLOWN_MS);
    const vec3f_t home = eye_now();
    land();
    const uint32_t shown_ms = scene_suite_clip_ms(probe.subject);
    const int updates = probe.updates;
    TEST_ASSERT_GREATER_THAN_UINT32(0, shown_ms);
    slide(DRAG_PX);
    lift(DRAG_PX);
    idle(REST_MS);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(shown_ms, scene_suite_clip_ms(probe.subject), "the clip stands still");
    TEST_ASSERT_EQUAL_INT(updates, probe.updates);
    TEST_ASSERT_GREATER_THAN_FLOAT(POSE_EPSILON, distance_to(home));

    tap();
    tap();
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(shown_ms + FRAME_MS, scene_suite_clip_ms(probe.subject),
                                     "the clip goes on from there");
    idle(REST_MS);
    expect_at(home, "the camera springs home");
}

/* The app's own camera is the app's: a swipe neither pauses the scene under
 * it nor moves it, and one the finger had paused leaves it where the app puts it. */
static void
test_the_finger_leaves_a_camera_the_app_has_taken(void) {
    fixture();
    probe.camera_taken = true;
    swipe();
    const uint32_t played_ms = probe.path_ms;
    idle(FRAME_MS);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(played_ms + FRAME_MS, probe.path_ms, "the scene plays on");

    probe.camera_taken = false;
    swipe();
    probe.camera_taken = true;
    transformf_t flown = transform_local(probe.camera);
    flown.position = TARGET_FROM;
    transform_set_local(probe.camera, flown);
    swipe();
    expect_at(TARGET_FROM, "the app's camera stays put");
}

static void
test_pan_keeps_the_focus_under_the_finger_at_both_zooms(void) {
    fixture_on(FITTED_KEY);
    step(&(input_t){.power.pressed = true});
    orbit_motion_t* m = &probe.fitted.motion;
    const vec3f_t centre = m->target;
    const float zooms[] = {m->limits.log_dist_min, m->limits.log_dist_max};
    for (int i = 0; i < 2; i++) {
        m->at.log_dist = zooms[i];
        land();
        const orbit_motion_state_t before = m->at;
        const input_t moved = finger(false, true, false, DRAG_PX, -DRAG_PX);
        step(&moved);
        const transformf_t pose = transform_local(probe.camera);
        const vec3f_t point = vec3f_sub(centre, pose.position);
        const float depth = vec3f_dot(point, quatf_rotate(pose.rotation, vec3f_unit_z()));
        const float px = GFX_WIDTH / (2.0F * camera_lens(probe.camera)->half_fov_short_tan * depth);
        TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, DRAG_PX,
                                 px * vec3f_dot(point, quatf_rotate(pose.rotation, vec3f_unit_x())));
        TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, DRAG_PX,
                                 px * vec3f_dot(point, quatf_rotate(pose.rotation, vec3f_unit_y())));
        TEST_ASSERT_EQUAL_MEMORY(&before, &m->at, sizeof before);
        const vec3f_t held = m->target;
        lift(DRAG_PX);
        TEST_ASSERT_GREATER_THAN_FLOAT(vec3f_length(vec3f_sub(held, centre)),
                                       vec3f_length(vec3f_sub(m->target, centre)));
        double_tap();
        TEST_ASSERT_TRUE(m->resetting);
        idle(REST_MS);
        TEST_ASSERT_TRUE(vec3f_equal(centre, m->target));
    }
}

static void
test_pan_stays_inside_the_room_and_returns_to_the_track(void) {
    fixture();
    probe.orbit.room = &ROOM;
    play_to_the_end();
    step(&(input_t){.power.pressed = true});
    swipe();
    idle(REST_MS);
    const orbit_motion_t* m = &probe_lab.state.path_orbit.motion;
    const box3f_t inside = box3f_grow(ROOM, -REACH.near_clearance * camera_lens(probe.camera)->near_z);
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, inside.lo.x, m->target.x);
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, inside.lo.x, eye_now().x);
    double_tap();
    TEST_ASSERT_TRUE(m->resetting);
    idle(REST_MS);
    TEST_ASSERT_FALSE(probe_lab.state.finger_paused);
}

static void
test_turning_after_a_pan_keeps_the_subject_clear_of_the_near_plane(void) {
    fixture_on(FITTED_KEY);
    const spheref_t subject = r3d_lit_mesh_bounding_sphere(renderer_mesh(probe.subject));
    const float clearance = REACH.near_clearance * camera_lens(probe.camera)->near_z;
    orbit_motion_t* m = &probe.fitted.motion;
    m->at.log_dist = m->limits.log_dist_min;
    step(&(input_t){.power.pressed = true});
    swipe();
    idle(REST_MS);
    const vec3f_t pivot = m->target;
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, subject.radius, vec3f_length(vec3f_sub(pivot, subject.centre)));
    step(&(input_t){.power.pressed = true});
    land();
    slide(GFX_WIDTH / 2);
    TEST_ASSERT_TRUE(vec3f_equal(pivot, m->target));
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, subject.radius + clearance, distance_to(subject.centre));
}

static void
test_a_fitted_pan_box_reaches_beyond_the_subject_without_backing_away(void) {
    fixture_on(FITTED_KEY);
    const spheref_t subject = {.centre = vec3f_zero(), .radius = 1.0F};
    lab_orbit_frame_t frame = {.reach = REACH};
    frame.reach.pan_bounds = &ROOM;
    lab_orbit_t* orbit = &probe.fitted;
    TEST_ASSERT_TRUE(lab_orbit_fit(orbit, probe.camera, subject, &frame, 1.0F));
    lab_orbit_hold(orbit, 0.0F, true);
    const float closest = orbit->motion.at.log_dist;
    const orbit_motion_input_t pan = {.held = true, .pan = {-AHEAD, 0.0F}};
    lab_orbit_steer(orbit, FRAME_MS, &pan, 0);
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, ROOM.hi.x, orbit->motion.target.x);
    const orbit_motion_input_t turn = {.held = true, .yaw_turn = -MATH_PI / 4.0F};
    lab_orbit_steer(orbit, FRAME_MS, &turn, 0);
    TEST_ASSERT_EQUAL_FLOAT(closest, orbit->motion.at.log_dist);
}

static void
test_a_roomless_path_can_supply_a_separate_pan_box(void) {
    fixture();
    probe.orbit.reach.pan_bounds = &ROOM;
    play_to_the_end();
    step(&(input_t){.power.pressed = true});
    swipe();
    idle(REST_MS);
    TEST_ASSERT_FLOAT_WITHIN(POSE_EPSILON, ROOM.lo.x, probe_lab.state.path_orbit.motion.target.x);
}

static void
test_zoom_keeps_a_panned_focus_when_the_eye_reaches_a_wall(void) {
    fixture();
    probe.orbit.room = &ROOM;
    play_to_the_end();
    step(&(input_t){.power.pressed = true});
    land();
    for (uint32_t t = 0; t < REST_MS; t += FRAME_MS) {
        slide(DRAG_PX);
    }
    lift(DRAG_PX);
    const vec3f_t focus = probe_lab.state.path_orbit.motion.target;
    zoom_out();
    TEST_ASSERT_TRUE(vec3f_equal(focus, probe_lab.state.path_orbit.motion.target));
    TEST_ASSERT_FLOAT_WITHIN(FACING_EPSILON, 1.0F, facing(focus));
}

static void
test_pan_toggle_ignores_the_menu_and_clears_on_scene_change(void) {
    fixture();
    const input_t power = {.power.pressed = true};
    step(&power);
    probe_lab.state.menu_open = true;
    step(&power);
    probe_lab.state.menu_open = false;
    land();
    slide(DRAG_PX);
    TEST_ASSERT_FALSE(vec3f_equal(probe.orbit.target, probe_lab.state.path_orbit.motion.target));
    TEST_ASSERT_TRUE(lab_console(&probe_lab, "drag toggle"));
    TEST_ASSERT_TRUE(lab_console(&probe_lab, "drag"));
    step(&power);
    TEST_ASSERT_TRUE(lab_console(&probe_lab, "scene " FITTED_KEY));
    probe_app.frame(FRAME_MS, &(input_t){0});
    const orbit_motion_state_t before = probe.fitted.motion.at;
    land();
    slide(DRAG_PX);
    TEST_ASSERT_LESS_THAN_FLOAT(before.yaw, probe.fitted.motion.at.yaw);
}

void
run_demo_end_suite(void) {
    RUN_TEST(test_pan_keeps_the_focus_under_the_finger_at_both_zooms);
    RUN_TEST(test_pan_stays_inside_the_room_and_returns_to_the_track);
    RUN_TEST(test_zoom_keeps_a_panned_focus_when_the_eye_reaches_a_wall);
    RUN_TEST(test_turning_after_a_pan_keeps_the_subject_clear_of_the_near_plane);
    RUN_TEST(test_a_fitted_pan_box_reaches_beyond_the_subject_without_backing_away);
    RUN_TEST(test_a_roomless_path_can_supply_a_separate_pan_box);
    RUN_TEST(test_pan_toggle_ignores_the_menu_and_clears_on_scene_change);
    RUN_TEST(test_the_ended_path_keeps_the_camera_where_it_left_it);
    RUN_TEST(test_a_drag_at_the_end_turns_the_camera_about_the_target);
    RUN_TEST(test_a_released_drag_comes_to_rest);
    RUN_TEST(test_a_double_tap_at_the_end_plays_the_path_again);
    RUN_TEST(test_a_double_tap_at_the_end_replays_with_no_drag_before_it);
    RUN_TEST(test_a_drag_mid_play_pauses_the_path_and_orbits_its_target);
    RUN_TEST(test_a_double_tap_mid_play_goes_on_from_the_paused_moment);
    RUN_TEST(test_a_zoom_pauses_the_path);
    RUN_TEST(test_a_single_tap_does_nothing);
    RUN_TEST(test_a_swipe_from_the_home_edge_is_not_the_labs);
    RUN_TEST(test_a_room_keeps_the_zoom_inside_its_walls);
    RUN_TEST(test_the_finger_never_releases_a_held_pose);
    RUN_TEST(test_a_seek_takes_over_from_the_finger);
    RUN_TEST(test_a_directors_flight_pauses_about_the_point_ahead);
    RUN_TEST(test_a_held_flight_stays_held);
    RUN_TEST(test_the_next_scene_is_not_paused);
    RUN_TEST(test_a_fitted_orbit_pauses_its_subject_and_a_double_tap_brings_both_back);
    RUN_TEST(test_the_finger_leaves_a_camera_the_app_has_taken);
}

SUITE_REGISTER(run_demo_end_suite);
SUITE_READS(run_demo_end_suite, CAPYBARA_SCENE, STRESS_SCENE);
