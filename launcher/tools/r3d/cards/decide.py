"""Select card materials and planar units, then accept cards by coverage, silhouette and cost."""

from dataclasses import dataclass, replace

import numpy as np

from r3d import log
from r3d.cards import (CARD_COVERED_MIN, CARD_FALLBACK_SHARE, CARD_MATCH_EXCLUDE_UNITS, CARD_MATCH_OBJECTS,
                       CARD_MATCH_UNIT, CARD_RING_SILHOUETTE_MIN, CARD_SEE_THROUGH_MIN,
                       CARD_SILHOUETTE_MIN, CARD_SPILL_MAX, CLUMP_SILHOUETTE_MIN, CLUMP_SPILL_MAX)
from r3d.import_settings import SettingsError, seal_camera
from r3d.cards import clumps
from r3d.cards.bake import QUAD_TRIANGLES
from r3d.cards.choose import material_samples, side_splits
from r3d.cards.floor_saving import group_savings
from r3d.cards.pages import PAGE_MASK_SIDE
from r3d.cards.units import ThinUnit, find_units
from r3d.geometry import grouped_indices
from r3d.light import alpha_visible_materials, triangle_mask
from r3d.obj import alpha_tested
from r3d.worker_pool import NULL_RECORDER
from r3d.objects.allocate import FLOOR_SHARE
from r3d.objects.budget import prototype_groups
from r3d.objects.carve import FREE_REPEAT, MIN_COPIES, repeat_contacts
from r3d.objects.instances import Instance, match_instances, source_objects


@dataclass(frozen=True)
class UnitCopy:
    owner: int
    ordinal: int
    unit: ThinUnit


@dataclass(frozen=True)
class CardGroup:
    material: int
    share: float | None
    copies: tuple[Instance, ...]
    triangles: np.ndarray
    unit: ThinUnit | None = None
    units: dict[int, UnitCopy] | None = None
    excluded: tuple[UnitCopy, ...] = ()
    clump: bool = False

    def owner(self, copy):
        index = int(copy.object_name)
        return index if self.units is None else self.units[index].owner

    def keeping(self, objects) -> "CardGroup":
        """A group with only the copies belonging to the selected source object IDs."""
        return replace(self, copies=tuple(copy for copy in self.copies if int(copy.object_name) in objects))

    def placed(self) -> "CardGroup":
        """Bundle placements use source object IDs in place of unit indices."""
        if self.unit is None:
            return self
        copies = tuple(replace(copy, object_name=str(self.owner(copy))) for copy in self.copies)
        return replace(self, copies=copies, units=None)

    def prototypes(self):
        # MASK1 cards use the same sidedness for every placement.
        lit = None, None, None, (self.material,)
        return prototype_groups({'copies': [(copy, lit) for copy in self.copies]}, (self.material,))


def see_through_share(src, ids, keep_alpha, seed):
    """The share of surface samples on triangles `ids` that the alpha test cuts: leaves cut tight around each
    triangle count as see-through, though no triangle's mean alpha is under keep_alpha."""
    _, _, (_, _, _, opaque, _) = material_samples(src, ids, keep_alpha, seed)
    return float(1 - opaque.mean()) if len(opaque) else 0.0


def alpha_dropped(src, keep_alpha):
    """Source rows removed by the alpha test alone, independent of degeneracy."""
    if keep_alpha is None or not alpha_tested(src.textures).any():
        return np.zeros(len(src.tri_v), bool)
    _, opaque = triangle_mask(src.p, src.uv, src.tri_v, src.tri_t, src.tri_m, src.textures, keep_alpha)
    return ~opaque


def source_units(src, keep_alpha, *, dropped=None, owned=None):
    if dropped is None:
        dropped = alpha_dropped(src, keep_alpha)
    visible = alpha_visible_materials(src.textures, keep_alpha)
    units = find_units(src.p, src.tri_v, src.tri_o, dropped, tested=alpha_tested(src.textures)[src.tri_m],
                       owned=owned, names=getattr(src, 'object_names', None))
    return [unit for unit in units
            if visible[src.tri_m[unit.triangles]].any()]


def unit_copies(src, units):
    """Index units by their order within each source object."""
    next_index = {}
    for unit in units:
        owner = int(src.tri_o[unit.triangles[0]])
        ordinal = next_index.get(owner, 0)
        next_index[owner] = ordinal + 1
        yield UnitCopy(owner, ordinal, unit)


def barred_triangles(src, units):
    """Source rows belonging to the supplied barred units."""
    reserved = np.zeros(len(src.tri_m), bool)
    for unit in units:
        if unit.is_row and not unit.flush:
            reserved[unit.triangles] = True
    return reserved


def check_masked_parts(src, settings, scene, units, masked_objects, claimed, *, dropped=None):
    """Require a claim for fully masked objects and return visible alpha losses for part floors."""
    if not units:
        return
    if dropped is None:
        dropped = alpha_dropped(src, settings.alpha_keep)
    masked = set(masked_objects)
    if masked:
        masked.difference_update(np.unique(src.tri_o[claimed]))
    unclaimed = dropped & ~claimed
    missing = []
    for unit in units:
        rows = unit.triangles[unclaimed[unit.triangles]]
        if len(rows):
            missing.append(rows)
    if not missing:
        return
    camera = seal_camera(scene)
    if camera is not None:
        from r3d.light import AlphaTest
        from r3d.views.probes import seen_triangles

        double = np.array([name in settings.double_sided for name in src.names])[src.tri_m]
        for rows in missing:
            double[rows] = True
        seen = seen_triangles(src.p, src.tri_v, double, camera, hit_filter=AlphaTest(src, settings.alpha_keep))
        missing = [rows for rows in missing if seen[rows].any()]
    required, losses = [], {}
    for rows in missing:
        owner = src.tri_o[rows[0]]
        if owner in masked:
            required.append(src.object_names[owner])
        else:
            materials, counts = np.unique(src.tri_m[rows], return_counts=True)
            for material, count in zip(materials, counts):
                parts, triangles = losses.get(material, (0, 0))
                losses[material] = parts + 1, triangles + count
    for material, (parts, triangles) in losses.items():
        log(f"cards: {src.names[material]}: dropped visible masked parts={parts}, triangles={triangles}")
    if required:
        names = ', '.join(dict.fromkeys(required))
        raise SettingsError(f"source objects emitted zero triangles: {names}")
    if missing:
        return np.concatenate(missing)


def card_instances(src, rows, owners, names):
    """Rigid copies that can share one card: an alpha-tested texture must lie the same way, to a mask texel."""
    objects = source_objects(src.p, src.tri_v[rows], src.tri_m[rows], owners, names)
    tested = alpha_tested(src.textures)
    objects = [replace(obj, corner_uvs=src.uv[src.tri_t[rows[mine]]]) if tested[obj.materials].any() else obj
               for obj, mine in zip(objects, grouped_indices(owners).values(), strict=True)]
    return match_instances(objects, texture_tolerance=1 / PAGE_MASK_SIDE)


def unit_candidates(src, indexed) -> list[CardGroup]:
    """Match only the eligible units, keeping their full-source indices and object ordinals."""
    if not indexed:
        return []
    rows = np.concatenate([copy.unit.triangles for copy in indexed.values()])
    owners = np.repeat(np.arange(len(indexed)), [len(copy.unit.triangles) for copy in indexed.values()])
    groups = []
    for shape in card_instances(src, rows, owners, list(map(str, indexed))):
        copies = {int(copy.object_name): indexed[int(copy.object_name)] for copy in shape.instances}
        unit = next(iter(copies.values())).unit
        material = int(src.tri_m[unit.triangles[0]])
        groups.append(CardGroup(material, None, shape.instances, unit.triangles, unit, copies))
    return groups


def candidate_materials(src, settings, reserved=(), claimed=None):
    """Material rows eligible for cards after accepted bars and, in the mask `claimed`, clumps have claimed theirs."""
    cards = settings.cards
    unknown = sorted((set(cards.never) | set(cards.always)) - set(src.names))
    if unknown:
        raise SettingsError(f"geometry.cards names materials the source lacks: {', '.join(unknown)}")
    owned = barred_triangles(src, (copy.unit for copy in reserved))
    if claimed is not None:
        owned |= claimed
    tested = alpha_tested(src.textures)
    for material, name in enumerate(src.names):
        faces = src.tri_m == material
        ids = np.flatnonzero(faces & ~owned)
        if name in cards.never or not len(ids):
            continue
        share = None
        if name not in cards.always:
            if not tested[material]:
                continue
            share = see_through_share(src, ids, settings.alpha_keep, settings.seed)
            if share < CARD_SEE_THROUGH_MIN:
                continue
        excluded = tuple(copy for copy in reserved if faces[copy.unit.triangles].any())
        yield material, share, ids, excluded


def card_rows(src, settings, units):
    """The mask of the triangles a material's cards may replace, whether or not the bars of `units` take theirs first."""
    rows = np.zeros(len(src.tri_v), bool)
    if settings.cards is not None:
        for reserved in ((), tuple(unit_copies(src, units))):
            for _, _, ids, _ in candidate_materials(src, settings, reserved):
                rows[ids] = True
        for owners in clumps.clump_rows(src, settings.cards).values():
            for ids in owners.values():
                rows[ids] = True
    return rows


def promote_repeats(src, rules, materials, position_scale):
    """Add FREE_REPEAT to `rules` in place when at least MIN_COPIES untouched copies of a whole
    object share a candidate cutout. The rule stays if the material returns to geometry. Touching
    copies stay uncarved; their cutouts can still share cards within the uncarved partition."""
    tested = alpha_tested(src.textures)
    candidates = {}
    for material, _, ids, _ in materials:
        if tested[material]:
            for owner in np.unique(src.tri_o[ids]):
                if owner not in rules:
                    candidates.setdefault(owner, set()).add(material)
    if not candidates:
        return
    groups, touched = repeat_contacts(src.p, src.tri_v, src.tri_m, src.tri_o, src.object_names, rules, position_scale)
    for group in groups:
        owners = [obj for obj in group if obj not in touched]
        if len(owners) < MIN_COPIES:
            continue
        eligible = set().union(*(candidates[obj] for obj in owners if obj in candidates))
        if not eligible:
            continue
        rules.update(dict.fromkeys(owners, FREE_REPEAT))
        names = ', '.join(src.object_names[obj] for obj in owners)
        labels = ', '.join(src.names[m] for m in sorted(eligible))
        log(f"cards: free repeat copies={len(owners)} owners={names} materials={labels}")


def candidates(src, settings, rules, *, reserved=(), claimed=None, position_scale=None) -> list[CardGroup]:
    """Match carved and uncarved objects separately."""
    materials = list(candidate_materials(src, settings, reserved, claimed))
    if position_scale is not None:
        promote_repeats(src, rules, materials, position_scale)
    out = []
    for material, share, ids, excluded in materials:
        owners = src.tri_o[ids]
        carved = np.isin(owners, list(rules))
        if carved.any():
            names = [str(i) for i in range(len(src.object_names))]
            for partition in (ids[carved], ids[~carved]):
                partition_owners = src.tri_o[partition]
                by_object = grouped_indices(partition_owners)
                for shape in card_instances(src, partition, partition_owners, names):
                    first = int(shape.instances[0].object_name)
                    out.append(CardGroup(material, share, shape.instances, partition[by_object[first]], excluded=excluded))
        else:
            identity = Instance(str(owners[0]), np.eye(3), np.zeros(3), False, 0.0)
            out.append(CardGroup(material, share, (identity,), ids, excluded=excluded))
    return out


def coverage_passes(covered):
    """Whether the baked masks cover the required share of the seen opaque area."""
    return covered >= CARD_COVERED_MIN


def slab_passes(report):
    """Whether the baked masks cover enough source area without hiding too much background."""
    return coverage_passes(report['covered']) and report['spill'] <= (
        CLUMP_SPILL_MAX if report.get('clump') else CARD_SPILL_MAX)


def covered_objects(object_coverage):
    """Source objects whose own opaque samples pass the coverage gate."""
    return [obj for obj, covered in object_coverage.items() if coverage_passes(covered)]


def matched_triangles(src, matches, *, keep_alpha=None, units=None):
    """Resolve each card match independently as a source triangle mask."""
    def index(names, name, kind):
        if name not in names:
            raise SettingsError(f"card match names {kind} {name} the source lacks")
        return names.index(name)

    unit_rows = barred = None
    for match in matches:
        include = CARD_MATCH_UNIT in match
        if include:
            rows = np.zeros(len(src.tri_m), bool)
        else:
            rows = (src.tri_m == index(src.names, match['material'], "material") if 'material' in match
                    else np.ones(len(src.tri_m), bool))
            if CARD_MATCH_OBJECTS in match:
                objects = [index(src.object_names, name, "object") for name in match[CARD_MATCH_OBJECTS]]
                if any(src.object_names.count(name) != 1 for name in match[CARD_MATCH_OBJECTS]):
                    raise SettingsError(f"duplicate source object names in card match {match!r}")
                rows &= np.isin(src.tri_o, objects)
        named = match.get(CARD_MATCH_UNIT if include else CARD_MATCH_EXCLUDE_UNITS)
        if named and units is None:
            units = source_units(src, keep_alpha)
        if named is True:
            if barred is None:
                barred = barred_triangles(src, units)
            rows[barred] = False
        elif named:
            if unit_rows is None:
                unit_rows = {(src.object_names[copy.owner], copy.ordinal): copy.unit
                             for copy in unit_copies(src, units)}
            for i, (name, ordinal) in enumerate(named):
                if src.object_names.count(name) != 1 or (name, ordinal) not in unit_rows:
                    raise SettingsError(f"card match names unknown or ambiguous unit {name}[{ordinal}]")
                member = unit_rows[name, ordinal]
                rows[member.triangles] = include
                if include and 'plane_rows' in match:
                    rows[member.triangles[match['plane_rows'][i]]] = False
        yield rows


def replaced_triangles(src, matches, *, keep_alpha=None, units=None):
    """Union the card matches for camera-ray filtering."""
    replaced = np.zeros(len(src.tri_m), bool)
    for rows in matched_triangles(src, matches, keep_alpha=keep_alpha, units=units):
        replaced |= rows
    return replaced


def fit_passes(report):
    """Whether the masks meet coverage, spill and silhouette thresholds."""
    least = CLUMP_SILHOUETTE_MIN if report.get('clump') else CARD_SILHOUETTE_MIN
    return slab_passes(report) and volume_passes(report['silhouette'], report.get('ring_iou'), least)


def volume_passes(silhouette, ring_iou, least=CARD_SILHOUETTE_MIN):
    """Whether the training and available ring silhouettes meet their thresholds."""
    return (silhouette is not None and silhouette >= least
            and (ring_iou is None or ring_iou >= CARD_RING_SILHOUETTE_MIN))


def unit_triangle_cap(unit, budget, source_total):
    cap = len(unit.triangles)
    if budget is not None:
        cap = round(cap * budget / source_total)
    if not unit.is_row:
        cap = min(cap, len(unit.triangles))
    width, height = 2 * unit.extents[:2]
    return max(len(QUAD_TRIANGLES) * side_splits(width) * side_splits(height), cap)


def fills_openings(group, dropped):
    """Whether geometry could only draw a masked group solid: a unit's quad alone comes back with its own cutout."""
    if group.unit is not None and (group.unit.is_row or len(group.triangles) == len(QUAD_TRIANGLES)):
        return False
    return bool(dropped[group.triangles].any())


def price_cards(src, accepted, units, returned, lost=None, dropped=None):
    """Keep the groups whose cards draw fewer triangles than the geometry floor they free, in fit order. Geometry wins
    ties, but a masked group that `fills_openings` over the alpha-cut rows `dropped` keeps its cards. The list `lost`
    gets the (group, shape, report, rows) of each group that goes back."""
    if not accepted:
        return []
    matches = (report['match'] for _, _, report in accepted)
    rows = [np.flatnonzero(mask) for mask in matched_triangles(src, matches, units=units)]
    costs = [report['drawn'] for _, _, report in accepted]
    prices, keep = group_savings(src, rows, costs)
    if dropped is not None:
        keep = [kept or fills_openings(group, dropped) for kept, (group, _, _) in zip(keep, accepted, strict=True)]
    savings = prices[:, 0]
    for i in sorted(range(len(accepted)), key=lambda i: savings[i] - costs[i]):
        group, shape, report = accepted[i]
        material = src.names[group.material]
        name = report.get('group', material)
        objects = len(np.unique(src.tri_o[rows[i]]))
        log(f"cards: group {name} material {material} objects {objects} drawn {costs[i]} saves {savings[i]}"
            f" (at {FLOOR_SHARE}: {prices[i, 1]}) -> {'card' if keep[i] else 'geometry'}")
        if not keep[i]:
            if returned is not None:
                returned[rows[i]] = True
            if lost is not None:
                lost.append((group, shape, report, rows[i]))
            report.update(accepted=False, match=None, objects_kept=[],
                          copies=0, drawn=0, triangles=0, pages=0, texture_bytes=0)
    kept = [row for row in accepted if row[2]['accepted']]
    after = sum(report['drawn'] for _, _, report in kept)
    log(f"cards: groups kept={len(kept)} returned to geometry={len(accepted) - len(kept)} "
        f"drawn card triangles={sum(costs)} -> {after}")
    return kept


def carded(src, settings, rules, make, *, budget=None, units=None, thinning=None, returned=None, taken=None,
           lost=None, recorder=NULL_RECORDER, position_scale=None):
    """Accepted rows and material reports, leaving the triangles in the mask `taken` alone. Mark floor rejections in the
    optional full-source mask `returned`. The list
    `lost` gets what `price_cards` puts there and, with no shape, each flat unit whose card is refused."""
    accepted, by_material, pending = [], {}, []
    if budget is None:
        variants = getattr(settings, 'variants', ())
        budget = variants[0].triangles if len(variants) == 1 else None

    def consider(group):
        shape, report = make(group)
        passed = shape is not None and fit_passes(report)
        if group.unit is not None:
            cap = unit_triangle_cap(group.unit, budget, len(src.tri_v))
            candidate_triangles = report['triangles'] if shape is None else len(shape['tris'])
            rejection = None if passed else 'coverage, spill or silhouette'
            # A fit stopped at the cap has no shape and no scores.
            if (passed or shape is None) and candidate_triangles > cap:
                passed, rejection = False, 'triangle cap'
            report = dict(report, kind='unit', triangle_cap=cap, candidate_triangles=candidate_triangles,
                          rejection=rejection)
            if passed and not group.unit.is_row and budget is not None:
                drawn = candidate_triangles * len(group.copies)
                pending.append((report['seen_area'] / drawn, drawn, group, shape, report))
                return
        record(group, shape if passed else None, report)

    def record(group, shape, report):
        forced = group.share is None and group.unit is None
        passed = shape is not None
        prototypes = 0
        if passed:
            if group.unit is None and len(group.copies) > 1:
                group = group.keeping(report['objects_kept'])
            prototypes = len(group.prototypes())
        report = dict(report, see_through=group.share, forced=forced, accepted=passed,
                      objects_kept=report.get('objects_kept', []) if passed else [],
                      match=shape['rule']['match'] if passed else None,
                      copies=len(group.copies) if passed else 0,
                      drawn=len(shape['tris']) * len(group.copies) if passed else 0)
        for key in ('triangles', 'pages', 'texture_bytes'):
            report[key] = report.get(key, 0) * prototypes
        if 'opaque_area' in report:
            report['opaque_area'] *= len(group.copies)
        by_material.setdefault(src.names[group.material], []).append(report)
        if passed:
            accepted.append((group, shape, report))
        elif lost is not None and group.unit is not None and not group.unit.is_row:
            lost.append((group, None, report, np.concatenate([copy.unit.triangles for copy in group.units.values()])))
        return report

    fallback = {}
    with recorder.step("cards", 0, summed=True):
        units = source_units(src, settings.alpha_keep) if units is None else units
        copies = list(unit_copies(src, units))
        for copy in copies:
            log(f"cards: unit {src.object_names[copy.owner]}[{copy.ordinal}]: "
                f"bars={copy.unit.bars} planar={copy.unit.planar}")
        for group in clumps.groups(src, settings.cards, taken):
            consider(group)
        clumped = replaced_triangles(src, [shape['rule']['match'] for _, shape, _ in accepted], units=units)
        if taken is not None:
            clumped |= taken
        barred = {i: copy for i, copy in enumerate(copies)
                  if copy.unit.is_row and not copy.unit.flush and not clumped[copy.unit.triangles].any()}
        for group in unit_candidates(src, barred):
            consider(group)
        reserved = [copy for group, _, _ in accepted if group.unit is not None for copy in group.units.values()]
        for group in candidates(src, settings, rules, reserved=reserved, claimed=clumped, position_scale=position_scale):
            consider(group)
        if any(not unit.is_row for unit in units):
            matches = (shape['rule']['match'] for group, shape, _ in accepted if group.unit is None)
            claimed = replaced_triangles(src, matches, units=units)
            fallback = {i: copy for i, copy in enumerate(copies)
                        if not copy.unit.is_row and not copy.unit.flush and not claimed[copy.unit.triangles].any()}
    aggregates = thinning(accepted) if fallback and thinning is not None else set()
    with recorder.step("cards", 0, summed=True) as step:
        skipped = [i for i, copy in fallback.items()
                   if any((copy.owner, material) in aggregates for material in src.tri_m[copy.unit.triangles])]
        triangles = 0
        for i in skipped:
            triangles += len(fallback.pop(i).unit.triangles)
        log(f"cards: fallback skips {len(skipped)} units ({triangles} source triangles) in thinned aggregates")
        for group in unit_candidates(src, fallback):
            consider(group)
        if budget is not None:
            share = int(budget * CARD_FALLBACK_SHARE)
            spent = 0
            ranked = []
            for _, drawn, group, shape, report in sorted(pending, key=lambda row: row[0], reverse=True):
                if spent + drawn <= share:
                    spent += drawn
                else:
                    shape = None
                ranked.append((group, record(group, shape, report)))
        priced = price_cards(src, accepted, units, returned, lost, alpha_dropped(src, settings.alpha_keep))
        if budget is not None:
            spent = sum(report['drawn'] for _, report in ranked)
            dropped = [group for group, report in ranked if not report['accepted']]
            source_triangles = sum(len(copy.unit.triangles) for group in dropped for copy in group.units.values())
            log(f"cards: fallback share={share} spent={spent} accepted={len(ranked) - len(dropped)} "
                f"dropped={len(dropped)} ({source_triangles} source triangles)")
        step["triangles_out"] = sum(report['drawn'] for _, _, report in priced)
    return priced, {name: material_report(rows) for name, rows in by_material.items()}


def material_report(rows):
    """Sum stored and drawn costs, and combine coverage by the area each group sampled."""
    if len(rows) == 1:
        return rows[0]
    totals = {key: sum(row[key] for row in rows) for key in ('triangles', 'pages', 'texture_bytes', 'copies', 'drawn')}
    for share, area in (('covered', 'seen_area'), ('covered_area', 'opaque_area')):
        total = sum(row[area] for row in rows)
        totals[share] = sum(row[share] * row[area] for row in rows) / total if total else 0.0
    measured = [row for row in rows if row['silhouette'] is not None]
    area = sum(row['opaque_area'] for row in measured)
    totals['silhouette'] = sum(row['silhouette'] * row['opaque_area'] for row in measured) / area if area else None
    totals['spill'] = max(row['spill'] for row in rows)
    totals['objects_kept'] = sorted({obj for row in rows for obj in row['objects_kept']})
    half_depths = [row['epsilon'] for row in rows if row['epsilon'] is not None]
    return dict(totals, see_through=rows[0]['see_through'], forced=rows[0]['forced'],
                accepted=any(row['accepted'] for row in rows), epsilon=max(half_depths, default=None),
                groups=rows)
