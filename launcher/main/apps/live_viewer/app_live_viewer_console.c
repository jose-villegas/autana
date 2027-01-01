/* app_live_viewer_console: receives packs on the console task and hands checked bytes to the frame loop. */
#include "apps/live_viewer/scene_viewer_device.h"

#ifdef ESP_PLATFORM

#include <inttypes.h>
#include <stdio.h>

#include "apps/live_viewer/live_session.h"
#include "console/console.h"
#include "console/console_frame_request.h"
#include "core/timing.h"
#include "freertos/semphr.h"
#include "scene/scene_format.h"
#include "sha/sha_parallel_engine.h"

#define LIVE_BLOCK_LINE_MAX (LIVE_SCENE_BLOCK_TEXT + sizeof "LIVE BLOCK 4294967295 4294967295 ffffffff ")

static StaticSemaphore_t storage;
static SemaphoreHandle_t lock;
static live_session_t session;

CONSOLE_FRAME_SLOT(live_scene_open_slot, live_open_t, true, scene_viewer_request)

__attribute__((constructor)) static void
create_lock(void) {
    lock = xSemaphoreCreateMutexStatic(&storage);
}

void
scene_viewer_console_visit(bool viewing) {
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    live_session_visit(&session, viewing);
    (void)xSemaphoreGive(lock);
}

void
scene_viewer_console_complete(uint32_t generation) {
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    live_session_complete(&session, generation);
    (void)xSemaphoreGive(lock);
}

bool
scene_viewer_console_accept(const live_open_t* open) {
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    const bool accepted = live_session_accept_open(&session, open);
    (void)xSemaphoreGive(lock);
    return accepted;
}

bool
scene_viewer_console_take(live_edits_t* edits) {
    if (xSemaphoreTake(lock, 0) != pdTRUE) {
        return false;
    }
    live_session_expire(&session, timing_now_us());
    const bool any = session.edits.count != 0;
    if (any) {
        *edits = session.edits;
        session.edits.count = 0;
    }
    (void)xSemaphoreGive(lock);
    return any;
}

void
scene_viewer_reply_refused(uint32_t id, live_status_t status, const char* name) {
    char line[CONSOLE_SHORT_LINE_BYTES];
    live_wire_refusal(line, sizeof line, id, status, name);
    console_emit_line_bounded(line);
}

static bool
post(const live_open_t* open) {
    return console_frame_post(console_frame_slots(), &live_scene_open_slot, open);
}

static void
digest(const uint8_t* bytes, size_t size, uint8_t* out) {
    esp_sha(SHA2_256, bytes, size, out);
}

static void
reply_status(void) {
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    const bool viewing = session.viewing;
    const uint32_t generation = session.generation;
    (void)xSemaphoreGive(lock);
    char line[96];
    (void)snprintf(line, sizeof line, "LIVE_STATUS %u %u %u %u %d %" PRIu32 " %u", LIVE_SCENE_PROTOCOL,
                   ASSET_PACK_VERSION, SCENE_ASSET_VERSION, LIVE_SCENE_PACK_MAX, viewing, generation,
                   LIVE_SCENE_BLOCK_BYTES);
    console_emit_line_bounded(line);
}

static void
reply_result(const live_request_t* request, live_status_t result, uint32_t next_offset) {
    if (result != LIVE_OK) {
        const char* name = NULL;
        if (request->op == LIVE_OP_SET) {
            name = request->edit.name;
        } else if (request->op == LIVE_OP_OPEN || request->op == LIVE_OP_COMMIT) {
            name = request->open.scene;
        }
        scene_viewer_reply_refused(request->id, result, name);
        return;
    }
    char line[64];
    if (request->op == LIVE_OP_BLOCK) {
        (void)snprintf(line, sizeof line, "LIVE_ACK %" PRIu32 " %" PRIu32, request->id, next_offset);
        console_emit_line_bounded(line);
        return;
    }
    static const char* const ack[] = {
        [LIVE_OP_BEGIN] = "LIVE_BEGUN", [LIVE_OP_CHECK] = "LIVE_CHECKED", [LIVE_OP_ABORT] = "LIVE_ABORTED"};
    if (request->op < sizeof ack / sizeof *ack && ack[request->op] != NULL) {
        (void)snprintf(line, sizeof line, "%s %" PRIu32, ack[request->op], request->id);
        console_emit_line_bounded(line);
    }
}

static void
console_verb_live(const char* args, console_reply_fn reply) {
    (void)reply;
    live_request_t request;
    if (!live_wire_request(args, &request)) {
        scene_viewer_reply_refused(request.id, LIVE_SYNTAX, NULL);
        return;
    }
    if (request.op == LIVE_OP_STATUS) {
        reply_status();
        return;
    }
    static const live_session_ports_t ports = {.post = post, .digest = digest};
    uint32_t next_offset = 0;
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    const live_status_t result = live_session_dispatch(&session, &request, timing_now_us(), &next_offset, &ports);
    (void)xSemaphoreGive(lock);
    reply_result(&request, result, next_offset);
}

CONSOLE_VERB_LONG(live, LIVE_BLOCK_LINE_MAX - sizeof "LIVE ", LIVE_BLOCK_LINE_MAX, console_verb_live)

#endif
