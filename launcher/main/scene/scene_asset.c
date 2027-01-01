/* scene_asset: validates mapped SCNE rows before scene instantiation. */
#include <math.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "asset/asset_entry.h"
#include "collections/bits.h"
#include "collections/bytes.h"
#include "collections/mem.h"
#include "core/memory.h"
#include "scene/scene_asset.h"
#include "scene/scene_internal.h"

enum {
    AT_VERSION = 0,
    ENTRY_ALIGNMENT = 4,
    CONTACT_FLAGS = SCENE_RENDERER_CONTACT_SHAPE_MASK | SCENE_RENDERER_CONTACT_PERCENT_MASK,
    FEET_FLAG = SCENE_RENDERER_CONTACT_FEET << SCENE_RENDERER_CONTACT_SHAPE_SHIFT,
    AT_HEADER_PAD = SCENE_ASSET_AT_COUNTS + (SCENE_ASSET_PART_COUNT * sizeof(uint16_t)) /* zero up to the offsets */
};

_Static_assert(SCENE_LIGHT_MODE_REALTIME == LIGHT_MODE_REALTIME && SCENE_LIGHT_MODE_BAKED == LIGHT_MODE_BAKED,
               "the SCNE light mode byte is the light_mode_t value");
_Static_assert(SCENE_RENDERER_CONTACT_BLOB == SCENE_CONTACT_BLOB && SCENE_RENDERER_CONTACT_FEET == SCENE_CONTACT_FEET
                   && SCENE_RENDERER_CONTACT_SILHOUETTE == SCENE_CONTACT_SILHOUETTE,
               "the SCNE contact shape is the scene_contact_shape_t value");
_Static_assert(sizeof(scene_asset_name_t) == SCENE_ASSET_NAME_SIZE
                   && SCNE_FIELD_AT(scene_asset_name_t, hash, NAME_AT_HASH)
                   && SCNE_FIELD_AT(scene_asset_name_t, name, NAME_AT_TEXT),
               "SCNE names row layout");
_Static_assert(sizeof(scene_asset_transform_t) == 48 && sizeof(scene_asset_renderer_t) == 38
                   && sizeof(scene_asset_camera_t) == 16 && sizeof(scene_asset_light_t) == 20
                   && sizeof(scene_asset_skinned_renderer_t) == 100 && sizeof(scene_asset_animator_t) == 12
                   && sizeof(scene_asset_settings_t) == 20 && sizeof(scene_asset_batch_t) == 16
                   && sizeof(scene_asset_far_t) == 8 && sizeof(r3d_copy_chunk_t) == 16 && sizeof(r3d_copy_place_t) == 8
                   && sizeof(r3d_copy_turn_t) == 8,
               "SCNE mapped row layouts");
_Static_assert(SCENE_ASSET_AT_COUNTS == sizeof(uint16_t)
                   && SCENE_ASSET_AT_OFFSETS
                          == (AT_HEADER_PAD + ENTRY_ALIGNMENT - 1) / ENTRY_ALIGNMENT * ENTRY_ALIGNMENT
                   && SCENE_ASSET_HEADER_SIZE == SCENE_ASSET_AT_OFFSETS + (SCENE_ASSET_PART_COUNT * sizeof(uint32_t)),
               "SCNE header matches its part count");
_Static_assert(sizeof(((scene_asset_t*)0)->names) == sizeof(void*), "mapped view pointer width");

static uint16_t
count(asset_view_t entry, int part) {
    return bytes_read_u16(entry.data + SCENE_ASSET_AT_COUNTS + (part * sizeof(uint16_t)));
}

static uint32_t
part_offset(asset_view_t entry, int part) {
    return bytes_read_u32(entry.data + SCENE_ASSET_AT_OFFSETS + (part * sizeof(uint32_t)));
}

static const void*
section(asset_view_t entry, int part, size_t row) {
    const uint32_t offset = part_offset(entry, part);
    if (offset % ENTRY_ALIGNMENT != 0 || offset < SCENE_ASSET_HEADER_SIZE
        || (uint64_t)offset + ((uint64_t)count(entry, part) * row) > entry.size) {
        return NULL;
    }
    return entry.data + offset;
}

static bool
text_fits(const void* row) {
    const char* field = row;
    const char* end = memchr(field, '\0', ASSET_NAME_MAX);
    if (end == NULL || end == field) {
        return false;
    }
    for (const char* at = end; at < field + ASSET_NAME_MAX; at++) {
        if (*at != '\0') {
            return false;
        }
    }
    return true;
}

/* The stored hash is the name's, so finds compare it alone. */
static bool
name_fits(const void* row) {
    const scene_asset_name_t* name = row;
    return text_fits(name->name) && name->hash != NAME_HASH_NONE && name->hash == name_hash(name->name);
}

static bool
nonnegative(float value) {
    return isfinite(value) && value >= 0.0F;
}

/* The writer pads the parents part, two bytes a row, to 4; the pad is zero. */
static bool
parents_pad_zero(asset_view_t entry, const scene_asset_t* scene) {
    const uint32_t end = (uint32_t)((const uint8_t*)(scene->parents + scene->entity_count) - entry.data);
    const size_t padded = mem_align_up(end, ENTRY_ALIGNMENT);
    return asset_entry_zero(entry, end, padded < entry.size ? padded : entry.size);
}

static bool
root_entity_fits(const scene_asset_t* scene, uint16_t entity) {
    return entity < scene->entity_count && scene->parents[entity] == SCENE_ASSET_PARENT_ROOT;
}

static bool
root_row_fits(const scene_asset_t* scene, uint16_t entity, uint16_t pad) {
    return pad == 0 && root_entity_fits(scene, entity);
}

/* A parent comes before its child, so one forward pass sees every parent first. */
static bool
parent_fits(const scene_asset_t* scene, const void* row) {
    const uint16_t* parent = row;
    return *parent == SCENE_ASSET_PARENT_ROOT || *parent < parent - scene->parents;
}

static bool
contact_fits(uint16_t flags) {
    return (flags & SCENE_RENDERER_CONTACT_SHAPE_MASK) >> SCENE_RENDERER_CONTACT_SHAPE_SHIFT
               <= SCENE_RENDERER_CONTACT_SILHOUETTE
           && (flags & SCENE_RENDERER_CONTACT_PERCENT_MASK) >> SCENE_RENDERER_CONTACT_PERCENT_SHIFT
                  <= SCENE_RENDERER_CONTACT_PERCENT_MAX;
}

static bool
renderer_fits(const scene_asset_t* scene, const void* row) {
    const scene_asset_renderer_t* r = row;
    const uint16_t contact = r->flags & (uint16_t)~SCENE_RENDERER_BACKDROP;
    return r->entity < scene->entity_count && (contact & ~CONTACT_FLAGS) == 0 && contact_fits(contact)
           && (contact & SCENE_RENDERER_CONTACT_SHAPE_MASK) != FEET_FLAG && text_fits(r->mesh);
}

static bool
camera_fits(const scene_asset_t* scene, const void* row) {
    const scene_asset_camera_t* c = row;
    return root_row_fits(scene, c->entity, c->pad) && lens_value_fits(c->half_fov_short_tan)
           && lens_value_fits(c->near_z) && c->clear_rgb <= 0xFFFFFFU;
}

static bool
light_fits(const scene_asset_t* scene, const void* row) {
    const scene_asset_light_t* light = row;
    return root_entity_fits(scene, light->entity) && light->mode <= SCENE_LIGHT_MODE_BAKED
           && light->kind == SCENE_LIGHT_KIND_DIRECTIONAL && scene_light_color_fits(light->color)
           && nonnegative(light->intensity);
}

static bool
skin_fits(const scene_asset_t* scene, const void* row) {
    const scene_asset_skinned_renderer_t* skin = row;
    return root_row_fits(scene, skin->entity, skin->flags & (uint16_t)~CONTACT_FLAGS) && contact_fits(skin->flags)
           && text_fits(skin->mesh) && text_fits(skin->skin) && text_fits(skin->skeleton);
}

static bool
animator_fits(const scene_asset_t* scene, const void* row) {
    const scene_asset_animator_t* a = row;
    return a->entity < scene->entity_count && a->pad == 0 && (a->wrap == ANIM_CLAMP || a->wrap == ANIM_LOOP)
           && (uint64_t)a->first_clip + a->clip_count <= scene->clip_count
           && (a->default_clip == SCENE_ASSET_DEFAULT_CLIP_NONE || a->default_clip < a->clip_count);
}

static bool
director_fits(const scene_asset_t* scene, const scene_asset_director_t* row) {
    return row->entity < scene->entity_count && text_fits(row->clip) && row->pad == 0
           && (row->wrap == ANIM_CLAMP || row->wrap == ANIM_LOOP) && (row->flags & ~SCENE_ASSET_DIRECTOR_PLAY) == 0
           && row->binding_first + row->binding_count <= scene->director_binding_count;
}

static bool
cover_rows(uint32_t* end, uint32_t first, uint32_t count) {
    if (*end != first) {
        return false;
    }
    *end += count;
    return true;
}

static bool
director_bindings_cover(const scene_asset_t* scene) {
    uint32_t end = 0;
    for (int d = 0; d < scene->director_count; d++) {
        const scene_asset_director_t* director = &scene->directors[d];
        if (!cover_rows(&end, director->binding_first, director->binding_count)) {
            return false;
        }
        const scene_asset_director_binding_t* bindings = scene->director_bindings + director->binding_first;
        for (int b = 0; b < director->binding_count; b++) {
            for (int before = 0; before < b; before++) {
                if (bindings[b].track == bindings[before].track) {
                    return false;
                }
            }
        }
    }
    return end == scene->director_binding_count;
}

static bool
vector_finite(vec3f_t value) {
    return isfinite(value.x) && isfinite(value.y) && isfinite(value.z);
}

scene_row_t
scene_asset_find_row(const scene_asset_t* scene, name_hash_t target) {
    for (scene_row_t i = 0; i < scene->entity_count; i++) {
        if (scene->names[i].hash == target) {
            return i;
        }
    }
    return SCENE_ROW_NONE;
}

static bool
source_range_fits(const scene_asset_t* scene, uint16_t first, uint8_t count) {
    return count > 0 && count <= SCENE_CONSTRAINT_SOURCES_MAX && first + count <= scene->source_count;
}

static bool
position_constraint_fits(const scene_asset_t* scene, const scene_asset_position_constraint_t* position) {
    return position->entity < scene->entity_count && position->pad == 0
           && position->binding_mode <= SCENE_ASSET_BIND_LOCK_TO_TARGET_WITH_WORLD_UP
           && source_range_fits(scene, position->source_first, position->source_count)
           && scene_constraint_weight_fits(position->weight) && vector_finite(position->translation_offset);
}

static bool
direction_fits(vec3f_t direction) {
    return vector_finite(direction) && (direction.x != 0.0F || direction.y != 0.0F || direction.z != 0.0F);
}

static bool
aim_constraint_fits(const scene_asset_t* scene, const scene_asset_aim_constraint_t* aim) {
    const bool object_up = aim->world_up_type == SCENE_ASSET_WORLD_UP_OBJECT_UP
                           || aim->world_up_type == SCENE_ASSET_WORLD_UP_OBJECT_ROTATION_UP;
    const bool uses_vector = aim->world_up_type == SCENE_ASSET_WORLD_UP_VECTOR
                             || aim->world_up_type == SCENE_ASSET_WORLD_UP_OBJECT_ROTATION_UP;
    const quatf_t rotation = aim->rotation_offset;
    return aim->entity < scene->entity_count && aim->world_up_type <= SCENE_ASSET_WORLD_UP_NONE
           && (object_up ? aim->world_up_object < scene->entity_count
                         : aim->world_up_object == SCENE_ASSET_WORLD_UP_OBJECT_NONE)
           && source_range_fits(scene, aim->source_first, aim->source_count)
           && scene_constraint_weight_fits(aim->weight) && direction_fits(aim->aim_vector)
           && direction_fits(aim->up_vector) && (!uses_vector || direction_fits(aim->world_up_vector))
           && fabsf(quatf_dot(rotation, rotation) - 1.0F) <= SCENE_ASSET_AIM_ROTATION_TOLERANCE;
}

static bool
constraint_source_fits(const scene_asset_t* scene, const scene_asset_constraint_source_t* source) {
    return scene_constraint_weight_fits(source->weight)
           && scene_asset_find_row(scene, source->target) != SCENE_ROW_NONE;
}

static bool
hinge_fits(const scene_asset_t* scene, const scene_asset_hinge_t* h) {
    return h->entity < scene->entity_count && h->pad == 0 && isfinite(h->min) && isfinite(h->max) && isfinite(h->angle)
           && h->min <= h->max && fabsf(vec3f_dot(h->axis, h->axis) - 1.0F) <= SCENE_ASSET_HINGE_AXIS_TOLERANCE;
}

static bool
settings_fit(const scene_asset_t* scene, const void* row) {
    (void)scene;
    const scene_asset_settings_t* settings = row;
    return scene_light_color_fits(settings->ambient_color) && nonnegative(settings->ambient_intensity)
           && nonnegative(settings->tonemap_white);
}

static bool
batch_fits(const scene_asset_t* scene, const void* row) {
    const scene_asset_batch_t* b = row;
    return b->renderer < scene->renderer_count && b->copy_count > 0 && b->reserved == 0
           && (b->far == SCENE_ASSET_FAR_NONE || b->far < scene->far_count);
}

static bool
far_fits(const scene_asset_t* scene, const void* row) {
    const scene_asset_far_t* far = row;
    return far->renderer < scene->renderer_count && far->reserved == 0 && isfinite(far->error) && far->error > 0.0F
           && scene->renderers[far->renderer].colour_set == 0;
}

static bool
chunk_fits(const void* row) {
    const r3d_copy_chunk_t* c = row;
    return isfinite(c->centre.x) && isfinite(c->centre.y) && isfinite(c->centre.z) && nonnegative(c->reach);
}

static bool
turn_fits(const void* row) {
    const r3d_copy_turn_t* t = row;
    return t->largest < 4U;
}

static bool
batch_draws(const scene_asset_t* scene, uint16_t renderer) {
    for (int j = 0; j < scene->batch_count; j++) {
        if (scene->batches[j].renderer == renderer) {
            return true;
        }
    }
    return false;
}

/* A far renderer shares its batch's entity, and no batch draws it and no earlier batch takes it as its far. */
static bool
far_owned_once(const scene_asset_t* scene, int i) {
    const scene_asset_batch_t* b = &scene->batches[i];
    const uint16_t renderer = scene->fars[b->far].renderer;
    if (scene->renderers[renderer].entity != scene->renderers[b->renderer].entity || batch_draws(scene, renderer)) {
        return false;
    }
    for (int j = 0; j < i; j++) {
        const scene_asset_batch_t* other = &scene->batches[j];
        if (other->far != SCENE_ASSET_FAR_NONE && scene->fars[other->far].renderer == renderer) {
            return false;
        }
    }
    return true;
}

/* Batches cover all copies and chunks in order. Only far renderers must be exclusive. */
static bool
batches_cover(const scene_asset_t* scene) {
    uint32_t copies = 0;
    uint32_t chunks = 0;
    int fars = 0;
    for (int i = 0; i < scene->batch_count; i++) {
        const scene_asset_batch_t* b = &scene->batches[i];
        if (!cover_rows(&copies, b->first_copy, b->copy_count)
            || !cover_rows(&chunks, b->first_chunk, (uint32_t)r3d_batch_chunks(b->copy_count))) {
            return false;
        }
        if (b->far != SCENE_ASSET_FAR_NONE) {
            if (!far_owned_once(scene, i)) {
                return false;
            }
            fars++;
        }
    }
    return copies == scene->copy_count && chunks == scene->chunk_count && fars == scene->far_count;
}

typedef struct {
    size_t stride, view, count;
} part_layout_t;

#define PART_LAYOUT(member, count_member)                                                                              \
    {sizeof *((scene_asset_t*)0)->member, offsetof(scene_asset_t, member), offsetof(scene_asset_t, count_member)}

static const part_layout_t LAYOUT[SCENE_ASSET_PART_COUNT] = {
    PART_LAYOUT(names, entity_count),
    PART_LAYOUT(transforms, entity_count),
    PART_LAYOUT(renderers, renderer_count),
    PART_LAYOUT(cameras, camera_count),
    PART_LAYOUT(lights, light_count),
    PART_LAYOUT(skinned_renderers, skinned_renderer_count),
    PART_LAYOUT(animators, animator_count),
    PART_LAYOUT(clips, clip_count),
    {sizeof(scene_asset_settings_t), offsetof(scene_asset_t, settings), SIZE_MAX},
    PART_LAYOUT(parents, entity_count),
    PART_LAYOUT(batches, batch_count),
    PART_LAYOUT(chunks, chunk_count),
    PART_LAYOUT(places, copy_count),
    {sizeof(r3d_copy_turn_t), offsetof(scene_asset_t, turns), offsetof(scene_asset_t, copy_count)},
    PART_LAYOUT(fars, far_count),
    PART_LAYOUT(directors, director_count),
    PART_LAYOUT(director_bindings, director_binding_count),
    PART_LAYOUT(position_constraints, position_constraint_count),
    PART_LAYOUT(aim_constraints, aim_constraint_count),
    PART_LAYOUT(sources, source_count),
    PART_LAYOUT(hinges, hinge_count),
};

static bool
row_fits(const scene_asset_t* scene, int part, const void* row) {
    switch (part) {
        case SCENE_ASSET_NAMES: return name_fits(row);
        case SCENE_ASSET_CLIPS: return text_fits(row);
        case SCENE_ASSET_TRANSFORMS: return true;
        case SCENE_ASSET_RENDERERS: return renderer_fits(scene, row);
        case SCENE_ASSET_CAMERAS: return camera_fits(scene, row);
        case SCENE_ASSET_LIGHTS: return light_fits(scene, row);
        case SCENE_ASSET_SKINS: return skin_fits(scene, row);
        case SCENE_ASSET_ANIMATORS: return animator_fits(scene, row);
        case SCENE_ASSET_SETTINGS: return settings_fit(scene, row);
        case SCENE_ASSET_PARENTS: return parent_fits(scene, row);
        case SCENE_ASSET_BATCHES: return batch_fits(scene, row);
        case SCENE_ASSET_CHUNKS: return chunk_fits(row);
        case SCENE_ASSET_PLACES: return true;
        case SCENE_ASSET_TURNS: return turn_fits(row);
        case SCENE_ASSET_FARS: return far_fits(scene, row);
        case SCENE_ASSET_DIRECTORS: return director_fits(scene, row);
        case SCENE_ASSET_DIRECTOR_BINDINGS: {
            const scene_asset_director_binding_t* binding = row;
            return binding->entity < scene->entity_count && binding->track != NAME_HASH_NONE && binding->pad == 0;
        }
        case SCENE_ASSET_POSITION_CONSTRAINTS: return position_constraint_fits(scene, row);
        case SCENE_ASSET_AIM_CONSTRAINTS: return aim_constraint_fits(scene, row);
        case SCENE_ASSET_CONSTRAINT_SOURCES: return constraint_source_fits(scene, row);
        case SCENE_ASSET_HINGES: return hinge_fits(scene, row);
        default: return false;
    }
}

/* Row validation has already bounded each index. */
static asset_status_t
indices_unique(const uint8_t* rows, size_t stride, int count, uint16_t limit) {
    if (count < 2) {
        return ASSET_OK;
    }
    if (count > limit) {
        return ASSET_ERR_FORMAT;
    }
    const size_t bytes = BITS8_BYTES(limit);
    uint8_t* seen = memory_alloc(bytes, MEMORY_APP);
    if (seen == NULL) {
        return ASSET_ERR_FULL;
    }
    memset(seen, 0, bytes);
    asset_status_t status = ASSET_OK;
    for (int i = 0; i < count; i++) {
        const uint16_t index = bytes_read_u16(rows + (i * stride));
        if (bits8_get(seen, index)) {
            status = ASSET_ERR_FORMAT;
            break;
        }
        bits8_set(seen, index);
    }
    memory_free(seen);
    return status;
}

static asset_status_t
check_indices(const scene_asset_t* scene, int part, const uint8_t* rows, uint16_t count) {
    if (part == SCENE_ASSET_CAMERAS || part == SCENE_ASSET_DIRECTORS || part == SCENE_ASSET_LIGHTS
        || part == SCENE_ASSET_SKINS || part == SCENE_ASSET_ANIMATORS || part == SCENE_ASSET_POSITION_CONSTRAINTS
        || part == SCENE_ASSET_AIM_CONSTRAINTS || part == SCENE_ASSET_HINGES || part == SCENE_ASSET_BATCHES) {
        const uint16_t limit = part == SCENE_ASSET_BATCHES ? scene->renderer_count : scene->entity_count;
        return indices_unique(rows, LAYOUT[part].stride, count, limit);
    }
    return ASSET_OK;
}

static asset_status_t
check_rows(const scene_asset_t* scene) {
    for (int part = 0; part < SCENE_ASSET_PART_COUNT; part++) {
        const part_layout_t* layout = &LAYOUT[part];
        uint16_t count = 1;
        if (layout->count != SIZE_MAX) {
            memcpy(&count, (const uint8_t*)scene + layout->count, sizeof count);
        }
        const uint8_t* rows;
        memcpy(&rows, (const uint8_t*)scene + layout->view, sizeof rows);
        for (int i = 0; i < count; i++) {
            if (!row_fits(scene, part, rows + (i * layout->stride))) {
                return ASSET_ERR_FORMAT;
            }
        }
        const asset_status_t status = check_indices(scene, part, rows, count);
        if (status != ASSET_OK) {
            return status;
        }
    }
    return ASSET_OK;
}

static asset_status_t
check_header(asset_view_t entry) {
    const asset_status_t status = asset_entry_validate_version_first(entry, SCENE_ASSET_VERSION, AT_VERSION,
                                                                     SCENE_ASSET_HEADER_SIZE, ENTRY_ALIGNMENT);
    if (status != ASSET_OK) {
        return status;
    }
    const uint16_t entities = count(entry, SCENE_ASSET_NAMES);
    if (count(entry, SCENE_ASSET_TRANSFORMS) != entities || count(entry, SCENE_ASSET_PARENTS) != entities
        || count(entry, SCENE_ASSET_TURNS) != count(entry, SCENE_ASSET_PLACES) || entities == SCENE_ROW_NONE
        || count(entry, SCENE_ASSET_SETTINGS) != 1 || !asset_entry_zero(entry, AT_HEADER_PAD, SCENE_ASSET_AT_OFFSETS)) {
        return ASSET_ERR_FORMAT;
    }
    return ASSET_OK;
}

/* Aligned starts cannot fall in another part's trailing padding. */
static bool
overlaps_previous(asset_view_t entry, int part, size_t bytes) {
    const uint32_t start = part_offset(entry, part);
    for (int i = 0; i < part; i++) {
        const size_t size = count(entry, i) * LAYOUT[i].stride;
        const uint32_t previous = part_offset(entry, i);
        if (size != 0 && start < previous + size && previous < start + bytes) {
            return true;
        }
    }
    return false;
}

static asset_status_t
map_parts(asset_view_t entry, scene_asset_t* scene) {
    for (int part = 0; part < SCENE_ASSET_PART_COUNT; part++) {
        const part_layout_t* layout = &LAYOUT[part];
        const void* rows = section(entry, part, layout->stride);
        if (rows == NULL) {
            return ASSET_ERR_BOUNDS;
        }
        const uint16_t rows_count = count(entry, part);
        if (rows_count != 0 && overlaps_previous(entry, part, rows_count * layout->stride)) {
            return ASSET_ERR_FORMAT;
        }
        memcpy((uint8_t*)scene + layout->view, &rows, sizeof rows);
        if (layout->count != SIZE_MAX) {
            memcpy((uint8_t*)scene + layout->count, &rows_count, sizeof rows_count);
        }
    }
    /* The scene numbers its renderers, plain then skinned, in a uint16_t. */
    if (!parents_pad_zero(entry, scene) || scene->renderer_count + scene->skinned_renderer_count > UINT16_MAX) {
        return ASSET_ERR_FORMAT;
    }
    asset_status_t checked = check_rows(scene);
    if (checked == ASSET_OK && (!batches_cover(scene) || !director_bindings_cover(scene))) {
        checked = ASSET_ERR_FORMAT;
    }
    return checked;
}

asset_status_t
scene_asset_open(asset_view_t entry, scene_asset_t* out) {
    asset_status_t status = check_header(entry);
    if (status == ASSET_OK) {
        status = map_parts(entry, out);
    }
    if (status != ASSET_OK) {
        *out = (scene_asset_t){0};
    }
    return status;
}

r3d_batch_t
scene_asset_batch(const scene_asset_t* asset, int row, const r3d_lit_mesh_t* mesh, const r3d_copy_chunk_t* chunks) {
    const scene_asset_batch_t* batch = &asset->batches[row];
    return (r3d_batch_t){.chunks = chunks + batch->first_chunk,
                         .places = asset->places + batch->first_copy,
                         .turns = asset->turns + batch->first_copy,
                         .colour_stride = r3d_lit_mesh_colour_stride(mesh),
                         .copy_radius = r3d_batch_copy_radius(mesh),
                         .copy_count = batch->copy_count,
                         .chunk_count = (uint16_t)r3d_batch_chunks(batch->copy_count)};
}
