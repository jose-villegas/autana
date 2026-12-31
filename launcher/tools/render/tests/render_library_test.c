/* Load the shared host and exercise consecutive runs or, with room.apak, camera cuts and flight. */
#include "render_library.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CARD_Z          6.0F /* where test_scene_viewer.py's card stands, in the engine's z */
#define DEPTH_TOLERANCE 0.001F

static void
draw(const provider_frame_t* frame) {
    (void)frame;
}

static void
step(const render_library_t* api, int frames) {
    for (int i = 0; i < frames; i++) {
        api->render_host_step(16, &(input_t){0});
    }
}

static bool
same_transform(transformf_t a, transformf_t b) {
    return memcmp(&a.position, &b.position, sizeof a.position) == 0
           && memcmp(&a.rotation, &b.rotation, sizeof a.rotation) == 0
           && memcmp(&a.scale, &b.scale, sizeof a.scale) == 0;
}

static bool
check_restore(const render_library_t* api, render_host_checkpoint_t* saved, bool cut, const transformf_t* pose) {
    if (saved == NULL || !api->render_host_restore(saved)) {
        return false;
    }
    const render_context_t* context = api->render_scene_provider()->render_context();
    const uint32_t round = context->raster.pick_round;
    step(api, 1);
    const transformf_t eye = pose != NULL ? *pose : api->transform_world(api->camera_active());
    if (context->raster.pick_round != (cut ? 1 : round + 1) || context->frame_view.position.x != eye.position.x) {
        fprintf(stderr, "restore with pose=%d: expected cut=%d, pick round %u -> %u\n", pose != NULL, cut,
                (unsigned)round, (unsigned)context->raster.pick_round);
        return false;
    }
    return true;
}

static bool
check_flight(const render_library_t* api, render_host_checkpoint_t* start, entity_t camera, transformf_t pose) {
    const render_context_t* context = api->render_scene_provider()->render_context();
    const entity_t card = api->entity_find(api->entity_parent(camera), api->name_hash("card"));
    const entity_t director = api->camera_director(camera);
    step(api, 6);
    const transformf_t eye = api->transform_world(camera);
    const transformf_t prop = api->transform_world(card);
    const uint32_t time = api->director_time_ms(director);
    if (!api->render_host_restore(start) || same_transform(eye, api->transform_world(camera))
        || same_transform(prop, api->transform_world(card))) {
        fprintf(stderr, "the director must move both entities\n");
        return false;
    }
    api->scene_set_view_pose(&pose);
    bool ok = context->raster.pick_round == 0;
    step(api, 1);
    pose.position.x += 0.01F;
    api->scene_set_view_pose(&pose);
    ok &= context->raster.pick_round == 1;
    step(api, 5);
    if (!same_transform(eye, api->transform_world(camera)) || !same_transform(prop, api->transform_world(card))
        || api->director_time_ms(director) != time || context->frame_view.position.x != pose.position.x) {
        fprintf(stderr, "flight changed the director's result or missed the pose\n");
        ok = false;
    }
    render_host_checkpoint_t* flight = api->render_host_save();
    pose.position.x += 0.01F;
    api->scene_set_view_pose(&pose);
    ok &= check_restore(api, flight, false, &pose);
    pose.position.x += 10;
    api->scene_set_view_pose(&pose);
    api->camera_cut(camera);
    step(api, 1);
    if (context->raster.pick_round != 1 || context->frame_view.position.x != pose.position.x) {
        fprintf(stderr, "a jump in flight must pick every level from the new pose\n");
        ok = false;
    }
    ok &= check_restore(api, start, true, &pose);
    api->scene_set_view_pose(NULL);
    ok &= context->raster.pick_round == 0;
    ok &= check_restore(api, start, false, NULL);
    if (flight == NULL || !api->render_host_restore(flight) || !same_transform(eye, api->transform_world(camera))
        || !same_transform(prop, api->transform_world(card)) || api->director_time_ms(director) != time
        || !api->director_playing(director)) {
        fprintf(stderr, "flight checkpoint lost the directed scene\n");
        ok = false;
    }
    ok &= check_restore(api, flight, true, NULL);
    ok &= api->director_time_ms(director) > time;
    api->render_host_checkpoint_free(flight);
    return ok;
}

static bool
check_views(const render_library_t* api, transformf_t pose) {
    render_context_t* context = api->render_scene_provider()->render_context();
    const transformf_t observer = api->transform_world(api->camera_active());
    api->render_context_set_observer(context, &observer);
    api->scene_set_view_pose(&pose);
    const float x = pose.position.x;
    pose.position.x = 0;
    bool ok = true;
    for (int v = RENDER_DEBUG_VIEW_SHADED; v <= RENDER_DEBUG_VIEW_COUNT; v++) {
        api->render_context_set_debug_view(context, v);
        step(api, 1);
        transformf_t seen;
        const render_debug_view_t* view = api->render_context_debug_view(v);
        if (context->frame_view.position.x != x || context->debug_view != v
            || (view != NULL && view->second_view != NULL
                && (!api->render_context_observer_pose(context, &seen) || !same_transform(seen, observer)))) {
            fprintf(stderr, "wrong camera or observer in %s\n", api->render_context_debug_view_name(v));
            ok = false;
        }
    }
    api->render_context_set_debug_view(context, RENDER_DEBUG_VIEW_SHADED);
    api->render_context_set_observer(context, NULL);
    api->scene_set_view_pose(NULL);
    return ok;
}

static bool
check_camera_switch(const render_library_t* api, render_host_checkpoint_t* start, entity_t camera, transformf_t pose) {
    const render_context_t* context = api->render_scene_provider()->render_context();
    const entity_t visitor = api->entity_find(api->entity_parent(camera), api->name_hash("visitor"));
    api->scene_set_view_pose(&pose);
    bool ok = api->camera_activate(visitor);
    step(api, 1);
    if (api->camera_active().id != visitor.id || context->frame_view.position.x != pose.position.x) {
        fprintf(stderr, "switching to the visitor lost the flight pose or failed to activate it\n");
        ok = false;
    }
    api->scene_set_view_pose(NULL);
    step(api, 1);
    const float x = api->transform_world(visitor).position.x;
    if (api->camera_active().id != visitor.id || context->frame_view.position.x != x) {
        fprintf(stderr, "leaving flight missed the visitor's view\n");
        ok = false;
    }
    if (!check_restore(api, start, false, NULL) || api->camera_active().id != camera.id
        || context->frame_view.position.x == x) {
        fprintf(stderr, "restore missed the original camera's view\n");
        ok = false;
    }
    return ok;
}

static bool
check_picture(const render_library_t* api, entity_t camera, transformf_t pose) {
    const render_host_image_t image = api->render_host_image();
    const size_t bytes = image.stride * (size_t)image.height;
    uint8_t* expected = malloc(bytes);
    if (expected == NULL) {
        return false;
    }
    api->director_pause(api->camera_director(camera));
    step(api, 8);
    memcpy(expected, image.bgr, bytes);
    api->scene_set_view_pose(&pose);
    step(api, 8);
    bool ok = memcmp(expected, image.bgr, bytes) != 0;
    memcpy(expected, image.bgr, bytes);
    api->scene_set_view_pose(NULL);
    api->transform_set_local(camera, pose);
    step(api, 8);
    ok &= memcmp(expected, image.bgr, bytes) == 0;
    free(expected);
    if (!ok) {
        fprintf(stderr, "view pose and placed camera pictures differ or never moved\n");
    }
    return ok;
}

/* The nearest drawn view depth, 0 when nothing is drawn or there is no depth. */
static float
nearest_depth(render_depth_t depth) {
    uint16_t nearest = R3D_DEPTH_EMPTY;
    for (int y = 0; depth.image.pixels != NULL && y < depth.image.height; y++) {
        const uint16_t* row = image_row(&depth.image, y);
        for (int x = 0; x < depth.image.width; x++) {
            nearest = row[x] > nearest ? row[x] : nearest;
        }
    }
    return nearest == R3D_DEPTH_EMPTY ? 0 : depth.depth_near * (float)R3D_DEPTH_NEAREST / (float)nearest;
}

/* The camera looks straight at the card, so the nearest depth is the distance to the card's plane. */
static bool
check_depth_of_card(const render_library_t* api, const render_context_t* context) {
    const render_depth_t depth = api->render_context_depth(context);
    const render_context_info_t info = api->render_context_info(context);
    if (depth.image.pixels == NULL || info.kept == NULL || depth.image.format != IMAGE_U16
        || depth.image.width != info.width || depth.image.height != info.height) {
        fprintf(stderr, "no depth of the drawn frame at its size\n");
        return false;
    }
    const float expected = (CARD_Z - info.kept->position.z) * info.kept->forward.z;
    const float found = nearest_depth(depth);
    if (fabsf(found - expected) > DEPTH_TOLERANCE * expected) {
        fprintf(stderr, "the card is %g away, its depth says %g\n", (double)expected, (double)found);
        return false;
    }
    return true;
}

static bool
check_depth(const render_library_t* api, render_host_checkpoint_t* start, transformf_t pose) {
    const render_context_t* context = api->render_scene_provider()->render_context();
    step(api, 1);
    bool ok = check_depth_of_card(api, context);
    pose.position.z += (CARD_Z - pose.position.z) / 2;
    api->scene_set_view_pose(&pose);
    step(api, 1);
    ok &= check_depth_of_card(api, context);
    api->scene_set_view_pose(NULL);
    ok &= api->render_host_restore(start) && check_depth_of_card(api, context);
    api->camera_cut(api->camera_active());
    if (api->render_context_depth(context).image.pixels != NULL) {
        fprintf(stderr, "a cut camera keeps the depth\n");
        ok = false;
    }
    return api->render_host_restore(start) && ok;
}

/* Ends the run's checkpoints: they hold no generated picture. */
static bool
check_generated_depth(const render_library_t* api) {
    render_context_t* context = api->render_scene_provider()->render_context();
    api->director_play(api->camera_director(api->camera_active()));
    step(api, 1);
    context->generating = true;
    step(api, 1);
    if (!context->frame.generated || api->render_context_depth(context).image.pixels != NULL) {
        fprintf(stderr, "no generated frame, or it has the depth of the drawn one\n");
        return false;
    }
    return true;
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
    const bool early = api->render_context_depth(context).image.pixels != NULL;
    step(api, 1);
    render_host_checkpoint_t* held = api->render_host_save();
    bool ok = held != NULL && !early;
    transformf_t pose = api->transform_local(camera);
    pose.position.x += 1;
    pose.cached = false;
    if (ok) {
        ok &= check_depth(api, held, pose);
        ok &= check_flight(api, held, camera, pose);
        ok &= check_views(api, pose);
        ok &= check_camera_switch(api, held, camera, pose);
        ok &= check_picture(api, camera, pose);
    }
    const uint32_t round = context->raster.pick_round;
    pose.position.x += 1;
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
    ok &= check_generated_depth(api);
    ok &= api->render_host_close();
    ok &=
        api->render_context_depth(context).image.pixels == NULL && api->render_context_depth(NULL).image.pixels == NULL;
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
