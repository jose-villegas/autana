/* live_scene: the development viewer's wire limits, transfer state and pending edits. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "asset/asset_pack.h"
#include "math/linear/transformf.h"
#include "scene/entity/entity.h"

#define LIVE_SCENE_PROTOCOL     1U
#define LIVE_SCENE_PACK_MAX     (96U * 1024U)
#define LIVE_SCENE_BLOCK_BYTES  1024U
#define LIVE_SCENE_BLOCK_TEXT   (((LIVE_SCENE_BLOCK_BYTES + 2U) / 3U) * 4U)
#define LIVE_SCENE_DIGEST_BYTES 32U
#define LIVE_SCENE_TIMEOUT_US   INT64_C(5000000)
#define LIVE_SCENE_EDITS_MAX    8U
#define LIVE_SCENE_FLASH_ID_MAX (2U * ASSET_NAME_MAX)

typedef enum {
    LIVE_OK,
    LIVE_SYNTAX,
    LIVE_VERSION,
    LIVE_NOT_VIEWING,
    LIVE_BUSY,
    LIVE_SIZE,
    LIVE_MEMORY,
    LIVE_TRANSACTION,
    LIVE_STATE,
    LIVE_OFFSET,
    LIVE_BLOCK,
    LIVE_CRC,
    LIVE_INCOMPLETE,
    LIVE_DIGEST,
    LIVE_PACK,
    LIVE_TIMEOUT,
    LIVE_LOAD,
    LIVE_NO_CAMERA,
    LIVE_GENERATION,
    LIVE_NO_ENTITY,
    LIVE_DRIVEN,
    LIVE_VALUE
} live_status_t;

typedef struct {
    void* owner;
    uint8_t* bytes;
    asset_pack_t checked;
    uint32_t id, size, offset;
    int64_t deadline;
    uint8_t digest[LIVE_SCENE_DIGEST_BYTES];
} live_transfer_t;

live_status_t live_transfer_offer(uint32_t apak, uint32_t scne, uint32_t size);
void live_transfer_start(live_transfer_t* transfer, uint32_t id, uint32_t size, void* owner, uint8_t* bytes,
                         const uint8_t digest[LIVE_SCENE_DIGEST_BYTES], int64_t now);
live_status_t live_transfer_block(live_transfer_t* transfer, uint32_t offset, uint32_t crc, const char* text,
                                  size_t length, int64_t now);
live_status_t live_transfer_check(live_transfer_t* transfer, const uint8_t digest[LIVE_SCENE_DIGEST_BYTES],
                                  int64_t now);
void* live_transfer_discard(live_transfer_t* transfer);
void* live_transfer_expire(live_transfer_t* transfer, int64_t now);

typedef enum { LIVE_TRANSFORM, LIVE_CAMERA, LIVE_VIEW, LIVE_ENABLED } live_field_t;

typedef struct {
    uint32_t generation, seq;
    live_field_t field;
    char name[ASSET_NAME_MAX];
    transformf_t pose;
    float half_fov, near_z;
    bool has_projection, enabled;
} live_edit_t;

typedef struct {
    live_edit_t edit[LIVE_SCENE_EDITS_MAX];
    size_t count;
} live_edits_t;

live_status_t live_edits_post(live_edits_t* pending, const live_edit_t* edit, uint32_t generation);

typedef struct {
    bool active;
    transformf_t pose;
    float half_fov, near_z;
} live_view_t;

entity_t live_named_camera(entity_t root, const char* name);
live_status_t live_candidate_camera(entity_t root, const char* name, entity_t* camera);
bool live_candidate_drawn(entity_t root, bool composed, bool* blank);
live_status_t live_edit_apply(entity_t root, const live_edit_t* edit, live_view_t* view);
void live_view_apply(const live_view_t* view, entity_t camera);
