"""The raster's 16-bit depth encoding, read from the header that writes it (r3d_span.h): a point at view depth z
stores R3D_DEPTH_NEAREST * depth_near / z, truncated, so a larger value is nearer."""

import pathlib

import numpy as np

from build.c_header import read_define

SPAN_HEADER = pathlib.Path(__file__).resolve().parents[2] / "main" / "render" / "r3d_span.h"
R3D_DEPTH_EMPTY = read_define(SPAN_HEADER, "R3D_DEPTH_EMPTY")
R3D_DEPTH_NEAREST = read_define(SPAN_HEADER, "R3D_DEPTH_NEAREST")


def inverse_depth_step(distance, near):
    """Model-space width of one code toward the far end, clamped to the near plane."""
    z = np.maximum(distance, near)
    denominator = R3D_DEPTH_NEAREST * near - z
    return np.divide(z * z, denominator, out=np.zeros_like(z, dtype=float), where=denominator > 0)
