#!/usr/bin/env python3
"""Bake an albedo import or a scene renderer's mesh.

An import writes its named mesh, and a scene each baked renderer as
<scene>.<object>.bundle, into --out DIR, or beside the file when it is outside
this repository (a scratch copy). Inside it a mesh is a bake product: made by
bake/bake.py into the bake cache and locked, so without --out the bake refuses.

    python launcher/tools/r3d/mesh_import.py PATH [--mesh NAME] [--out DIR]

PATH is an .import.toml, which imports albedo geometry alone, or a
.scene.toml, which writes each placed renderer; renderers marked `bake = true`
use its lights, camera region and tone map. Run from the repository root after
installing tools/r3d/requirements.txt and tools/r3d/requirements-openings.txt,
and initializing third_party/upstream/meshoptimizer. Every mesh is written unless one is named.
"""

import argparse
from dataclasses import asdict, replace
from functools import partial
from itertools import chain as iter_chain
import pathlib
import sys
from time import perf_counter
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import face_fit, lcol_asset, mesh_bundle, mesh_asset, log  # noqa: E402
from r3d.geometry import (  # noqa: E402
    closed_shells, compact, corner_normals, edge_uses, face_normals, grouped_indices, vertex_normals, weld_keeping,
)
from r3d.import_settings import (  # noqa: E402
    IMPOSTOR_ALWAYS, IMPOSTOR_AUTO, IMPOSTOR_NEVER, SettingsError, albedo_jobs, far_skin_region, load_import_settings,
    load_scene, seal_camera, thinned_triangles, world_placement,
)
from r3d.light import (  # noqa: E402
    AlphaTest,
    encode_srgb8,
    face_colours,
    light,
    mean_area,
    merge_matching_colours,
    sample_albedo,
    to_srgb8,
    visible_from_region,
)
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.lod.morph import morph_blob
from r3d.lit_mesh import (  # noqa: E402
    POSITION_SCALE, RGB_CHANNELS, WELD_PER_TICK, MeshIndexLimit, back_rows, bundle_entries, build_lit_mesh, rest_bundle_entries,
)
from r3d.mesh_source import load_source, load_glb_source, path_light_for, with_triangles
from r3d.meshopt import PERMISSIVE
from r3d.obj import alpha_tested
from r3d.objects.budget import prototype_groups
from r3d.objects.instances import place, place_triangles
from r3d.objects.carve import free_repeats
from r3d.objects import allocate, skirts
from r3d.objects.stacked_copies import stacked_copies
from r3d.objects.stand_ins import box_stand_in, shape_at_floor
from r3d.cards import VIEWS_SIDE, decide as card_decide, emit as card_emit, symmetry, views
from r3d.cards.axial import make_axial
from r3d.batch.copy_batches import FAR_KIND_NAMES, FAR_VIEWS
from r3d.cards.far_chain import far_chain, shape_sphere
from r3d.cards.emit import QUAD_CORNERS, QUAD_TRIANGLES
from r3d.cards.impostor import (SwitchView, always_card, coarsest_triangles, drawn_levels, make_impostor,
                                measured_switch, single_card)
from r3d.texture import texture_asset, uv_transfer
from r3d.worker_pool import NULL_RECORDER
from r3d.repair import seal_tolerance
from r3d.ray_query import RayQuery  # noqa: E402
from r3d.scene_name import SUFFIX  # noqa: E402
from r3d.source import midsurface  # noqa: E402
from r3d.curves.thin_parts import thin_parts_at
from r3d.curves.curve_fit import fit_curve, light_curve
from r3d.curves import curve_asset, curve_format
from r3d.simplify import Allocation, densify, simplify  # noqa: E402
from r3d.thin import pieces, thin, thin_keep
from r3d.cards.switch_inputs import bake_inputs as switch_inputs

REPO = pathlib.Path(__file__).resolve().parents[3]

# A nearly right-angle edge separates the sides of a narrow hem from the skins.
SKIN_EDGE_COS = 0.03
# A skin accounts for a substantial share even when the two sides differ in area.
MIN_SKIN_AREA_SHARE = 1 / 3


def vertex_spacing(vpos, vtris):
    """Mean length of the edges meeting at each vertex, for the texture's level of detail."""
    edge_len = np.linalg.norm(vpos[vtris] - vpos[np.roll(vtris, 1, axis=1)], axis=2)
    spacing, count = np.zeros(len(vpos)), np.zeros(len(vpos))
    np.add.at(spacing, vtris.reshape(-1), edge_len.reshape(-1))
    np.add.at(count, vtris.reshape(-1), 1)
    return spacing / np.maximum(count, 1)


def albedo_at(src, points, spacing, material):
    kd = src.materials.get(src.names[material], {}).get("Kd", (1.0, 1.0, 1.0))
    return sample_albedo(points, spacing, material, src.p, src.uv, src.tri_v, src.tri_t, src.tri_m, src.textures, kd,
                         src.colors)


def far_skins(p, tris, piece, towards):
    """(far, near) triangle masks for the closed shells in `piece` (-1 elsewhere).

    Across each smooth welded edge, both faces belong to the same skin. A shell with two dominant components
    takes the one facing `towards` more strongly as near, leaving smaller components as hem. On a shell with
    no dominant pair, only the far mask is set, by each component's facing."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    _, welded = weld_keeping(p, tris)
    normals, area = face_normals(p, tris)
    facing = np.einsum("ij,ij->i", normals, towards - p[tris].mean(axis=1))
    far, near = np.zeros(len(tris), dtype=bool), np.zeros(len(tris), dtype=bool)
    for shell, rows in grouped_indices(piece).items():
        if shell < 0:
            continue
        _, slot, uses = edge_uses(welded[rows])
        shared = np.flatnonzero(uses[slot] == 2)
        pair = (shared[np.argsort(slot[shared], kind="stable")] % len(rows)).reshape(-1, 2)
        a, b = pair.T
        smooth = np.einsum("ij,ij->i", normals[rows[a]], normals[rows[b]]) > SKIN_EDGE_COS
        graph = coo_matrix((np.ones(smooth.sum()), (a[smooth], b[smooth])), shape=(len(rows),) * 2)
        _, component = connected_components(graph, directed=False)
        size = np.bincount(component, weights=area[rows])
        score = np.bincount(component, weights=area[rows] * facing[rows])
        main = np.flatnonzero(size > MIN_SKIN_AREA_SHARE * size.sum())
        if len(main) == 2:
            front, back = main[np.argsort(score[main] / size[main])[::-1]]
            near[rows] = component == front
            far[rows] = component == back
        else:
            far[rows] = score[component] < 0
    return far, near


def back_albedo_at(src, points, normals, front, spacing):
    """What vertices of a double-sided material show from behind: the far skin's albedo where the sheet stands for
    two skins (midsurface.back_albedo(); `normals` None reads its nearest point), else the front's."""
    far = src.far_skin
    if far is None:
        return front

    def at_hit(hits, rows, hit):
        out, spacing_at = np.empty((len(hits), RGB_CHANNELS)), spacing[hit]
        for material in np.unique(far.src.tri_m[rows]):
            mine = far.src.tri_m[rows] == material
            out[mine] = albedo_at(far.src, hits[mine], spacing_at[mine], material)
        return out

    return midsurface.back_albedo(points, normals, front, far.skin, at_hit)


def sided_light(points, normals, double, front_albedo, back_albedo, intersector, scene, job, **options):
    """sRGB colours lit on `normals`, with what a double-sided surface shows from behind, lit on the reversed
    normals, beside them (lit_mesh.both_sides()): six channels, the back ones zero where `double` is False."""
    alone = np.zeros(len(points), dtype=bool)
    lit = dict(bounce_intensity=scene.indirect.intensity, ao=job.bake.ao, **options)
    front = to_srgb8(front_albedo * light(points, normals, alone, intersector, scene.lights, job.bake.ray_offset,
                                          **lit), scene.tonemap_white)
    back = np.zeros_like(front)
    if np.any(double):
        back = to_srgb8(back_albedo * light(points, -normals, alone, intersector, scene.lights, job.bake.ray_offset,
                                            **lit), scene.tonemap_white)
        back[~np.asarray(double, dtype=bool)] = 0
    return np.concatenate([front, back], axis=1)


def shade_lit(src, job, scene, material, mp, mt, double, intersector, bounce, *, labels, preserve_corners=False):
    """Vertices split along creases and lit on their own normals, near colours merged. With `preserve_corners`,
    for geometry already simplified, the colours are fitted to its faces instead (face_fit) and no vertex merges. In a scene with a
    double-sided material (src.two_sided) colours have six channels: the front, lit on the normal, and the back,
    lit on the reversed normal, zero for a single-sided material."""
    normals = corner_normals(mp, mt)
    corner_pos, corner_n = mp[mt].reshape(-1, 3), normals.reshape(-1, 3)
    grid = WELD_PER_TICK * (job.settings.position_scale or POSITION_SCALE)
    key = np.concatenate([np.round(corner_pos * grid), np.round(corner_n * 64)], axis=1).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    vpos, vn, vtris = corner_pos[first], corner_n[first], inverse.reshape(-1, 3)

    def lit(points, normals, spacing, groups=None):
        albedo = albedo_at(src, points, spacing, material)
        if src.two_sided:
            back = back_albedo_at(src, points, normals, albedo, spacing) if double else albedo
            return sided_light(points, normals, np.full(len(points), double), albedo, back, intersector, scene, job,
                               bounce=bounce, bounce_groups=groups)
        radiance = light(points, normals, np.full(len(points), double), intersector, scene.lights,
                         job.bake.ray_offset, bounce, bounce_groups=groups, ao=job.bake.ao,
                         bounce_intensity=scene.indirect.intensity)
        return to_srgb8(albedo * radiance, scene.tonemap_white)

    if preserve_corners:
        face, weights, area, points, normals, spacing = face_fit.face_points(vpos, vn, vtris, intersector,
                                                                             job.bake.ray_offset)
        vrgb = face_fit.vertex_colours(len(vpos), vtris, face, weights, area, lit(points, normals, spacing))
        return corner_pos, vrgb[inverse], np.arange(len(corner_pos)).reshape(-1, 3), labels
    welded = np.unique(np.round(vpos * grid).astype(np.int64), axis=0, return_inverse=True)[1].reshape(-1)
    vrgb = lit(vpos, vn, vertex_spacing(vpos, vtris), welded)
    return merge_matching_colours(vpos, vrgb, vtris, grid, job.bake.colour_merge_step, labels=labels)


def shade_unlit(src, material, mp, mt, double):
    """The material's albedo, with no light: the colour the source authored; in a scene with a double-sided
    material, the back's beside it (shade_lit())."""
    spacing = vertex_spacing(mp, mt)
    albedo = albedo_at(src, mp, spacing, material)
    rgb = encode_srgb8(albedo)
    if src.two_sided:
        back = np.zeros_like(rgb)
        if double:
            back = encode_srgb8(back_albedo_at(src, mp, vertex_normals(mp, mt), albedo, spacing))
        rgb = np.concatenate([rgb, back], axis=1)
    return mp, rgb, mt


def fidelity_poses(scene, object_name, frames, dt):
    """frames + 1 poses of the scene camera's path, dt ms apart from time zero, at the scoring size
    of `object_name`'s fitted renderer."""
    from anim import track_host
    from r3d.import_settings import SettingsError
    from r3d.poses import flight_camera
    job = next((item for item in scene.renderers if item.object.name == object_name), None)
    if job is None or not job.renderer.fit:
        raise SettingsError(f"{scene.path}: {object_name} is not a fitted renderer")
    camera, flight = flight_camera(scene)
    lens = camera.components["camera"]
    return track_host.poses(*flight, dt, *job.renderer.fit.score.size,
                            lens.half_fov_short_tan, lens.near_z, until_ms=(frames + 1) * dt,
                            number_format=".9g")


def visible_triangles(visibility, scene, p, tri_v, double, intersector, seed, unit):
    """Which source triangles the camera can see from its region; `unit` is the loaded source's mean triangle area,
    so dropping faces (cards, masks) changes no other face's tries."""
    return visible_from_region(p, tri_v, double, intersector, visibility.rounds, seed, *scene.region, unit=unit)


def thin_meshes(src, selected, thin, seed):
    """Thin shared shapes once, mapping their local face choices to every copy."""
    from r3d.objects.instances import match_instances, source_objects

    keep = np.ones(len(src.tri_v), dtype=bool)
    if thin is None:
        return keep
    names = tuple(str(i) for i in range(len(src.object_names)))
    objects = source_objects(src.p, src.tri_v, src.tri_m, src.tri_o, names)
    shapes = match_instances([obj for obj in objects if int(obj.name) in selected])
    rng = np.random.default_rng(seed)
    materials = [i for i, name in enumerate(src.names) if name == thin.material]
    for shape in shapes:
        retained = ~np.isin(shape.materials, materials) | (rng.random(len(shape.triangles)) < thin.keep)
        for instance in shape.instances:
            rows = np.flatnonzero(src.tri_o == int(instance.object_name))
            keep[rows[np.asarray(instance.triangle_order, dtype=int)]] = retained
    return keep


def thin_choice(src, tri_v, tri_m, settings, floor, seen, selected):
    """(per triangle, the share thinning keeps; its piece): the thin rule's material, and with
    simplify on, every dense aggregate of a cut-out material at the simplify ratio (the budget over the triangles seen).
    Carved objects are left to their own thinning."""
    names = {settings.thin.material} if settings.thin else set()
    cut = alpha_tested(src.textures) if settings.simplify else np.zeros(len(src.names), dtype=bool)
    candidates = np.isin(tri_m, [i for i, name in enumerate(src.names) if cut[i] or name in names])
    piece = np.full(len(tri_v), -1)
    if np.any(candidates):
        piece[candidates] = pieces(src.p, tri_v[candidates], tri_m[candidates])
    ratio = floor / max(seen, 1) if settings.simplify else 1
    return thin_keep(tri_m, src.tri_o, piece, settings.thin, cut, ratio, src.names,
                     positions=src.p, triangles=tri_v, skip=selected), piece


def _missing_stand_ins(source, missing, unseen, boxes, job, scene, occluder, bounce):
    if not len(missing):
        return {}
    rows_by_owner = grouped_indices(source.tri_o)
    channels = (2 if source.two_sided else 1) * RGB_CHANNELS
    stand_ins = {}
    for obj in missing.tolist():
        rows = rows_by_owner[obj]
        points, faces = compact(source.p, source.tri_v[rows])
        mesh = points, np.zeros((len(points), channels)), faces, source.tri_m[rows]
        if obj in unseen:
            stand = box_stand_in(*mesh)
            if stand.kind == 'box':
                boxes.append(source.object_names[obj])
        else:
            stand = shape_at_floor(*mesh, PERMISSIVE)
        stand_ins[obj] = shade_placed(source, job, scene, stand.positions, stand.rgb, stand.tris, stand.materials,
                                    occluder, bounce, preserve_corners=True, lit=job.bake is not None)[0]
    return stand_ins


def detect_openings(src, job, scene, unit, source_rows, hidden_cards, glass, units=None, *, preview=False, skipped=None):
    """Return pricing and placement functions. Units use full-source row indices."""
    from r3d.cards.emit import SIDE_PERCENTILES
    from r3d.cards.openings.capture import capture_opaque, probe_pixels, texel_size
    from r3d.cards.openings.emit import budget_scale, opening_mesh, opening_shape, picture_tiles, rim_mesh
    from r3d.cards.openings.holes import wall_holes
    from itertools import groupby
    from r3d.cards.openings.choice import opening_candidates
    from r3d.cards.openings.ornaments import off_wall_parts, owned_parts
    from r3d.cards.openings.pockets import DEEP, merge_pockets, pockets, unowned_rows
    from r3d.poses import focal_px
    from r3d.cards.openings.street import street_eyes
    from r3d.cards.openings.walls import wall_planes
    from r3d.mesh_source import camera_filter
    from r3d.objects.instances import Instance
    from r3d.reference_render import lit_source, reference_variant

    camera = scene.camera.components["camera"] if scene and scene.camera else None
    if camera is None or scene.region is None or job.bake is None:
        raise SettingsError("geometry.openings needs a baked mesh renderer and a scene camera region")
    started = perf_counter()
    walls = wall_planes(src, unit)
    curves = []
    if getattr(job.settings, "curves", False):
        thinned = thinned_triangles(job.settings.thin, src.tri_m, src.names)
        curves = thin_parts_at(src.p, src.tri_v, job.renderer.variant.triangles, thinned)
    curve_rows = [part.triangles for part in curves]
    if curves:
        reserved_curves = np.concatenate(curve_rows)
        walls = [replace(wall, tris=np.setdiff1d(wall.tris, reserved_curves)) for wall in walls]
    wall_ids = {id(wall): index for index, wall in enumerate(walls)}
    holes = [hole for plane in walls if len(plane.tris) for hole in wall_holes(src, plane)]
    log(f"openings holes: {len(holes)} enclosed openings")
    if not holes:
        log(f"openings timing: detection {perf_counter() - started:.3f}s")
        log("openings: 0 detected, 0 merged, 0 surviving")
        return None
    src.alpha_test = AlphaTest(src, job.settings.alpha_keep)
    query = RayQuery(src.p, src.tri_v, hit_filter=camera_filter(src))
    settings = getattr(job.settings, "openings", None)
    mode = getattr(settings, "choice", "auto")
    missing_rims = set()
    detected = pockets(src, holes, query, glass, missing_rims)
    candidates = {p.opening_id for p in detected}
    count = len(detected)
    detected = merge_pockets(detected)
    surviving = {p.opening_id for p in detected}
    for index, hole in enumerate(holes):
        if index in surviving:
            continue
        reason = "missing rim" if index in missing_rims else "not closed"
        if index in candidates:
            reason = "merged"
        lo, hi = np.reshape(hole.box, (2, 2))
        plane = hole.plane
        centre = (lo + hi) / 2 @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
        (skipped or log)(f"openings store: {index} position={centre} size={hi - lo} depth=0 card=0 lid=0 "
                         f"joint=0 replaced=0 net=0 shift_px=0 dropped {reason}")
    if not detected:
        log(f"openings timing: detection {perf_counter() - started:.3f}s")
        log("openings: 0 detected, 0 merged, 0 surviving")
        return None
    points = src.p[src.tri_v]
    reserved = [np.flatnonzero(np.isin(source_rows, rows)) for rows in units or ()] + curve_rows
    growth = [[] for _ in detected]
    for _, group in groupby(range(len(detected)), key=lambda i: id(detected[i].hole.plane)):
        indices = list(group)
        plane = detected[indices[0]].hole.plane
        other = [w.tris for w in walls if w is not plane and len(w.tris) and
                 (any(h.plane is w for h in holes) or plane.depth(points[w.tris]).min() > DEEP * unit)]
        parts = off_wall_parts(src, plane)
        offers = owned_parts(parts, [detected[i] for i in indices], plane, points, reserved + other)
        for local, index in enumerate(indices):
            pocket = detected[index]
            for part in offers[local]:
                if not np.isin(part, pocket.tris).all():
                    growth[index].append(part)
                    pocket = replace(pocket, tris=np.setdiff1d(pocket.tris, part))
            detected[index] = pocket
    log(f"openings: {count} detected, {count - len(detected)} merged, {len(detected)} surviving")
    if units:
        full = load_source(job.settings)
        corners = full.p[full.tri_v]
        for index, pocket in enumerate(detected):
            rows = unowned_rows(pocket, units, corners)
            if len(rows):
                detected[index] = replace(pocket, tris=pocket.tris[~np.isin(source_rows[pocket.tris], rows)])
    if curves:
        detected = [replace(p, tris=np.setdiff1d(p.tris, reserved_curves), front=np.setdiff1d(p.front, reserved_curves))
                    for p in detected]
    local_eyes = None
    if job.object is not None:
        placement = world_placement(scene, job.object)
        inverse = np.linalg.inv(placement.matrix).T

        def local_eyes(points):
            return (points - placement.position) @ inverse

    size, _, _ = switch_inputs()
    normals, _ = face_normals(src.p, src.tri_v)
    eyes = street_eyes(query, normals, holes, scene.region, camera.near_z, local_eyes=local_eyes)
    if not len(eyes):
        centre = np.asarray(scene.region).mean(axis=0, keepdims=True)
        eyes = local_eyes(centre) if local_eyes is not None else centre

    tick = 1 / (job.settings.position_scale or POSITION_SCALE)
    focal = focal_px(*size, camera.half_fov_short_tan)
    budget = getattr(settings, "texture_bytes", None)
    price = opening_candidates(src, detected, query, eyes, job.settings.seed, focal, mode, tick=tick, budget=budget,
                               curve_rows=curve_rows, growth=growth, preview=preview,
                               report=log if skipped is None else partial(print, flush=True))
    log(f"openings timing: detection {perf_counter() - started:.3f}s")

    def place(choice):
        openings, choices = choice.kept, choice.prices
        records = [{mesh_bundle.OPENING_RIM: dict(polygons=[loop.tolist() for loop in pocket.rim.polygons],
                                                points=pocket.rim.points.tolist()),
                    "choice": choice._asdict()} for pocket, choice in zip(detected, choices, strict=True)]
        if not openings:
            return [{mesh_bundle.OPENINGS: records, "tris": ()}], None

        captured = [p for _, p in openings]
        pitches = [probe_pixels(p, eyes, focal)[0] for p in captured]
        meshes, selections = [], []
        retained = {i for i, rows in enumerate(curve_rows) if not choice.owned[rows[0]]}
        counts = {}
        for index, pocket in openings:
            plane = pocket.hole.plane
            corners, = pocket.loops
            wall = pocket.outline @ np.array([plane.u, plane.v]) + plane.d0 * plane.n
            # Reserve the corners and reveal before the allocator chooses the wall's remaining vertices.
            meshes.extend(rim_mesh(pocket, pocket.picture, border=wall, scale=1 / tick))
            records[index][mesh_bundle.OPENING_RIM] = dict(polygons=[pocket.aperture.tolist()],
                                                           points=pocket.rim.points.tolist())
            records[index]["corners"] = (wall - pocket.card_depth * plane.n).tolist()
            records[index]["choice"]["wall"] = wall_ids[id(plane)]
            records[index]["choice"]["quad"] = corners.tolist()
            records[index]["choice"]["visible_eyes"] = pocket.visible_eyes.tolist()
            owned = np.union1d(pocket.front, pocket.tris)
            painted = np.isin([curve_rows[i][0] for i in pocket.painted], owned).sum()
            counts[index] = (painted, len(retained.intersection(pocket.shifted)),
                             len(retained.intersection(pocket.crossing)))
            selections.append(owned)
            records[index].update({
                "front_triangles": source_rows[pocket.front].tolist(),
                "source_triangles": source_rows[pocket.tris].tolist(),
                "stand_in_objects": np.unique(src.tri_o[owned]).tolist(),
            })
        shape = opening_mesh(meshes)
        shape[mesh_bundle.OPENINGS] = records
        shape["curve_parts"] = curves
        shape["foreground"] = [part for parts in growth for part in parts]
        shape["wall_cuts"] = [(p, records[i][mesh_bundle.OPENING_RIM]) for i, p in openings]

        initial = len(shape["tris"])
        supports = {}

        def fit_lids(positions, tris):
            """Charge the surviving boundary to this allocation trial before accepting its budget."""
            from scipy.spatial import cKDTree
            from r3d.cards.openings.emit import held_rim
            from r3d.geometry import open_edges, weld_keeping

            stored, faces = weld_keeping(np.rint(positions / tick), tris)
            edges, _ = open_edges(faces)
            boundary = cKDTree(stored[np.unique(edges)] * tick)
            meshes.clear()
            for index, pocket in openings:
                rim = records[index][mesh_bundle.OPENING_RIM]
                supports.setdefault(index, rim["points"])
                pocket = replace(pocket, footprint=np.asarray(rim["polygons"][0]), envelope=None)
                border = held_rim(pocket, boundary, 1 / tick)
                plane = pocket.hole.plane
                depth = max(pocket.card_depth, plane.depth(border).max())
                corners = pocket.outline @ np.array([plane.u, plane.v]) + (plane.d0 - depth) * plane.n
                records[index]["corners"] = (np.rint(corners / tick) * tick).tolist()
                rim["points"] = np.unique(np.vstack((supports[index], border)), axis=0).tolist()
                tiles = rim_mesh(pocket, pocket.picture, border=border, scale=1 / tick)
                meshes.extend(tiles)
                records[index]["choice"].update(vertices=sum(len(m[0]) for m in tiles),
                                                 triangles=sum(len(m[2]) for m in tiles))
            shape.update(opening_mesh(meshes))
            return len(shape["tris"]) - initial

        shape["fit_lids"] = fit_lids

        def capture():
            scale, trials = choice.sizing or budget_scale(captured, pitches, budget)
            source = lit_source(job, scene, hide_cards=True, hidden_cards=hidden_cards, variant=reference_variant())
            counts["total"] = np.sum(list(counts.values()), axis=0)
            for card, (painted, shifted, crossing) in counts.items():
                log(f"openings thin parts: card={card} painted={painted} shift={shifted} crossing={crossing}")
            captures = []
            for slot, (owned, pocket) in enumerate(zip(selections, captured, strict=True)):
                index = openings[slot][0]
                tiles = len(picture_tiles(pocket.picture))
                pitch = texel_size(pocket, size, camera.half_fov_short_tan, index, choice=records[index]["choice"],
                                   eyes=eyes, scale=scale, tiles=tiles)
                plane = pocket.hole.plane
                rows = np.union1d(owned, pocket.fragments)
                behind = owned[(plane.depth(points[owned]) > pocket.card_depth).any(axis=1)]
                image = capture_opaque(plane, (pocket.outline,), (pocket.near, pocket.card_depth), pitch, source, job, scene,
                                       resolution=pocket.picture,
                                       triangles=source_rows[rows], tiled=tiles > 1, footprint=pocket.outline,
                                       background=source_rows[behind])
                captures.append(image)
            _, rgb = opening_shape(captured, captures, meshes, shape=shape, tonemap_white=scene.tonemap_white)
            shape["name"] += f".{job.asset_name}"
            shape["rule"]["match"] = None
            placement = Instance(int(src.tri_o[0]), np.eye(3), np.zeros(3), False, 0.)
            shape["copies"] = [(placement, (shape["positions"], rgb, shape["tris"], shape["materials"]))]

            def distribution(key):
                ratios = [records[i]["choice"][key] for i in choice.indices]
                ratios = [v for v in ratios if v is not None]
                if not ratios:
                    return {}
                values = np.percentile(ratios, list(SIDE_PERCENTILES.values()))
                return dict(zip(SIDE_PERCENTILES, values.tolist()))

            texels = sum(image.shape[0] * image.shape[1] for image in captures)
            bytes_ = sum(len(texture_asset.pack_ltex(page)) for page in shape["pages"])
            log(f"openings totals: {len(captured)} cards, {len(meshes)} tiles, {texels} texels, "
                f"{len(shape['pages'])} pages, {bytes_} bytes, scale={scale}, {trials} packing trials, "
                f"{len(shape['tris'])} card triangles, {choice.owned.sum()} source triangles freed, "
                f"median-eye={distribution('pitch_ratio')}, nearest-eye={distribution('nearest_pitch_ratio')}")

        return [shape], capture

    return price, place


def bake_geometry(job, scene, recorder=None, *, carve=False, sweep_details=None, choice_only=False):
    """Everything a mesh needs before its colours are final: the source, its
    ray intersector and the simplified geometry with the colours a smooth bake
    keeps. `scene` is None for a bare import."""
    settings = job.settings
    recorder = NULL_RECORDER if recorder is None else recorder
    with recorder.step("source load", 0) as step:
        src = load_source(settings)
        step["triangles_out"] = len(src.tri_v)
    kept_src, keep, selected = card_emit.card_rules(src, settings, carve=carve, recorder=recorder)
    tri_v, tri_t, tri_m = kept_src.tri_v, kept_src.tri_t, kept_src.tri_m
    accepted_cards, card_report = [], None
    if settings.cards is not None:
        # Card silhouette sampling needs the full source and its per-hit alpha test.
        with recorder.step("cards", len(src.tri_v)) as step:
            accepted_cards, card_report = card_emit.carded(src, settings, scene, selected)
            step["triangles_out"] = sum(report['drawn'] for _, _, report in accepted_cards)
        for name, report in card_report.items():
            share = "always" if report['forced'] else f"{report['see_through']:.3f}"
            log(f"cards: {name}: see-through={share}, covered={report['covered']:.3f} "
                f"(all area {report['covered_area']:.3f}), spill={report['spill']:.3f}, "
                f"objects kept={len(report['objects_kept'])}, accepted={report['accepted']}")
    matches = tuple(shape['rule']['match'] for _, shape, _ in accepted_cards)
    openings = getattr(settings, "openings", None)
    selected_cards = card_decide.replaced_triangles(src, matches)[keep] if matches else np.zeros(len(tri_v), dtype=bool)
    candidates = None
    skipped = []
    if openings is not None:
        rows = np.flatnonzero(~selected_cards)
        remainder = with_triangles(kept_src, tri_v[rows], tri_t[rows], tri_m[rows], tri_o=kept_src.tri_o[rows])
        source_rows = np.arange(len(src.tri_v))[keep][rows]
        glass = ()
        if settings.alpha_keep is not None:
            from r3d.light import triangle_mask

            dropped = np.flatnonzero(~keep & alpha_tested(src.textures)[src.tri_m])
            _, opaque = triangle_mask(src.p, src.uv, src.tri_v[dropped], src.tri_t[dropped],
                                      src.tri_m[dropped], src.textures, settings.alpha_keep)
            glass = src.p[src.tri_v[dropped[~opaque]]]
        with recorder.step("openings", len(rows)) as step:
            candidates = detect_openings(remainder, job, scene, openings.metre, source_rows, matches, glass,
                                         **({"preview": True, "skipped": skipped.append} if choice_only else {}))
            step["triangles_out"] = 0

    if choice_only:
        return (None if candidates is None else candidates[0](allocate.FLOOR_SHARE)), skipped

    prepare = partial(_prepare_geometry, job, scene, carve, sweep_details, src, kept_src, selected,
                      accepted_cards, card_report)
    if candidates is None:
        passes = prepare(recorder, selected_cards, [], None, None)
        next(passes)
        return next(passes)

    from r3d.cards.floor_saving import settle_cards
    from r3d.cards.openings.choice import corner_cost, report_store

    price, place = candidates
    prepared, pieces, prices, rejected = {}, {}, {}, {}

    def choose(share):
        with recorder.step("opening choice", len(rows), summed=True) as step:
            choice = price(share, rejected=rejected, report=None)
            step["triangles_out"] = int(choice.owned.sum())
        report_prices(choice, preview=True)
        prices[share] = choice
        return choice

    def allocate_choice(choice):
        if choice not in prepared:
            shapes, capture = place(choice)
            mask = selected_cards.copy()
            mask[rows[choice.owned]] = True
            passes = prepare(recorder, mask, shapes, choice.owned, pieces)
            prepared[choice] = next(passes), passes, shapes, capture
        return prepared[choice][0]

    def report_prices(choice, *, preview=False):
        for index, offer in enumerate(choice.prices):
            pocket, offer = rejected.get(index, (choice.evaluated[index], offer))
            if index not in rejected and not offer.card and pocket.picture:
                offer = offer._replace(triangles=corner_cost(pocket, settings.position_scale or POSITION_SCALE))
            report_store(log, index, pocket, offer, preview=preview)

    def check_joint():
        # A fitted lid may need extra faces along the surviving wall boundary.
        for index, pocket in winner.kept:
            offer = settled.prices[index]
            record = records[index]["choice"]
            triangles = record["triangles"]
            offer = offer._replace(triangles=triangles, cost=triangles + offer.ring)
            if getattr(openings, "choice", "auto") is not None and offer.floor_saved <= triangles:
                offer = offer._replace(card=False, reason="joint")
                rejected[index] = pocket, offer
            settled.prices[index] = offer
            record.update(offer._asdict())
        if any(index in rejected for index in winner.indices):
            return False
        capture()
        return True

    # Each retry excludes at least one more opening and restores its source rows.
    while True:
        try:
            winner, budget = settle_cards(choose, allocate_choice)
        except SettingsError:
            if prices:
                report_prices(next(reversed(prices.values())))
            raise
        summary = ", ".join(f"{share:g} ({len(c.kept)} kept)" for share, c in prices.items())
        log(f"openings settlement: priced {summary}, settled {budget.floor_share:g}, "
            f"second allocation {'yes' if len(prepared) > 1 else 'no'}")
        _, passes, shapes, capture = prepared[winner]
        records = mesh_bundle.opening_records(shapes[0])
        settled = prices.get(budget.floor_share)
        if settled != winner:
            settled = winner
        for record, result in zip(records, settled.prices, strict=True):
            record["choice"].update(result._asdict())
        prepared.clear()
        prices.clear()
        geometry = passes.send(check_joint if capture else None)
        if geometry is not None:
            report_prices(settled)
            return geometry


def retained_curves(parts, keep):
    """Carry the uncut source's connected parts through a face filter."""
    if not parts:
        return parts
    indices = np.cumsum(keep) - 1
    retained = []
    for part in parts:
        included = keep[part.triangles]
        if included.all():
            retained.append(replace(part, triangles=indices[part.triangles]))
        elif included.any():
            raise ValueError("face filter split a thin part")
    return retained


def _prepare_geometry(job, scene, carve, sweep_details, original_src, kept_src, selected, accepted_cards,
                      card_report, recorder, selected_cards, opening_shapes, replaced, piece_cache):
    """Yield the real first allocation, then complete only the chosen geometry."""
    settings, renderer = job.settings, job.renderer
    rng = np.random.default_rng(settings.seed)
    src = original_src
    if piece_cache is not None and not selected_cards.any():
        kept_src = with_triangles(kept_src, kept_src.tri_v, kept_src.tri_t, kept_src.tri_m)
    tri_v, tri_t, tri_m = kept_src.tri_v, kept_src.tri_t, kept_src.tri_m
    visibility_unit = mean_area(src.p, src.tri_v)
    scale = {} if settings.position_scale is None else {"position_scale": settings.position_scale}
    position_scale = POSITION_SCALE if settings.position_scale is None else settings.position_scale
    # Objects drawn wholly in another form, cards or curves, keep their shape there and need no rest triangles.
    masked_objects = np.setdiff1d(src.tri_o, kept_src.tri_o)
    drawn_elsewhere = np.empty(0, dtype=int)
    source = with_triangles(kept_src, kept_src.tri_v, kept_src.tri_t, kept_src.tri_m) if settings.simplify else None
    source_owners = np.unique(src.tri_o) if source is not None else ()
    light_only = uncut = None
    curve_parts = None
    if selected_cards.any():
        light_only = tri_v[selected_cards], tri_t[selected_cards], tri_m[selected_cards]
        drawn_elsewhere = np.setdiff1d(kept_src.tri_o[selected_cards], kept_src.tri_o[~selected_cards])
        tri_v, tri_t, tri_m = tri_v[~selected_cards], tri_t[~selected_cards], tri_m[~selected_cards]
        kept_src = with_triangles(kept_src, tri_v, tri_t, tri_m, tri_o=kept_src.tri_o[~selected_cards])
        if opening_shapes and opening_shapes[0].get("wall_cuts"):
            from r3d.cards.openings.ornaments import cut_wall

            # Plane rows refer to the remainder before pocket freeing.
            cuts = opening_shapes[0].pop("wall_cuts")
            uncut = kept_src
            parts = opening_shapes[0].pop("curve_parts", ())
            curve_parts = retained_curves(parts, ~replaced)
            protected = np.zeros(len(tri_v), dtype=bool)
            foreground = np.zeros_like(replaced)
            for rows in opening_shapes[0].pop("foreground"):
                foreground[rows] = True
            protected |= foreground[~replaced]
            for part in curve_parts:
                protected[part.triangles] = True
            clipped, removed = cut_wall(kept_src, cuts, replaced, protected=protected)
            if curve_parts:
                surviving = np.ones(len(tri_v), dtype=bool)
                surviving[removed] = False
                curve_parts = retained_curves(curve_parts, surviving)
            if len(removed):
                drawn_elsewhere = np.union1d(drawn_elsewhere, np.setdiff1d(kept_src.tri_o, clipped.tri_o))
            kept_src = clipped
            tri_v, tri_t, tri_m = kept_src.tri_v, kept_src.tri_t, kept_src.tri_m
    rim = None
    if opening_shapes:
        from r3d.cards.openings.rims import rim_ticks

        for shape in opening_shapes:
            mesh_bundle.validate_openings(shape[mesh_bundle.OPENINGS])
        rim = rim_ticks(opening_shapes, position_scale)
    src = kept_src
    # A closed double-sided shell, cloth built as two skins, collapses to one sheet halfway between them, drawn
    # from both sides: the skin the camera region faces moves onto it, the far skin and the rim where the two meet
    # leave the geometry, and the far skin stays what the sheet shows from behind.
    listed = np.isin(tri_m, [index for index, name in enumerate(src.names) if name in settings.double_sided])
    region = far_skin_region(settings, scene) if listed.any() else None
    shell = np.zeros(len(tri_v), dtype=bool)
    if region is not None:
        piece = closed_shells(src.p, tri_v)
        shell = np.isin(piece, piece[listed & (piece >= 0)])
    for part in curve_parts or ():
        shell[part.triangles] = False
    if shell.any():
        with recorder.step("midsurface", len(tri_v), summed=True) as step:
            fabric_piece = np.where(shell, piece, -1)
            far, near = far_skins(src.p, tri_v, fabric_piece, np.mean(region, axis=0))
            sheet = midsurface.collapse(src.p, tri_v, far, fabric_piece, RayQuery, near=near)
            far_rows = np.flatnonzero(sheet.far)
            rim_count = int((~sheet.drawn & ~sheet.far).sum())
            shells = np.unique(piece[shell])
            kept = len(np.setdiff1d(shells, piece[sheet.sheet]))
            log(f"midsurface: {int(shell.sum())} triangles of the {len(shells)} closed shells of "
                f"{', '.join(sorted({src.names[m] for m in tri_m[shell]}))}: {len(far_rows)} far skin and {rim_count} rim "
                f"dropped, the rest moved halfway to the far skin; {kept} shells keep both skins")
            src = with_triangles(src, tri_v, tri_t, tri_m, p=sheet.points)
            # A glTF source colours its points: the moved ones take their source point's colour.
            src.colors = None if src.colors is None else src.colors[sheet.source]
            far_src = with_triangles(src, tri_v[far_rows], tri_t[far_rows], tri_m[far_rows])
            sheet_rows = np.flatnonzero(sheet.sheet)
            src.far_skin = SimpleNamespace(src=far_src, skin=midsurface.FarSkin(
                RayQuery(src.p, far_src.tri_v) if len(far_rows) else None, src.p[far_src.tri_v], piece[far_rows],
                src.p[sheet.tri_v[sheet_rows]], piece[sheet_rows], sheet.thickness[sheet_rows]))
            keep = sheet.drawn
            curve_parts = retained_curves(curve_parts, keep)
            tri_v, tri_t, tri_m = sheet.tri_v[keep], tri_t[keep], tri_m[keep]
            src.tri_o = src.tri_o[keep]
            src.tri_v, src.tri_t, src.tri_m = tri_v, tri_t, tri_m
            step["triangles_out"] = len(tri_v)
    with recorder.step("stacked copies", len(tri_v), summed=True) as step:
        # The same surface placed twice ties with itself in depth: one copy stays and draws it.
        copies = stacked_copies(src.p, tri_v, src.tri_o, seal_tolerance(position_scale))
        for part in curve_parts or ():
            copies.drop[part.triangles] = False
        copy_objects = np.unique(src.tri_o[copies.drop])
        for obj in copy_objects:
            log(f"stacked copies: {src.object_names[obj]} ({int((src.tri_o[copies.drop] == obj).sum())} faces) "
                f"lies on {src.object_names[copies.kept_by[int(obj)]]}")
        if copies.drop.any():
            keep = ~copies.drop
            curve_parts = retained_curves(curve_parts, keep)
            tri_v, tri_m = tri_v[keep], tri_m[keep]
            tri_t = None if tri_t is None else tri_t[keep]
            src.tri_o = src.tri_o[keep]
            src.tri_v, src.tri_t, src.tri_m = tri_v, tri_t, tri_m
        step["triangles_out"] = len(tri_v)
    if curve_parts is None:
        thinned = thinned_triangles(settings.thin, tri_m, src.names)
        curve_parts = thin_parts_at(src.p, tri_v, renderer.variant.triangles, thinned) if settings.curves else []
    excluded = np.zeros(len(tri_v), dtype=bool)
    for part in curve_parts:
        excluded[part.triangles] = True
    drawn_elsewhere = np.union1d(drawn_elsewhere, np.setdiff1d(src.tri_o[excluded], src.tri_o[~excluded]))
    if selected:
        remaining = set(src.tri_o.tolist())
        selected = {obj: rule for obj, rule in selected.items() if obj in remaining}
    if carve and settings.simplify and scene is not None:
        masked = np.flatnonzero(alpha_tested(src.textures))
        selected |= free_repeats(src.p, tri_v, tri_m, src.tri_o, src.object_names, selected, position_scale, masked)
    carved_keep = thin_meshes(src, selected, settings.thin, settings.seed) if selected else None
    with recorder.step("visibility", len(tri_v), summed=True) as step:
        intersector = None
        visibility = renderer.visibility
        if visibility or job.bake:
            intersector = RayQuery(src.p, tri_v) if len(tri_v) else None
        # Visibility is the drawn geometry's own; light also meets the replaced material.
        light_src = src
        if light_only is not None:
            drawn = (tri_v, tri_t, tri_m) if uncut is None else (uncut.tri_v, uncut.tri_t, uncut.tri_m)
            light_src = with_triangles(src, *(np.concatenate(pair) for pair in zip(drawn, light_only, strict=True)))
        occluder = intersector if light_only is None or not job.bake else RayQuery(src.p, light_src.tri_v)
        double_names = settings.double_sided
        seen = np.ones(len(tri_v), dtype=bool)
        if visibility and len(tri_v):
            double = np.array([src.names[material] in double_names for material in tri_m])
            view_query = intersector
            if opening_shapes and len(opening_shapes[0]["tris"]):
                card, = opening_shapes
                view_query = RayQuery(np.concatenate((src.p, card["positions"])),
                                      np.concatenate((tri_v, card["tris"] + len(src.p))))
            seen = visible_triangles(visibility, scene, src.p, tri_v, double, view_query, settings.seed,
                                     visibility_unit)
        if rim is not None:
            from r3d.cards.openings.rims import rim_locks

            rim_vertices = rim_locks(np.rint(src.p * position_scale), rim)
            seen |= rim_vertices[tri_v].any(axis=1)
        visibility_culled = set(np.setdiff1d(src.tri_o, src.tri_o[seen]).tolist()) if visibility else set()
        step["triangles_out"] = int(seen.sum())
    with recorder.step("thin", int(seen.sum()), summed=True) as step:
        points, held = src.p, np.zeros(len(tri_v), dtype=bool)
        seen_for_thinning = int(seen.sum())
        # Keep the source's share in the thinning ratio when cards take its place.
        if settings.simplify and light_only is not None and len(light_only[0]):
            card_faces, _, card_materials = light_only
            if visibility:
                card_double = np.isin(card_materials, [i for i, name in enumerate(src.names) if name in double_names])
                query = occluder if job.bake else RayQuery(src.p, light_src.tri_v)
                card_seen = visible_triangles(visibility, scene, src.p, card_faces, card_double, query,
                                              settings.seed, visibility_unit)
                seen_for_thinning += int(card_seen.sum())
            else:
                seen_for_thinning += len(card_faces)
        floor = renderer.variant.triangles if settings.simplify else None
        keep, piece = thin_choice(src, tri_v, tri_m, settings, floor, seen_for_thinning, selected)
        if np.any(keep < 1):
            kept, points, tri_v = thin(src.p, tri_v, piece, keep, rng)
            seen &= kept
            held = keep < 1
        if selected:
            carved = np.isin(src.tri_o, list(selected))
            seen[carved] = carved_keep[carved]
        seen &= ~excluded
        if curve_parts and not seen.any():
            raise ValueError(f"{job.asset_name}: every shown triangle is thin; its curves need a mesh to belong to")
        step["triangles_out"] = int(seen.sum())
    shown_v, shown_m, shown_o, shown_h = tri_v[seen], tri_m[seen], src.tri_o[seen], held[seen]
    boxes = []
    mesh_report = dict(masked_objects=[src.object_names[obj] for obj in masked_objects], box_objects=boxes,
                       copy_objects=[src.object_names[obj] for obj in copy_objects])
    required_owners = np.setdiff1d(source_owners, np.union1d(np.union1d(masked_objects, drawn_elsewhere),
                                                             copy_objects), assume_unique=True).astype(int)
    shapes = [] if carve else None
    with recorder.step("light", len(shown_v), summed=True) as step:
        bounce = path_light_for(light_src, job, scene)
        curves = []
        for part in curve_parts:
            curve = fit_curve(src.p, src.tri_v, part)
            if job.bake:
                curve = light_curve(curve, src, part, occluder, scene.lights, job.bake.ray_offset, bounce,
                                    ao=job.bake.ao, bounce_intensity=scene.indirect.intensity,
                                    double_sided=np.isin(src.tri_m[part.triangles],
                                                          [i for i, name in enumerate(src.names) if name in double_names]))
            else:
                curve = light_curve(curve, src, part, None, [], 0)
            curves.append(curve)
        if uncut is not None and curves:
            # One retained set serves every card, including tubes wholly ahead of the capture volume.
            records = mesh_bundle.opening_records(opening_shapes[0])
            first = next(record for record in records if "source_triangles" in record)
            first["choice"]["kept_curves"] = [curve.tube_key(position_scale) for curve in curves]
        if settings.simplify:
            log("splitting evenly")
            wp, wt = weld_keeping(points, shown_v)
            if rim is not None:
                ticks = np.rint(wp * position_scale)
                pinned = rim_locks(ticks, rim)
                wp[pinned] = ticks[pinned] / position_scale
            dp, dt, ownership = densify(wp, wt, np.column_stack([shown_m, shown_o, shown_h]),
                                        settings.simplify.dense_edge)
            dm, do, dh = ownership.T
        else:
            dp, dt, dm, do, dh = points, shown_v, shown_m, shown_o, shown_h
        if rim is not None:
            # At a half-tick boundary, the lighting weld must keep the rim's output tick.
            ticks = np.rint(dp * position_scale)
            pinned = rim_locks(ticks, rim)
            dp = dp.copy()
            dp[pinned] = ticks[pinned] / position_scale
        carved = np.isin(do, list(selected))
        parts = [(material, do[mask], hold, *compact(dp, dt[mask]))
                 for material in range(len(src.names)) for split in (carved, ~carved) for hold in (False, True)
                 for mask in [(dm == material) & split & (dh.astype(bool) == hold)] if np.any(mask)]
        all_pos, all_rgb, all_tris, all_double, all_mat, all_obj, all_held = [], [], [], [], [], [], []
        base = 0
        for material, owners, hold, mp, mt in parts:
            started = perf_counter()
            double = src.names[material] in double_names
            if job.bake and not np.all(np.isin(owners, list(selected))):
                vpos, vrgb, vtris, owners = shade_lit(src, job, scene, material, mp, mt, double, occluder, bounce,
                                                         labels=owners)
            else:
                vpos, vrgb, vtris = shade_unlit(src, material, mp, mt, double)
            all_pos.append(vpos)
            all_rgb.append(vrgb)
            all_tris.append(vtris + base)
            all_double.append(np.full(len(vtris), int(double)))
            all_mat.append(np.full(len(vtris), material))
            all_obj.append(owners)
            all_held.append(np.full(len(vtris), hold))
            base += len(vpos)
            log(f"  {src.names[material]}: {len(vpos)} vertices")
            log(f"shade timing: material={src.names[material]} {perf_counter() - started:.3f}s")
        positions = np.concatenate(all_pos) if all_pos else np.empty((0, 3))
        rgb = np.concatenate(all_rgb) if all_rgb else np.empty((0, (2 if src.two_sided else 1) * RGB_CHANNELS), dtype=int)
        tris = np.concatenate(all_tris) if all_tris else np.empty((0, 3), dtype=int)
        tri_double = np.concatenate(all_double) if all_double else np.empty(0, dtype=int)
        tri_mat = np.concatenate(all_mat) if all_mat else np.empty(0, dtype=int)
        owners = np.concatenate(all_obj) if all_obj else np.empty(0, dtype=int)
        missing = np.setdiff1d(required_owners, owners)
        stand_ins = _missing_stand_ins(source, missing, visibility_culled, boxes, job, scene, occluder, bounce)
        step["triangles_out"] = len(tris)
    ceiling = getattr(renderer.variant, "ceiling", None)
    # Cards are paid first: each copy draws its card and each prototype stores it.
    fit_lids = opening_shapes[0].pop("fit_lids", None) if opening_shapes else None
    opening_triangles = sum(len(shape["tris"]) for shape in opening_shapes)
    card_triangles = (opening_triangles + sum(report['drawn'] for _, _, report in accepted_cards),
                      opening_triangles + sum(report['triangles'] for _, _, report in accepted_cards))
    deferred_skirts: skirts.SkirtEdges | None = None
    budget = allocate.SharedError(0., {})
    with recorder.step("allocation", len(tris), summed=True) as step:
        if len(required_owners):
            steps = settings.simplify
            allocation = Allocation(
                tri_o=owners, object_names=src.object_names, material_names=src.names, selection=selected,
                double_sided=tuple(i for i, name in enumerate(src.names) if name in double_names),
                ceiling=ceiling, fixed=card_triangles, boundary_cost=fit_lids,
                split_rate=allocate.SPLIT_RATE if getattr(renderer, "fit", None) is not None else 0.0,
                shade=(lambda p, c, t, m, **kw: shade_placed(src, job, scene, p, c, t, m, occluder, bounce, **kw))
                      if job.bake else None,
                shade_shared=(lambda p, c, t, m, **kw: shade_placed(src, job, scene, p, c, t, m, occluder, bounce,
                                                                   preserve_corners=True, **kw))
                             if job.bake and carve else None,
                report=mesh_report, shapes=shapes, held=np.concatenate(all_held) if all_held else None,
                stand_ins=stand_ins, defer_skirts=bool(getattr(renderer, "face_samples", None)),
                camera=seal_camera(scene) if steps.seal_seams else None)
            started = perf_counter()
            budget, passes = simplify(
                positions, rgb.astype(np.float64), tris, tri_mat, renderer.variant.triangles,
                allocation=allocation, colour_deviation=steps.colour_deviation, seal_seams=steps.seal_seams,
                locked_ticks=rim, defer=True, piece_cache=piece_cache, **scale)
            log(f"allocation timing: total {perf_counter() - started:.3f}s")
    capture = yield budget
    with recorder.step("simplify", len(tris)) as step:
        if len(required_owners):
            started = perf_counter()
            positions, rgb, tris, tri_mat = next(passes)
            log(f"simplify timing: total {perf_counter() - started:.3f}s")
            del passes
            deferred_skirts = allocation.skirts
            rgb = np.clip(np.round(rgb), 0, 255).astype(np.int64)
            tri_double = np.isin(tri_mat, [index for index, name in enumerate(src.names) if name in double_names]).astype(np.int64)
        step["triangles_out"] = len(tris)
    if capture:
        with recorder.step("opening capture", int(replaced.sum())) as step:
            if not len(required_owners):
                fit_lids(positions, tris)
            if not capture():
                yield None
                return
            step["triangles_out"] = len(opening_shapes[0]["tris"])
        rim = rim_ticks(opening_shapes, position_scale)
    geometry = SimpleNamespace(src=src, intersector=occluder, positions=positions, rgb=rgb, tris=tris,
                               tri_double=tri_double, tri_mat=tri_mat, scale=scale, bounce=bounce,
                               mesh_report=mesh_report, curves=curves, skirts=deferred_skirts, rim=rim)
    far_stored = far_drawn = 0
    if shapes is not None:
        rows = mesh_report['impostors'] = []
        region = getattr(scene, "region", None)
        full_query = (RayQuery(original_src.p, original_src.tri_v,
                               hit_filter=AlphaTest(original_src, settings.alpha_keep))
                      if shapes and region is not None else None)
        panel, tolerance, hysteresis = switch_inputs()
        score = getattr(getattr(renderer, 'fit', None), 'score', None)
        size = panel if score is None else score.size
        # The sweep measures heights in its own picture, so the panel's tolerance is scaled to that picture's focal.
        panel_scale = min(panel) / min(size)
        tolerance /= panel_scale
        hysteresis /= panel_scale
        placement = world_placement(scene, job.object) if full_query is not None and job.object is not None else None
        view = SwitchView(full_query, size, panel_scale, tolerance, hysteresis, placement)
        for shape in shapes:
            row, stored, drawn = bake_far_level(original_src, job, scene, geometry, shape, view, sweep_details, recorder)
            rows.append(row)
            far_stored += stored
            far_drawn += drawn
    for group, card_shape, _ in accepted_cards:
        shade_cards(src, job, scene, group, card_shape, occluder, bounce)
        shapes = [] if shapes is None else shapes
        shapes.append(card_shape)
    if opening_shapes:
        shapes = [*(shapes or ()), *opening_shapes]
    if card_report is not None:
        mesh_report['cards'] = card_report
    if len(source_owners):
        counts = mesh_report.get('object_triangles', {})
        missing_output = [source.object_names[obj] for obj in required_owners if not counts.get(obj)]
        if missing_output:
            raise SettingsError(f"source objects emitted zero triangles: {', '.join(missing_output)}")
        for group, shape, _ in accepted_cards:
            for copy in group.copies:
                owner = int(copy.object_name)
                counts[owner] = counts.get(owner, 0) + len(shape['tris'])
        for shape in opening_shapes:
            for record in mesh_bundle.opening_records(shape):
                triangles = record["choice"]["triangles"]
                for owner in record.get("stand_in_objects", ()):
                    counts[owner] = counts.get(owner, 0) + triangles
        mesh_report['object_triangles'] = [dict(name=source.object_names[obj], triangles=counts.get(obj, 0))
                                           for obj in source_owners]
        mesh_report['visibility_floors'] = {source.object_names[obj]: len(stand_ins[obj][2])
                                          for obj in stand_ins if obj in visibility_culled}
    extra = 0 if len(required_owners) else sum(len(shape["tris"]) for shape in opening_shapes) - opening_triangles
    drawn = mesh_report.get('scene_total', len(tris) + card_triangles[0]) + far_drawn + extra
    stored = mesh_report.get('stored_total', len(tris) + card_triangles[1]) + far_stored + extra
    mesh_report.update(scene_total=drawn, output_triangles=drawn, stored_total=stored)
    allocate.check(drawn, stored, renderer.variant.triangles, ceiling)
    geometry.shapes = shapes
    yield geometry


def far_candidates(src, job, scene, geometry, shape):
    """Bind the candidate bakes so selection can measure each before baking the next."""
    args = src, shape, job.settings.alpha_keep, job.settings.seed
    radiance = card_radiance(job, scene, geometry.intersector, geometry.bounce)
    lighting = radiance, scene.tonemap_white if job.bake else 0.0

    def make_views():
        first, _ = shape['copies'][0]
        centre, radius = shape_sphere(shape)
        ids = src.tri_o == int(first.object_name)
        sub = with_triangles(src, src.tri_v[ids], src.tri_t[ids], src.tri_m[ids])
        query = RayQuery(sub.p, sub.tri_v, hit_filter=AlphaTest(sub, job.settings.alpha_keep))
        symmetric = radius > 0 and symmetry.is_symmetric(symmetry.rotational_difference(
            query, place(centre[None], first.linear, first.position)[0], radius, first.linear[:, views.UP_AXIS]))
        return views.make_views(*args, VIEWS_SIDE, symmetric, *lighting)

    return make_views, partial(make_impostor, *args, *lighting), partial(make_axial, *args, *lighting)


def bake_far_level(src, job, scene, geometry, shape, view, sweep_details, recorder):
    """Measure and attach the prototype's chain, with its stored and drawn triangle costs."""
    copies = shape['copies']
    finest = len(copies[0][1][2])
    name = src.object_names[int(copies[0][0].object_name)]
    policy = shape['rule'].get('impostor', IMPOSTOR_AUTO)
    authored = policy == IMPOSTOR_ALWAYS
    crossed = None

    def candidates():
        nonlocal crossed
        make_views, make_crossed, make_axial = far_candidates(src, job, scene, geometry, shape)
        # The crossed candidate identifies flat prototypes before a grid is baked.
        crossed = make_crossed()
        if crossed is not None and single_card(crossed) and not authored:
            return
        yield make_views()
        yield crossed
        crossed = None
        yield make_axial()

    pending = filter(None, candidates()) if (
        policy != IMPOSTOR_NEVER and (view.query is not None or authored)) else iter(())
    first_level = next(pending, None)
    one_card = crossed is not None and single_card(crossed)
    summaries = {}
    if crossed is not None:
        summaries[crossed.kind] = replace(crossed, shape={}, view_of=None)
    if authored and first_level is None:
        raise SettingsError(f'{name}: impostor = "{IMPOSTOR_ALWAYS}", but its cards cover nothing')
    coarsest, chain, level_triangles, level_bytes = None, [], 0, 0
    switches, sweeps, captures = {}, {}, {}
    details_out = sweep_details(name) if first_level is not None and sweep_details is not None else None
    stored = drawn = 0
    if first_level is not None:
        double_sided = [i for i, material in enumerate(geometry.src.names) if material in job.settings.double_sided]
        groups = prototype_groups(shape, double_sided)
        levels, meshes = {}, {}
        for (mirrored, _), group in groups.items():
            first, _ = group[0]
            reflect = np.diag([-1 if mirrored else 1, 1, 1])
            mesh, width = shape_mesh(job, scene, geometry, shape, group, reflect, double_sided, recorder)
            meshes[id(first)] = mesh, width
            cuts = drawn_levels(mesh, reflect)
            levels.update((int(instance.object_name), cuts) for instance, _ in group)
        shape['level_meshes'] = meshes
        coarsest = min(coarsest_triangles(mesh) for mesh, _ in meshes.values())

        def measure(level):
            summaries.setdefault(level.kind, replace(level, shape={}, view_of=None))
            eligible = authored or far_drawn_triangles(level) < coarsest
            if view.query is None or (not eligible and details_out is None):
                return None
            details = captures.setdefault(level.kind, {}) if details_out is not None else None
            switch, sweep = measured_switch(src, shape, level, scene, levels, view, details=details)
            switches[level.kind], sweeps[level.kind] = switch, sweep
            return switch if eligible else None

        if authored:
            measure(first_level)
            chain = [first_level]
        else:
            pending = iter_chain((first_level,), pending)
        del first_level
        chain.extend(far_chain(pending, measure, carved=shape, limit_px=view.limit))
        cards_only = bool(chain) and (authored or always_card(sweeps.get(chain[0].kind, [])))
        if cards_only:
            chain[0] = replace(chain[0], error=0.0)
            shape['cards_only'] = True
            level_triangles = sum(len(mesh.tris) for mesh, _ in meshes.values())
            for group in groups.values():
                first = geometry.src.object_names[int(group[0][0].object_name)]
                mesh_id = mesh_bundle.shape_id(shape.get('name', job.asset_name), shape['rule'], first,
                                               sibling=mesh_bundle.FAR_SUFFIX_ROOM)
                level_bytes += sum(len(blob) for _, _, blob in shape_products(
                    job, shape, mesh_id, meshes[id(group[0][0])]))
            stored -= finest * len(groups)
            drawn = len(copies) * (far_drawn_triangles(chain[0]) - finest)
        if chain:
            shape['fars'] = chain
            stored += len(groups) * sum(len(level.shape['tris']) for level in chain)
    else:
        cards_only = False
    report_levels = [dict(kind=FAR_KIND_NAMES[level.kind], triangles=len(level.shape['tris']),
                          page_bytes=sum(len(texture_asset.pack_ltex(page)) for page in level.shape['pages']),
                          switch_px=switches.get(level.kind), error=level.error) for level in chain]
    first = chain[0] if chain else next(iter(summaries.values()), None)
    switch = switches.get(first.kind) if first is not None else None
    sweep = sweeps.get(first.kind, []) if first is not None else []
    if first is not None and details_out is not None:
        details_out.update(captures.get(first.kind, {}))
    row = dict(shape=name, impostor_policy=policy, copies=len(copies), finest_triangles=finest,
               coarsest_triangles=coarsest, single_card=one_card,
               impostor_triangles=far_drawn_triangles(chain[0]) if chain else 0,
               silhouette=None if first is None else first.silhouette, depth=None if first is None else first.depth,
               openness=None if first is None else first.openness, error=None if first is None else first.error,
               deviation=None if first is None else first.deviation, levels=report_levels,
               qualified=bool(chain), texture_bytes=sum(level['page_bytes'] for level in report_levels),
               switch_px=switch, cards_only=cards_only, dropped_triangles=level_triangles, dropped_bytes=level_bytes)
    log("impostor: " + ", ".join(f"{key}={value}" for key, value in row.items()))
    row['sweep'] = [asdict(step) for step in sweep]
    return row, stored, drawn


def far_drawn_triangles(level):
    return len(QUAD_TRIANGLES) if level.kind == FAR_VIEWS else len(level.shape['tris'])


def card_radiance(job, scene, occluder, bounce, *, double_sided=True):
    """Bind the job's lighting for world-space texel points on a card with one normal."""
    def radiance(points, normal):
        if not job.bake:
            return np.ones_like(points)
        return light(points, np.broadcast_to(normal, points.shape), np.full(len(points), double_sided, bool),
                     occluder, scene.lights, job.bake.ray_offset, bounce=bounce, ao=job.bake.ao,
                     bounce_intensity=scene.indirect.intensity)

    return radiance


def shade_cards(src, job, scene, group, shape, occluder, bounce):
    """Place and light a shared card shape at each copy's world transform."""
    albedo = shape['albedo']
    copies = []
    for instance in group.copies:
        p, faces = place_triangles(shape['positions'], shape['tris'], instance)
        normals = place(shape['normals'], instance.linear, 0.0)
        if not job.bake:
            colours = np.tile(encode_srgb8(albedo), 2)
        elif src.names[group.material] in job.settings.double_sided:
            # Double-sided cards represent leaves facing every way, so both faces take the brighter side.
            radiance = light(p, normals, np.ones(len(p), bool), occluder, scene.lights,
                             job.bake.ray_offset, bounce=bounce, ao=job.bake.ao,
                             bounce_intensity=scene.indirect.intensity)
            colours = np.tile(to_srgb8(albedo * radiance, scene.tonemap_white), 2)
        else:
            colours = sided_light(p, normals, np.ones(len(p), bool), albedo, albedo, occluder,
                                  scene, job, bounce=bounce)
        copies.append((instance, (p, colours, faces, shape['labels'])))
    shape['copies'] = copies


def shade_placed(src, job, scene, positions, rgb, tris, labels, intersector, bounce, *, preserve_corners=False,
                 groups=None, lit=True):
    """Light placed triangles in material groups and return their source face rows."""
    out_p, out_c, out_t, out_rows = [], [], [], []
    base = 0
    groups = labels if groups is None else groups
    for group in np.unique(groups):
        rows = np.flatnonzero(groups == group)
        material = labels[rows[0]]
        p, t = compact(positions, tris[rows])
        double = src.names[material] in job.settings.double_sided
        if lit:
            p, c, t, rows = shade_lit(src, job, scene, material, p, t, double, intersector, bounce,
                                      labels=rows, preserve_corners=preserve_corners)
        else:
            p, c, t = shade_unlit(src, material, p, t, double)
        out_p.append(p)
        out_c.append(c)
        out_t.append(t + base)
        out_rows.append(rows)
        base += len(p)
    rows = np.concatenate(out_rows)
    mesh = np.concatenate(out_p), np.concatenate(out_c), np.concatenate(out_t), labels[rows]
    return mesh, rows


def flat_colours(job, scene, geometry, face_samples, **knobs):
    """One colour per triangle of `geometry` for a flat variant's
    (samples, min, max, area) options. `knobs` are face_colours' own: placement; `sky_rays` replaces every sky
    light's own ray count. In a scene with a double-sided material (shade_lit()) each colour has six channels:
    the front, lit on the face normal alone, then the back, the face turned over and lit with what it shows
    from behind (back_albedo_at()), zero for a single-sided face."""
    src, settings = geometry.src, job.settings
    samples, sample_min, sample_max, sample_area = face_samples
    double_materials = {index for index, name in enumerate(src.names) if name in settings.double_sided}
    lights = scene.lights
    if "sky_rays" in knobs:
        rays = knobs.pop("sky_rays")
        lights = [{**item, "rays": rays} if item["type"] == "sky" else item for item in lights]
    front_albedo = lambda centres, spacing, material: albedo_at(src, centres, spacing, material)  # noqa: E731
    def coloured(tris, materials, double, albedo_of):
        return face_colours(geometry.positions, tris, geometry.tri_mat, materials, double, albedo_of,
                            geometry.intersector, lights, job.bake.ray_offset, scene.tonemap_white, samples,
                            max_samples=sample_max, sample_area=sample_area, min_samples=sample_min,
                            bounce=geometry.bounce, ao=job.bake.ao, bounce_intensity=scene.indirect.intensity, **knobs)

    every = range(len(src.names))
    if not src.two_sided:
        return coloured(geometry.tris, every, double_materials, front_albedo)
    # A point of a face has no normal here: its back reads the far skin's nearest point (back_albedo_at()).
    back_albedo = lambda centres, spacing, material: back_albedo_at(  # noqa: E731
        src, centres, None, front_albedo(centres, spacing, material), spacing)
    front = coloured(geometry.tris, every, set(), front_albedo)
    back = coloured(geometry.tris[:, ::-1], sorted(double_materials), set(), back_albedo)
    return np.concatenate([front, back], axis=1)


def finish_skirts(geometry, face_rgb):
    """Append skirts after the surface colours have been sampled."""
    borders = getattr(geometry, "skirts", None)
    if borders is None:
        return geometry, face_rgb
    labels = np.column_stack((geometry.tri_double, geometry.tri_mat))
    p, c, t, labels = skirts.append_skirts(geometry.positions, geometry.rgb, geometry.tris, labels, borders)
    double, materials = labels.T
    face_rgb = np.concatenate((face_rgb, np.repeat(face_rgb[borders.adjacent], skirts.TRIANGLES_PER_QUAD, axis=0)))
    fields = dict(positions=p, rgb=c, tris=t, tri_double=double, tri_mat=materials, skirts=None)
    return SimpleNamespace(**(vars(geometry) | fields)), face_rgb


def write_baked(job, scene, out_dir, name, geometry=None, recorder=None):
    """Write a mesh bundle from prepared geometry or its source, returning the rest mesh.
    A fitted renderer's rest is its plain CPU start; the later CPU levels stage builds its hierarchy.
    Copy prototypes retain their levels and colour sets."""
    renderer = job.renderer
    out_dir = pathlib.Path(out_dir)
    recorder = NULL_RECORDER if recorder is None else recorder
    geometry = bake_geometry(job, scene, recorder, carve=True) if geometry is None else geometry
    if getattr(renderer, "fit", None) and not len(geometry.tris):
        raise SettingsError(f"fitted variant {renderer.variant.name!r} has no rest mesh")
    face_rgb = None
    if renderer.face_samples and len(geometry.tris):
        with recorder.step("face colours", len(geometry.tris)):
            face_rgb = flat_colours(job, scene, geometry, renderer.face_samples)
    geometry, face_rgb = finish_skirts(geometry, face_rgb)
    entries = []
    mesh = SimpleNamespace(pos=geometry.positions, tris=geometry.tris, clusters=[], nodes=[])
    if len(geometry.tris):
        entries, mesh = rest_bundle_entries(
            name, geometry.positions, None if renderer.face_samples else geometry.rgb, geometry.tris,
            geometry.tri_double, face_rgb=face_rgb, recorder=recorder, mesh_builder=bake_lit_mesh,
            meshlet_triangles=job.settings.meshlet_triangles, morph=morph_blob if job.settings.morph else None,
            lod=job.settings.lod and getattr(renderer, "fit", None) is None,
            locked_ticks=getattr(geometry, "rim", None), **geometry.scale)
    copies, rims = [], None
    curves = getattr(geometry, "curves", None)
    if curves:
        entries.append((lcol_asset.sibling_name(name, curve_format.NAME_SUFFIX), curve_asset.TYPE,
                        curve_asset.write_curves(curves, mesh.position_scale,
                                                 scene.tonemap_white if job.bake else 0.0)))
    for shape in getattr(geometry, "shapes", None) or ():
        if mesh_bundle.OPENINGS in shape and not len(shape["tris"]):
            rims = shape[mesh_bundle.OPENINGS]
            continue
        products, placed = write_shape(job, scene, out_dir, name, geometry, shape, recorder)
        entries.extend(products)
        copies.extend(placed)
    with recorder.step("write", len(mesh.tris)):
        bundle = out_dir / f"{name}{mesh_bundle.SUFFIX}"
        bundle.write_bytes(mesh_bundle.encode(entries, copies, rims=rims))
    if any(mesh_bundle.opening_records(row) for row in copies):
        from r3d.cards.openings.report import report_opening_leaks

        report_opening_leaks(job, scene, bundle)
    return mesh


def write_shape(job, scene, out_dir, name, geometry, shape, recorder):
    """One local mesh per handedness and double-sided mask (copies joined by surface keep their own materials,
    which may differ in sidedness), with colour sets following its baked array order."""
    double_sided = [i for i, material in enumerate(geometry.src.names) if material in job.settings.double_sided]
    groups = prototype_groups(shape, double_sided)
    chain = shape.get('fars', ())
    meshes = shape.get('level_meshes', {})
    entries, rows = [], []
    for (mirrored, _), copies in sorted(groups.items(), key=lambda group: group[0][0]):
        first, _ = copies[0]
        first_name = geometry.src.object_names[int(first.object_name)]
        suffix = mesh_bundle.FAR_SUFFIX_ROOM
        mesh_id = mesh_bundle.shape_id(shape.get('name', job.asset_name), shape['rule'], first_name,
                                       sibling=suffix if chain else "")
        reflect = np.diag([-1 if mirrored else 1, 1, 1])
        cards_only = shape.get('cards_only', False)
        if not cards_only:
            built = meshes.get(id(first))
            if built is None:
                try:
                    built = shape_mesh(job, scene, geometry, shape, copies, reflect, double_sided, recorder)
                except MeshIndexLimit:
                    records = mesh_bundle.opening_records(shape)
                    active = [i for i, record in enumerate(records) if "source_triangles" in record]
                    if not active:
                        raise
                    (instance, (p, rgb, t, labels)), = copies
                    if len(active) > 1:
                        split = active[len(active) // 2]
                        middle = sum(records[i]["choice"]["triangles"] for i in active if i < split)
                        batches = records[:split], records[split:]
                    elif len(t) > 1:
                        # Both parts of a single lid need its source record to remain fixed occluders.
                        middle = len(t) // 2
                        batches = records, [records[active[0]]]
                    else:
                        raise
                    start = 0
                    for index, (batch, end) in enumerate(zip(batches, (middle, len(t)), strict=True), start=1):
                        faces = t[start:end]
                        pages = np.unique(shape["vertex_pages"][faces])
                        part = dict(shape, name=mesh_bundle.part_name(shape["name"], index),
                                    pages=[shape["pages"][page] for page in pages],
                                    vertex_pages=np.searchsorted(pages, shape["vertex_pages"]),
                                    copies=[(instance, (p, rgb, faces, labels[start:end]))])
                        part[mesh_bundle.OPENINGS] = batch
                        products, placed = write_shape(job, scene, out_dir, name, geometry, part, recorder)
                        entries.extend(products)
                        rows.extend(placed)
                        start = end
                    return entries, rows
            entries.extend(shape_products(job, shape, mesh_id, built))
        fars = []
        for level in chain:
            far = mesh_id + mesh_bundle.far_suffix(level.kind)
            built = far_mesh(job, geometry, level, reflect, recorder)
            entries.extend(shape_products(job, level.shape, far, built))
            fars.append(dict(mesh=far, kind=level.kind, error=level.error, views=level.views,
                             symmetric=int(level.symmetric)))
        for index, (instance, _) in enumerate(copies):
            row = dict(name=mesh_bundle.copy_name(job.object.name if job.object else name, mesh_id, index),
                       mesh=fars[0]['mesh'] if cards_only else mesh_id,
                       matrix=(instance.linear @ reflect).tolist(), position=instance.position.tolist(),
                       colour_set=0 if cards_only else index, owner=job.object.name if job.object else name,
                       match=shape["rule"]["match"], first=first_name,
                       source=geometry.src.object_names[int(instance.object_name)], fars=fars)
            row.update({key: shape[key] for key in mesh_bundle.EXTENDED_FIELDS if key in shape})
            rows.append(row)
    return entries, rows


def far_mesh(job, geometry, level, reflect, recorder):
    shape = level.shape
    mirrored = reflect[0, 0] < 0
    positions = shape['positions'] * np.diag(reflect)
    quads = np.arange(len(shape['page_of_card']))
    if mirrored and level.kind == FAR_VIEWS and not level.symmetric:
        quads = quads.reshape(level.views, level.views)[::-1, ::-1].T.ravel()
    tris = shape['tris'].reshape(-1, *QUAD_TRIANGLES.shape)[quads].reshape(-1, QUAD_TRIANGLES.shape[1])
    if mirrored:
        tris = tris[:, ::-1]
    white = np.full((len(positions), RGB_CHANNELS), lcol_asset.STORED_CHANNEL_MAX)
    mesh = build_lit_mesh(positions, white, tris, np.ones(len(tris), dtype=int),
                          colourless=True, recorder=recorder, mesh_builder=bake_lit_mesh,
                          meshlet_triangles=job.settings.meshlet_triangles, lod=False,
                          vertex_uvs=shape['vertex_uvs'],
                          vertex_pages=np.repeat(shape['page_of_card'], len(QUAD_CORNERS)),
                          triangles_per_cluster=len(QUAD_TRIANGLES) if level.kind == FAR_VIEWS else None,
                          **geometry.scale)
    return mesh, RGB_CHANNELS


def shape_mesh(job, scene, geometry, shape, copies, reflect, double_sided, recorder):
    """Build the stored prototype and its levels with colour sets in copy row order."""
    masked = "vertex_uvs" in shape
    flat = job.renderer.face_samples and not masked
    first, lit = copies[0]
    p, _, t, labels = lit
    local = place(p[t].reshape(-1, 3) - first.position, first.linear.T, 0.0) * np.diag(reflect)
    tris = np.arange(len(local)).reshape(-1, 3)
    double = np.isin(labels, double_sided).astype(int)
    options = {}
    if masked:
        double[:] = 1
        if 'vertex_pages' in shape:
            pages = shape['vertex_pages'][t]
        else:
            pages = np.asarray(shape['page_of_card'])[t // len(QUAD_CORNERS)]
        options = dict(vertex_uvs=shape['vertex_uvs'][t].reshape(-1, 2), vertex_pages=pages.ravel())
    colours = []
    for instance, (p, rgb, t, labels) in copies:
        if flat:
            placed = SimpleNamespace(**vars(geometry))
            placed.positions, placed.tris, placed.tri_mat = p, t, labels
            colours.append(flat_colours(job, scene, placed, job.renderer.face_samples))
        else:
            colours.append(rgb[t].reshape(-1, rgb.shape[1]))
    width = colours[0].shape[1]
    keys = np.concatenate(colours, axis=1)
    mesh = build_lit_mesh(local, None if flat else keys,
                          tris, double, face_rgb=keys if flat else None,
                          colourless=True, recorder=recorder, mesh_builder=bake_lit_mesh,
                          meshlet_triangles=job.settings.meshlet_triangles, lod=job.settings.lod and not masked,
                          **geometry.scale, **options)
    return mesh, width


def shape_products(job, shape, mesh_id, built):
    """Emit one stored prototype with colour sets in copy row order."""
    mesh, width = built
    masked = "vertex_uvs" in shape
    flat = job.renderer.face_samples and not masked
    entries = []
    if masked:
        luvs = uv_transfer.card_luvs(mesh, mesh.vertex_uvs, mesh.page_of_cluster)
        entries.append((uv_transfer.name_for_mesh(mesh_id), uv_transfer.TYPE, uv_transfer.pack_luvs(luvs)))
        coloured = SimpleNamespace(**vars(mesh))
        coloured.rgb = mesh.colour_keys[:, :lcol_asset.STRIDES[lcol_asset.RGB888]]
        for page, texture in enumerate(shape['pages']):
            if texture.format == texture_asset.MASK1:
                tint = uv_transfer.drawn_tint(coloured, luvs, page)
                texture = replace(texture, tint=tuple(int(round(c)) for c in tint))
            entries.append((uv_transfer.texture_name(mesh_id, page), texture_asset.TYPE,
                            texture_asset.pack_ltex(texture)))
    encoding = lcol_asset.RGB565 if flat else lcol_asset.RGB888
    keys = mesh.face_keys if flat else mesh.colour_keys
    channels = lcol_asset.STRIDES[lcol_asset.RGB888]
    # A set is a copy's front colours, then its back colours on the double-sided clusters (LCOL v2).
    sided = width > channels and any(cluster[-1] for cluster in mesh.clusters)

    sets, back_count = [], 0
    for k in range(0, keys.shape[1], width):
        back = back_rows(mesh.clusters, keys[:, k + channels:k + width], not flat) if sided else keys[:0, :channels]
        back_count = len(back)
        sets.append(lcol_asset.pack_rows(encoding, keys[:, k:k + channels]) + lcol_asset.pack_rows(encoding, back))
    entries.extend(bundle_entries(mesh_id, mesh, morph_blob if job.settings.morph else None))
    entries.append((lcol_asset.name_for_mesh(mesh_id), lcol_asset.TYPE,
                    lcol_asset.encode(encoding, len(keys), back_count, sets)))
    return entries


def cpu_finish(job, scene, data):
    """The CPU bundle of a start's bytes `data`: with levels for a fitted renderer, else `data`."""
    if not job.renderer.fit:
        return data
    from r3d.lod.levels_stage import levels

    return levels(data, job.asset_name, job.settings.lod, job.settings.meshlet_triangles, camera=seal_camera(scene))


def bake(job, scene, out_dir):
    """Bakes one mesh into `out_dir`. `scene` is None for a bare import. A fitted renderer's fit needs a CUDA
    GPU (bake/bake.py bake --kind fit runs fitted_variant.py), so here it gets the CPU method: its start, the
    import simplified to its variant limits, with levels."""
    mesh = write_baked(job, scene, out_dir, job.asset_name)
    if job.renderer.fit:
        path = pathlib.Path(out_dir) / f"{job.asset_name}{mesh_bundle.SUFFIX}"
        path.write_bytes(cpu_finish(job, scene, path.read_bytes()))
        log(f"{job.asset_name}: its CPU start with levels; the fit needs a CUDA GPU (bake/bake.py bake --kind fit)")
    log(f"emitted {len(mesh.pos)} vertices, {len(mesh.tris)} triangles, {len(mesh.clusters)} clusters, {len(mesh.nodes)} nodes")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", help="an .import.toml or a .scene.toml file")
    parser.add_argument("--mesh", help="bake only the mesh with this name")
    parser.add_argument("--out", help="the folder to write into; beside PATH when it is outside the repository")
    args = parser.parse_args(argv)
    path = pathlib.Path(args.path).resolve()
    if args.out is None and path.is_relative_to(REPO):
        parser.error(f"{path.name} is in the repository, where a mesh is a bake product: bake it with "
                     "launcher/tools/bake/bake.py bake, or pass --out DIR for a scratch bake")
    out_dir = pathlib.Path(args.out) if args.out else path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    scene = None
    try:
        if path.name.endswith(SUFFIX):
            scene = load_scene(path)
            jobs = scene.renderers
        elif path.name.endswith(".import.toml"):
            jobs = albedo_jobs(load_import_settings(path))
        else:
            raise SettingsError(f"PATH must end in .import.toml or {SUFFIX}")
        jobs = [job for job in jobs if args.mesh in (None, job.renderer.variant.name, job.asset_name)]
        if not jobs:
            raise SettingsError(f"no mesh named {args.mesh!r}")
    except SettingsError as error:
        parser.error(str(error))
    for job in jobs:
        log(f"mesh {job.asset_name}")
        bake(job, scene, out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
