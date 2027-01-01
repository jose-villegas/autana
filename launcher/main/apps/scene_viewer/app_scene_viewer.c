/* app_scene_viewer: displays one named scene and swaps it after the candidate can draw. */
#include "apps/scene_viewer/scene_viewer_device.h"

#include <inttypes.h>
#include <stdio.h>

#include "app/app.h"
#include "console/console.h"
#include "core/timing.h"
#include "draw/draw.h"
#include "image/pixel/rgb565.h"
#include "scene/camera/camera.h"
#include "scene/scene.h"
#include "ui/ui.h"

typedef struct {
    asset_pack_t pack;
    void* buffer;
    entity_t root, camera;
} shown_scene_t;

static shown_scene_t scenes[2];
static unsigned shown_index;
static uint32_t generation, generation_count;
static memory_take_fn previous_take;
static live_view_t view;
static live_edits_t edits;
static bool blank;
static bool running;

static struct {
    uint32_t id;
    int64_t began;
    bool empty;
} pending;

static void
release(shown_scene_t* scene) {
    scene_release(scene->root);
    memory_free(scene->buffer);
    *scene = (shown_scene_t){0};
}

static void
refuse_load(shown_scene_t* candidate, uint32_t id, const char* name) {
    scene_failure_t why;
    const bool known = scene_failure(candidate->root, &why);
    scene_viewer_reply_refused(id, LIVE_LOAD, known ? why.what : name);
    release(candidate);
    scene_viewer_console_complete(generation);
}

static bool
open_candidate(shown_scene_t* candidate, const live_open_t* request) {
    candidate->pack = request->pack;
    candidate->buffer = request->buffer;
    candidate->root =
        request->buffer == NULL ? scene_load(request->scene) : scene_load_from(&candidate->pack, request->scene);
    if (scene_state(candidate->root) != PENDING_READY) {
        refuse_load(candidate, request->id, request->scene);
        return false;
    }
    candidate->camera = live_named_camera(candidate->root, request->camera);
    if (handle_is_none(candidate->camera)) {
        scene_viewer_reply_refused(request->id, LIVE_NO_CAMERA, request->camera);
        release(candidate);
        scene_viewer_console_complete(generation);
        return false;
    }
    return true;
}

void
scene_viewer_request(const void* payload) {
    const live_open_t* request = payload;
    if (!running) {
        memory_free(request->buffer);
        scene_viewer_reply_refused(request->id, LIVE_NOT_VIEWING, request->scene);
        return;
    }
    shown_scene_t* candidate = &scenes[1U - shown_index];
    if (!open_candidate(candidate, request)) {
        return;
    }
    const box3f_t bounds = scene_bounds(candidate->root);
    scene_failure_t why;
    if (scene_failure(candidate->root, &why)) {
        refuse_load(candidate, request->id, request->scene);
        return;
    }
    scenes[shown_index].camera = camera_active();
    entity_set_enabled(scenes[shown_index].root, false);
    (void)camera_activate(candidate->camera);
    live_view_apply(&view, candidate->camera);
    pending.id = request->id;
    pending.began = request->accepted_us;
    pending.empty = box3f_is_empty(bounds);
}

static void
commit_frame(void) {
    const int64_t elapsed = timing_now_us() - pending.began;
    release(&scenes[shown_index]);
    shown_index = 1U - shown_index;
    if (++generation_count == 0) {
        generation_count++;
    }
    generation = generation_count;
    scene_viewer_console_complete(generation);
    char line[96];
    (void)snprintf(line, sizeof line, "LIVE_OPENED %" PRIu32 " %" PRIu32, pending.id, generation);
    console_emit_line_bounded(line);
    (void)snprintf(line, sizeof line, "LIVE_DRAWN %" PRIu32 " %" PRIu32 " %" PRId64, pending.id, generation, elapsed);
    console_emit_line_bounded(line);
    pending.id = 0;
}

static void
finish_candidate(void) {
    if (scene_composed() || pending.empty) {
        if (pending.empty && !scene_composed()) {
            draw_clear(RGB565BE(UI_BACKGROUND));
        }
        blank = !scene_composed();
        commit_frame();
        return;
    }
    shown_scene_t* candidate = &scenes[1U - shown_index];
    const shown_scene_t* previous = &scenes[shown_index];
    entity_set_enabled(previous->root, true);
    if (camera_activate(previous->camera)) {
        live_view_apply(&view, previous->camera);
    }
    refuse_load(candidate, pending.id, entity_name(candidate->root));
    pending.id = 0;
}

static void
apply_edit(const live_edit_t* edit) {
    const live_status_t result =
        edit->generation == generation ? live_edit_apply(scenes[shown_index].root, edit, &view) : LIVE_GENERATION;
    if (result != LIVE_OK) {
        scene_viewer_reply_refused(edit->seq, result, edit->name);
        return;
    }
    char line[64];
    (void)snprintf(line, sizeof line, "LIVE_SET %" PRIu32 " %" PRIu32, generation, edit->seq);
    console_emit_line_bounded(line);
}

static void
update(uint32_t dt_ms, const input_t* input) {
    (void)dt_ms;
    (void)input;
    if (pending.id == 0 && scene_viewer_console_take(&edits)) {
        for (size_t i = 0; i < edits.count; i++) {
            apply_edit(&edits.edit[i]);
        }
    }
}

static void
frame(uint32_t dt_ms, const input_t* input) {
    (void)dt_ms;
    (void)input;
    if (pending.id != 0) {
        finish_candidate();
    } else if (scene_composed()) {
        blank = false;
    } else if (!blank && box3f_is_empty(scene_bounds(scenes[shown_index].root))) {
        draw_clear(RGB565BE(UI_BACKGROUND));
        blank = true;
    }
}

static void
enter(void) {
    previous_take = scene_set_take(NULL);
    running = true;
    scene_viewer_console_visit(true);
    draw_clear(RGB565BE(UI_BACKGROUND));
    blank = true;
}

static void
leave(void) {
    running = false;
    scene_viewer_console_visit(false);
    release(&scenes[0]);
    release(&scenes[1]);
    view = (live_view_t){0};
    generation = 0;
    pending.id = 0;
    (void)scene_set_take(previous_take);
}

#if CONFIG_LAUNCHER_DEVELOPMENT
static void
diagnostic_json(char* out, size_t capacity) {
    if (snprintf(out, capacity, "{\"generation\":%" PRIu32 ",\"transform_parse_us\":%u}", generation,
                 scene_viewer_console_parse_us())
        < 0) {
        out[0] = '\0';
    }
}
#endif

static app_t app_scene_viewer = {
    .name = "Scene Viewer",
    .summary = "Open scenes from the console",
    .kind = APP_KIND_LAB,
    .enter = enter,
    .frame = frame,
    .update = update,
    .exit = leave,
    .home_gesture = true,
#if CONFIG_LAUNCHER_DEVELOPMENT
    .diagnostic_json = diagnostic_json,
#endif
};

APP_REGISTER(app_scene_viewer);
