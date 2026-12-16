/*
 * baked_families: the scene files render_lab shows by their baked renderer,
 * each a family of scenes (scene_baked.h).
 */
#pragma once

#include <stdbool.h>

typedef struct {
    const char* scene;  /* the scene's id, and its pack's name */
    const char* bake;   /* the entity of the scene's fitted renderer, found at load */
    const char* camera; /* followed when the start names no camera */
    bool skip_hidden;   /* its camera skips clusters behind drawn depth: much of it hides */
    bool room;          /* its bake encloses its cameras: a finger's orbit keeps the eye within its box */
    float orbit_ahead;  /* a finger's orbit turns about the point this far ahead of the camera, in its units */
} scene_baked_t;

/* How far ahead of the eye a finger's orbit turns, in centimetres: short, so
 * the eye keeps to a street or an arcade and off the walls beside it. */
#define BAKED_ORBIT_AHEAD_CM 200.0F

/* An open street with a far plane, walked and flown over on a loop. */
#define BISTRO_SCENE         "bistro"
#define BISTRO_CAMERA        "camera"

extern const scene_baked_t baked_sponza;
extern const scene_baked_t baked_bistro;

#define BAKED_FAMILY_COUNT 2
extern const scene_baked_t* const baked_families[BAKED_FAMILY_COUNT];
