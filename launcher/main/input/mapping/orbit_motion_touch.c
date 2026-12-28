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
 * left), down tilts its top toward the eye (the eye goes up). Panning: the
 * picture goes with the finger. Zooming: down brings the eye closer. */
static void
steer(orbit_motion_touch_t* touch, const input_t* input, viewport_t viewport, const orbit_motion_touch_drag_t* drag,
      orbit_motion_input_t* out) {
    const vec2i_t start = viewport_physical_to_upright(viewport, touch->last);
    const vec2i_t end = viewport_physical_to_upright(viewport, input->point);
    const float shorter = (float)mathi_min(viewport.width, viewport.height);
    touch->last = input->point;
    touch->strayed = touch->strayed || mathi_abs(input->point.x - input->press.x) > ORBIT_MOTION_TOUCH_TAP_SLOP_PX
                     || mathi_abs(input->point.y - input->press.y) > ORBIT_MOTION_TOUCH_TAP_SLOP_PX;
    if (!touch->strayed) {
        return;
    }
    const float right = (float)(end.x - start.x) / shorter;
    const float down = (float)(end.y - start.y) / shorter;
    const orbit_motion_touch_action_t action = touch->second ? ORBIT_MOTION_TOUCH_ZOOM : drag->action;
    switch (action) {
        case ORBIT_MOTION_TOUCH_TURN:
            out->yaw_turn = -right * ORBIT_MOTION_TOUCH_TURN_PER_SHORT_SIDE * drag->turn;
            out->pitch_turn = down * ORBIT_MOTION_TOUCH_TURN_PER_SHORT_SIDE * drag->turn;
            break;
        case ORBIT_MOTION_TOUCH_PAN: out->travel = (vec3f_t){-right * drag->pan, down * drag->pan, 0.0F}; break;
        case ORBIT_MOTION_TOUCH_ZOOM:
            out->zoom_turn = -down * ORBIT_MOTION_TOUCH_ZOOM_PER_SHORT_SIDE * drag->zoom;
            break;
    }
}

/* A lift that was a tap arms a double tap, or completes one; any other lift
 * disarms it. */
static void
lift(orbit_motion_touch_t* touch) {
    const bool tap = !touch->strayed && touch->down_ms <= ORBIT_MOTION_TOUCH_TAP_MAX_MS;
    touch->double_tapped = tap && touch->second;
    touch->tapped = tap && !touch->second;
    touch->since_tap_ms = 0;
    touch->steering = false;
}

static void
land(orbit_motion_touch_t* touch, const input_t* input, viewport_t viewport, gesture_edge_t home_edge,
     uint32_t home_ms) {
    touch->steering = !gesture_in_edge_zone(input->press, home_edge, (vec2i_t){viewport.width, viewport.height});
    touch->second = touch->steering && touch->tapped;
    touch->tapped = false;
    touch->last = input->press;
    touch->down_ms = 0;
    touch->strayed = false;
    touch->home_ms = home_ms;
}

orbit_motion_input_t
orbit_motion_touch_step(orbit_motion_touch_t* touch, const input_t* input, uint32_t dt_ms, viewport_t viewport,
                        gesture_edge_t home_edge, const orbit_motion_touch_drag_t* drag) {
    orbit_motion_input_t out = {0};
    touch->double_tapped = false;
    touch->home_coming = false;
    if (touch->tapped) {
        touch->since_tap_ms += dt_ms;
        touch->tapped = touch->since_tap_ms <= ORBIT_MOTION_TOUCH_DOUBLE_TAP_MS;
    }
    if (input->pressed) {
        land(touch, input, viewport, home_edge, drag->home_ms);
    } else if (input->down) {
        touch->down_ms += dt_ms;
    }
    if (!touch->steering || (!input->down && !input->released)) {
        return out;
    }
    /* A lift's frame steers too: at a slow frame rate a swipe's last stretch,
     * or all of a flick, arrives with it. */
    steer(touch, input, viewport, drag, &out);
    const bool homing = !touch->strayed && touch->home_ms > 0;
    if (!input->down) {
        lift(touch);
    } else if (homing && touch->down_ms >= touch->home_ms) {
        /* The rest of this press is spent. */
        touch->steering = false;
        out.reset = true;
    } else {
        out.held = true;
        touch->home_coming = homing && touch->down_ms >= ORBIT_MOTION_TOUCH_HOME_HINT_MS;
    }
    return out;
}
