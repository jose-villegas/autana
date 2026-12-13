/* scene_capybara_sponza: the capybara's run down Sponza's atrium under a third-person camera. */
#pragma once

#include "lab/lab_scene.h"

#include <stdbool.h>

/* The tunable capybara_sponza.contact_strength: how dark the runners' contact
 * shadows are, in percent of full (scene_contact_t.strength); 0 casts none.
 * The scene's own look starts faint. */
#define CAPYBARA_SPONZA_CONTACT_PERCENT_DEFAULT 10
#define CAPYBARA_SPONZA_CONTACT_PERCENT_FULL    100

extern const lab_scene_t scene_capybara_sponza;

bool scene_capybara_sponza_contact_set_percent(int percent);
