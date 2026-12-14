"""colour_maths: the colour conversions the render tools and the r3d fit share.

`lab` is the colour space every dE is measured in; `expand_565` is the 24-bit colour a 16-bit
framebuffer shows. The sRGB transfer function (IEC 61966-2-1) and OKLab (Ottosson 2020) mirror the
image package's colour/srgb.h and colour/oklab.h, channels last. Kept apart from render_compare.py so
the fit and reference bakes depend on these alone, not on that tool's CLI and sheet code.
"""
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "device"))
import gfx_color  # noqa: E402  (path must be set up first)

# The colour space every ΔE here is measured in: gamma-2.2 RGB, linear sRGB
# primaries to XYZ, and the D65 white CIELAB is relative to.
GAMMA = 2.2
BLUR_SIGMA = 6
SRGB_TO_XYZ = ((0.4124564, 0.3575761, 0.1804375), (0.2126729, 0.7151522, 0.0721750), (0.0193339, 0.1191920, 0.9503041))
D65_WHITE = (0.95047, 1.0, 1.08883)

# srgb.h's defines, as literals: reading them from the header would put the header reader in every bake's key.
SRGB_ENCODED_CUTOFF, SRGB_LINEAR_CUTOFF, SRGB_SLOPE, SRGB_OFFSET, SRGB_GAMMA = 0.04045, 0.0031308, 12.92, 0.055, 2.4
SRGB_BYTE_MAX = 255
_LINEAR_TO_LMS = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
                           [0.2119034982, 0.6806995451, 0.1073969566],
                           [0.0883024619, 0.2817188376, 0.6299787005]])
_LMS_TO_OKLAB = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
                          [1.9779984951, -2.4285922050, 0.4505937099],
                          [0.0259040371, 0.7827717662, -0.8086757660]])
_OKLAB_TO_LMS = np.array([[1.0, 0.3963377774, 0.2158037573],
                          [1.0, -0.1055613458, -0.0638541728],
                          [1.0, -0.0894841775, -1.2914855480]])
_LMS_TO_LINEAR = np.array([[4.0767416621, -3.3077115913, 0.2309699292],
                           [-1.2684380046, 2.6097574011, -0.3413193965],
                           [-0.0041960863, -0.7034186147, 1.7076147010]])


def expand_565(rgb):
    """The 24-bit colour a 16-bit framebuffer shows for rgb: a tuple of three
    values, or an integer array with the channels last."""
    if isinstance(rgb, tuple):
        return tuple(int(value) for value in expand_565(np.array(rgb)))
    return np.stack(gfx_color.expand(rgb[..., 0] >> 3, rgb[..., 1] >> 2, rgb[..., 2] >> 3), axis=-1)


def lab(xp, rgb, floor=0.0):
    """CIELAB (D65) of gamma-encoded 0..1 colours, channels last, with `xp`
    NumPy or PyTorch. `floor` clamps the colours first, which keeps a
    gradient finite at black."""
    if floor:
        rgb = xp.clip(rgb, floor, 1.0)
    as_array = np.asarray if xp is np else (lambda values: xp.as_tensor(values, dtype=rgb.dtype, device=rgb.device))
    scaled = rgb**GAMMA @ as_array(SRGB_TO_XYZ).T / as_array(D65_WHITE)
    delta = 6 / 29
    cube_root = np.cbrt(scaled) if xp is np else xp.clip(scaled, delta**3, None) ** (1.0 / 3.0)
    f = xp.where(scaled > delta**3, cube_root, scaled / (3 * delta**2) + 4 / 29)
    return xp.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def same_size(a, b):
    if a.size != b.size:
        raise ValueError("size %dx%d vs %dx%d" % (*a.size, *b.size))


def _lab(picture):
    """CIELAB (D65) from this project's gamma-encoded RGB images."""
    return lab(np, np.asarray(picture.convert("RGB"), dtype=float) / SRGB_BYTE_MAX)


def delta_e76(a, b):
    """Per-pixel CIE76 ΔE for two equal-sized RGB pictures."""
    same_size(a, b)
    return np.linalg.norm(_lab(a) - _lab(b), axis=2)


def blurred_delta_e(render, reference):
    """The per-pixel blurred CIE76 map, before averaging over the picture or a region."""
    from PIL import ImageFilter

    blur = ImageFilter.GaussianBlur(BLUR_SIGMA)
    return delta_e76(render.convert("RGB").filter(blur), reference.convert("RGB").filter(blur))


def srgb_decode(encoded):
    """Encoded sRGB in [0, 1] to linear light."""
    encoded = np.asarray(encoded, np.float64)
    return np.where(encoded <= SRGB_ENCODED_CUTOFF, encoded / SRGB_SLOPE,
                    ((encoded + SRGB_OFFSET) / (1 + SRGB_OFFSET)) ** SRGB_GAMMA)


def srgb_encode(linear):
    """Linear light to encoded sRGB, clamped to [0, 1] first."""
    linear = np.clip(np.asarray(linear, np.float64), 0.0, 1.0)
    return np.where(linear <= SRGB_LINEAR_CUTOFF, linear * SRGB_SLOPE,
                    (1 + SRGB_OFFSET) * linear ** (1 / SRGB_GAMMA) - SRGB_OFFSET)


def srgb_encode_byte(linear):
    """Linear light to the nearest 8-bit encoded channel, as srgbf_encode_byte rounds it."""
    return np.floor(srgb_encode(linear) * SRGB_BYTE_MAX + 0.5).astype(np.int64)


def oklab_from_linear(linear):
    """Linear sRGB to OKLab (l, a, b), unscaled: white is (1, 0, 0)."""
    return np.cbrt(np.asarray(linear, np.float64) @ _LINEAR_TO_LMS.T) @ _LMS_TO_OKLAB.T


def oklab_to_linear(lab):
    """OKLab to linear sRGB; out-of-gamut colours fall outside [0, 1] for the caller to clamp or reject."""
    return (np.asarray(lab, np.float64) @ _OKLAB_TO_LMS.T) ** 3 @ _LMS_TO_LINEAR.T
