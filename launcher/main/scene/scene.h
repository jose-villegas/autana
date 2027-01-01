/*
 * scene: loads scenes into the engine's one world. Each loaded scene is a
 * subtree under its root entity; its components are reached through their
 * modules (entity, transform, renderer, skin, animator, camera, light).
 * Loading follows the asset store's: the plain call blocks, _async returns
 * the root at once and completes from the frame loop.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "asset/asset_pack.h"
#include "build/build_variant.h"
#include "core/memory.h"
#include "core/pending.h"
#include "math/geometry/box3f.h"
#include "math/linear/transformf.h"
typedef struct sh_probes sh_probes_t;
#include "scene/entity/entity.h"

typedef enum {
    SCENE_OK = 0,
    SCENE_ERR_UNKNOWN, /* the pack holds no scene of that id */
    SCENE_ERR_FULL,    /* the world has no run of entity slots long enough */
    SCENE_ERR_MEMORY,  /* the scene's block could not be allocated */
    SCENE_ERR_ASSET, /* no pack, or its entry, a mesh, its clip or an entity's placement did not open: `asset` says why */
    SCENE_ERR_UNSUPPORTED, /* the entry uses a component the runtime cannot instantiate */
} scene_status_t;

/* Why a load failed: its status, the pack's status when an entry failed,
 * and the id, table, entity or entity field it was about. */
typedef struct {
    scene_status_t status;
    asset_status_t asset;
    char what[ASSET_NAME_MAX];
} scene_failure_t;

/* Loads the scene `id` from the asset pack it names, or for scene_load_from()
 * from `pack`, which outlives it, beside any already loaded, and returns its
 * root: READY or FAILED, or ENTITY_NONE when the world holds no more. A
 * failure logs one reason. Release every root. Every ready scene draws
 * through the active camera; hide one kept for later with
 * entity_set_enabled(root, false). The id (asset_id.h) is "pack/scene" or
 * "scene" in its own pack; others fail with SCENE_ERR_ASSET, ASSET_ERR_FORMAT. */
entity_t scene_load(const char* id);
entity_t scene_load_from(const asset_pack_t* pack, const char* id);

/* Returns the root at once; the scene opens on the frame loop once its pack
 * is READY. Completion runs from the frame loop on core 0, never inside this
 * call. Owners as asset_store_load_async(): HANDLE_NONE is the running app's,
 * a token groups loads, and an entity owner ends with its scene. Until READY
 * the root can be placed and enabled, and holds nothing to find. */
entity_t scene_load_async(const char* id, pending_fn done, handle_t owner);
pending_t scene_state(entity_t root);
/* False unless the load FAILED, or a skinned entity's buffers did not fit
 * when it became active (it is not drawn until it stops being active); then
 * `why` says why. */
bool scene_failure(entity_t root, scene_failure_t* why);
/* Suppresses completion; before READY also frees partial work. READY keeps its scene. */
void scene_cancel(entity_t root);
/* Unloads the scene in any state: its entities are refused from now on. If
 * its camera was the active one, nothing is drawn. */
void scene_release(entity_t root);

/* Selects an arena lender while no scene is loaded. NULL uses individually
 * freed heap allocations. Returns the previous lender. */
memory_take_fn scene_set_take(memory_take_fn take);

/* Whether the latest scene compose made a picture. */
bool scene_composed(void);

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Keep the existing picture if the next compose cannot draw every active renderer. */
void scene_compose_require_complete(bool required);

typedef enum { SCENE_VALUE_TRANSFORM, SCENE_VALUE_LENS, SCENE_VALUE_ENABLED } scene_value_t;

/* True when an authored writer owns any field in this value. */
bool scene_value_driven(entity_t entity, scene_value_t value);
/* Parents must scale evenly to keep their descendants' world TRS exact. */
bool scene_local_scale_fits(entity_t entity, const transformf_t* local);
#endif

/* The world box around everything the scene holding `entity` (its root or
 * any entity below) draws now, its active renderers with a mesh, a sky or
 * backdrop mesh among them; empty when it draws nothing or is not READY. */
box3f_t scene_bounds(entity_t entity);
/* scene_bounds() without the backdrops: the part of the scene a viewer goes
 * round, not the ground or sky that reaches the horizon behind it. */
box3f_t scene_bounds_no_backdrop(entity_t entity);

/* While paused nothing advances or draws, as if no camera were active, and
 * the camera stays where it was; for an app drawing its own full screen. */
void scene_set_paused(bool paused);

/* While held no scene's clocks advance, animators and directors alike, and
 * every frame still draws: a camera can be moved about a frozen picture. An
 * animator's or a director's own pause is left as it is. */
void scene_hold_time(bool hold);

/* Borrowed until changed or unloaded; NULL restores flat ambient. Only a loaded root accepts it. */
void scene_set_probes(entity_t root, const sh_probes_t* probes);
/* Borrowed until this root is unloaded. */
const sh_probes_t* scene_probes(entity_t root);

#define SCENE_CONTACT_STRENGTH_DEFAULT 0.75F

typedef enum { SCENE_CONTACT_BLOB, SCENE_CONTACT_FEET, SCENE_CONTACT_SILHOUETTE } scene_contact_shape_t;

typedef struct {
    float ground_y;
    float strength;
    scene_contact_shape_t shape;
    bool warp;
} scene_contact_t;

/* Ground-plane contact shadows for this renderer; zero strength disables them. Contact must be non-NULL. */
void scene_set_contact(entity_t renderer, const scene_contact_t* contact);

/* An entity without a renderer returns a disabled contact shadow. */
scene_contact_t scene_contact_get(entity_t renderer);

/* Whether the renderer's silhouette mask is built, from its first drawn frame
 * with a SILHOUETTE contact; without one (no memory) it casts a blob. */
bool scene_contact_masked(entity_t renderer);
