#!/usr/bin/env python3
"""Diagnose enclosed sky and estimate fitted mesh coverage with Mitsuba.

rays
    rays SCENE.scene.toml --mesh DRAWN.mesh --video FRAMES.avi --dt MS
        [--frames 0,1,2] [--against OTHER.mesh ...]
    Use a --quarter 1 host video without its HUD. Frame i samples (i+1)*dt;
    its render size is half the video size. Scalar CPU rays distinguish
    raster misses from geometry holes. Projection agreement should approach
    one; a low value means the pose, size or mesh does not match the video.
    Against meshes are front within 15% of neighbouring drawn depth, behind,
    or miss. A missing neighbour depth is reported separately as unknown.

shown
    shown SCENE.scene.toml --object OBJECT START.mesh [START.mesh ...]
    LLVM CPU first-hit rays count triangles visible in the training probe
    faces. This is
    an estimate of visibility in the training probe faces.
    Requires Mitsuba and libLLVM; rays requires no LLVM runtime.
"""
import argparse
import pathlib
import sys

import numpy as np
from scipy import ndimage

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from anim import track_host
from r3d.import_settings import load_scene, scene_mesh_renderer
from r3d.lit_mesh import finest_triangles, read_lit_mesh
from r3d.poses import camera_basis, camera_rays, flight_camera, parse_poses
from r3d.ray_query import RayQuery
from render.check_avi import read_video
from render.colour_maths import expand_565

VIDEO_SCALE = 2
PIXEL_SAMPLES = 1
PROJECTION_SAMPLES = 400
NEIGHBOUR_RADIUS_PX = 2
FRONT_DEPTH_TOLERANCE = 0.15
# Match appearance_simplify.py's default render scale.
FIT_RENDER_SCALE = 2


class FrontMesh:
    """A mesh with face planes ready for culling from a pinhole camera."""

    def __init__(self, positions, triangles, double, cut_pages=()):
        self.positions, self.triangles, self.double = positions, triangles, double
        self.cut = None
        if cut_pages:
            from r3d.fit.copies import cut_atlas

            self.cut = cut_atlas(len(triangles), cut_pages)
        a, b, c = (positions[triangles[:, corner]] for corner in range(3))
        self.anchors = a
        self.normals = np.cross(b - a, c - a)


def mesh_query(path):
    mesh = read_lit_mesh(path)
    positions, _, triangles, double, _ = finest_triangles(mesh)
    positions = positions / float(mesh.position_scale)
    return FrontMesh(positions, triangles, double.astype(bool))


def pose_rays(width, height, lens, near, pose, samples=PIXEL_SAMPLES):
    origins, directions = camera_rays(width, height, lens, pose[:3], pose[3:], samples)
    forward = camera_basis(pose[3:])[2]
    origins += directions * (near / (directions @ forward))[:, None]
    return origins, directions


def front_hits(mesh, eye, origins, directions):
    """Original triangle IDs and near-plane distances to the first drawable faces."""
    triangles = np.full(len(origins), -1, dtype=np.int64)
    depths = np.full(len(origins), np.inf)
    if not len(origins):
        return triangles, depths
    # A culled face must stay out of the intersection tree because it can share a depth with a drawable face.
    kept = np.flatnonzero(mesh.double | (np.einsum('ij,ij->i', mesh.normals, eye - mesh.anchors) > 0))
    if len(kept):
        hit_filter = None
        if mesh.cut is not None:
            from r3d.fit.copies import CutPageFilter

            hit_filter = CutPageFilter(mesh.cut, kept)
        query = RayQuery(mesh.positions, mesh.triangles[kept], hit_filter=hit_filter)
        hit, distance, tri = query.first_hits(origins, directions)
        triangles[hit] = kept[tri[hit]]
        depths[hit] = distance[hit]
    return triangles, depths


def enclosed_sky(frame, sky):
    mask = (frame == np.asarray(sky)).all(axis=2)
    seed = np.zeros_like(mask)
    seed[0] = mask[0]
    return mask, mask & ~ndimage.binary_propagation(seed, mask=mask)


def classify_against(depths, neighbours):
    result = {'front': 0, 'behind': 0, 'miss': 0, 'unknown': 0}
    for depth, nearby in zip(depths, neighbours):
        if not np.isfinite(depth):
            category = 'miss'
        elif not np.isfinite(nearby):
            category = 'unknown'
        elif depth <= nearby * (1 + FRONT_DEPTH_TOLERANCE):
            category = 'front'
        else:
            category = 'behind'
        result[category] += 1
    return result


def diagnose_frame(frame, sky, pose, lens, near, drawn, against, frame_index):
    height, width = frame.shape[:2]
    mask, enclosed = enclosed_sky(frame, sky)
    holes = np.flatnonzero(enclosed)
    origins, directions = pose_rays(width, height, lens, near, pose)
    sample = np.random.default_rng(frame_index).integers(width * height, size=PROJECTION_SAMPLES)
    neighbourhoods = []
    for y, x in zip(*np.nonzero(enclosed)):
        pixels = [yy * width + xx
                  for yy in range(max(0, y - NEIGHBOUR_RADIUS_PX), min(height, y + NEIGHBOUR_RADIUS_PX + 1))
                  for xx in range(max(0, x - NEIGHBOUR_RADIUS_PX), min(width, x + NEIGHBOUR_RADIUS_PX + 1))
                  if not mask[yy, xx]]
        neighbourhoods.append(pixels)
    wanted = np.unique(np.concatenate([holes, sample, *[np.asarray(n, dtype=int) for n in neighbourhoods]]))
    triangles, distances = front_hits(drawn, pose[:3], origins[wanted], directions[wanted])
    ids = np.full(width * height, -1, dtype=int)
    depths = np.full(width * height, np.inf)
    ids[wanted], depths[wanted] = triangles, distances
    agreement = np.mean((ids[sample] < 0) == mask.ravel()[sample])
    hits = int((ids[holes] >= 0).sum())
    print(f'frame {frame_index}: hole pixels {len(holes)}; hits {hits}; pass through {len(holes) - hits}; '
          f'projection agreement {agreement:.4f}')
    neighbours = []
    for pixels in neighbourhoods:
        values = depths[pixels]
        values = values[np.isfinite(values)]
        neighbours.append(float(np.median(values)) if len(values) else np.inf)
    for name, mesh in against:
        _, other_depths = front_hits(mesh, pose[:3], origins[holes], directions[holes])
        counts = classify_against(other_depths, neighbours)
        print(f'  {name}: ' + '; '.join(f'{key} {value}' for key, value in counts.items()))


def flythrough_poses(camera_flight, dt_ms, size, frames):
    """(width, height, lens, near, poses) of a `--quarter 1` video's first `frames` frames at render `size`:
    frame i is drawn at (i + 1) * dt_ms, so it takes poses[i + 1]."""
    camera, flight = camera_flight
    lens = camera.components["camera"]
    return parse_poses(track_host.poses(*flight, dt_ms, *size,
                                        lens.half_fov_short_tan, lens.near_z, until_ms=(frames + 1) * dt_ms,
                                        number_format='.9g'))


def rays(args, scene):
    camera_flight = flight_camera(scene)
    camera, _ = camera_flight
    rgb = camera.components["camera"].background
    sky = expand_565((rgb >> 16, (rgb >> 8) & 0xff, rgb & 0xff))
    drawn = mesh_query(args.mesh)
    against = [(str(path), mesh_query(path)) for path in args.against]
    wanted = None if args.frames is None else set(args.frames)
    found = set()
    for index, video_frame in enumerate(read_video(args.video)[1]):
        if wanted is not None and index not in wanted:
            continue
        if any(size % VIDEO_SCALE for size in video_frame.shape[:2]):
            raise ValueError('video dimensions must be divisible by the quarter-render scale')
        frame = video_frame[::VIDEO_SCALE, ::VIDEO_SCALE]
        if wanted is None and not enclosed_sky(frame, sky)[1].any():
            continue
        height, width = frame.shape[:2]
        _, _, lens, near, poses = flythrough_poses(camera_flight, args.dt, (width, height), index + 1)
        if len(poses) <= index + 1:
            raise ValueError(f'camera path has no pose for frame {index}')
        diagnose_frame(frame, sky, poses[index + 1], lens, near, drawn, against, index)
        found.add(index)
    if wanted is not None and wanted - found:
        raise ValueError(f'frames absent from video: {sorted(wanted - found)}')


def grid_rays(width, height, lens, near, pose, grid, pixels=None):
    """One ray per pixel centre of a `grid` (width, height) stretched over the pose's width x height view, as
    Rays sample a pose at the fit's render size. Optional pixels are (columns, rows)."""
    right, up, forward = camera_basis(pose[3:])
    columns, rows = grid
    xs, ys = np.meshgrid(np.arange(columns), np.arange(rows)) if pixels is None else pixels
    x, y = (xs + 0.5) / columns, (ys + 0.5) / rows
    short = min(width, height)
    directions = (forward + right * ((2 * x.ravel() - 1) * lens * width / short)[:, None]
                  + up * ((1 - 2 * y.ravel()) * lens * height / short)[:, None])
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    origins = np.asarray(pose[:3], dtype=float) + directions * (near / (directions @ forward))[:, None]
    return origins, directions


def count_shown(path, coverage, grid):
    width, height, lens, near, poses = coverage
    mesh = mesh_query(path)
    seen = np.zeros(len(mesh.triangles), bool)
    for pose in poses:
        origins, directions = grid_rays(width, height, lens, near, pose, grid)
        triangles, _ = front_hits(mesh, pose[:3], origins, directions)
        seen[triangles[triangles >= 0]] = True
    return int(seen.sum()), len(seen)


def shown(args, scene):
    job = scene_mesh_renderer(scene, args.object)
    if job is None or job.renderer.fit is None:
        raise ValueError('--object must select a fitted mesh renderer')
    from r3d.reference_set import probe_face, probe_views

    settings, camera = job.settings, scene.camera.components["camera"]
    face = probe_face(settings)
    views = probe_views(settings, scene)
    coverage = (face, face, views.face_lens, camera.near_z, views.training)
    grid = (face * FIT_RENDER_SCALE,) * 2
    for path in args.meshes:
        visible, total = count_shown(path, coverage, grid)
        print(f'{path}: triangles {total}; shown {visible}', flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    ray_parser = commands.add_parser('rays')
    ray_parser.add_argument('scene', type=pathlib.Path)
    ray_parser.add_argument('--mesh', required=True, type=pathlib.Path)
    ray_parser.add_argument('--video', required=True, type=pathlib.Path)
    ray_parser.add_argument('--dt', required=True, type=int)
    ray_parser.add_argument('--frames', type=lambda text: [int(item) for item in text.split(',')])
    ray_parser.add_argument('--against', nargs='+', action='extend', default=[], type=pathlib.Path)
    shown_parser = commands.add_parser('shown')
    shown_parser.add_argument('scene', type=pathlib.Path)
    shown_parser.add_argument('--object', required=True)
    shown_parser.add_argument('meshes', nargs='+', type=pathlib.Path)
    args = parser.parse_args(argv)
    if args.command == 'rays' and (args.dt <= 0 or args.frames is not None and any(i < 0 for i in args.frames)):
        parser.error('dt must be positive and frame indices nonnegative')
    try:
        scene = load_scene(args.scene)
        if args.command == 'rays':
            rays(args, scene)
        else:
            shown(args, scene)
    except (OSError, ValueError, RuntimeError) as error:
        print(f'pinhole_rays: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
