/* director: resolves role bindings and samples each entity's timeline on its millisecond clock. */
#include "scene/director/director.h"

#include <string.h>

#include "scene/scene_internal.h"

static scene_row_t
find_child(const scene_asset_t* asset, scene_row_t parent, const char* child, size_t length) {
    const name_hash_t name = name_hash_n(child, length);
    for (int e = parent + 1; e < asset->entity_count; e++) {
        if (asset->parents[e] == parent && asset->names[e].hash == name && strlen(asset->names[e].name) == length
            && memcmp(asset->names[e].name, child, length) == 0) {
            return (scene_row_t)e;
        }
    }
    return SCENE_ROW_NONE;
}

scene_row_t
scene_director_target(const scene_asset_t* asset, const scene_asset_director_t* director, const char* path) {
    const char* slash = strchr(path, '/');
    const name_hash_t role = slash == NULL ? name_hash(path) : name_hash_n(path, slash - path);
    const scene_asset_director_binding_t* bindings = asset->director_bindings + director->binding_first;
    scene_row_t parent = SCENE_ROW_NONE;
    for (int b = 0; b < director->binding_count; b++) {
        if (bindings[b].track == role) {
            parent = bindings[b].entity;
            break;
        }
    }
    while (parent != SCENE_ROW_NONE && slash != NULL) {
        const char* child = slash + 1;
        slash = strchr(child, '/');
        const size_t length = slash == NULL ? strlen(child) : (size_t)(slash - child);
        if (length == 0) {
            return SCENE_ROW_NONE;
        }
        parent = find_child(asset, parent, child, length);
    }
    return parent;
}

static scene_director_t*
director_find(entity_t entity, scene_t** owner) {
    scene_row_t row;
    scene_t* scene = scene_entity_row(entity, &row);
    if (scene != NULL) {
        for (int d = 0; d < scene->asset.director_count; d++) {
            if (scene->asset.directors[d].entity == row) {
                *owner = scene;
                return &scene->directors[d];
            }
        }
    }
    return NULL;
}

static void
director_camera_cut(const scene_t* scene, const scene_director_t* director) {
    const anim_bound_t* fields = scene->director_fields + director->field_first;
    for (int i = 0; i < director->field_count; i++) {
        if (scene_draw_camera_cut(scene, (scene_row_t)(fields[i].dirty - scene->flags))) {
            return;
        }
    }
}

static void
director_step(scene_t* scene, scene_director_t* director, uint32_t dt_ms) {
    anim_playhead_t* clock = &director->clock;
    const anim_clip_t* clip = &director->tracks->clip;
    const bool wrapped = anim_playhead_advance(clock, clip, dt_ms);
    const uint32_t now = clock->t_ms;
    if (director->dirty || now != director->applied_ms) {
        scene_animation_apply_fields(scene, scene->director_fields + director->field_first, director->field_count,
                                     clock, clip);
        director->dirty = false;
        director->applied_ms = now;
    }
    if (wrapped) {
        director_camera_cut(scene, director);
    }
}

void
scene_director_step(scene_t* scene, uint32_t dt_ms) {
    for (int d = 0; d < scene->asset.director_count; d++) {
        director_step(scene, &scene->directors[d], dt_ms);
    }
}

scene_failure_t
scene_director_bind(scene_t* scene) {
    const scene_asset_t* asset = &scene->asset;
    const scene_anim_targets_t targets = scene_anim_targets(asset, scene, 0);
    if (targets.block == NULL) {
        return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, scene->root->id);
    }
    scene_failure_t failure = scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
    for (int d = 0; d < asset->director_count && failure.status == SCENE_OK; d++) {
        scene_director_t* director = &scene->directors[d];
        const scene_asset_director_t* row = &asset->directors[d];
        director->entity = scene_row_entity(scene, row->entity);
        for (int i = 0; i < director->field_count; i++) {
            anim_binding_t binding;
            (void)anim_tracks_binding_at(director->tracks, i, &binding);
            const scene_row_t entity = scene_director_target(asset, row, binding.path);
            if (entity == SCENE_ROW_NONE) {
                failure = scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_FORMAT, row->clip);
                break;
            }
            const anim_target_t* target = &targets.targets[entity];
            const anim_bind_status_t status =
                anim_bind_field(&binding, target->components, target->component_count, target->dirty, target->dirty_bit,
                                &scene->director_fields[director->field_first + i]);
            if (status != ANIM_BIND_OK) {
                failure = scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_FORMAT, row->clip);
                break;
            }
        }
        director->dirty = true;
    }
    memory_free(targets.block);
    if (failure.status == SCENE_OK) {
        scene_director_step(scene, 0);
    }
    return failure;
}

void
director_play(entity_t entity) {
    scene_t* scene;
    scene_director_t* director = director_find(entity, &scene);
    if (director != NULL) {
        director->clock.paused = false;
    }
}

void
director_pause(entity_t entity) {
    scene_t* scene;
    scene_director_t* director = director_find(entity, &scene);
    if (director != NULL) {
        director->clock.paused = true;
    }
}

bool
director_playing(entity_t entity) {
    scene_t* scene;
    const scene_director_t* director = director_find(entity, &scene);
    return director != NULL && !director->clock.paused;
}

void
director_seek(entity_t entity, uint32_t t_ms) {
    scene_t* scene;
    scene_director_t* director = director_find(entity, &scene);
    if (director == NULL) {
        return;
    }
    anim_playhead_seek(&director->clock, &director->tracks->clip, t_ms);
    director->dirty = true;
    director_step(scene, director, 0);
    scene_skins_settle(scene);
    scene_animation_repose(scene, 0);
    director_camera_cut(scene, director);
}

uint32_t
director_time_ms(entity_t entity) {
    scene_t* scene;
    const scene_director_t* director = director_find(entity, &scene);
    return director == NULL ? 0 : director->clock.t_ms;
}

uint32_t
director_duration_ms(entity_t entity) {
    scene_t* scene;
    const scene_director_t* director = director_find(entity, &scene);
    return director == NULL ? 0 : director->tracks->clip.duration_ms;
}
