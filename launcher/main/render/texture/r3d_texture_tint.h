/*
 * r3d_texture_tint: a mesh's INDEX4 materials lit in the hues of its vertex
 * light. A material's colormap lights its pattern in one hue, its tint, so
 * a bounce off a red curtain would draw in the tint's grey. At texturing
 * open, each material's textured triangles group by the chromaticity of
 * their mean vertex colour into up to R3D_TEXTURE_TINTS groups (k-means), and
 * each group gets a copy of the material with its colormap lit in the
 * group's hue. A triangle draws with its group's copy, so the span fill
 * is unchanged. A triangle darker than R3D_TEXTURE_TINT_DARK keeps its
 * material: its hue is noise.
 */
#pragma once

#include <stddef.h>

#include "render/r3d_lit_mesh.h"
#include "render/texture/r3d_texture.h"

/* Here, not in r3d_texture.h: the asset tools read that header's defines,
 * and a bake's key hashes them. */
#define R3D_TEXTURE_TINTS     16 /* tints a material takes at most */
#define R3D_TEXTURE_TINT_DARK 60 /* a triangle's mean r + g + b under which it keeps its material */

/* Bytes r3d_texture_tint() fills for `texturing` on `mesh`; 0 when no
 * triangle takes a tint: no vertex colours, or no INDEX4 material with a
 * palette. */
size_t r3d_texture_tint_bytes(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh);

/* Fills `block`, r3d_texture_tint_bytes() long and aligned for a pointer,
 * with the tinted copies of `texturing`'s materials and each triangle's
 * tint, and points `texturing` at them. The materials' palettes must still
 * be readable; the copies share their texels. Integer arithmetic only, so a
 * host replay picks what the board picked. */
void r3d_texture_tint(r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh, void* block);
