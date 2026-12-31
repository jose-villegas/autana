#include "scene/scene.h"

#include "scene/light/light.h"
#include "scene/renderer/renderer.h"

#include <assert.h>
#include <math.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "asset/asset_id.h"
#include "asset/asset_store.h"
#include "core/memory.h"
#include "esp_log.h"
#include "gfx/target/gfx_color.h"
#include "image/pixel/rgb565.h"
#include "math/scalar/mathi.h"
#include "render/context/render_context.h"
#include "scene/scene_internal.h"

#if !defined(ESP_PLATFORM) || CONFIG_LAUNCHER_DEVELOPMENT
int scene_fail_allocation_after = -1;
#endif
static uint64_t requests; /* scene_root_t.order of the latest request */
static memory_take_fn kept_take;

/* What one of the scene's arrays is counted in. */
enum { PER_RENDERER, PER_CAMERA, PER_ENTITY, PER_BATCH, PER_POSITION, PER_AIM, PER_HINGE, PER_COUNT };

#define PART(member, per)                                                                                              \
    {offsetof(scene_t, member), sizeof *((scene_t*)0)->member, _Alignof(__typeof__(*((scene_t*)0)->member)), per}

/* The scene's arrays, in block order after its header. */
static const struct {
    size_t member, size, align;
    int per;
} PARTS[] = {PART(renderers, PER_RENDERER),
             PART(cameras, PER_CAMERA),
             PART(flags, PER_ENTITY),
             PART(writes, PER_ENTITY),
             PART(locals, PER_ENTITY),
             PART(world_slots, PER_ENTITY),
             PART(animators, PER_ENTITY),
             PART(skinned_renderers, PER_ENTITY),
             PART(lights, PER_ENTITY),
             PART(staged, PER_ENTITY),
             PART(active_renderers, PER_RENDERER),
             PART(batches, PER_BATCH),
             PART(positions, PER_POSITION),
             PART(aims, PER_AIM),
             PART(hinges, PER_HINGE)};

/* Carves the scene's arrays after its header, each on its own alignment, and
 * points them into `scene`'s block; a NULL scene only measures. Returns the
 * block's size. */
static size_t
place(const scene_asset_t* asset, scene_t* scene) {
    const size_t counts[PER_COUNT] = {[PER_RENDERER] = (size_t)asset->renderer_count + asset->skinned_renderer_count,
                                      [PER_CAMERA] = asset->camera_count,
                                      [PER_ENTITY] = asset->entity_count,
                                      [PER_BATCH] = asset->batch_count,
                                      [PER_POSITION] = asset->position_constraint_count,
                                      [PER_AIM] = asset->aim_constraint_count,
                                      [PER_HINGE] = asset->hinge_count};
    size_t end = sizeof(scene_t);
    for (size_t i = 0; i < sizeof PARTS / sizeof *PARTS; i++) {
        const size_t at = mem_carve(&end, PARTS[i].size * counts[PARTS[i].per], PARTS[i].align);
        if (scene != NULL) {
            void* array = (uint8_t*)scene + at;
            memcpy((uint8_t*)scene + PARTS[i].member, &array, sizeof array);
        }
    }
    return end;
}

/* True when fault injection fails this allocation. */
static bool
injected_failure(void) {
#if !defined(ESP_PLATFORM) || CONFIG_LAUNCHER_DEVELOPMENT
    if (scene_fail_allocation_after == 0) {
        scene_fail_allocation_after = -1;
        return true;
    }
    if (scene_fail_allocation_after > 0) {
        scene_fail_allocation_after--;
    }
#endif
    return false;
}

void*
scene_allocate(size_t bytes, memory_kind_t kind) {
    return injected_failure() ? NULL : memory_alloc(bytes, kind);
}

void*
scene_allocate_kept_optional(size_t bytes) {
    return kept_take != NULL ? kept_take(bytes, _Alignof(max_align_t)) : memory_alloc(bytes, MEMORY_APP);
}

void*
scene_allocate_kept(size_t bytes) {
    return injected_failure() ? NULL : scene_allocate_kept_optional(bytes);
}

void
scene_free_kept(void* block) {
    if (kept_take == NULL) {
        memory_free(block);
    }
}

memory_take_fn
scene_set_take(memory_take_fn take) {
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        assert(scene_roots[i].scene == NULL);
    }
    const memory_take_fn replaced = kept_take;
    kept_take = take;
    return replaced;
}

typedef struct {
    anim_tracks_t tracks;
    scene_director_blocks_t blocks;
    uint16_t shared;
} director_clip_t;

typedef struct {
    director_clip_t* clips;
    uint16_t unique_count, field_count, driver_count, enabled_count, block_fields;
    size_t time_keys, clip_keys;
} director_load_t;

static scene_t*
instantiate(const scene_asset_t* asset, const director_load_t* load) {
    size_t total = place(asset, NULL);
    const size_t directors_at = MEM_CARVE_ARRAY(&total, scene_director_t, asset->director_count);
    const size_t tracks_at = MEM_CARVE_ARRAY(&total, anim_tracks_t, load->unique_count);
    const size_t fields_at = MEM_CARVE_ARRAY(&total, anim_bound_t, load->field_count - load->block_fields);
    const size_t drivers_at = MEM_CARVE_ARRAY(&total, scene_director_driver_t, load->driver_count);
    const size_t enabled_at = MEM_CARVE_ARRAY(&total, scene_director_enabled_t, load->enabled_count);
    if (load->clip_keys > SIZE_MAX - total
        || load->time_keys > (SIZE_MAX - total - load->clip_keys) / sizeof(uint32_t)) {
        return NULL;
    }
    const size_t times_at = MEM_CARVE_ARRAY(&total, uint32_t, load->time_keys);
    const size_t slots_at = MEM_CARVE_ARRAY(&total, uint8_t, load->clip_keys);
    uint8_t* block = scene_allocate_kept(total);
    if (block == NULL) {
        return NULL;
    }
    memset(block, 0, total);
    scene_t* scene = (scene_t*)(void*)block;
    scene->asset = *asset;
    scene->block_bytes = total;
    scene->renderer_count = asset->renderer_count + asset->skinned_renderer_count;
    (void)place(asset, scene);
    if (asset->director_count != 0) {
        scene->directors = (scene_director_t*)(void*)(block + directors_at);
        scene->director_fields = (anim_bound_t*)(void*)(block + fields_at);
        anim_tracks_t* tracks = (anim_tracks_t*)(void*)(block + tracks_at);
        scene_director_driver_t* drivers = (scene_director_driver_t*)(void*)(block + drivers_at);
        scene_director_enabled_t* enabled = (scene_director_enabled_t*)(void*)(block + enabled_at);
        uint32_t* times_ms = (uint32_t*)(void*)(block + times_at);
        uint8_t* slots = block + slots_at;
        uint16_t copied = 0;
        uint16_t field_first = 0;
        for (int d = 0; d < asset->director_count; d++) {
            const scene_asset_director_t* row = &asset->directors[d];
            const director_clip_t* source = &load->clips[d];
            if (source->shared == copied) {
                tracks[copied++] = source->tracks;
            }
            scene_director_t* director = &scene->directors[d];
            director->tracks = &tracks[source->shared];
            director->field_first = field_first;
            field_first += director->tracks->count - source->blocks.field_count;
            const scene_director_blocks_t* blocks = &source->blocks;
            director->drivers = drivers;
            director->enabled = enabled;
            director->times_ms = times_ms;
            director->slots = slots;
            drivers += blocks->drivers;
            enabled += blocks->enabled_tracks;
            times_ms += blocks->time_keys;
            slots += blocks->clip_keys;
            anim_playhead_init(&director->clock, (anim_wrap_t)row->wrap);
            director->clock.paused = !(row->flags & SCENE_ASSET_DIRECTOR_PLAY);
        }
    }
    scene->active_renderers_stale = true;
    scene->ambient_color = asset->settings->ambient_color;
    scene->ambient_intensity = asset->settings->ambient_intensity;
    scene->tonemap_white = asset->settings->tonemap_white;
    memset(scene->flags, SCENE_FLAG_ENABLED | SCENE_FLAG_ACTIVE | SCENE_FLAG_CHANGED, asset->entity_count);
    for (int i = 0; i < asset->camera_count; i++) {
        const scene_asset_camera_t* c = &asset->cameras[i];
        scene->cameras[i] = (scene_camera_t){.lens = {.half_fov_short_tan = c->half_fov_short_tan, .near_z = c->near_z},
                                             .entity = c->entity,
                                             .clear = RGB565BE(c->clear_rgb)};
    }
    for (int i = 0; i < asset->renderer_count; i++) {
        scene->renderers[i].entity = asset->renderers[i].entity;
    }
    for (int i = 0; i < asset->skinned_renderer_count; i++) {
        scene->renderers[asset->renderer_count + i].entity = asset->skinned_renderers[i].entity;
        scene->renderers[asset->renderer_count + i].resident_arrays = SCENE_RESIDENT_ALL; /* skins read the pack */
    }
    return scene;
}

/* Requests the pack `parts` names in `id`; a bare id names a pack of its own
 * name. Kept out of line, as is request_pack_async(), so the copy of the name
 * is off the stack while the scene opens. */
static __attribute__((noinline)) handle_t
request_pack(const char* id, asset_id_t parts) {
    char pack[ASSET_NAME_MAX];
    asset_id_pack(id, parts, id, pack);
    return asset_store_load(pack);
}

static __attribute__((noinline)) handle_t
request_pack_async(const char* id, asset_id_t parts, entity_t root) {
    char pack[ASSET_NAME_MAX];
    asset_id_pack(id, parts, id, pack);
    return asset_store_load_async(pack, NULL, root);
}

static void
copy_id(char* out, size_t capacity, const char* id) {
    const size_t length = mathi_clamp_u64(strlen(id), 0, capacity - 1U);
    (void)memcpy(out, id, length);
    out[length] = '\0';
}

scene_failure_t
scene_failure_make(scene_status_t status, asset_status_t asset, const char* what) {
    scene_failure_t out = {status, asset, ""};
    copy_id(out.what, sizeof out.what, what);
    return out;
}

scene_failure_t
scene_binding_failure(asset_status_t status, const anim_binding_t* binding) {
    scene_failure_t failure = {SCENE_ERR_ASSET, status, ""};
    (void)anim_binding_describe(binding, failure.what, sizeof failure.what);
    return failure;
}

bool
scene_report(scene_failure_t* why, scene_status_t status, asset_status_t asset, const char* what) {
    if (why != NULL) {
        *why = scene_failure_make(status, asset, what);
    }
    return status == SCENE_OK;
}

/* The meshes a renderer draws: one, or its batch's copies. */
static size_t
drawn_copies(const scene_renderer_t* r) {
    return r->batch != NULL ? r->batch->copy_count : 1U;
}

static void hand_out_lod_bits(scene_t* scene);

/* One block of coarse bits for the meshes with levels, each renderer's
 * words its own and each copy's its own, then a far bit a copy for each batch
 * with an impostor, all clear: every mesh starts at its finest. */
static scene_failure_t
open_lod_bits(scene_t* scene) {
    size_t words = 0;
    for (int i = 0; i < scene->renderer_count; i++) {
        const scene_renderer_t* r = &scene->renderers[i];
        words += r->batch != NULL ? R3D_LOD_STATE_WORDS(r->mesh.lod_group_count) * drawn_copies(r)
                                  : r3d_lod_instance_words(&r->mesh);
    }
    for (int i = 0; i < scene->asset.batch_count; i++) {
        words += r3d_batch_far_words(&scene->batches[i]);
    }
    if (words == 0) {
        return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
    }
    scene->lod_bits = scene_allocate(words * sizeof(uint32_t), MEMORY_INTERNAL_FIRST);
    if (scene->lod_bits == NULL) {
        return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, scene->root->id);
    }
    scene->lod_bit_words = words;
    memset(scene->lod_bits, 0, words * sizeof(uint32_t));
    hand_out_lod_bits(scene);
    return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
}

/* Each renderer's slice of the coarse bits, then each impostor batch's far bits. */
static void
hand_out_lod_bits(scene_t* scene) {
    uint32_t* next = scene->lod_bits;
    for (int i = 0; i < scene->renderer_count; i++) {
        scene_renderer_t* r = &scene->renderers[i];
        const size_t copy_words =
            r->batch != NULL ? R3D_LOD_STATE_WORDS(r->mesh.lod_group_count) : r3d_lod_instance_words(&r->mesh);
        r->lod_words = (uint32_t)copy_words * (uint32_t)drawn_copies(r);
        r->lod_coarse = r->lod_words > 0 ? next : NULL;
        if (r->batch != NULL) {
            r->batch->lod_coarse = r->lod_coarse;
            r->batch->lod_words = (uint16_t)copy_words;
        }
        next += r->lod_words;
    }
    for (int i = 0; i < scene->asset.batch_count; i++) {
        r3d_batch_t* batch = &scene->batches[i];
        batch->rungs = batch->far != NULL ? next : NULL;
        next += r3d_batch_far_words(batch);
    }
}

static scene_failure_t
open_batch_far(scene_t* scene, const asset_pack_t* pack, const scene_asset_far_t* far, r3d_batch_t* batch,
               uint16_t sets) {
    const char* mesh = scene->asset.renderers[far->renderer].mesh;
    scene_renderer_t* r = &scene->renderers[far->renderer];
    r->colour_sets = (uint16_t)mathi_max(sets, batch->copy_count);
    const asset_status_t status =
        r->mesh.lod_group_count != 0 || r->mesh.curve_count != 0
            ? ASSET_ERR_FORMAT
            : r3d_lit_mesh_validate_colours(pack, mesh, (uint16_t)(r->colour_sets - 1U), &r->mesh);
    if (status != ASSET_OK) {
        return scene_failure_make(SCENE_ERR_ASSET, status, mesh);
    }
    batch->far = &r->mesh;
    batch->far_error = far->error;
    batch->far_radius = r3d_batch_copy_radius(&r->mesh);
    return scene_failure_make(SCENE_OK, ASSET_OK, mesh);
}

/* The count of colour sets a batch's copies name: one past the highest. */
static uint32_t
batch_colour_sets(const scene_asset_t* asset, const scene_asset_batch_t* row) {
    uint32_t sets = 0;
    for (int c = 0; c < row->copy_count; c++) {
        const uint32_t set = asset->places[row->first_copy + c].colour_set;
        sets = set >= sets ? set + 1U : sets;
    }
    return sets;
}

/* The copies of each batch: its renderer's mesh, opened at colour set 0,
 * checked against every copy's set. */
static scene_failure_t
open_batches(scene_t* scene, const asset_pack_t* pack) {
    const scene_asset_t* asset = &scene->asset;
    if (asset->batch_count == 0) {
        return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
    }
    scene->chunks = scene_allocate(sizeof *scene->chunks * asset->chunk_count, MEMORY_INTERNAL_FIRST);
    if (scene->chunks == NULL) {
        return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, scene->root->id);
    }
    memcpy(scene->chunks, asset->chunks, sizeof *scene->chunks * asset->chunk_count);
    for (int i = 0; i < asset->batch_count; i++) {
        const scene_asset_batch_t* row = &asset->batches[i];
        scene_renderer_t* r = &scene->renderers[row->renderer];
        const char* mesh = asset->renderers[row->renderer].mesh;
        const uint32_t sets = batch_colour_sets(asset, row);
        /* The highest set opens only when every lower one is there too; the
         * sets' count fits the renderer's. */
        const asset_status_t status =
            r->mesh.curve_count != 0 || asset->renderers[row->renderer].colour_set != 0 || sets > UINT16_MAX
                ? ASSET_ERR_FORMAT
                : r3d_lit_mesh_validate_colours(pack, mesh, (uint16_t)(sets - 1U), &r->mesh);
        if (status != ASSET_OK) {
            return scene_failure_make(SCENE_ERR_ASSET, status, mesh);
        }
        r3d_batch_t* batch = &scene->batches[i];
        *batch = scene_asset_batch(asset, i, &r->mesh, scene->chunks);
        r->colour_sets = (uint16_t)sets;
        if (row->far != SCENE_ASSET_FAR_NONE) {
            const scene_failure_t opened = open_batch_far(scene, pack, &asset->fars[row->far], batch, r->colour_sets);
            if (opened.status != SCENE_OK) {
                return opened;
            }
        }
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
}

static void*
take_curve_errors(size_t bytes, size_t align) {
    (void)align;
    return scene_allocate_kept(bytes);
}

/* Opens renderer `i`'s mesh and its colours. */
static scene_failure_t
open_mesh(scene_t* scene, const asset_pack_t* pack, int i) {
    const bool lit = i < scene->asset.renderer_count;
    const char* mesh =
        lit ? scene->asset.renderers[i].mesh : scene->asset.skinned_renderers[i - scene->asset.renderer_count].mesh;
    r3d_lit_mesh_t* view = &scene->renderers[i].mesh;
    const scene_renderer_t* r = &scene->renderers[i];
    const memory_take_fn take = r->batch == NULL && !r->far_only ? take_curve_errors : NULL;
    asset_status_t status = r3d_lit_mesh_open(pack, mesh, view, take);
    scene->renderers[i].opened_curve_errors = view->curve_errors;
    if (status == ASSET_ERR_MEMORY) {
        return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, mesh);
    }
    if (status == ASSET_OK && lit && scene->asset.renderers[i].colour_set != SCENE_ASSET_COLOUR_SET_OWN) {
        status = r3d_lit_mesh_open_colours(pack, mesh, scene->asset.renderers[i].colour_set, view);
    }
    if (status == ASSET_OK && view->colors == NULL && view->face_colors == NULL) {
        status = ASSET_ERR_FORMAT;
    }
    if (status != ASSET_OK) {
        return scene_failure_make(SCENE_ERR_ASSET, status, mesh);
    }
    scene->renderers[i].colour_sets = 1;
    scene->renderers[i].backdrop = lit && (scene->asset.renderers[i].flags & SCENE_RENDERER_BACKDROP) != 0;
    return scene_failure_make(SCENE_OK, ASSET_OK, mesh);
}

/* Opens every renderer's mesh, then their coarse bits; stops at the first that fails. */
static scene_failure_t
open_meshes(scene_t* scene, const asset_pack_t* pack) {
    for (int i = 0; i < scene->asset.batch_count; i++) {
        scene->renderers[scene->asset.batches[i].renderer].batch = &scene->batches[i];
    }
    for (int i = 0; i < scene->asset.far_count; i++) {
        scene->renderers[scene->asset.fars[i].renderer].far_only = true;
    }
    for (int i = 0; i < scene->renderer_count; i++) {
        const scene_failure_t opened = open_mesh(scene, pack, i);
        if (opened.status != SCENE_OK) {
            return opened;
        }
    }
    const scene_failure_t batches = open_batches(scene, pack);
    return batches.status != SCENE_OK ? batches : open_lod_bits(scene);
}

static const char*
skeleton_for(const scene_asset_t* asset, scene_row_t entity) {
    for (int i = 0; i < asset->skinned_renderer_count; i++) {
        if (asset->skinned_renderers[i].entity == entity) {
            return asset->skinned_renderers[i].skeleton;
        }
    }
    return NULL;
}

/* Not inlined, so open_scene's frame stays small under the director block check. */
static __attribute__((noinline)) scene_failure_t
open_animator(scene_t* scene, const scene_asset_animator_t* row) {
    if (row->clip_count > ANIM_LAYER_CLIP_NONE) {
        return scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_BOUNDS, scene->root->id);
    }
    const char* skeleton = skeleton_for(&scene->asset, row->entity);
    if (row->clip_count == 0 && skeleton == NULL) {
        return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
    }
    const char** clips = NULL;
    if (row->clip_count > 0) {
        clips = scene_allocate(sizeof *clips * row->clip_count, MEMORY_APP);
        if (clips == NULL) {
            return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, scene->root->id);
        }
        for (int c = 0; c < row->clip_count; c++) {
            clips[c] = scene->asset.clips[row->first_clip + c];
        }
    }
    scene_failure_t why;
    const bool bound = scene_animator_set_clips(scene, row->entity, skeleton, clips, row->clip_count, false, &why);
    memory_free(clips);
    if (!bound) {
        return why;
    }
    scene->animators[row->entity].wrap = (anim_wrap_t)row->wrap;
    if (row->default_clip != SCENE_ASSET_DEFAULT_CLIP_NONE) {
        (void)animator_play(scene_row_entity(scene, row->entity), row->default_clip, 0);
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
}

/* Not inlined, so open_scene's frame stays small under the director block check. */
static __attribute__((noinline)) scene_failure_t
open_skins(scene_t* scene) {
    for (int i = 0; i < scene->asset.skinned_renderer_count; i++) {
        const scene_asset_skinned_renderer_t* row = &scene->asset.skinned_renderers[i];
        scene_failure_t why;
        if (scene->animators[row->entity].storage == NULL
            && !scene_animator_set_clips(scene, row->entity, row->skeleton, NULL, 0, false, &why)) {
            return why;
        }
        /* Its buffers wait for the first step that finds it active. */
        if (!scene_renderer_bind_skin(scene, row->entity, row->skin, false, &why)) {
            return why;
        }
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
}

/* Not inlined, so open_scene's frame stays small under the director block check. */
static __attribute__((noinline)) scene_failure_t
open_probes(scene_t* scene, const asset_pack_t* pack) {
    if (strlen(scene->root->id) + sizeof SH_PROBES_NAME_SUFFIX > ASSET_NAME_MAX) {
        return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
    }
    asset_view_t entry;
    asset_status_t status =
        r3d_lit_mesh_open_sibling(pack, scene->root->id, SH_PROBES_NAME_SUFFIX, SH_PROBES_ASSET, false, &entry);
    if (status != ASSET_OK || entry.data == NULL) {
        return scene_failure_make(status == ASSET_OK ? SCENE_OK : SCENE_ERR_ASSET, status, scene->root->id);
    }
    status = sh_probes_read(entry, &scene->owned_probes);
    if (status != ASSET_OK) {
        return scene_failure_make(SCENE_ERR_ASSET, status, scene->root->id);
    }
    scene_set_probes(scene->root->root, &scene->owned_probes);
    return scene_failure_make(scene->probes != NULL ? SCENE_OK : SCENE_ERR_MEMORY, ASSET_OK, scene->root->id);
}

static scene_failure_t
open_lights(scene_t* scene) {
    for (int i = 0; i < scene->asset.light_count; i++) {
        const scene_asset_light_t* row = &scene->asset.lights[i];
        if (!light_set_color(scene_row_entity(scene, row->entity), row->color)
            || !light_set_intensity(scene_row_entity(scene, row->entity), row->intensity)
            || !light_set_mode(scene_row_entity(scene, row->entity), (light_mode_t)row->mode)) {
            return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, scene->asset.names[row->entity].name);
        }
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
}

/* The authored contact shadows, each on the ground at its object's height as loaded. */
static void
open_contacts(scene_t* scene) {
    const int lit = scene->asset.renderer_count;
    for (int i = 0; i < lit + scene->asset.skinned_renderer_count; i++) {
        const uint16_t flags =
            i < lit ? scene->asset.renderers[i].flags : scene->asset.skinned_renderers[i - lit].flags;
        const int percent = (flags & SCENE_RENDERER_CONTACT_PERCENT_MASK) >> SCENE_RENDERER_CONTACT_PERCENT_SHIFT;
        if (percent == 0) {
            continue;
        }
        scene_renderer_t* r = &scene->renderers[i];
        r->contact = (scene_contact_t){
            .ground_y = scene_row_world(scene->root, r->entity).position.y,
            .strength = (float)percent / (float)SCENE_RENDERER_CONTACT_PERCENT_MAX,
            .shape = (scene_contact_shape_t)((flags & SCENE_RENDERER_CONTACT_SHAPE_MASK)
                                             >> SCENE_RENDERER_CONTACT_SHAPE_SHIFT),
        };
    }
}

static bool
local_from_row(const scene_asset_transform_t* row, transformf_t* out) {
    mat4f_t matrix = mat4f_identity();
    for (int r = 0; r < MAT3F_AXES; r++) {
        for (int c = 0; c < MAT3F_AXES; c++) {
            matrix.m[r][c] = row->linear.m[r][c];
        }
    }
    matrix.m[0][3] = row->position.x;
    matrix.m[1][3] = row->position.y;
    matrix.m[2][3] = row->position.z;
    return transformf_from_mat(matrix, out);
}

static scene_failure_t
open_transforms(scene_t* scene) {
    for (int e = 0; e < scene->asset.entity_count; e++) {
        /* A parent's even scale keeps every world below it exact. */
        if (!local_from_row(&scene->asset.transforms[e], &scene->locals[e])
            || (scene->world_slots[e] != SCENE_WORLD_SLOT_NONE && !transformf_scale_is_even(&scene->locals[e]))) {
            return scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_FORMAT, scene->asset.names[e].name);
        }
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
}

/* The pack's scene entry `id`, opened. */
static scene_failure_t
open_asset(const asset_pack_t* pack, const char* id, scene_asset_t* asset) {
    if (pack == NULL) {
        return scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_NO_PACK, id);
    }
    asset_view_t entry;
    asset_status_t status = asset_pack_find(pack, id, SCENE_ASSET, &entry);
    if (status == ASSET_ERR_NOT_FOUND) {
        return scene_failure_make(SCENE_ERR_UNKNOWN, ASSET_OK, id);
    }
    if (status == ASSET_OK) {
        status = scene_asset_open(entry, asset);
    }
    return scene_failure_make(status == ASSET_OK ? SCENE_OK : SCENE_ERR_ASSET, status, id);
}

static void
free_columns(scene_t* scene) {
    scene_animation_release(scene);
    memory_free(scene->light_transfer);
    memory_free(scene->lod_bits);
    memory_free(scene->chunks);
    for (int i = 0; i < scene->renderer_count; i++) {
        scene_renderer_texturing_free(&scene->renderers[i]);
        scene_mesh_release(&scene->renderers[i]);
        scene_free_kept((void*)scene->renderers[i].opened_curve_errors);
    }
    scene_hierarchy_release(scene);
    scene_free_kept(scene);
}

static int
next_property_animator(const scene_asset_t* asset, int first) {
    for (int a = first; a < asset->animator_count; a++) {
        const scene_asset_animator_t* row = &asset->animators[a];
        if (row->clip_count != 0 && skeleton_for(asset, row->entity) == NULL) {
            return a;
        }
    }
    return asset->animator_count;
}

static int
previous_director_clip(const scene_asset_t* asset, int d) {
    const char* clip = asset->directors[d].clip;
    int previous = 0;
    while (previous < d && strcmp(clip, asset->directors[previous].clip) != 0) {
        previous++;
    }
    return previous;
}

static scene_failure_t
read_directors(const scene_asset_t* asset, const asset_pack_t* pack, const char* id, director_load_t* load) {
    memset(load->clips, 0, asset->director_count * sizeof *load->clips);
    for (int d = 0; d < asset->director_count; d++) {
        const char* clip = asset->directors[d].clip;
        director_clip_t* row = &load->clips[d];
        const int previous = previous_director_clip(asset, d);
        if (previous != d) {
            row->tracks = load->clips[previous].tracks;
            row->shared = load->clips[previous].shared;
        } else {
            anim_binding_t rejected;
            const asset_status_t status =
                scene_animator_read_clip(pack, clip, ANIM_ROOT_SCENE, &row->tracks, &rejected);
            if (status != ASSET_OK) {
                if (rejected.path != NULL) {
                    return scene_binding_failure(status, &rejected);
                }
                return scene_failure_make(SCENE_ERR_ASSET, status, clip);
            }
            row->shared = load->unique_count++;
        }
        if (row->tracks.count > UINT16_MAX - load->field_count) {
            return scene_failure_make(SCENE_ERR_FULL, ASSET_OK, clip);
        }
        load->field_count += row->tracks.count;
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, id);
}

static scene_failure_t
check_director_writer(scene_claims_t* claims, const scene_anim_targets_t* targets, director_load_t* load, int d) {
    const scene_asset_t* asset = claims->asset;
    const scene_asset_director_t* row = &asset->directors[d];
    scene_failure_t result =
        scene_animation_claim_clip(claims, targets, &load->clips[d].tracks, row->clip, ANIM_BIND_NO_SELF, NULL, row);
    if (result.status != SCENE_OK) {
        return result;
    }
    scene_director_blocks_t* blocks = &load->clips[d].blocks;
    result = scene_director_check_blocks(asset, row, &load->clips[d].tracks, blocks);
    if (result.status != SCENE_OK) {
        return result;
    }
    if (blocks->time_keys > SIZE_MAX / sizeof(uint32_t) - load->time_keys
        || blocks->clip_keys > SIZE_MAX - load->clip_keys) {
        return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, row->clip);
    }
    load->driver_count += blocks->drivers;
    load->enabled_count += blocks->enabled_tracks;
    load->block_fields += blocks->field_count;
    load->time_keys += blocks->time_keys;
    load->clip_keys += blocks->clip_keys;
    return result;
}

/* A lender cannot reclaim refused scene blocks, so check writers with scratch rows first. */
static scene_failure_t
check_writers(const scene_asset_t* asset, const asset_pack_t* pack, director_load_t* load, const char* id,
              const scene_anim_targets_t* targets, scene_field_mask_t* scratch, uint16_t* protected_rows, int first) {
    scene_failure_t result = scene_failure_make(SCENE_OK, ASSET_OK, id);
    const size_t bytes = asset->entity_count * sizeof *scratch;
    memset(scratch, 0, bytes);
    scene_claims_t claims = {.asset = asset, .writes = scratch, .protected_rows = protected_rows};
    if (protected_rows != NULL) {
        memset(protected_rows, 0, asset->entity_count * sizeof *protected_rows);
        result = scene_hinge_claim(&claims);
        if (result.status == SCENE_OK) {
            result = scene_constraint_claim(&claims);
        }
    }
    for (int d = 0; result.status == SCENE_OK && d < asset->director_count; d++) {
        result = check_director_writer(&claims, targets, load, d);
    }
    scene_field_mask_t* owned = scratch + asset->entity_count;
    for (int a = first; result.status == SCENE_OK && a < asset->animator_count;
         a = next_property_animator(asset, a + 1)) {
        const scene_asset_animator_t* row = &asset->animators[a];
        memset(owned, 0, bytes);
        for (int c = 0; result.status == SCENE_OK && c < row->clip_count; c++) {
            const char* clip = asset->clips[row->first_clip + c];
            anim_tracks_t tracks;
            const asset_status_t status = scene_animator_read_clip(pack, clip, ANIM_ROOT_SCENE, &tracks, NULL);
            result = status == ASSET_OK
                         ? scene_animation_claim_clip(&claims, targets, &tracks, clip, row->entity, owned, NULL)
                         : scene_failure_make(SCENE_ERR_ASSET, status, clip);
        }
    }
    return result;
}

static bool
has_drivers(const scene_asset_t* asset) {
    return asset->position_constraint_count != 0 || asset->aim_constraint_count != 0 || asset->hinge_count != 0;
}

/* Director clips, field claims and binding targets share one load-time allocation. */
static scene_failure_t
prepare_writers(const scene_asset_t* asset, const asset_pack_t* pack, const char* id, director_load_t* directors,
                scene_field_mask_t** writes, uint16_t** protected_rows) {
    const int first = next_property_animator(asset, 0);
    const bool driven = has_drivers(asset);
    if (first == asset->animator_count && asset->director_count == 0 && !driven) {
        return scene_failure_make(SCENE_OK, ASSET_OK, id);
    }
    size_t bytes = asset->director_count * sizeof *directors->clips;
    const size_t masks = MEM_CARVE_ARRAY(&bytes, scene_field_mask_t, 2 * asset->entity_count);
    const size_t flags = MEM_CARVE_ARRAY(&bytes, uint16_t, driven ? asset->entity_count : 0);
    const scene_anim_targets_t targets = scene_anim_targets(asset, NULL, bytes);
    if (targets.block == NULL) {
        return scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, id);
    }
    directors->clips = targets.block;
    if (driven) {
        *protected_rows = (uint16_t*)(void*)((uint8_t*)targets.block + flags);
    }
    *writes = (scene_field_mask_t*)(void*)((uint8_t*)targets.block + masks);
    const scene_failure_t read = read_directors(asset, pack, id, directors);
    if (read.status != SCENE_OK) {
        return read;
    }
    return check_writers(asset, pack, directors, id, &targets, *writes, *protected_rows, first);
}

/* The record's columns and rows from the scene entry in `pack`. Its own
 * frame: the entry's view is gone before the meshes open. */
static __attribute__((noinline)) scene_failure_t
open_columns(scene_root_t* record, const asset_pack_t* pack, scene_t** opened) {
    scene_asset_t asset;
    const scene_failure_t read = open_asset(pack, record->id, &asset);
    if (read.status != SCENE_OK) {
        return read;
    }
    director_load_t directors = {0};
    scene_field_mask_t* writes = NULL;
    uint16_t* protected_rows = NULL;
    scene_failure_t failure = prepare_writers(&asset, pack, record->id, &directors, &writes, &protected_rows);
    if (failure.status == SCENE_OK && !scene_world_issue_rows(record, asset.entity_count)) {
        failure = scene_failure_make(SCENE_ERR_FULL, ASSET_OK, record->id);
    }
    if (failure.status == SCENE_OK) {
        *opened = instantiate(&asset, &directors);
    }
    if (failure.status == SCENE_OK && *opened != NULL && writes != NULL) {
        memcpy((*opened)->writes, writes, asset.entity_count * sizeof *writes);
        if (protected_rows != NULL) {
            for (int e = 0; e < asset.entity_count; e++) {
                (*opened)->flags[e] |= protected_rows[e] & SCENE_FLAG_PROTECTED_TRANSFORM;
            }
        }
    }
    memory_free(directors.clips);
    if (failure.status != SCENE_OK) {
        return failure;
    }
    return scene_failure_make(*opened == NULL ? SCENE_ERR_MEMORY : SCENE_OK, ASSET_OK, record->id);
}

/* Release mesh and transform temporaries before binding the animators. */
static __attribute__((noinline)) scene_failure_t
open_geometry(scene_t* scene, const asset_pack_t* pack) {
    scene_failure_t done = scene_hierarchy_open(scene)
                               ? open_meshes(scene, pack)
                               : scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, scene->root->id);
    if (done.status == SCENE_OK) {
        done = scene_renderer_open_always(scene);
    }
    if (done.status == SCENE_OK) {
        done = open_transforms(scene);
    }
    if (done.status == SCENE_OK) {
        open_contacts(scene);
        done = open_lights(scene);
    }
    return done;
}

/* Opens the record's scene from `pack`: its columns, rows and components. */
static scene_failure_t
open_scene(scene_root_t* record, const asset_pack_t* pack) {
    scene_t* scene = NULL;
    scene_failure_t done = open_columns(record, pack, &scene);
    if (done.status != SCENE_OK) {
        return done;
    }
    scene->pack = pack;
    scene->root = record;
    record->scene = scene;
    scene_hierarchy_update_active(scene, SCENE_ROW_ROOT);
    done = open_geometry(scene, pack);
    for (int i = 0; done.status == SCENE_OK && i < scene->asset.animator_count; i++) {
        done = open_animator(scene, &scene->asset.animators[i]);
    }
    if (done.status == SCENE_OK) {
        done = open_probes(scene, pack);
    }
    if (done.status == SCENE_OK) {
        done = open_skins(scene);
    }
    if (done.status == SCENE_OK) {
        scene_constraint_open(scene);
        scene_hinge_open(scene);
        scene->settle_pending = has_drivers(&scene->asset);
        if (scene->asset.director_count != 0) {
            done = scene_director_bind(scene);
        }
    }
    if (done.status != SCENE_OK) {
        record->scene = NULL;
        free_columns(scene);
    }
    return done;
}

static void
settle(scene_root_t* record, scene_failure_t done) {
    record->failure = done;
    record->state = done.status == SCENE_OK ? PENDING_READY : PENDING_FAILED;
    if (done.status != SCENE_OK) {
        record->rows = 0;
        asset_store_release(record->load);
        record->load = HANDLE_NONE;
        ESP_LOGW("scene", "%s did not load: status %d, asset %d, about %s", record->id, (int)done.status,
                 (int)done.asset, done.what);
    }
}

/* Whether any record holds a scene's columns. */
static bool
any_scene(void) {
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        if (scene_roots[i].scene != NULL) {
            return true;
        }
    }
    return false;
}

static void
forget(scene_root_t* record) {
    scene_t* scene = record->scene;
    if (scene != NULL) {
        scene_draw_forget(scene);
        free_columns(scene);
        record->scene = NULL;
        if (!any_scene()) {
            render_context_drop_scratch(render_context_main());
        }
    }
    asset_store_release(record->load);
    *record = (scene_root_t){0};
}

/* A free record, else the oldest cancelled or failed one, reclaimed; NULL
 * when every one holds a scene. */
static scene_root_t*
claim(const char* id) {
    scene_root_t* found = NULL;
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        scene_root_t* record = &scene_roots[i];
        if (handle_is_none(record->root)) {
            found = record;
            break;
        }
        const bool spent = record->state == PENDING_FAILED || record->state == PENDING_CANCELLED;
        if (spent && (found == NULL || record->order < found->order)) {
            found = record;
        }
    }
    if (found == NULL) {
        ESP_LOGW("scene", "%s not requested: %d scenes are held", id, SCENE_ROOTS_MAX);
        return NULL;
    }
    forget(found);
    if (!scene_world_issue_root(found)) {
        ESP_LOGW("scene", "%s not requested: no entity slot left", id);
        return NULL;
    }
    copy_id(found->id, sizeof found->id, id);
    found->state = PENDING_WAIT;
    found->order = ++requests;
    found->local = transformf_identity();
    found->world = mat4f_identity();
    found->flags = SCENE_FLAG_ENABLED | SCENE_FLAG_ACTIVE;
    return found;
}

entity_t
scene_load_from(const asset_pack_t* pack, const char* id) {
    scene_root_t* record = claim(id);
    if (record == NULL) {
        return ENTITY_NONE;
    }
    settle(record, open_scene(record, pack));
    return record->root;
}

entity_t
scene_load(const char* id) {
    asset_id_t parts;
    const bool named = asset_id_split(id, &parts);
    /* The record holds the scene's entry; its load holds the pack. */
    scene_root_t* record = claim(named ? parts.name : id);
    if (record == NULL) {
        return ENTITY_NONE;
    }
    if (!named) {
        settle(record, scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_FORMAT, id));
        return record->root;
    }
    record->load = request_pack(id, parts);
    settle(record, open_scene(record, asset_store_loaded(record->load)));
    return record->root;
}

/* The record whose root is `root`, or NULL. */
static scene_root_t*
record_of(entity_t root) {
    scene_row_t row;
    scene_root_t* record = scene_entity_peek(root, &row);
    return record != NULL && row == SCENE_ROW_ROOT ? record : NULL;
}

entity_t
scene_load_async(const char* id, pending_fn done, handle_t owner) {
    asset_id_t parts;
    const bool named = asset_id_split(id, &parts);
    scene_root_t* record = claim(named ? parts.name : id);
    if (record == NULL) {
        return ENTITY_NONE;
    }
    record->async = true;
    record->done = done;
    record->owner = owner;
    if (!named) {
        settle(record, scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_FORMAT, id));
        return record->root;
    }
    /* The root owns its pack request: releasing the root cancels it. */
    record->load = request_pack_async(id, parts, record->root);
    if (!pending_owner_alive(owner)) {
        scene_cancel(record->root);
    }
    return record->root;
}

pending_t
scene_state(entity_t root) {
    scene_row_t row;
    const scene_root_t* record = scene_entity_peek(root, &row);
    return record == NULL || row != SCENE_ROW_ROOT ? PENDING_NONE : record->state;
}

void
scene_starve(scene_t* scene, scene_row_t entity, bool* starved, const char* doing) {
    const char* name = scene->asset.names[entity].name;
    *starved = true;
    scene->starved_count++;
    scene->active_renderers_stale = true;
    (void)fprintf(stderr, "scene: no memory to %s %s; it is not drawn\n", doing, name);
}

void
scene_unstarve(scene_t* scene, bool* starved) {
    scene->starved_count -= *starved;
    *starved = false;
}

/* The first entity starved now: a skin without its buffers or a renderer
 * without its copies. */
static const char*
starved_name(const scene_t* scene) {
    for (int i = 0; i < scene->renderer_count; i++) {
        const scene_row_t e = scene->renderers[i].entity;
        if (scene->renderers[i].starved || scene->skinned_renderers[e].starved) {
            return scene->asset.names[e].name;
        }
    }
    return scene->root->id;
}

bool
scene_failure(entity_t root, scene_failure_t* why) {
    const scene_root_t* record = record_of(root);
    const bool starved =
        record != NULL && record->state == PENDING_READY && record->scene != NULL && record->scene->starved_count > 0;
    if (record == NULL || (record->state != PENDING_FAILED && !starved)) {
        return false;
    }
    *why = starved ? scene_failure_make(SCENE_ERR_MEMORY, ASSET_OK, starved_name(record->scene)) : record->failure;
    return true;
}

void
scene_cancel(entity_t root) {
    scene_root_t* record = record_of(root);
    if (record == NULL) {
        return;
    }
    record->done = NULL;
    if (record->state == PENDING_WAIT) {
        asset_store_release(record->load);
        record->load = HANDLE_NONE;
        record->state = PENDING_CANCELLED;
    }
}

void
scene_release(entity_t root) {
    scene_root_t* record = record_of(root);
    if (record != NULL) {
        forget(record);
    }
}

static void
step_request(scene_root_t* record) {
    if (!pending_owner_alive(record->owner)) {
        scene_cancel(record->root);
        return;
    }
    if (record->state == PENDING_WAIT) {
        const pending_t pack = asset_store_state(record->load);
        if (pack == PENDING_READY) {
            settle(record, open_scene(record, asset_store_loaded(record->load)));
        } else if (pack != PENDING_WAIT) {
            settle(record, scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_NO_PACK, record->id));
        }
    }
    if ((record->state == PENDING_READY || record->state == PENDING_FAILED) && record->done != NULL) {
        const pending_fn done = record->done;
        record->done = NULL;
        done(record->root, record->state, record->owner);
    }
}

void
scene_step(uint32_t dt_ms) {
    (void)dt_ms;
    /* Requests made inside a callback wait for the next pass. */
    const uint64_t cutoff = requests;
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        scene_root_t* record = &scene_roots[i];
        const bool pending = record->state == PENDING_WAIT || record->done != NULL;
        if (record->async && pending && record->order <= cutoff && !handle_is_none(record->root)) {
            step_request(record);
        }
    }
}

void
scene_unload_all(void) {
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        forget(&scene_roots[i]);
    }
    scene_draw_release();
}

const char*
scene_held_id(void) {
    for (int i = 0; i < SCENE_ROOTS_MAX; i++) {
        if (!handle_is_none(scene_roots[i].root)) {
            return scene_roots[i].id;
        }
    }
    return NULL;
}

/* The index of the entity's renderer, or -1 when it draws nothing. */
int
scene_renderer_index(const scene_t* scene, scene_row_t entity) {
    assert(entity < scene->asset.entity_count);
    for (int i = 0; i < scene->renderer_count; i++) {
        if (scene->renderers[i].entity == entity && !scene->renderers[i].far_only) {
            return i;
        }
    }
    return -1;
}

bool
scene_transform_is_identity(const mat4f_t* transform) {
    const mat4f_t identity = mat4f_identity();
    return memcmp(transform, &identity, sizeof identity) == 0;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void
scene_checkpoint_capture(checkpoint_t* saved, scene_t* scene) {
    checkpoint_capture(saved, scene, scene->block_bytes);
    checkpoint_capture_at(saved, &scene->worlds, (size_t)scene->world_count * sizeof(*scene->worlds));
    checkpoint_capture_at(saved, &scene->light_transfer, sizeof(*scene->light_transfer));
    checkpoint_capture_at(saved, &scene->light_table, sizeof(*scene->light_table));
    /* Each copy's level carries from frame to frame. Sized as allocated: a
     * renderer given a mesh with fewer levels keeps its words. */
    checkpoint_capture_at(saved, &scene->lod_bits, scene->lod_bit_words * sizeof(*scene->lod_bits));
    scene_animation_checkpoint_capture(saved, scene);
}
#endif
