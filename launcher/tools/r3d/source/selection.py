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
from r3d.cards import fidelity
from r3d.cards.flush import flush_units
from r3d.cards.units import UNIT_SLENDERNESS
from r3d.curves.thin_parts import thin_parts_at
from r3d.fit.held_parts import EXACT, FREE, PINNED
from r3d.geometry import closed_shells, edge_uses, face_normals, grouped_indices, weld_keeping
from r3d.import_settings import SettingsError, far_skin_region, thinned_triangles
from r3d.light import mean_area, visible_from_region
from r3d.lit_mesh import POSITION_SCALE
from r3d.mesh_source import path_light_for, with_triangles
from r3d.objects import stand_ins
from r3d.objects.allocate import BudgetError
from r3d.objects.carve import free_repeats
from r3d.objects.stacked_copies import stacked_copies, unique_source
from r3d.poses import focal_px
from r3d.ray_query import RayQuery
from r3d.reference_set import probe_face, probe_views
from r3d.repair import seal_tolerance
from r3d.source import midsurface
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


def visible_triangles(visibility, scene, p, tri_v, double, intersector, seed, unit, *, views=None, card=None):
    """Which source triangles the camera can see from its region; `unit` is the loaded source's mean triangle area,
    so dropping faces (cards, masks) changes no other face's tries."""
    if views is None:
        return visible_from_region(p, tri_v, double, intersector, visibility.rounds, seed, *scene.region, unit=unit)
    from r3d.light import VISIBILITY_OFFSET, triangle_keys

    keys = triangle_keys(p, tri_v, seed)
    faces = p[tri_v]
    if card is not None:
        faces = np.vstack((faces, card["positions"][card["tris"]]))
    seen = np.zeros(len(tri_v), dtype=bool)
    retry = np.ones(len(tri_v), dtype=bool)
    if views:
        _, old, new = np.intersect1d(views["keys"], keys, return_indices=True)
        same = (views["double"][old] == double[new]) & (views["faces"][old] == faces[new]).all(axis=(1, 2))
        old, new = old[same], new[same]
        seen[new] = views["seen"][old]
        retry[new] = False
        # A camera ray stays inside the bounds of its triangle and eye box, expanded by its origin offset.
        # Recheck any face whose rays might meet an added or removed occluder, including the card itself.
        lo, hi = scene.region
        ray_low = np.minimum(faces[:len(keys)].min(axis=1), lo) - VISIBILITY_OFFSET
        ray_high = np.maximum(faces[:len(keys)].max(axis=1), hi) + VISIBILITY_OFFSET
        for mesh, common in ((views["faces"], old), (faces, new)):
            changed = np.delete(mesh, common, axis=0)
            if len(changed):
                retry |= ((ray_high >= changed.min(axis=(0, 1))) & (ray_low <= changed.max(axis=(0, 1)))).all(axis=1)
    if retry.any():
        seen[retry] = visible_from_region(p, tri_v[retry], double[retry], intersector, visibility.rounds,
                                          seed, *scene.region, unit=unit)
    views.update(keys=keys, faces=faces, double=double, seen=seen.copy())
    return seen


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
        self.windows = set()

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
        windows = {i for row in copies for record in mesh_bundle.opening_records(row)
                   for i in record["source_triangles"]}
        if windows != self.windows:
            raise SettingsError("opening source claims differ from bundle")
        if cards != self.cards or curves != self.curves or assets != self.curve_assets:
            raise SettingsError(f"source claims differ from bundle: missing cards {self.cards - cards}, "
                                f"extra cards {cards - self.cards}, curves {curves} expected {self.curves}")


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
    original = kept_src
    windows = getattr(plan, "windows", None)
    reuse = getattr(plan, "reuse", None)
    if windows:
        kept_src = windows.mesh
        rest_rows = windows.source_rows[kept_src.original_rows]
        returned = np.flatnonzero(plan.returned & ~windows.kept)
        if len(returned):
            rest_rows = np.r_[rest_rows, returned]
            kept_src = with_triangles(kept_src, np.vstack((kept_src.tri_v, src.tri_v[returned])),
                                      np.vstack((kept_src.tri_t, src.tri_t[returned])),
                                      src.tri_m[rest_rows], tri_o=src.tri_o[rest_rows])
        tri_v, tri_t, tri_m = kept_src.tri_v, kept_src.tri_t, kept_src.tri_m
        carded[windows.rows] = False
    selected_cards = carded[rest_rows]
    drawn_elsewhere = np.setdiff1d(src.tri_o[carded], kept_src.tri_o[~selected_cards])
    light_only = None
    if windows:
        drawn_elsewhere = np.union1d(drawn_elsewhere, np.setdiff1d(original.tri_o, kept_src.tri_o))
    if selected_cards.any():
        light_only = tri_v[selected_cards], tri_t[selected_cards], tri_m[selected_cards]
        rest_rows = rest_rows[~selected_cards]
        tri_v, tri_t, tri_m = tri_v[~selected_cards], tri_t[~selected_cards], tri_m[~selected_cards]
        kept_src = with_triangles(kept_src, tri_v, tri_t, tri_m, tri_o=kept_src.tri_o[~selected_cards])
    rest_bars = None
    if settings.curves and settings.cards is not None and units:
        rest_bars = card_decide.barred_triangles(src, units)
    src = with_triangles(kept_src, tri_v, tri_t, tri_m)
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
        if windows:
            skip_curves |= np.isin(rest_rows, windows.rows)
        skip_curves |= plan.returned[rest_rows]
        if rest_bars is not None:
            # Opaque bars left in the rest geometry stay together instead of becoming individual curves.
            skip_curves |= rest_bars[rest_rows]
        curve_parts = thin_parts_at(src.p, tri_v, renderer.variant.triangles, owned=skip_curves,
                                    uncut=original if windows else None, frames=reuse.frames if reuse else None)
    excluded = np.zeros(len(tri_v), dtype=bool)
    for part in curve_parts:
        ownership.claim(rest_rows[part.triangles], 'curve', curve=True)
        excluded[part.triangles] = True
    curve_owners = np.setdiff1d(src.tri_o[excluded], src.tri_o[~excluded])
    repeat = slice(None)
    card = None
    if windows:
        from r3d.cards.openings.emit import edge_runs, opening_mesh, stitched_mesh
        from r3d.cards.openings.rims import rim_parts

        rim = np.zeros(len(src.p), bool)
        for rectangle in windows.cards:
            for _, run in edge_runs(rectangle, src.p, 1 / position_scale):
                rim[run] = True
        rim_faces = rim[tri_v].any(axis=1)
        repeat = ~rim_parts(src.p, tri_v, src.tri_o, rim_faces)
        card = opening_mesh([stitched_mesh(rectangle, src.p[:0]) for rectangle in windows.cards])
    if selected:
        remaining = set(src.tri_o[repeat].tolist())
        selected = {obj: rule for obj, rule in selected.items() if obj in remaining}
    if carve and settings.simplify and scene is not None:
        masked = np.flatnonzero(cut)
        selected = selected | free_repeats(src.p, tri_v[repeat], tri_m[repeat], src.tri_o[repeat],
                                            src.object_names, selected, position_scale, masked)
    carved_keep = thin_meshes(src, selected, settings.thin, settings.seed) if selected else None
    with recorder.step("visibility", len(tri_v)) as step:
        intersector = None
        visibility = renderer.visibility
        # Visibility is the drawn geometry's own; light also meets the replaced material.
        light_src = src if light_only is None else with_triangles(src, *(np.concatenate([a, b]) for a, b in
                                                                         zip((tri_v, tri_t, tri_m), light_only)))
        if windows:
            light_src = original
        light_key = None
        if reuse and job.bake:
            from r3d.geometry import trial_key

            light_key = trial_key(light_src.p[light_src.tri_v])
            if light_key not in reuse.queries:
                reuse.queries[light_key] = RayQuery(light_src.p, light_src.tri_v) if len(light_src.tri_v) else None
            occluder = reuse.queries[light_key]
            if light_src is src:
                intersector = occluder
        else:
            if visibility or job.bake:
                intersector = RayQuery(src.p, tri_v) if len(tri_v) else None
            occluder = intersector if light_src is src or not job.bake else RayQuery(light_src.p, light_src.tri_v)
        double_names = settings.double_sided
        seen = np.ones(len(tri_v), dtype=bool)
        if visibility and len(tri_v):
            double = np.array([src.names[material] in double_names for material in tri_m])
            if card:
                intersector = RayQuery(np.vstack((src.p, card["positions"])), np.vstack((tri_v, card["tris"] + len(src.p))))
            elif intersector is None:
                intersector = RayQuery(src.p, tri_v)
            seen = visible_triangles(visibility, scene, src.p, tri_v, double, intersector, settings.seed,
                                     visibility_unit, views=reuse.views if reuse else None, card=card)
            if windows:
                seen |= rim_faces
        visible_rows = rest_rows[seen & ~excluded]
        if windows:
            # The part floor cannot use a source face already claimed by a cut.
            visible_clips = seen & np.isin(src.tri_o, windows.fully_claimed)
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
        retained = plan.returned[rest_rows]
        if windows:
            retained |= visible_clips
        keep[retained] = 1
        if np.any(keep < 1):
            kept, points, tri_v = thin(src.p, tri_v, piece, keep, np.random.default_rng(settings.seed))
            seen &= kept
            held = np.where(keep < 1, EXACT, FREE)
        if selected:
            carved = np.isin(src.tri_o, list(selected))
            seen[carved] = (carved_keep | retained)[carved]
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
        points, shown = shown_at_floors(plan, rest_rows, points, tri_v, tri_m, src.tri_o, held, seen, copy_objects)
        step["triangles_out"] = len(shown[0])
    if windows:
        # Shared meshes can draw even a culled copy. Credit only the absent ones to the cuts.
        absent = np.setdiff1d(windows.fully_claimed, shown[2])
        hidden = absent[np.isin(absent, list(visibility_culled))]
        drawn_elsewhere = np.union1d(drawn_elsewhere, hidden)
        for rectangle in windows.cards:
            rectangle.swallowed = np.intersect1d(rectangle.objects, drawn_elsewhere).tolist()
        if settings.simplify:
            lost = np.setdiff1d(absent, np.union1d(drawn_elsewhere, copy_objects))
            if len(lost):
                names = ', '.join(src.object_names[obj] for obj in lost)
                raise SettingsError(f"source parts emitted zero triangles: {names}")
    drawn_elsewhere = np.union1d(drawn_elsewhere, curve_owners)
    return SimpleNamespace(src=src, light_src=light_src, occluder=occluder, selected=selected, curve_parts=curve_parts,
                           drawn_elsewhere=drawn_elsewhere, copy_objects=copy_objects, visibility_culled=visibility_culled,
                           points=points, shown=shown, visible_rows=visible_rows, bars=bars,
                           aggregates=aggregates, light_key=light_key)


def window_grilles_left(src, settings, units, dropped, bar_views, query):
    """Mark opaque units eligible for a window cut. Only the cut decides which units leave bar selection."""
    opaque = [unit for unit in units if not dropped[unit.triangles].any()]
    # Without a fit there are no probe faces to measure the shift in.
    if not opaque or settings.fit is None:
        return units
    views, side = bar_views()
    flush = flush_units(src, opaque, [*views.training, *views.held_out], views.face_lens, side, query())
    left = {id(unit) for unit, on in zip(opaque, flush) if on}
    return [replace(unit, flush=True) if id(unit) in left else unit for unit in units]


def select_source(job, scene, src, cut, *, carve, recorder=NULL_RECORDER, copy_names=None, windows=None,
                  unique=None, reuse=None):
    """Select replacements against the full source, retaining any geometry prepared for fallback decisions."""
    settings = job.settings
    src, copy_objects = unique if unique is not None else unique_source(src, settings, recorder)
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

    reserved = None
    if windows:
        from r3d.cards.openings.ornaments import cut_wall

        separate = np.zeros(len(src.tri_v), bool)
        for unit in window_grilles_left(src, settings, units, dropped, bar_views, query):
            if unit.is_row and not unit.flush:
                separate[unit.triangles] = True
            separate[list(unit.rail)] = True
        windows.mesh = cut_wall(kept, windows.cards, sections=reuse.sections, separate=separate[keep])
        windows.kept = np.zeros(len(src.tri_v), bool)
        windows.kept[windows.source_rows] = True
        windows.rows = np.unique(np.concatenate([windows.source_rows[card.touched] for card in windows.cards]))
        reserved = np.zeros(len(src.tri_v), bool)
        reserved[windows.rows] = True
        windows.fully_claimed = np.setdiff1d(src.tri_o[reserved], src.tri_o[~reserved])
        # A card match names the whole unit. Leave any uncut remainder for geometry and curves.
        units = [replace(unit, flush=True) if reserved[unit.triangles].any() else unit for unit in units]

    def ownership():
        result = StandInOwnership(len(src.tri_v))
        if windows:
            result.claim(windows.rows, "opening")
            result.windows.update(windows.rows.tolist())
        return result

    plan = SimpleNamespace(source=src, copy_objects=copy_objects, kept=kept, keep=keep,
                           rows=np.arange(len(src.tri_v))[keep], selected=selected, cut=cut,
                           dropped=dropped, units=units, ownership=ownership(), windows=windows, reuse=reuse,
                           returned=np.zeros(len(src.tri_v), bool), meshes=[], bar_views=bar_views,
                           masked_objects=np.setdiff1d(src.tri_o, kept.tri_o), accepted=[], reports=None, rest=None)
    if settings.cards is None:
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
            if 'rails' in shape:
                for copy, _ in zip(group.units.values(), shape['rails'], strict=True):
                    target.ownership.claim(np.asarray(copy.unit.rail), f"curve {label}", curve=True)

    claimed = 0

    def thinning(accepted):
        # The thinning decision needs the provisional rest before fallback groups can be priced.
        nonlocal claimed
        claim(plan, accepted)
        claimed = len(accepted)
        plan.rest = rest_geometry(job, scene, src, plan, carve=carve, recorder=recorder)
        return plan.rest.aggregates

    def restore(target):
        # A returned card can invalidate both provisional curve claims and the visibility of the rest.
        target.rest = None
        target.ownership = ownership()
        if np.any(target.returned & dropped):
            target.dropped = dropped & ~target.returned
            target.keep = keep | (target.returned & dropped)
            target.rows = np.flatnonzero(target.keep)
            target.kept = with_triangles(src, src.tri_v[target.keep], src.tri_t[target.keep], src.tri_m[target.keep],
                                          tri_o=src.tri_o[target.keep])
            target.masked_objects = np.setdiff1d(src.tri_o, target.kept.tri_o)

    def allocations(accepted, rejected, offsets, held):
        from r3d.mesh_import import allocated_geometry

        trial = copy(plan)
        trial.accepted = accepted
        trial.returned = rejected
        trial.meshes = held
        restore(trial)
        claim(trial, accepted)
        measured = copy(job)
        measured.renderer = copy(job.renderer)
        variant = measured.renderer.variant = copy(job.renderer.variant)
        # The entire sweep shares visible rows, thinning and the fixed card bill.
        trial.rest = rest_geometry(measured, scene, src, trial, carve=carve, recorder=NULL_RECORDER)
        floor_share = None
        for extra in offsets:
            variant.triangles = job.renderer.variant.triangles + extra
            if getattr(variant, 'ceiling', None) is not None:
                variant.ceiling = job.renderer.variant.ceiling + extra
            # Missing-object floors claim rows during each allocation.
            selection = copy(trial)
            selection.ownership = deepcopy(trial.ownership)
            try:
                geometry = allocated_geometry(measured, scene, src, selection, carve, measure=True, floor_share=floor_share)
            except BudgetError as error:
                if not extra:
                    raise
                log(f"cards: sweep budget {variant.triangles} infeasible: {error}")
                continue
            floor_share = geometry.mesh_report.get('floor_share')
            yield geometry
            del geometry

    masked = []

    def price(accepted, rows, keep):
        nonlocal masked
        if windows and plan.rest is None:
            thinning(accepted)
        bounce = path_light_for(src, job, scene) if job.bake else None
        shared = getattr(reuse, 'pricing', None)
        # A cut can expose the first eligible group. Only the uncut pass can set a common rate.
        if windows and not shared:
            shared = None
        pricing = fidelity.CardPricing(src, settings, scene, query(), job, bounce, bar_views()[0],
                                       job.renderer.variant.triangles, shared)
        # A rejected pricing trial can overwrite the cards shared with the provisional rest.
        if windows:
            swallowed = [card.swallowed for card in windows.cards]
        rate, scores, plan.meshes, masked = fidelity.score_groups(pricing, accepted, rows, keep, allocations)
        if windows:
            for card, owners in zip(windows.cards, swallowed, strict=True):
                card.swallowed = owners
        return rate, scores

    plan.accepted, plan.reports = card_emit.carded(
        src, settings, scene, selected, get_query=query, budget=job.renderer.variant.triangles, units=units,
        thinning=thinning if settings.simplify else None, returned=plan.returned, recorder=recorder,
        price=price if settings.simplify else None, window_rows=reserved)
    for group, _, _ in masked:
        for member in group.units.values():
            plan.returned[member.unit.triangles] = False
    plan.accepted.extend(masked)
    if plan.returned.any() or masked or any('rails' in shape for _, shape, _ in plan.accepted):
        restore(plan)
        claimed = 0
    claim(plan, plan.accepted[claimed:])
    if copy_names is not None:
        for group, shape, _ in plan.accepted:
            for copies in group.placed().prototypes().values():
                mesh_bundle.prototype_rows(job, src, shape, copies, copy_names=copy_names)
    return plan
