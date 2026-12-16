/*
 * r3d_texture_range: how far an LTEX colour pattern's palette reaches
 * (docs/assets/formats/LTEX.md). Apart from r3d_texture.h, whose defines are
 * in the bake key of every mesh: these are in a texture's and its colours'.
 */
#pragma once

#define R3D_TEXTURE_AT_RANGE  9U /* r, g, b: what a palette byte of 255 stands for; a mask's are 0 */
#define R3D_TEXTURE_RANGE_ONE 16 /* the pattern's mean, so a texel may brighten it up to 255 / 16 times */
