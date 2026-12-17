"""Audit packed openings against source and rest from their coverage probes."""

import json

import numpy as np

from r3d.cards.openings import REPORT_SUFFIX
from r3d.ray_query import RayQuery, STEP, chunks


# Sample the opening and its border at the fixture's square probe resolution.
LEAK_SIDE = 64


def opening_rays(rim, probes, lens, border=0):
    """Probe pixels whose rays cross the aperture, optionally extended into the surrounding wall."""
    from scipy import ndimage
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
        rays, regions, interiors = [], [], []
        for eye in probes[start:start + count]:
            if np.array_equal(centre, eye):
                continue
            direction = unit @ np.asarray(camera_basis(centre - eye))
            along = direction @ normal
            distance = np.divide((centre - eye) @ normal, along, out=np.zeros_like(along), where=along != 0)
            hit = eye - centre + direction * distance[:, None]
            inside = (distance > 0) & outline.contains_points(hit @ axes[:2].T)
            region = ndimage.binary_dilation(inside.reshape(side, side), iterations=border) if border else inside
            pixels = np.flatnonzero(region)
            if len(pixels):
                rays.append((np.broadcast_to(eye, (len(pixels), len(eye))), direction[pixels]))
                regions.append(pixels)
                interiors.append(inside[pixels])
        if not rays:
            continue
        batch = tuple(np.concatenate(part) for part in zip(*rays))
        yield batch, regions, np.concatenate(interiors)


DEFECTS = ("in_front", "depth_mismatch", "through", "over_wall")
PIXELS = DEFECTS + ("foreground", "foreground_drift", "behind")
TRIANGLES = ("front_triangles", "behind_triangles")


def opening_leaks(before, after, eyes, records, lens, *, inspection=None):
    """Trace the card-plane footprint. An unowned rest hit in front of the wall
    within one output tick of the source counts as foreground.
    """
    from r3d import mesh_bundle
    from shapely import Polygon
    from r3d.cards.openings.ornaments import slab_section
    from r3d.cards.openings.pockets import CLEARANCE_STEPS, DEPTH_SHARE
    from r3d.cards.openings.rims import polygon
    from r3d.geometry import nearest_triangles, triangle_areas, triangle_search
    from r3d.leaks import BEHIND, OPENING, see_through_count

    kept = getattr(inspection, "kept_curves", None)
    search = None
    table = []
    side = LEAK_SIDE
    for index, record in enumerate(records):
        if "source_triangles" not in record:
            continue
        row = dict.fromkeys(PIXELS + TRIANGLES, 0)
        row["opening"] = index
        table.append(row)
        rim = record[mesh_bundle.OPENING_RIM]
        corners = np.asarray(record.get("corners", rim["points"]))
        outline = corners
        choice = record.get("choice", {})
        visible = choice.get("visible_eyes")
        probes = eyes[visible] if visible else eyes
        if inspection is not None:
            plane = inspection.planes[choice["wall"]]
            depth = plane.depth(corners).mean()
            # The record's corners are the footprint on the card plane. The quad also includes the lip.
            uv = plane.uv(corners)
            outline = np.rint(corners * inspection.scale) / inspection.scale
            reach = DEPTH_SHARE * np.ptp(uv, axis=0).max()
            footprint = polygon(uv)
            cut = polygon(np.asarray(rim["polygons"][0]))
            owned = np.union1d(record["source_triangles"], record.get("front_triangles", ()))
            owned_faces = np.isin(inspection.source_rows, owned)
            source = inspection.src
            foremost = plane.depth(source.p[source.tri_v[owned_faces]].reshape(-1, 3)).min(initial=depth)
            # First-hit probes alone cannot see a coincident surface behind foreground.
            rest = inspection.rest
            clearance = CLEARANCE_STEPS / inspection.scale
            packed_depth = plane.depth(outline).mean()
            gap = packed_depth - plane.depth(rest.positions)[rest.tris]
            aperture = Polygon(plane.uv(outline)).intersection(Polygon(rim["polygons"][0]))
            nearby = np.flatnonzero((gap.max(axis=1) >= 0) & (gap.min(axis=1) <= clearance))
            nearby = nearby[triangle_areas(rest.positions, rest.tris[nearby]) > 0]
            faces = plane.uv(rest.positions[rest.tris[nearby]])
            lo, hi = np.reshape(aperture.bounds, (2, 2))
            overlap = ((faces.max(axis=1) > lo) & (faces.min(axis=1) < hi)).all(axis=1)
            offenders = {i for i, face in zip(nearby[overlap], faces[overlap], strict=True)
                         if slab_section(face, gap[i], aperture, clearance).area}
            waste = set()
            objects, foreground_objects = set(), set()
        for batch, regions, inside in opening_rays(outline, probes, lens, OPENING):
            source_hit, source_z, source_face = before.first_hits(*batch)
            drawn_hit, drawn_z, drawn_face = after.first_hits(*batch)
            if inspection is not None:
                origins, rays = batch
                hit, distance, face = inspection.rest.first_hits(*batch)
                ids = np.flatnonzero(inside & hit)
                points = origins[ids] + rays[ids] * distance[ids, None]
                offsets = plane.depth(points)
                gap = packed_depth - offsets
                close = (gap >= -STEP) & (gap <= clearance + STEP)
                close &= polygon(plane.uv(outline)).contains_points(plane.uv(points), radius=-STEP)
                front = (offsets < depth - STEP) | close
                if kept is not None:
                    # A fitted tube can extend beyond the source silhouette.
                    retained = front & ~close & kept[face[ids]]
                    row["foreground"] += int(retained.sum())
                    front &= ~retained
                seen_local = np.flatnonzero(front & source_hit[ids])
                seen = ids[seen_local]
                source_points = origins[seen] + rays[seen] * source_z[seen, None]
                same = np.abs(source_z[seen] - distance[seen]) < 1 / inspection.scale
                foreground = (plane.depth(source_points) < depth - STEP) | ((offsets[seen_local] < 0) & same)
                foreground &= ~owned_faces[source_face[seen]] & ~close[seen_local]
                front[seen_local[foreground]] = False
                # A wall rounded into the aperture still owns the exterior of its packed cut.
                wall = (np.abs(offsets) <= STEP) & ~cut.contains_points(plane.uv(points), radius=-STEP)
                local = np.flatnonzero(front & (~wall | close))
                at_fault = close[local] | ((offsets[local] >= foremost) &
                            footprint.contains_points(plane.uv(points[local])))
                # Outside the pocket, only displacement of its own surfaces or wall can implicate the card.
                if not at_fault.all():
                    if search is None:
                        search = triangle_search(source.p[source.tri_v])
                    nearest, _, _ = nearest_triangles(points[local[~at_fault]], search)
                    at_fault[~at_fault] = owned_faces[nearest] | (inspection.walls[nearest] == choice["wall"])
                defects = ids[local[at_fault]]
                row["foreground_drift"] += len(local) - len(defects)
                row["in_front"] += len(defects)
                offenders.update(face[defects])
                # Only a nearer rest surface can hide true foreground.
                visible_front = seen[foreground]
                mismatch = source_z[visible_front] > BEHIND * distance[visible_front]
                row["depth_mismatch"] += int(mismatch.sum())
                offenders.update(face[visible_front[mismatch]])
                matched = visible_front[~mismatch]
                row["foreground"] += len(matched)
                foreground_objects.update(inspection.src.tri_o[source_face[matched]])
                behind = (offsets > depth + STEP) & (offsets <= reach) & footprint.contains_points(plane.uv(points))
                row["behind"] += int(behind.sum())
                waste.update(face[ids[behind]])
                shown = np.flatnonzero(source_hit & drawn_hit & ~inside)
                over = shown[(inspection.walls[source_face[shown]] == choice["wall"]) &
                             inspection.cards[drawn_face[shown]]]
                where = origins[over] + rays[over] * drawn_z[over, None]
                over = over[polygon(np.asarray(choice["quad"])).contains_points(plane.uv(where))]
                # A reveal can be visible outside the back plane but inside the wall's cut.
                wall_hits = origins[over] + rays[over] * source_z[over, None]
                over = over[~cut.contains_points(plane.uv(wall_hits))]
                row["over_wall"] += len(over)
                objects.update(inspection.src.tri_o[source_face[over]])
                missing = inside & source_hit & ~drawn_hit
                row["through"] += int(missing.sum())
                objects.update(inspection.src.tri_o[source_face[missing]])
                # The border uses the leak-width rule. Inside, every missing pixel counts.
                source_hit = source_hit & ~inside
            depths = np.where([source_hit, drawn_hit], [source_z, drawn_z], np.inf)
            offset = 0
            for pixels in regions:
                images = np.full((len(depths), side * side), np.inf)
                images[:, pixels] = depths[:, offset:offset + len(pixels)]
                row["through"] += int(see_through_count(*images.reshape(-1, side, side)))
                offset += len(pixels)
        if inspection is not None:
            row["foreground_objects"] = len(foreground_objects)
            row["front_triangles"] = len(offenders)
            row["behind_triangles"] = len(waste)
            if offenders:
                from r3d.fit.copies import nearest_source

                nearest = nearest_source(source.p, source.tri_v, inspection.rest.positions,
                                         inspection.rest.tris[sorted(offenders)])
                objects.update(source.tri_o[nearest])
            row["estimated_objects"] = sorted({inspection.src.object_names[obj] for obj in objects})
    return table if inspection is not None else {row["opening"]: row["through"] for row in table}


def report_opening_leaks(job, scene, bundle):
    """Audit the packed start or fit and keep the evidence even when a gate fails."""
    from types import SimpleNamespace
    import time
    from r3d import log, mesh_bundle
    from r3d.cards.decide import replaced_triangles
    from r3d.cards.openings.street import street_eyes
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
    table = []
    if any("source_triangles" in record for record in records):
        camera = scene.camera.components["camera"]
        settings = job.settings
        source = load_source(settings)
        kept, keep = alpha_kept_source(source, settings.alpha_keep)
        visible = ~replaced_triangles(source, hidden_cards(entries, rows))[keep]
        src = with_triangles(kept, kept.tri_v[visible], kept.tri_t[visible], kept.tri_m[visible], tri_o=kept.tri_o[visible])
        src.alpha_test = AlphaTest(src, settings.alpha_keep)
        before = RayQuery(src.p, src.tri_v, hit_filter=camera_filter(src))
        planes = wall_planes(src, settings.openings.metre)
        holes = [hole for plane in planes for hole in wall_holes(src, plane)]
        wall_faces = np.full(len(src.tri_v), -1, dtype=int)
        for index, plane in enumerate(planes):
            wall_faces[plane.tris] = index
        local = None
        if job.object is not None:
            placement = world_placement(scene, job.object)
            inverse = np.linalg.inv(placement.matrix).T
            local = lambda points: (points - placement.position) @ inverse
        eyes = street_eyes(before, face_normals(src.p, src.tri_v)[0], holes, scene.region, camera.near_z, local_eyes=local)
        if not len(eyes):
            centre = np.asarray(scene.region).mean(axis=0, keepdims=True)
            eyes = centre if local is None else local(centre)
        curve_ranges = []
        mesh = drawn_mesh(bundle, curve_ranges=curve_ranges)
        atlas = cut_atlas(len(mesh.tris), mesh.cut_pages) if any(page.cut for page in mesh.cut_pages) else None
        cut = CutPageFilter(atlas, np.arange(len(mesh.tris))) if atlas is not None else None
        after = RayQuery(mesh.points, mesh.vertex_point[mesh.tris], hit_filter=cut)
        card_faces = np.zeros(len(mesh.tris), dtype=bool)
        for page in mesh.cut_pages:
            if not page.cut:
                card_faces[page.faces] = True
        keys = {tuple(key) for record in records for key in record.get("choice", {}).get("kept_curves", ())}
        kept = np.zeros(len(mesh.tris), dtype=bool)
        for key, span in curve_ranges:
            if tuple(key) in keys:
                kept[span] = True
        rest_faces = np.flatnonzero(~card_faces)
        rest_cut = CutPageFilter(atlas, rest_faces) if atlas is not None else None
        rest = RayQuery(mesh.points, mesh.vertex_point[mesh.tris[rest_faces]], hit_filter=rest_cut)
        inspection = SimpleNamespace(src=src, planes=planes, walls=wall_faces, cards=card_faces, rest=rest,
                                     kept_curves=kept[rest_faces] if keys else None,
                                     scale=mesh.scale, source_rows=np.arange(len(source.tri_v))[keep][visible])
        table = opening_leaks(before, after, eyes, records, camera.half_fov_short_tan, inspection=inspection)
    bundle.with_suffix(REPORT_SUFFIX).write_text(json.dumps(table, indent=2) + "\n", encoding="utf-8")
    totals = {key: sum(row[key] for row in table) for key in PIXELS + TRIANGLES}
    log(f"openings: {len(table)} cards, cards covered by rest: {totals['in_front']} pixels over "
        f"{sum(bool(row['in_front']) for row in table)} cards, {totals['foreground']} foreground, "
        f"{totals['foreground_drift']} foreground drift, {totals['depth_mismatch']} depth mismatch, "
        f"{totals['behind']} behind (waste hidden by opaque cards), "
        f"{totals['through']} see-through pixels, {totals['over_wall']} card over wall, "
        f"{totals['front_triangles'] + totals['behind_triangles']} rest triangles under cards "
        f"in {time.perf_counter() - started:.2f}s")
    failures = []
    for row in table:
        if row["front_triangles"] or any(row[key] for key in DEFECTS):
            line = (f"opening {row['opening']}: {row['in_front']} pixels in front, {row['behind']} behind, "
                    f"{row['foreground_drift']} foreground drift, {row['depth_mismatch']} depth mismatch, "
                    f"{row['through']} through, {row['over_wall']} over wall, {row['front_triangles']} triangles "
                    f"in front, {row['behind_triangles']} behind, estimated objects {row['estimated_objects']}")
            log(line)
            failures.append(line)
    if failures:
        raise ValueError("\n".join(failures))
    return table
