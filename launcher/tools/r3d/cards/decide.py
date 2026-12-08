"""Select cut-out materials by alpha cut, then accept cards by coverage and silhouette."""

from dataclasses import dataclass, replace

import numpy as np

from r3d.cards import (CARD_COVERED_MIN, CARD_MATCH_OBJECTS, CARD_RING_SILHOUETTE_MIN, CARD_SEE_THROUGH_MIN,
                       CARD_SILHOUETTE_MIN, CARD_SPILL_MAX)
from r3d.import_settings import SettingsError
from r3d.cards.choose import material_samples
from r3d.geometry import grouped_indices
from r3d.obj import alpha_tested
from r3d.objects.budget import prototype_groups
from r3d.objects.instances import Instance, match_instances, source_objects


@dataclass(frozen=True)
class CardGroup:
    material: int
    share: float | None
    copies: tuple[Instance, ...]
    triangles: np.ndarray
    repeat: bool = False  # one uncarved shape's copies; rejected, every copy's triangles join the world group
    world: bool = False   # uncarved objects carded together in world space

    @classmethod
    def in_world(cls, src, material, share, ids) -> "CardGroup":
        """One card set in world space for triangles `ids`, drawn once."""
        identity = Instance(str(src.tri_o[ids[0]]), np.eye(3), np.zeros(3), False, 0.0)
        return cls(material, share, (identity,), ids, world=True)

    def keeping(self, objects) -> "CardGroup":
        """A group with only the copies belonging to the selected source object IDs."""
        return replace(self, copies=tuple(copy for copy in self.copies if int(copy.object_name) in objects))


def see_through_share(src, ids, keep_alpha, seed):
    """The share of surface samples on triangles `ids` that the alpha test cuts: leaves cut tight around each
    triangle count as see-through, though no triangle's mean alpha is under keep_alpha."""
    _, _, (_, _, _, opaque, _) = material_samples(src, ids, keep_alpha, seed)
    return float(1 - opaque.mean()) if len(opaque) else 0.0


def candidates(src, settings, rules) -> list[CardGroup]:
    """Eligible cut-out materials, with carved and uncarved objects matched separately."""
    cards = settings.cards
    unknown = sorted((set(cards.never) | set(cards.always)) - set(src.names))
    if unknown:
        raise SettingsError(f"geometry.cards names materials the source lacks: {', '.join(unknown)}")
    tested = alpha_tested(src.textures)
    out = []
    for material, name in enumerate(src.names):
        ids = np.flatnonzero(src.tri_m == material)
        if name in cards.never or not len(ids):
            continue
        share = None
        if name not in cards.always:
            if not tested[material]:
                continue
            share = see_through_share(src, ids, settings.alpha_keep, settings.seed)
            if share < CARD_SEE_THROUGH_MIN:
                continue
        carved = np.isin(src.tri_o[ids], list(rules))
        out.extend(shape_groups(src, material, share, ids[carved], keep_single=True))
        out.extend(shape_groups(src, material, share, ids[~carved], keep_single=False))
    return out


def shape_groups(src, material, share, ids, *, keep_single):
    """One group per rigid shape of `ids`' objects, drawn by each of its copies. Unless `keep_single`, objects
    whose shape has no other copy stay together in one identity group, as one card set in world space."""
    if not len(ids):
        return []
    owners = src.tri_o[ids]
    if not keep_single and len(np.unique(owners)) == 1:
        return [CardGroup.in_world(src, material, share, ids)]
    by_object = grouped_indices(owners)
    names = [str(i) for i in range(len(src.object_names))]
    groups, single = [], []
    for shape in match_instances(source_objects(src.p, src.tri_v[ids], src.tri_m[ids], owners, names)):
        first = int(shape.instances[0].object_name)
        if keep_single or len(shape.instances) > 1:
            groups.append(CardGroup(material, share, shape.instances, ids[by_object[first]],
                                    repeat=not keep_single))
        else:
            single.append(ids[by_object[first]])
    if single:
        groups.append(CardGroup.in_world(src, material, share, np.sort(np.concatenate(single))))
    return groups


def coverage_passes(covered):
    """Whether the baked masks cover the required share of the seen opaque area."""
    return covered >= CARD_COVERED_MIN


def slab_passes(report):
    """Whether the baked masks cover enough source area without hiding too much background."""
    return coverage_passes(report['covered']) and report['spill'] <= CARD_SPILL_MAX


def covered_objects(object_coverage):
    """Source objects whose own opaque samples pass the coverage gate."""
    return [obj for obj, covered in object_coverage.items() if coverage_passes(covered)]


def replaced_triangles(src, matches):
    """Source triangles for the card matches, resolving material and object names on this source. A match without a
    material takes every triangle of its objects."""
    def index(names, name, kind):
        if name not in names:
            raise SettingsError(f"card match names {kind} {name} the source lacks")
        return names.index(name)

    replaced = np.zeros(len(src.tri_m), bool)
    for match in matches:
        rows = (src.tri_m == index(src.names, match['material'], "material") if 'material' in match
                else np.ones(len(src.tri_m), bool))
        if CARD_MATCH_OBJECTS in match:
            objects = [index(src.object_names, name, "object") for name in match[CARD_MATCH_OBJECTS]]
            if any(src.object_names.count(name) != 1 for name in match[CARD_MATCH_OBJECTS]):
                raise SettingsError(f"duplicate source object names in card match {match!r}")
            rows &= np.isin(src.tri_o, objects)
        replaced |= rows
    return replaced


def fit_passes(report):
    """Whether the masks meet coverage, spill and silhouette thresholds."""
    return slab_passes(report) and volume_passes(report['silhouette'], report.get('ring_iou'))


def volume_passes(silhouette, ring_iou):
    """Whether the training and available ring silhouettes meet their thresholds."""
    return (silhouette is not None and silhouette >= CARD_SILHOUETTE_MIN
            and (ring_iou is None or ring_iou >= CARD_RING_SILHOUETTE_MIN))


def carded(src, settings, rules, make):
    """Accepted (group, shape, report) rows and one report per candidate material. A rejected repeat's triangles
    join its material's world group, which comes after the material's repeats, or make one of their own."""
    accepted, by_material, folded = [], {}, {}
    queue = candidates(src, settings, rules)
    while queue or folded:
        group = queue.pop(0) if queue else None
        if group is None:
            material, (parts, share) = folded.popitem()
            group = CardGroup.in_world(src, material, share, np.sort(np.concatenate(parts)))
        elif group.world and group.material in folded:
            parts, _ = folded.pop(group.material)
            group = CardGroup.in_world(src, group.material, group.share,
                                       np.sort(np.concatenate([*parts, group.triangles])))
        shape, report = make(group)
        forced = group.share is None
        passed = shape is not None and fit_passes(report)
        if group.repeat and not passed:
            objects = [int(copy.object_name) for copy in group.copies]
            every_copy = np.flatnonzero((src.tri_m == group.material) & np.isin(src.tri_o, objects))
            folded.setdefault(group.material, ([], group.share))[0].append(every_copy)
            continue
        prototypes = 0
        if passed:
            if len(group.copies) > 1:
                group = group.keeping(report['objects_kept'])
            # MASK1 cards use the same sidedness for every placement.
            lit = None, None, shape['tris'], shape['labels']
            prototypes = len(prototype_groups({'copies': [(copy, lit) for copy in group.copies]}, (group.material,)))
        report = dict(report, see_through=group.share, forced=forced, accepted=passed,
                      objects_kept=report.get('objects_kept', []) if passed else [],
                      match=shape['rule']['match'] if passed else None,
                      copies=len(group.copies) if passed else 0,
                      drawn=report.get('triangles', 0) * len(group.copies) if passed else 0)
        for key in ('triangles', 'pages', 'texture_bytes'):
            report[key] = report.get(key, 0) * prototypes
        if 'opaque_area' in report:
            report['opaque_area'] *= len(group.copies)
        by_material.setdefault(src.names[group.material], []).append(report)
        if passed:
            accepted.append((group, shape, report))
    return accepted, {name: material_report(rows) for name, rows in by_material.items()}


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
