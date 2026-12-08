"""The raster's 16-bit depth encoding, read from the header that writes it (r3d_span.h): a point at view depth z
stores R3D_DEPTH_NEAREST * depth_near / z, truncated, so a larger value is nearer."""

import pathlib

import numpy as np

from build.c_header import read_define

SPAN_HEADER = pathlib.Path(__file__).resolve().parents[2] / "main" / "render" / "r3d_span.h"
R3D_DEPTH_EMPTY = read_define(SPAN_HEADER, "R3D_DEPTH_EMPTY")
R3D_DEPTH_NEAREST = read_define(SPAN_HEADER, "R3D_DEPTH_NEAREST")


def depth_step(z, depth_near):
    """How far behind view depth z the stored value first drops by one: two surfaces closer than this along a view
    ray can store the same value, and the depth test then picks between them pixel by pixel."""
    scale = R3D_DEPTH_NEAREST * depth_near
    z = np.asarray(z, dtype=np.float64)
    return z * z / np.maximum(scale - z, np.finfo(np.float64).tiny)
