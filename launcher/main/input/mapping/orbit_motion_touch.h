/*
 * orbit_motion_touch: a drag turns the orbit or pans when pan_per_short_side
 * is positive. Double-tap for home or drag the second press to zoom (down
 * brings the eye closer). The home strip belongs to the shell.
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

/* Two taps whose lifts are at most this far apart are a double tap. */
#define ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS       350

typedef struct {
    float pan_per_short_side; /* target travel in orbit distances; zero turns */
    bool steering;            /* the finger down now landed outside the shell's home-edge strip */
    bool zooming;             /* and it is a tap's second press: it zooms rather than turns */
    vec2i_t last;             /* where it was last frame, panel pixels */
    uint32_t down_ms;         /* how long it has been down */
    bool strayed;             /* it has moved past ORBIT_MOTION_TOUCH_TAP_SLOP_PX */
    bool tapped;              /* a tap ended ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS or less ago */
    uint32_t since_tap_ms;    /* how long ago, while `tapped` */
} orbit_motion_touch_t;

/* A finger-free start. */
void orbit_motion_touch_init(orbit_motion_touch_t* touch);

/* This frame's steering, dt_ms after the last call. `viewport` is the panel
 * and its quarter, so a drag turns the picture the way it is held; the
 * strips are measured on the panel, as gesture.h measures them. */
orbit_motion_input_t orbit_motion_touch_step(orbit_motion_touch_t* touch, const input_t* input, uint32_t dt_ms,
                                             viewport_t viewport, gesture_edge_t home_edge);
