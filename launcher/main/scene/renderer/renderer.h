/* renderer: the mesh an entity draws, static or skinned. */
#pragma once

#include <stdbool.h>

#include "render/r3d_instance.h"
#include "scene/scene.h"

/* The mesh the entity draws, and its pack id; NULL when it draws none. */
const r3d_lit_mesh_t* renderer_mesh(entity_t entity);
const char* renderer_mesh_id(entity_t entity);

/* Reserve a slot's LOD capacity during scene setup, before replacing its mesh. */
bool renderer_reserve_lod(entity_t entity, size_t words);

/* The renderer draws `mesh` instead of the one it loaded: a run-time mesh
 * the caller keeps alive for the scene's life. It keeps a copy of the view:
 * call again when a rebuild changes its counts. A mesh with no nodes draws
 * nothing. False when the entity has no renderer or a skinned one, whose
 * mesh its animator writes, when `mesh` has more levels of detail than the
 * coarse bits opened for the loaded mesh hold, or when textures that always
 * draw cannot take `mesh`. Textures `mesh` brings draw. */
bool renderer_set_mesh(entity_t entity, const r3d_lit_mesh_t* mesh);

/* Skins the entity's renderer with the pack's skin `skin_id`, posed by its
 * skeleton animator (animator_set_clips()). False, and `why`, which may be
 * NULL, says why, when it cannot. */
bool renderer_set_skin(entity_t entity, const char* skin_id, scene_failure_t* why);

/* Draws the entity's static renderer, and every textured one under it, with
 * its pack mesh's textures when `on`, else plain but for those that always
 * draw: a cut (MASK1) and a picture standing in for geometry. They stay open
 * until the scene unloads or a draw short of memory frees them, so keep no
 * copy of renderer_mesh() past a draw. False, `why` saying so unless NULL,
 * without a static renderer or textures, or when some do not open or fit;
 * those before keep the change. */
bool renderer_set_textured(entity_t entity, bool on, scene_failure_t* why);

/* Whether the entity's static renderer's pack mesh has textures for
 * renderer_set_textured(), on or off; read from the pack, nothing opened. */
bool renderer_has_textures(entity_t entity);
