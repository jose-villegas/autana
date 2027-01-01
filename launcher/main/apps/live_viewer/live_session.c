/* live_session: checks order and keeps staging ownership until a frame post succeeds. */
#include "apps/live_viewer/live_session.h"

#include "core/memory.h"

void
live_session_visit(live_session_t* session, bool viewing) {
    memory_free(live_transfer_discard(&session->transfer));
    session->viewing = viewing;
    session->opening = 0;
    session->generation = 0;
    session->expired = 0;
    session->edits.count = 0;
}

void
live_session_expire(live_session_t* session, int64_t now) {
    const uint32_t id = session->transfer.id;
    void* buffer = live_transfer_expire(&session->transfer, now);
    if (buffer != NULL) {
        session->expired = id;
        memory_free(buffer);
    }
}

void
live_session_complete(live_session_t* session, uint32_t generation) {
    session->generation = generation;
    session->opening = 0;
}

bool
live_session_accept_open(const live_session_t* session, const live_open_t* open) {
    if (session->viewing && session->opening == open->id) {
        return true;
    }
    memory_free(open->buffer);
    return false;
}

static live_status_t
begin(live_session_t* session, const live_request_t* request, int64_t now) {
    if (session->transfer.id != 0 || session->opening != 0) {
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
    session->expired = 0;
    live_transfer_start(&session->transfer, request->id, offer->bytes, ram.block, ram.at, offer->digest, now);
    return LIVE_OK;
}

static live_status_t
post_open(live_session_t* session, live_open_t* open, int64_t now, const live_session_ports_t* ports) {
    open->accepted_us = now;
    if (session->opening != 0 || !ports->post(open)) {
        return LIVE_BUSY;
    }
    session->opening = open->id;
    return LIVE_OK;
}

static live_status_t
commit(live_session_t* session, live_open_t* open, int64_t now, const live_session_ports_t* ports) {
    if (session->transfer.checked.base == NULL) {
        return LIVE_STATE;
    }
    open->buffer = session->transfer.owner;
    open->pack = session->transfer.checked;
    const live_status_t posted = post_open(session, open, now, ports);
    if (posted == LIVE_OK) {
        (void)live_transfer_discard(&session->transfer);
    }
    return posted;
}

static live_status_t
check(live_transfer_t* transfer, int64_t now, const live_session_ports_t* ports) {
    uint8_t digest[LIVE_SCENE_DIGEST_BYTES] = {0};
    if (transfer->offset == transfer->size && transfer->checked.base == NULL) {
        ports->digest(transfer->bytes, transfer->size, digest);
    }
    return live_transfer_check(transfer, digest, now);
}

static live_status_t
transfer_command(live_session_t* session, live_request_t* request, int64_t now, uint32_t* next_offset,
                 const live_session_ports_t* ports) {
    live_transfer_t* transfer = &session->transfer;
    if (request->id != transfer->id) {
        return request->id == session->expired ? LIVE_TIMEOUT : LIVE_TRANSACTION;
    }
    live_status_t result = LIVE_OK;
    switch (request->op) {
        case LIVE_OP_BLOCK:
            result = live_transfer_block(transfer, request->block.offset, request->block.crc, request->block.text,
                                         request->block.length, now);
            *next_offset = transfer->offset;
            break;
        case LIVE_OP_CHECK: result = check(transfer, now, ports); break;
        case LIVE_OP_COMMIT: return commit(session, &request->open, now, ports);
        case LIVE_OP_ABORT: memory_free(live_transfer_discard(transfer)); break;
        default: return LIVE_SYNTAX;
    }
    if (result != LIVE_OK && result != LIVE_STATE) {
        memory_free(live_transfer_discard(transfer));
    }
    return result;
}

live_status_t
live_session_dispatch(live_session_t* session, live_request_t* request, int64_t now, uint32_t* next_offset,
                      const live_session_ports_t* ports) {
    if (!session->viewing) {
        return LIVE_NOT_VIEWING;
    }
    live_session_expire(session, now);
    switch (request->op) {
        case LIVE_OP_OPEN:
            return session->transfer.id == 0 ? post_open(session, &request->open, now, ports) : LIVE_BUSY;
        case LIVE_OP_BEGIN: return begin(session, request, now);
        case LIVE_OP_SET: return live_edits_post(&session->edits, &request->edit, session->generation);
        default: return transfer_command(session, request, now, next_offset, ports);
    }
}
