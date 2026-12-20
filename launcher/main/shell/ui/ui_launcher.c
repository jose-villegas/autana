/*
 * ui_launcher: the home screen's frame, ui_begin()/ui_end() included.
 *
 * The row layout itself lives in ui_launcher_draw.c, split out the same way
 * every app's own screen splits drawing from ui_begin()/ui_end() (see
 * docs/ui/Building-a-Screen.md), not for reuse, but because ui_end() needs the
 * real framebuffer and ui_launcher_draw() alone does not, which is what
 * lets a host suite drive the real row layout without linking gfx.
 */

#include "shell/ui/ui_launcher.h"

#include "app/app.h"
#include "gfx/gfx.h"
#include "profile/frame_cost.h"
#include "shell/ui/ui_ridge.h"
#include "ui/ui.h"

const app_t*
ui_launcher_frame(const input_t* input, uint32_t dt_ms) {
    FRAME_COST_BEGIN(built_from);
    ui_begin(input);
    const app_t* chosen = ui_launcher_draw();
    /* The grid centres from the frame before; on the first frame home, after
     * an app or after a quarter turn that is not this one, so build again.
     * A tap on the misplaced frame aimed at nothing there and is dropped. */
    if (ui_end_if_unsettled()) {
        ui_begin(NULL);
        (void)ui_launcher_draw();
        chosen = NULL;
    }
    FRAME_COST_END(built_from, "ui.build");
    const input_t idle = {0};
    ui_ridge_step(input != NULL ? input : &idle, dt_ms);

    /* Repaints only what looks different from what is already on screen, so
     * a home screen nobody is touching, its ridge at rest, costs no bus time
     * at all. */
    ui_end_over(ui_ridge_paint, ui_ridge_fresh());
    ui_paint_status();

    return chosen;
}
