"""Pack lit opening quads into independent cut texture palettes."""

import numpy as np

from r3d.cards.emit import cut_batches
from r3d.cards.openings.pockets import Pocket
from r3d.objects.instances import Instance

# Output entry prefix for opening cards.
SHAPE_NAME = "opening"
# Cards carry baked light in their texture; the mesh material label is unused.
TEXTURED_MATERIAL = 0


def opening_shape(pockets: list[Pocket], captures: list[tuple[np.ndarray, np.ndarray]],
                  *, tonemap_white: float, name: str = SHAPE_NAME) -> dict:
    """Emit the openings in source coordinates, one cut texture batch per pocket."""
    batches = []
    for pocket, (mask, linear) in zip(pockets, captures, strict=True):
        plane = pocket.hole.plane
        lo_u, lo_v, hi_u, hi_v = pocket.hole.box
        # The wall's raster axes face inward. Reverse its u axis for the quad's outward winding.
        quad = dict(c=(plane.d0 - pocket.card_depth) * plane.n, a=-plane.u, b=plane.v, n=plane.n,
                    lo=np.array([-hi_u, lo_v]), hi=np.array([-lo_u, hi_v]))
        # Match light.to_srgb8's tone map for the linear texture palette.
        mapped = linear / (1.0 + linear * tonemap_white)
        batches.append(([mask[:, ::-1]], [mapped[:, ::-1]], [quad]))
    placement = Instance(0, np.eye(3), np.zeros(3), False, 0.)
    return cut_batches(name, TEXTURED_MATERIAL, batches, placement)
