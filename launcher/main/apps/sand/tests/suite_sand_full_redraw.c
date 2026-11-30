/*
 * Device suite: gfx_request_full_redraw() (gfx.h) reaching a real running
 * app end to end - RUNSUITE-only, since it needs the real panel, the real
 * framebuffer, and app_sand.c, none of which link on a host.
 *
 * app_sand.c is the hardware-facing entry point and stays unlinked on a
 * host build; sand_app_enter_running_for_test() is its own SELFTEST-only
 * hook (like sand_app_alloc_selfcheck() in suite_sand_perf.c) for reaching
 * a running grid without a real touch drag through the UI.
 */

#include "suites.h"
#include "unity.h"

#ifdef DEVICE_BUILD

#include <string.h>

#include "app/app.h"
#include "core/memory.h"
#include "draw/draw.h"
#include "esp_log.h"
#include "frame/test_frame.h"
#include "gfx/gfx.h"
#include "image/pixel/rgb565.h"

extern app_t app_sand;
extern int sand_app_enter_running_for_test(void);
extern void sand_app_restore_colour_mode_for_test(int mode);

static const char* TAG = "suite_sand_full_redraw";

/* A rectangle well inside the default-quality grid's own drawable area
 * and clear of the one grain sand_app_enter_running_for_test() pours at
 * the grid's centre - stale pixels an overlay panel would leave behind,
 * the failure docs/firmware/Frame-Loop.md's "Full redraw" section covers. */
#define STALE_X 60
#define STALE_Y 60
#define STALE_W 40
#define STALE_H 40

static void
test_full_redraw_repaints_a_stale_rect_and_sends_every_strip(void) {
    input_t idle = {0};

    app_sand.enter();
    const int previous_mode = sand_app_enter_running_for_test();
    test_apply_full_redraw(&app_sand);
    app_sand.frame(0, &idle);
    test_present();

    const size_t fb_bytes = GFX_FRAMEBUFFER_BYTES;
    gfx_color_t* reference = memory_alloc(fb_bytes, MEMORY_APP);
    TEST_ASSERT_NOT_NULL_MESSAGE(reference, "could not allocate a framebuffer-sized reference copy");
    memcpy(reference, gfx_framebuffer(), fb_bytes);

    /* Settles on the panel and in gfx's own dirty tracker, exactly like a
     * real overlay's own draw+present would - sand's row-run/dirty-column
     * state never learns this rectangle exists. */
    draw_rect(STALE_X, STALE_Y, STALE_W, STALE_H, RGB565BE(0xFF00FF));
    test_present();

    gfx_request_full_redraw();
    test_apply_full_redraw(&app_sand);

    test_send_stats_reset();
    app_sand.frame(0, &idle);
    test_present();

    const test_send_stats_t sent = test_send_stats();
    ESP_LOGI(TAG, "strips sent: full=%d gathered=%d partial=%d", sent.full_bands, sent.gathered, sent.partial_bands);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, sent.gathered, "a full redraw must send whole strips, not gathered runs");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, sent.partial_bands, "a full redraw must send whole strips, not a partial one");
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, sent.full_bands, "every strip must actually be sent");

    const int mismatch = memcmp(reference, gfx_framebuffer(), fb_bytes) != 0;
    ESP_LOGI(TAG, "framebuffer matches the clean reference: %s", mismatch ? "NO" : "yes");
    memory_free(reference);
    TEST_ASSERT_FALSE_MESSAGE(mismatch, "a full redraw must repaint every stale pixel, the palette-panel-ghost "
                                        "and black-cutout class of bug");

    app_sand.exit();
    sand_app_restore_colour_mode_for_test(previous_mode);
}

#endif /* DEVICE_BUILD */

#ifdef DEVICE_BUILD
void
run_sand_full_redraw_suite(void) {
    RUN_TEST(test_full_redraw_repaints_a_stale_rect_and_sends_every_strip);
}
#endif

SUITE_DEVICE_ONLY(run_sand_full_redraw_suite, "checks redraw through device presentation");
