/* r3d_texture_limits: texture dimensions and mask coverage for card pages. */
#pragma once

#define R3D_TEXTURE_SIZE_LOG2_MIN       1 /* INDEX4's smallest level's side, 2: one byte holds a row */
#define R3D_TEXTURE_MASK1_SIZE_LOG2_MIN 2 /* MASK1's smallest level's side, 4: a level is whole bytes */
#define R3D_TEXTURE_MASK1_MIP_KEPT      2 /* a MASK1 mip texel is kept when this many of the 2x2 above are */
#define R3D_TEXTURE_SIZE_LOG2_MAX       8 /* 256 texels a side: a span wraps u and v at 8 bits */
