/*
 * r3d_instance: one mesh drawn through its affine model matrix, the
 * position in column 3. Its 3x3 part has a positive determinant, so no
 * triangle turns inside out. No model draws the mesh as it is. A world box,
 * when given, holds the mesh where it sits (r3d_lit_mesh_world_bounds()):
 * an instance whose box is outside the picture skips its lens and its walk.
 * A mesh with levels of detail draws the level its coarse bits pick
 * (render/lod/r3d_lod.h), which persist from frame to frame; without them it
 * draws its finest. A batch of copies draws through r3d_batch_draw_t
 * (render/batch/r3d_batch.h).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "math/geometry/box3f.h"
#include "math/linear/mat4f.h"
#include "render/r3d_lit_mesh.h"

/* A backdrop's depth is encoded with this share of the picture's depth_near,
 * as if it were 1 / R3D_BACKDROP_DEPTH_GAIN times as far as it is. A surface
 * in front of it then stores at least that many times its depth, its encoding a
 * whole 16-bit step apart while the backdrop is nearer than
 * (1 - R3D_BACKDROP_DEPTH_GAIN) R3D_DEPTH_NEAREST depth_near; what lies more
 * than that factor behind it stays hidden. */
#define R3D_BACKDROP_DEPTH_GAIN   0.5F

#define R3D_INSTANCE_ALL_CLUSTERS (-1)

typedef struct {
    const r3d_lit_mesh_t* mesh;
    const mat4f_t* model;        /* NULL: drawn as it is */
    const box3f_t* world_bounds; /* NULL: culled from the mesh's own root */
    uint32_t* lod_coarse;        /* r3d_lod_instance_words(mesh) words, or NULL: the finest level */
    bool backdrop;               /* drawn at R3D_BACKDROP_DEPTH_GAIN of the picture's depth scale */
    int16_t cluster;             /* R3D_INSTANCE_ALL_CLUSTERS or one selected cluster */
} r3d_instance_t;
