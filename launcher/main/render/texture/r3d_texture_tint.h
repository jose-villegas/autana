/*
 * r3d_texture_tint: a mesh's INDEX4 materials lit in the hues of its vertex
 * light. A material's colormap lights its pattern in one hue, its tint, so
 * a red bounce on fabric would draw in the tint's grey.
 *
 * At open, each material's textured triangles group by the chromaticity of
 * their mean vertex colour, up to R3D_TEXTURE_TINTS groups (k-means). Groups
 * left empty or within TINT_MERGE of another merge, so a material in one
 * hue keeps one tint. Each group gets a copy of the material, its colormap
 * lit in the group's hue, and each triangle its nearest group: a row the
 * pipeline reads at triangle set-up. The span fill is unchanged. A
 * triangle darker than R3D_TEXTURE_TINT_DARK makes no group, its own hue
 * being noise, but takes the nearest; a black one keeps its material.
 *
 * The tints are a fact of the textures and the vertex colours together, so
 * a mesh holds its own (r3d_lit_mesh_t.tints), made from the colours it
 * draws: renderers sharing textures in other light each take theirs.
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
#define R3D_TEXTURE_TINT_DARK 60 /* a triangle's mean r + g + b under which it makes no group */

/* A mesh's tints, in one block its owner gives: material m's are tinted[first[m]]
 * up to tinted[first[m + 1]]; row[t] is triangle t's, 0 for its material,
 * else 1 + its tint of its material's. */
typedef struct r3d_texture_tints {
    const r3d_texture_t* tinted;
    const uint16_t* first; /* material_count + 1 */
    const uint8_t* row;    /* one a triangle */
} r3d_texture_tints_t;

/* Making them takes two steps, so the owner places both blocks: the grouping
 * in a scratch it may give back once the tints are made, then the tints.
 * The bytes of the scratch for `texturing`, aligned for int32_t; 0 when the
 * mesh has no vertex colours or no INDEX4 material with a palette. */
size_t r3d_texture_tints_scratch_bytes(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh);

/* Groups `mesh`'s lit triangles in `scratch`; the bytes of its tints'
 * block, aligned for any type, or 0 when no lit triangle is on an INDEX4
 * material with a palette. */
size_t r3d_texture_tints_group(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh, void* scratch);

/* Makes the tints grouped in `scratch` into `block`, of the bytes the
 * grouping gave. The tints share the materials' texels and palettes, which
 * must outlive them. Integer arithmetic, so a host replay picks what the
 * board picked. */
r3d_texture_tints_t* r3d_texture_tints_make(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh,
                                            void* scratch, void* block);

/* What triangle `triangle` of `mesh`, on chart `chart` of its cluster
 * `cluster`, draws with: its material, or that material in its tint. */
static inline const r3d_texture_t*
r3d_texture_triangle_material(const r3d_lit_mesh_t* mesh, int cluster, int chart, int triangle) {
    const r3d_mesh_texturing_t* texturing = mesh->texturing;
    const r3d_texture_tints_t* tints = mesh->tints;
    const unsigned tint = tints == NULL ? 0U : tints->row[triangle];
    if (tint == 0U) {
        return r3d_texture_chart_material(texturing, cluster, chart);
    }
    return &tints->tinted[tints->first[texturing->cluster_material[cluster][chart]] + tint - 1U];
}
