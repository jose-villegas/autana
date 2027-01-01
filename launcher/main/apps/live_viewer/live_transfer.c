/* live_transfer: assembles and checks one development scene pack. */
#include "apps/live_viewer/live_scene.h"

#include <string.h>

#include "console/console_base64.h"
#include "hash/crc32.h"
#include "scene/scene_format.h"

live_status_t
live_transfer_offer(uint32_t apak, uint32_t scne, uint32_t size) {
    if (apak != ASSET_PACK_VERSION || scne != SCENE_ASSET_VERSION) {
        return LIVE_VERSION;
    }
    return size >= ASSET_PACK_HEADER_SIZE && size <= LIVE_SCENE_PACK_MAX ? LIVE_OK : LIVE_SIZE;
}

void
live_transfer_start(live_transfer_t* transfer, uint32_t id, uint32_t size, void* owner, uint8_t* bytes,
                    const uint8_t digest[LIVE_SCENE_DIGEST_BYTES], int64_t now) {
    *transfer = (live_transfer_t){
        .id = id, .size = size, .owner = owner, .bytes = bytes, .deadline = now + LIVE_SCENE_TIMEOUT_US};
    memcpy(transfer->digest, digest, sizeof transfer->digest);
}

live_status_t
live_transfer_block(live_transfer_t* transfer, uint32_t offset, uint32_t crc, const char* text, size_t length,
                    int64_t now) {
    if (transfer->bytes == NULL || transfer->checked.base != NULL) {
        return LIVE_STATE;
    }
    if (offset != transfer->offset || offset == transfer->size) {
        return LIVE_OFFSET;
    }
    const uint32_t left = transfer->size - offset;
    const uint32_t block = left < LIVE_SCENE_BLOCK_BYTES ? left : LIVE_SCENE_BLOCK_BYTES;
    uint8_t* dest = transfer->bytes + offset;
    if (!console_base64_decode(dest, block, text, length)) {
        return LIVE_BLOCK;
    }
    if (crc32_update(0, dest, block) != crc) {
        return LIVE_CRC;
    }
    transfer->offset += block;
    transfer->deadline = now + LIVE_SCENE_TIMEOUT_US;
    return LIVE_OK;
}

live_status_t
live_transfer_check(live_transfer_t* transfer, const uint8_t digest[LIVE_SCENE_DIGEST_BYTES], int64_t now) {
    if (transfer->bytes == NULL || transfer->checked.base != NULL) {
        return LIVE_STATE;
    }
    if (transfer->offset != transfer->size) {
        return LIVE_INCOMPLETE;
    }
    if (memcmp(transfer->digest, digest, sizeof transfer->digest) != 0) {
        return LIVE_DIGEST;
    }
    asset_pack_t pack;
    if (asset_pack_open(&pack, transfer->bytes, transfer->size) != ASSET_OK || pack.size != transfer->size) {
        return LIVE_PACK;
    }
    transfer->checked = pack;
    transfer->deadline = now + LIVE_SCENE_TIMEOUT_US;
    return LIVE_OK;
}

void*
live_transfer_discard(live_transfer_t* transfer) {
    void* owner = transfer->owner;
    *transfer = (live_transfer_t){0};
    return owner;
}

void*
live_transfer_expire(live_transfer_t* transfer, int64_t now) {
    return transfer->owner != NULL && now >= transfer->deadline ? live_transfer_discard(transfer) : NULL;
}
