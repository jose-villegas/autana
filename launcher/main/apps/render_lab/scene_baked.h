/*
 * scene_baked: a scene file drawn by its one fitted renderer.
 *
 * The shell advances the camera and draws it. A family is data
 * (baked_families.h): its scene, its renderer's name and its camera. A bake
 * whose pack mesh has textures gets a TEXTURES row for render_lab.textures
 * (render_lab_view.h).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#include "baked_families.h"
#include "lab/lab_scene.h"
#include "math/geometry/box3f.h"

/* `family`'s bake under `root`; ENTITY_NONE, with `failure` naming it, when
 * the scene lacks it. */
entity_t scene_baked_find(entity_t root, const scene_baked_t* family, char* failure, size_t size);

/* `bake`'s box in `camera`'s parent's space, where a path's orbit turns
 * (lab_path_orbit_t.room). */
box3f_t scene_baked_room(entity_t bake, entity_t camera);

/* Draws `bake` with its pack mesh's textures when `on`, plain when not. False,
 * logged, with `failure` (`size` bytes) naming the mesh for the panel, when
 * renderer_set_textured() refuses. */
bool scene_baked_set_textured(entity_t bake, bool on, char* failure, size_t size);

/* The families render_lab shows. */
extern const lab_scene_t scene_sponza;
extern const lab_scene_t scene_bistro;
