/* Load the shared host and exercise consecutive runs without a scene pack. */
#include "render_library.h"

#include <stdio.h>
#include <string.h>

static void
draw(const provider_frame_t* frame) {
    (void)frame;
}

int
main(void) {
    const render_library_t* api = autana_render_library();
    if (api == NULL || api->interface_number != AUTANA_RENDER_INTERFACE || api->table_bytes != sizeof *api
        || strcmp(api->exports, render_exports) != 0
        || api->layout_count != sizeof render_layout / sizeof *render_layout
        || memcmp(api->layout, render_layout, sizeof render_layout) != 0) {
        return 1;
    }
    const frame_provider_t provider = {.name = "test", .draw = draw};
    char* args[] = {"test", "-o", "test.bmp", "--set", "render.lod.tolerance_px=17"};
    int code;
    bool ok = true;
    for (int run = 0; run < 2; run++) {
        if (!api->render_host_open(&provider, run == 0 ? 5 : 3, args, &code)) {
            return 1;
        }
        const float expected = run == 0 ? 17 : RENDER_SETTINGS_DEFAULT.lod.tolerance_px;
        if (api->render_scene_provider()->render_context()->settings.lod.tolerance_px != expected) {
            fprintf(stderr, "run %d: unexpected render setting\n", run);
            ok = false;
        }
        api->render_host_step(16, &(input_t){0});
        if (!api->render_host_close() || api->render_host_image().bgr != NULL) {
            fprintf(stderr, "run %d: host did not close cleanly\n", run);
            ok = false;
        }
    }
    char* bad[] = {"test", "-o", "test.bmp", "--record", "."};
    if (api->render_host_open(&provider, 5, bad, &code) || api->render_host_image().bgr != NULL) {
        fprintf(stderr, "failed recording left a live frame\n");
        ok = false;
    }
    puts("stdout restored");
    FILE* capture = fopen("test.bmp.console", "rb");
    if (capture != NULL) {
        fclose(capture);
        fprintf(stderr, "stdout still captured\n");
        ok = false;
    }
    api->render_library_shutdown();
    if (!api->render_host_open(&provider, 3, args, &code) || !api->render_host_close()) {
        return 1;
    }
    api->render_library_shutdown();
    remove("test.bmp");
    return ok ? 0 : 1;
}
