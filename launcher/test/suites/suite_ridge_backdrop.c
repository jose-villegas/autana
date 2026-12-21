/*
 * The launcher over its ridge backdrop, through the firmware's own ui.c and
 * gfx/: what an idle home screen costs, what a touch wakes, and what is
 * left when the line comes back to rest.
 */

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "asset/asset_store.h"
#include "suites.h"

#ifndef DEVICE_BUILD

#include "clock_fake.h"
#include "hash/name_hash64.h"
#include "input/motion/motion_reader.h"
#include "input/motion/shake.h"
#include "input_fake.h"
#include "math/scalar/units.h"
#include "testkit/cleanup.h"
#include "unity.h"

#include "app/app.h"
#include "core/memory.h"
#include "draw/draw_dither.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_present.h"
#include "gfx/present/gfx_test.h"
#include "shell/ui/ui_launcher.h"
#include "shell/ui/ui_ridge.h"
#include "ui/layout/ui_transform.h"
#include "ui/ui.h"

#define FRAME_MS       16
#define FRAMES_TO_REST 600
#define PIXELS         ((size_t)GFX_WIDTH * GFX_HEIGHT)

/* Below the app rows, in portrait. */
#define TOUCH_X        60
#define TOUCH_Y        400

static gfx_color_t* reference;
static gfx_color_t* as_boot_left_it;
static gfx_color_t* settled;
static name_hash64_t* steady_frames;

static bool
frame(bool touching, bool pressed) {
    const input_t input = {
        .down = touching,
        .pressed = pressed,
        .point = {TOUCH_X, TOUCH_Y},
        .press = {TOUCH_X, TOUCH_Y},
    };
    ui_launcher_frame(&input, FRAME_MS);
    const bool sends = gfx_region_dirty(0, 0, GFX_WIDTH, GFX_HEIGHT);
    gfx_present();
    return sends;
}

static gfx_color_t*
snapshot(void) {
    gfx_color_t* copy = memory_alloc(PIXELS * sizeof *copy, MEMORY_APP);
    if (copy != NULL) {
        memcpy(copy, gfx_framebuffer(), PIXELS * sizeof *copy);
    }
    return copy;
}

static size_t
lit_pixels(const gfx_color_t* pixels) {
    size_t lit = 0;
    for (size_t i = 0; i < PIXELS; i++) {
        lit += pixels[i] != 0;
    }
    return lit;
}

static void
release(void) {
    memory_free(reference);
    memory_free(as_boot_left_it);
    memory_free(settled);
    input_fake_motion(NULL);
    clock_fake_reset();
    memory_free(steady_frames);
    steady_frames = NULL;
    reference = NULL;
    as_boot_left_it = NULL;
    settled = NULL;
    app_registry_reset_for_test();
    ui_ridge_release_for_test();
    gfx_reset_for_test();
}

static void
fixture(app_t* apps, size_t count) {
    suite_set_test_cleanup(release);
    app_registry_reset_for_test();
    for (size_t i = 0; i < count; i++) {
        app_register(&apps[i]);
    }
    TEST_ASSERT_TRUE(gfx_init());
    ui_ridge_reset_for_test();
    ui_ridge_restart_boot_for_test();
    ui_launcher_init();
}

static void
test_a_minute_change_leaves_the_settled_grid_clean(void) {
    app_t apps[] = {{.name = "Alpha"}, {.name = "Beta"}};
    fixture(apps, sizeof apps / sizeof *apps);
    ui_ridge_set_ambient(false);
    ui_ridge_set_gravity(vec3f_unit_y(), 0);
    ui_ridge_settle();
    ui_status_t reading = {.minute_of_day = 0};
    ui_prepare_status(&reading);
    frame(false, false);
    TEST_ASSERT_FALSE(frame(false, false));
    reference = snapshot();
    TEST_ASSERT_NOT_NULL(reference);
    ui_ridge_paint_reference_for_test(gfx_framebuffer());
    TEST_ASSERT_EQUAL_HEX16(gfx_framebuffer()[GFX_WIDTH / 2], reference[GFX_WIDTH / 2]);
    memcpy(gfx_framebuffer(), reference, GFX_FRAMEBUFFER_BYTES);
    reading.minute_of_day++;
    ui_prepare_status(&reading);
    ui_launcher_frame(&(input_t){0}, FRAME_MS);
    const size_t strip_pixels = GFX_WIDTH * UI_STATUS_BAR_HEIGHT;
    TEST_ASSERT_NOT_EQUAL(0, memcmp(reference, gfx_framebuffer(), strip_pixels * sizeof *reference));
    TEST_ASSERT_EQUAL_MEMORY(reference + strip_pixels, gfx_framebuffer() + strip_pixels,
                             (PIXELS - strip_pixels) * sizeof *reference);
    TEST_ASSERT_FALSE(gfx_region_dirty(0, GFX_HEIGHT / 2, GFX_WIDTH, 1));
    gfx_present();
    TEST_ASSERT_FALSE(frame(false, false));
    memcpy(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
    ui_invalidate();
    frame(false, false);
    TEST_ASSERT_EQUAL_MEMORY(reference, gfx_framebuffer(), GFX_FRAMEBUFFER_BYTES);
}

static void
test_launcher_backdrop_motion_and_rest(void) {
    app_t apps[] = {
        {.name = "Alpha", .summary = "First screen"},
        {.name = "Beta", .summary = "Second screen"},
        {.name = "Gamma", .summary = "Third screen"},
    };
    fixture(apps, sizeof apps / sizeof *apps);
    ui_set_transform(affine2x_identity());

    /* Still first: breathing and the wave never rest, and what follows is
     * about what the launcher costs when nothing moves. */
    ui_ridge_set_ambient(false);
    frame(false, false);
    reference = snapshot();
    if (reference == NULL) {
        TEST_FAIL_MESSAGE("no memory for the frame copy");
    }
    ui_ridge_paint_reference_for_test(reference);
    const int phase_rows = draw_dither_pattern(DRAW_DITHER_SCANLINES4)->height;
    bool shaped = false;
    for (int y = phase_rows; y < GFX_HEIGHT; y++) {
        shaped = shaped
                 || memcmp(reference + (size_t)y * GFX_WIDTH, reference + (size_t)(y % phase_rows) * GFX_WIDTH,
                           GFX_WIDTH * sizeof *reference)
                        != 0;
    }
    TEST_ASSERT_TRUE_MESSAGE(shaped, "the engine pack supplies the shaped ridge, not the level fallback");
    memory_free(reference);
    reference = NULL;

    /* Held upright in portrait from the first frame: down is the panel's +y,
     * a quarter turn from the landscape pose boot hands over in. */
    ui_ridge_set_gravity(vec3f_unit_y(), 0);
    frame(false, false);
    frame(false, false);
    as_boot_left_it = snapshot();
    if (as_boot_left_it == NULL) {
        TEST_FAIL_MESSAGE("no memory for the frame copy");
    }
    TEST_ASSERT_TRUE_MESSAGE(as_boot_left_it[0] != 0, "the backdrop is visible behind the launcher");
    TEST_ASSERT_TRUE_MESSAGE(lit_pixels(as_boot_left_it) > 8000, "the backdrop and the app rows are drawn");

    int held_frames_sending = 0;
    for (int i = 0; i < 30; i++) {
        held_frames_sending += frame(false, false);
    }
    TEST_ASSERT_TRUE_MESSAGE(held_frames_sending == 0, "the line keeps boot's pose at first, whatever gravity says");

    /* Near the end the pose moves less per frame than is worth redrawing, so
     * quiet frames come in runs before it has arrived: only a long run means
     * it has stopped. */
    int turning_frames = 0;
    int frames_until_level = 0;
    int quiet_run = 0;
    while (frames_until_level < FRAMES_TO_REST && quiet_run < 60) {
        const bool sends = frame(false, false);
        turning_frames += sends;
        quiet_run = sends || turning_frames == 0 ? 0 : quiet_run + 1;
        frames_until_level++;
    }
    TEST_ASSERT_TRUE_MESSAGE(turning_frames > 10, "then it turns toward level over many frames, not in one jump");
    TEST_ASSERT_TRUE_MESSAGE(frames_until_level < FRAMES_TO_REST, "and stops turning");
    TEST_ASSERT_TRUE_MESSAGE(memcmp(as_boot_left_it, gfx_framebuffer(), PIXELS * sizeof *as_boot_left_it) != 0,
                             "the line has turned");
    memory_free(as_boot_left_it);
    as_boot_left_it = NULL;

    settled = snapshot();
    if (settled == NULL) {
        TEST_FAIL_MESSAGE("no memory for the frame copy");
    }
    ui_ridge_settle();
    ui_invalidate();
    frame(false, false);
    TEST_ASSERT_TRUE_MESSAGE(memcmp(settled, gfx_framebuffer(), PIXELS * sizeof *settled) == 0,
                             "where it stopped is exactly level, not merely close, and leaves pixels unchanged");
    TEST_ASSERT_TRUE_MESSAGE(!frame(false, false), "a level, untouched launcher sends nothing");

    TEST_ASSERT_TRUE_MESSAGE(frame(true, true), "a touch sets the ridge moving on the frame it lands");
    frame(true, false);
    frame(false, false);
    int moving_frames = 0;
    for (int i = 0; i < 20; i++) {
        moving_frames += frame(false, false);
    }
    TEST_ASSERT_TRUE_MESSAGE(moving_frames == 20, "the wave keeps sending while it travels");
    TEST_ASSERT_TRUE_MESSAGE(memcmp(settled, gfx_framebuffer(), PIXELS * sizeof *settled) != 0,
                             "the line is displaced");

    /* Only pixels that change are sent, so the spring's last sub-pixel
     * wobbles leave quiet frames between sends: rest is a long quiet run. */
    int frames_until_quiet = 0;
    int still_run = 0;
    while (frames_until_quiet < FRAMES_TO_REST && still_run < 60) {
        still_run = frame(false, false) ? 0 : still_run + 1;
        frames_until_quiet++;
    }
    TEST_ASSERT_TRUE_MESSAGE(frames_until_quiet < FRAMES_TO_REST, "the line comes to rest");
    TEST_ASSERT_TRUE_MESSAGE(!frame(false, false) && !frame(false, false), "and then sends nothing again");
    TEST_ASSERT_TRUE_MESSAGE(memcmp(settled, gfx_framebuffer(), PIXELS * sizeof *settled) == 0,
                             "at rest the screen is the settled one exactly");

    /* Breathing and the wave: the launcher draws on, never strays far from
     * the ridge, and turned off again is back on the settled screen with
     * nothing left behind. */
    ui_ridge_set_ambient(true);
    int ambient_frames_sending = 0;
    size_t most_lit = 0;
    size_t least_lit = PIXELS;
    for (int i = 0; i < 400; i++) {
        ambient_frames_sending += frame(false, false);
        const size_t lit = lit_pixels(gfx_framebuffer());
        most_lit = lit > most_lit ? lit : most_lit;
        least_lit = lit < least_lit ? lit : least_lit;
    }
    TEST_ASSERT_TRUE_MESSAGE(ambient_frames_sending > 300, "with its ambient motion on, the ridge keeps moving");
    TEST_ASSERT_TRUE_MESSAGE(least_lit > lit_pixels(settled) * 8 / 10 && most_lit < lit_pixels(settled) * 12 / 10,
                             "and the backdrop stays whole while it moves: nothing it covers goes dark");

    ui_ridge_set_ambient(false);
    for (int i = 0; i < 40; i++) {
        frame(false, false);
    }
    TEST_ASSERT_TRUE_MESSAGE(!frame(false, false), "turned off, the launcher is idle again");
    TEST_ASSERT_TRUE_MESSAGE(memcmp(settled, gfx_framebuffer(), PIXELS * sizeof *settled) == 0,
                             "on exactly the settled screen: the motion left nothing behind");
}

/* A screen of tiles, skinned from the engine pack, and frames of ambient
 * motion under them. */
#define TILE_APPS    6
#define UNDER_FRAMES 60

/* The ridge moving under translucent tiles repaints only where it moved,
 * the backdrop put back under each tile first: every such frame is the
 * picture a whole repaint of the backdrop and the UI makes. */
static void
test_the_ridge_moving_under_the_tiles_equals_a_whole_repaint(void) {
    app_t apps[TILE_APPS] = {
        {.name = "Alpha"}, {.name = "Beta"}, {.name = "Gamma"}, {.name = "Delta"}, {.name = "Eps"}, {.name = "Zeta"},
    };
    fixture(apps, TILE_APPS);
    ui_set_transform(affine2x_identity());
    ui_ridge_settle();
    ui_ridge_set_ambient(true);
    frame(false, false);
    int moved = 0;
    for (int i = 0; i < UNDER_FRAMES; i++) {
        moved += frame(false, false);
        reference = snapshot();
        TEST_ASSERT_NOT_NULL_MESSAGE(reference, "no memory for the frame copy");
        ui_invalidate();
        (void)ui_launcher_frame(NULL, 0);
        const bool same = memcmp(reference, gfx_framebuffer(), PIXELS * sizeof *reference) == 0;
        memory_free(reference);
        reference = NULL;
        gfx_present();
        TEST_ASSERT_TRUE_MESSAGE(same, "a frame drawn under the tiles differs from a whole repaint");
    }
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(UNDER_FRAMES / 2, moved, "the ridge moved under the tiles");
}

#define VIBRATION_FRAMES ((int)(4 * MATH_MS_PER_S / FRAME_MS))
#define VIBRATION_G      (SHAKE_START_G / 2)
#define DELIBERATE_G     (SHAKE_FULL_G * 2)

#define FLAT_IN_PLANE_G  0.12F
#define NO_SAMPLE_FRAMES 3

static void
test_boot_flat_without_initial_sample_keeps_landscape(void) {
    fixture(NULL, 0);
    steady_frames = memory_alloc(FRAMES_TO_REST * sizeof *steady_frames, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(steady_frames);
    for (int run = 0; run < 2; run++) {
        ui_ridge_release_for_test();
        gfx_reset_for_test();
        fixture(NULL, 0);
        ui_ridge_set_ambient(false);
        suite_add_test_cleanup(clock_fake_reset);
        motion_reader_reset();
        input_motion_t flat = {.acceleration = {0, (int)(FLAT_IN_PLANE_G * INPUT_ACCEL_ONE_G), -INPUT_ACCEL_ONE_G}};
        for (int i = 0; i < FRAMES_TO_REST; i++) {
            input_fake_motion(run && i < NO_SAMPLE_FRAMES ? NULL : &flat);
            input_fake_motion_present(true);
            clock_fake_set((int64_t)i * FRAME_MS * MATH_US_PER_MS);
            ui_ridge_set_gravity(input_gravity(), input_shake());
            frame(false, false);
            const name_hash64_t hash =
                name_hash64_n(NAME_HASH64_OFFSET_BASIS, gfx_framebuffer(), PIXELS * sizeof(gfx_color_t));
            if (run == 0) {
                steady_frames[i] = hash;
            } else {
                TEST_ASSERT_EQUAL_UINT64(steady_frames[i], hash);
            }
        }
    }
    input_fake_motion(NULL);
    clock_fake_reset();
    memory_free(steady_frames);
    steady_frames = NULL;
}

static void
compare_shake_runs(float acceleration_g, bool ambient, bool expect_difference) {
    steady_frames = memory_alloc(VIBRATION_FRAMES * sizeof *steady_frames, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(steady_frames);
    bool differs = false;
    for (int run = 0; run < 2; run++) {
        ui_ridge_release_for_test();
        gfx_reset_for_test();
        fixture(NULL, 0);
        ui_ridge_set_ambient(ambient);
        suite_add_test_cleanup(clock_fake_reset);
        motion_reader_reset();
        input_motion_t motion = {.acceleration = {-INPUT_ACCEL_ONE_G, 0, 0}};
        input_fake_motion(&motion);
        clock_fake_set(0);
        ui_ridge_set_gravity(input_gravity(), input_shake());
        const spring_line_t* line = ui_ridge_spring_for_test();
        TEST_ASSERT_NOT_NULL(line);
        const size_t spring_bytes = (size_t)line->count * sizeof *line->offset;
        for (int i = 1; i <= VIBRATION_FRAMES; i++) {
            motion.acceleration.x =
                -INPUT_ACCEL_ONE_G + (run == 0 ? 0 : (int)((i % 2 ? -1 : 1) * acceleration_g * INPUT_ACCEL_ONE_G));
            input_fake_motion(&motion);
            clock_fake_set((int64_t)i * FRAME_MS * MATH_US_PER_MS);
            ui_ridge_set_gravity(input_gravity(), input_shake());
            frame(false, false);
            name_hash64_t hash =
                name_hash64_n(NAME_HASH64_OFFSET_BASIS, gfx_framebuffer(), PIXELS * sizeof(gfx_color_t));
            hash = name_hash64_n(hash, line->offset, spring_bytes);
            hash = name_hash64_n(hash, line->velocity, spring_bytes);
            if (run == 0) {
                steady_frames[i - 1] = hash;
            } else {
                differs |= steady_frames[i - 1] != hash;
                if (!expect_difference) {
                    TEST_ASSERT_EQUAL_UINT64(steady_frames[i - 1], hash);
                }
            }
        }
    }
    TEST_ASSERT_EQUAL(expect_difference, differs);
    if (acceleration_g == DELIBERATE_G) {
        TEST_ASSERT_EQUAL_FLOAT(1, input_shake());
    } else {
        TEST_ASSERT_EQUAL_FLOAT(0, input_shake());
    }
    memory_free(steady_frames);
    steady_frames = NULL;
    input_fake_motion(NULL);
    clock_fake_reset();
}

static void
test_ambient_off_ignores_deliberate_shake(void) {
    compare_shake_runs(DELIBERATE_G, false, false);
}

static void
test_weak_shake_scales_spring_offset(void) {
    const float levels[] = {0, 0.47F, 1};
    int32_t peaks[sizeof levels / sizeof levels[0]] = {0};
    for (size_t run = 0; run < sizeof levels / sizeof levels[0]; run++) {
        ui_ridge_release_for_test();
        gfx_reset_for_test();
        fixture(NULL, 0);
        ui_ridge_set_ambient(true);
        const spring_line_t* line = ui_ridge_spring_for_test();
        for (int i = 0; i < VIBRATION_FRAMES; i++) {
            ui_ridge_set_gravity(vec3f_left(), levels[run]);
            frame(false, false);
            for (int col = 0; col < line->count; col++) {
                const int32_t offset = abs(line->offset[col]);
                if (offset > peaks[run]) {
                    peaks[run] = offset;
                }
            }
        }
    }
    TEST_ASSERT_GREATER_THAN_INT32(peaks[0], peaks[1]);
    TEST_ASSERT_GREATER_THAN_INT32(peaks[1], peaks[2]);
}

static void
test_speaker_vibration_never_plucks_but_deliberate_shake_does(void) {
    compare_shake_runs(VIBRATION_G, true, false);
    compare_shake_runs(DELIBERATE_G, true, true);
}

void
suite_ridge_backdrop(void) {
    RUN_TEST(test_boot_flat_without_initial_sample_keeps_landscape);
    RUN_TEST(test_launcher_backdrop_motion_and_rest);
    RUN_TEST(test_a_minute_change_leaves_the_settled_grid_clean);
    RUN_TEST(test_the_ridge_moving_under_the_tiles_equals_a_whole_repaint);
    RUN_TEST(test_ambient_off_ignores_deliberate_shake);
    RUN_TEST(test_weak_shake_scales_spring_offset);
    RUN_TEST(test_speaker_vibration_never_plucks_but_deliberate_shake_does);
}

#endif

SUITE_HOST_ONLY(suite_ridge_backdrop, "drives fake motion samples through the host launcher harness");
SUITE_READS(suite_ridge_backdrop, ASSET_ENGINE_PACK);
