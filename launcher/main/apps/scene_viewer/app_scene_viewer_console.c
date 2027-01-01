/* app_scene_viewer_console: receives packs on the console task and hands checked bytes to the frame loop. */
#include "apps/scene_viewer/scene_viewer_device.h"

#ifdef ESP_PLATFORM

#include <inttypes.h>
#include <stdatomic.h>
#include <stdio.h>

#include "console/console.h"
#include "console/console_frame_request.h"
#include "core/memory.h"
#include "core/timing.h"
#include "freertos/semphr.h"
#include "scene/scene_format.h"
#include "sha/sha_parallel_engine.h"

#define LIVE_REPLY_BYTES    256
#define LIVE_BLOCK_LINE_MAX (LIVE_SCENE_BLOCK_TEXT + sizeof "LIVE BLOCK 4294967295 4294967295 ffffffff ")

static StaticSemaphore_t storage;
static SemaphoreHandle_t lock;
static atomic_uint transform_parse_us;

static struct {
    bool viewing, opening;
    uint32_t generation, expired;
    live_transfer_t transfer;
    live_edits_t edits;
} session;

CONSOLE_FRAME_SLOT(live_scene_open_slot, live_open_t, true, scene_viewer_request)

__attribute__((constructor)) static void
create_lock(void) {
    lock = xSemaphoreCreateMutexStatic(&storage);
}

static void
expire(int64_t now) {
    const uint32_t id = session.transfer.id;
    void* buffer = live_transfer_expire(&session.transfer, now);
    if (buffer != NULL) {
        session.expired = id;
        memory_free(buffer);
    }
}

void
scene_viewer_console_visit(bool viewing) {
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    session.viewing = viewing;
    session.opening = false;
    session.generation = 0;
    session.expired = 0;
    session.edits.count = 0;
    atomic_store(&transform_parse_us, 0);
    memory_free(live_transfer_discard(&session.transfer));
    (void)xSemaphoreGive(lock);
}

unsigned
scene_viewer_console_parse_us(void) {
    return atomic_load(&transform_parse_us);
}

void
scene_viewer_console_complete(uint32_t generation) {
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    session.generation = generation;
    session.opening = false;
    (void)xSemaphoreGive(lock);
}

bool
scene_viewer_console_take(live_edits_t* edits) {
    if (xSemaphoreTake(lock, 0) != pdTRUE) {
        return false;
    }
    expire(timing_now_us());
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
    char line[LIVE_REPLY_BYTES];
    live_wire_refusal(line, sizeof line, id, status, name);
    console_emit_line_bounded(line);
}

static live_status_t
begin(const live_request_t* request, int64_t now) {
    if (session.transfer.id != 0 || session.opening) {
        return LIVE_BUSY;
    }
    const live_offer_t* offer = &request->offer;
    const live_status_t admitted = live_transfer_offer(offer->apak, offer->scne, offer->bytes);
    if (admitted != LIVE_OK) {
        return admitted;
    }
    const memory_aligned_t ram = memory_alloc_aligned(offer->bytes, ASSET_PACK_BASE_ALIGN, MEMORY_PSRAM);
    if (ram.block == NULL) {
        return LIVE_MEMORY;
    }
    session.expired = 0;
    live_transfer_start(&session.transfer, request->id, offer->bytes, ram.block, ram.at, offer->digest, now);
    return LIVE_OK;
}

static live_status_t
post_open(live_open_t* open) {
    open->accepted_us = timing_now_us();
    if (session.opening || !console_frame_post(console_frame_slots(), &live_scene_open_slot, open)) {
        return LIVE_BUSY;
    }
    session.opening = true;
    return LIVE_OK;
}

static live_status_t
commit(live_open_t* open) {
    if (session.transfer.checked.base == NULL) {
        return LIVE_STATE;
    }
    open->buffer = session.transfer.owner;
    open->pack = session.transfer.checked;
    const live_status_t posted = post_open(open);
    if (posted == LIVE_OK) {
        (void)live_transfer_discard(&session.transfer);
    }
    return posted;
}

static live_status_t
check(int64_t now) {
    live_transfer_t* transfer = &session.transfer;
    uint8_t digest[LIVE_SCENE_DIGEST_BYTES] = {0};
    if (transfer->offset == transfer->size && transfer->checked.base == NULL) {
        esp_sha(SHA2_256, transfer->bytes, transfer->size, digest);
    }
    return live_transfer_check(transfer, digest, now);
}

static live_status_t
transfer_command(live_request_t* request, int64_t now, uint32_t* next_offset) {
    if (request->id != session.transfer.id) {
        return request->id == session.expired ? LIVE_TIMEOUT : LIVE_TRANSACTION;
    }
    live_status_t result = LIVE_OK;
    switch (request->op) {
        case LIVE_OP_BLOCK:
            result = live_transfer_block(&session.transfer, request->block.offset, request->block.crc,
                                         request->block.text, request->block.length, now);
            *next_offset = session.transfer.offset;
            break;
        case LIVE_OP_CHECK: result = check(now); break;
        case LIVE_OP_COMMIT: return commit(&request->open);
        case LIVE_OP_ABORT: memory_free(live_transfer_discard(&session.transfer)); break;
        default: return LIVE_SYNTAX;
    }
    if (result != LIVE_OK && result != LIVE_STATE) {
        memory_free(live_transfer_discard(&session.transfer));
    }
    return result;
}

static live_status_t
dispatch(live_request_t* request, uint32_t* next_offset) {
    if (!session.viewing) {
        return LIVE_NOT_VIEWING;
    }
    const int64_t now = timing_now_us();
    expire(now);
    switch (request->op) {
        case LIVE_OP_OPEN: return session.transfer.id == 0 ? post_open(&request->open) : LIVE_BUSY;
        case LIVE_OP_BEGIN: return begin(request, now);
        case LIVE_OP_SET: return live_edits_post(&session.edits, &request->edit, session.generation);
        default: return transfer_command(request, now, next_offset);
    }
}

static void
reply_status(console_reply_fn reply) {
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    const bool viewing = session.viewing;
    const uint32_t generation = session.generation;
    (void)xSemaphoreGive(lock);
    char line[96];
    (void)snprintf(line, sizeof line, "LIVE_STATUS %u %u %u %u %d %" PRIu32, LIVE_SCENE_PROTOCOL, ASSET_PACK_VERSION,
                   SCENE_ASSET_VERSION, LIVE_SCENE_PACK_MAX, viewing, generation);
    reply(line);
}

static void
reply_result(const live_request_t* request, live_status_t result, uint32_t next_offset, console_reply_fn reply) {
    char line[LIVE_REPLY_BYTES];
    if (result != LIVE_OK) {
        const char* name = NULL;
        if (request->op == LIVE_OP_SET) {
            name = request->edit.name;
        } else if (request->op == LIVE_OP_OPEN || request->op == LIVE_OP_COMMIT) {
            name = request->open.scene;
        }
        live_wire_refusal(line, sizeof line, request->id, result, name);
        reply(line);
        return;
    }
    if (request->op == LIVE_OP_BLOCK) {
        (void)snprintf(line, sizeof line, "LIVE_ACK %" PRIu32 " %" PRIu32, request->id, next_offset);
        reply(line);
        return;
    }
    static const char* const ack[] = {
        [LIVE_OP_BEGIN] = "LIVE_BEGUN", [LIVE_OP_CHECK] = "LIVE_CHECKED", [LIVE_OP_ABORT] = "LIVE_ABORTED"};
    if (request->op < sizeof ack / sizeof *ack && ack[request->op] != NULL) {
        (void)snprintf(line, sizeof line, "%s %" PRIu32, ack[request->op], request->id);
        reply(line);
    }
}

static void
console_verb_live(const char* args, console_reply_fn reply) {
    live_request_t request;
    const int64_t began = timing_now_us();
    if (!live_wire_request(args, &request)) {
        char line[64];
        live_wire_refusal(line, sizeof line, request.id, LIVE_SYNTAX, NULL);
        reply(line);
        return;
    }
    if (request.op == LIVE_OP_SET && request.edit.field == LIVE_TRANSFORM) {
        atomic_store(&transform_parse_us, (unsigned)(timing_now_us() - began));
    }
    if (request.op == LIVE_OP_STATUS) {
        reply_status(reply);
        return;
    }
    uint32_t next_offset = 0;
    (void)xSemaphoreTake(lock, portMAX_DELAY);
    const live_status_t result = dispatch(&request, &next_offset);
    (void)xSemaphoreGive(lock);
    reply_result(&request, result, next_offset, reply);
}

CONSOLE_VERB_LONG(live, LIVE_BLOCK_LINE_MAX - sizeof "LIVE ", LIVE_BLOCK_LINE_MAX, console_verb_live)

#endif
