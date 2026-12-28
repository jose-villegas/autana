"""The camera poses file tools/anim/track_host.py writes: `size W H`,
`lens TAN NEAR`, then one `pose EYE_XYZ FORWARD_XYZ` line per sample."""

import pathlib

from r3d.import_settings import flight_camera, flight_clip  # noqa: F401 - the path tools' name for it


WORLD_UP = (0.0, 1.0, 0.0)


def read_poses(path):
    """Read a track sampler pose file as (width, height, lens, near, poses)."""
    return parse_poses(pathlib.Path(path).read_text())


def parse_poses(text):
    """read_poses for the file's text."""
    import numpy as np

    width, height, lens, near, rows = parse_pose_rows(text)
    return width, height, lens, near, [np.array(row, dtype=float) for row in rows]


def parse_pose_rows(text):
    """Parse poses text as (width, height, lens, near, six-float tuples), without NumPy."""
    width = height = None
    lens = near = None
    poses = []
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        if fields[0] == "size" and len(fields) == 3:
            width, height = map(int, fields[1:])
        elif fields[0] == "lens" and len(fields) == 3:
            lens, near = map(float, fields[1:])
        elif fields[0] == "pose" and len(fields) == 7:
            poses.append(tuple(float(value) for value in fields[1:]))
        else:
            raise ValueError("invalid pose line: " + line)
    if width is None or lens is None or not poses:
        raise ValueError("poses need size, lens and at least one pose")
    return width, height, lens, near, poses


def focal_px(width, height, lens):
    """Pixels per world unit at unit view depth."""
    return min(width, height) / (2 * lens)


def camera_basis(forward):
    """(right, up, forward) unit vectors of a camera looking along `forward`
    with world +y up: the frame reference_render.py casts its rays in."""
    import numpy as np

    forward = np.asarray(forward, dtype=float)
    forward = forward / np.linalg.norm(forward)
    right = np.cross(forward, WORLD_UP)
    length = np.linalg.norm(right)
    right = right / length if length else np.array([1., 0., 0.])
    return right, np.cross(right, forward), forward


def camera_rays(width, height, lens, eye, forward, samples, margin=0, *, pixels=None, offset=(0.5, 0.5)):
    """One pinhole ray per subpixel, ordered in pixel-sized groups; `margin`
    widens the view by that many pixels on each side. `offset` is the
    fractional (x, y) position within each subpixel, from its top left."""
    import numpy as np

    right, up, forward = camera_basis(forward)
    if pixels is None:
        x, y = np.meshgrid(np.arange(-margin, width + margin), np.arange(-margin, height + margin))
    else:
        y, x = np.divmod(pixels, width + 2 * margin)
        x, y = x - margin, y - margin
    grid = np.arange(samples)
    ox, oy = np.meshgrid((grid + offset[0]) / samples, (grid + offset[1]) / samples)
    x = (x[..., None] + ox.ravel()).reshape(-1)
    y = (y[..., None] + oy.ravel()).reshape(-1)
    short = min(width, height)
    horizontal = lens * width / short
    vertical = lens * height / short
    direction = forward + right * ((2 * x / width - 1) * horizontal)[:, None]
    direction += up * ((1 - 2 * y / height) * vertical)[:, None]
    direction /= np.linalg.norm(direction, axis=1, keepdims=True)
    return np.repeat(np.asarray(eye, dtype=float)[None, :], len(direction), axis=0), direction


def sample_camera_path(animation, node, every_ms, width, height, lens, near):
    """The poses of camera node `node` in the clip a NAME.anim.toml names,
    every `every_ms` over the clip, as read_poses returns them; sampled by
    tools/anim/track_host.py, which runs the device's sampler over the clip's
    TRCK entry."""
    import numpy as np

    width, height, lens, near, rows = sample_camera_rows(animation, node, every_ms, width, height, lens, near)
    return width, height, lens, near, [np.array(row, dtype=float) for row in rows]


def path_poses(camera_flight, size, every_ms):
    """The poses along a camera's bound flight every `every_ms` at `size`."""
    camera, flight = camera_flight
    lens = camera.components["camera"]
    return sample_camera_path(*flight, every_ms, *size, lens.half_fov_short_tan, lens.near_z)


def sample_camera_rows(animation, node, every_ms, width, height, lens, near):
    """Sample a camera path as parse_pose_rows returns it, without NumPy."""
    from anim import track_host

    return parse_pose_rows(track_host.poses(animation, node, every_ms, width, height, lens, near))
