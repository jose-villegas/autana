/* renderer: an entity's mesh, and the skin that deforms it. */
#include "scene/renderer/renderer.h"

#include <string.h>

#include "core/memory.h"
#include "render/texture/r3d_texture.h"
#include "scene/scene_internal.h"

static bool always_textured(const scene_renderer_t* r);

/* The index of the entity's renderer in its scene `*scene`, or -1. */
static int
renderer_of(entity_t entity, scene_t** scene) {
    scene_row_t row;
    *scene = scene_entity_row(entity, &row);
    return *scene == NULL ? -1 : scene_renderer_index(*scene, row);
}

scene_contact_t
scene_contact_get(entity_t renderer) {
    scene_t* scene;
    const int i = renderer_of(renderer, &scene);
    return i < 0 ? (scene_contact_t){0} : scene->renderers[i].contact;
}

bool
scene_contact_masked(entity_t renderer) {
    scene_t* scene;
    const int i = renderer_of(renderer, &scene);
    if (i < 0) {
        return false;
    }
    const scene_skinned_renderer_t* skin = &scene->skinned_renderers[scene->renderers[i].entity];
    return skin->contact_mask.coverage != NULL && !skin->contact_mask_failed;
}

const char*
renderer_mesh_id(entity_t entity) {
    scene_t* scene;
    const int i = renderer_of(entity, &scene);
    if (i < 0) {
        return NULL;
    }
    return i < scene->asset.renderer_count ? scene->asset.renderers[i].mesh
                                           : scene->asset.skinned_renderers[i - scene->asset.renderer_count].mesh;
}

const r3d_lit_mesh_t*
renderer_mesh(entity_t entity) {
    scene_t* scene;
    const int i = renderer_of(entity, &scene);
    if (i < 0) {
        return NULL;
    }
    scene_skins_settle(scene);
    return &scene->renderers[i].mesh;
}

bool
renderer_reserve_lod(entity_t entity, size_t words) {
    scene_t* scene;
    const int index = renderer_of(entity, &scene);
    if (index < 0 || scene->renderers[index].batch != NULL || words > UINT32_MAX) {
        return false;
    }
    scene_renderer_t* slot = &scene->renderers[index];
    if (words <= slot->lod_words) {
        return true;
    }
    const size_t more = words - slot->lod_words;
    if (more > SIZE_MAX / sizeof(*scene->lod_bits) - scene->lod_bit_words) {
        return false;
    }
    const size_t total = scene->lod_bit_words + more;
    uint32_t* storage = scene_allocate(total * sizeof(*storage), MEMORY_INTERNAL_FIRST);
    if (storage == NULL) {
        return false;
    }
    uint32_t* next = storage;
    for (int i = 0; i < scene->renderer_count; i++) {
        scene_renderer_t* r = &scene->renderers[i];
        if (r->lod_words != 0) {
            memcpy(next, r->lod_coarse, r->lod_words * sizeof(*next));
        }
        if (i == index) {
            memset(next + r->lod_words, 0, more * sizeof(*next));
            r->lod_words = (uint32_t)words;
        }
        r->lod_coarse = r->lod_words != 0 ? next : NULL;
        if (r->batch != NULL) {
            r->batch->lod_coarse = r->lod_coarse;
        }
        next += r->lod_words;
    }
    memory_free(scene->lod_bits);
    scene->lod_bits = storage;
    scene->lod_bit_words = total;
    return true;
}

static void tint_mesh(scene_t* scene, scene_renderer_t* r);

bool
renderer_set_mesh(entity_t entity, const r3d_lit_mesh_t* mesh) {
    scene_t* scene;
    const int i = renderer_of(entity, &scene);
    if (i < 0 || i >= scene->asset.renderer_count) {
        return false;
    }
    scene_renderer_t* r = &scene->renderers[i];
    /* A batch's colours, places and spheres are its mesh's. */
    if (r->batch != NULL) {
        return false;
    }
    /* Textures `mesh` brings, the caller's, draw as given. The scene's stay
     * open: those that always draw do so on, the swap refused when they do
     * not fit the mesh or the mesh has face colours; its tiles wait to be
     * asked for again. */
    r3d_mesh_textures_t* block = r->texturing;
    const bool given = mesh->texturing != NULL && (block == NULL || mesh->texturing != &block->texturing);
    const bool always = !given && always_textured(r);
    if (always && (mesh->face_colors != NULL || !r3d_texture_texturing_fits(&block->texturing, mesh))) {
        return false;
    }
    const size_t words = r3d_lod_instance_words(mesh);
    if (words > r->lod_words) {
        return false;
    }
    r->mesh = *mesh;
    r->resident_arrays = SCENE_RESIDENT_ALL; /* the caller's arrays, drawn where they are */
    if (!given) {
        r->mesh.texturing = always ? &block->texturing : NULL;
        r->mesh.tiles_plain = always;
    }
    if (always) {
        tint_mesh(scene, r);
    }
    scene_renderer_bound(r);
    /* Another mesh's groups are not these bits': start it at its finest. */
    if (r->lod_coarse != NULL) {
        memset(r->lod_coarse, 0, sizeof(uint32_t) * words);
    }
    return true;
}

static asset_status_t
open_renderer_skin(const scene_t* scene, scene_row_t entity, const r3d_lit_mesh_t* bind, const char* id,
                   r3d_skin_t* skin) {
    const asset_status_t status = r3d_skin_open(scene->pack, id, skin);
    const scene_animator_t* animator = &scene->animators[entity];
    if (status == ASSET_OK
        && (skin->joint_count != animator->skeleton.joint_count
            || skin->vertex_count != (uint32_t)bind->vertex_count)) {
        return ASSET_ERR_FORMAT;
    }
    return status;
}

/* A lit scene's first skin takes the light transfer; with `take`, an ACTIVE
 * row takes its buffers too. False, with nothing taken, when they do not fit. */
static bool
take_skin_memory(scene_t* scene, scene_row_t row, scene_skinned_renderer_t* next, bool lit, bool take) {
    r3d_skin_light_transfer_t* transfer = NULL;
    if (lit && scene->light_transfer == NULL) {
        transfer = scene_light_transfer_take(scene);
        if (transfer == NULL) {
            return false;
        }
        scene->light_transfer = transfer;
    }
    if (take && (scene->flags[row] & SCENE_FLAG_ACTIVE) != 0 && !scene_skin_take(scene, row, next)) {
        if (transfer != NULL) {
            memory_free(transfer);
            scene->light_transfer = NULL;
        }
        return false;
    }
    return true;
}

/* Replaces the row's skin with `next`, giving the old one's buffers back. */
static void
install_skin(scene_t* scene, scene_row_t row, const scene_skinned_renderer_t* next) {
    scene_skinned_renderer_t* slot = &scene->skinned_renderers[row];
    scene_skin_give(scene, slot);
    scene->starved_count -= slot->starved;
    *slot = *next;
    scene_skin_show(scene, row);
    scene->skins_pending |= next->storage == NULL;
}

bool
scene_renderer_bind_skin(scene_t* scene, scene_row_t row, const char* id, bool take, scene_failure_t* why) {
    const int renderer = scene_renderer_index(scene, row);
    if (renderer < 0) {
        return scene_report(why, SCENE_ERR_ASSET, ASSET_ERR_NOT_FOUND, id);
    }
    /* Its normals are lit in its own frame, so a skinned renderer is a root. */
    if (scene_row_parent(scene, row) != SCENE_ROW_NONE) {
        return scene_report(why, SCENE_ERR_ASSET, ASSET_ERR_FORMAT, id);
    }
    const scene_skinned_renderer_t* old = &scene->skinned_renderers[row];
    const r3d_lit_mesh_t* bind = old->bound ? &old->bind : &scene->renderers[renderer].mesh;
    r3d_skin_t skin;
    const asset_status_t status = open_renderer_skin(scene, row, bind, id, &skin);
    if (status != ASSET_OK) {
        return scene_report(why, SCENE_ERR_ASSET, status, id);
    }
    const bool lit = scene_is_lit(scene);
    if (lit && bind->colors == NULL) {
        return scene_report(why, SCENE_ERR_ASSET, ASSET_ERR_FORMAT, SCENE_LIGHT_FAILURE_ALBEDO);
    }
    /* Keep the live slot until the replacement has all its buffers. */
    scene_skinned_renderer_t* next = scene_allocate(sizeof *next, MEMORY_PSRAM);
    if (next == NULL) {
        return scene_report(why, SCENE_ERR_MEMORY, ASSET_OK, id);
    }
    memset(next, 0, sizeof *next);
    next->bind = *bind;
    next->skin = skin;
    next->light_mode = (skin_light_mode_t)skin.lighting_mode;
    next->bound = true;
    const bool ready = take_skin_memory(scene, row, next, lit, take);
    if (ready) {
        install_skin(scene, row, next);
    }
    memory_free(next);
    return scene_report(why, ready ? SCENE_OK : SCENE_ERR_MEMORY, ASSET_OK, id);
}

bool
renderer_set_skin(entity_t entity, const char* id, scene_failure_t* why) {
    scene_row_t row;
    scene_t* scene = scene_entity_row(entity, &row);
    if (scene == NULL) {
        return scene_report(why, SCENE_ERR_ASSET, ASSET_ERR_NOT_FOUND, id);
    }
    return scene_renderer_bind_skin(scene, row, id, true, why);
}

/* Copies the texels of `block`'s materials into one app-heap block. */
static bool
copy_texels(r3d_mesh_textures_t* block) {
    size_t bytes = 0;
    for (int k = 0; k < block->texturing.material_count; k++) {
        bytes += r3d_texture_texel_bytes(&block->materials[k]);
    }
    block->texels = scene_allocate(bytes, MEMORY_APP);
    if (block->texels == NULL) {
        return false;
    }
    uint8_t* at = block->texels;
    for (int k = 0; k < block->texturing.material_count; k++) {
        at = r3d_texture_move_texels(&block->materials[k], at);
    }
    return true;
}

/* Has renderer `r`'s mesh draw its tints, and has the next draw make them
 * (scene_tints_fit()) when they were not made from the colours it draws now,
 * as a mesh swap may bring others. The colours' address is the key: colours
 * rewritten in place keep their tints. */
static void
tint_mesh(scene_t* scene, scene_renderer_t* r) {
    const bool made = r->tints != NULL && r->tints_colors == r->mesh.colors;
    r->mesh.tints = made ? r->tints : NULL;
    if (!made) {
        r->tints_colors = NULL;
        scene->tints_due = true;
    }
}

/* The textures another renderer of `scene` opened for renderer `i`'s pack mesh, or NULL. */
static r3d_mesh_textures_t*
shared_texturing(const scene_t* scene, int i) {
    const char* mesh_id = scene->asset.renderers[i].mesh;
    for (int j = 0; j < scene->asset.renderer_count; j++) {
        if (j != i && scene->renderers[j].texturing_owner && strcmp(scene->asset.renderers[j].mesh, mesh_id) == 0) {
            return scene->renderers[j].texturing;
        }
    }
    return NULL;
}

/* Gives renderer `i` of `scene` its pack mesh's textures, opened once per
 * mesh id, checked against its mesh, with their texels copied out of the
 * pack. The scene holds them, shared by its renderers, until it unloads or
 * gives them back (scene_textures_give()). */
static bool
open_texturing(scene_t* scene, int i, scene_failure_t* why) {
    scene_renderer_t* r = &scene->renderers[i];
    const char* mesh_id = scene->asset.renderers[i].mesh;
    r3d_mesh_textures_t* shared = shared_texturing(scene, i);
    if (shared != NULL) {
        if (!r3d_texture_texturing_fits(&shared->texturing, &r->mesh)) {
            return scene_report(why, SCENE_ERR_ASSET, ASSET_ERR_FORMAT, mesh_id);
        }
        r->texturing = shared;
        return scene_report(why, SCENE_OK, ASSET_OK, mesh_id);
    }
    asset_view_t uvs;
    asset_status_t status = r3d_texture_open_uvs(scene->pack, mesh_id, &uvs);
    if (status != ASSET_OK || uvs.data == NULL) {
        return scene_report(why, SCENE_ERR_ASSET, status == ASSET_OK ? ASSET_ERR_NOT_FOUND : status, mesh_id);
    }
    r3d_mesh_textures_t* block = scene_allocate(r3d_mesh_textures_bytes(&uvs), MEMORY_APP);
    if (block == NULL) {
        return scene_report(why, SCENE_ERR_MEMORY, ASSET_OK, mesh_id);
    }
    status = r3d_mesh_textures_open(&uvs, scene->pack, mesh_id, &r->mesh, block);
    if (status != ASSET_OK || !copy_texels(block)) {
        memory_free(block->texels);
        memory_free(block);
        return scene_report(why, status != ASSET_OK ? SCENE_ERR_ASSET : SCENE_ERR_MEMORY, status, mesh_id);
    }
    r->texturing = block;
    r->texturing_owner = true;
    return scene_report(why, SCENE_OK, ASSET_OK, mesh_id);
}

/* Draws renderer `i` of `scene` with its pack mesh's textures, or with only those that always draw. */
static bool
set_textured(scene_t* scene, int i, bool on, scene_failure_t* why) {
    scene_renderer_t* r = &scene->renderers[i];
    const char* mesh_id = scene->asset.renderers[i].mesh;
    if (on && r->texturing == NULL && !open_texturing(scene, i, why)) {
        return false;
    }
    r3d_mesh_textures_t* block = r->texturing;
    if (on && block->texels == NULL) {
        /* Given back: the tints made over the pack's go first, for the copies' room. Refused, they stay in the pack. */
        (void)scene_tints_drop(&scene, 1);
        scene->tints_due = true;
        (void)copy_texels(block);
    }
    /* Drawn plain a cut (MASK1) fills its whole card and a picture is blank,
     * so they never turn off, and a flat-shaded mesh, which draws plain,
     * cannot take one. Opened before a mesh swap, they must still fit the
     * mesh. */
    const bool always = always_textured(r);
    if ((always && r->mesh.face_colors != NULL)
        || ((on || always) && !r3d_texture_texturing_fits(&block->texturing, &r->mesh))) {
        return scene_report(why, SCENE_ERR_ASSET, ASSET_ERR_FORMAT, mesh_id);
    }
    /* Textures are lit by vertex colours: a flat-shaded mesh draws plain. */
    r->mesh.texturing = (on || always) && r->mesh.face_colors == NULL ? &block->texturing : NULL;
    r->mesh.tiles_plain = r->mesh.texturing != NULL && !on;
    if (r->mesh.texturing != NULL) {
        tint_mesh(scene, r);
    }
    r->changed = true;
    return scene_report(why, SCENE_OK, ASSET_OK, mesh_id);
}

bool
renderer_has_textures(entity_t entity) {
    scene_t* scene;
    const int i = renderer_of(entity, &scene);
    if (i < 0 || i >= scene->asset.renderer_count) {
        return false;
    }
    if (scene->renderers[i].texturing != NULL) {
        return true;
    }
    asset_view_t uvs;
    return r3d_texture_open_uvs(scene->pack, scene->asset.renderers[i].mesh, &uvs) == ASSET_OK && uvs.data != NULL;
}

/* Whether any of `r`'s opened textures always draws. */
static bool
always_textured(const scene_renderer_t* r) {
    const r3d_mesh_textures_t* block = r->texturing;
    return block != NULL && r3d_texture_texturing_always(&block->texturing);
}

bool
renderer_set_textured(entity_t entity, bool on, scene_failure_t* why) {
    scene_t* scene;
    const int own = renderer_of(entity, &scene);
    if (own < 0 || own >= scene->asset.renderer_count) {
        return scene_report(why, SCENE_ERR_ASSET, ASSET_ERR_NOT_FOUND, "");
    }
    if (!set_textured(scene, own, on, why)) {
        return false;
    }
    for (entity_t e = entity_next(entity, ENTITY_NONE); !handle_is_none(e); e = entity_next(entity, e)) {
        const int i = renderer_of(e, &scene);
        if (renderer_has_textures(e) && !set_textured(scene, i, on, why)) {
            return false;
        }
    }
    return true;
}

scene_failure_t
scene_renderer_open_always(scene_t* scene) {
    for (int i = 0; i < scene->asset.renderer_count; i++) {
        scene_renderer_t* r = &scene->renderers[i];
        const char* mesh_id = scene->asset.renderers[i].mesh;
        /* Only such textures are open yet: a mesh id with any open has them. */
        bool always = shared_texturing(scene, i) != NULL;
        const asset_status_t status = always ? ASSET_OK : r3d_texture_mesh_always(scene->pack, mesh_id, &always);
        if (status != ASSET_OK) {
            return scene_failure_make(SCENE_ERR_ASSET, status, mesh_id);
        }
        if (!always) {
            continue;
        }
        scene_failure_t why;
        if (r->mesh.face_colors != NULL) {
            return scene_failure_make(SCENE_ERR_ASSET, ASSET_ERR_FORMAT, mesh_id);
        }
        if (!open_texturing(scene, i, &why)) {
            return why;
        }
        r->mesh.texturing = &r->texturing->texturing;
        r->mesh.tiles_plain = true;
        tint_mesh(scene, r);
    }
    return scene_failure_make(SCENE_OK, ASSET_OK, scene->root->id);
}

/* Frees the texels' copies renderer `i` of `scene` took, drawn from the pack after; whether it had any. */
static bool
return_texels(const scene_t* scene, int i) {
    const scene_renderer_t* r = &scene->renderers[i];
    if (!r->texturing_owner || r->texturing->texels == NULL
        || r3d_mesh_textures_to_pack(scene->pack, scene->asset.renderers[i].mesh, r->texturing) != ASSET_OK) {
        return false;
    }
    memory_free(r->texturing->texels);
    r->texturing->texels = NULL;
    return true;
}

/* Has `mesh` draw without `block`, about to be freed. */
static void
forget_texturing(r3d_lit_mesh_t* mesh, const r3d_mesh_textures_t* block) {
    if (mesh->texturing == &block->texturing) {
        mesh->texturing = NULL;
        mesh->tiles_plain = false;
    }
}

/* Has renderer `i` of `scene` draw without its textures unless they always
 * draw, and frees them; whether it held any. */
static bool
return_textures(scene_t* scene, int i) {
    scene_renderer_t* r = &scene->renderers[i];
    if (r->texturing == NULL) {
        return false;
    }
    const bool always = always_textured(r);
    const bool drew_tiles = r->mesh.texturing == &r->texturing->texturing && !r->mesh.tiles_plain;
    if (drew_tiles) {
        (void)set_textured(scene, i, false, NULL);
    }
    if (!always) {
        scene_skinned_renderer_t* skin = &scene->skinned_renderers[r->entity];
        forget_texturing(&skin->bind, r->texturing);
        forget_texturing(&skin->output.mesh, r->texturing);
        scene_renderer_texturing_free(r);
    }
    return drew_tiles || !always;
}

bool
scene_textures_give(scene_t* scene, scene_textures_part_t part) {
    bool gave = scene_tints_drop(&scene, 1) && part == SCENE_TEXTURES_TINTS;
    scene->tints_due = true;
    for (int i = 0; part == SCENE_TEXTURES_TEXELS && i < scene->asset.renderer_count; i++) {
        gave |= return_texels(scene, i);
    }
    /* The renderers that share a block let go before its owner frees it. */
    for (int owners = 0; part == SCENE_TEXTURES_ALL && owners < 2; owners++) {
        for (int i = 0; i < scene->asset.renderer_count; i++) {
            gave |= scene->renderers[i].texturing_owner == (owners == 1) && return_textures(scene, i);
        }
    }
    return gave;
}

void
scene_renderer_texturing_free(scene_renderer_t* r) {
    r3d_mesh_textures_t* block = r->texturing;
    memory_free(r->tints);
    r->tints = NULL;
    r->tints_colors = NULL;
    r->mesh.tints = NULL;
    if (r->texturing_owner) {
        memory_free(block->texels);
        memory_free(block);
    }
    r->texturing = NULL;
    r->texturing_owner = false;
}
