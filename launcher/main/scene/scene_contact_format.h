/* scene_contact_format: the contact shadow (scene_contact_t) in the flags of a
 * SCNE renderers or skinned renderers row (scene_asset.h). Its own header, as
 * every define of scene_format.h is an input of every mesh bake's key. */
#pragma once

#define SCENE_RENDERER_CONTACT_SHAPE_SHIFT   4U
#define SCENE_RENDERER_CONTACT_SHAPE_MASK    0x0030U
#define SCENE_RENDERER_CONTACT_PERCENT_SHIFT 8U /* its strength in percent, 0 for no shadow */
#define SCENE_RENDERER_CONTACT_PERCENT_MASK  0x7F00U
#define SCENE_RENDERER_CONTACT_PERCENT_MAX   100U
#define SCENE_RENDERER_CONTACT_BLOB          0U
#define SCENE_RENDERER_CONTACT_FEET          1U
#define SCENE_RENDERER_CONTACT_SILHOUETTE    2U
