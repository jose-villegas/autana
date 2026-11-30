"""Select cut-out materials by alpha cut, then accept cards by coverage and silhouette."""

from dataclasses import dataclass

import numpy as np

from r3d.cards import (CARD_COVERED_MIN, CARD_RING_SILHOUETTE_MIN, CARD_SEE_THROUGH_MIN, CARD_SILHOUETTE_MIN,
                       HiddenCardSelector)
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
    per_object: bool = False

    def hidden_selectors(self, src) -> set[HiddenCardSelector]:
        """The material and source names the accepted shape hides."""
        material = src.names[self.material]
        if not self.per_object:
            return {(material, None)}
        return {(material, src.object_names[int(copy.object_name)]) for copy in self.copies}

    def triangle_ids(self, src):
        """Source triangles of all copies, in addition to the first copy's fitting triangles."""
        if len(self.copies) == 1:
            return self.triangles
        objects = [int(copy.object_name) for copy in self.copies]
        return np.flatnonzero((src.tri_m == self.material) & np.isin(src.tri_o, objects))


def see_through_share(src, ids, keep_alpha, seed):
    """The share of surface samples on triangles `ids` that the alpha test cuts: leaves cut tight around each
    triangle count as see-through, though no triangle's mean alpha is under keep_alpha."""
    _, _, (_, _, _, opaque) = material_samples(src, ids, keep_alpha, seed)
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
        owners = src.tri_o[ids]
        carved = np.isin(owners, list(rules))
        if carved.any():
            names = [str(i) for i in range(len(src.object_names))]
            for partition in (ids[carved], ids[~carved]):
                partition_owners = src.tri_o[partition]
                by_object = grouped_indices(partition_owners)
                objects = source_objects(src.p, src.tri_v[partition], src.tri_m[partition], partition_owners, names)
                for shape in match_instances(objects):
                    first = int(shape.instances[0].object_name)
                    out.append(CardGroup(material, share, shape.instances, partition[by_object[first]], per_object=True))
        else:
            identity = Instance(str(owners[0]), np.eye(3), np.zeros(3), False, 0.0)
            out.append(CardGroup(material, share, (identity,), ids))
    return out


def coverage_passes(covered):
    """Whether the baked masks cover the required share of the seen opaque area."""
    return covered >= CARD_COVERED_MIN


def fit_passes(covered, silhouette, ring_iou=None):
    """Whether the masks cover enough samples and match the training and visible ring silhouettes."""
    return coverage_passes(covered) and volume_passes(silhouette, ring_iou)


def volume_passes(silhouette, ring_iou):
    """Whether the training and available ring silhouettes meet their thresholds."""
    return (silhouette is not None and silhouette >= CARD_SILHOUETTE_MIN
            and (ring_iou is None or ring_iou >= CARD_RING_SILHOUETTE_MIN))


def carded(src, settings, rules, make):
    """Accepted (group, shape, report) rows and one report per candidate material."""
    accepted, by_material = [], {}
    for group in candidates(src, settings, rules):
        shape, report = make(group)
        forced = group.share is None
        passed = shape is not None and fit_passes(report['covered'], report['silhouette'], report.get('ring_iou'))
        prototypes = 0
        if passed:
            # MASK1 cards use the same sidedness for every placement.
            lit = None, None, shape['tris'], shape['labels']
            prototypes = len(prototype_groups({'copies': [(copy, lit) for copy in group.copies]}, (group.material,)))
        report = dict(report, see_through=group.share, forced=forced, accepted=passed,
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
    half_depths = [row['epsilon'] for row in rows if row['epsilon'] is not None]
    return dict(totals, see_through=rows[0]['see_through'], forced=rows[0]['forced'],
                accepted=any(row['accepted'] for row in rows), epsilon=max(half_depths, default=None),
                groups=rows)
