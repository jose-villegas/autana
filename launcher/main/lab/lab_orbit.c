#include "lab/lab_orbit.h"

#include <math.h>

#include "math/scalar/math_const.h"
#include "math/scalar/units.h"
#include "scene/camera/camera.h"
#include "scene/transform/transform.h"

static void
limit_target(orbit_motion_t* m, vec3f_t target) {
    if (!vec3f_equal(m->target, target)) {
        m->target = target;
        m->pan_velocity = vec3f_zero();
    }
}

static void
bound_pan(lab_orbit_t* orbit) {
    orbit_motion_t* m = &orbit->motion;
    if (orbit->pan_bounds != NULL) {
        limit_target(m, box3f_closest_point(*orbit->pan_bounds, m->target));
        return;
    }
    const vec3f_t offset = vec3f_sub(m->target, m->home_target);
    const float radius = vec3f_length(offset);
    if (radius > orbit->pan_radius) {
        limit_target(m, vec3f_add(m->home_target, vec3f_scale(offset, orbit->pan_radius / radius)));
    }
}

static void
clear_subject(orbit_motion_t* m, float radius) {
    const transformf_t pose = orbit_motion_pose(m);
    const vec3f_t eye = vec3f_sub(pose.position, m->home_target);
    const float inside = (radius * radius) - vec3f_dot(eye, eye);
    if (inside > 0.0F) {
        const vec3f_t forward = quatf_rotate(pose.rotation, vec3f_unit_z());
        const float along = vec3f_dot(eye, forward);
        const float retreat = along + sqrtf((along * along) + inside);
        m->at.log_dist = logf(expf(m->at.log_dist) + retreat);
        m->velocity.log_dist = fmaxf(m->velocity.log_dist, 0.0F);
    }
}

static void
keep_in_room(lab_orbit_t* orbit, bool panning) {
    orbit_motion_t* m = &orbit->motion;
    const float distance = expf(m->at.log_dist);
    const vec3f_t offset = vec3f_sub(orbit_motion_pose(m).position, m->target);
    const box3f_t inside = box3f_grow(*orbit->room, -orbit->room_margin);
    if (panning) {
        const box3f_t eye = {vec3f_sub(inside.lo, offset), vec3f_sub(inside.hi, offset)};
        const box3f_t allowed = box3f_intersect(inside, eye);
        limit_target(m, box3f_closest_point(box3f_is_empty(allowed) ? inside : allowed, m->target));
    }
    const vec3f_t toward = vec3f_scale(offset, 1.0F / distance);
    float reach = box3f_ray_exit(inside, m->target, toward);
    if (reach <= 0.0F && !vec3f_equal(m->target, m->home_target)) {
        /* A turn out of a wall needs space between the eye and the pivot. */
        limit_target(m, box3f_closest_point(box3f_grow(inside, -orbit->room_margin), m->target));
        reach = box3f_ray_exit(inside, m->target, toward);
    }
    if (reach > 0.0F && distance > reach) {
        m->at.log_dist = logf(reach);
        m->velocity.log_dist = fminf(m->velocity.log_dist, 0.0F);
    }
}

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
    orbit->camera = camera;
    orbit->room = NULL;
    orbit->eye_radius = subject.radius + (frame->reach.near_clearance * lens->near_z);
    orbit->pan_bounds = frame->reach.pan_bounds;
    orbit->pan_radius = subject.radius;
    place_camera(orbit);
    return true;
}

bool
lab_orbit_take(lab_orbit_t* orbit, entity_t camera, vec3f_t focus, const lab_orbit_reach_t* reach,
               const box3f_t* room) {
    const lens_t* lens = camera_lens(camera);
    if (lens == NULL) {
        return false;
    }
    const orbit_motion_state_t at = orbit_motion_state_from(focus, transform_local(camera).position);
    if (!isfinite(at.log_dist)) {
        return false;
    }
    orbit_motion_limits_t reaches = limits(reach, lens, 0.0F, expf(at.log_dist));
    if (room != NULL) {
        /* no eye in the room stands farther from a focus in it than its diagonal */
        reaches.log_dist_max = logf(vec3f_length(vec3f_sub(room->hi, room->lo)));
    }
    /* where it stands is always in reach */
    reaches.pitch_min = fminf(reaches.pitch_min, at.pitch);
    reaches.pitch_max = fmaxf(reaches.pitch_max, at.pitch);
    reaches.log_dist_max = fmaxf(reaches.log_dist_max, at.log_dist);
    orbit_motion_init(&orbit->motion, focus, at, reaches);
    orbit->camera = camera;
    orbit->room = room;
    orbit->eye_radius = 0.0F;
    orbit->pan_bounds = reach->pan_bounds;
    orbit->pan_radius = expf(at.log_dist);
    orbit->room_margin = reach->near_clearance * lens->near_z;
    return true;
}

void
lab_orbit_steer(lab_orbit_t* orbit, uint32_t dt_ms, const orbit_motion_input_t* steering, int turn_ms) {
    const vec3f_t before = orbit->motion.target;
    orbit_motion_update(&orbit->motion, steering, (float)dt_ms / (float)MATH_MS_PER_S);
    if (turn_ms > 0) {
        orbit->motion.at.yaw = fmodf(orbit->motion.at.yaw + (MATH_TAU * (float)dt_ms / (float)turn_ms), MATH_TAU);
    }
    if (orbit->room != NULL) {
        keep_in_room(orbit, !orbit->motion.resetting && !vec3f_equal(before, orbit->motion.target));
    } else if (!vec3f_equal(orbit->motion.target, orbit->motion.home_target)) {
        bound_pan(orbit);
        if (orbit->eye_radius > 0.0F) {
            clear_subject(&orbit->motion, orbit->eye_radius);
        }
    }
    place_camera(orbit);
}

void
lab_orbit_hold(lab_orbit_t* orbit, float yaw, bool closest) {
    orbit_motion_t* m = &orbit->motion;
    m->at = (orbit_motion_state_t){yaw, m->home.pitch, closest ? m->limits.log_dist_min : m->home.log_dist};
    m->velocity = (orbit_motion_state_t){0};
    m->target = m->home_target;
    m->pan_velocity = vec3f_zero();
    m->resetting = false;
    place_camera(orbit);
}
