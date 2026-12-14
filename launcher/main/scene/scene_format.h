/* scene_format: the SCNE file layout stored in an asset pack.
 * tools/r3d/scene_asset.py writes it; the rows are in scene_asset.h. */
#pragma once

#include "asset/asset_pack.h"
#include "render/batch/r3d_batch.h"

#define SCENE_ASSET                                           ASSET_TYPE('S', 'C', 'N', 'E')
#define SCENE_ASSET_VERSION                                   9U
#define SCENE_LIGHT_KIND_DIRECTIONAL                          1U
#define SCENE_LIGHT_MODE_REALTIME                             0U
#define SCENE_LIGHT_MODE_BAKED                                1U
#define SCENE_ASSET_DEFAULT_CLIP_NONE                         0xFFFFU
#define SCENE_ASSET_COLOUR_SET_OWN                            0xFFFFU
/* A renderers row flag: its mesh is drawn as a backdrop (R3D_BACKDROP_DEPTH_GAIN). */
#define SCENE_RENDERER_BACKDROP                               0x0001U
#define SCENE_ASSET_PARENT_ROOT                               0xFFFFU /* an entity_parents row: no parent */
#define SCENE_ASSET_FAR_NONE                                  0xFFFFU
#define SCENE_ASSET_HEADER_SIZE                               128U
#define SCENE_ASSET_AT_COUNTS                                 2U
#define SCENE_ASSET_AT_OFFSETS                                44U
/* A names row: the name's name_hash(), then the name, NUL padded. */
#define SCENE_ASSET_NAME_SIZE                                 36U
#define SCENE_ASSET_NAME_AT_HASH                              0U
#define SCENE_ASSET_NAME_AT_TEXT                              4U

#define SCENE_ASSET_DIRECTOR_BINDINGS_MAX                     255U
#define SCENE_ASSET_DIRECTOR_SIZE                             40U
#define SCENE_ASSET_DIRECTOR_AT_ENTITY                        0U
#define SCENE_ASSET_DIRECTOR_AT_BINDING_FIRST                 2U
#define SCENE_ASSET_DIRECTOR_AT_BINDING_COUNT                 4U
#define SCENE_ASSET_DIRECTOR_AT_WRAP                          5U
#define SCENE_ASSET_DIRECTOR_AT_FLAGS                         6U
#define SCENE_ASSET_DIRECTOR_AT_PAD                           7U
#define SCENE_ASSET_DIRECTOR_AT_CLIP                          8U

#define SCENE_ASSET_DIRECTOR_BINDING_SIZE                     8U
#define SCENE_ASSET_DIRECTOR_BINDING_AT_TRACK                 0U
#define SCENE_ASSET_DIRECTOR_BINDING_AT_ENTITY                4U
#define SCENE_ASSET_DIRECTOR_BINDING_AT_PAD                   6U

#define SCENE_ASSET_DIRECTOR_PLAY                             1U

#define SCENE_CONSTRAINT_SOURCES_MAX                          4U
#define SCENE_CONSTRAINT_WEIGHT_MIN                           0
#define SCENE_CONSTRAINT_WEIGHT_MAX                           1
#define SCENE_ASSET_WORLD_UP_OBJECT_NONE                      0xFFFFU

#define SCENE_ASSET_POSITION_CONSTRAINT_SIZE                  24U
#define SCENE_ASSET_POSITION_CONSTRAINT_AT_ENTITY             0U
#define SCENE_ASSET_POSITION_CONSTRAINT_AT_BINDING_MODE       2U
#define SCENE_ASSET_POSITION_CONSTRAINT_AT_SOURCE_COUNT       3U
#define SCENE_ASSET_POSITION_CONSTRAINT_AT_SOURCE_FIRST       4U
#define SCENE_ASSET_POSITION_CONSTRAINT_AT_PAD                6U
#define SCENE_ASSET_POSITION_CONSTRAINT_AT_WEIGHT             8U
#define SCENE_ASSET_POSITION_CONSTRAINT_AT_TRANSLATION_OFFSET 12U

#define SCENE_ASSET_AIM_CONSTRAINT_SIZE                       64U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_ENTITY                  0U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_WORLD_UP_TYPE           2U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_SOURCE_COUNT            3U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_SOURCE_FIRST            4U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_WORLD_UP_OBJECT         6U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_WEIGHT                  8U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_AIM_VECTOR              12U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_UP_VECTOR               24U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_WORLD_UP_VECTOR         36U
#define SCENE_ASSET_AIM_CONSTRAINT_AT_ROTATION_OFFSET         48U

#define SCENE_ASSET_CONSTRAINT_SOURCE_SIZE                    8U
#define SCENE_ASSET_CONSTRAINT_SOURCE_AT_TARGET               0U
#define SCENE_ASSET_CONSTRAINT_SOURCE_AT_WEIGHT               4U

#define SCENE_ASSET_BIND_WORLD_SPACE                          0U
#define SCENE_ASSET_BIND_LOCK_TO_TARGET                       1U
#define SCENE_ASSET_BIND_LOCK_TO_TARGET_WITH_WORLD_UP         2U

#define SCENE_ASSET_WORLD_UP_SCENE_UP                         0U
#define SCENE_ASSET_WORLD_UP_OBJECT_UP                        1U
#define SCENE_ASSET_WORLD_UP_OBJECT_ROTATION_UP               2U
#define SCENE_ASSET_WORLD_UP_VECTOR                           3U
#define SCENE_ASSET_WORLD_UP_NONE                             4U

#define SCENE_ASSET_HINGE_SIZE                                28U
#define SCENE_ASSET_HINGE_AT_ENTITY                           0U
#define SCENE_ASSET_HINGE_AT_PAD                              2U
#define SCENE_ASSET_HINGE_AT_AXIS                             4U
#define SCENE_ASSET_HINGE_AT_MIN                              16U
#define SCENE_ASSET_HINGE_AT_MAX                              20U
#define SCENE_ASSET_HINGE_AT_ANGLE                            24U
#define SCENE_ASSET_AIM_ROTATION_TOLERANCE                    0.0001F
#define SCENE_ASSET_HINGE_AXIS_TOLERANCE                      0.0001F

#define SCENE_FAR_VIEWS                                       R3D_FAR_VIEWS
#define SCENE_FAR_CARDS                                       R3D_FAR_CARDS
#define SCENE_FAR_AXIAL                                       R3D_FAR_AXIAL

typedef enum {
    SCENE_ASSET_NAMES,
    SCENE_ASSET_TRANSFORMS,
    SCENE_ASSET_RENDERERS,
    SCENE_ASSET_CAMERAS,
    SCENE_ASSET_LIGHTS,
    SCENE_ASSET_SKINS,
    SCENE_ASSET_ANIMATORS,
    SCENE_ASSET_CLIPS,
    SCENE_ASSET_SETTINGS,
    SCENE_ASSET_PARENTS, /* u16 per entity: its parent, lower than itself, or SCENE_ASSET_PARENT_ROOT */
    SCENE_ASSET_BATCHES, /* one per renderer that draws copies of its mesh */
    SCENE_ASSET_CHUNKS,  /* each batch's chunks in turn, R3D_BATCH_CHUNK_COPIES copies each */
    SCENE_ASSET_PLACES,  /* each copy's position and colour set, what the cull reads */
    SCENE_ASSET_TURNS,   /* each copy's rotation, read for copies the cull keeps */
    SCENE_ASSET_FARS,    /* linked far levels */
    SCENE_ASSET_DIRECTORS,
    SCENE_ASSET_DIRECTOR_BINDINGS,
    SCENE_ASSET_POSITION_CONSTRAINTS,
    SCENE_ASSET_AIM_CONSTRAINTS,
    SCENE_ASSET_CONSTRAINT_SOURCES,
    SCENE_ASSET_HINGES,
    SCENE_ASSET_PART_COUNT
} scene_asset_part_t;
