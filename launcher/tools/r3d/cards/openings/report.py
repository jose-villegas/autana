"""See-through pixels around opening rims on a packed start, outside the bake key."""

import numpy as np

from r3d.cards.openings.street import street_eyes
from r3d.ray_query import RayQuery, chunks


# Sample the opening and its border at the fixture's square probe resolution.
LEAK_SIDE = 64


def opening_leaks(before, after, eyes, records, lens):
    """Count see-through pixels inside each projected rim and one leak-width of adjacent wall."""
    from scipy import ndimage
    from r3d import mesh_bundle
    from r3d.cards.openings.rims import polygon
    from r3d.leaks import OPENING, probe_depth, see_through_count
    from r3d.poses import camera_basis, camera_rays
    from r3d.ray_query import LAUNCH

    counts = {}
    side = LEAK_SIDE
    # All probes share the lens and pixel centres.
    _, unit = camera_rays(side, side, lens, np.zeros(3), (0., 0., -1.), 1)
    unit[:, -1] *= -1
    for index, record in enumerate(records):
        if "source_triangles" not in record:
            continue
        rim = np.asarray(record.get("corners", record[mesh_bundle.OPENING_RIM]["points"]))
        centre = rim.mean(axis=0)
        # Intersect rays in the rim plane even when part of the border lies behind a grazing eye.
        _, _, axes = np.linalg.svd(rim - centre, full_matrices=False)
        normal = axes[-1]
        outline = polygon((rim - centre) @ axes[:2].T)
        counts[index] = 0
        visible = record.get("choice", {}).get("visible_eyes")
        probes = eyes if visible is None else eyes[visible]
        for start, count in chunks(len(probes), LAUNCH // (side * side)):
            rays, regions = [], []
            for eye in probes[start:start + count]:
                if np.array_equal(centre, eye):
                    continue
                direction = unit @ np.asarray(camera_basis(centre - eye))
                along = direction @ normal
                distance = np.divide((centre - eye) @ normal, along, out=np.zeros_like(along), where=along != 0)
                hit = eye - centre + direction * distance[:, None]
                inside = (distance > 0) & outline.contains_points(hit @ axes[:2].T)
                region = ndimage.binary_dilation(inside.reshape(side, side), iterations=OPENING)
                pixels = np.flatnonzero(region)
                if len(pixels):
                    rays.append((np.broadcast_to(eye, (len(pixels), len(eye))), direction[pixels]))
                    regions.append(pixels)
            if not rays:
                continue
            batch = tuple(np.concatenate(part) for part in zip(*rays))
            depths = [probe_depth(query, *batch) for query in (before, after)]
            offset = 0
            for pixels in regions:
                images = np.full((len(depths), side * side), np.inf)
                images[:, pixels] = [depth[offset:offset + len(pixels)] for depth in depths]
                counts[index] += int(see_through_count(*images.reshape(-1, side, side)))
                offset += len(pixels)
    return counts


def report_opening_leaks(job, scene, bundle):
    """Replay the opening probes against the packed start without changing the mesh recipe."""
    import time
    from r3d import log, mesh_bundle
    from r3d.cards.decide import replaced_triangles
    from r3d.cards.openings.holes import wall_holes
    from r3d.cards.openings.walls import wall_planes
    from r3d.fit.copies import CutPageFilter, cut_atlas, drawn_mesh, hidden_cards
    from r3d.geometry import face_normals
    from r3d.import_settings import world_placement
    from r3d.light import AlphaTest
    from r3d.mesh_source import alpha_kept_source, camera_filter, load_source, with_triangles

    started = time.perf_counter()
    entries, rows = mesh_bundle.decode(bundle.read_bytes())
    records = [record for row in rows for record in mesh_bundle.opening_records(row)]
    counts = {}
    if any("source_triangles" in record for record in records):
        camera = scene.camera.component
        settings = job.settings
        source = load_source(settings)
        kept, keep = alpha_kept_source(source, settings.alpha_keep)
        visible = ~replaced_triangles(source, hidden_cards(entries, rows))[keep]
        src = with_triangles(kept, kept.tri_v[visible], kept.tri_t[visible], kept.tri_m[visible], tri_o=kept.tri_o[visible])
        src.alpha_test = AlphaTest(src, settings.alpha_keep)
        before = RayQuery(src.p, src.tri_v, hit_filter=camera_filter(src))
        holes = [hole for plane in wall_planes(src, settings.openings.metre) for hole in wall_holes(src, plane)]
        local = None
        if job.object is not None:
            placement = world_placement(scene, job.object)
            inverse = np.linalg.inv(placement.matrix).T
            local = lambda points: (points - placement.position) @ inverse
        eyes = street_eyes(before, face_normals(src.p, src.tri_v)[0], holes, camera, local_eyes=local)
        if not len(eyes):
            centre = np.asarray(camera.region).mean(axis=0, keepdims=True)
            eyes = centre if local is None else local(centre)
        mesh = drawn_mesh(bundle)
        cut = None
        if any(page.cut for page in mesh.cut_pages):
            cut = CutPageFilter(cut_atlas(len(mesh.tris), mesh.cut_pages), np.arange(len(mesh.tris)))
        after = RayQuery(mesh.points, mesh.vertex_point[mesh.tris], hit_filter=cut)
        counts = opening_leaks(before, after, eyes, records, camera.half_fov_short_tan)
    log(f"openings: {sum(counts.values())} see-through pixels over {len(counts)} cards in {time.perf_counter() - started:.2f}s")
    for index, count in counts.items():
        if count:
            log(f"opening {index}: {count} see-through pixels")
    return counts
