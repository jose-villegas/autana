/*
 * r3d_texture: a tiled 4-bit indexed material texture multiplied by a
 * mesh's baked vertex light. The texture holds its material's albedo pattern
 * around its mean, so a vertex colour keeps its meaning, the surface's mean
 * lit colour, and the pattern only modulates it. A 1-bit mask texture cuts
 * a triangle instead: its texel 0 draws nothing, as a foliage card's holes.
 *
 * A texture is an LTEX pack entry (docs/assets/formats/LTEX.md). Textured
 * spans fill with r3d_span's own edge walk, so a textured triangle covers
 * exactly the pixels a plain one would. It also defines the LUVS entry
 * (docs/assets/formats/LUVS.md) that marks a mesh's textured triangles, their
 * charts and UVs.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "asset/asset_pack.h"
#include "math/linear/vec2f.h"
#include "render/r3d_lit_mesh.h"
#include "render/r3d_span.h"

#define R3D_TEXTURE_ASSET               ASSET_TYPE('L', 'T', 'E', 'X')
#define R3D_TEXTURE_VERSION             1U
#define R3D_TEXTURE_INDEX4              1U /* 16 colours, two texels a byte, low nibble the even column */
#define R3D_TEXTURE_MASK1               2U /* 2 colours, eight texels a byte, low bit the first; texel 0 draws nothing */
#define R3D_TEXTURE_HEADER_SIZE         20U
#define R3D_TEXTURE_AT_VERSION          0U
#define R3D_TEXTURE_AT_FORMAT           2U
#define R3D_TEXTURE_AT_SIZE_LOG2        4U
#define R3D_TEXTURE_AT_LEVELS           5U
#define R3D_TEXTURE_AT_TINT             6U /* r, g, b: the hue the colormap lights the pattern with; then 3 zero bytes */
#define R3D_TEXTURE_TINT_RGB            3U /* the tint's r, g, b */
#define R3D_TEXTURE_TINT_BYTES          6U /* the tint and its zero padding */
#define R3D_TEXTURE_AT_PALETTE_OFF      12U
#define R3D_TEXTURE_AT_TEXELS_OFF       16U
#define R3D_TEXTURE_COLOURS             16  /* INDEX4's palette, and every texture's colormap row */
#define R3D_TEXTURE_MASK1_COLOURS       2   /* colour 0 is never drawn, colour 1 every kept texel */
#define R3D_TEXTURE_PALETTE_STRIDE      4   /* r, g, b, 0 */
#define R3D_TEXTURE_ONE                 128 /* a palette channel of 1.0: the pattern may brighten its mean up to twice */
#define R3D_TEXTURE_SIZE_LOG2_MIN       1   /* INDEX4's smallest level's side, 2: one byte holds a row */
#define R3D_TEXTURE_MASK1_SIZE_LOG2_MIN 2   /* MASK1's smallest level's side, 4: a level is whole bytes */
#define R3D_TEXTURE_MASK1_MIP_KEPT      2   /* a MASK1 mip texel is kept when this many of the 2x2 above are */
#define R3D_TEXTURE_INDEX4_PER_BYTE     2U  /* INDEX4 texels a byte */
#define R3D_TEXTURE_MASK1_PER_BYTE      8U  /* MASK1 texels a byte */
#define R3D_TEXTURE_SIZE_LOG2_MAX       8   /* 256 texels a side: a span wraps u and v at 8 bits */
#define R3D_TEXTURE_LEVELS_MAX          R3D_TEXTURE_SIZE_LOG2_MAX
/* A vertex colour's luminance as the light level reads it: BT.601 weights
 * in 1/256. */
#define R3D_TEXTURE_LUMA_R              77
#define R3D_TEXTURE_LUMA_G              150
#define R3D_TEXTURE_LUMA_B              29
#define R3D_TEXTURE_LUMA_SHIFT          8
/* Light levels of the colormap light: level 0 is black, the last the
 * vertex light whose luminance is 255. */
#define R3D_TEXTURE_LIGHT_LEVELS        32

typedef struct {
    const uint8_t* texels[R3D_TEXTURE_LEVELS_MAX]; /* each level, row-major, r3d_texture_level_bytes() long */
    uint8_t format;                                /* R3D_TEXTURE_INDEX4 or R3D_TEXTURE_MASK1 */
    uint8_t size_log2;                             /* level 0's side */
    uint8_t levels;                                /* level 0 and its mips, each half the last */
    const uint8_t* palette;                        /* the asset's, while it stays open; NULL when not known */
    /* Panel RGB565 of each colour's albedo at each light level: a span
     * reads one a pixel. A streamer may point `texels` elsewhere: the span
     * fill reads them only through this struct, at a triangle's set-up. */
    uint16_t colormap[R3D_TEXTURE_LIGHT_LEVELS][R3D_TEXTURE_COLOURS];
} r3d_texture_t;

/* Fills `texture` from `asset`, pointing into it for the texels, so it must
 * outlive the texture, after checking the header and every level against
 * the entry. On failure `texture` is zeroed. */
asset_status_t r3d_texture_from_asset(const asset_view_t* asset, r3d_texture_t* texture);

/* Rebuilds `texture`'s colormap from its palette, lit in the hue `tint` as
 * the asset's own tint lights it at open. Needs its palette. */
void r3d_texture_light(r3d_texture_t* texture, const uint8_t tint[3]);

/* The same for the entry named `id` in `pack`. */
asset_status_t r3d_texture_open(const asset_pack_t* pack, const char* id, r3d_texture_t* texture);

/* The bytes of every level of `texture`. */
size_t r3d_texture_texel_bytes(const r3d_texture_t* texture);

/* Copies every level of `texture` to `to`, r3d_texture_texel_bytes() of
 * them, and points the texture there: texels in the memory their owner
 * chose rather than wherever the entry was read. Returns the byte after
 * the copy. */
uint8_t* r3d_texture_move_texels(r3d_texture_t* texture, uint8_t* to);

/* Texels a byte of `format`. */
static inline uint32_t
r3d_texture_texels_per_byte(unsigned format) {
    return format == R3D_TEXTURE_MASK1 ? R3D_TEXTURE_MASK1_PER_BYTE : R3D_TEXTURE_INDEX4_PER_BYTE;
}

/* Palette colours of `format`. */
static inline int
r3d_texture_colours(unsigned format) {
    return format == R3D_TEXTURE_MASK1 ? R3D_TEXTURE_MASK1_COLOURS : R3D_TEXTURE_COLOURS;
}

/* Bytes of a `format` level `side_log2` texels a side. */
static inline uint32_t
r3d_texture_level_bytes(unsigned format, int side_log2) {
    return (1U << (2 * side_log2)) / r3d_texture_texels_per_byte(format);
}

/* r3d_span_triangle() with a texture: the same coverage and depth test,
 * capped at the nearest-vertex depth limit when target->skip_hidden. The level
 * is chosen once per triangle from the texels a pixel steps. A MASK1 texel 0
 * leaves its pixel. The target's writers follow each span it drew. Returns
 * false, drawing nothing, for an INDEX4 level from
 * target->texture_far_level on (0: none), which
 * r3d_span_textured_triangle() draws untextured. */
bool r3d_span_textured_fill(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                            const r3d_span_vertex_t* c, const vec2f_t uv[3], const r3d_texture_t* texture);

/* r3d_span_textured_fill(), and a far level it leaves to
 * r3d_span_triangle_mean(). Inline, so the textured fill's frame is gone
 * before the solid fill's stacks up. */
static inline __attribute__((always_inline)) void
r3d_span_textured_triangle(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                           const r3d_span_vertex_t* c, const vec2f_t uv[3], const r3d_texture_t* texture) {
    if (r3d_span_textured_fill(target, a, b, c, uv, texture)) {
        return;
    }
    r3d_span_triangle_mean(target, a, b, c);
}

/* The pixels between u and v's divides by depth that r3d_span_textured_fill()
 * uses for a triangle `side` pixels across its longest side, `extent` texels
 * across it, inverse depth z_far..z_near: 0 to step affine, when divide_px is 0
 * or the bend stays under affine_bend texels; else divide_px, doubled up to
 * RENDER_TEXTURE_DIVIDE_PX_MAX while one segment's own bend would stay under it. */
int r3d_texture_segment_px(int divide_px, float affine_bend, float extent, float z_near, float z_far, float side);

/* A mesh's textures, set on r3d_lit_mesh_t.texturing: up to
 * R3D_TEXTURE_CHARTS charts per cluster, each a material, a UV per vertex
 * per chart, and a code per triangle naming the chart it draws with. The
 * rest of the cluster draws plain, as do a blended cluster's INDEX4 charts. */
#define R3D_TEXTURE_NONE     0xFFU /* a chart with no material: it and every later chart of its cluster unused */
#define R3D_TEXTURE_UV_SHIFT 4     /* a stored UV is 1/16 texel */
#define R3D_TEXTURE_CHARTS   2
#define R3D_TEXTURE_PLAIN    0U /* a triangle's code drawn with its vertex colours alone; else 1 + its chart */

typedef struct r3d_mesh_texturing {
    /* In 1/16 texel of level 0, whole sides dropped: each vertex's on
     * chart 0 at its index, a cluster's chart 1 ones at vertex + its shift. */
    const int16_t (*uvs)[2];
    const uint8_t (*cluster_material)[R3D_TEXTURE_CHARTS]; /* an index into `materials`, or R3D_TEXTURE_NONE */
    const int32_t* cluster_shift;                          /* where chart 1's UVs sit from the vertex index */
    const uint8_t* triangle_code;                          /* R3D_TEXTURE_UVS_CODE_BITS per triangle */
    const r3d_texture_t* materials;
    int material_count;
    /* The counts of the mesh it was made for, and of its UVs. */
    uint32_t vertex_count, cluster_count, triangle_count, uv_count;
    /* Its materials lit in the mesh's hues (r3d_texture_tint.h), or NULL. */
    const struct r3d_texture_tints* tints;
} r3d_mesh_texturing_t;

/* A mesh's materials lit in its vertex light's hues: material m's tints are
 * tinted[first[m]] up to tinted[first[m + 1]], each with the chromaticity a
 * triangle's nearest picks (r3d_texture_tint.h). */
typedef struct r3d_texture_tints {
    const r3d_texture_t* tinted;
    const int16_t (*chroma)[3];
    const uint16_t* first; /* material_count + 1 */
} r3d_texture_tints_t;

/* A mesh's texturing is an LUVS pack entry beside its LMSH
 * (docs/assets/formats/LUVS.md): the UVs, each cluster's chart 1 shift,
 * each cluster's materials, then the triangle codes. Material k is the
 * mesh's LTEX sibling <mesh id>R3D_TEXTURE_MATERIAL_SUFFIX<k>. */
#define R3D_TEXTURE_UVS_ASSET              ASSET_TYPE('L', 'U', 'V', 'S')
#define R3D_TEXTURE_UVS_VERSION            2U
#define R3D_TEXTURE_UVS_HEADER_SIZE        36U
#define R3D_TEXTURE_UVS_AT_VERSION         0U
#define R3D_TEXTURE_UVS_AT_MATERIAL_COUNT  2U
#define R3D_TEXTURE_UVS_AT_VERTEX_COUNT    4U
#define R3D_TEXTURE_UVS_AT_CLUSTER_COUNT   8U
#define R3D_TEXTURE_UVS_AT_TRIANGLE_COUNT  12U
#define R3D_TEXTURE_UVS_AT_UV_COUNT        16U /* the vertices' and the chart 1 UVs after them */
#define R3D_TEXTURE_UVS_AT_UVS_OFF         20U
#define R3D_TEXTURE_UVS_AT_SHIFTS_OFF      24U
#define R3D_TEXTURE_UVS_AT_CLUSTERS_OFF    28U /* the cluster materials */
#define R3D_TEXTURE_UVS_AT_TRIANGLES_OFF   32U /* the triangle codes */
#define R3D_TEXTURE_UVS_CODE_BITS          2U
#define R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE 4U
#define R3D_TEXTURE_UVS_NAME_SUFFIX        ".uvs"
#define R3D_TEXTURE_MATERIAL_SUFFIX        ".t"
#define R3D_TEXTURE_MATERIALS_MAX          R3D_TEXTURE_NONE

/* The materials LUVS entry `uvs` names, after checking its header; 0 when
 * the header is malformed. */
int r3d_texture_uvs_material_count(const asset_view_t* uvs);

/* An absent LUVS sibling leaves uvs->data NULL with ASSET_OK. */
asset_status_t r3d_texture_open_uvs(const asset_pack_t* pack, const char* mesh_id, asset_view_t* uvs);

/* Whether mesh `mesh_id` in `pack` has an LUVS sibling naming a MASK1
 * material, in `cuts`; false without one. A cut is coverage, not shading, so
 * such a mesh never draws plain. Opens only the material headers. Any status
 * but ASSET_OK leaves `cuts` false and says which sibling is malformed. */
asset_status_t r3d_texture_mesh_cuts(const asset_pack_t* pack, const char* mesh_id, bool* cuts);

/* Whether any of `texturing`'s materials is MASK1. */
bool r3d_texture_texturing_cuts(const r3d_mesh_texturing_t* texturing);

/* Whether `texturing` fits `mesh`: the counts it was made for, and every
 * triangle's chart and UVs inside them. */
bool r3d_texture_texturing_fits(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh);

/* Fills `texturing` from LUVS entry `uvs` of mesh `mesh_id`, `mesh`, after
 * checking it against the mesh, opening each material's LTEX sibling from
 * `pack` into `materials`, `capacity` long. On failure `texturing` is
 * zeroed. */
asset_status_t r3d_texture_texturing_from_asset(const asset_view_t* uvs, const asset_pack_t* pack, const char* mesh_id,
                                                const r3d_lit_mesh_t* mesh, r3d_texture_t* materials, int capacity,
                                                r3d_mesh_texturing_t* texturing);

/* A pack mesh's textures in one block: its texturing, then the materials it
 * names. `texels` is the owner's copy of their texels, NULL while they stay
 * in the pack. */
typedef struct r3d_mesh_textures {
    r3d_mesh_texturing_t texturing;
    uint8_t* texels;
    void* tints; /* the block texturing.tints points into, or NULL */
    r3d_texture_t materials[];
} r3d_mesh_textures_t;

/* Bytes of the r3d_mesh_textures_t that holds LUVS entry `uvs`'s materials. */
size_t r3d_mesh_textures_bytes(const asset_view_t* uvs);

/* Fills `block`, r3d_mesh_textures_bytes(uvs) long, from LUVS entry `uvs` as
 * r3d_texture_texturing_from_asset() does, with `texels` NULL. */
asset_status_t r3d_mesh_textures_open(const asset_view_t* uvs, const asset_pack_t* pack, const char* mesh_id,
                                      const r3d_lit_mesh_t* mesh, r3d_mesh_textures_t* block);

/* Triangle `triangle`'s code: R3D_TEXTURE_PLAIN, or 1 + the chart it draws with. */
static inline unsigned
r3d_texture_triangle_code(const r3d_mesh_texturing_t* texturing, int triangle) {
    const unsigned at = (unsigned)triangle % R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE;
    return (texturing->triangle_code[(unsigned)triangle / R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE]
            >> (at * R3D_TEXTURE_UVS_CODE_BITS))
           & ((1U << R3D_TEXTURE_UVS_CODE_BITS) - 1U);
}

/* The material texture of chart `chart` of cluster `cluster`. */
static inline const r3d_texture_t*
r3d_texture_chart_material(const r3d_mesh_texturing_t* texturing, int cluster, int chart) {
    return &texturing->materials[texturing->cluster_material[cluster][chart]];
}

/* What triangle `triangle` of `mesh`, on chart `chart` of its cluster
 * `cluster`, draws with: its material, or that material lit in the
 * triangle's tint (mesh->triangle_tint). */
static inline const r3d_texture_t*
r3d_texture_triangle_material(const r3d_lit_mesh_t* mesh, int cluster, int chart, int triangle) {
    const r3d_mesh_texturing_t* texturing = mesh->texturing;
    const unsigned tint = mesh->triangle_tint == NULL ? 0U : mesh->triangle_tint[triangle];
    if (tint == 0U || texturing->tints == NULL) {
        return r3d_texture_chart_material(texturing, cluster, chart);
    }
    const r3d_texture_tints_t* tints = texturing->tints;
    return &tints->tinted[tints->first[texturing->cluster_material[cluster][chart]] + tint - 1U];
}

/* Luminance of an RGB colour, in its channels' units. */
static inline int
r3d_texture_luma(int r, int g, int b) {
    return ((R3D_TEXTURE_LUMA_R * r) + (R3D_TEXTURE_LUMA_G * g) + (R3D_TEXTURE_LUMA_B * b)) >> R3D_TEXTURE_LUMA_SHIFT;
}

/* Vertex `vertex`'s UV in level-0 texels of chart `chart` of its cluster
 * `cluster`. */
vec2f_t r3d_texture_uv(const r3d_mesh_texturing_t* texturing, int cluster, int chart, int vertex);
