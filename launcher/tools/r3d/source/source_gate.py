"""Which of an original's pixels a reduced copy of it loses: those where the copy shows sky, or a surface behind
everything the original shows within that pixel."""
import copy
from types import SimpleNamespace

import numpy as np

from r3d.geometry import face_normals
from r3d.light import AlphaTest
from r3d.poses import camera_basis, camera_rays, focal_px
from r3d.ray_query import MAX_HITS, RayQuery

# The original is looked at in the middle of each pixel and at its four corners, so an edge that moves
# within a pixel loses nothing.
SUBPIXELS = np.array([(0.5, 0.5), (0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)])
# Between the subpixels above, where the original differs most from what they saw.
NOISE_OFFSETS = ((0.25, 0.25), (0.75, 0.75))
# The share of its pixels a part or an object may lose.
LOST_SHARE = 0.1


class Surface:
    """What a camera sees of a source: front faces and both sides of `double_sided` materials, through cut texels."""

    def __init__(self, source, double_sided, keep_alpha):
        self.source = source
        self.normals, _ = face_normals(source.p, source.tri_v)
        self.two_sided = np.array([name in double_sided for name in source.names])[source.tri_m]
        self.query = RayQuery(source.p, source.tri_v, hit_filter=AlphaTest(source, keep_alpha))

    def first(self, origins, directions):
        """(distance, triangle) each ray sees first: infinity and -1 for sky."""
        distance, seen = np.full(len(origins), np.inf), np.full(len(origins), -1)
        live, passed = np.arange(len(origins)), np.zeros(len(origins))
        for _ in range(MAX_HITS):
            start = origins[live] + directions[live] * passed[live, None]
            hit, step, tri = self.query.first_hits(start, directions[live])
            live, step, tri = live[hit], step[hit], tri[hit]
            if not len(live):
                break
            drawn = self.two_sided[tri] | (np.einsum("ij,ij->i", self.normals[tri], directions[live]) < 0)
            distance[live[drawn]], seen[live[drawn]] = passed[live[drawn]] + step[drawn], tri[drawn]
            passed[live] += step * (1 + 1e-6) + 0.02
            live = live[~drawn]
        return distance, seen


def rays(view, offset=(0.5, 0.5)):
    """One ray per pixel of a (width, height, lens, pose) view, `offset` into the pixel."""
    width, height, lens, pose = view
    pixels = np.asarray(pose, float)
    _, centre = camera_rays(width, height, lens, pixels[:3], pixels[3:], 1)
    if tuple(offset) == (0.5, 0.5):
        return np.repeat(pixels[None, :3], len(centre), axis=0), centre
    right, up, forward = camera_basis(pixels[3:])
    y, x = np.divmod(np.arange(width * height), width)
    short = min(width, height)
    direction = (forward + right * ((2 * (x + offset[0]) / width - 1) * lens * width / short)[:, None]
                 + up * ((1 - 2 * (y + offset[1]) / height) * lens * height / short)[:, None])
    direction /= np.linalg.norm(direction, axis=1, keepdims=True)
    return np.repeat(pixels[None, :3], len(direction), axis=0), direction


class Gate:
    """The original as `views` see it: each pixel's first triangle, and how far back a copy may show a surface
    there: `error` behind the plane of the furthest the original shows within the pixel."""

    def __init__(self, surface, views, error):
        self.surface, self.views, self.pixels, self.faces, self.limits = surface, views, [], [], []
        for view in views:
            origins, directions = rays(view)
            near, face = surface.first(origins, directions)
            seen = np.flatnonzero(face >= 0)
            far = near[seen]
            for offset in SUBPIXELS[1:]:
                start, towards = rays(view, offset)
                far = np.maximum(far, surface.first(start[seen], towards[seen])[0])
            slant = np.abs(np.einsum("ij,ij->i", surface.normals[face[seen]], directions[seen]))
            self.pixels.append(seen.astype(np.int32))
            self.faces.append(face[seen].astype(np.int32))
            self.limits.append((far + error / np.maximum(slant, 1e-3)).astype(np.float32))

    def lost(self, copy, offset=(0.5, 0.5)):
        """Per view, a mask over its `pixels` of those `copy` loses."""
        masks = []
        for view, seen, limit in zip(self.views, self.pixels, self.limits):
            origins, directions = rays(view, offset)
            masks.append(copy.first(origins[seen], directions[seen])[0] > limit)
        return masks

    def counts(self, masks, labels, count):
        """Pixels seen and lost per label of the original's triangles."""
        faces = np.concatenate(self.faces)
        lost = faces[np.concatenate(masks)]
        return np.bincount(labels[faces], minlength=count), np.bincount(labels[lost], minlength=count)

    def noise(self, labels, count):
        """Pixels each label loses to the original itself looked at a quarter pixel off either way."""
        return np.maximum.reduce([self.counts(self.lost(self.surface, at), labels, count)[1] for at in NOISE_OFFSETS])


def failing(seen, lost, noise):
    """The labels that lose more than LOST_SHARE of their pixels and more than the gate's own noise."""
    return np.flatnonzero((lost > LOST_SHARE * seen) & (lost > noise))


def scene_gate(scene_path, original, error):
    """reduce()'s `failing` for the OBJ `original`, the source of the fitted mesh in the scene file `scene_path`: the
    parts that fail in the training probes' views, at the size one of the board's pixels has."""
    from r3d.build_pack import pack_jobs
    from r3d.mesh_source import load_source
    from r3d.objects.object_error import part_labels
    from r3d.reference_set import BOARD_SCALE, probe_views

    job, scene = next((job, scene) for job, scene, _ in pack_jobs([scene_path])[1].values()
                      if scene is not None and job.renderer.fit is not None)
    settings = copy.copy(job.settings)
    settings.source = {**settings.source, "path": original}
    source = load_source(settings, np.float32)
    probes = probe_views(settings, scene)
    width, height = (BOARD_SCALE * side for side in job.renderer.fit.score.size)
    focal = focal_px(width, height, scene.camera.components["camera"].half_fov_short_tan)
    side = round(2 * probes.face_lens * focal)
    gate = Gate(Surface(source, settings.double_sided, settings.alpha_keep),
                [(side, side, probes.face_lens, pose) for pose in probes.training], error)
    labels, _ = part_labels(source.p, source.tri_v, source.tri_o)
    count = labels.max() + 1
    noise = gate.noise(labels, count)

    def fails(positions, uvs, triangles, materials):
        made = SimpleNamespace(**{**vars(source), "p": positions, "uv": uvs, "tri_v": triangles, "tri_t": triangles,
                                  "tri_m": materials})
        seen, lost = gate.counts(gate.lost(Surface(made, settings.double_sided, settings.alpha_keep)), labels, count)
        parts = failing(seen, lost, noise)
        print(f"source_gate: {lost.sum() / seen.sum():.3%} of pixels lost, {len(parts)} parts fail", flush=True)
        return parts

    return fails
