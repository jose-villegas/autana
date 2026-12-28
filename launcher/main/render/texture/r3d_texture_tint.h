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
 * triangle darker than R3D_TEXTURE_TINT_DARK keeps its material: its hue
 * is noise.
 *
 * A tint takes about 1 KB, so an owner short of room merges groups first
 * (r3d_texture_tints_merge()): of a material's groups the two whose merge
 * moves the least lit area by the least hue, or a group into the material's
 * own hue, which takes no copy. Each merge has a cost, comparable between
 * meshes, so one limit over a scene's meshes takes the cheapest first.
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
#define R3D_TEXTURE_TINTS       16 /* tints a material takes at most */
#define R3D_TEXTURE_TINT_DARK   60 /* a triangle's mean r + g + b under which it keeps its material */

/* A merge limit under every cost: each group keeps its tint. */
#define R3D_TEXTURE_TINTS_WHOLE (-1.0F)

/* A mesh's tints, in one block its owner gives: material m's are tinted[first[m]]
 * up to tinted[first[m + 1]]; row[t] is triangle t's, 0 for its material,
 * else 1 + its tint of its material's. */
typedef struct r3d_texture_tints {
    const r3d_texture_t* tinted;
    const uint16_t* first; /* material_count + 1 */
    const uint8_t* row;    /* one a triangle */
    float merged;          /* the limit its groups were merged up to, or R3D_TEXTURE_TINTS_WHOLE */
} r3d_texture_tints_t;

/* Making them takes steps, so the owner places both blocks: the grouping in
 * a scratch it may give back once the tints are made, then the tints.
 * The bytes of the scratch for `texturing`, aligned for int32_t; 0 when the
 * mesh has no vertex colours or no INDEX4 material with a palette. */
size_t r3d_texture_tints_scratch_bytes(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh);

/* Groups `mesh`'s lit triangles in `scratch`; the bytes of its tints'
 * block, aligned for any type, or 0 when no lit triangle is on an INDEX4
 * material with a palette. */
size_t r3d_texture_tints_group(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh, void* scratch);

/* Prices the merges of the groups in `scratch`, for r3d_texture_tints_left(). */
void r3d_texture_tints_price(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh, void* scratch);

/* How many priced groups a merge up to cost `limit` leaves: all for a
 * R3D_TEXTURE_TINTS_WHOLE, none for FLT_MAX. */
int r3d_texture_tints_left(const r3d_mesh_texturing_t* texturing, void* scratch, float limit);

/* The bytes of a block of `tints` tints; 0 for none. */
size_t r3d_texture_tints_bytes(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh, int tints);

/* Merges the priced groups up to cost `limit`; how many are left. */
int r3d_texture_tints_merge(const r3d_mesh_texturing_t* texturing, void* scratch, float limit);

/* Makes the tints grouped in `scratch` into `block`, of the bytes the
 * grouping gave, or of what a merge after it left. The tints share the materials' texels and palettes, which
 * must outlive them. Grouping is integer arithmetic, so a host replay picks
 * what the board picked where nothing merged. */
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
