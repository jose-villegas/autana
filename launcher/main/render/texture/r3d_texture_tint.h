/*
 * r3d_texture_tint: a mesh's INDEX4 materials lit in the hues of its vertex
 * light. A material's colormap lights its pattern in one hue, its tint, so
 * a red bounce on fabric would draw in the tint's grey.
 *
 * At open, each material's textured triangles group by the chromaticity of
 * their mean vertex colour, up to R3D_TEXTURE_TINTS groups (k-means). Groups
 * left empty or within TINT_MERGE of another merge, so a material in one
 * hue keeps one tint. Each group gets a copy of the material, its colormap
 * lit in the group's hue: the mesh's tints (r3d_texture_tints_t). A mesh
 * then gets a tint row, each triangle's nearest tint, which the pipeline
 * reads at triangle set-up; the span fill is unchanged. A triangle darker
 * than R3D_TEXTURE_TINT_DARK keeps its material: its hue is noise.
 *
 * The tints belong to the textures; a row belongs to the vertex colours it
 * was taken from, so each renderer sharing the textures takes its own.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "render/r3d_lit_mesh.h"
#include "render/texture/r3d_texture.h"

/* Here, not in r3d_texture.h: the asset tools read that header's defines,
 * and a bake's key hashes them. */
#define R3D_TEXTURE_TINTS     16 /* tints a material takes at most */
#define R3D_TEXTURE_TINT_DARK 60 /* a triangle's mean r + g + b under which it keeps its material */

/* Where the tints and rows come from and go back to. */
typedef struct {
    void* (*take)(size_t bytes); /* aligned for any type, or NULL */
    void (*give)(void* block);
} r3d_texture_tint_heap_t;

/* Makes `block`'s tints from `mesh`'s vertex colours into block->tints,
 * pointed at by block->texturing.tints. None when the mesh has no vertex
 * colours or no lit triangle on an INDEX4 material with a palette: true
 * with block->tints NULL. False when the heap refuses. Integer arithmetic,
 * so a host replay picks what the board picked. */
bool r3d_mesh_textures_tint(r3d_mesh_textures_t* block, const r3d_lit_mesh_t* mesh, r3d_texture_tint_heap_t heap);

/* Takes `mesh`'s tint row over `texturing`'s tints into `*row`, one byte a
 * triangle: 0 for its material, else 1 + its nearest tint of the
 * material's. `*row` is NULL when `texturing` has no tints or the mesh no
 * vertex colours. False when the heap refuses. */
bool r3d_texture_tint_row(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh,
                          r3d_texture_tint_heap_t heap, uint8_t** row);
