#include "input/mapping/orbit_motion_touch.h"

#include "math/scalar/mathi.h"

#pragma GCC diagnostic error "-Wdouble-promotion"

void
orbit_motion_touch_init(orbit_motion_touch_t* touch) {
    *touch = (orbit_motion_touch_t){0};
}

/* The finger's move since last frame, once it has strayed past a tap's slop,
 * taken the way the picture is held.
 * Turning: right turns the near side of the model right (the eye goes
 * left), down tilts its top toward the eye (the eye goes up). Zooming: down
 * brings the eye closer. */
static void
steer(orbit_motion_touch_t* touch, const input_t* input, viewport_t viewport, orbit_motion_input_t* out) {
    const vec2i_t start = viewport_physical_to_upright(viewport, touch->last);
    const vec2i_t end = viewport_physical_to_upright(viewport, input->point);
    const int shorter = viewport.width < viewport.height ? viewport.width : viewport.height;
    const float per_px = ORBIT_MOTION_TOUCH_TURN_PER_SHORT_SIDE / (float)shorter;
    touch->strayed = touch->strayed || mathi_abs(input->point.x - input->press.x) > ORBIT_MOTION_TOUCH_TAP_SLOP_PX
                     || mathi_abs(input->point.y - input->press.y) > ORBIT_MOTION_TOUCH_TAP_SLOP_PX;
    if (touch->strayed && touch->zooming) {
        out->zoom_turn = -(float)(end.y - start.y) * ORBIT_MOTION_TOUCH_ZOOM_PER_SHORT_SIDE / (float)shorter;
    } else if (touch->strayed && touch->pan_per_short_side > 0.0F) {
        const float scale = touch->pan_per_short_side / (float)shorter;
        out->pan = (vec2f_t){(float)(start.x - end.x) * scale, (float)(end.y - start.y) * scale};
    } else if (touch->strayed) {
        out->yaw_turn = -(float)(end.x - start.x) * per_px;
        out->pitch_turn = (float)(end.y - start.y) * per_px;
    }
    out->held = true;
    touch->last = input->point;
}

/* A lift that was a tap arms a double tap, or completes one; any other lift
 * disarms it. */
static void
lift(orbit_motion_touch_t* touch, orbit_motion_input_t* out) {
    const bool tap = !touch->strayed && touch->down_ms <= ORBIT_MOTION_TOUCH_TAP_MAX_MS;
    out->reset = tap && touch->tapped;
    touch->tapped = tap && !touch->tapped;
    touch->since_tap_ms = 0;
    touch->steering = false;
}

orbit_motion_input_t
orbit_motion_touch_step(orbit_motion_touch_t* touch, const input_t* input, uint32_t dt_ms, viewport_t viewport,
                        gesture_edge_t home_edge) {
    orbit_motion_input_t out = {0};
    if (touch->tapped) {
        touch->since_tap_ms += dt_ms;
        touch->tapped = touch->since_tap_ms <= ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS;
    }
    if (input->pressed) {
        touch->steering = !gesture_in_edge_zone(input->press, home_edge, (vec2i_t){viewport.width, viewport.height});
        touch->zooming = touch->steering && touch->tapped;
        touch->last = input->press;
        touch->down_ms = 0;
        touch->strayed = false;
    }
    if (!touch->steering) {
        return out;
    }
    if (input->down) {
        touch->down_ms += dt_ms;
        steer(touch, input, viewport, &out);
    } else if (input->released) {
        lift(touch, &out);
    }
    return out;
}
