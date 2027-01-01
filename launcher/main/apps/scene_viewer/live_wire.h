/* live_wire: the development scene console's line grammar and replies. */
#pragma once

#include "apps/scene_viewer/live_scene.h"

typedef enum {
    LIVE_OP_STATUS,
    LIVE_OP_OPEN,
    LIVE_OP_BEGIN,
    LIVE_OP_BLOCK,
    LIVE_OP_CHECK,
    LIVE_OP_COMMIT,
    LIVE_OP_ABORT,
    LIVE_OP_SET
} live_operation_t;

typedef struct {
    uint32_t apak, scne, bytes;
    uint8_t digest[LIVE_SCENE_DIGEST_BYTES];
} live_offer_t;

typedef struct {
    uint32_t id;
    int64_t accepted_us;
    void* buffer;
    asset_pack_t pack;
    char scene[LIVE_SCENE_FLASH_ID_MAX], camera[ASSET_NAME_MAX];
} live_open_t;

typedef struct {
    live_operation_t op;
    uint32_t id;

    union {
        live_offer_t offer;

        struct {
            uint32_t offset, crc;
            const char* text;
            size_t length;
        } block;

        live_open_t open;
        live_edit_t edit;
    };
} live_request_t;

bool live_wire_request(const char* args, live_request_t* request);
void live_wire_refusal(char* out, size_t capacity, uint32_t id, live_status_t status, const char* name);
