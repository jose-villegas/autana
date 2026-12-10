#!/usr/bin/env python3
"""Draw source objects beside the textured far levels used by the board.

    python launcher/tools/r3d/cards/octahedral/orbit.py SCENE.scene.toml --object NAME
        --config FIGURES.toml --out OUT.gif
"""

import argparse
from pathlib import Path
import sys
import tomllib

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'render'))

from docs.figures import save_gif  # noqa: E402
from docs.plot_style import GIF_FPS, GIF_FRAMES, GIF_MILLISECONDS_PER_SECOND  # noqa: E402
from r3d.batch.copy_batches import FAR_AXIAL, FAR_KIND_NAMES  # noqa: E402
from r3d.cards.far_chain import shape_sphere  # noqa: E402
from r3d.cards.impostor import MASK_CUT, projected_mask_levels  # noqa: E402
from r3d.cards.views import PLANE_AXES, UP_AXIS  # noqa: E402
from r3d.cards.volume import replace_with_cards  # noqa: E402
from r3d.geometry import compact  # noqa: E402
from r3d.import_settings import load_scene, scene_mesh_renderer  # noqa: E402
from r3d.light import AlphaTest, encode_srgb8  # noqa: E402
from r3d.mesh_import import bake_geometry, far_candidates  # noqa: E402
from r3d.mesh_source import load_source, with_triangles  # noqa: E402
from r3d.objects.instances import Instance, place  # noqa: E402
from r3d.poses import camera_rays, focal_px  # noqa: E402
from r3d.ray_query import RayQuery  # noqa: E402
from render_compare import still_sheet  # noqa: E402

ORBIT_PIXELS = 160  # each panel's side
ORBIT_DISTANCE = 3.0  # the eye's distance from the prototype's centre, in sphere radii
ORBIT_ELEVATION_DEGREES = 20  # the eye's height above the centre, as an angle
BACKGROUND = 255  # the panels' white


def eyes(centre, radius):
    """GIF_FRAMES eye positions evenly around the up axis, ORBIT_ELEVATION_DEGREES above the centre."""
    elevation = np.radians(ORBIT_ELEVATION_DEGREES)
    turns = 2 * np.pi * np.arange(GIF_FRAMES) / GIF_FRAMES
    offsets = np.zeros((GIF_FRAMES, 3))
    offsets[:, PLANE_AXES[0]] = np.cos(elevation) * np.cos(turns)
    offsets[:, PLANE_AXES[1]] = np.cos(elevation) * np.sin(turns)
    offsets[:, UP_AXIS] = np.sin(elevation)
    return centre + ORBIT_DISTANCE * radius * offsets


def lens_for(eye, centre, radius):
    distance = np.linalg.norm(centre - eye)
    return radius / np.sqrt(distance ** 2 - radius ** 2)


def trace(query, eye, centre, radius, turn=None):
    """Trace the orbit camera, optionally moving its rays into a card's unturned frame."""
    lens = lens_for(eye, centre, radius)
    direction = centre - eye
    origin, ray = camera_rays(ORBIT_PIXELS, ORBIT_PIXELS, lens, eye, direction / np.linalg.norm(direction), 1)
    if turn is not None:
        matrix, pivot = turn
        origin, ray = place(origin - pivot, matrix, pivot), place(ray, matrix, 0)
    hit, along, tri = query.first_hits(origin, ray)
    return hit, tri[hit], origin[hit] + ray[hit] * along[hit, None]


def picture(hit, colours):
    """The panel's pixels: the 8-bit `colours` where hit, white elsewhere."""
    pixels = np.full((ORBIT_PIXELS * ORBIT_PIXELS, 3), BACKGROUND, dtype=np.uint8)
    pixels[hit] = np.asarray(colours).astype(np.uint8)
    return pixels.reshape(ORBIT_PIXELS, ORBIT_PIXELS, 3)


class Drawn:
    """Trace the packed page texels of the selected far level."""

    def __init__(self, src, level, copy):
        self.src, self.level, self.copy = src, level, copy
        self.shapes = level.shapes()
        self.views = {}
        self.mips = {}

    def query(self, index):
        if index not in self.views:
            shape = self.shapes[index]
            nothing = np.zeros(len(self.src.tri_v), dtype=bool)
            cards = replace_with_cards(self.src, shape, [self.copy], nothing, nearest=True, mask_mips=True)
            self.views[index] = RayQuery(cards.p, cards.tri_v, hit_filter=AlphaTest(cards, MASK_CUT))
        return self.views[index]

    def draw(self, eye, centre, radius):
        local = np.linalg.solve(self.copy.linear, eye - self.copy.position)
        index = self.level.view(local)
        horizontal = np.hypot(*local[list(PLANE_AXES)])
        turn = None
        if horizontal and (self.level.symmetric or self.level.kind == FAR_AXIAL):
            sine, cosine = local[list(PLANE_AXES)] / horizontal
            inverse_yaw = np.array([[cosine, 0, -sine], [0, 1, 0], [sine, 0, cosine]])
            matrix = self.copy.linear @ inverse_yaw @ np.linalg.inv(self.copy.linear)
            pivot = self.copy.position
            turn = matrix, pivot
        base = self.query(index)
        model = base.hit_filter.source
        corners = model.p[model.tri_v]
        sides = np.array([model.textures[material].size[0] for material in model.tri_m])
        texels = model.uv[model.tri_t] * sides[:, None, None]
        level_count = len(self.shapes[index]['pages'][0].levels)
        # Rays are traced in the unturned frame, but the mip footprint uses the camera's world-up basis.
        if turn is not None:
            corners = place(corners.reshape(-1, 3) - pivot, np.linalg.inv(matrix), pivot).reshape(corners.shape)
        focal = focal_px(ORBIT_PIXELS, ORBIT_PIXELS, lens_for(eye, centre, radius))
        mips = projected_mask_levels(corners, texels, eye, centre, focal, np.finfo(float).eps, level_count)
        query = base
        if mips.any():
            key = index, tuple(mips)
            if key not in self.mips:
                mip_model = with_triangles(model, model.tri_v, model.tri_t, model.tri_m + mips)
                self.mips[key] = RayQuery(model.p, model.tri_v, hit_filter=AlphaTest(mip_model, MASK_CUT))
            query = self.mips[key]
        hit, tri, points = trace(query, eye, centre, radius, turn)
        colours = encode_srgb8(query.hit_filter.rgba(tri, points)[:, :3])
        return Image.fromarray(picture(hit, colours))


class OrbitRow:
    """One source and the far levels shown alongside it, at a shared orbit pose."""

    def __init__(self, label, source, copy, levels, keep_alpha):
        self.label = label
        self.source = RayQuery(source.p, source.tri_v, hit_filter=AlphaTest(source, keep_alpha))
        self.centre, self.radius = shape_sphere(dict(positions=source.p))
        self.levels = [(FAR_KIND_NAMES[level.kind], Drawn(source, level, copy)) for level in levels]

    def panels(self, eye):
        hit, tri, points = trace(self.source, eye, self.centre, self.radius)
        albedo = self.source.hit_filter.rgba(tri, points, linear_albedo=True)[:, :3]
        source = Image.fromarray(picture(hit, encode_srgb8(albedo)))
        return [(f'{self.label} · source', source),
                *((label, drawn.draw(eye, self.centre, self.radius)) for label, drawn in self.levels)]


def source_row(src, names):
    """Join the named source parts, retaining their individual materials and UVs."""
    owners = [src.object_names.index(name) for name in names]
    use = np.isin(src.tri_o, owners)
    positions, tris = compact(src.p, src.tri_v[use])
    colors = None if src.colors is None else src.colors[np.unique(src.tri_v[use])]
    return with_triangles(src, tris, src.tri_t[use], src.tri_m[use], p=positions, colors=colors,
                          tri_o=np.full(len(tris), owners[0]))


def orbit_rows(scene_path, object_name, config):
    """Load the retained prototype chain and bake missing comparison levels in memory."""
    scene = load_scene(scene_path)
    job = scene_mesh_renderer(scene, object_name)
    if job is None:
        raise ValueError(f'{object_name!r} must name a mesh renderer')
    geometry = bake_geometry(job, scene, carve=True)
    src = load_source(job.settings)
    retained = next((shape for shape in geometry.shapes if shape.get('fars')), None)
    if retained is None:
        raise ValueError(f'{object_name!r} has no retained far levels to show')
    copy, _ = retained['copies'][0]
    name = src.object_names[int(copy.object_name)]
    prototype = OrbitRow('retained prototype', source_row(src, [name]), copy, retained['fars'], job.settings.alpha_keep)
    return prototype, comparison_rows(src, job, scene, geometry, config)


def comparison_rows(src, job, scene, geometry, config):
    """Draw configured objects using the prototype bake, with temporary levels for uncaptured parts."""
    rows = []
    for row in tomllib.loads(config.read_text(encoding='utf-8'))['rows']:
        source = source_row(src, row['objects'])
        owner = source.tri_o[0]
        match = next(((shape, copy) for shape in geometry.shapes for copy, _ in shape['copies']
                      if len(row['objects']) == 1 and int(copy.object_name) == owner), None)
        if match is None:
            centre, _ = shape_sphere(dict(positions=source.p))
            copy = Instance(str(owner), np.eye(3), centre, False, 0.0)
            shape = dict(copies=[(copy, None)], positions=source.p - centre)
            levels = far_candidates(source, job, scene, geometry, shape)
        else:
            shape, copy = match
            kept = {level.kind: level for level in shape.get('fars', ())}
            candidates = far_candidates(src, job, scene, geometry, shape)
            levels = [kept.get(level.kind, level) for level in candidates if level is not None]
        if len([level for level in levels if level is not None]) != len(FAR_KIND_NAMES):
            raise ValueError(f'{row["label"]}: the bake did not produce all comparison levels')
        rows.append(OrbitRow(row['label'], source, copy, levels, job.settings.alpha_keep))
    return rows


def write_orbit(path, rows):
    """Write all orbit rows, with every column shown at the same orbit angle."""
    paths = [eyes(row.centre, row.radius) for row in rows]
    frames = [np.asarray(still_sheet([row.panels(eye) for row, eye in zip(rows, positions, strict=True)]))
              for positions in zip(*paths, strict=True)]
    path.parent.mkdir(parents=True, exist_ok=True)
    save_gif(frames, path, GIF_MILLISECONDS_PER_SECOND / GIF_FPS)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('scene', type=Path)
    parser.add_argument('--object', required=True)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args(argv)
    prototype, rows = orbit_rows(args.scene, args.object, args.config)
    write_orbit(args.out, [prototype, *rows])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
