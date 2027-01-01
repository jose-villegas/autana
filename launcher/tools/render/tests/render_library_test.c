/* Load the shared host and exercise consecutive runs or, with the folders of room.apak and
 * swap.apak, camera cuts, flight and the drawn depth. */
#include "render_library.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* test_scene_viewer.py's card, in the engine's axes: a triangle CARD_HALF up, down and to each side. */
#define CARD_Z           6.0F
#define CARD_HALF        2.0F
#define EDGE             0.1F /* over a raster pixel's size at the card */
#define CARD_PIXELS_MIN  1000
#define DEPTH_TOLERANCE  0.001F
#define SWAP_STEP        6 /* past the swap scene's first key, the last step before its second */
/* Past the swap scene's 11 steps of picks and hold and its 28 rows of tiles, refined one a step. */
#define STILL_STEPS      48
#define STREAM_BYTES_MAX (4 << 20)

/* Says which claim broke: a check that only returns false leaves a failed run without a cause. */
static bool
holds(bool held, const char* claim, const char* function, int line) {
    if (!held) {
        fprintf(stderr, "%s, line %d: not true: %s\n", function, line, claim);
    }
    return held;
}

#define HOLDS(claim) holds((claim), #claim, __func__, __LINE__)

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
    if (!HOLDS(saved != NULL) || !HOLDS(api->render_host_restore(saved))) {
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
    bool ok = HOLDS(context->raster.pick_round == 0);
    step(api, 1);
    pose.position.x += 0.01F;
    api->scene_set_view_pose(&pose);
    ok &= HOLDS(context->raster.pick_round == 1);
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
    ok &= HOLDS(context->raster.pick_round == 0);
    ok &= check_restore(api, start, false, NULL);
    if (flight == NULL || !api->render_host_restore(flight) || !same_transform(eye, api->transform_world(camera))
        || !same_transform(prop, api->transform_world(card)) || api->director_time_ms(director) != time
        || !api->director_playing(director)) {
        fprintf(stderr, "flight checkpoint lost the directed scene\n");
        ok = false;
    }
    ok &= check_restore(api, flight, true, NULL);
    ok &= HOLDS(api->director_time_ms(director) > time);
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
    bool ok = HOLDS(api->camera_activate(visitor));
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
    if (!HOLDS(expected != NULL)) {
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

/* Whether the ray through the picture at (`px`, `py`) meets the card, an upright triangle, clear of its edges. */
static bool
ray_meets_card(const render_view_t* view, vec3f_t card, float distance, float px, float py) {
    const float right = distance * (px - view->lens.cx) / view->lens.fx;
    const float down = distance * (py - view->lens.cy) / view->lens.fy;
    const float x = view->position.x + (view->screen_x.x * right) + (view->screen_y.x * down) - card.x;
    const float y = view->position.y + (view->screen_x.y * right) + (view->screen_y.y * down) - card.y;
    const float half_width = (CARD_HALF - y) / 2;
    return y > EDGE - CARD_HALF && fabsf(x) < half_width - EDGE;
}

/* The camera looks straight at the card, so every pixel showing it is as far away as its plane. */
static bool
check_depth_of_card(const render_library_t* api, const render_context_t* context, vec3f_t card, const char* when) {
    const render_depth_t depth = api->render_context_depth(context);
    const render_context_info_t info = api->render_context_info(context);
    if (depth.image.pixels == NULL || info.kept == NULL || depth.image.format != IMAGE_U16
        || depth.image.width != info.width || depth.image.height != info.height) {
        fprintf(stderr, "%s: no depth of the drawn frame at its size\n", when);
        return false;
    }
    const uintptr_t at = (uintptr_t)depth.image.pixels - (uintptr_t)context->scratch;
    if (at >= context->scratch_bytes) {
        fprintf(stderr, "%s: the depth is outside the scratch block\n", when);
        return false;
    }
    const float distance = (card.z + CARD_Z - info.kept->position.z) * info.kept->forward.z;
    int seen = 0, wrong = 0;
    for (int y = 0; y < depth.image.height; y++) {
        const uint16_t* row = image_row(&depth.image, y);
        for (int x = 0; x < depth.image.width; x++) {
            const float px = ((float)x + 0.5F) * (float)info.kept->viewport.width / (float)depth.image.width;
            const float py = ((float)y + 0.5F) * (float)info.kept->viewport.height / (float)depth.image.height;
            if (ray_meets_card(info.kept, card, distance, px, py)) {
                const float found = depth.depth_near * (float)R3D_DEPTH_NEAREST / (float)row[x];
                seen++;
                wrong += !(fabsf(found - distance) < DEPTH_TOLERANCE * distance);
            }
        }
    }
    if (seen < CARD_PIXELS_MIN || wrong != 0) {
        fprintf(stderr, "%s: %d of the card's %d pixels are not %g away\n", when, wrong, seen, (double)distance);
        return false;
    }
    return true;
}

static vec3f_t
card_position(const render_library_t* api) {
    const entity_t scene = api->entity_parent(api->camera_active());
    return api->transform_world(api->entity_find(scene, api->name_hash("card"))).position;
}

static bool
check_depth(const render_library_t* api, render_host_checkpoint_t* start, transformf_t pose) {
    const render_context_t* context = api->render_scene_provider()->render_context();
    step(api, 1);
    bool ok = check_depth_of_card(api, context, card_position(api), "scene camera");
    pose.position.z += (CARD_Z - pose.position.z) / 2;
    api->scene_set_view_pose(&pose);
    step(api, 1);
    ok &= check_depth_of_card(api, context, card_position(api), "view pose");
    api->scene_set_view_pose(NULL);
    ok &= HOLDS(api->render_host_restore(start)) && check_depth_of_card(api, context, card_position(api), "restore");
    api->camera_cut(api->camera_active());
    if (api->render_context_depth(context).image.pixels != NULL) {
        fprintf(stderr, "a cut camera keeps the depth\n");
        ok = false;
    }
    return HOLDS(api->render_host_restore(start)) && ok;
}

/* In the swap scene a mesh larger than the card joins the drawn list, ahead of it, at SWAP_STEP: the
 * raster's layout changes with the list, and the depth of a frame drawn before must not follow it. */
static bool
check_swapped_depth(const render_library_t* api) {
    /* A budget no refinement fits, so every still step refines the least: how many it takes is then the
     * picture's, not the clock's. */
    char* args[] = {"test", "--scene", "swap", "-o", "test.bmp", "--set", "render.settle.frame_us=1"};
    int code;
    if (!HOLDS(api->render_host_open(api->render_scene_provider(), 7, args, &code))) {
        return false;
    }
    render_context_t* context = api->render_scene_provider()->render_context();
    step(api, 1);
    const vec3f_t card = card_position(api);
    render_host_checkpoint_t* before = api->render_host_save();
    const void* scratch = context->scratch;
    /* The view's state lies behind the scratch block, which then has to move to grow. */
    api->render_context_set_debug_view(context, RENDER_DEBUG_VIEW_COUNT);
    step(api, SWAP_STEP);
    bool ok = HOLDS(context->raster.instance_count == 3);
    ok &= check_depth_of_card(api, context, card, "larger mesh drawn");
    ok &= HOLDS(context->scratch != scratch);
    ok &= HOLDS(before != NULL) && HOLDS(api->render_host_restore(before));
    ok &= check_depth_of_card(api, context, card, "restore past a larger mesh");
    for (int i = 0; i < STILL_STEPS; i++) {
        step(api, 1);
        ok &= check_depth_of_card(api, context, card, "still camera");
    }
    ok &= HOLDS(context->frame.unchanged);
    api->render_host_checkpoint_free(before);
    return HOLDS(api->render_host_close()) && ok;
}

/* The step after SWAP_STEP trades one object for another of the same mesh. Replayed from a checkpoint, it
 * draws what it drew the first time: nothing of the object that left. */
static bool
check_traded_picture(const render_library_t* api) {
    char* args[] = {"test", "--scene", "swap", "-o", "test.bmp"};
    int code;
    if (!HOLDS(api->render_host_open(api->render_scene_provider(), 5, args, &code))) {
        return false;
    }
    const render_host_image_t image = api->render_host_image();
    const size_t bytes = image.stride * (size_t)image.height;
    uint8_t* expected = malloc(bytes);
    step(api, SWAP_STEP);
    render_host_checkpoint_t* before = api->render_host_save();
    bool ok = HOLDS(expected != NULL) && HOLDS(before != NULL);
    if (ok) {
        memcpy(expected, image.bgr, bytes);
        step(api, 1);
        ok = HOLDS(memcmp(expected, image.bgr, bytes) != 0);
        memcpy(expected, image.bgr, bytes);
        ok &= HOLDS(api->render_host_restore(before));
        step(api, 1);
        if (memcmp(expected, image.bgr, bytes) != 0) {
            fprintf(stderr, "a replayed trade of two objects draws another picture\n");
            ok = false;
        }
    }
    free(expected);
    api->render_host_checkpoint_free(before);
    return HOLDS(api->render_host_close()) && ok;
}

/* The recorded frame that first draws more instances than the one before it gets an unknown mesh kind. */
static bool
break_growing_frame(uint8_t* bytes, size_t size) {
    uint16_t instances = UINT16_MAX;
    bool growing = false;
    for (size_t at = 0; at + sizeof(frame_record_head_t) <= size;) {
        frame_record_head_t head;
        memcpy(&head, bytes + at, sizeof head);
        at += sizeof head;
        if (head.type == FRAME_RECORD_FRAME) {
            frame_record_frame_t frame;
            memcpy(&frame, bytes + at, sizeof frame);
            growing = frame.instances > instances;
            instances = frame.instances;
        } else if (head.type == FRAME_RECORD_MESH && growing) {
            bytes[at + offsetof(frame_record_mesh_t, kind)] = UINT8_MAX;
            return true;
        }
        at += head.length;
    }
    return false;
}

static uint8_t*
record_swap(const render_library_t* api, size_t* size) {
    char* args[] = {"test", "--scene", "swap", "-o", "test.bmp", "--record", "test.frec"};
    int code;
    if (!HOLDS(api->render_host_open(api->render_scene_provider(), 7, args, &code))) {
        return NULL;
    }
    step(api, SWAP_STEP);
    if (!HOLDS(api->render_host_close())) {
        return NULL;
    }
    FILE* file = fopen("test.frec", "rb");
    uint8_t* bytes = malloc(STREAM_BYTES_MAX);
    *size = file != NULL && bytes != NULL ? fread(bytes, 1, STREAM_BYTES_MAX, file) : 0;
    if (file != NULL) {
        fclose(file);
    }
    remove("test.frec");
    return bytes;
}

/* Takes the heap blocks a stream just gave back, up to a few meshes' size, and fills them, so a read of a
 * freed mesh or draw list finds no old value. */
static void
overwrite_freed(void) {
    enum { SIZES = 256, STEP = 16, EACH = 64 };

    static void* taken[SIZES][EACH];
    for (int s = 0; s < SIZES; s++) {
        for (int i = 0; i < EACH; i++) {
            const size_t bytes = (size_t)(s + 1) * STEP;
            taken[s][i] = malloc(bytes);
            if (taken[s][i] != NULL) {
                memset(taken[s][i], 0, bytes);
            }
        }
    }
    for (int s = 0; s < SIZES; s++) {
        for (int i = 0; i < EACH; i++) {
            free(taken[s][i]);
        }
    }
}

/* A replay whose meshes are gone, forgotten or outgrown by a refused frame, still shows its last picture. */
static bool
check_stream_depth(const render_library_t* api, const uint8_t* bytes, size_t size, bool broken) {
    char* args[] = {"test", "-o", "test.bmp"};
    int code;
    api->stream_forget();
    if (!HOLDS(api->stream_feed(bytes, size))
        || !HOLDS(api->render_host_open(api->render_stream_provider(), 3, args, &code))) {
        return false;
    }
    const render_context_t* context = api->render_stream_provider()->render_context();
    step(api, 1);
    const vec3f_t card = vec3f_zero();
    bool ok = check_depth_of_card(api, context, card, "replay");
    if (broken) {
        step(api, SWAP_STEP);
        ok &= HOLDS(api->stream_status().refused);
    } else {
        api->stream_forget();
    }
    overwrite_freed();
    ok &= check_depth_of_card(api, context, card, broken ? "refused frame" : "forgotten stream");
    (void)api->render_host_close();
    return ok;
}

static bool
check_replayed_depth(const render_library_t* api) {
    size_t size = 0;
    uint8_t* bytes = record_swap(api, &size);
    bool ok = HOLDS(bytes != NULL) && check_stream_depth(api, bytes, size, false);
    ok &= bytes != NULL && HOLDS(break_growing_frame(bytes, size)) && check_stream_depth(api, bytes, size, true);
    free(bytes);
    return ok;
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
    bool ok = HOLDS(held != NULL) && HOLDS(!early);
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
    ok &= HOLDS(api->render_host_close());
    ok &= HOLDS(api->render_context_depth(context).image.pixels == NULL);
    ok &= HOLDS(api->render_context_depth(NULL).image.pixels == NULL);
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
        fprintf(stderr, "the library was built from other headers\n");
        return 1;
    }
    const r3d_texture_t tile = {.format = R3D_TEXTURE_INDEX4}, picture = {.format = R3D_TEXTURE_INDEX4, .always = true};
    if (api->r3d_texture_texturing_always(&(r3d_mesh_texturing_t){.materials = &tile, .material_count = 1})
        || !api->r3d_texture_texturing_always(&(r3d_mesh_texturing_t){.materials = &picture, .material_count = 1})) {
        fprintf(stderr, "a texturing's materials that always draw are misread\n");
        return 1;
    }
    if (argc > 2) {
        bool ok = check_camera_jump(api, argv[1]);
        ok &= HOLDS(api->asset_store_set_folder(argv[2]));
        ok &= check_swapped_depth(api);
        ok &= check_traded_picture(api);
        ok &= check_replayed_depth(api);
        api->render_library_shutdown();
        remove("test.bmp");
        return ok ? 0 : 1;
    }
    const frame_provider_t provider = {.name = "test", .draw = draw};
    char* args[] = {"test", "-o", "test.bmp", "--set", "render.lod.tolerance_px=17"};
    int code;
    bool ok = true;
    for (int run = 0; run < 2; run++) {
        if (!HOLDS(api->render_host_open(&provider, run == 0 ? 5 : 3, args, &code))) {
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
    if (!HOLDS(api->render_host_open(&provider, 3, args, &code)) || !HOLDS(api->render_host_close())) {
        return 1;
    }
    api->render_library_shutdown();
    remove("test.bmp");
    return ok ? 0 : 1;
}
