"""Select cut-out materials by their alpha-cut surface samples and their baked cards' opaque-area coverage."""

import numpy as np

from r3d.cards import CARD_COVERED_MIN, CARD_MATCH_OBJECTS, CARD_SEE_THROUGH_MIN, CARD_SPILL_MAX
from r3d.import_settings import SettingsError, match_meshes
from r3d.cards.choose import material_samples
from r3d.obj import alpha_tested


def see_through_share(src, ids, keep_alpha, seed):
    """The share of surface samples on triangles `ids` that the alpha test cuts: leaves cut tight around each
    triangle count as see-through, though no triangle's mean alpha is under keep_alpha."""
    _, _, (_, _, _, opaque, _) = material_samples(src, ids, keep_alpha, seed)
    return float(1 - opaque.mean()) if len(opaque) else 0.0


def candidates(src, settings):
    """(material, see-through share) for each material the cards may replace: one with a cut-out texture, not
    carved by an objects.meshes rule, see-through enough (`see_through_share`); or named by `always`, its share
    None."""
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
        drawn_apart = any(obj in rules for obj in src.tri_o[ids])
        if name in cards.always:
            if drawn_apart:
                raise SettingsError(f"material {name} is carved by an objects.meshes rule")
            out.append((material, None))
        elif not drawn_apart and tested[material]:
            share = see_through_share(src, ids, settings.alpha_keep, settings.seed)
            if share >= CARD_SEE_THROUGH_MIN:
                out.append((material, share))
    return out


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
    """Source triangles for the card matches, resolving material and object names on this source."""
    def index(names, name, kind):
        if name not in names:
            raise SettingsError(f"card match names {kind} {name} the source lacks")
        return names.index(name)

    replaced = np.zeros(len(src.tri_m), bool)
    for match in matches:
        rows = src.tri_m == index(src.names, match['material'], "material")
        if CARD_MATCH_OBJECTS in match:
            objects = [index(src.object_names, name, "object") for name in match[CARD_MATCH_OBJECTS]]
            rows &= np.isin(src.tri_o, objects)
        replaced |= rows
    return replaced


def carded(src, settings, make):
    """Accepted (material, shape, report) rows and every candidate's report by name.
    The shape's match names the source material and, for partial cards, its represented objects."""
    accepted, reports = [], {}
    for material, share in candidates(src, settings):
        shape, report = make(material)
        forced = share is None
        report = dict(report, see_through=share, forced=forced,
                      accepted=shape is not None and slab_passes(report))
        if not report['accepted']:
            report['objects_kept'] = []
        reports[src.names[material]] = report
        if report['accepted']:
            accepted.append((material, shape, report))
    return accepted, reports
