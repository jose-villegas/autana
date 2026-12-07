/* test_scene_director: shares the scene suite's SCNE and rig fixture writers. */
#pragma once

#include <stdbool.h>

#include "test_pack.h"

#define SCENE_TEST_DIRECTOR_ID "director"
#define SCENE_TEST_STATIC_ID   "static_scene"

uint8_t* scene_test_director_entry(test_pack_t* pack, uint8_t* bytes, size_t capacity, const uint16_t* counts,
                                   const size_t* sizes, bool property);
