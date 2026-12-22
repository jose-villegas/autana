#include "kinematics/orbit/orbit_motion.h"
#include "kinematics/follow/follow.h"
#include "math/scalar/math_const.h"

#include "math/scalar/mathf.h"

#include <math.h>

#pragma GCC diagnostic error "-Wdouble-promotion"

/* The angle from b to a, the short way round. */
static float
turn_between(float a, float b) {
    return remainderf(a - b, MATH_TAU);
}

static orbit_motion_state_t
clamp_state(orbit_motion_state_t s, const orbit_motion_limits_t* limits) {
    s.pitch = mathf_clamp(s.pitch, limits->pitch_min, limits->pitch_max);
    s.log_dist = mathf_clamp(s.log_dist, limits->log_dist_min, limits->log_dist_max);
    return s;
}

void
orbit_motion_init(orbit_motion_t* orbit, vec3f_t target, orbit_motion_state_t home, orbit_motion_limits_t limits) {
    *orbit = (orbit_motion_t){
        .target = target,
        .home_target = target,
        .home = clamp_state(home, &limits),
        .limits = limits,
        .fling_half_life_s = ORBIT_MOTION_FLING_HALF_LIFE_S,
        .drag_velocity_half_life_s = ORBIT_MOTION_DRAG_VELOCITY_HALF_LIFE_S,
        .reset_time_s = ORBIT_MOTION_RESET_TIME_S,
    };
    orbit->at = orbit->home;
}

/* Held steering moves the angles itself; their velocity follows its speed,
 * for the fling when it lets go. */
static void
steer(orbit_motion_t* orbit, const orbit_motion_input_t* input, float dt) {
    vec3f_t travel = vec3f_zero();
    if (!vec2f_equal(input->pan, vec2f_zero())) {
        travel = quatf_rotate(orbit_motion_pose(orbit).rotation, (vec3f_t){input->pan.x, input->pan.y, 0.0F});
        orbit->target = vec3f_add(orbit->target, vec3f_scale(travel, expf(orbit->at.log_dist)));
    }
    orbit->at.yaw += input->yaw_turn;
    orbit->at.pitch += input->pitch_turn;
    orbit->at.log_dist += input->zoom_turn;
    if (dt > 0.0F) {
        const float k = 1.0F - smooth_decay(dt, orbit->drag_velocity_half_life_s);
        orbit->pan_velocity = vec3f_lerp(orbit->pan_velocity, vec3f_scale(travel, 1.0F / dt), k);
        orbit->velocity.yaw += (input->yaw_turn / dt - orbit->velocity.yaw) * k;
        orbit->velocity.pitch += (input->pitch_turn / dt - orbit->velocity.pitch) * k;
        orbit->velocity.log_dist += (input->zoom_turn / dt - orbit->velocity.log_dist) * k;
    }
}

static bool
settled(float e, float v) {
    return fabsf(e) < ORBIT_MOTION_RESET_SETTLED && fabsf(v) < ORBIT_MOTION_RESET_SETTLED;
}

static bool
spring_target(orbit_motion_t* orbit, float dt) {
    const float distance = expf(orbit->home.log_dist);
    vec3f_t e = vec3f_scale(vec3f_sub(orbit->target, orbit->home_target), 1.0F / distance);
    vec3f_t* v = &orbit->pan_velocity;
    follow_spring(&e.x, &v->x, dt, orbit->reset_time_s);
    follow_spring(&e.y, &v->y, dt, orbit->reset_time_s);
    follow_spring(&e.z, &v->z, dt, orbit->reset_time_s);
    if (settled(e.x, v->x) && settled(e.y, v->y) && settled(e.z, v->z)) {
        orbit->target = orbit->home_target;
        *v = vec3f_zero();
        return true;
    }
    orbit->target = vec3f_add(orbit->home_target, vec3f_scale(e, distance));
    return false;
}

static void
spring_home(orbit_motion_t* orbit, float dt) {
    float yaw = turn_between(orbit->at.yaw, orbit->home.yaw);
    float pitch = orbit->at.pitch - orbit->home.pitch;
    float log_dist = orbit->at.log_dist - orbit->home.log_dist;
    follow_spring(&yaw, &orbit->velocity.yaw, dt, orbit->reset_time_s);
    follow_spring(&pitch, &orbit->velocity.pitch, dt, orbit->reset_time_s);
    follow_spring(&log_dist, &orbit->velocity.log_dist, dt, orbit->reset_time_s);
    orbit->at =
        (orbit_motion_state_t){orbit->home.yaw + yaw, orbit->home.pitch + pitch, orbit->home.log_dist + log_dist};
    if (spring_target(orbit, dt) && settled(yaw, orbit->velocity.yaw) && settled(pitch, orbit->velocity.pitch)
        && settled(log_dist, orbit->velocity.log_dist)) {
        orbit->at = orbit->home;
        orbit->velocity = (orbit_motion_state_t){0};
        orbit->resetting = false;
    }
}

/* follow_coast(), stopped dead below ORBIT_MOTION_COAST_REST. */
static void
coast(float* x, float* v, float dt, float half_life) {
    follow_coast(x, v, dt, half_life);
    if (fabsf(*v) < ORBIT_MOTION_COAST_REST) {
        *v = 0.0F;
    }
}

static void
coast_target(orbit_motion_t* orbit, float dt) {
    vec3f_t* v = &orbit->pan_velocity;
    if (vec3f_equal(*v, vec3f_zero())) {
        return;
    }
    vec3f_t travel = vec3f_zero();
    coast(&travel.x, &v->x, dt, orbit->fling_half_life_s);
    coast(&travel.y, &v->y, dt, orbit->fling_half_life_s);
    coast(&travel.z, &v->z, dt, orbit->fling_half_life_s);
    orbit->target = vec3f_add(orbit->target, vec3f_scale(travel, expf(orbit->at.log_dist)));
}

/* Keeps yaw in one turn and stops whatever runs into a limit. */
static void
hold_to_limits(orbit_motion_t* orbit) {
    orbit->at.yaw = remainderf(orbit->at.yaw, MATH_TAU);
    const orbit_motion_state_t held = clamp_state(orbit->at, &orbit->limits);
    if (held.pitch != orbit->at.pitch) {
        orbit->velocity.pitch = 0.0F;
    }
    if (held.log_dist != orbit->at.log_dist) {
        orbit->velocity.log_dist = 0.0F;
    }
    orbit->at = held;
}

void
orbit_motion_update(orbit_motion_t* orbit, const orbit_motion_input_t* input, float dt_s) {
    if (input->held) {
        orbit->resetting = false;
        steer(orbit, input, dt_s);
    } else {
        orbit->resetting = orbit->resetting || input->reset;
        if (orbit->resetting) {
            spring_home(orbit, dt_s);
        } else {
            coast_target(orbit, dt_s);
            coast(&orbit->at.yaw, &orbit->velocity.yaw, dt_s, orbit->fling_half_life_s);
            coast(&orbit->at.pitch, &orbit->velocity.pitch, dt_s, orbit->fling_half_life_s);
            coast(&orbit->at.log_dist, &orbit->velocity.log_dist, dt_s, orbit->fling_half_life_s);
        }
    }
    hold_to_limits(orbit);
}

/* Stands at the target's +z side facing it, tilts by pitch about its own
 * right, then turns by yaw about the world's up: rigid turns about the
 * target, so it faces the target all the way and its right stays level. */
transformf_t
orbit_motion_pose(const orbit_motion_t* orbit) {
    const vec3f_t up = vec3f_unit_y();
    transformf_t pose = transformf_identity();
    transformf_set_position(&pose, vec3f_add(orbit->target, (vec3f_t){0.0F, 0.0F, expf(orbit->at.log_dist)}));
    transformf_look_at(&pose, orbit->target, up);
    transformf_rotate_around(&pose, orbit->target, quatf_rotate(pose.rotation, vec3f_unit_x()), orbit->at.pitch);
    transformf_rotate_around(&pose, orbit->target, up, orbit->at.yaw);
    return pose;
}

/* The pose stands at target + d (sin yaw cos pitch, sin pitch, cos yaw cos pitch). */
orbit_motion_state_t
orbit_motion_state_from(vec3f_t target, vec3f_t eye) {
    const vec3f_t offset = vec3f_sub(eye, target);
    const float distance = vec3f_length(offset);
    return (orbit_motion_state_t){atan2f(offset.x, offset.z), asinf(mathf_clamp(offset.y / distance, -1.0F, 1.0F)),
                                  logf(distance)};
}

/* A sphere of radius r at distance d spans the cone of half-angle asin(r/d),
 * which meets the unit-depth image plane in a circle of radius tan of that.
 * Setting it to the padded half-width t: d = r / sin(atan t) = r sqrt(1 + t^2) / t. */
float
orbit_motion_fit_distance(float radius, float half_fov_short_tan, float padding) {
    const float t = half_fov_short_tan * (1.0F - padding);
    return radius * sqrtf(1.0F + (t * t)) / t;
}
