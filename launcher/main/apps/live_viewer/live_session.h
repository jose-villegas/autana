/* live_session: one viewer visit's offers, frame requests and pending edits. */
#pragma once

#include "apps/live_viewer/live_wire.h"

typedef struct {
    bool viewing;
    uint32_t generation, expired, opening;
    live_transfer_t transfer;
    live_edits_t edits;
} live_session_t;

typedef struct {
    /* A successful post owns the request's buffer, even if its visit ends before the frame takes it. */
    bool (*post)(const live_open_t* open);
    void (*digest)(const uint8_t* bytes, size_t size, uint8_t* out);
} live_session_ports_t;

void live_session_visit(live_session_t* session, bool viewing);
void live_session_expire(live_session_t* session, int64_t now);
void live_session_complete(live_session_t* session, uint32_t generation);
/* A stale post is freed here. An accepted post belongs to the caller. */
bool live_session_accept_open(const live_session_t* session, const live_open_t* open);
live_status_t live_session_dispatch(live_session_t* session, live_request_t* request, int64_t now,
                                    uint32_t* next_offset, const live_session_ports_t* ports);
