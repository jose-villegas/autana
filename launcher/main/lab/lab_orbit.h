/*
 * lab_orbit: a lab scene's camera circling one point, turned by the lab's finger.
 *
 * It circles a subject's bounding sphere at the distance that fits it from
 * every angle (orbit_motion.h), or takes a camera over where it stands, and
 * then may keep within a room's walls. The steering comes in
 * (orbit_motion_touch.h); it may also turn on its own at a set pace.
 *
 * Panning reaches as far as the scene's box, grown a little to look at it from
 * outside. A zoom changes the distance to a circled subject; in a scene the
 * camera walks through it carries eye and focus along the view instead, so a
 * later turn still looks round from where one stands.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "kinematics/orbit/orbit_motion.h"
#include "math/geometry/box3f.h"
#include "math/geometry/spheref.h"
#include "scene/entity/entity.h"

/* How far the orbit may go from where it starts. */
typedef struct {
    float pitch_min; /* the lowest the eye goes, radians; a taken orbit also reaches where it stood */
    /* How far a zoom reaches, as multiples of the starting distance: zoom_in
     * below 1 brings it closer, zoom_out above 1 farther. Leave both 0 where
     * a zoom walks. */
    float zoom_in, zoom_out;
    bool walks; /* a scene to walk through: a taken orbit's zoom moves along the view */
    /* Eye clearance in near-plane distances. Cover the farthest near-plane
     * corner. A fitted orbit protects only the subject, even when the pan
     * box extends to other walls. */
    float near_clearance;
    /* Borrowed while steering. Contains the home target. A room takes
     * precedence. NULL uses the scene's box (lab_orbit_set_scene()). */
    const box3f_t* pan_bounds;
} lab_orbit_reach_t;

/* Where a fitted orbit starts, relative to the subject, and how far it may go
 * from the distance that fits the sphere. */
typedef struct {
    float home_yaw, home_pitch; /* radians */
    lab_orbit_reach_t reach;
} lab_orbit_frame_t;

/* How far a drag across the picture's shorter side moves a camera that walks,
 * as shares of the longest side of the scene's box. A circled subject follows
 * the finger instead, at its own depth. */
typedef struct {
    float pan, walk;
} lab_orbit_pace_t;

/* The scene's box is grown by this share of its longest side for the focus to
 * reach outside and above it. */
#define LAB_ORBIT_OUTSIDE 0.25F

typedef struct {
    orbit_motion_t motion;
    entity_t camera;
    /* NULL for none: the box the eye keeps within, `room_margin` inside its
     * walls; borrowed from the caller of lab_orbit_take(), which keeps it
     * while it steers. */
    const box3f_t* room;
    float room_margin;
    const box3f_t* pan_bounds;
    box3f_t start; /* always in a pan's reach: the subject's own box, or a taken orbit's distance each way */
    box3f_t scene; /* `start` until set */
    bool walks;
    lab_orbit_pace_t pace; /* the caller's to set, any frame; read where it walks */
    float eye_radius;      /* fitted subject plus near clearance */
} lab_orbit_t;

/* Fits the orbit to `subject` as `camera`'s lens sees it and places the
 * camera at home: `home_zoom` times the distance that fits the subject from
 * every angle (1 fits it), kept within the frame's zoom. False when the
 * camera has no lens. */
bool lab_orbit_fit(lab_orbit_t* orbit, entity_t camera, spheref_t subject, const lab_orbit_frame_t* frame,
                   float home_zoom);

/* Takes `camera` over where it stands, circling `focus` (in the camera's
 * parent's space) at its distance, zoom in multiples of that; it keeps its
 * pose until steered. With a `room` (borrowed, same space; NULL for none) the
 * eye keeps the near clearance inside its walls, which bound it in place of
 * zoom_out. False when the camera has no lens or stands on the focus. */
bool lab_orbit_take(lab_orbit_t* orbit, entity_t camera, vec3f_t focus, const lab_orbit_reach_t* reach,
                    const box3f_t* room);

/* The box the scene fills, in the camera's parent's space: how far a pan
 * reaches, and what `pace` is a share of. An empty one changes nothing. */
void lab_orbit_set_scene(lab_orbit_t* orbit, box3f_t scene);

/* This frame's steering, as orbit_motion_touch_step() gives it, a pan in the
 * picture's shorter sides; a reset springs it to where it started; otherwise,
 * when `turn_ms` is above 0, a full turn about the subject every `turn_ms`.
 * Places the camera. */
void lab_orbit_steer(lab_orbit_t* orbit, uint32_t dt_ms, const orbit_motion_input_t* steering, int turn_ms);

/* Holds the orbit still at `yaw` and the home pitch, at the zoom-in limit when
 * `closest`, else at the home distance; places the camera. */
void lab_orbit_hold(lab_orbit_t* orbit, float yaw, bool closest);
