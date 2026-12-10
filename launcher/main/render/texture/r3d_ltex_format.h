/* r3d_ltex_format: the material texture entry's tag, layout and limits. */
#pragma once

#include "asset/asset_pack.h"

#define R3D_TEXTURE_ASSET               ASSET_TYPE('L', 'T', 'E', 'X')
#define R3D_TEXTURE_VERSION             3U
#define R3D_TEXTURE_UVS_TINT_VERSION    3U /* LUVS with a tint-only bit per triangle */
#define R3D_TEXTURE_INDEX4              1U /* 16 colours, two texels a byte, low nibble the even column */
#define R3D_TEXTURE_MASK1               2U /* 2 colours, eight texels a byte, low bit the first; texel 0 draws nothing */
#define R3D_TEXTURE_HEADER_SIZE         20U
#define R3D_TEXTURE_AT_VERSION          0U
#define R3D_TEXTURE_AT_FORMAT           2U
#define R3D_TEXTURE_AT_SIZE_LOG2        4U
#define R3D_TEXTURE_AT_LEVELS           5U
#define R3D_TEXTURE_AT_TINT             6U /* material tint in display RGB */
#define R3D_TEXTURE_TINT_RGB            3U
#define R3D_TEXTURE_AT_RESERVED         9U
#define R3D_TEXTURE_RESERVED_BYTES      3U
#define R3D_TEXTURE_AT_PALETTE_OFF      12U
#define R3D_TEXTURE_AT_TEXELS_OFF       16U
#define R3D_TEXTURE_COLOURS             16  /* INDEX4's palette, and every texture's colormap row */
#define R3D_TEXTURE_MASK1_COLOURS       2   /* colour 0 is never drawn, colour 1 every kept texel */
#define R3D_TEXTURE_PALETTE_STRIDE      4   /* r, g, b, 0 */
#define R3D_TEXTURE_ONE                 128 /* a palette channel of 1.0: the pattern may brighten its mean up to twice */
#define R3D_TEXTURE_INDEX4_PER_BYTE     2U  /* INDEX4 texels a byte */
#define R3D_TEXTURE_MASK1_PER_BYTE      8U  /* MASK1 texels a byte */
#define R3D_TEXTURE_LEVELS_MAX          R3D_TEXTURE_SIZE_LOG2_MAX
#define R3D_TEXTURE_SIZE_LOG2_MIN       1 /* INDEX4's smallest level's side, 2: one byte holds a row */
#define R3D_TEXTURE_MASK1_SIZE_LOG2_MIN 2 /* MASK1's smallest level's side, 4: a level is whole bytes */
#define R3D_TEXTURE_MASK1_MIP_KEPT      2 /* a MASK1 mip texel is kept when this many of the 2x2 above are */
#define R3D_TEXTURE_SIZE_LOG2_MAX       8 /* 256 texels a side: a span wraps u and v at 8 bits */
