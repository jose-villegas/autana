/* director_edit: an editor's tracks bound in place of a director's clip. */
#include "director_edit.h"

#include <stdint.h>
#include <string.h>

#include "anim/anim_tracks.h"
#include "anim/anim_tracks_format.h"
#include "collections/mem.h"
#include "scene/director/director.h"
#include "scene/scene_internal.h"

/* Where director_set_tracks' storage keeps the tracks, block times and clip slots. */
typedef struct {
    size_t tracks, times, slots, end;
} edit_layout_t;

static edit_layout_t
layout_for(const scene_director_blocks_t* blocks) {
    edit_layout_t layout = {0};
    SCENE_STORAGE_RESERVE(layout, layout.end, tracks, anim_tracks_t, 1);
    SCENE_STORAGE_RESERVE(layout, layout.end, times, uint32_t, blocks->time_keys);
    SCENE_STORAGE_RESERVE(layout, layout.end, slots, uint8_t, blocks->clip_keys);
    return layout;
}

static bool
same_binding(const anim_tracks_t* a, const anim_tracks_t* b, int index) {
    anim_binding_t x, y;
    (void)anim_tracks_binding_at(a, index, &x);
    (void)anim_tracks_binding_at(b, index, &y);
    return x.path_hash == y.path_hash && x.component == y.component && x.field_hash == y.field_hash && x.type == y.type;
}

/* `entry` opened as tracks of `director`'s shape, with the block storage it needs; refused naming why. */
static scene_failure_t
open_edit(const scene_t* scene, const scene_director_t* director, asset_view_t entry, anim_tracks_t* tracks,
          scene_director_blocks_t* blocks) {
    const scene_asset_director_t* row = &scene->asset.directors[director - scene->directors];
    const asset_status_t status = anim_tracks_open(entry, tracks);
    if (status != ASSET_OK || tracks->root != ANIM_ROOT_SCENE) {
        return scene_failure_make(SCENE_ERR_ASSET, status == ASSET_OK ? ASSET_ERR_FORMAT : status, row->clip);
    }
    if (tracks->count != director->tracks->count) {
        return scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_FORMAT, row->clip);
    }
    for (int i = 0; i < tracks->count; i++) {
        if (!same_binding(tracks, director->tracks, i)) {
            anim_binding_t binding;
            (void)anim_tracks_binding_at(tracks, i, &binding);
            return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
        }
    }
    *blocks = (scene_director_blocks_t){0}; /* the check counts into it */
    return scene_director_check_blocks(&scene->asset, row, tracks, blocks);
}

static scene_director_t*
find(entity_t entity, scene_t** scene, scene_failure_t* why) {
    scene_director_t* director = scene_director_find(entity, scene);
    if (director == NULL) {
        *why = scene_failure_make(SCENE_ERR_UNKNOWN, ASSET_OK, "director");
    }
    return director;
}

size_t
director_tracks_bytes(entity_t entity, asset_view_t entry, scene_failure_t* why) {
    scene_t* scene;
    const scene_director_t* director = find(entity, &scene, why);
    if (director == NULL) {
        return 0;
    }
    anim_tracks_t tracks;
    scene_director_blocks_t blocks;
    *why = open_edit(scene, director, entry, &tracks, &blocks);
    return why->status == SCENE_OK ? layout_for(&blocks).end : 0;
}

/* Binds every director again from its tracks, restoring them all as they were when it fails. Binding counts
 * fields and enabled tracks up from zero (bind_director in director.c), while an animator keeps the driver slot
 * its first binding gave it. Once open_edit has passed, only the bind's own scratch allocation can fail, before
 * it writes any binding, so the snapshot of the directors is the whole state to restore. */
static scene_failure_t
rebind(scene_t* scene) {
    const size_t bytes = sizeof(scene_director_t) * (size_t)scene->asset.director_count;
    scene_director_t* before = scene_allocate(bytes, MEMORY_APP);
    if (before == NULL) {
        return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, "director");
    }
    memcpy(before, scene->directors, bytes);
    for (int d = 0; d < scene->asset.director_count; d++) {
        scene->directors[d].field_count = 0;
        scene->directors[d].enabled_count = 0;
    }
    const scene_failure_t failure = scene_director_bind(scene);
    if (failure.status != SCENE_OK) {
        memcpy(scene->directors, before, bytes);
    }
    memory_free(before);
    return failure;
}

bool
director_set_tracks(entity_t entity, asset_view_t entry, void* storage, size_t bytes, scene_failure_t* why) {
    scene_t* scene;
    scene_director_t* director = find(entity, &scene, why);
    if (director == NULL) {
        return false;
    }
    anim_tracks_t tracks;
    scene_director_blocks_t blocks;
    *why = open_edit(scene, director, entry, &tracks, &blocks);
    if (why->status != SCENE_OK) {
        return false;
    }
    const edit_layout_t layout = layout_for(&blocks);
    if (storage == NULL || bytes < layout.end || (uintptr_t)storage % _Alignof(anim_tracks_t) != 0) {
        *why = scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, scene->asset.directors[director - scene->directors].clip);
        return false;
    }
    uint8_t* block = storage;
    const scene_director_t before = *director;
    anim_tracks_t* kept = (anim_tracks_t*)(void*)(block + layout.tracks);
    *kept = tracks;
    director->tracks = kept;
    director->times_ms = (uint32_t*)(void*)(block + layout.times);
    director->slots = block + layout.slots;
    *why = rebind(scene);
    if (why->status != SCENE_OK) {
        *director = before;
        return false;
    }
    director_seek(entity, director_time_ms(entity));
    return true;
}
