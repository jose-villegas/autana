"""Far-level metadata and selection in increasing projected error."""

from dataclasses import dataclass, replace

import numpy as np

from r3d.batch.copy_batches import FAR_AXIAL, FAR_CARDS, FAR_VIEWS, f32_up
from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES


def fixed_plane(kind):
    """Whether the level uses Schaufler's fixed-plane parallax bound."""
    return kind != FAR_AXIAL


@dataclass(frozen=True)
class FarLevel:
    kind: int
    shape: dict
    error: float
    views: int
    symmetric: bool
    deviation: float = 0.0
    silhouette: float = 0.0
    depth: float = 0.0
    openness: float = 0.0
    view_of: object = None

    def shapes(self):
        if self.kind != FAR_VIEWS:
            return (self.shape,)
        shape = self.shape
        count = len(QUAD_CORNERS)
        return tuple(dict(shape, positions=positions, tris=QUAD_TRIANGLES, vertex_uvs=uvs, pages=[shape['pages'][page]], page_of_card=[0])
                     for positions, uvs, page in zip(shape['positions'].reshape(-1, count, 3),
                                                     shape['vertex_uvs'].reshape(-1, count, 2),
                                                     shape['page_of_card'], strict=True))

    def view(self, direction):
        if self.view_of is None:
            return 0
        direction = np.asarray(direction, dtype=float)
        length = np.linalg.norm(direction)
        return self.view_of(direction / length) if length else 0


def shape_sphere(carved):
    positions = carved['positions']
    centre = (positions.min(axis=0) + positions.max(axis=0)) / 2
    return centre, float(np.linalg.norm(positions - centre, axis=1).max())


def with_switch_error(level, carved, switch_px, limit_px):
    """Raise the error to keep the level within its measured switch height."""
    if switch_px is None:
        return level
    _, radius = shape_sphere(carved)
    return replace(level, error=max(level.error, limit_px * 2 * radius / switch_px))


def far_chain(candidates, measure, *, carved=None, limit_px=0.0) -> list[FarLevel]:
    kept = []
    for level in candidates:
        if level is None:
            continue
        switch = measure(level)
        if switch is not None:
            if carved is not None:
                level = with_switch_error(level, carved, switch, limit_px)
                level = replace(level, error=f32_up(level.error))
            if not kept or level.error > kept[-1].error:
                kept.append(level)
        del level
    return kept
