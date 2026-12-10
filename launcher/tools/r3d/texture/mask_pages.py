"""Mask page dimensions and coverage mips shared by card scoring and LTEX encoding."""

import pathlib

from build import c_header

MASK1_SIZE_LOG2_MIN, MASK1_MIP_KEPT, SIZE_LOG2_MIN, SIZE_LOG2_MAX = c_header.read_defines(
    pathlib.Path(__file__).resolve().parents[3] / "main/render/texture/r3d_ltex_format.h",
    "R3D_TEXTURE_", ("MASK1_SIZE_LOG2_MIN", "MASK1_MIP_KEPT", "SIZE_LOG2_MIN", "SIZE_LOG2_MAX"))


def bake_inputs():
    """Reference bakes score card coverage with the MASK1 side bounds and mip threshold."""
    return MASK1_SIZE_LOG2_MIN, SIZE_LOG2_MAX, MASK1_MIP_KEPT


def size_log2_of(size, minimum=SIZE_LOG2_MIN):
    log2 = size.bit_length() - 1
    if size != 1 << log2 or not minimum <= log2 <= SIZE_LOG2_MAX:
        raise ValueError(f"texture size {size} is not a power of two from {1 << minimum} to {1 << SIZE_LOG2_MAX}")
    return log2


def mask_levels(pages_bits, levels, *, keep_any=False):
    """A mask page's coverage mips, including its base level."""
    import numpy as np

    bits = np.asarray(pages_bits, dtype=bool)
    log2 = size_log2_of(len(bits), MASK1_SIZE_LOG2_MIN)
    if bits.shape != (len(bits), len(bits)) or not 1 <= levels <= log2 - MASK1_SIZE_LOG2_MIN + 1:
        raise ValueError("MASK1 page shape or mip count is invalid")
    chain = [bits.astype(int).tolist()]
    for _ in range(1, levels):
        side = len(bits) // 2
        children = bits.reshape(side, 2, side, 2)
        bits = children.any(axis=(1, 3)) if keep_any else children.sum(axis=(1, 3)) >= MASK1_MIP_KEPT
        chain.append(bits.astype(int).tolist())
    return chain
