"""Measure how a prototype's silhouette varies as the eye circles its up axis."""

import numpy as np

from r3d.cards import SYMMETRY_ELEVATIONS_DEGREES, SYMMETRY_PIXELS, SYMMETRY_TOLERANCE, SYMMETRY_TURNS
from r3d.cards.choose import plane_axes
from r3d.poses import camera_rays

# Eye distance in sphere radii gives each view the same perspective.
EYE_RADII = 3.0


def rotational_difference(query, centre, radius, up, turns=SYMMETRY_TURNS, pixels=SYMMETRY_PIXELS) -> float:
    """Largest share of pixels with different coverage from azimuth zero at the same elevation.

    The comparison uses coverage only, without comparing the albedo of the hits.
    """
    up = np.asarray(up, dtype=float)
    up = up / np.linalg.norm(up)
    across, tangent = plane_axes(up)
    # Cast with camera_rays' +Y up, then place the rays in the prototype's frame.
    frame = np.stack([across, up, -tangent])
    distance = EYE_RADII * radius
    lens = radius / np.sqrt(distance ** 2 - radius ** 2)
    angles = np.linspace(0, 2 * np.pi, turns, endpoint=False)
    difference = 0.0
    for elevation in np.radians(SYMMETRY_ELEVATIONS_DEGREES):
        for turn, azimuth in enumerate(angles):
            offset = np.array([np.cos(elevation) * np.cos(azimuth), np.sin(elevation),
                               np.cos(elevation) * np.sin(azimuth)])
            origins, directions = camera_rays(pixels, pixels, lens, offset * distance, -offset, 1)
            hit, _, _ = query.first_hits(centre + origins @ frame, directions @ frame)
            if turn == 0:
                reference = hit
            else:
                difference = max(difference, float(np.mean(hit != reference)))
    return difference


def is_symmetric(difference) -> bool:
    return difference <= SYMMETRY_TOLERANCE
