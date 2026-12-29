"""Select card replacements and the geometry left for thinning in mesh and reference bakes."""

import json
from collections import Counter
from copy import copy, deepcopy
from dataclasses import replace
from functools import cache
from types import SimpleNamespace

import numpy as np

from r3d import log, mesh_bundle
from r3d.cards import decide as card_decide, emit as card_emit
from r3d.cards.bake import KEEP_ANY_COVERAGE
from r3d.cards.choose import probe_rays
from r3d.cards import foliage
from r3d.cards.flush import flush_units
from r3d.cards.returned import returned_floor
from r3d.cards.units import UNIT_SLENDERNESS
from r3d.curves.thin_parts import thin_parts_at
from r3d.fit.held_parts import EXACT, FREE, PINNED
from r3d.geometry import closed_shells, edge_uses, face_normals, grouped_indices, weld_keeping
from r3d.import_settings import (CAMERA_HALF_FOV_SHORT_TAN, SettingsError, far_skin_region, seal_camera,
                                 thinned_triangles)
from r3d.light import mean_area, visible_from_region
from r3d.lit_mesh import POSITION_SCALE
from r3d.mesh_source import with_triangles
from r3d.objects import stand_ins
from r3d.objects.carve import FREE_REPEAT, free_repeats
from r3d.objects.stacked_copies import stacked_copies, unique_source
from r3d.poses import focal_px
from r3d.ray_query import RayQuery
from r3d.reference_set import probe_face, probe_views
from r3d.repair import seal_tolerance
from r3d.source import midsurface
from r3d.source.bodies import find_bodies
from r3d.source.pictures import carried, find_pictures, nearest_seen, plain_pictures
from r3d.source.walls import find_walls, open_views, outline_triangles, with_cut_outs, with_hidden_cut_outs
from r3d.thin import pieces, thin, thin_keep
from r3d.worker_pool import NULL_RECORDER

# A nearly right-angle edge separates the sides of a narrow hem from the skins.
SKIN_EDGE_COS = 0.03
# A skin accounts for a substantial share even when the two sides differ in area.
MIN_SKIN_AREA_SHARE = 1 / 3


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


def thin_choice(src, tri_v, tri_m, settings, floor, seen, selected, aggregates, cut):
    """(per triangle, the share thinning keeps; its piece): the thin rule's material, and with
    simplify on, every dense aggregate of a cut-out material at the simplify ratio (the budget over the triangles seen).
    Carved objects are left to their own thinning."""
    names = {settings.thin.material} if settings.thin else set()
    if cut is None:
        cut = np.zeros(len(src.names), dtype=bool)
    candidates = np.isin(tri_m, [i for i, name in enumerate(src.names) if cut[i] or name in names])
    piece = np.full(len(tri_v), -1)
    if np.any(candidates):
        piece[candidates] = pieces(src.p, tri_v[candidates], tri_m[candidates])
    ratio = floor / max(seen, 1) if settings.simplify else 1
    return thin_keep(tri_m, src.tri_o, piece, settings.thin, cut, ratio, src.names,
                     positions=src.p, triangles=tri_v, skip=selected, aggregates=aggregates), piece


class StandInOwnership:
    """Exclusive replacements indexed by the triangle rows of the full source."""

    def __init__(self, triangles):
        self.owners = np.zeros(triangles, dtype=np.intp)
        self.labels = [None]
        self.cards = Counter()
        self.curves = 0
        self.curve_assets = []

    @property
    def claimed(self):
        return self.owners != 0

    def claim(self, rows, label, *, curve=False):
        existing = self.owners[rows]
        overlap = np.flatnonzero(existing)
        if len(overlap):
            at = overlap[0]
            raise SettingsError(f"source triangle {rows[at]} already owned by {self.labels[existing[at]]}; "
                                f"{label} also claims it")
        self.owners[rows] = len(self.labels)
        self.labels.append(label)
        self.curves += int(curve)

    def check_bundle(self, entries, copies):
        """Check each placement against its source claim, including repeated and mirrored instances."""
        from r3d.curves import curve_format

        cards = Counter((row["source"], json.dumps(row["match"], sort_keys=True))
                        for row in mesh_bundle.masked_copies(entries, copies) if not row["mesh"].endswith(mesh_bundle.FAR_SUFFIX))
        assets = [blob for _, kind, blob in entries if kind == curve_format.TYPE]
        curves = sum(curve_format.HEADER.unpack_from(blob)[0] for blob in assets)
        if cards != self.cards or curves != self.curves or assets != self.curve_assets:
            raise SettingsError(f"source claims differ from bundle: missing cards {self.cards - cards}, "
                                f"extra cards {cards - self.cards}, curves {curves} expected {self.curves}")


def seen_body(body, visibility, scene, drawn, seed, unit):
    """`body` without the faces that `drawn` hides from the camera's whole region."""
    seen = visible_triangles(visibility, scene, body.points, body.faces, np.zeros(len(body.faces), dtype=bool), drawn, seed,
                             unit)
    return body._replace(faces=body.faces[seen], uv=body.uv[seen])


def bar_floors(plan, rest_rows, points, tri_v, tri_m, owners, held, seen):
    """A shared object floor can spend every triangle on the wall behind a row of bars."""
    local = np.full(len(plan.returned), -1)
    local[rest_rows] = np.arange(len(rest_rows))
    candidates = []
    for unit in plan.units:
        if not unit.is_row or unit.flush:
            continue
        for member in unit.members:
            rows = local[member]
            if (np.any(rows < 0) or plan.returned[member].any() or not seen[rows].any()
                    or held[rows].any() or np.any(tri_m[rows] != tri_m[rows[0]])):
                continue
            axes = unit.axes[:, [2, 0, 1]]
            frame = (points[np.unique(tri_v[rows])] - unit.centre) @ axes
            depth, width, length = np.ptp(frame, axis=0)
            if not width or max(width, depth) * UNIT_SLENDERNESS > length:
                continue
            rectangle = stand_ins.rectangle(unit.centre, axes, frame.min(axis=0), frame.max(axis=0))
            candidates.append((rows, width, rectangle))
    if not candidates:
        return
    views, side = plan.bar_views()
    centres = np.array([corners.mean(axis=0) for _, _, (corners, _) in candidates])
    nearest = np.full(len(centres), np.inf)
    for ids, depth, *_ in probe_rays(centres, [*views.training, *views.held_out], views.face_lens):
        np.minimum.at(nearest, ids, depth)
    # A strip crossing one pixel covers its projected width's share of that pixel.
    pixel = nearest / focal_px(side, side, views.face_lens)
    for (rows, width, (corners, faces)), size in zip(candidates, pixel):
        if width < KEEP_ANY_COVERAGE * size:
            continue
        faces = faces[:len(card_emit.QUAD_TRIANGLES)]
        if len(rows) <= len(faces):
            held[rows] = PINNED
            continue
        seen[rows] = False
        yield corners, faces, rows


def shown_at_floors(plan, rest_rows, points, tri_v, tri_m, owners, held, seen, stacked):
    """Retain the scored members of a geometry winner through the subsequent shared collapse."""
    if not plan.meshes:
        return points, (tri_v[seen], tri_m[seen], owners[seen], held[seen])
    replaced = np.zeros_like(plan.returned)
    meshes = []
    offset = len(points)
    for rows, mesh, objects in plan.meshes:
        replaced[rows] = True
        keep = ~np.isin(objects, stacked)
        meshes.append((mesh.positions, mesh.tris[keep] + offset, mesh.materials[keep], objects[keep],
                       np.full(np.count_nonzero(keep), PINNED)))
        offset += len(mesh.positions)
    rest = seen & ~replaced[rest_rows]
    meshes.insert(0, (points, tri_v[rest], tri_m[rest], owners[rest], held[rest]))
    points, *shown = map(np.concatenate, zip(*meshes))
    return points, tuple(shown)


def rest_geometry(job, scene, src, plan, *, carve, recorder):
    """Prepare the alpha-kept mesh once, after rows and material cards have claimed their triangles."""
    settings, renderer = job.settings, job.renderer
    kept_src, keep, selected = plan.kept, plan.keep, plan.selected
    units, ownership, cut = plan.units, plan.ownership, plan.cut
    visibility_unit = mean_area(src.p, src.tri_v)
    position_scale = POSITION_SCALE if settings.position_scale is None else settings.position_scale
    tri_v, tri_t, tri_m = kept_src.tri_v, kept_src.tri_t, kept_src.tri_m
    rest_rows = plan.rows
    carded = ownership.claimed
    selected_cards = carded[keep]
    drawn_elsewhere = np.setdiff1d(src.tri_o[carded], kept_src.tri_o[~selected_cards])
    light_only = None
    if selected_cards.any():
        light_only = tri_v[selected_cards], tri_t[selected_cards], tri_m[selected_cards]
        rest_rows = rest_rows[~selected_cards]
        tri_v, tri_t, tri_m = tri_v[~selected_cards], tri_t[~selected_cards], tri_m[~selected_cards]
        kept_src = with_triangles(kept_src, tri_v, tri_t, tri_m, tri_o=kept_src.tri_o[~selected_cards])
    rest_bars = None
    if settings.curves and settings.cards is not None and units:
        rest_bars = card_decide.barred_triangles(src, units)
    src = with_triangles(kept_src, tri_v, tri_t, tri_m)
    ends = [end.rows for picture in plan.pictures for end in picture.ends]
    if ends:
        src = with_triangles(src, tri_v, tri_t, tri_m, p=carried(src.p, plan.pictures))
    # A closed double-sided shell, cloth built as two skins, collapses to one sheet halfway between them, drawn
    # from both sides: the skin the camera region faces moves onto it, the far skin and the rim where the two meet
    # leave the geometry, and the far skin stays what the sheet shows from behind.
    listed = np.isin(tri_m, [index for index, name in enumerate(src.names) if name in settings.double_sided])
    region = far_skin_region(settings, scene) if listed.any() else None
    shell = np.zeros(len(tri_v), dtype=bool)
    if region is not None:
        piece = closed_shells(src.p, tri_v)
        shell = np.isin(piece, piece[listed & (piece >= 0)])
    if shell.any():
        with recorder.step("midsurface", len(tri_v)) as step:
            fabric_piece = np.where(shell, piece, -1)
            far, near = far_skins(src.p, tri_v, fabric_piece, np.mean(region, axis=0))
            sheet = midsurface.collapse(src.p, tri_v, far, fabric_piece, RayQuery, near=near)
            far_rows = np.flatnonzero(sheet.far)
            rim = int((~sheet.drawn & ~sheet.far).sum())
            shells = np.unique(piece[shell])
            kept = len(np.setdiff1d(shells, piece[sheet.sheet]))
            log(f"midsurface: {int(shell.sum())} triangles of the {len(shells)} closed shells of "
                f"{', '.join(sorted({src.names[m] for m in tri_m[shell]}))}: {len(far_rows)} far skin and {rim} rim "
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
            rest_rows = rest_rows[keep]
            tri_v, tri_t, tri_m = sheet.tri_v[keep], tri_t[keep], tri_m[keep]
            src.tri_o = src.tri_o[keep]
            src.tri_v, src.tri_t, src.tri_m = tri_v, tri_t, tri_m
            step["triangles_out"] = len(tri_v)
    copy_objects = plan.copy_objects
    # Different materials can be distinct layers. Only the surviving rest surfaces compete for depth.
    if len(src.names) > 1:
        layers = stacked_copies(src.p, tri_v, src.tri_o, seal_tolerance(position_scale))
        if layers.drop.any():
            copy_objects = np.union1d(copy_objects, src.tri_o[layers.drop])
            keep = ~layers.drop
            rest_rows, tri_v, tri_m = rest_rows[keep], tri_v[keep], tri_m[keep]
            tri_t = None if tri_t is None else tri_t[keep]
            src = with_triangles(src, tri_v, tri_t, tri_m, tri_o=src.tri_o[keep])
    curve_parts = []
    if settings.curves:
        skip_curves = thinned_triangles(settings.thin, tri_m, src.names)
        skip_curves |= plan.returned[rest_rows]
        if rest_bars is not None:
            # Opaque bars left in the rest geometry stay together instead of becoming individual curves.
            skip_curves |= rest_bars[rest_rows]
        curve_parts = thin_parts_at(src.p, tri_v, renderer.variant.triangles, owned=skip_curves)
    excluded = np.zeros(len(tri_v), dtype=bool)
    for part in curve_parts:
        ownership.claim(rest_rows[part.triangles], 'curve', curve=True)
        excluded[part.triangles] = True
    drawn_elsewhere = np.union1d(drawn_elsewhere, np.setdiff1d(src.tri_o[excluded], src.tri_o[~excluded]))
    if selected:
        remaining = set(src.tri_o.tolist())
        selected = {obj: rule for obj, rule in selected.items() if obj in remaining}
    if carve and settings.simplify and scene is not None:
        masked = np.flatnonzero(cut)
        selected = selected | free_repeats(src.p, tri_v, tri_m, src.tri_o, src.object_names, selected, position_scale, masked)
    carved_keep = thin_meshes(src, selected, settings.thin, settings.seed) if selected else None
    with recorder.step("visibility", len(tri_v)) as step:
        intersector = None
        visibility = renderer.visibility
        if visibility or job.bake:
            intersector = RayQuery(src.p, tri_v) if len(tri_v) else None
        # Visibility is the drawn geometry's own; light also meets the replaced material.
        light_src = src if light_only is None else with_triangles(src, *(np.concatenate([a, b]) for a, b in
                                                                         zip((tri_v, tri_t, tri_m), light_only)))
        occluder = intersector if light_only is None or not job.bake else RayQuery(src.p, light_src.tri_v)
        double_names = settings.double_sided
        seen, bodies = np.ones(len(tri_v), dtype=bool), plan.bodies
        if visibility and len(tri_v):
            double = np.array([src.names[material] in double_names for material in tri_m])
            drawn = intersector
            if plan.walls or plan.bodies:
                # A wall's picture hides what is behind it, and a plant's shape what is inside.
                sheets = np.concatenate([*(wall.placed(points)[faces].reshape(-1, 3) for wall in plan.walls
                                           for points, faces in [outline_triangles(wall.shape)]),
                                         *(body.points[body.faces].reshape(-1, 3) for body in plan.bodies)])
                drawn = RayQuery(np.vstack([src.p, sheets]),
                                 np.vstack([tri_v, len(src.p) + np.arange(len(sheets)).reshape(-1, 3)]))
            seen = visible_triangles(visibility, scene, src.p, tri_v, double, drawn, settings.seed,
                                     visibility_unit)
            bodies = [seen_body(body, visibility, scene, drawn, settings.seed, visibility_unit) for body in bodies]
        visible_rows = rest_rows[seen & ~excluded]
        visibility_culled = set(np.setdiff1d(src.tri_o, src.tri_o[seen]).tolist()) if visibility else set()
        step["triangles_out"] = int(seen.sum())
    aggregates = set() if units and settings.simplify else None
    with recorder.step("thin", int(seen.sum())) as step:
        points, held = src.p, np.full(len(tri_v), FREE)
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
        keep, piece = thin_choice(src, tri_v, tri_m, settings, floor, seen_for_thinning, selected, aggregates, cut)
        returned = plan.returned[rest_rows]
        keep[returned] = 1
        if np.any(keep < 1):
            kept, points, tri_v = thin(src.p, tri_v, piece, keep, np.random.default_rng(settings.seed))
            seen &= kept
            held = np.where(keep < 1, EXACT, FREE)
        if ends:
            held[np.isin(rest_rows, np.concatenate(ends))] = PINNED
        if selected:
            carved = np.isin(src.tri_o, list(selected))
            seen[carved] = (carved_keep | returned)[carved]
        seen &= ~excluded
        if curve_parts and not seen.any():
            raise ValueError(f"{job.asset_name}: every shown triangle is thin; its curves need a mesh to belong to")
        bars = []
        if settings.simplify and floor and floor < seen_for_thinning and units:
            bars = list(bar_floors(plan, rest_rows, points, tri_v, tri_m, src.tri_o, held, seen))
        for _, _, rows in bars:
            ownership.claim(rest_rows[rows], 'bar floor')
        for rows, _, _ in plan.meshes:
            ownership.claim(rows, 'geometry floor')
        # Count the original rows for thinning. Only the subsequent geometry floors see the reduction.
        if visibility and settings.simplify and getattr(settings, 'fit', None) and settings.alpha_keep is not None:
            hidden = plan.covered_branches()[rest_rows]
            hidden &= (held == FREE) & ~returned & ~ownership.claimed[rest_rows]
            hidden &= ~np.isin(src.tri_o, [obj for obj, rule in selected.items() if rule != FREE_REPEAT])
            if hidden.any():
                seen &= ~hidden
                visible_rows = np.setdiff1d(visible_rows, rest_rows[hidden])
                covered = np.setdiff1d(src.tri_o[hidden], src.tri_o[~hidden])
                drawn_elsewhere = np.union1d(drawn_elsewhere, covered)
                log(f"cutouts: {hidden.sum()} hidden triangles, {len(covered)} whole objects")
        points, shown = shown_at_floors(plan, rest_rows, points, tri_v, tri_m, src.tri_o, held, seen, copy_objects)
        step["triangles_out"] = len(shown[0])
    return SimpleNamespace(src=src, occluder=occluder, selected=selected, curve_parts=curve_parts,
                           drawn_elsewhere=drawn_elsewhere, copy_objects=copy_objects, visibility_culled=visibility_culled,
                           points=points, shown=shown, visible_rows=visible_rows, bars=bars, pictures=plan.pictures, walls=plan.walls,
                           bodies=bodies, aggregates=aggregates)


def drawn_focal(job, scene):
    """The pixels a unit of slope covers where the renderer's fit is scored, or drawn by default."""
    from r3d.cards.switch_inputs import bake_inputs as switch_inputs

    score = getattr(getattr(job.renderer, "fit", None), "score", None)
    size = switch_inputs()[0] if score is None else score.size
    camera = getattr(scene, "camera", None)
    lens = CAMERA_HALF_FOV_SHORT_TAN if camera is None else camera.components["camera"].half_fov_short_tan
    return focal_px(*size, lens)


def seen_edge(job):
    """The pixels of drawn_focal()'s picture that a change of level may show, scaled from the panel's."""
    from r3d.cards.switch_inputs import bake_inputs as switch_inputs

    panel, tolerance, _ = switch_inputs()
    score = getattr(getattr(job.renderer, "fit", None), "score", None)
    return tolerance if score is None else tolerance * min(score.size) / min(panel)


def source_pictures(job, scene, src, units, bar_views, query):
    """(the source's Pictures, a report row per face looked at, the plain faces for source_plain()): the faces of `src`
    that leave the mesh as textured outlines (source/pictures.py). A card or bar unit keeps its triangles."""
    views, _ = bar_views()
    in_unit = np.zeros(len(src.tri_v), dtype=bool)
    for unit in units:
        in_unit[unit.triangles] = True
    found, report, plain = find_pictures(src, nearest_seen(query(), views.training, views.face_lens),
                                         drawn_focal(job, scene), seen_edge(job), in_unit)
    kept = []
    for picture, row in zip(found, (row for row in report if row["outline"]), strict=True):
        if in_unit[picture.rows].any():
            row.update(status="kept", reason="in a unit")
        else:
            kept.append(picture)
    for row in report:
        if row["status"] == "picture":
            log(f"picture: {row['object']} / {row['material']}: {row['triangles']} -> {row['outline']} triangles, "
                f"{row['texels']} texels, contrast {row['contrast']}, {row['reason'] or 'the face alone'}")
    log(f"pictures: {len(kept)} of {len(report)} faces; kept in the mesh: "
        + ", ".join(f"{reason} {count}" for reason, count in
                    sorted(Counter(row["reason"] for row in report if row["status"] == "kept").items())))
    return kept, report, plain


def source_plain(job, scene, src, units, plain, report, bar_views, query, held, walls):
    """(the Pictures of the boards `plain`, `walls` without the edges those take). They take nothing `held` (a mask) nor
    what a card may draw."""
    from r3d.objects import allocate

    views, _ = bar_views()
    nearest = nearest_seen(query(), views.training, views.face_lens)

    def spent(rows):
        # The shared error is not solved yet: this is the count at the loosest cap, of what a view sees.
        rows = rows[np.isfinite(nearest(src.p[src.tri_v[rows]].mean(axis=1), face_normals(src.p, src.tri_v[rows])[0]))]
        used, triangles = np.unique(src.tri_v[rows], return_inverse=True)
        piece = allocate.Piece("board", src.p[used], triangles.reshape(-1, 3), 1)
        return allocate.piece_count(piece, np.inf, allocate.MAX_FLOOR_SHARE) if len(rows) else 0

    taken = held | card_decide.card_rows(src, job.settings, units)
    for unit in units:
        taken[unit.triangles] = True
    walled = np.isin(np.arange(len(taken)), np.concatenate([[], *(wall.rows for wall in walls)]))
    found = plain_pictures(report, src, plain, nearest, drawn_focal(job, scene), seen_edge(job), taken, walled, spent)
    for picture in found:
        log(f"plain board: {src.object_names[picture.owner]}: {len(picture.rows)} -> "
            f"{sum(len(part.faces) for part in picture.parts())} triangles")
    gone = np.concatenate([[], *(picture.rows for picture in found)])
    return found, [wall._replace(rows=wall.rows[~np.isin(wall.rows, gone)]) for wall in walls]


def source_walls(job, scene, src, units, pictures, bar_views, query):
    """(the source's Walls, `units` with those a wall takes a part of marked `flush`, so no card draws them).
    They take nothing a sign has or a material's card may. A card may still draw what it may own and no wall took."""
    settings = job.settings
    views, _ = bar_views()
    held = np.zeros(len(src.tri_v), dtype=bool)
    for picture in pictures:
        held[picture.rows] = True
        for end in picture.ends:
            held[end.rows] = True
    nearest = nearest_seen(query(), open_views(src, views.training, settings.double_sided), views.face_lens)
    carded = held | card_decide.card_rows(src, settings, units)
    walls = find_walls(src, nearest, drawn_focal(job, scene), settings.walls.texel, carded, pictures)
    walls = with_hidden_cut_outs(src, walls, settings.walls.texel, carded)
    for wall in walls:
        held[wall.rows] = True
    return walls, [replace(unit, flush=True) if held[unit.triangles].any() else unit for unit in units]


def source_bodies(job, scene, src, units, query, held):
    """(the source's Bodies, a report row per plant shape, `units` with those of their leaves marked `flush`). They take
    nothing in the mask `held`."""
    settings = job.settings
    camera = seal_camera(scene)
    if camera is None:
        raise SettingsError("geometry.bodies measures plants in the camera's near planes, which need a scene camera")
    never = [i for i, name in enumerate(src.names) if name in {*settings.cards.never, *settings.cards.always}]
    bodies, report = find_bodies(src, settings.alpha_keep, query(), 1 / drawn_focal(job, scene), camera[1],
                                 ~held & ~np.isin(src.tri_m, never))
    taken = np.zeros(len(src.tri_v), dtype=bool)
    for body in bodies:
        taken[body.rows] = True
    return bodies, report, [replace(unit, flush=True) if taken[unit.triangles].any() else unit for unit in units]


def window_grilles_left(src, settings, units, dropped, bar_views, query):
    """`units` with the opaque units that sit flush on what is behind them (cards.flush) marked `flush`: a window
    card draws those with their window, so they stay source geometry here. Marking keeps every unit's ordinal."""
    opaque = [unit for unit in units if not dropped[unit.triangles].any()]
    # Without a fit there are no probe faces to measure the shift in.
    if not opaque or settings.fit is None:
        return units
    views, side = bar_views()
    flush = flush_units(src, opaque, [*views.training, *views.held_out], views.face_lens, side, query())
    left = {id(unit) for unit, on in zip(opaque, flush) if on}
    for unit in opaque:
        if id(unit) in left:
            log(f"cards: unit {src.object_names[src.tri_o[unit.triangles[0]]]} sits flush on its window; "
                "left to the window card")
    return [replace(unit, flush=True) if id(unit) in left else unit for unit in units]


def select_source(job, scene, src, cut, *, carve, recorder=NULL_RECORDER, copy_names=None):
    """Select replacements against the full source, retaining any geometry prepared for fallback decisions."""
    settings = job.settings
    src, copy_objects = unique_source(src, settings, recorder)
    kept, keep, selected = card_emit.card_rules(src, settings, carve=carve, recorder=recorder)
    dropped = card_decide.alpha_dropped(src, settings.alpha_keep)
    units = []
    if settings.cards is not None or dropped.any():
        units = card_decide.source_units(src, settings.alpha_keep, dropped=dropped)

    @cache
    def query():
        return card_emit.source_query(src, settings)

    @cache
    def bar_views():
        return probe_views(settings, scene, source=src, query=query()), probe_face(settings)

    @cache
    def covered_branches():
        return foliage.covered_branches(src, cut, bar_views, query)

    units = window_grilles_left(src, settings, units, dropped, bar_views, query)
    pictures, picture_report, plain = [], None, []
    if getattr(settings, "pictures", False):
        with recorder.step("pictures", len(src.tri_v)) as step:
            pictures, picture_report, plain = source_pictures(job, scene, src, units, bar_views, query)
            step["triangles_out"] = sum(len(part.faces) for picture in pictures for part in picture.parts())

    walls = []
    if getattr(settings, "walls", None) is not None:
        with recorder.step("walls", len(src.tri_v)) as step:
            walls, units = source_walls(job, scene, src, units, pictures, bar_views, query)
            step["triangles_out"] = len(src.tri_v) - sum(len(wall.rows) for wall in walls)

    bodies, body_report, taken = [], None, None
    if getattr(settings, "bodies", False):
        with recorder.step("bodies", len(src.tri_v)) as step:
            held = np.zeros(len(src.tri_v), dtype=bool)
            for rows in [*(picture.rows for picture in pictures), *(wall.rows for wall in walls)]:
                held[rows] = True
            bodies, body_report, units = source_bodies(job, scene, src, units, query, held)
            step["triangles_out"] = sum(len(body.faces) for body in bodies)
        taken = np.isin(np.arange(len(src.tri_v)), np.concatenate([[], *(body.rows for body in bodies)]))

    if plain:
        with recorder.step("plain boards", len(src.tri_v)) as step:
            held = np.isin(np.arange(len(src.tri_v)), np.concatenate(
                [[], *(own.rows for own in [*pictures, *bodies]),
                 *(end.rows for picture in pictures for end in picture.ends)]))
            found, walls = source_plain(job, scene, src, units, plain, picture_report, bar_views, query, held, walls)
            step["triangles_out"] = sum(len(part.faces) for picture in found for part in picture.parts())
            pictures += found

    def fresh_ownership():
        ownership = StandInOwnership(len(src.tri_v))
        for body in bodies:
            ownership.claim(body.rows, f"shape of {src.object_names[body.owner]}")
        for wall in walls:
            ownership.claim(wall.rows, "wall")
        for picture in pictures:
            ownership.claim(picture.rows, f"picture of {src.object_names[picture.owner]}")
        return ownership

    plan = SimpleNamespace(source=src, copy_objects=copy_objects, kept=kept, keep=keep,
                           rows=np.arange(len(src.tri_v))[keep], selected=selected, cut=cut,
                           dropped=dropped, units=units, ownership=fresh_ownership(), pictures=pictures, walls=walls,
                           picture_report=picture_report, bodies=bodies, body_report=body_report,
                           returned=np.zeros(len(src.tri_v), bool), meshes=[], bar_views=bar_views,
                           covered_branches=covered_branches,
                           masked_objects=np.setdiff1d(src.tri_o, kept.tri_o), accepted=[], reports=None, rest=None)

    def print_cut_outs():
        """Whether the walls took cut-outs that nothing else draws; the plan's ownership is then out of date."""
        if not walls:
            return False
        taken = plan.ownership.claimed
        for mask in card_decide.matched_triangles(src, (shape['rule']['match'] for _, shape, _ in plan.accepted),
                                                  units=units):
            taken = taken | mask
        for rows, *_ in plan.meshes:
            taken[rows] = True
        before = sum(len(wall.rows) for wall in walls)
        walls[:] = with_cut_outs(src, walls, settings.walls.texel, taken)
        return sum(len(wall.rows) for wall in walls) > before

    if settings.cards is None:
        if print_cut_outs():
            plan.ownership = fresh_ownership()
        return plan

    def claim(target, accepted):
        matches = (shape['rule']['match'] for _, shape, _ in accepted)
        masks = card_decide.matched_triangles(src, matches, units=units)
        for (group, shape, report), mask in zip(accepted, masks, strict=True):
            kind = 'unit card' if group.unit is not None else 'material card'
            label = report.get('group', src.names[group.material])
            target.ownership.claim(np.flatnonzero(mask), f"{kind} {label}")
            match = json.dumps(shape['rule']['match'], sort_keys=True)
            for copy in group.copies:
                target.ownership.cards[src.object_names[group.owner(copy)], match] += 1

    claimed = 0

    def thinning(accepted):
        # The thinning decision needs the provisional rest before fallback groups can be chosen.
        nonlocal claimed
        claim(plan, accepted)
        claimed = len(accepted)
        plan.rest = rest_geometry(job, scene, src, plan, carve=carve, recorder=recorder)
        return plan.rest.aggregates

    def restore(target):
        # A returned card can invalidate both provisional curve claims and the visibility of the rest.
        target.rest = None
        target.ownership = fresh_ownership()
        if np.any(target.returned & dropped):
            target.dropped = dropped & ~target.returned
            target.keep = keep | (target.returned & dropped)
            target.rows = np.flatnonzero(target.keep)
            target.kept = with_triangles(src, src.tri_v[target.keep], src.tri_t[target.keep], src.tri_m[target.keep],
                                          tri_o=src.tri_o[target.keep])
            target.masked_objects = np.setdiff1d(src.tri_o, target.kept.tri_o)

    lost = [] if settings.simplify else None
    scale = None
    if carve and settings.simplify and scene is not None:
        scale = settings.position_scale or POSITION_SCALE
    plan.accepted, plan.reports = card_emit.carded(
        src, settings, scene, selected, get_query=query, budget=job.renderer.variant.triangles, units=units,
        thinning=thinning if settings.simplify else None, returned=plan.returned, taken=taken, recorder=recorder,
        lost=lost, position_scale=scale)
    # A masked quad goes back as its own two faces with their cutout. The rest keep a separately reduced floor, except
    # a unit without a fitted card: an opaque one never left the geometry, and a masked one would come back solid.
    held = False
    for group, shape, report, rows in lost or ():
        if shape is None and not dropped[rows].any():
            continue
        rule = dict(match=card_emit.fit_match(src, group, list(group.units))[0]) if shape is None else shape['rule']
        masked = card_emit.masked_floor(src, group, rule, settings.alpha_keep)
        if masked is None and shape is None:
            continue
        held = True
        if masked is not None:
            plan.returned[rows] = False
            plan.accepted.append(masked)
            report['held_triangles'] = masked[2]['drawn']
        else:
            floor, owners = returned_floor(src, group, rows)
            plan.meshes.append((rows, floor, owners))
            report['held_triangles'] = len(floor.tris)
    if print_cut_outs() or plan.returned.any() or held:
        restore(plan)
        claimed = 0
    claim(plan, plan.accepted[claimed:])
    if plan.accepted and settings.simplify and getattr(settings, 'fit', None) and scene is not None:
        parents = list(foliage.partial(src, plan, settings.thin))
        if parents:
            # Preparing the rest can itself claim curves and held floors.
            trial = copy(plan)
            trial.accepted = plan.accepted.copy()
            trial.reports = plan.reports.copy()
            trial.ownership = deepcopy(plan.ownership)
            trial.rest = plan.rest or rest_geometry(job, scene, src, trial, carve=carve, recorder=recorder)
            inputs = SimpleNamespace(src=src, settings=settings, scene=scene, query=query())
            if foliage.recover(inputs, trial, parents, claim):
                plan = trial
    if copy_names is not None:
        for group, shape, _ in plan.accepted:
            for copies in group.placed().prototypes().values():
                mesh_bundle.prototype_rows(job, src, shape, copies, copy_names=copy_names)
    return plan
