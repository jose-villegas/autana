/* entity_internal: the director binding for an entity's enabled state. */
#pragma once

#include "anim/anim_binding.h"

#define ANIM_COMPONENT_ENTITY           ASSET_TYPE('E', 'N', 'T', 'Y')
#define ENTITY_ENABLED_BEFORE_FIRST_KEY 1.0F

enum { ENTITY_FIELD_COUNT = 1 };

extern const anim_component_fields_t ENTITY_FIELDS;
