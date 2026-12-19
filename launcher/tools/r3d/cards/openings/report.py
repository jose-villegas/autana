"""Check the packed mesh for holes through opaque opening cards."""

import json

import numpy as np

from r3d.cards.openings import REPORT_SUFFIX
from r3d.ray_query import RayQuery, STEP, STEP_RELATIVE, chunks


# Sample the opening interior at the fixture's square probe resolution.
LEAK_SIDE = 64


def opening_rays(rim, probes, lens):
    """Probe pixels whose rays cross the packed triangle."""
    from r3d.cards.openings.rims import polygon
    from r3d.poses import camera_basis, camera_rays
    from r3d.ray_query import LAUNCH

    side = LEAK_SIDE
    # All probes share the lens and pixel centres.
    _, unit = camera_rays(side, side, lens, np.zeros(3), (0., 0., -1.), 1)
    unit[:, -1] *= -1
    centre = rim.mean(axis=0)
    # Intersect rays in the rim plane even when part of the border lies behind a grazing eye.
    _, _, axes = np.linalg.svd(rim - centre, full_matrices=False)
    normal = axes[-1]
    outline = polygon((rim - centre) @ axes[:2].T)
    for start, count in chunks(len(probes), LAUNCH // (side * side)):
        rays = []
        for eye in probes[start:start + count]:
            if np.array_equal(centre, eye):
                continue
            direction = unit @ np.asarray(camera_basis(centre - eye))
            along = direction @ normal
            distance = np.divide((centre - eye) @ normal, along, out=np.zeros_like(along), where=along != 0)
            hit = eye - centre + direction * distance[:, None]
            inside = (distance > 0) & outline.contains_points(hit @ axes[:2].T)
            if inside.any():
                rays.append((np.broadcast_to(eye, (inside.sum(), len(eye))), direction[inside], distance[inside]))
        if rays:
            yield tuple(np.concatenate(part) for part in zip(*rays))


def _blocked(faces, origin, ray, expected):
    """Recheck a float32 miss against opaque packed triangles in float64."""
    from r3d.geometry import barycentric

    if not len(faces):
        return False
    a, b, c = faces.transpose(1, 0, 2)
    normal = np.cross(b - a, c - a)
    along = normal @ ray
    distance = np.divide(np.sum((a - origin) * normal, axis=1), along,
                         out=np.full(len(faces), -1.), where=along != 0)
    before = (distance > 0) & (distance <= expected + STEP)
    hits = origin + distance[before, None] * ray
    return (barycentric(faces[before], hits) >= 0).all(axis=1).any()


def opening_leaks(after, eyes, records, lens, scale, *, masked=()):
    """A ray through an opaque card must meet the drawn mesh by the card, even over source sky."""
    from .emit import RIM_TRIANGLES

    opaque = after.positions[np.delete(after.tris, masked, axis=0) if len(masked) else after.tris]
    low, high = opaque.min(axis=1), opaque.max(axis=1)
    table = []
    for index, record in enumerate(records):
        if "source_triangles" not in record:
            continue
        choice = record["choice"]
        visible = choice.get("visible_eyes")
        probes = eyes[visible] if visible else eyes
        corners = np.rint(np.asarray(record["corners"]) * scale) / scale
        row = dict(opening=index, members=choice.get("members", []), through=0)
        table.append(row)
        # Rounding can move the two halves onto different planes.
        for face in corners[RIM_TRIANGLES]:
            normal = np.cross(face[1] - face[0], face[2] - face[0])
            length = np.linalg.norm(normal)
            if not length:
                continue
            nearby = None
            for origins, rays, expected in opening_rays(face, probes, lens):
                hit, distance, _ = after.first_hits(origins, rays)
                gap = (distance - expected) * np.abs(rays @ (normal / length))
                tolerance = max(STEP, STEP_RELATIVE * np.max(np.abs(face)))
                for i in np.flatnonzero(~hit | (gap > tolerance)):
                    if nearby is None:
                        overlaps = (low <= face.max(axis=0) + STEP) & (high >= face.min(axis=0) - STEP)
                        nearby = opaque[overlaps.all(axis=1)]
                    if not _blocked(nearby, origins[i], rays[i], expected[i]):
                        row["through"] += 1
    return table


def check_packed_windows(entries, rows):
    """Every quad face must occur once per claim, even when another surface would hide its absence."""
    from collections import Counter
    from r3d import mesh_bundle
    from r3d.lit_mesh import read_bundle_mesh
    from .emit import RIM_TRIANGLES

    def key(face):
        return tuple(sorted(map(tuple, face)))

    for row in rows:
        records = mesh_bundle.opening_records(row)
        if not records:
            continue
        mesh = read_bundle_mesh(entries, row["mesh"])
        faces = Counter(key(face) for face in mesh.pos[mesh.tris])
        expected = Counter()
        for record in records:
            ticks = np.rint(np.asarray(record["corners"]) * mesh.position_scale)
            expected.update(key(face) for face in ticks[RIM_TRIANGLES])
        if (len(mesh.tris) != sum(record["choice"]["triangles"] for record in records)
                or any(faces[face] != count or len(set(face)) < 3 for face, count in expected.items())):
            raise ValueError(f"{row['mesh']}: packed window faces differ from the stitched mesh")


def report_opening_leaks(job, scene, bundle):
    """Audit the packed start or fit and keep the evidence even when a gate fails."""
    import time
    from r3d import log, mesh_bundle
    from r3d.cards.openings.street import street_eyes
    from r3d.cards.openings.holes import wall_holes
    from r3d.cards.openings.walls import wall_planes
    from r3d.lit_mesh import read_bundle_mesh
    from r3d.objects.instances import place
    from r3d.geometry import face_normals
    from r3d.import_settings import world_placement
    from r3d.light import AlphaTest
    from r3d.mesh_source import alpha_kept_source, camera_filter, load_source
    from r3d.objects.stacked_copies import unique_source

    started = time.perf_counter()
    entries, rows = mesh_bundle.decode(bundle.read_bytes())
    check_packed_windows(entries, rows)
    records = [record for row in rows for record in mesh_bundle.opening_records(row)]
    table = []
    if any("source_triangles" in record for record in records):
        camera = scene.camera.components["camera"]
        settings = job.settings
        source, _ = unique_source(load_source(settings), settings)
        src, _ = alpha_kept_source(source, settings.alpha_keep)
        src.alpha_test = AlphaTest(src, settings.alpha_keep)
        before = RayQuery(src.p, src.tri_v, hit_filter=camera_filter(src))
        planes = wall_planes(src, settings.openings.metre)
        holes = [hole for plane in planes for hole in wall_holes(src, plane)]
        local = None
        if job.object is not None:
            placement = world_placement(scene, job.object)
            inverse = np.linalg.inv(placement.matrix).T
            local = lambda points: (points - placement.position) @ inverse
        eyes = street_eyes(before, face_normals(src.p, src.tri_v)[0], holes, scene.region, camera.near_z, local_eyes=local)
        if not len(eyes):
            centre = np.asarray(scene.region).mean(axis=0, keepdims=True)
            eyes = centre if local is None else local(centre)
        # A foreground rail or the backing wall must never hide a gap in the replacement.
        for row in rows:
            windows = mesh_bundle.opening_records(row)
            if not windows:
                continue
            mesh = read_bundle_mesh(entries, row["mesh"])
            points = place(mesh.pos / mesh.position_scale, row["matrix"], row["position"])
            after = RayQuery(points, mesh.tris)
            for result in opening_leaks(after, eyes, windows, camera.half_fov_short_tan, mesh.position_scale):
                result["opening"] = len(table)
                table.append(result)
    bundle.with_suffix(REPORT_SUFFIX).write_text(json.dumps(table, indent=2) + "\n", encoding="utf-8")
    failures = []
    for row in table:
        line = f"opening {row['opening']}: {row['through']} through"
        log(line)
        if row["through"]:
            failures.append(line)
    log(f"openings: {len(table)} cards, {len(failures)} leaking in {time.perf_counter() - started:.2f}s")
    if failures:
        raise ValueError("\n".join(failures))
    return table
