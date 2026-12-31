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
installing tools/r3d/requirements.txt and initializing
third_party/upstream/meshoptimizer. Every mesh is written unless one is named.
"""

import argparse
from dataclasses import asdict, replace
from functools import partial
import pathlib
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import face_fit, lcol_asset, mesh_bundle, mesh_asset, log, shade  # noqa: E402
from r3d.geometry import (  # noqa: E402
    bounds_diagonal, compact, grouped_indices, largest_piece, object_groups, owner_diagonals, vertex_normals,
    weld_keeping,
)
from r3d.import_settings import (  # noqa: E402
    IMPOSTOR_ALWAYS, IMPOSTOR_AUTO, IMPOSTOR_NEVER, SettingsError, albedo_jobs, load_import_settings,
    load_scene, seal_camera, world_placement,
)
from r3d.fit import held_parts
from r3d.fit.held_parts import EXACT, FREE, PINNED
from r3d.leaks import FrontFaces
from r3d.light import (  # noqa: E402
    AlphaTest,
    encode_srgb8,
    face_colours,
)
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.lod.morph import morph_blob
from r3d.lit_mesh import (  # noqa: E402
    POSITION_SCALE, RGB_CHANNELS, back_rows, bundle_entries, build_lit_mesh, rest_bundle_entries,
)
from r3d.mesh_source import load_source, load_glb_source, path_light_for, with_triangles
from r3d.meshopt import PERMISSIVE
from r3d.obj import alpha_tested
from r3d.objects.budget import prototype_groups
from r3d.objects.instances import place
from r3d.objects import allocate, skirts
from r3d.objects.stand_ins import BOX_TRIANGLES, box_stand_in, shape_at_floor
from r3d.cards import decide as card_decide, emit as card_emit
from r3d.cards.emit import QUAD_CORNERS
from r3d.cards.pages import PAIR_MASK_SIDES
from r3d.cards.impostor import (SwitchView, always_card, coarsest_triangles, drawn_levels, make_impostor,
                                measured_switch, replaced_level, single_card, stored_texels, with_switch_error)
from r3d.texture import held_pages, picture_pages, scaled_texture, texture_asset, uv_transfer
from r3d.worker_pool import NULL_RECORDER
from r3d.bake_stages import NO_STAGES
from r3d.ray_query import RayQuery  # noqa: E402
from r3d.scene_name import SUFFIX  # noqa: E402
from r3d.source import plates, selection  # noqa: E402
from r3d.source.bodies import shade_bodies  # noqa: E402
from r3d.source.walls import wall_pictures  # noqa: E402
from r3d.source.selection import far_skins as far_skins
from r3d.curves.curve_fit import fit_curve
from r3d.curves import curve_asset, curve_format
from r3d.shade import (  # noqa: E402
    albedo_at, back_albedo_at, shade_cards, shade_curve, shade_placed, sided_light, solid_light, source_light,
)
from r3d.simplify import Allocation, join_passes, densify, simplify  # noqa: E402
from r3d.cards.switch_inputs import bake_inputs as switch_inputs

REPO = pathlib.Path(__file__).resolve().parents[3]
# A turned box is at most the square root of three times as far across as the piece inside it.
STAND_IN_REACH = 2.0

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


def part_rows(owners, materials):
    """Triangle rows by (source object, material) in source order."""
    parts, codes = np.unique(np.column_stack([owners, materials]), axis=0, return_inverse=True)
    return {tuple(parts[i]): rows for i, rows in grouped_indices(codes.ravel()).items()}


def _unseen_stand_in(points, rgb, faces, materials, name):
    """An unseen object as the box around its largest piece, or as it is when it has no more faces than a box. A box
    around several pieces is a sheet across the gaps between them, and shows wherever those are open."""
    if len(faces) < BOX_TRIANGLES:
        return box_stand_in(points, rgb, faces, materials)
    rows = largest_piece(points, faces)
    piece_points, piece_faces = compact(points, faces[rows])
    stand = box_stand_in(piece_points, rgb[np.unique(faces[rows])], piece_faces, materials[rows])
    pieces = object_groups(points, faces, np.arange(len(faces)))
    reach = max(bounds_diagonal(points[faces[pieces == piece]].reshape(-1, 3)) for piece in np.unique(pieces))
    if stand.kind == 'box' and bounds_diagonal(stand.positions) > STAND_IN_REACH * reach:
        raise SettingsError(f"the stand-in of the unseen {name} is {bounds_diagonal(stand.positions):.0f} source units "
                            f"across, and its longest piece {reach:.0f}")
    return stand

def _missing_stand_ins(source, missing, unseen, boxes, job, scene, occluder, bounce):
    if not len(missing):
        return {}
    rows_by_part = part_rows(source.tri_o, source.tri_m)
    channels = (2 if source.two_sided else 1) * RGB_CHANNELS
    stand_ins = {}
    for obj, material in sorted(missing):
        rows = rows_by_part[obj, material]
        points, faces = compact(source.p, source.tri_v[rows])
        mesh = points, np.zeros((len(points), channels)), faces, source.tri_m[rows]
        if obj in unseen:
            stand = _unseen_stand_in(*mesh, source.object_names[obj])
            if stand.kind == 'box' and source.object_names[obj] not in boxes:
                boxes.append(source.object_names[obj])
        else:
            stand = shape_at_floor(*mesh, PERMISSIVE)
        shaded, _ = shade_placed(source, job, scene, stand.positions, stand.rgb, stand.tris, stand.materials,
                                 occluder, bounce, preserve_corners=True, lit=job.bake is not None)
        stand_ins.setdefault(obj, []).append(shaded)
    return {obj: join_passes(meshes) for obj, meshes in stand_ins.items()}


def simplified_source(job, scene, carve, recorder):
    """The source with its replacements selected and the rest simplified: what the far levels and the file are made
    from."""
    settings = job.settings
    with recorder.step("source load", 0) as step:
        src = load_source(settings)
        step["triangles_out"] = len(src.tri_v)
    cut = alpha_tested(src.textures) if settings.simplify else None
    copy_names = set()
    plan = selection.select_source(job, scene, src, cut, carve=carve, recorder=recorder, copy_names=copy_names)
    geometry = allocated_geometry(job, scene, plan.source, plan, carve, recorder)
    return SimpleNamespace(source=plan.source, geometry=geometry, accepted=plan.accepted, ownership=plan.ownership,
                           copy_names=copy_names)


def bake_geometry(job, scene, recorder=None, *, carve=False, sweep_details=None, stages=NO_STAGES):
    """Everything a mesh needs before its colours are final: the source, its
    ray intersector and the simplified geometry with the colours a smooth bake
    keeps. `scene` is None for a bare import."""
    settings = job.settings
    recorder = NULL_RECORDER if recorder is None else recorder
    made = stages.kept("simplified", lambda: simplified_source(job, scene, carve, recorder))
    original_src, geometry, accepted_cards, copy_names = made.source, made.geometry, made.accepted, made.copy_names
    src = geometry.src
    mesh_report, shapes = geometry.mesh_report, geometry.shapes
    renderer = job.renderer
    double_sided = tuple(i for i, name in enumerate(src.names) if name in src.double_sided)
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
        for index, shape in enumerate(shapes):
            # The level writes into its shape, so a kept one brings the shape with it.
            shape, (row, stored, drawn) = stages.kept("far_level", lambda shape=shape: (
                shape, bake_far_level(original_src, job, scene, geometry, shape, view, sweep_details, recorder,
                                      apart=made.ownership.claimed)), index)
            shapes[index] = shape
            for copies in prototype_groups(shape, double_sided).values():
                mesh_bundle.prototype_rows(job, src, shape, copies, copy_names=copy_names)
            rows.append(row)
            far_stored += stored
            far_drawn += drawn
    for group, card_shape, _ in accepted_cards:
        if 'copies' not in card_shape:
            shade_cards(src, job, scene, group.placed(), card_shape, geometry.intersector, geometry.bounce)
        shapes = [] if shapes is None else shapes
        shapes.append(card_shape)
        if 'plane' in card_shape:
            shapes.append(card_shape['plane'])
    drawn = mesh_report['scene_total'] + far_drawn
    stored = mesh_report['stored_total'] + far_stored
    mesh_report.update(scene_total=drawn, output_triangles=drawn, stored_total=stored)
    allocate.check(drawn, stored, renderer.variant.triangles, getattr(renderer.variant, "ceiling", None))
    geometry.shapes = shapes
    geometry.ownership = made.ownership
    if geometry.curves:
        scale = geometry.scale.get('position_scale', POSITION_SCALE)
        white = scene.tonemap_white if job.bake else 0.
        made.ownership.curve_assets.append(curve_asset.write_curves(geometry.curves, scale, white))
    geometry.card_matches = tuple(shape['rule']['match'] for _, shape, _ in accepted_cards if 'plane' not in shape['rule'])
    return geometry


def shade_bars(src, bars, job, scene, occluder, bounce):
    """Fit the two sides of each rectangle to its own member's albedo under the full scene's light."""
    p = np.concatenate([corners for corners, _, _ in bars])
    faces = np.concatenate([t + i * len(corners) for i, (corners, t, _) in enumerate(bars)])
    rows = np.concatenate([member[:len(t)] for _, t, member in bars])
    normals = vertex_normals(p, faces)
    face, weights, area, points, turned, spacing = face_fit.face_points(p, normals, faces)
    samples = np.empty_like(points)
    for index, (_, _, member) in enumerate(bars):
        uv = None if src.tri_t is None else src.tri_t[member]
        own = with_triangles(src, src.tri_v[member], uv, src.tri_m[member])
        selected = face // len(card_emit.QUAD_TRIANGLES) == index
        samples[selected] = albedo_at(own, points[selected], spacing[selected], own.tri_m[0])
    if job.bake:
        lit = solid_light(points, turned, samples, occluder, scene, job, bounce=bounce)
    else:
        lit = np.tile(encode_srgb8(samples), 2)
    colours = face_fit.vertex_colours(len(p), faces, face, weights, area, lit)
    return (p, colours, faces, src.tri_m[rows]), src.tri_o[rows]


def shade_pictures(found, job, scene, occluder, bounce, *, lit=False):
    """((points, colours, triangles, materials), owners, corner texels, page per triangle, LTEX entries) of the
    outlines of the Pictures `found`. A vertex holds its picture's mean colour under the scene's light; the page's
    pattern, over that mean, turns it back into the picture. A plain one draws no page. `lit` tiles already hold that
    light."""
    packed = picture_pages.picture_pages([picture.tile for picture in found if picture.printed], lit=lit)
    placed = iter(zip(packed.places, packed.means, strict=True))
    outlines, owners, texels, pages = [], [], [], []
    for picture in found:
        place, mean = next(placed) if picture.printed else (
            None, texture_asset.BYTE_MAX * picture.tile[0, 0] ** (1 / texture_asset.GAMMA))
        points, faces = picture.points, picture.faces
        colours = np.tile(np.rint(mean), (len(points), 1))
        if not lit:
            normals = np.broadcast_to(picture.axes[2], points.shape)
            front = points + picture.lift * picture.axes[2]
            face, weights, area, samples, turned, _ = face_fit.face_points(front, normals, faces)
            albedo = np.broadcast_to((mean / texture_asset.BYTE_MAX) ** texture_asset.GAMMA, samples.shape)
            shades = (sided_light(samples, turned, np.zeros(len(samples), bool), albedo, albedo, occluder, scene, job,
                                  bounce=bounce)[:, :RGB_CHANNELS] if job.bake else encode_srgb8(albedo))
            colours = face_fit.vertex_colours(len(points), faces, face, weights, area, shades)
        outlines.append((points, colours, faces, np.full(len(faces), picture.material)))
        owners.append(np.full(len(faces), picture.owner))
        texels.append(picture_pages.place_texels(place, picture.across())[faces] if place
                      else np.zeros((*faces.shape, 2)))
        pages.append(np.full(len(faces), place.page if place else held_pages.NONE))
    return (join_passes(outlines), *map(np.concatenate, (owners, texels, pages)),
            [scaled_texture.pack(page) for page in packed.pages])


def textured_count(job, scene, src):
    """How many materials of `src` the renderer's textures (texture_settings) draw textured."""
    from r3d.texture.source_charts import textured_materials
    from r3d.texture.texture_settings import renderer_textures

    if scene is None or getattr(job, "object", None) is None:
        return 0
    textures = renderer_textures(scene.path, job.object.name)
    return 0 if textures is None else len(textured_materials(src, textures.materials))


def shade_flat(rest, job, scene, src, occluder, bounce, others=None):
    """shade_pictures() of the signs and of the walls in `rest`, and shade_bodies() of its plants, joined. Walls of one
    main material share pages: a mesh draws no more than MATERIALS_MAX with its textured materials. `others` masks the triangles that neither a wall
    nor the mesh draws. None where nothing shows."""
    held = np.isin(np.arange(len(src.tri_v)), [row for picture in rest.pictures for row in picture.rows])
    signs = [part for picture in rest.pictures for part in picture.parts()]
    made = [shade_pictures(signs, job, scene, occluder, bounce)] if signs else []
    alike = {}
    for wall in rest.walls:
        for picture in wall_pictures(wall, job.settings.walls.texel, src, job, scene, occluder, bounce, held, others):
            alike.setdefault(picture.material, []).append(picture)
    made += [shade_pictures(found, job, scene, occluder, bounce, lit=True) for found in alike.values()]
    plants = {}
    for body in rest.bodies:
        if len(body.faces):
            plants.setdefault(body.material, []).append(body)
    made += [shade_bodies(own, src, job, scene, occluder, bounce) for own in plants.values()]
    first = np.cumsum([0, *(len(entries) for *_, entries in made)])
    uv_transfer.check_count(first[-1], textured_count(job, scene, src))
    if not made:
        return None
    outlines, owners, texels, pages, entries = zip(*made)
    return (join_passes(outlines), np.concatenate(owners), np.concatenate(texels),
            np.concatenate([np.where(page == held_pages.NONE, page, page + base) for page, base in zip(pages, first)]),
            [e for own in entries for e in own])


def whole_diagonals(source, visible_rows, pictures):
    """For each object that gave faces to `pictures`, the diagonal of those with what is left; 0 for the others."""
    rows = np.concatenate([visible_rows, *(picture.rows for picture in pictures)]).astype(int)
    rows = rows[np.isin(source.tri_o[rows], [picture.owner for picture in pictures])]
    return owner_diagonals(source.p, source.tri_v[rows], source.tri_o[rows], len(source.object_names))


def allocated_geometry(job, scene, src, plan, carve, recorder=NULL_RECORDER):
    """Allocate a fixed source selection, stopping before far levels."""
    settings, renderer = job.settings, job.renderer
    scale = {} if settings.position_scale is None else {"position_scale": settings.position_scale}
    source, source_rows, ownership = src, plan.rows, plan.ownership
    source_owners = np.unique(src.tri_o) if settings.simplify else ()
    masked_objects = plan.masked_objects
    accepted_cards, card_report = plan.accepted, plan.reports
    if card_report is not None:
        for name, report in card_report.items():
            see_through = report['see_through']
            share = "always" if report['forced'] else "unit" if see_through is None else f"{see_through:.3f}"
            log(f"cards: {name}: see-through={share}, covered={report['covered']:.3f} "
                f"(all area {report['covered_area']:.3f}), spill={report['spill']:.3f}, "
                f"objects kept={len(report['objects_kept'])}, accepted={report['accepted']}")
            for row in report.get('groups', [report]):
                if row.get('rejection'):
                    log(f"cards: {row['group']}: rejected by {row['rejection']} "
                        f"({row['candidate_triangles']} triangles, cap {row['triangle_cap']})")
    picture_report, body_report = plan.picture_report, plan.body_report
    masked_rows = card_decide.check_masked_parts(src, settings, scene, plan.units, masked_objects,
                                                  ownership.claimed, dropped=plan.dropped)
    rest = plan.rest or selection.rest_geometry(job, scene, src, plan, carve=carve, recorder=recorder)
    visible = rest.visible_rows
    required_parts = set(part_rows(src.tri_o[visible], src.tri_m[visible])) if settings.simplify else set()
    if settings.simplify and masked_rows is not None:
        claimed = ownership.claimed
        uncovered = set(part_rows(src.tri_o[masked_rows], src.tri_m[masked_rows]))
        uncovered.difference_update(part_rows(src.tri_o[claimed], src.tri_m[claimed]))
        required_parts.update(key for key in uncovered if key[0] not in rest.copy_objects)
    src, occluder = rest.src, rest.occluder
    selected, curve_parts, points = rest.selected, rest.curve_parts, rest.points
    drawn_elsewhere, copy_objects = rest.drawn_elsewhere, rest.copy_objects
    visibility_culled = rest.visibility_culled
    double_names = src.double_sided
    double_sided = tuple(i for i, name in enumerate(src.names) if name in double_names)
    shown_v, shown_m, shown_o, shown_h = rest.shown
    boxes = []
    mesh_report = dict(masked_objects=[src.object_names[obj] for obj in masked_objects], box_objects=boxes,
                       copy_objects=[src.object_names[obj] for obj in copy_objects])
    if picture_report is not None:
        mesh_report['pictures'] = picture_report
    if body_report is not None:
        mesh_report['bodies'] = body_report
    drawn_or_empty = np.union1d(drawn_elsewhere, masked_objects)
    required_owners = np.setdiff1d(source_owners, np.union1d(drawn_or_empty, copy_objects),
                                   assume_unique=True).astype(int)
    shapes = [] if carve else None
    with recorder.step("light", len(shown_v)) as step:
        # The tracer is kept for the whole run, so it takes every source face rather than the rest.
        bounce = path_light_for(source, job, scene)
        curves = [shade_curve(fit_curve(src.p, src.tri_v, part), src, part, job, scene, occluder, bounce)
                  for part in curve_parts]
        if settings.simplify:
            log("splitting evenly")
            wp, wt = weld_keeping(points, shown_v)
            dp, dt, attributes = densify(wp, wt, np.column_stack([shown_m, shown_o, shown_h]),
                                        settings.simplify.dense_edge)
            dm, do, dh = attributes.T
        else:
            dp, dt, dm, do, dh = points, shown_v, shown_m, shown_o, shown_h
        carved = np.isin(do, list(selected))
        parts = [(material, do[mask], hold, *compact(dp, dt[mask]))
                 for material in range(len(src.names)) for split in (carved, ~carved) for hold in (FREE, EXACT, PINNED)
                 for mask in [(dm == material) & split & (dh == hold)] if np.any(mask)]
        all_pos, all_rgb, all_tris, all_double, all_mat, all_obj, all_held = [], [], [], [], [], [], []
        base = 0
        for material, owners, hold, mp, mt in parts:
            double = src.names[material] in double_names
            if job.bake and not np.all(np.isin(owners, list(selected))):
                vpos, vrgb, vtris, owners = shade.shade_lit(src, job, scene, material, mp, mt, double, occluder, bounce,
                                                               labels=owners)
            else:
                vpos, vrgb, vtris = shade.shade_unlit(src, material, mp, mt, double)
            all_pos.append(vpos)
            all_rgb.append(vrgb)
            all_tris.append(vtris + base)
            all_double.append(np.full(len(vtris), int(double)))
            all_mat.append(np.full(len(vtris), material))
            all_obj.append(owners)
            all_held.append(np.full(len(vtris), hold))
            base += len(vpos)
            log(f"  {src.names[material]}: {len(vpos)} vertices")
        positions = np.concatenate(all_pos) if all_pos else np.empty((0, 3))
        rgb = np.concatenate(all_rgb) if all_rgb else np.empty((0, (2 if src.two_sided else 1) * RGB_CHANNELS), dtype=int)
        tris = np.concatenate(all_tris) if all_tris else np.empty((0, 3), dtype=int)
        tri_double = np.concatenate(all_double) if all_double else np.empty(0, dtype=int)
        tri_mat = np.concatenate(all_mat) if all_mat else np.empty(0, dtype=int)
        owners = np.concatenate(all_obj) if all_obj else np.empty(0, dtype=int)
        holds = np.concatenate(all_held) if all_held else np.empty(0, dtype=int)
        represented = set(part_rows(owners, tri_mat))
        bar_count = 0
        if rest.bars:
            bars, bar_owners = shade_bars(src, rest.bars, job, scene, occluder, bounce)
            bar_count = len(bar_owners)
            represented.update(part_rows(bar_owners, bars[3]))
            mesh_report['bar_triangles'] = bar_count
            log(f"held bars: {len(rest.bars)} rectangles, {bar_count} triangles")
        picture_count = 0
        if rest.pictures or rest.walls or any(len(body.faces) for body in rest.bodies):
            others = ownership.claimed
            for wall in rest.walls:
                others[wall.rows] = False
            flat = shade_flat(rest, job, scene, source, occluder, bounce, others)
            if flat is not None:
                outlines, picture_owners, texels, page, entries = flat
                picture_count = len(picture_owners)
                represented.update(part_rows(picture_owners, outlines[3]))
                mesh_report['picture_triangles'] = picture_count
        fixed = [(outlines, picture_owners, False)] if picture_count else []
        fixed += [(bars, bar_owners, True)] if bar_count else []
        missing = required_parts - represented
        missing_objects = np.setdiff1d(required_owners, [obj for obj, _ in represented])
        stand_ins = {}
        if missing or len(missing_objects):
            available = np.zeros(len(source.tri_v), bool)
            available[source_rows] = True
            if masked_rows is not None:
                available[masked_rows] = True
            available &= ~ownership.claimed
            candidates = part_rows(source.tri_o, source.tri_m)
            missing.update(key for key in candidates if key[0] in missing_objects and available[candidates[key]].any())
            for key in missing:
                rows = candidates[key]
                ownership.claim(rows[available[rows]], f"part floor {source.object_names[key[0]]}")
            texcoords = None if source.tri_t is None else source.tri_t[available]
            floor_source = with_triangles(source, source.tri_v[available], texcoords, source.tri_m[available],
                                          tri_o=source.tri_o[available])
            stand_ins = _missing_stand_ins(floor_source, missing, visibility_culled, boxes, job, scene, occluder, bounce)
        step["triangles_out"] = len(tris)
    ceiling = getattr(renderer.variant, "ceiling", None)
    # Cards are paid first: each copy draws its card and each prototype stores it.
    card_triangles = (sum(report['drawn'] for _, _, report in accepted_cards),
                      sum(report['triangles'] for _, _, report in accepted_cards))
    fixed_count = sum(len(owners) for _, owners, _ in fixed)
    held = pages = locked = None
    output_owners = owners
    deferred_skirts: skirts.SkirtEdges | None = None
    track = getattr(renderer, "fit", None) is not None
    split_rate = allocate.SPLIT_RATE if track else 0.0
    with recorder.step("simplify", len(tris)) as step:
        if (len(required_owners) or required_parts) and (len(tris) or stand_ins):
            steps = settings.simplify
            openings, camera = None, seal_camera(scene) if len(tris) else None
            if camera is not None:
                cover = [p[t] for (p, _, t, _), _, _ in fixed]
                both = [np.full(len(o), double) for _, o, double in fixed]
                openings = FrontFaces(double_sided, np.concatenate(cover) if cover else None,
                                      np.concatenate(both) if both else False)
            allocation = Allocation(
                tri_o=owners, object_names=src.object_names, material_names=src.names, selection=selected,
                double_sided=double_sided,
                ceiling=ceiling, fixed=card_triangles,
                split_rate=split_rate,
                shade=(lambda p, c, t, m, **kw: shade_placed(src, job, scene, p, c, t, m, occluder, bounce, **kw))
                      if job.bake else None,
                shade_shared=(lambda p, c, t, m, **kw: shade_placed(src, job, scene, p, c, t, m, occluder, bounce,
                                                                   preserve_corners=True, **kw))
                             if job.bake and carve else None,
                report=mesh_report, shapes=shapes, held=holds != FREE,
                bar_count=fixed_count, stand_ins=stand_ins, defer_skirts=bool(getattr(renderer, "face_samples", None)),
                camera=camera, openings=openings,
                whole_diagonals=whole_diagonals(source, rest.visible_rows, rest.pictures))
            pinned = holds == PINNED
            if track and pinned.any():
                locked = held_parts.records(positions, tris, owners, tri_mat, pinned,
                                            scale.get("position_scale", POSITION_SCALE))
            positions, rgb, tris, tri_mat = simplify(
                positions, rgb.astype(np.float64), tris, tri_mat, renderer.variant.triangles,
                allocation=allocation, colour_deviation=steps.colour_deviation, seal_seams=steps.seal_seams, **scale)
            deferred_skirts = allocation.skirts
            rgb = np.clip(np.round(rgb), 0, 255).astype(np.int64)
            tri_double = np.isin(tri_mat, double_sided).astype(np.int64)
            if allocation.output_owners is not None:
                output_owners = allocation.output_owners
            if selection.score_plates(job, scene) and len(rest.free_rows):
                free = np.zeros(len(source.tri_v), bool)
                free[rest.free_rows] = True
                free &= ~ownership.claimed
                protected = np.zeros(len(tris), bool)
                if locked is not None:
                    protected = held_parts.match(positions, tris, scale.get("position_scale", POSITION_SCALE),
                                                 locked, output_owners, tri_mat)
                mesh = positions, rgb, tris, tri_mat
                chosen = plates.select(source, free, plan.bar_views()[0], plan.query(),
                                       selection.drawn_focal(job, scene, panel=True), mesh, output_owners, allocation,
                                       renderer.variant.triangles, source_light(job, scene, occluder, bounce),
                                       protected)
                if chosen:
                    keep = np.ones(len(tris), bool)
                    for offer in chosen:
                        keep[offer.remove] = False
                        ownership.claim(offer.plate.rows, 'plate')
                    for double in (False, True):
                        batch = [o.plate for o in chosen if o.plate.double == double]
                        if batch:
                            rows = np.concatenate([p.rows[:len(p.faces)] for p in batch])
                            mesh = join_passes([(p.points, p.colours, p.faces, source.tri_m[p.rows[:len(p.faces)]])
                                                for p in batch])
                            fixed.append((mesh, source.tri_o[rows], double))
                    fixed_count += mesh_report['plate_triangles']
                    used, indices = np.unique(tris[keep], return_inverse=True)
                    positions, rgb, tris = positions[used], rgb[used], indices.reshape(-1, 3)
                    tri_mat, tri_double, output_owners = tri_mat[keep], tri_double[keep], output_owners[keep]
                    log(f"held plates: {len(chosen)} outlines, {(~keep).sum()} -> {mesh_report['plate_triangles']} "
                        f"triangles, last repair {mesh_report['plate_price']:.3g} weighted loss per triangle")
        elif settings.simplify and fixed_count:
            drawn, stored = (count + fixed_count for count in card_triangles)
            reserve = allocate.split_reserve(fixed_count, split_rate)
            allocate.check(drawn + reserve, stored + reserve, renderer.variant.triangles, ceiling)
        # What is held is drawn whether or not anything was left to simplify.
        for (p, colours, t, m), fixed_owners, double in fixed:
            width = max(rgb.shape[1], colours.shape[1])
            positions, rgb, tris, tri_mat = join_passes([
                (positions, np.tile(rgb, width // rgb.shape[1]), tris, tri_mat),
                (p, np.tile(colours, width // colours.shape[1]), t, m)])
            tri_double = np.r_[tri_double, np.full(len(t), int(double))]
            output_owners = np.r_[output_owners, fixed_owners]
            if settings.simplify:
                counts = mesh_report.setdefault('object_triangles', {})
                for obj, rows in grouped_indices(fixed_owners).items():
                    counts[obj] = counts.get(obj, 0) + len(rows)
        if picture_count:
            pages = held_pages.hold(outlines[0], outlines[2], texels, page, entries,
                                    scale.get("position_scale", POSITION_SCALE))
        if track and (locked is not None or missing or fixed_count):
            held = np.zeros(len(tris), bool)
            if locked is not None:
                held = held_parts.match(positions, tris, scale.get("position_scale", POSITION_SCALE),
                                        locked, output_owners, tri_mat)
            for key, rows in part_rows(output_owners, tri_mat).items():
                if key in missing:
                    held[rows] = True
            if fixed_count:
                held[-fixed_count:] = True
            held = held_parts.records(positions, tris, output_owners, tri_mat, held,
                                      scale.get("position_scale", POSITION_SCALE))
        step["triangles_out"] = len(tris)
    geometry = SimpleNamespace(src=src, intersector=occluder, positions=positions, rgb=rgb, tris=tris,
                               tri_double=tri_double, tri_mat=tri_mat, scale=scale, bounce=bounce,
                               mesh_report=mesh_report, curves=curves, held=held, skirts=deferred_skirts, pages=pages,
                               fixed_count=fixed_count)
    if card_report is not None:
        mesh_report['cards'] = card_report
    if len(source_owners):
        counts = mesh_report.get('object_triangles', {})
        missing_output = [source.object_names[obj] for obj in required_owners if not counts.get(obj)]
        if len(required_owners) or required_parts:
            drawn_parts = set(part_rows(output_owners, tri_mat))
            for shape in shapes or ():
                for instance, mesh in shape['copies']:
                    drawn_parts.update((int(instance.object_name), m) for m in np.unique(mesh[3]))
            missing_output.extend(f"{source.object_names[obj]} / {source.names[m]}"
                                  for obj, m in sorted(required_parts - drawn_parts))
        if missing_output:
            raise SettingsError(f"source parts emitted zero triangles: {', '.join(missing_output)}")
        for group, shape, _ in accepted_cards:
            count = len(shape['tris']) + (len(shape['plane']['tris']) if 'plane' in shape else 0)
            for copy in group.copies:
                owner = group.owner(copy)
                counts[owner] = counts.get(owner, 0) + count
        mesh_report['object_triangles'] = [dict(name=source.object_names[obj], triangles=counts.get(obj, 0))
                                           for obj in source_owners]
        mesh_report['visibility_floors'] = {source.object_names[obj]: len(stand_ins[obj][2])
                                          for obj in stand_ins if obj in visibility_culled}
    mesh_report.setdefault('scene_total', len(tris) + card_triangles[0])
    mesh_report.setdefault('stored_total', len(tris) + card_triangles[1])
    geometry.shapes = shapes
    return geometry


def bake_far_level(src, job, scene, geometry, shape, view, sweep_details, recorder, *, apart=None):
    """Attach the masked sibling if it saves triangles and matches the level it replaces; the triangles it adds to the
    stored and drawn totals, which fall when the sibling replaces the prototype's mesh levels at every height. The
    source rows in the mask `apart` have a stand-in of their own."""
    copies = shape['copies']
    finest = len(copies[0][1][2])
    name = src.object_names[int(copies[0][0].object_name)]
    policy = shape['rule'].get('impostor', IMPOSTOR_AUTO)
    authored = policy == IMPOSTOR_ALWAYS
    # The sweep needs the camera region's query; an authored impostor is made without it.
    cards = partial(make_impostor, src, shape, job.settings.alpha_keep, job.settings.seed, apart=apart)
    impostor = (cards()
                if (view.query is not None or authored) and policy != IMPOSTOR_NEVER else None)
    one_card = impostor is not None and single_card(impostor)
    if one_card and not authored:
        impostor = None
    if authored and impostor is None:
        raise SettingsError(f"{name}: impostor = \"{IMPOSTOR_ALWAYS}\", but its cards cover nothing")
    triangles = len(impostor.shape['tris']) if impostor is not None else 0
    candidate = 0 < triangles
    details = sweep_details(name) if impostor is not None and sweep_details is not None else None
    switch, sweep, coarsest = None, [], None
    if candidate or details is not None:
        double_sided = [i for i, material in enumerate(geometry.src.names) if material in geometry.src.double_sided]
        groups = prototype_groups(shape, double_sided)
        levels, meshes = {}, {}
        for (mirrored, _), group in groups.items():
            first, _ = group[0]
            reflect = np.diag([-1 if mirrored else 1, 1, 1])
            mesh, width = shape_mesh(job, scene, geometry, shape, group, reflect, double_sided, recorder)
            meshes[first.object_name] = mesh, width
            cuts = drawn_levels(mesh, reflect)
            levels.update((int(instance.object_name), cuts) for instance, _ in group)
        shape['level_meshes'] = meshes
        coarsest = min(coarsest_triangles(mesh) for mesh, _ in meshes.values())
        # Cards that draw no fewer triangles than the geometry's coarsest cut save nothing; switching to them only pops.
        # An authored impostor is the only level even where it stores more; it still measures its rows.
        candidate = candidate and (authored or triangles < coarsest)
        if candidate or details is not None:
            switch, sweep = measured_switch(src, shape, impostor, scene, levels, view, details=details, apart=apart)
            switch, replaced = replaced_level([mesh for mesh, _ in meshes.values()], shape, switch, sweep, view)
            texels = PAIR_MASK_SIDES[-1] if switch is None else stored_texels(switch * view.panel_scale)
            if texels < PAIR_MASK_SIDES[-1]:
                impostor = cards(texels=texels) or impostor
            impostor = with_switch_error(impostor, shape, switch, view.limit, replaced)
            if candidate and replaced is not None and not (authored or always_card(sweep)):
                # The level the impostor beats, and every coarser one, would only be drawn where the impostor is.
                for (mirrored, _), group in groups.items():
                    meshes[group[0][0].object_name] = shape_mesh(
                        job, scene, geometry, shape, group, np.diag([-1 if mirrored else 1, 1, 1]), double_sided,
                        recorder, levels_below=replaced)
    qualified = candidate and (authored or switch is not None)
    cards_only = qualified and (authored or always_card(sweep))
    stored = drawn = texture_bytes = level_bytes = level_triangles = 0
    if cards_only:
        # The impostor stands in at every height, so the prototype's mesh levels leave the bake.
        shape['cards_only'] = True
        level_triangles = sum(len(mesh.tris) for mesh, _ in meshes.values())
        for group in groups.values():
            first = geometry.src.object_names[int(group[0][0].object_name)]
            mesh_id = mesh_bundle.shape_id(shape.get('name', job.asset_name), shape['rule'], first,
                                           mirrored=group[0][0].mirrored, sibling=mesh_bundle.FAR_SUFFIX)
            level_bytes += sum(len(data) for _, _, data in shape_products(job, shape, mesh_id, meshes[group[0][0].object_name]))
        stored -= finest * len(groups)
        drawn = len(copies) * (triangles - finest)
    if qualified:
        material = int(impostor.shape['labels'][0])
        group = SimpleNamespace(material=material, copies=[instance for instance, _ in copies])
        shade_cards(src, job, scene, group, impostor.shape, geometry.intersector, geometry.bounce)
        shape['impostor'] = impostor
        stored += triangles * len(groups)
        texture_bytes = sum(len(texture_asset.pack_ltex(page)) for page in impostor.shape['pages']) * len(groups)
    row = dict(shape=name, impostor_policy=policy, copies=len(copies), finest_triangles=finest,
               coarsest_triangles=coarsest, single_card=one_card,
               impostor_triangles=triangles,
               silhouette=None if impostor is None else impostor.silhouette, depth=None if impostor is None else impostor.depth,
               openness=None if impostor is None else impostor.openness, error=None if impostor is None else impostor.error,
               deviation=None if impostor is None else impostor.deviation,
               qualified=qualified, texture_bytes=texture_bytes, switch_px=switch, cards_only=cards_only,
               dropped_triangles=level_triangles, dropped_bytes=level_bytes)
    log("impostor: " + ", ".join(f"{key}={value}" for key, value in row.items()))
    row['sweep'] = [asdict(step) for step in sweep]
    return row, stored, drawn


def flat_colours(job, scene, geometry, face_samples, **knobs):
    """One colour per triangle of `geometry` for a flat variant's
    (samples, min, max, area) options. `knobs` are face_colours' own: placement; `sky_rays` replaces every sky
    light's own ray count. In a scene with a double-sided material (shade_lit()) each colour has six channels:
    the front, then what the face shows from behind (back_albedo_at()), zero for a single-sided face; both sides of a
    double-sided face take the light of the brighter one."""
    src = geometry.src
    samples, sample_min, sample_max, sample_area = face_samples
    double_materials = {index for index, name in enumerate(src.names) if name in src.double_sided}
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
    fixed = getattr(geometry, 'fixed_count', 0)
    if not src.two_sided and not fixed:
        return coloured(geometry.tris, every, double_materials, front_albedo)
    # A point of a face has no normal here: its back reads the far skin's nearest point (back_albedo_at()).
    back_albedo = lambda centres, spacing, material: back_albedo_at(  # noqa: E731
        src, centres, None, front_albedo(centres, spacing, material), spacing)
    front = coloured(geometry.tris, every, double_materials, front_albedo)
    back = coloured(geometry.tris, sorted(double_materials), double_materials, back_albedo)
    colours = np.concatenate([front, back], axis=1)
    if fixed:
        own = np.rint(geometry.rgb[geometry.tris[-fixed:]].mean(axis=1))
        colours[-fixed:] = np.tile(own, colours.shape[1] // own.shape[1])
    return colours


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


def write_baked(job, scene, out_dir, name, geometry=None, recorder=None, stages=NO_STAGES):
    """Write a mesh bundle from prepared geometry or its source, returning the rest mesh.
    A fitted renderer's rest is its plain CPU start; the later CPU levels stage builds its hierarchy.
    Copy prototypes retain their levels and colour sets."""
    renderer = job.renderer
    out_dir = pathlib.Path(out_dir)
    recorder = NULL_RECORDER if recorder is None else recorder
    if geometry is None:
        geometry = stages.kept("geometry", lambda: bake_geometry(job, scene, recorder, carve=True, stages=stages))
    if getattr(renderer, "fit", None) and not len(geometry.tris):
        raise SettingsError(f"fitted variant {renderer.variant.name!r} has no rest mesh")
    face_rgb = None
    if renderer.face_samples and len(geometry.tris):
        with recorder.step("face colours", len(geometry.tris)):
            face_rgb = flat_colours(job, scene, geometry, renderer.face_samples)
    geometry, face_rgb = finish_skirts(geometry, face_rgb)
    entries = []
    mesh = SimpleNamespace(pos=geometry.positions, tris=geometry.tris, clusters=[], nodes=[],
                           position_scale=geometry.scale.get('position_scale', POSITION_SCALE))
    if len(geometry.tris):
        entries, mesh = rest_bundle_entries(
            name, geometry.positions, None if renderer.face_samples else geometry.rgb, geometry.tris,
            geometry.tri_double, face_rgb=face_rgb, recorder=recorder, mesh_builder=bake_lit_mesh,
            meshlet_triangles=job.settings.meshlet_triangles, morph=morph_blob if job.settings.morph else None,
            lod=job.settings.lod and getattr(renderer, "fit", None) is None, **geometry.scale)
    copies = []
    if getattr(geometry, "held", None) is not None:
        entries.append(held_parts.entry(name, geometry.held))
    if getattr(geometry, "pages", None) is not None:
        entries.append(held_pages.entry(name, geometry.pages))
    curves = getattr(geometry, "curves", None)
    if curves:
        entries.append((lcol_asset.sibling_name(name, curve_format.NAME_SUFFIX), curve_asset.TYPE,
                        curve_asset.write_curves(curves, mesh.position_scale,
                                                 scene.tonemap_white if job.bake else 0.0)))
    for shape in getattr(geometry, "shapes", None) or ():
        products, placed = write_shape(job, scene, out_dir, name, geometry, shape, recorder)
        entries.extend(products)
        copies.extend(placed)
    with recorder.step("write", len(mesh.tris)):
        data = mesh_bundle.encode(entries, copies)
        if getattr(geometry, "ownership", None) is not None:
            geometry.ownership.check_bundle(*mesh_bundle.decode(data))
        if getattr(geometry, "held", None) is not None:
            held_parts.check_bundle(*mesh_bundle.decode(data))
        (out_dir / f"{name}{mesh_bundle.SUFFIX}").write_bytes(data)
    return mesh


def write_shape(job, scene, out_dir, name, geometry, shape, recorder):
    """One local mesh per handedness and double-sided mask (copies joined by surface keep their own materials,
    which may differ in sidedness), with colour sets following its baked array order."""
    double_sided = [i for i, material in enumerate(geometry.src.names) if material in geometry.src.double_sided]
    groups = prototype_groups(shape, double_sided)
    impostor = shape.get('impostor')
    meshes = shape.get('level_meshes', {})
    far_lit = {} if impostor is None else {id(instance): lit for instance, lit in impostor.shape['copies']}
    entries, rows = [], []
    for copies in sorted(groups.values(), key=lambda group: group[0][0].mirrored):
        first, _ = copies[0]
        mesh_id, reflect, placed = mesh_bundle.prototype_rows(job, geometry.src, shape, copies, asset_name=name)
        rows.extend(placed)
        if not shape.get('cards_only', False):
            built = meshes.get(first.object_name)
            if built is None:
                built = shape_mesh(job, scene, geometry, shape, copies, reflect, double_sided, recorder)
            entries.extend(shape_products(job, shape, mesh_id, built))
        if impostor is not None:
            far = mesh_id + mesh_bundle.FAR_SUFFIX
            far_copies = [(instance, far_lit[id(instance)]) for instance, _ in copies]
            built = shape_mesh(job, scene, geometry, impostor.shape, far_copies, reflect, double_sided, recorder)
            entries.extend(shape_products(job, impostor.shape, far, built))
    return entries, rows


def shape_mesh(job, scene, geometry, shape, copies, reflect, double_sided, recorder, levels_below=None):
    """Build the stored prototype and its levels of an error under `levels_below`, or all of them, with colour sets in
    copy row order."""
    masked = "vertex_uvs" in shape
    flat = job.renderer.face_samples and not masked
    first, lit = copies[0]
    p, _, t, labels = lit
    local = place(p[t].reshape(-1, 3) - first.position, first.linear.T, 0.0) * np.diag(reflect)
    tris = np.arange(len(local)).reshape(-1, 3)
    double = np.isin(labels, double_sided).astype(int)
    if masked:
        double[:] = 1
    elif 'double' in shape:
        double[:] = shape['double']
    options = dict(vertex_uvs=shape['vertex_uvs'][t].reshape(-1, 2),
                   vertex_pages=np.repeat(shape['page_of_card'], len(QUAD_CORNERS))[t].ravel()) if masked else {}
    colours = []
    for instance, (p, rgb, t, labels) in copies:
        if flat:
            placed = SimpleNamespace(**vars(geometry))
            placed.positions, placed.tris, placed.tri_mat = p, t, labels
            placed.fixed_count = 0
            colours.append(flat_colours(job, scene, placed, job.renderer.face_samples))
        else:
            colours.append(rgb[t].reshape(-1, rgb.shape[1]))
    width = colours[0].shape[1]
    keys = np.concatenate(colours, axis=1)
    if levels_below is not None:
        options['levels_below'] = levels_below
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
    from r3d.texture.texture_settings import renderer_textures

    textures = None if scene is None or job.object is None else renderer_textures(scene.path, job.object.name)
    return levels(data, job.asset_name, job.settings.lod, job.settings.meshlet_triangles, camera=seal_camera(scene),
                  textures=textures, settings=job.settings)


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
