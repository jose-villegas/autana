/* The bytes an LTEX header holds after its tint: its palette's scale, the bits
 * its pattern is shifted down by, so a picture with bright strokes on a dark
 * ground can pass twice its mean; and whether it always draws, as a picture
 * standing in for geometry the bake removed must. */
#pragma once

#define R3D_TEXTURE_AT_SCALE       9U  /* u8, inside the tint's R3D_TEXTURE_TINT_BYTES */
#define R3D_TEXTURE_SCALE_MAX      7   /* where a palette channel of 1 is 1.0 */
#define R3D_TEXTURE_AT_ALWAYS      10U /* u8, 1: drawn whatever a renderer's texture switch says; else 0 */
#define R3D_TEXTURE_AT_RESERVED    11U
#define R3D_TEXTURE_RESERVED_BYTES 1U /* zero */
