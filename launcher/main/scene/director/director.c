/* director: resolves role bindings and samples each entity's timeline on its millisecond clock. */
#include "scene/director/director.h"

#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "math/scalar/units.h"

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

static name_hash_t
block_field_hash(int field) {
    return name_hash(ANIMATOR_FIELDS.fields[field].name);
}

static bool
block_clip_track(const anim_tracks_t* tracks, const anim_binding_t* control, anim_track_t* starts) {
    for (int i = 0; i < tracks->count; i++) {
        anim_binding_t binding;
        (void)anim_tracks_binding_at(tracks, i, &binding);
        if (binding.component == ANIM_COMPONENT_ANIMATOR && binding.type == ANIM_VALUE_NAME
            && binding.path_hash == control->path_hash && strcmp(binding.path, control->path) == 0) {
            *starts = binding.curve;
            return true;
        }
    }
    return false;
}

static uint8_t
block_clip_slot(const scene_asset_t* asset, const scene_asset_animator_t* animator, name_hash_t hash) {
    const int count = animator == NULL ? 0 : animator->clip_count;
    uint8_t slot = ANIM_LAYER_CLIP_NONE;
    for (int c = 0; c < count; c++) {
        const char* name = asset->clips[animator->first_clip + c];
        if (name_hash(name) == hash) {
            if (slot == ANIM_LAYER_CLIP_NONE) {
                slot = (uint8_t)c;
            } else if (strcmp(name, asset->clips[animator->first_clip + slot]) != 0) {
                slot = ANIM_LAYER_CLIP_NONE;
                break;
            }
        }
    }
    return slot;
}

static scene_failure_t
resolve_block_slots(const scene_asset_t* asset, scene_row_t entity, const anim_binding_t* binding, uint8_t* slots) {
    const scene_asset_animator_t* animator = NULL;
    for (int i = 0; i < asset->animator_count; i++) {
        if (asset->animators[i].entity == entity) {
            animator = &asset->animators[i];
            break;
        }
    }
    const anim_track_t* curve = &binding->curve;
    const char* entity_name = asset->names[entity].name;
    for (int key = 0; key < curve->count; key++) {
        name_hash_t hash;
        (void)anim_name_decode(curve->values + (key * ANIM_NAME_WIDTH), &hash);
        const uint8_t slot = block_clip_slot(asset, animator, hash);
        if (slot == ANIM_LAYER_CLIP_NONE) {
            scene_failure_t failure = scene_binding_failure(ASSET_ERR_FORMAT, binding);
            const size_t used = strlen(failure.what);
            (void)snprintf(failure.what + used, sizeof failure.what - used, "[%08" PRIx32 "]", hash);
            return failure;
        }
        if (slots != NULL) {
            slots[key] = slot;
        }
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, entity_name);
}

static bool
block_controls_fit(const anim_tracks_t* tracks, const anim_binding_t* binding, bool is_blend) {
    anim_track_t starts;
    if (!block_clip_track(tracks, binding, &starts)) {
        return false;
    }
    const anim_track_t* curve = &binding->curve;
    uint32_t rate;
    for (int key = 0; key < curve->count; key++) {
        const float value = curve->values[key];
        if (!is_blend ? !anim_playhead_speed_q16(value, &rate)
                      : !(value >= 0.0F && value <= (float)ANIMATOR_BLEND_MS_MAX)) {
            return false;
        }
    }
    return true;
}

static float
block_time_ms(float seconds) {
    return roundf(seconds * (float)MATH_MS_PER_S);
}

static bool
block_blends_fit(const anim_track_t* blocks, const anim_track_t* blends, uint32_t end) {
    int blend = -1;
    for (int key = 0; key < blocks->count; key++) {
        const uint32_t start = (uint32_t)block_time_ms(blocks->times[key]);
        while (blend + 1 < blends->count && (uint32_t)block_time_ms(blends->times[blend + 1]) <= start) {
            blend++;
        }
        const uint32_t length = blend < 0 ? 0 : (uint32_t)blends->values[blend];
        if ((key == 0 && length != 0) || length > end - start) {
            return false;
        }
    }
    return true;
}

static scene_failure_t
validate_block_blends(const anim_tracks_t* tracks, const char* clip) {
    for (int i = 0; i < tracks->count; i++) {
        anim_binding_t binding;
        (void)anim_tracks_binding_at(tracks, i, &binding);
        if (binding.component != ANIM_COMPONENT_ANIMATOR) {
            continue;
        }
        if (binding.field_hash == block_field_hash(ANIMATOR_FIELD_BLEND_MS)) {
            anim_track_t starts;
            if (!block_clip_track(tracks, &binding, &starts)
                || !block_blends_fit(&starts, &binding.curve, tracks->clip.duration_ms)) {
                return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
            }
        }
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, clip);
}

static bool
block_times_fit(const anim_track_t* curve, uint32_t end, bool is_clip, bool is_blend) {
    uint32_t previous = 0;
    for (int key = 0; key < curve->count; key++) {
        const float seconds = curve->times[key];
        const float rounded = block_time_ms(seconds);
        if (seconds < 0.0F || rounded >= (float)ANIM_TRACKS_DURATION_MAX) {
            return false;
        }
        const uint32_t ms = (uint32_t)rounded;
        if (ms > end || (is_clip && ms == end) || (!is_blend && key > 0 && ms == previous)) {
            return false;
        }
        previous = ms;
    }
    return true;
}

scene_failure_t
scene_director_check_blocks(const scene_asset_t* asset, const scene_asset_director_t* director,
                            const anim_tracks_t* tracks, scene_director_blocks_t* blocks) {
    const uint32_t end = tracks->clip.duration_ms;
    for (int i = 0; i < tracks->count; i++) {
        anim_binding_t binding;
        (void)anim_tracks_binding_at(tracks, i, &binding);
        const int component = scene_component_index(binding.component);
        if (!scene_component_block(component)) {
            continue;
        }
        const bool enabled = component == SCENE_COMPONENT_ENTY;
        blocks->enabled_tracks += enabled;
        const bool is_clip = binding.type == ANIM_VALUE_NAME;
        const bool is_blend = !enabled && binding.field_hash == block_field_hash(ANIMATOR_FIELD_BLEND_MS);
        blocks->field_count++;
        blocks->time_keys += binding.curve.count;
        if (is_clip) {
            blocks->drivers++;
            blocks->clip_keys += binding.curve.count;
            const scene_row_t entity = scene_director_target(asset, director, binding.path);
            const scene_failure_t result = resolve_block_slots(asset, entity, &binding, NULL);
            if (result.status != SCENE_OK) {
                return result;
            }
        } else if (!enabled && !block_controls_fit(tracks, &binding, is_blend)) {
            return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
        }
        if (!block_times_fit(&binding.curve, end, is_clip, is_blend)) {
            return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
        }
    }
    return blocks->field_count == blocks->enabled_tracks ? scene_failure_make(SCENE_OK, ASSET_OK, director->clip)
                                                         : validate_block_blends(tracks, director->clip);
}

static void
director_bind_block(scene_t* scene, scene_director_t* director, scene_row_t entity, const anim_binding_t* binding,
                    int component, uint32_t** times_ms, uint8_t** slots) {
    for (int key = 0; key < binding->curve.count; key++) {
        (*times_ms)[key] = (uint32_t)block_time_ms(binding->curve.times[key]);
    }
    if (component == SCENE_COMPONENT_ENTY) {
        director->enabled[director->enabled_count++] = (scene_director_enabled_t){
            .curve = {*times_ms, binding->curve.values, binding->curve.count}, .row = entity};
        *times_ms += binding->curve.count;
        return;
    }
    scene_animator_t* animator = &scene->animators[entity];
    if (!scene_animator_directed(animator)) {
        animator->director_driver = ++director->driver_count;
    }
    scene_director_driver_t* driver = &director->drivers[animator->director_driver - 1];
    driver->entity = entity;
    if (binding->type == ANIM_VALUE_NAME) {
        driver->blocks.starts_ms = *times_ms;
        driver->blocks.slots = *slots;
        driver->blocks.count = binding->curve.count;
        *slots += binding->curve.count;
    } else {
        anim_block_curve_t* curve = binding->field_hash == block_field_hash(ANIMATOR_FIELD_SPEED)
                                        ? &driver->blocks.speed
                                        : &driver->blocks.blend;
        *curve = (anim_block_curve_t){*times_ms, binding->curve.values, binding->curve.count};
    }
    *times_ms += binding->curve.count;
}

scene_director_t*
scene_director_find(entity_t entity, scene_t** owner) {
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
director_camera_cut(scene_t* scene, const scene_director_t* director) {
    const anim_bound_t* fields = scene->director_fields + director->field_first;
    for (int i = 0; i < director->field_count; i++) {
        if (scene_draw_camera_cut(scene, (scene_row_t)(fields[i].dirty - scene->flags))) {
            return;
        }
    }
    scene_constraint_cut(scene, director);
}

static bool
director_step(scene_t* scene, scene_director_t* director, uint32_t dt_ms) {
    anim_playhead_t* clock = &director->clock;
    const anim_clip_t* clip = &director->tracks->clip;
    const bool wrapped = anim_playhead_advance(clock, clip, dt_ms);
    const uint32_t now = clock->t_ms;
    const bool applied = director->dirty || now != director->applied_ms;
    if (applied) {
        scene_animation_apply_fields(scene, scene->director_fields + director->field_first, director->field_count,
                                     clock, clip);
        for (int i = 0; i < director->driver_count; i++) {
            const scene_director_driver_t* driver = &director->drivers[i];
            scene_animator_t* animator = &scene->animators[driver->entity];
            const anim_block_sample_t sample =
                anim_blocks_sample(&driver->blocks, animator->layer.clips, animator->wrap, now);
            anim_layer_set(&animator->layer, &sample);
            animator->director_pose_pending = true;
        }
        for (int i = 0; i < director->enabled_count; i++) {
            const scene_director_enabled_t* track = &director->enabled[i];
            const bool enabled = anim_block_curve_step(&track->curve, now, ENTITY_ENABLED_BEFORE_FIRST_KEY) != 0.0F;
            if (enabled != ((scene->flags[track->row] & SCENE_FLAG_ENABLED) != 0)) {
                scene_row_set_enabled(scene->root, track->row, enabled);
            }
        }
        director->dirty = false;
        director->applied_ms = now;
    }
    if (wrapped) {
        director_camera_cut(scene, director);
    }
    return applied;
}

bool
scene_director_step(scene_t* scene, uint32_t dt_ms) {
    bool applied = false;
    for (int d = 0; d < scene->asset.director_count; d++) {
        applied |= director_step(scene, &scene->directors[d], dt_ms);
    }
    return applied;
}

/* Counts fields and enabled tracks up from the director's counts: a load starts them at zero, and the host
 * editor's rebind (tools/render/edit/director_edit.c) zeroes them before binding again. */
static scene_failure_t
bind_director(scene_t* scene, int d, const scene_anim_targets_t* targets) {
    const scene_asset_t* asset = &scene->asset;
    scene_director_t* director = &scene->directors[d];
    const scene_asset_director_t* row = &asset->directors[d];
    director->entity = scene_row_entity(scene, row->entity);
    uint32_t* times_ms = director->times_ms;
    uint8_t* slots = director->slots;
    for (int i = 0; i < director->tracks->count; i++) {
        anim_binding_t binding;
        (void)anim_tracks_binding_at(director->tracks, i, &binding);
        const scene_row_t entity = scene_director_target(asset, row, binding.path);
        if (entity == SCENE_ROW_NONE) {
            return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
        }
        const int component = scene_component_index(binding.component);
        if (scene_component_block(component)) {
            if (binding.type == ANIM_VALUE_NAME) {
                const scene_failure_t resolved = resolve_block_slots(asset, entity, &binding, slots);
                if (resolved.status != SCENE_OK) {
                    return resolved;
                }
            }
            director_bind_block(scene, director, entity, &binding, component, &times_ms, &slots);
            continue;
        }
        const anim_target_t* target = &targets->targets[entity];
        const anim_bind_status_t status =
            anim_bind_field(&binding, target->components, target->component_count, target->dirty, target->dirty_bit,
                            &scene->director_fields[director->field_first + director->field_count]);
        if (status != ANIM_BIND_OK) {
            return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
        }
        director->field_count++;
    }
    director->dirty = true;
    return scene_failure_make(SCENE_OK, ASSET_OK, row->clip);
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
        failure = bind_director(scene, d, &targets);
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
    scene_director_t* director = scene_director_find(entity, &scene);
    if (director != NULL) {
        director->clock.paused = false;
    }
}

void
director_pause(entity_t entity) {
    scene_t* scene;
    scene_director_t* director = scene_director_find(entity, &scene);
    if (director != NULL) {
        director->clock.paused = true;
    }
}

bool
director_playing(entity_t entity) {
    scene_t* scene;
    const scene_director_t* director = scene_director_find(entity, &scene);
    return director != NULL && !director->clock.paused;
}

void
director_seek(entity_t entity, uint32_t t_ms) {
    scene_t* scene;
    scene_director_t* director = scene_director_find(entity, &scene);
    if (director == NULL) {
        return;
    }
    anim_playhead_seek(&director->clock, &director->tracks->clip, t_ms);
    director->dirty = true;
    const bool applied = director_step(scene, director, 0);
    director_camera_cut(scene, director);
    scene_skins_settle(scene);
    scene_drivers_settle(scene, applied);
    for (int i = 0; i < director->driver_count; i++) {
        scene->animators[director->drivers[i].entity].dirty = true;
    }
    scene_animation_repose(scene, 0);
}

uint32_t
director_time_ms(entity_t entity) {
    scene_t* scene;
    const scene_director_t* director = scene_director_find(entity, &scene);
    return director == NULL ? 0 : director->clock.t_ms;
}

uint32_t
director_duration_ms(entity_t entity) {
    scene_t* scene;
    const scene_director_t* director = scene_director_find(entity, &scene);
    return director == NULL ? 0 : director->tracks->clip.duration_ms;
}
