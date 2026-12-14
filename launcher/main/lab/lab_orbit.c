#include "lab/lab_orbit.h"

#include <math.h>

#include "display/display.h"
#include "gfx/gfx.h"
#include "math/scalar/math_const.h"
#include "math/scalar/units.h"
#include "scene/camera/camera.h"
#include "scene/transform/transform.h"

static void
place_camera(const lab_orbit_t* orbit) {
    transform_set_local(orbit->camera, orbit_motion_pose(&orbit->motion));
}

/* The reach from `distance`, never nearer than its clearance outside a
 * subject of `radius`. */
static orbit_motion_limits_t
limits(const lab_orbit_reach_t* reach, const lens_t* lens, float radius, float distance) {
    const float closest = fmaxf(distance * reach->zoom_in, radius + (reach->near_clearance * lens->near_z));
    return (orbit_motion_limits_t){reach->pitch_min, ORBIT_MOTION_PITCH_LIMIT, logf(closest),
                                   logf(distance * reach->zoom_out)};
}

bool
lab_orbit_fit(lab_orbit_t* orbit, entity_t camera, spheref_t subject, const lab_orbit_frame_t* frame, float home_zoom) {
    const lens_t* lens = camera_lens(camera);
    if (lens == NULL) {
        return false;
    }
    const float fit = orbit_motion_fit_distance(subject.radius, lens->half_fov_short_tan, ORBIT_MOTION_FRAME_PADDING);
    orbit_motion_init(&orbit->motion, subject.centre,
                      (orbit_motion_state_t){frame->home_yaw, frame->home_pitch, logf(fit * home_zoom)},
                      limits(&frame->reach, lens, subject.radius, fit));
    orbit_motion_touch_init(&orbit->touch);
    orbit->camera = camera;
    orbit->tap_home = true;
    place_camera(orbit);
    return true;
}

bool
lab_orbit_take(lab_orbit_t* orbit, entity_t camera, vec3f_t focus, const lab_orbit_reach_t* reach) {
    const lens_t* lens = camera_lens(camera);
    if (lens == NULL) {
        return false;
    }
    const orbit_motion_state_t at = orbit_motion_state_from(focus, transform_local(camera).position);
    if (!isfinite(at.log_dist)) {
        return false;
    }
    orbit_motion_limits_t reaches = limits(reach, lens, 0.0F, expf(at.log_dist));
    /* where it stands is always in reach */
    reaches.pitch_min = fminf(reaches.pitch_min, at.pitch);
    reaches.pitch_max = fmaxf(reaches.pitch_max, at.pitch);
    orbit_motion_init(&orbit->motion, focus, at, reaches);
    orbit_motion_touch_init(&orbit->touch);
    orbit->camera = camera;
    orbit->tap_home = false;
    return true;
}

bool
lab_orbit_steer(lab_orbit_t* orbit, uint32_t dt_ms, const input_t* input, gesture_edge_t home_edge, int turn_ms) {
    const viewport_t panel = {GFX_WIDTH, GFX_HEIGHT, display_quarter_now()};
    orbit_motion_input_t steering = orbit_motion_touch_step(&orbit->touch, input, dt_ms, panel, home_edge);
    const bool double_tap = steering.reset;
    steering.reset = steering.reset && orbit->tap_home;
    orbit_motion_update(&orbit->motion, &steering, (float)dt_ms / (float)MATH_MS_PER_S);
    if (turn_ms > 0) {
        orbit->motion.at.yaw = fmodf(orbit->motion.at.yaw + (MATH_TAU * (float)dt_ms / (float)turn_ms), MATH_TAU);
    }
    place_camera(orbit);
    return double_tap;
}

void
lab_orbit_hold(lab_orbit_t* orbit, float yaw, bool closest) {
    orbit_motion_t* m = &orbit->motion;
    m->at = (orbit_motion_state_t){yaw, m->home.pitch, closest ? m->limits.log_dist_min : m->home.log_dist};
    m->velocity = (orbit_motion_state_t){0};
    m->resetting = false;
    place_camera(orbit);
}
