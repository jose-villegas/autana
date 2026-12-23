/* An LTEX palette's scale: the bits its pattern is shifted down by, so a
 * picture with bright strokes on a dark ground can pass twice its mean. */
#pragma once

#define R3D_TEXTURE_AT_SCALE       9U /* u8, inside the tint's R3D_TEXTURE_TINT_BYTES */
#define R3D_TEXTURE_SCALE_MAX      7  /* where a palette channel of 1 is 1.0 */
#define R3D_TEXTURE_AT_RESERVED    10U
#define R3D_TEXTURE_RESERVED_BYTES 2U /* zero */
