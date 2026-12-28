/*
 * orbit_motion_touch: one finger's gestures for an orbit. A drag turns, pans
 * or zooms, as the caller has it; a tap whose second press drags zooms
 * whatever a drag does (down brings the eye closer); two taps are the
 * caller's to use; a finger held still asks for home. The home strip belongs
 * to the shell.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "display/viewport.h"
#include "input/input.h"
#include "input/touch/gesture.h"
#include "kinematics/orbit/orbit_motion.h"
#include "math/scalar/math_const.h"

/* A drag across the picture's shorter side turns the orbit this far. */
#define ORBIT_MOTION_TOUCH_TURN_PER_SHORT_SIDE MATH_PI

/* A zoom drag across the picture's shorter side changes the distance 4
 * times over: its log changes by ln 4. */
#define ORBIT_MOTION_TOUCH_ZOOM_PER_SHORT_SIDE (2.0F * MATH_LN2)

/* A touch that strays no further than this from where it landed, and lifts
 * within ORBIT_MOTION_TOUCH_TAP_MAX_MS, is a tap rather than a drag. */
#define ORBIT_MOTION_TOUCH_TAP_SLOP_PX         12
#define ORBIT_MOTION_TOUCH_TAP_MAX_MS          250

/* A press landing at most this long after a tap's lift is its second press.
 * Measured lift to press, so a slow frame that stretches the second tap does
 * not break the pair. */
#define ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS       350

/* A finger that has not strayed past the slop since it landed asks for home
 * after its press's home_ms, and from this long on says so (home_coming). */
#define ORBIT_MOTION_TOUCH_HOME_HINT_MS        500

typedef enum { ORBIT_MOTION_TOUCH_TURN, ORBIT_MOTION_TOUCH_PAN, ORBIT_MOTION_TOUCH_ZOOM } orbit_motion_touch_action_t;

/* What a drag does, and how many times over each action moves: 1 is a
 * short side's turn or zoom as named above, and for a pan the drag itself. */
typedef struct {
    orbit_motion_touch_action_t action;
    float turn, pan, zoom;
    uint32_t home_ms; /* how long a still finger is held for home, 0 for never; read as it lands */
} orbit_motion_touch_drag_t;

typedef struct {
    bool steering;         /* the finger down now landed outside the shell's home-edge strip */
    bool second;           /* and it is a tap's second press: a drag zooms, a tap completes the pair */
    bool double_tapped;    /* the last step's lift completed a double tap */
    vec2i_t last;          /* where it was last frame, panel pixels */
    uint32_t down_ms;      /* the least time it has been down: from the frame that first showed it */
    bool strayed;          /* it has moved past ORBIT_MOTION_TOUCH_TAP_SLOP_PX */
    uint32_t home_ms;      /* its orbit_motion_touch_drag_t.home_ms */
    bool home_coming;      /* held on, it asks for home soon */
    bool tapped;           /* a tap ended ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS or less ago */
    uint32_t since_tap_ms; /* how long ago, while `tapped` */
} orbit_motion_touch_t;

/* A finger-free start. */
void orbit_motion_touch_init(orbit_motion_touch_t* touch);

/* This frame's steering, dt_ms after the last call; a long press asks for the
 * reset. A pan's travel is in the picture's shorter sides, for the caller to
 * scale to its scene. `viewport` is the panel and its quarter, so a drag turns
 * the picture the way it is held; the strips are measured on the panel, as
 * gesture.h measures them. */
orbit_motion_input_t orbit_motion_touch_step(orbit_motion_touch_t* touch, const input_t* input, uint32_t dt_ms,
                                             viewport_t viewport, gesture_edge_t home_edge,
                                             const orbit_motion_touch_drag_t* drag);
