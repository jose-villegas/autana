#include "baked_families.h"

#include "sponza_content.h"

const scene_baked_t baked_sponza = {.scene = SPONZA_SCENE,
                                    .bake = "atrium_fitted_full",
                                    .camera = SPONZA_CAMERA,
                                    .room = true,
                                    .orbit_ahead = SPONZA_ORBIT_AHEAD_CM};
const scene_baked_t baked_bistro = {.scene = BISTRO_SCENE,
                                    .bake = "street_fitted_full",
                                    .camera = BISTRO_CAMERA,
                                    .skip_hidden = true,
                                    .orbit_ahead = BISTRO_ORBIT_AHEAD_CM};

const scene_baked_t* const baked_families[BAKED_FAMILY_COUNT] = {&baked_sponza, &baked_bistro};
