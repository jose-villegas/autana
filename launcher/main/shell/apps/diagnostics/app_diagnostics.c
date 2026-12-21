/*
 * app_diagnostics: shows the POST report on demand and, in a SELFTEST build, a
 * second page with the self-test runner.
 *
 * The POST itself is silent when everything passes, which is the right default
 * for a device that should just boot. This is how you look anyway, without
 * attaching a serial cable; a board in the field usually has nothing on its
 * console.
 *
 * Entering it RE-RUNS the checks, so the report is live rather than a record of
 * what boot found. Every check is repeated, including the SD card: the re-run
 * re-mounts the card on its own SDMMC bus, independent of the display, and the
 * report prints how long that round trip took.
 *
 * BOOT pages between the report and the runner; the report is already a dense
 * list with no room for controls.
 */
#include "app/app.h"
#include "build/build_variant.h"
#include "display/display.h"
#include "gfx/gfx.h"
#include "selftest/post_layout.h"
#include "selftest/post_ui.h"
#if CONFIG_LAUNCHER_SELFTEST
#include "selftest/selftest.h"
#include "shell/apps/diagnostics/ui/selftest_screen.h"
#endif
#include "ui/ui.h"

#if CONFIG_LAUNCHER_SELFTEST
#define PAGE_COUNT 2
#else
#define PAGE_COUNT 1
#endif

static int page;

#if CONFIG_LAUNCHER_SELFTEST
/* Last selftest_run() result, persisted across frames like `page` above
 * rather than reset in diagnostics_enter(): re-running the checks on every
 * visit already happens via post_rerun() for the (cheap) POST report, but the
 * self test suite is a separate, heavier action the user explicitly asks for
 * by tapping the button; it must not silently re-run just because the page was
 * revisited. -1 means "never tapped yet", so it reads differently from a run
 * that tapped and found zero failures. */
static int selftest_failures = -1;

/* Set by a tap of the button; consumed at the top of diagnostics_frame(),
 * never run from inside ui_button()'s own if-block; see the comment there for
 * why. */
static bool selftest_pending;

static void
draw_selftest_page(const input_t* input) {
    ui_begin(input);
    const diagnostics_selftest_screen_state_t state = {.failures = selftest_failures};
    /* Only FLAGGED here, not run: see diagnostics_frame(). */
    if (diagnostics_selftest_screen_draw(&state)) {
        selftest_pending = true;
    }
    ui_end(UI_BACKGROUND);
}
#endif /* CONFIG_LAUNCHER_SELFTEST */

static void
diagnostics_enter(void) {
    /* Always open on the report: the page you came here for by default,
     * and the same screen every time regardless of where a previous visit
     * left off. */
    page = 0;

    /* Re-run on entry rather than per frame: the checks probe I2C and cycle the
     * audio rail, which is fine once but has no business happening 40 times a
     * second. */
    post_rerun();
}

static __attribute__((noinline)) void
diagnostics_draw(const input_t* input) {
    (void)input;
    /* Redrawn every frame rather than cached: the shell owns the framebuffer
     * and the previous app may have left anything in it. */
    if (page == 0) {
        const post_ui_report_t report = {
            .title = POST_LAYOUT_TITLE, .quarter = display_quarter_now(), .top_inset = ui_top_inset()};
        post_ui_draw_report(&report);
    }
#if CONFIG_LAUNCHER_SELFTEST
    else {
        draw_selftest_page(input);
    }
#endif
}

static void
diagnostics_frame(uint32_t dt_ms, const input_t* input) {
    (void)dt_ms;

#if CONFIG_LAUNCHER_SELFTEST
    /* Consumed here, before this frame's own ui_begin()/ui_end() bracket
     * opens, never from inside ui_button()'s own if-block in
     * draw_selftest_page(). selftest_run() runs suite_ui.c, whose
     * fixture() calls ui_init() on the same UI context
     * singleton every window in this shell draws through; running it
     * synchronously mid-frame would stomp state ui_end() further down
     * still relies on. */
    if (selftest_pending) {
        selftest_pending = false;
        selftest_failures = selftest_run();
        ui_show_status(true);
        /* selftest_run()'s own tests set ui_set_transform() to a fixed
         * sequence of quarter-turns ending wherever the LAST test left
         * it, not the board's real orientation, restored here
         * immediately, one frame of latency before draw_selftest_page()
         * ever opens its own frame. */
        ui_set_transform(ui_transform_quarter_turn(display_quarter_now(), GFX_WIDTH, GFX_HEIGHT));
    }
#endif /* CONFIG_LAUNCHER_SELFTEST */

    if (input->boot.pressed) {
        page = (page + 1) % PAGE_COUNT;
        if (page == 1) {
            /* Switching in from the report page, drawn entirely outside
             * ui.h; ui_end() compares this page's own command list
             * against its last paint and would otherwise see no change
             * and skip repainting, leaving the report's pixels on screen
             * underneath. See ui_invalidate()'s own comment. */
            ui_invalidate();
        }
    }

    diagnostics_draw(input);
}

static void
diagnostics_exit(void) {}

app_t app_diagnostics = {
    .name = "Self Test",
    .kind = APP_KIND_SYSTEM,
    .summary = "Hardware self-test report",
    .enter = diagnostics_enter,
    .frame = diagnostics_frame,
    .exit = diagnostics_exit,
    /* No cache of its own beyond ui.c's shared one; see ui_invalidate()'s
     * own comment for why a repaint replacing the screen out from under it
     * needs this. */
    .invalidate = ui_invalidate,
    .home_gesture = true,
};

APP_REGISTER(app_diagnostics);
