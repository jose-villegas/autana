/* Scene animation owns component bindings and buffers; entity and cluster jobs synchronize before bounds refit. */
#include <assert.h>
#include <limits.h>
#include <stdalign.h>
#include <stdlib.h>
#include <string.h>
#include "anim/anim_tracks_format.h"
#include "core/job.h"
#include "core/memory.h"
#include "math/scalar/mathi.h"
#include "profile/frame_cost.h"
#include "render/context/render_context.h"
#include "render/record/frame_record.h"
#include "render/skin/r3d_skin_light_tune.h"
#include "scene/scene_anim_stages.h"
#include "scene/scene_internal.h"

#define SCENE_COMPONENT_TABLE(name, table, count, prior, writer, sample, range) [SCENE_COMPONENT_##name] = &(table),
static const anim_component_fields_t* const SCENE_COMPONENTS[SCENE_COMPONENT_COUNT] = {
    SCENE_COMPONENT_LIST(SCENE_COMPONENT_TABLE)};

int
scene_component_index(uint32_t tag) {
    for (int component = 0; component < SCENE_COMPONENT_COUNT; component++) {
        if (SCENE_COMPONENTS[component]->component == tag) {
            return component;
        }
    }
    return SCENE_COMPONENT_COUNT;
}

bool
scene_component_director_only(int component) {
#define SCENE_COMPONENT_WRITER(name, table, count, prior, writer, sample, range)                                       \
    [SCENE_COMPONENT_##name] = SCENE_WRITER_##writer,
    static const bool director_only[SCENE_COMPONENT_COUNT] = {SCENE_COMPONENT_LIST(SCENE_COMPONENT_WRITER)};
    return director_only[component];
}

#define SCENE_SAMPLE_FIELD false
#define SCENE_SAMPLE_BLOCK true
#define SCENE_COMPONENT_SAMPLE(name, table, count, prior, writer, sample, range)                                       \
    [SCENE_COMPONENT_##name] = SCENE_SAMPLE_##sample,

bool
scene_component_block(int component) {
    static const bool block[SCENE_COMPONENT_COUNT] = {SCENE_COMPONENT_LIST(SCENE_COMPONENT_SAMPLE)};
    return (unsigned)component < SCENE_COMPONENT_COUNT && block[component];
}

static void
attach_component(anim_target_t* targets, anim_component_ref_t* refs, int row, int component,
                 const anim_component_fields_t* fields, void* base) {
    refs[(row * SCENE_COMPONENT_COUNT) + component] = (anim_component_ref_t){fields, base};
    if (targets[row].component_count <= component) {
        targets[row].component_count = component + 1;
    }
}

static void
attach_constraint(anim_target_t* targets, anim_component_ref_t* refs, anim_component_fields_t* fields,
                  scene_row_t entity, int component, int source_count, scene_constraint_weights_t* weights) {
    *fields = *SCENE_COMPONENTS[component];
    fields->field_count = CONSTRAINT_FIRST_SOURCE_FIELD + source_count;
    attach_component(targets, refs, entity, component, fields, weights);
}

/* Position constraints, then aim constraints: one field descriptor each, in that order. */
static void
attach_constraints(const scene_asset_t* asset, const scene_t* scene, anim_target_t* targets, anim_component_ref_t* refs,
                   anim_component_fields_t* fields) {
    const int position_count = asset->position_constraint_count;
    for (int i = 0; i < position_count + asset->aim_constraint_count; i++) {
        const bool position = i < position_count;
        const int row = position ? i : i - position_count;
        const scene_row_t entity =
            position ? asset->position_constraints[row].entity : asset->aim_constraints[row].entity;
        const int sources =
            position ? asset->position_constraints[row].source_count : asset->aim_constraints[row].source_count;
        scene_constraint_weights_t* weights = NULL;
        if (scene != NULL) {
            weights = position ? &scene->positions[row].inputs.weights : &scene->aims[row].inputs.weights;
        }
        attach_constraint(targets, refs, &fields[i], entity, position ? SCENE_COMPONENT_CPOS : SCENE_COMPONENT_CAIM,
                          sources, weights);
    }
}

static void
attach_entities(const scene_asset_t* asset, const scene_t* scene, anim_target_t* targets, anim_component_ref_t* refs) {
    for (int e = 0; e < asset->entity_count; e++) {
        anim_component_ref_t* components_for_row = refs + (e * SCENE_COMPONENT_COUNT);
        components_for_row[SCENE_COMPONENT_TRANSFORM] =
            (anim_component_ref_t){SCENE_COMPONENTS[SCENE_COMPONENT_TRANSFORM], scene ? &scene->locals[e] : NULL};
        targets[e] = (anim_target_t){asset->names[e].hash, components_for_row, SCENE_COMPONENT_TRANSFORM + 1,
                                     scene ? &scene->flags[e] : NULL, SCENE_FLAG_CHANGED};
        attach_component(targets, refs, e, SCENE_COMPONENT_ENTY, SCENE_COMPONENTS[SCENE_COMPONENT_ENTY], NULL);
    }
}

scene_anim_targets_t
scene_anim_targets(const scene_asset_t* asset, const scene_t* scene, size_t prefix_bytes) {
    const int entities = asset->entity_count;
    size_t end = prefix_bytes;
    const size_t targets = mem_carve(&end, sizeof(anim_target_t) * (size_t)entities, alignof(anim_target_t));
    const size_t components = mem_carve(&end, sizeof(anim_component_ref_t) * (size_t)entities * SCENE_COMPONENT_COUNT,
                                        alignof(anim_component_ref_t));
    const int constraints = asset->position_constraint_count + asset->aim_constraint_count;
    const size_t descriptors =
        mem_carve(&end, sizeof(anim_component_fields_t) * (size_t)constraints, alignof(anim_component_fields_t));
    uint8_t* block = memory_alloc(end, MEMORY_APP);
    scene_anim_targets_t out = {.block = block, .count = entities};
    if (block == NULL) {
        return out;
    }
    out.targets = (anim_target_t*)(void*)(block + targets);
    anim_component_ref_t* refs = (anim_component_ref_t*)(void*)(block + components);
    anim_component_fields_t* fields = (anim_component_fields_t*)(void*)(block + descriptors);
    memset(refs, 0, sizeof *refs * (size_t)entities * SCENE_COMPONENT_COUNT);
    attach_entities(asset, scene, out.targets, refs);
    for (int c = 0; c < asset->camera_count; c++) {
        const int e = asset->cameras[c].entity;
        attach_component(out.targets, refs, e, SCENE_COMPONENT_LENS, SCENE_COMPONENTS[SCENE_COMPONENT_LENS],
                         scene ? &scene->cameras[c].lens : NULL);
    }
    for (int s = 0; s < asset->skinned_renderer_count; s++) {
        const int e = asset->skinned_renderers[s].entity;
        attach_component(out.targets, refs, e, SCENE_COMPONENT_ANIMATOR, SCENE_COMPONENTS[SCENE_COMPONENT_ANIMATOR],
                         NULL);
    }
    attach_constraints(asset, scene, out.targets, refs, fields);
    for (int i = 0; i < asset->hinge_count; i++) {
        const int e = asset->hinges[i].entity;
        attach_component(out.targets, refs, e, SCENE_COMPONENT_HNGE, SCENE_COMPONENTS[SCENE_COMPONENT_HNGE],
                         scene ? &scene->hinges[i] : NULL);
    }
    return out;
}

/* The pose interval of tier `tier` under `s`. */
static int
tier_every(int tier, const render_anim_settings_t* s) {
    const int every[] = {[SCENE_ANIM_TIER_NEAR] = RENDER_ANIM_EVERY_MIN,
                         [SCENE_ANIM_TIER_MID] = s->mid_every,
                         [SCENE_ANIM_TIER_FAR] = s->far_every};
    return every[tier];
}

/* Keep a tier inside its band so camera jitter does not alternate pose rates:
 * each boundary moves away from the current tier by the band. */
static int
animation_interval(scene_animator_t* a, const render_anim_settings_t* s) {
    const float band = a->interval == 0 ? 0.0F : s->hysteresis_px;
    const float mid = a->tier == SCENE_ANIM_TIER_NEAR ? s->mid_px - band : s->mid_px + band;
    const float far = a->tier == SCENE_ANIM_TIER_FAR ? s->far_px + band : s->far_px - band;
    const float px = a->drawn_radius_px;
    a->tier = px < far ? SCENE_ANIM_TIER_FAR : px < mid ? SCENE_ANIM_TIER_MID : SCENE_ANIM_TIER_NEAR;
    a->interval = tier_every(a->tier, s);
    return a->interval;
}

void
scene_animation_release(scene_t* scene) {
    for (int e = 0; e < scene->asset.entity_count; e++) {
        scene_free_kept(scene->animators[e].storage);
        scene_skin_give(scene, &scene->skinned_renderers[e]);
        scene->animators[e] = (scene_animator_t){0};
        scene->skinned_renderers[e] = (scene_skinned_renderer_t){0};
    }
    scene->animator_count = 0;
    scene->skeleton_animator_count = 0;
}

void
scene_stage_add(scene_t* scene, scene_row_t entity) {
    int at = scene->staged_count;
    while (at > 0 && scene->staged[at - 1] >= entity) {
        if (scene->staged[--at] == entity) {
            return;
        }
    }
    memmove(&scene->staged[at + 1], &scene->staged[at], sizeof *scene->staged * (size_t)(scene->staged_count - at));
    scene->staged[at] = entity;
    scene->staged_count++;
}

static bool
advance_animator(scene_animator_t* a, uint32_t dt_ms) {
    const uint32_t current = a->layer.current.playhead.t_ms;
    const uint32_t previous = a->layer.previous.playhead.t_ms;
    const uint32_t blended = a->layer.blended_ms;
    if (!scene_animator_directed(a)) {
        anim_layer_advance(&a->layer, dt_ms);
    }
    const bool changed = a->dirty || a->director_pose_pending || current != a->layer.current.playhead.t_ms
                         || previous != a->layer.previous.playhead.t_ms || blended != a->layer.blended_ms;
    a->dirty = false;
    a->director_pose_pending = false;
    return changed;
}

/* A copy whose clip poses it on its tier's slots: its move relights it there. */
static bool
paced(const scene_t* scene, scene_row_t e) {
    const scene_animator_t* a = &scene->animators[e];
    return a->storage != NULL && a->root == ANIM_ROOT_SKELETON
           && (scene_animator_directed(a) || a->layer.current.clip != ANIM_LAYER_CLIP_NONE)
           && (scene->flags[e] & SCENE_FLAG_ACTIVE);
}

/* Whether copy `e` poses this step. A bound copy's tier changes only on the
 * frames the draw measured it for, and its interval follows the settings
 * every step; a copy with no skin bound poses every step. */
static bool
pose_due(const scene_t* scene, scene_row_t e, const render_anim_settings_t* settings) {
    if (!scene->skinned_renderers[e].bound) {
        return true;
    }
    scene_animator_t* a = &scene->animators[e];
    a->interval = scene_animator_due(scene, a) ? animation_interval(a, settings) : tier_every(a->tier, settings);
    return scene_animator_due(scene, a);
}

static void
pose_animator(scene_animator_t* a, scene_skinned_renderer_t* skin) {
    const anim_pose_t* pose = &a->layer.shown;
    if (a->layer.current.clip == ANIM_LAYER_CLIP_NONE) {
        anim_pose_rest(&a->skeleton, &a->layer.shown);
    } else {
        pose = anim_layer_pose(&a->layer, &a->skeleton, a->joint_tables, a->counts);
    }
    if (skin->storage != NULL) {
        scene_skin_pose(skin, &a->skeleton, pose);
    }
}

void
scene_animate_range(scene_t* scene, int first, int count, uint32_t dt_ms, const render_anim_settings_t* settings) {
    for (int i = first; i < first + count; i++) {
        const scene_row_t e = scene->staged[i];
        scene_animator_t* a = &scene->animators[e];
        a->posed = false;
        if (!paced(scene, e)) {
            continue;
        }
        const bool force = a->dirty;
        const bool due = pose_due(scene, e, settings);
        /* A zero-time repose belongs to its dirty copy; others keep their debt. */
        if (!force && (dt_ms == 0 || !due)) {
            if (!scene_animator_directed(a)) {
                a->owed_ms += dt_ms;
            }
            continue;
        }
        const bool advanced = advance_animator(a, dt_ms + a->owed_ms);
        a->owed_ms = 0;
        a->posed = advanced || (scene->flags[e] & SCENE_FLAG_RELIGHT);
        if (!advanced) {
            continue;
        }
        pose_animator(a, &scene->skinned_renderers[e]);
    }
}

bool
scene_field_claim(scene_claims_t* claims, scene_row_t entity, scene_field_mask_t field) {
    assert(entity < claims->asset->entity_count);
    if (claims->writes[entity] & field) {
        return false;
    }
    claims->writes[entity] |= field;
    return true;
}

static bool
range_fits(int range, float value) {
    switch (range) {
        case SCENE_RANGE_LENS: return lens_value_fits(value);
        case SCENE_RANGE_WEIGHT: return scene_constraint_weight_fits(value);
        default: assert(false); return true;
    }
}

static bool
keys_fit(const anim_track_t* curve, int component) {
#define SCENE_COMPONENT_KEY_RANGE(name, table, count, prior, writer, sample, range)                                    \
    [SCENE_COMPONENT_##name] = SCENE_RANGE_##range,
    static const uint8_t ranges[SCENE_COMPONENT_COUNT] = {SCENE_COMPONENT_LIST(SCENE_COMPONENT_KEY_RANGE)};
    const int range = ranges[component];
    for (int key = 0; range != SCENE_RANGE_ANY && key < curve->count; key++) {
        float value[ANIM_WIDTH_MAX];
        anim_track_sample(curve, curve->times[key], value);
        if (!range_fits(range, value[0])) {
            return false;
        }
    }
    return true;
}

static bool
claim_field(scene_claims_t* claims, const anim_binding_t* binding, anim_binding_location_t location,
            scene_field_mask_t* owned, const scene_asset_director_t* director) {
    const scene_field_mask_t bit = scene_field_bit(location.component, location.field);
    const scene_row_t entity = location.target;
    if ((scene_component_director_only(location.component) && director == NULL)
        || (owned != NULL && scene_constraint_covers(claims, entity, location.component))
        || !keys_fit(&binding->curve, location.component)
        || ((owned == NULL || !(owned[entity] & bit)) && !scene_field_claim(claims, entity, bit))) {
        return false;
    }
    if (owned != NULL) {
        owned[entity] |= bit;
    }
    return true;
}

scene_failure_t
scene_animation_claim_clip(scene_claims_t* claims, const scene_anim_targets_t* targets, const anim_tracks_t* tracks,
                           const char* clip, int self, scene_field_mask_t* owned,
                           const scene_asset_director_t* director) {
    for (int i = 0; i < tracks->count; i++) {
        anim_binding_t binding;
        (void)anim_tracks_binding_at(tracks, i, &binding);
        const char* path = binding.path;
        int target = self;
        if (director != NULL) {
            const scene_row_t row = scene_director_target(claims->asset, director, binding.path);
            if (row == SCENE_ROW_NONE) {
                return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
            }
            target = row;
            binding.path = ANIM_TARGET_SELF;
        }
        anim_binding_location_t location;
        const anim_bind_status_t status =
            anim_bind_locate(&binding, targets->targets, targets->count, target, &location);
        binding.path = path;
        if (status != ANIM_BIND_OK) {
            return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
        }
        if (!claim_field(claims, &binding, location, owned, director)) {
            return scene_binding_failure(ASSET_ERR_FORMAT, &binding);
        }
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, clip);
}

scene_row_t
scene_animation_placement_row(const scene_t* scene, const anim_bound_t* field) {
    const scene_row_t row = (scene_row_t)(field->dirty - scene->flags);
    const transformf_t* local = &scene->locals[row];
    const float* target = field->target;
    return target == &local->position.x || target == &local->rotation.x || target == &local->scale.x ? row
                                                                                                     : SCENE_ROW_NONE;
}

void
scene_animation_apply_fields(scene_t* scene, const anim_bound_t* fields, int count, const anim_playhead_t* playhead,
                             const anim_clip_t* clip) {
    anim_apply(fields, count, anim_playhead_sample_seconds(playhead, clip));
    for (int i = 0; i < count; i++) {
        const ptrdiff_t entity = fields[i].dirty - scene->flags;
        if (scene_animation_placement_row(scene, &fields[i]) != SCENE_ROW_NONE) {
            scene->flags[entity] |= SCENE_FLAG_PENDING_PLACEMENT;
        }
        scene->locals[entity].cached = false;
    }
}

static void
apply_property(scene_t* scene, scene_animator_t* a, uint32_t dt_ms) {
    if (!advance_animator(a, dt_ms)) {
        return;
    }
    const anim_slot_t* slot = &a->layer.current;
    const scene_animator_clip_t* clip = &a->clips[slot->clip];
    scene_animation_apply_fields(scene, clip->fields, clip->tracks.count, &slot->playhead, &clip->tracks.clip);
}

static const r3d_skin_light_kernel_t LIGHT_KERNELS[] = {
    [SKIN_LIGHT_DIRECT] = r3d_skin_clusters_lit,
    [SKIN_LIGHT_RENORMALISED] = r3d_skin_clusters_renormalised,
    [SKIN_LIGHT_TABLE] = r3d_skin_clusters_table,
};
_Static_assert(sizeof LIGHT_KERNELS / sizeof LIGHT_KERNELS[0] == SKIN_LIGHT_TABLE + 1, "lighting mode count");

void
scene_skin_range(scene_t* scene, int first, int count) {
    int offset = 0;
    for (int i = 0; i < scene->staged_count; i++) {
        const scene_row_t e = scene->staged[i];
        scene_skinned_renderer_t* skin = &scene->skinned_renderers[e];
        if (skin->storage == NULL || !scene->animators[e].posed) {
            continue;
        }
        const int clusters = skin->bind.cluster_count;
        const int start = mathi_clamp(first - offset, 0, clusters);
        const int end = mathi_clamp(first + count - offset, 0, clusters);
        if (scene->light_transfer != NULL && skin->lighting_valid) {
            if (scene->probes != NULL) {
                const int r = scene_renderer_index(scene, e);
                const sh1_rgb_t radiance =
                    sh_probes_sample(scene->probes, box3f_centre(scene->renderers[r].world_bounds));
                const sh1_irradiance_t ambient = r3d_skin_light_ambient_sh(&radiance);
                r3d_skin_clusters_ambient(&skin->skin, &skin->bind, skin->palette, start, end - start, &skin->output,
                                          skin->normal_palette, &scene->world_lights, skin->colors, &ambient,
                                          skin->light_mode);
            } else {
                LIGHT_KERNELS[skin->light_mode](&skin->skin, &skin->bind, skin->palette, start, end - start,
                                                &skin->output, skin->normal_palette, &scene->world_lights,
                                                skin->colors);
            }
        } else {
            r3d_skin_clusters(&skin->skin, &skin->bind, skin->palette, start, end - start, &skin->output);
        }
        if (start == 0 && end > 0) { /* the range from the first cluster tells the recorder once per pose */
            frame_record_note_skin(&skin->output.mesh, &skin->bind, &skin->skin, skin->palette, skin->skin.joint_count);
        }
        offset += clusters;
    }
}

typedef struct {
    scene_t* scene;
    uint32_t dt_ms;
    render_anim_settings_t settings;
} animate_work_t;

static void
animate_slice(void* ctx, int from, int to) {
    const animate_work_t* w = ctx;
    scene_animate_range(w->scene, from, to - from, w->dt_ms, &w->settings);
}

static void
skin_slice(void* ctx, int from, int to) {
    scene_skin_range(ctx, from, to - from);
}

/* The tiers resolve under the overrides before the parallel slices, so every
 * copy sees one policy; in place, so no second copy shares the repose's frame,
 * which the skin and draw slices run beneath. */
static void
animate_entities(scene_t* scene, uint32_t dt_ms) {
    for (int i = 0; i < scene->staged_count; i++) {
        const scene_row_t e = scene->staged[i];
        scene_animator_t* animator = &scene->animators[e];
        if (scene_animator_has_property_clips(animator) && animator->layer.current.clip != ANIM_LAYER_CLIP_NONE
            && (scene->flags[e] & SCENE_FLAG_ACTIVE)) {
            apply_property(scene, animator, dt_ms);
        }
    }
    if (scene->skeleton_animator_count == 0) {
        return;
    }
    animate_work_t w = {scene, dt_ms, render_context_settings(render_context_main())->anim};
    render_anim_settings_tune(&w.settings);
    (void)job_run_range(&scene->animate_share, animate_slice, &w, scene->staged_count);
}

static bool
skin_lights_changed(const scene_t* scene) {
    if (scene->light_count == 0) {
        return false;
    }
    bool lights_dirty = false;
    for (int i = 0; i < scene->staged_count; i++) {
        const scene_row_t e = scene->staged[i];
        lights_dirty |= scene->lights[e].kind != SCENE_LIGHT_NONE
                        && (scene->flags[e] & (SCENE_FLAG_SKIN_DIRTY | SCENE_FLAG_RELIGHT));
    }
    return lights_dirty;
}

static int
skin_stage_prepare(scene_t* scene, bool lights_dirty) {
    const int entities = scene->asset.entity_count;
    int clusters = 0;
    scene->light_table_dirty |= lights_dirty;
    for (int i = 0; i < scene->staged_count; i++) {
        const scene_row_t e = scene->staged[i];
        scene_animator_t* animator = &scene->animators[e];
        scene_skinned_renderer_t* skin = &scene->skinned_renderers[e];
        if (!(scene->flags[e] & SCENE_FLAG_ACTIVE)) {
            continue;
        }
        if (skin->storage != NULL && scene->light_transfer != NULL) {
            /* A paused clip reaches no slot, so its copy relights at once, as one with no clip. */
            const bool moved_unpaced =
                (scene->flags[e] & SCENE_FLAG_RELIGHT) && (!paced(scene, e) || animator->layer.current.playhead.paused);
            animator->posed |= lights_dirty || (scene->flags[e] & SCENE_FLAG_SKIN_DIRTY) || moved_unpaced;
        }
        if (skin->storage != NULL && animator->posed) {
            scene_skin_light_prepare(scene, e);
            clusters += skin->bind.cluster_count;
        }
    }
    for (int e = 0; e < entities; e++) {
        /* A lit copy not relit this step keeps its move for its next pose. */
        const bool waits =
            scene->skinned_renderers[e].storage != NULL && scene->light_transfer != NULL && !scene->animators[e].posed;
        scene->flags[e] &= (uint8_t)~(SCENE_FLAG_SKIN_DIRTY | (waits ? 0U : SCENE_FLAG_RELIGHT));
    }
    return clusters;
}

void
scene_animation_repose(scene_t* scene, uint32_t dt_ms) {
    if (scene->animator_count == 0 && scene->light_count == 0 && scene->asset.hinge_count == 0) {
        return;
    }
    if (scene->animator_count != 0) {
        FRAME_COST_BEGIN(posed_from);
        animate_entities(scene, dt_ms);
        FRAME_COST_END(posed_from, SCENE_ANIM_STAGE_POSE_NAME);
    }
    FRAME_COST_BEGIN(lit_from);
    const uint32_t revision = r3d_skin_lights_tune(NULL);
    const bool lights_dirty = skin_lights_changed(scene) || revision != scene->light_revision;
    scene->light_revision = revision;
    const int clusters = skin_stage_prepare(scene, lights_dirty);
    if (lights_dirty || (clusters > 0 && scene->light_transfer != NULL)) {
        scene_lights_prepare(scene);
    }
    FRAME_COST_END(lit_from, SCENE_ANIM_STAGE_LIGHT_NAME);
    if (clusters == 0) {
        return;
    }
    FRAME_COST_BEGIN(skinned_from);
    (void)job_run_range(&scene->skin_share, skin_slice, scene, clusters);
    FRAME_COST_END(skinned_from, SCENE_ANIM_STAGE_SKIN_NAME);
    FRAME_COST_BEGIN(refit_from);
    for (int i = 0; i < scene->staged_count; i++) {
        const scene_row_t e = scene->staged[i];
        if (scene->skinned_renderers[e].storage != NULL && scene->animators[e].posed) {
            r3d_skin_refit_nodes(&scene->skinned_renderers[e].output);
            scene_renderer_bound(&scene->renderers[scene_renderer_index(scene, e)]);
        }
    }
    FRAME_COST_END(refit_from, SCENE_ANIM_STAGE_REFIT_NAME);
}

void
scene_drivers_settle(scene_t* scene, bool applied) {
    applied = applied || scene->settle_pending;
    scene->settle_pending = false;
    scene_constraint_step(scene, applied);
    scene_hinge_step(scene, applied);
    for (int row = 0; row < scene->asset.entity_count; row++) {
        scene->flags[row] &= (uint8_t)~SCENE_FLAG_PENDING_PLACEMENT;
    }
}

void
scene_drivers_settle_pending(scene_t* scene) {
    if (scene->settle_pending) {
        scene_drivers_settle(scene, false);
    }
}

void
scene_animation_step(scene_t* scene, uint32_t dt_ms) {
    const bool applied = scene_director_step(scene, dt_ms);
    scene_skins_settle(scene);
    scene_drivers_settle(scene, applied);
    scene_animation_repose(scene, dt_ms);
    scene->animation_frame++;
    /* Only a draw between steps can supply the next step's visible size. */
    for (int i = 0; i < scene->staged_count; i++) {
        scene->animators[scene->staged[i]].drawn_radius_px = 0.0F;
    }
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void
scene_animation_checkpoint_capture(checkpoint_t* saved, scene_t* scene) {
    const size_t entities = scene->asset.entity_count;
    for (size_t e = 0; e < entities; e++) {
        scene_animator_t* a = &scene->animators[e];
        checkpoint_capture_at(saved, &a->layer.shown.local,
                              (size_t)a->skeleton.joint_count * sizeof(*a->layer.shown.local));
        checkpoint_capture_at(saved, &a->layer.frozen.local,
                              (size_t)a->skeleton.joint_count * sizeof(*a->layer.frozen.local));
        scene_skinned_renderer_t* skin = &scene->skinned_renderers[e];
        const size_t joints = skin->skin.joint_count;
        const size_t internal_bytes =
            skin->storage == NULL ? 0 : (size_t)((uint8_t*)(skin->palette + joints) - (uint8_t*)skin->storage);
        const size_t light_bytes =
            skin->light_storage == NULL
                ? 0
                : (size_t)((uint8_t*)(skin->normal_palette + joints) - (uint8_t*)skin->light_storage);
        checkpoint_capture_at(saved, &skin->storage, internal_bytes);
        checkpoint_capture_at(saved, &skin->light_storage, light_bytes);
        checkpoint_capture_at(saved, &skin->contact_joints,
                              skin->contact_joints == NULL ? 0 : joints * sizeof *skin->contact_joints);
        checkpoint_capture_at(saved, &skin->contact_mask.coverage,
                              skin->contact_mask.coverage == NULL ? 0 : CONTACT_MASK_BYTES);
    }
}
#endif
