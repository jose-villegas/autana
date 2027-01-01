/* app_live_viewer: displays one named scene and swaps it after the candidate can draw. */
#include "apps/live_viewer/scene_viewer_device.h"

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

static struct {
    uint32_t id;
    int64_t began;
    live_status_t status;
    char name[LIVE_SCENE_FLASH_ID_MAX];
} pending;

static void
release(shown_scene_t* scene) {
    scene_release(scene->root);
    memory_free(scene->buffer);
    *scene = (shown_scene_t){0};
}

void
scene_viewer_request(const void* payload) {
    const live_open_t* request = payload;
    if (!scene_viewer_console_accept(request)) {
        scene_viewer_reply_refused(request->id, LIVE_NOT_VIEWING, request->scene);
        return;
    }
    shown_scene_t* candidate = &scenes[1U - shown_index];
    candidate->pack = request->pack;
    candidate->buffer = request->buffer;
    candidate->root =
        request->buffer == NULL ? scene_load(request->scene) : scene_load_from(&candidate->pack, request->scene);
    pending.id = request->id;
    pending.began = request->accepted_us;
    pending.status = live_candidate_camera(candidate->root, request->camera, &candidate->camera);
    (void)snprintf(pending.name, sizeof pending.name, "%s",
                   pending.status == LIVE_NO_CAMERA ? request->camera : request->scene);
    if (pending.status != LIVE_OK) {
        return;
    }
    scenes[shown_index].camera = camera_active();
    entity_set_enabled(scenes[shown_index].root, false);
    (void)camera_activate(candidate->camera);
    live_view_apply(&view, candidate->camera);
    scene_compose_require_complete(true);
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
    scene_compose_require_complete(false);
    shown_scene_t* candidate = &scenes[1U - shown_index];
    bool candidate_blank;
    if (pending.status == LIVE_OK && live_candidate_drawn(candidate->root, scene_composed(), &candidate_blank)) {
        if (candidate_blank) {
            draw_clear(RGB565BE(UI_BACKGROUND));
        }
        blank = candidate_blank;
        commit_frame();
        return;
    }
    live_status_t status = pending.status;
    if (status == LIVE_OK) {
        status = LIVE_LOAD;
        const shown_scene_t* previous = &scenes[shown_index];
        entity_set_enabled(previous->root, true);
        if (camera_activate(previous->camera)) {
            live_view_apply(&view, previous->camera);
        }
    }
    scene_failure_t why;
    const bool known = status == LIVE_LOAD && scene_failure(candidate->root, &why);
    release(candidate);
    scene_viewer_console_complete(generation);
    scene_viewer_reply_refused(pending.id, status, known ? why.what : pending.name);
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
    scene_viewer_console_visit(true);
    draw_clear(RGB565BE(UI_BACKGROUND));
    blank = true;
}

static void
leave(void) {
    scene_viewer_console_visit(false);
    scene_compose_require_complete(false);
    release(&scenes[0]);
    release(&scenes[1]);
    view = (live_view_t){0};
    generation = 0;
    if (pending.id != 0) {
        scene_viewer_reply_refused(pending.id, LIVE_NOT_VIEWING, pending.name);
    }
    pending.id = 0;
    (void)scene_set_take(previous_take);
}

#if CONFIG_LAUNCHER_DEVELOPMENT
static void
diagnostic_json(char* out, size_t capacity) {
    if (snprintf(out, capacity, "{\"generation\":%" PRIu32 "}", generation) < 0) {
        out[0] = '\0';
    }
}
#endif

static app_t app_live_viewer = {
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

APP_REGISTER(app_live_viewer);
