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
import pathlib
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from r3d import face_fit, lcol_asset, mesh_bundle, mesh_asset, log  # noqa: E402
from r3d.geometry import (  # noqa: E402
    compact, corner_normals, face_normals, grouped_indices, vertex_normals, weld_keeping,
)
from r3d.import_settings import (  # noqa: E402
    IMPOSTOR_ALWAYS, IMPOSTOR_AUTO, IMPOSTOR_NEVER, SettingsError, albedo_jobs, load_import_settings,
    load_scene, seal_camera, world_placement,
)
from r3d.fit import held_parts
from r3d.fit.held_parts import EXACT, FREE, PINNED
from r3d.light import (  # noqa: E402
    AlphaTest,
    encode_srgb8,
    face_colours,
    light,
    merge_matching_colours,
    sample_albedo,
    to_srgb8,
)
from r3d.lod.bake_levels import bake_lit_mesh
from r3d.lod.morph import morph_blob
from r3d.lit_mesh import (  # noqa: E402
    POSITION_SCALE, RGB_CHANNELS, WELD_PER_TICK, back_rows, bundle_entries, build_lit_mesh, rest_bundle_entries,
)
from r3d.mesh_source import load_source, load_glb_source, path_light_for, with_triangles
from r3d.meshopt import PERMISSIVE
from r3d.obj import alpha_tested
from r3d.objects.budget import prototype_groups
from r3d.objects.instances import place, place_triangles
from r3d.objects import allocate, skirts
from r3d.objects.stand_ins import box_stand_in, shape_at_floor
from r3d.cards import decide as card_decide, emit as card_emit
from r3d.cards.emit import QUAD_CORNERS
from r3d.cards.impostor import (SwitchView, always_card, coarsest_triangles, drawn_levels, make_impostor,
                                measured_switch, single_card, with_switch_error)
from r3d.texture import texture_asset, uv_transfer
from r3d.worker_pool import NULL_RECORDER
from r3d.ray_query import RayQuery  # noqa: E402
from r3d.scene_name import SUFFIX  # noqa: E402
from r3d.source import midsurface, selection  # noqa: E402
from r3d.source.selection import far_skins as far_skins
from r3d.curves.curve_fit import fit_curve, light_curve
from r3d.curves import curve_asset, curve_format
from r3d.simplify import Allocation, _join_passes, densify, simplify  # noqa: E402
from r3d.cards.switch_inputs import bake_inputs as switch_inputs

REPO = pathlib.Path(__file__).resolve().parents[3]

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


def part_rows(owners, materials):
    """Triangle rows by (source object, material) in source order."""
    parts, codes = np.unique(np.column_stack([owners, materials]), axis=0, return_inverse=True)
    return {tuple(parts[i]): rows for i, rows in grouped_indices(codes.ravel()).items()}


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
            stand = box_stand_in(*mesh)
            if stand.kind == 'box' and source.object_names[obj] not in boxes:
                boxes.append(source.object_names[obj])
        else:
            stand = shape_at_floor(*mesh, PERMISSIVE)
        shaded, _ = shade_placed(source, job, scene, stand.positions, stand.rgb, stand.tris, stand.materials,
                                 occluder, bounce, preserve_corners=True, lit=job.bake is not None)
        stand_ins.setdefault(obj, []).append(shaded)
    return {obj: _join_passes(meshes) for obj, meshes in stand_ins.items()}


def bake_geometry(job, scene, recorder=None, *, carve=False, sweep_details=None):
    """Everything a mesh needs before its colours are final: the source, its
    ray intersector and the simplified geometry with the colours a smooth bake
    keeps. `scene` is None for a bare import."""
    settings = job.settings
    recorder = NULL_RECORDER if recorder is None else recorder
    with recorder.step("source load", 0) as step:
        src = load_source(settings)
        step["triangles_out"] = len(src.tri_v)
    cut = alpha_tested(src.textures) if settings.simplify else None
    copy_names = set()
    plan = selection.select_source(job, scene, src, cut, carve=carve, recorder=recorder, copy_names=copy_names)
    src = plan.source
    geometry = allocated_geometry(job, scene, src, plan, carve, recorder)
    original_src, src = src, geometry.src
    mesh_report, shapes = geometry.mesh_report, geometry.shapes
    renderer, accepted_cards = job.renderer, plan.accepted
    double_sided = tuple(i for i, name in enumerate(src.names) if name in settings.double_sided)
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
            for copies in prototype_groups(shape, double_sided).values():
                mesh_bundle.prototype_rows(job, src, shape, copies, copy_names=copy_names)
            rows.append(row)
            far_stored += stored
            far_drawn += drawn
    for group, card_shape, _ in accepted_cards:
        shade_cards(src, job, scene, group.placed(), card_shape, geometry.intersector, geometry.bounce)
        shapes = [] if shapes is None else shapes
        shapes.append(card_shape)
    drawn = mesh_report['scene_total'] + far_drawn
    stored = mesh_report['stored_total'] + far_stored
    mesh_report.update(scene_total=drawn, output_triangles=drawn, stored_total=stored)
    allocate.check(drawn, stored, renderer.variant.triangles, getattr(renderer.variant, "ceiling", None))
    geometry.shapes = shapes
    geometry.ownership = plan.ownership
    if geometry.curves:
        scale = geometry.scale.get('position_scale', POSITION_SCALE)
        white = scene.tonemap_white if job.bake else 0.
        plan.ownership.curve_assets.append(curve_asset.write_curves(geometry.curves, scale, white))
    geometry.card_matches = tuple(shape['rule']['match'] for _, shape, _ in accepted_cards)
    return geometry


def shade_curve(curve, src, part, job, scene, occluder, bounce):
    if job is None or not job.bake:
        return light_curve(curve, src, part, None, [], 0)
    double = [name in job.settings.double_sided for name in src.names]
    return light_curve(curve, src, part, occluder, scene.lights, job.bake.ray_offset, bounce,
                       ao=job.bake.ao, bounce_intensity=scene.indirect.intensity,
                       double_sided=np.asarray(double)[src.tri_m[part.triangles]])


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
        lit = sided_light(points, turned, np.ones(len(points), bool), samples, samples, occluder, scene, job,
                          bounce=bounce)
    else:
        lit = np.tile(encode_srgb8(samples), 2)
    colours = face_fit.vertex_colours(len(p), faces, face, weights, area, lit)
    return (p, colours, faces, src.tri_m[rows]), src.tri_o[rows]


def allocated_geometry(job, scene, src, plan, carve, recorder=NULL_RECORDER, *, measure=False, floor_share=None):
    """Allocate a fixed source selection, stopping before far levels for rate measurements."""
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
    del plan
    src, light_src, occluder = rest.src, rest.light_src, rest.occluder
    selected, curve_parts, points = rest.selected, rest.curve_parts, rest.points
    drawn_elsewhere, copy_objects = rest.drawn_elsewhere, rest.copy_objects
    visibility_culled = rest.visibility_culled
    double_names = settings.double_sided
    double_sided = tuple(i for i, name in enumerate(src.names) if name in double_names)
    shown_v, shown_m, shown_o, shown_h = rest.shown
    boxes = []
    mesh_report = dict(masked_objects=[src.object_names[obj] for obj in masked_objects], box_objects=boxes,
                       copy_objects=[src.object_names[obj] for obj in copy_objects])
    drawn_or_empty = np.union1d(drawn_elsewhere, masked_objects)
    required_owners = np.setdiff1d(source_owners, np.union1d(drawn_or_empty, copy_objects),
                                   assume_unique=True).astype(int)
    shapes = [] if carve else None
    with recorder.step("light", len(shown_v)) as step:
        bounce = path_light_for(light_src, job, scene)
        curves = [rail for _, shape, _ in accepted_cards for rail in shape.get('rails', ())]
        for part in curve_parts:
            curve = fit_curve(src.p, src.tri_v, part)
            curves.append(shade_curve(curve, src, part, job, scene, occluder, bounce))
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
        # Only the limits vary between allocations of this rest mesh.
        if measure and not hasattr(rest, 'lighting'):
            rest.lighting = {}
        for index, (material, owners, hold, mp, mt) in enumerate(parts):
            double = src.names[material] in double_names
            if measure and index in rest.lighting:
                vpos, vrgb, vtris, owners = rest.lighting[index]
            elif job.bake and not np.all(np.isin(owners, list(selected))):
                vpos, vrgb, vtris, owners = shade_lit(src, job, scene, material, mp, mt, double, occluder, bounce,
                                                         labels=owners)
            else:
                vpos, vrgb, vtris = shade_unlit(src, material, mp, mt, double)
            if measure:
                rest.lighting[index] = vpos, vrgb, vtris, owners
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
        bar_count, bar_objects = 0, frozenset()
        if rest.bars:
            if not hasattr(rest, 'lit_bars'):
                rest.lit_bars = shade_bars(src, rest.bars, job, scene, occluder, bounce)
            bars, bar_owners = rest.lit_bars
            bar_count, bar_objects = len(bar_owners), frozenset(bar_owners.tolist())
            represented.update(part_rows(bar_owners, bars[3]))
            mesh_report['bar_triangles'] = bar_count
            log(f"held bars: {len(rest.bars)} rectangles, {bar_count} triangles")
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
    held = None
    deferred_skirts: skirts.SkirtEdges | None = None
    with recorder.step("simplify", len(tris)) as step:
        if len(required_owners) or required_parts:
            steps = settings.simplify
            allocation = Allocation(
                tri_o=owners, object_names=src.object_names, material_names=src.names, selection=selected,
                double_sided=double_sided,
                ceiling=ceiling, fixed=card_triangles, floor_share=floor_share,
                split_rate=allocate.SPLIT_RATE if getattr(renderer, "fit", None) is not None else 0.0,
                shade=(lambda p, c, t, m, **kw: shade_placed(src, job, scene, p, c, t, m, occluder, bounce, **kw))
                      if job.bake else None,
                shade_shared=(lambda p, c, t, m, **kw: shade_placed(src, job, scene, p, c, t, m, occluder, bounce,
                                                                   preserve_corners=True, **kw))
                             if job.bake and carve else None,
                report=mesh_report, shapes=shapes, held=holds != FREE,
                bar_count=bar_count, bar_objects=bar_objects, stand_ins=stand_ins, defer_skirts=not measure and bool(getattr(renderer, "face_samples", None)),
                camera=seal_camera(scene) if steps.seal_seams else None)
            track = not measure and getattr(renderer, "fit", None) is not None
            pinned = holds == PINNED
            if track and pinned.any():
                locked = held_parts.records(positions, tris, owners, tri_mat, pinned,
                                            scale.get("position_scale", POSITION_SCALE))
            else:
                locked = None
            positions, rgb, tris, tri_mat = simplify(
                positions, rgb.astype(np.float64), tris, tri_mat, renderer.variant.triangles,
                allocation=allocation, colour_deviation=steps.colour_deviation, seal_seams=steps.seal_seams, **scale)
            deferred_skirts = allocation.skirts
            rgb = np.clip(np.round(rgb), 0, 255).astype(np.int64)
            tri_double = np.isin(tri_mat, double_sided).astype(np.int64)
            if bar_count:
                if rgb.shape[1] == RGB_CHANNELS:
                    rgb = np.tile(rgb, 2)
                positions, rgb, tris, tri_mat = _join_passes([(positions, rgb, tris, tri_mat), bars])
                tri_double = np.r_[tri_double, np.ones(bar_count, int)]
                allocation.output_owners = np.r_[allocation.output_owners, bar_owners]
                counts = mesh_report['object_triangles']
                for obj, rows in grouped_indices(bar_owners).items():
                    counts[obj] = counts.get(obj, 0) + len(rows)
            if track and (locked is not None or missing or bar_count):
                held = np.zeros(len(tris), bool)
                output = allocation.output_owners
                if locked is not None:
                    held = held_parts.match(positions, tris, scale.get("position_scale", POSITION_SCALE),
                                            locked, output, tri_mat)
                for key, rows in part_rows(output, tri_mat).items():
                    if key in missing:
                        held[rows] = True
                if bar_count:
                    held[-bar_count:] = True
                held = held_parts.records(positions, tris, output, tri_mat, held,
                                          scale.get("position_scale", POSITION_SCALE))
        step["triangles_out"] = len(tris)
    geometry = SimpleNamespace(src=src, intersector=occluder, positions=positions, rgb=rgb, tris=tris,
                               tri_double=tri_double, tri_mat=tri_mat, scale=scale, bounce=bounce,
                               mesh_report=mesh_report, curves=curves, held=held, skirts=deferred_skirts, bar_count=bar_count)
    if card_report is not None:
        mesh_report['cards'] = card_report
    if len(source_owners):
        counts = mesh_report.get('object_triangles', {})
        missing_output = [source.object_names[obj] for obj in required_owners if not counts.get(obj)]
        if len(required_owners) or required_parts:
            output = allocation.output_owners
            if output is None:
                output = owners
            drawn_parts = set(part_rows(output, tri_mat))
            for shape in shapes or ():
                for instance, mesh in shape['copies']:
                    drawn_parts.update((int(instance.object_name), m) for m in np.unique(mesh[3]))
            missing_output.extend(f"{source.object_names[obj]} / {source.names[m]}"
                                  for obj, m in sorted(required_parts - drawn_parts))
        if missing_output:
            raise SettingsError(f"source parts emitted zero triangles: {', '.join(missing_output)}")
        for group, shape, _ in accepted_cards:
            for copy in group.copies:
                owner = group.owner(copy)
                counts[owner] = counts.get(owner, 0) + len(shape['tris'])
        mesh_report['object_triangles'] = [dict(name=source.object_names[obj], triangles=counts.get(obj, 0))
                                           for obj in source_owners]
        mesh_report['visibility_floors'] = {source.object_names[obj]: len(stand_ins[obj][2])
                                          for obj in stand_ins if obj in visibility_culled}
    mesh_report.setdefault('scene_total', len(tris) + card_triangles[0])
    mesh_report.setdefault('stored_total', len(tris) + card_triangles[1])
    geometry.shapes = shapes
    return geometry


def bake_far_level(src, job, scene, geometry, shape, view, sweep_details, recorder):
    """Attach the masked sibling if it saves triangles and matches the level it replaces; the triangles it adds to the
    stored and drawn totals, which fall when the sibling replaces the prototype's mesh levels at every height."""
    copies = shape['copies']
    finest = len(copies[0][1][2])
    name = src.object_names[int(copies[0][0].object_name)]
    policy = shape['rule'].get('impostor', IMPOSTOR_AUTO)
    authored = policy == IMPOSTOR_ALWAYS
    # The sweep needs the camera region's query; an authored impostor is made without it.
    impostor = (make_impostor(src, shape, job.settings.alpha_keep, job.settings.seed)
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
        # Cards that draw no fewer triangles than the geometry's coarsest cut save nothing; switching to them only pops.
        # An authored impostor is the only level even where it stores more; it still measures its rows.
        candidate = candidate and (authored or triangles < coarsest)
        if candidate or details is not None:
            switch, sweep = measured_switch(src, shape, impostor, scene, levels, view, details=details)
            impostor = with_switch_error(impostor, shape, switch, view.limit)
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
            level_bytes += sum(len(data) for _, _, data in shape_products(job, shape, mesh_id, meshes[id(group[0][0])]))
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


def shade_cards(src, job, scene, group, shape, occluder, bounce):
    """Place and light a shared card shape at each copy's world transform."""
    from r3d.cards.bake import QUAD_TRIANGLES, opaque_samples

    albedo = shape['albedo']
    if job.bake:
        if 'masks' in shape:
            face, weights = opaque_samples(shape['masks'], len(QUAD_TRIANGLES) * face_fit.SAMPLES_PER_MEAN_FACE)
        else:
            face, weights = face_fit.face_points(shape['positions'], shape['normals'], shape['tris'])[:2]
        corners = shape['tris'][face]
        samples = np.einsum("ij,ijk->ik", weights, albedo[corners])
    copies = []
    for instance in group.copies:
        p, faces = place_triangles(shape['positions'], shape['tris'], instance)
        if not job.bake:
            colours = np.tile(encode_srgb8(albedo), 2)
        else:
            points = np.einsum("ij,ijk->ik", weights, p[corners])
            normals = face_normals(p, faces)[0][face]
            both = np.ones(len(points), bool)
            if src.names[group.material] in job.settings.double_sided:
                # Leaves on one card face every way, so both faces share the brighter light at each sample.
                radiance = light(points, normals, both, occluder, scene.lights, job.bake.ray_offset,
                                 bounce=bounce, ao=job.bake.ao, bounce_intensity=scene.indirect.intensity)
                lit = np.tile(to_srgb8(samples * radiance, scene.tonemap_white), 2)
            else:
                lit = sided_light(points, normals, both, samples, samples, occluder, scene, job, bounce=bounce)
            colours = face_fit.vertex_colours(len(p), shape['tris'], face, weights, np.ones(len(face)), lit)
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
    bars = getattr(geometry, 'bar_count', 0)
    if not src.two_sided and not bars:
        return coloured(geometry.tris, every, double_materials, front_albedo)
    # A point of a face has no normal here: its back reads the far skin's nearest point (back_albedo_at()).
    back_albedo = lambda centres, spacing, material: back_albedo_at(  # noqa: E731
        src, centres, None, front_albedo(centres, spacing, material), spacing)
    front = coloured(geometry.tris, every, set(), front_albedo)
    back = coloured(geometry.tris[:, ::-1], sorted(double_materials), set(), back_albedo)
    colours = np.concatenate([front, back], axis=1)
    if bars:
        colours[-bars:] = np.rint(geometry.rgb[geometry.tris[-bars:]].mean(axis=1))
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
    double_sided = [i for i, material in enumerate(geometry.src.names) if material in job.settings.double_sided]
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
            built = meshes.get(id(first))
            if built is None:
                built = shape_mesh(job, scene, geometry, shape, copies, reflect, double_sided, recorder)
            entries.extend(shape_products(job, shape, mesh_id, built))
        if impostor is not None:
            far = mesh_id + mesh_bundle.FAR_SUFFIX
            far_copies = [(instance, far_lit[id(instance)]) for instance, _ in copies]
            built = shape_mesh(job, scene, geometry, impostor.shape, far_copies, reflect, double_sided, recorder)
            entries.extend(shape_products(job, impostor.shape, far, built))
    return entries, rows


def shape_mesh(job, scene, geometry, shape, copies, reflect, double_sided, recorder):
    """Build the stored prototype and its levels with colour sets in copy row order."""
    masked = "vertex_uvs" in shape
    flat = job.renderer.face_samples and not masked
    first, lit = copies[0]
    p, _, t, labels = lit
    local = place(p[t].reshape(-1, 3) - first.position, first.linear.T, 0.0) * np.diag(reflect)
    tris = np.arange(len(local)).reshape(-1, 3)
    double = np.isin(labels, double_sided).astype(int)
    if masked:
        double[:] = 1
    options = dict(vertex_uvs=shape['vertex_uvs'][t].reshape(-1, 2),
                   vertex_pages=np.repeat(shape['page_of_card'], len(QUAD_CORNERS))[t].ravel()) if masked else {}
    colours = []
    for instance, (p, rgb, t, labels) in copies:
        if flat:
            placed = SimpleNamespace(**vars(geometry))
            placed.positions, placed.tris, placed.tri_mat = p, t, labels
            placed.bar_count = 0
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
