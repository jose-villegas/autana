"""Select cut-out materials by their alpha-cut surface samples and their baked cards' opaque-area coverage."""

from dataclasses import dataclass

import numpy as np

from r3d.cards import CARD_COVERED_MIN, CARD_SEE_THROUGH_MIN
from r3d.import_settings import SettingsError, match_meshes
from r3d.cards.choose import material_samples
from r3d.geometry import grouped_indices
from r3d.obj import alpha_tested
from r3d.objects.instances import Instance, match_instances, source_objects


@dataclass(frozen=True)
class CardGroup:
    material: int
    share: float | None
    copies: tuple[Instance, ...]
    triangles: np.ndarray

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


def candidates(src, settings) -> list[CardGroup]:
    """Eligible cut-out materials, split into rigid shapes when their objects are carved."""
    cards = settings.cards
    unknown = sorted((set(cards.never) | set(cards.always)) - set(src.names))
    if unknown:
        raise SettingsError(f"geometry.cards names materials the source lacks: {', '.join(unknown)}")
    rules = match_meshes(src.tri_o, src.tri_m, src.object_names, src.names, settings.meshes) if settings.meshes else {}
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
        if any(obj in rules for obj in owners):
            by_object = grouped_indices(owners)
            objects = source_objects(src.p, src.tri_v[ids], src.tri_m[ids], owners,
                                     [str(i) for i in range(len(src.object_names))])
            for shape in match_instances(objects):
                first = int(shape.instances[0].object_name)
                out.append(CardGroup(material, share, shape.instances, ids[by_object[first]]))
        else:
            identity = Instance(str(owners[0]), np.eye(3), np.zeros(3), False, 0.0)
            out.append(CardGroup(material, share, (identity,), ids))
    return out


def coverage_passes(covered):
    """Whether the baked masks cover the required share of the seen opaque area."""
    return covered >= CARD_COVERED_MIN


def carded(src, settings, make):
    """Accepted (group, shape, report) rows and one report per candidate material."""
    accepted, by_material = [], {}
    for group in candidates(src, settings):
        shape, report = make(group)
        forced = group.share is None
        passed = shape is not None and (forced or coverage_passes(report['covered']))
        prototypes = len({copy.mirrored for copy in group.copies}) if passed else 0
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
    return dict(totals, see_through=rows[0]['see_through'], forced=rows[0]['forced'],
                accepted=any(row['accepted'] for row in rows), epsilon=max(row['epsilon'] for row in rows),
                groups=rows)
