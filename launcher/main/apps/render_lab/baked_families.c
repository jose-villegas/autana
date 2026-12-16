#include "baked_families.h"

#include "sponza_content.h"

const scene_baked_t baked_sponza = {SPONZA_SCENE, "atrium_fitted_full", SPONZA_CAMERA, false,
                                    true,         BAKED_ORBIT_AHEAD_CM};
const scene_baked_t baked_bistro = {BISTRO_SCENE, "street_fitted_full", BISTRO_CAMERA, true,
                                    false,        BAKED_ORBIT_AHEAD_CM};

const scene_baked_t* const baked_families[BAKED_FAMILY_COUNT] = {&baked_sponza, &baked_bistro};
