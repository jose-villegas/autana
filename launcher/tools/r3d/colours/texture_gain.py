"""Which of a renderer's textures bring it nearer its references: its finest level's colours are solved twice on the
training views, with every texture drawn and with none (colour_solve.py), and each texture gains the error the second
leaves over the first on the pixels that draw it. A texture can lose: the vertex colours alone already hold a surface
whose pattern is fainter than what the fit moved it by."""
import numpy as np
from scipy.ndimage import gaussian_filter

from asset.asset_pack import parse_pack
from r3d.colours.colour_solve import blended, cut_pixels, scene_cuts, solve
from r3d.colours.stored_colours import stored_colours
from r3d.reference_set import fit_sets, read_views
from render.colour_maths import lab

# Pixels both pictures blur by before they compare. Unblurred, a pattern a texel off its place counts against a texture
# that looks right. At 1, 3 and 6, the materials that gained were those that gain in the board renderer's pictures
# over 79, 80 and 64% of Bistro's textured pixels and 99.9, 99.9 and 98.9% of Sponza's.
BLUR = 3.0
BYTE_MAX = 255.0


def texture_gains(bundle, pack, references, count):
    """(views, count) summed CIE76 error each texture takes off each of `bundle`'s pictures of the training views in the
    folder `references`. `pack` (bytes) holds the same `count` textures, in one order, for every mesh it draws. Pixels the
    solve gives no weight, where a reference shows sky or a surface facing away, count for no texture."""
    stored = stored_colours(bundle)
    cuts, textures = scene_cuts(stored, parse_pack(pack))
    cut = cuts[0]
    views = read_views(references, fit_sets().training)
    seen = [weighted(cut_pixels(cut, textures, [view])) for view in views]
    plain = [pixels._replace(pattern=np.ones_like(pixels.pattern)) for pixels in seen]
    textured_rgb, plain_rgb = (solve(stored.rgb, [cut], [joined(drawn)]) for drawn in (seen, plain))
    gains = []
    for (width, height, _lens, _pose, picture, _normal), with_textures, without in zip(views, seen, plain):
        def error(pixels, rgb):
            shown = picture.reshape(-1, 3).astype(np.float64)
            shown[pixels.ray] = np.clip(blended(cut, pixels, rgb), 0, BYTE_MAX)
            return np.linalg.norm(_soft_lab(shown.reshape(height, width, 3)) - target, axis=2).ravel()[pixels.ray]

        target = _soft_lab(picture)
        drawn = cut.texture[with_textures.corner % len(cut.tris)]
        on = drawn >= 0
        less = error(without, plain_rgb) - error(with_textures, textured_rgb)
        gains.append(np.bincount(drawn[on] % count, less[on], count))
    return np.array(gains)


def gain_beyond_error(gains):
    """(count,) bool of the textures whose gain over the views of the (views, count) `gains` is more than its standard
    error: a smaller one can be a few views' luck, and a texture costs draw time in every view."""
    return gains.sum(axis=0) > gains.std(axis=0, ddof=1) * np.sqrt(len(gains))


def weighted(pixels):
    return type(pixels)(*(column[pixels.facing > 0] for column in pixels))


def joined(views):
    return type(views[0])(*(np.concatenate(column) for column in zip(*views)))


def _soft_lab(picture):
    return lab(np, gaussian_filter(np.asarray(picture, dtype=np.float64), (BLUR, BLUR, 0)) / BYTE_MAX)
