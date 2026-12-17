/*
 * render_clock_fixture: a scene that reads the engine's clock before and
 * after real time passes in each frame. The clock must hold within a frame
 * and move by the frame's time between frames.
 */
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "core/timing.h"
#include "draw/draw.h"
#include "gfx/gfx.h"
#include "image/pixel/rgb565.h"
#include "math/scalar/units.h"
#include "render_host.h"

#define SPIN_NS 2000000L

static bool
setup(int quarter) {
    (void)quarter;
    return true;
}

static int64_t
real_ns(void) {
    struct timespec now;
    (void)timespec_get(&now, TIME_UTC);
    return ((int64_t)now.tv_sec * MATH_US_PER_S * 1000) + now.tv_nsec;
}

static void
draw(const provider_frame_t* frame) {
    static int64_t previous_us;
    const int64_t began_us = timing_now_us();
    for (const int64_t from = real_ns(); real_ns() - from < SPIN_NS;) {}
    const int64_t spent_us = timing_now_us() - began_us;
    const int64_t step_us = began_us - previous_us;
    if (spent_us != 0 || (frame->index > 0 && step_us != (int64_t)frame->dt_ms * MATH_US_PER_MS)) {
        fprintf(stderr, "render clock: frame %d spent %lld us, %lld us after the last\n", frame->index,
                (long long)spent_us, (long long)step_us);
        exit(1);
    }
    previous_us = began_us;
    draw_rect(0, 0, GFX_WIDTH, GFX_HEIGHT, RGB565BE(0x203040));
}

const frame_provider_t render_clock_fixture_provider = {
    .name = "render_clock_fixture",
    .frames = 4,
    .dt_ms = 16,
    .setup = setup,
    .draw = draw,
};
