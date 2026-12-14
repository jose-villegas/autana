/*
 * lab_orbit: a lab scene's camera circling one subject, turned by one finger.
 *
 * It circles the subject's bounding sphere at the distance that fits it from
 * every angle (orbit_motion.h), or takes a camera over where it stands; a
 * drag turns it (orbit_motion_touch.h), and it may also turn on its own at a
 * set pace. A double tap brings a fitted orbit home; a taken one has no home
 * of its own and leaves the double tap to its caller. A taken orbit may
 * follow a moving focus, and may keep within a room's walls.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "input/input.h"
#include "input/mapping/orbit_motion_touch.h"
#include "input/touch/gesture.h"
#include "kinematics/orbit/orbit_motion.h"
#include "math/geometry/box3f.h"
#include "math/geometry/spheref.h"
#include "scene/entity/entity.h"

/* How far the orbit may go from where it starts. */
typedef struct {
    float pitch_min; /* the lowest the eye goes, radians; a taken orbit also reaches where it stood */
    /* How far a zoom reaches, as multiples of the starting distance: zoom_in
     * below 1 brings it closer, zoom_out above 1 farther. */
    float zoom_in, zoom_out;
    /* Never closer than this many near planes outside the subject, so the
     * near plane cannot cut into it. */
    float near_clearance;
} lab_orbit_reach_t;

/* Where a fitted orbit starts, relative to the subject, and how far it may go
 * from the distance that fits the sphere. */
typedef struct {
    float home_yaw, home_pitch; /* radians */
    lab_orbit_reach_t reach;
} lab_orbit_frame_t;

typedef struct {
    orbit_motion_t motion;
    orbit_motion_touch_t touch;
    entity_t camera;
    bool tap_home; /* a double tap springs it home: fitted, not taken */
    /* NULL for none: the box the eye keeps within, `room_margin` inside its
     * walls; borrowed from the caller of lab_orbit_take(), which keeps it
     * while it steers. */
    const box3f_t* room;
    float room_margin;
} lab_orbit_t;

/* Fits the orbit to `subject` as `camera`'s lens sees it and places the
 * camera at home: `home_zoom` times the distance that fits the subject from
 * every angle (1 fits it), kept within the frame's zoom. False when the
 * camera has no lens. */
bool lab_orbit_fit(lab_orbit_t* orbit, entity_t camera, spheref_t subject, const lab_orbit_frame_t* frame,
                   float home_zoom);

/* Takes `camera` over where it stands, circling `focus` (in the camera's
 * parent's space) at its distance, zoom in multiples of that; it keeps its
 * pose until steered. The finger's gesture goes on through it: the caller
 * owns the touch, at rest when the orbit is zeroed. With a `room` (borrowed,
 * same space; NULL for none) the eye keeps the near clearance inside its
 * walls, which bound it in place of zoom_out. False when the camera has no
 * lens or stands on the focus. */
bool lab_orbit_take(lab_orbit_t* orbit, entity_t camera, vec3f_t focus, const lab_orbit_reach_t* reach,
                    const box3f_t* room);

/* Moves a taken orbit's focus to `focus`: the camera keeps its angle and
 * distance about it from the next steer on. */
void lab_orbit_follow(lab_orbit_t* orbit, vec3f_t focus);

/* What a steer saw of the finger: a double tap, which springs a fitted
 * orbit home and leaves a taken one be, or a drag or zoom that moved it. */
typedef struct {
    bool double_tap;
    bool steered;
} lab_orbit_step_t;

/* The finger's turn this frame, with `home_edge` (shell_home_edge()) left to
 * the home swipe; then, when `turn_ms` is above 0, a full turn about the
 * subject every `turn_ms`. Places the camera. */
lab_orbit_step_t lab_orbit_steer(lab_orbit_t* orbit, uint32_t dt_ms, const input_t* input, gesture_edge_t home_edge,
                                 int turn_ms);

/* Holds the orbit still at `yaw` and the home pitch, at the zoom-in limit when
 * `closest`, else at the home distance; places the camera. */
void lab_orbit_hold(lab_orbit_t* orbit, float yaw, bool closest);
