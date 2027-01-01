/*
 * scene_hierarchy: a parent per entity, from the SCNE entity_parents part.
 * A parent always comes before its children, so one forward pass sees every
 * parent's world and enabled state before its children's. Worlds are kept
 * only for entities with children; a renderer's model is its own world.
 */
#include <assert.h>
#include <string.h>

#include "esp_log.h"
#include "scene/scene_internal.h"

_Static_assert(SCENE_WORLD_SLOT_NONE == 0xFFFFU, "world_slots are cleared with 0xFF bytes");

static scene_row_t
parent_of(const scene_t* scene, scene_row_t entity) {
    return scene_asset_parent(&scene->asset, entity);
}

bool
scene_hierarchy_open(scene_t* scene) {
    const int entities = scene->asset.entity_count;
    memset(scene->world_slots, 0xFF, sizeof *scene->world_slots * (size_t)entities);
    int worlds_needed = 0;
    for (int e = 0; e < entities; e++) {
        const scene_row_t parent = parent_of(scene, (scene_row_t)e);
        if (parent != SCENE_ROW_NONE && scene->world_slots[parent] == SCENE_WORLD_SLOT_NONE) {
            scene->world_slots[parent] = 0; /* has children; numbered below, in entity order */
            worlds_needed++;
        }
    }
    if (worlds_needed == 0) {
        return true;
    }
    size_t end = 0;
    const size_t worlds = MEM_CARVE_ARRAY(&end, mat4f_t, worlds_needed);
    const size_t owners = MEM_CARVE_ARRAY(&end, scene_row_t, worlds_needed);
    uint8_t* block = scene_allocate_kept(end);
    if (block == NULL) {
        return false;
    }
    scene->worlds = (mat4f_t*)(void*)(block + worlds);
    scene->world_entities = (scene_row_t*)(void*)(block + owners);
    for (int e = 0; e < entities; e++) {
        if (scene->world_slots[e] != SCENE_WORLD_SLOT_NONE) {
            scene->world_entities[scene->world_count] = (scene_row_t)e;
            scene->world_slots[e] = (uint16_t)scene->world_count++;
        }
    }
    return true;
}

void
scene_hierarchy_release(scene_t* scene) {
    scene_free_kept(scene->worlds);
    scene->worlds = NULL;
}

static bool
changed(const scene_t* scene, scene_row_t entity) {
    const scene_row_t parent = parent_of(scene, entity);
    return (scene->flags[entity] & SCENE_FLAG_DIRTY) != 0
           || (parent != SCENE_ROW_NONE && (scene->flags[parent] & SCENE_FLAG_MOVED) != 0);
}

/* The parent's kept world, or the root's, times the entity's own transform. */
static mat4f_t
world_from_parent(const scene_t* scene, scene_row_t entity) {
    const mat4f_t local = transformf_compute_matrix(&scene->locals[entity]);
    const scene_row_t parent = parent_of(scene, entity);
    if (parent == SCENE_ROW_NONE) {
        return scene->root->placed ? mat4f_mul_affine(scene->root->world, local) : local;
    }
    return mat4f_mul_affine(scene->worlds[scene->world_slots[parent]], local);
}

/* The box of every chunk's sphere of batch `batch`, where `model` puts it.
 * Not inlined: a renderer with no batch keeps its frame. */
static __attribute__((noinline)) box3f_t
batch_world_bounds(const r3d_batch_t* batch, const mat4f_t* model) {
    box3f_t local = box3f_empty();
    for (int c = 0; c < batch->chunk_count; c++) {
        local = box3f_union(local, spheref_bounds(r3d_batch_chunk_sphere(batch, c)));
    }
    return r3d_box_placed(local, model);
}

void
scene_renderer_bound(scene_renderer_t* r) {
    r->changed = true;
    if (r->mesh.node_count == 0) {
        return;
    }
    const mat4f_t* model = r->placed ? &r->model : NULL;
    r->world_bounds =
        r->batch == NULL ? r3d_lit_mesh_world_bounds(&r->mesh, model) : batch_world_bounds(r->batch, model);
}

/* Whether renderer `i`, ACTIVE, has its static arrays resident: taken at
 * its first activation, kept until the scene closes. One whose take did not
 * fit is starved until it stops being ACTIVE. */
static bool
resident(scene_t* scene, int i) {
    scene_renderer_t* r = &scene->renderers[i];
    if (!r->starved && r->resident_arrays != SCENE_RESIDENT_ALL && !scene_mesh_take(scene, i)) {
        scene_starve(scene, r->entity, &r->starved, "copy");
    }
    return !r->starved;
}

static void
list_active_renderers(scene_t* scene) {
    scene->active_renderer_count = 0;
    scene->tints_due = true; /* one newly ACTIVE may wait for its tints */
    for (int i = 0; i < scene->renderer_count; i++) {
        const scene_renderer_t* r = &scene->renderers[i];
        const scene_row_t e = r->entity;
        /* A skin settled without its buffers did not fit: it is not drawn. */
        if (!r->far_only && (scene->flags[e] & SCENE_FLAG_ACTIVE) != 0 && !scene->skinned_renderers[e].starved
            && resident(scene, i)) {
            scene->active_renderers[scene->active_renderer_count++] = (uint16_t)i;
        }
    }
    scene->active_renderers_stale = false;
}

/* A placed-world read before a driven scene's first step: fatal in tests, logged once on the device. */
static void
check_placed(scene_t* scene) {
    if (scene == NULL || !scene->settle_pending) {
        return;
    }
#if BUILD_VARIANT_SELFTEST_OR_HOST
    assert(!"scene read before first step");
#else
    if (!scene->settle_warned) {
        scene->settle_warned = true;
        ESP_LOGE("scene", "'%s' read before first step; its constraints and hinges are not placed yet",
                 scene->root->id);
    }
#endif
}

void
scene_resolve(scene_t* scene) {
    check_placed(scene);
    scene_skins_settle(scene);
    if (scene->active_renderers_stale) {
        list_active_renderers(scene);
    }
    for (int i = 0; i < scene->world_count; i++) {
        const scene_row_t e = scene->world_entities[i];
        if (changed(scene, e)) {
            scene->worlds[i] = world_from_parent(scene, e);
            scene->flags[e] |= SCENE_FLAG_MOVED;
        }
    }
    for (int i = 0; i < scene->active_renderer_count; i++) {
        scene_renderer_t* r = &scene->renderers[scene->active_renderers[i]];
        if (changed(scene, r->entity)) {
            const uint16_t slot = scene->world_slots[r->entity];
            r->model = slot != SCENE_WORLD_SLOT_NONE ? scene->worlds[slot] : world_from_parent(scene, r->entity);
            r->placed = !scene_transform_is_identity(&r->model);
            scene_renderer_bound(r);
        }
    }
    for (int i = 0; i < scene->asset.entity_count; i++) {
        scene->flags[i] &= (uint8_t)~(SCENE_FLAG_DIRTY | SCENE_FLAG_MOVED);
    }
}

/* A static renderer retries a failed take at its next activation. */
static void
deactivate(scene_t* scene, scene_row_t e) {
    scene_skin_deactivate(scene, e);
    const int r = scene->starved_count > 0 ? scene_renderer_index(scene, e) : -1;
    if (r >= 0) {
        scene_unstarve(scene, &scene->renderers[r].starved);
    }
}

void
scene_hierarchy_update_active(scene_t* scene, scene_row_t entity) {
    const bool root_active = (scene->root->flags & SCENE_FLAG_ACTIVE) != 0;
    for (int e = entity == SCENE_ROW_ROOT ? 0 : entity; e < scene->asset.entity_count; e++) {
        const scene_row_t parent = parent_of(scene, (scene_row_t)e);
        const bool active =
            (scene->flags[e] & SCENE_FLAG_ENABLED) != 0
            && (parent == SCENE_ROW_NONE ? root_active : (scene->flags[parent] & SCENE_FLAG_ACTIVE) != 0);
        if (active != ((scene->flags[e] & SCENE_FLAG_ACTIVE) != 0)) {
            scene->flags[e] ^= SCENE_FLAG_ACTIVE;
            scene->flags[e] |= SCENE_FLAG_CHANGED;
            scene->active_renderers_stale = true;
            scene->skins_pending |= scene->skinned_renderers[e].bound;
            if (!active) {
                deactivate(scene, (scene_row_t)e);
            }
        }
    }
}

scene_row_t
scene_row_parent(const scene_t* scene, scene_row_t row) {
    return row == SCENE_ROW_ROOT ? SCENE_ROW_NONE : parent_of(scene, row);
}

void
scene_row_set_local(scene_root_t* root, scene_row_t row, transformf_t local) {
    scene_t* scene = root->scene;
    if (row == SCENE_ROW_ROOT) {
        /* The root is every top-level row's parent: the rule below holds for it too. */
        assert(transformf_scale_is_even(&local));
        root->local = local;
        root->world = transformf_compute_matrix(&local);
        root->placed = !scene_transform_is_identity(&root->world);
        for (int e = 0; scene != NULL && e < scene->asset.entity_count; e++) {
            if (parent_of(scene, (scene_row_t)e) == SCENE_ROW_NONE) {
                scene->flags[e] |= SCENE_FLAG_PLACED;
            }
        }
        return;
    }
    /* A parent scales evenly, so every world below it is an exact TRS; the
     * loader and the importer keep content so. */
    assert(scene->world_slots[row] == SCENE_WORLD_SLOT_NONE || transformf_scale_is_even(&local));
    scene->locals[row] = local;
    scene->flags[row] |= SCENE_FLAG_PLACED;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
bool
scene_value_driven(entity_t entity, scene_value_t value) {
    scene_row_t row;
    const scene_t* scene = scene_entity_row(entity, &row);
    if (scene == NULL) {
        return false;
    }
    static const scene_field_mask_t mask[] = {
        [SCENE_VALUE_TRANSFORM] = (1U << SCENE_FIELD_END_TRANSFORM) - (1U << SCENE_FIELD_BASE_TRANSFORM),
        [SCENE_VALUE_LENS] = (1U << SCENE_FIELD_END_LENS) - (1U << SCENE_FIELD_BASE_LENS),
        [SCENE_VALUE_ENABLED] = (1U << SCENE_FIELD_END_ENTY) - (1U << SCENE_FIELD_BASE_ENTY),
    };
    return (unsigned)value < sizeof mask / sizeof *mask && (scene->writes[row] & mask[value]) != 0;
}

bool
scene_local_scale_fits(entity_t entity, const transformf_t* local) {
    scene_row_t row;
    const scene_root_t* record = scene_entity_lookup(entity, &row);
    if (record == NULL) {
        return false;
    }
    return transformf_scale_is_even(local)
           || (row != SCENE_ROW_ROOT && record->scene->world_slots[row] == SCENE_WORLD_SLOT_NONE);
}
#endif

transformf_t
scene_row_local(const scene_root_t* root, scene_row_t row) {
    return row == SCENE_ROW_ROOT ? root->local : root->scene->locals[row];
}

transformf_t
scene_row_world(const scene_root_t* root, scene_row_t row) {
    check_placed(root->scene);
    transformf_t world = scene_row_local(root, row);
    if (row != SCENE_ROW_ROOT) {
        do {
            row = parent_of(root->scene, row);
            const transformf_t* parent = row == SCENE_ROW_NONE ? &root->local : &root->scene->locals[row];
            world = transformf_compose(parent, &world);
        } while (row != SCENE_ROW_NONE);
    }
    return world;
}

transformf_t
scene_row_parent_world(const scene_root_t* root, scene_row_t row) {
    const scene_row_t parent = scene_row_parent(root->scene, row);
    return scene_row_world(root, parent == SCENE_ROW_NONE ? SCENE_ROW_ROOT : parent);
}

mat4f_t
scene_row_world_matrix(const scene_root_t* root, scene_row_t row) {
    check_placed(root->scene);
    const transformf_t local = scene_row_local(root, row);
    mat4f_t world = transformf_compute_matrix(&local);
    if (row == SCENE_ROW_ROOT) {
        return world;
    }
    for (scene_row_t e = parent_of(root->scene, row); e != SCENE_ROW_NONE; e = parent_of(root->scene, e)) {
        const mat4f_t parent = transformf_compute_matrix(&root->scene->locals[e]);
        mat4f_pre_mul_affine(&parent, &world);
    }
    if (root->placed) {
        mat4f_pre_mul_affine(&root->world, &world);
    }
    return world;
}

void
scene_row_set_world(scene_root_t* root, scene_row_t row, transformf_t world) {
    if (row == SCENE_ROW_ROOT) {
        scene_row_set_local(root, row, world);
        return;
    }
    const transformf_t parent_world = scene_row_parent_world(root, row);
    scene_row_set_local(root, row, transformf_relative(&parent_world, &world));
}

uint8_t
scene_row_flags(const scene_root_t* root, scene_row_t row) {
    return row == SCENE_ROW_ROOT ? root->flags : root->scene->flags[row];
}

void
scene_row_set_enabled(scene_root_t* root, scene_row_t row, bool enabled) {
    if (row == SCENE_ROW_ROOT) {
        root->flags = enabled ? (uint8_t)(root->flags | SCENE_FLAG_ENABLED | SCENE_FLAG_ACTIVE)
                              : (uint8_t)(root->flags & ~(SCENE_FLAG_ENABLED | SCENE_FLAG_ACTIVE));
    } else {
        uint8_t* flags = &root->scene->flags[row];
        *flags = enabled ? (uint8_t)(*flags | SCENE_FLAG_ENABLED) : (uint8_t)(*flags & ~SCENE_FLAG_ENABLED);
        *flags |= SCENE_FLAG_CHANGED;
    }
    if (root->scene != NULL) {
        scene_hierarchy_update_active(root->scene, row);
    }
}
