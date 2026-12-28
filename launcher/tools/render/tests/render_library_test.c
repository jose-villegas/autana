/* Load the shared host and exercise consecutive runs without a scene pack; given a folder holding room.apak,
 * check instead what a camera cut does. */
#include "render_library.h"

#include <stdio.h>
#include <string.h>

static void
draw(const provider_frame_t* frame) {
    (void)frame;
}

/* A placed camera moves on, its level picks spread over frames; a host that jumped it cuts, and the next step
 * picks every instance's level for the new view. */
static bool
check_camera_jump(const render_library_t* api, const char* packs) {
    char* args[] = {"test", "--scene", "room", "-o", "test.bmp"};
    int code;
    if (!api->asset_store_set_folder(packs) || !api->render_host_open(api->render_scene_provider(), 5, args, &code)) {
        fprintf(stderr, "cannot open the room in %s\n", packs);
        return false;
    }
    const render_context_t* context = api->render_scene_provider()->render_context();
    const entity_t camera = api->camera_active();
    api->render_host_step(16, &(input_t){0});
    render_host_checkpoint_t* held = api->render_host_save();
    api->render_host_step(16, &(input_t){0});
    bool ok = held != NULL && api->render_host_restore(held);
    api->director_pause(api->camera_director(camera));
    transformf_t pose = api->transform_local(camera);
    const uint32_t round = context->raster.pick_round;
    pose.position.x += 1;
    pose.cached = false;
    api->transform_set_local(camera, pose);
    if (round == 0 || context->raster.pick_round != round) {
        fprintf(stderr, "a placed camera lost the frame history\n");
        ok = false;
    }
    api->camera_cut(camera);
    if (context->raster.pick_round != 0) {
        fprintf(stderr, "a cut camera keeps pick round %u\n", (unsigned)context->raster.pick_round);
        ok = false;
    }
    api->render_host_checkpoint_free(held);
    ok &= api->render_host_close();
    api->render_library_shutdown();
    remove("test.bmp");
    return ok;
}

int
main(int argc, char** argv) {
    const render_library_t* api = autana_render_library();
    if (api == NULL || api->interface_number != AUTANA_RENDER_INTERFACE || api->table_bytes != sizeof *api
        || strcmp(api->exports, render_exports) != 0
        || api->layout_count != sizeof render_layout / sizeof *render_layout
        || memcmp(api->layout, render_layout, sizeof render_layout) != 0) {
        return 1;
    }
    const r3d_texture_t tile = {.format = R3D_TEXTURE_INDEX4}, picture = {.format = R3D_TEXTURE_INDEX4, .always = true};
    if (api->r3d_texture_texturing_always(&(r3d_mesh_texturing_t){.materials = &tile, .material_count = 1})
        || !api->r3d_texture_texturing_always(&(r3d_mesh_texturing_t){.materials = &picture, .material_count = 1})) {
        fprintf(stderr, "a texturing's materials that always draw are misread\n");
        return 1;
    }
    if (argc > 1) {
        return check_camera_jump(api, argv[1]) ? 0 : 1;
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
