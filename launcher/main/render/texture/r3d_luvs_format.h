/* r3d_luvs_format: the LUVS mesh UVs, charts and material references. */
#pragma once

#include "asset/asset_pack.h"

#define R3D_TEXTURE_NONE                   0xFFU /* a chart with no material: it and every later chart of its cluster unused */
#define R3D_TEXTURE_UV_SHIFT               4 /* a stored UV is 1/16 texel */
#define R3D_TEXTURE_CHARTS                 2
#define R3D_TEXTURE_PLAIN                  0U /* a triangle's code drawn with its vertex colours alone; else 1 + its chart */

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
