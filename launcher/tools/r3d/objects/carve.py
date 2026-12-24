"""Select free rigid repeats and group carved objects by rule."""

import numpy as np

from r3d.objects.contact import contact_pairs
from r3d.objects.instances import match_instances, source_objects

# The rule a free repeat is carved by: its seams free, since it touches nothing.
FREE_REPEAT = {"match": {"repeat": "touches nothing"}, "seam": "free"}
# Carve a shape only when enough free copies can share its prototype and save storage.
MIN_COPIES = 2


def touching(pos, tri_v, tri_o, candidates, position_scale):
    """The candidate objects that touch any other object: a vertex of either within the seal tolerance of the
    other's surface (contact.py's test)."""
    return {obj for edge in contact_pairs(pos, tri_v, tri_o, position_scale, among=candidates)
            for obj in (edge.a, edge.b) if obj in candidates}


def repeat_contacts(pos, tri_v, tri_m, tri_o, object_names, selected, position_scale, masked=()):
    """Owner IDs grouped by rigid shape and the set of copies touching any source object."""
    names = [str(i) for i in range(len(object_names))]
    cut = tri_o[np.isin(tri_m, masked)]
    rest = ~np.isin(tri_o, [*selected, *cut])
    groups = [tuple(int(copy.object_name) for copy in shape.instances)
              for shape in match_instances(source_objects(pos, tri_v[rest], tri_m[rest], tri_o[rest], names))
              if len(shape.instances) >= MIN_COPIES]
    copies = {obj for group in groups for obj in group}
    return groups, touching(pos, tri_v, tri_o, copies, position_scale)


def free_repeats(pos, tri_v, tri_m, tri_o, object_names, selected, position_scale, masked=()):
    """{object: FREE_REPEAT} for every copy of a shape with no touching copies."""
    groups, touched = repeat_contacts(pos, tri_v, tri_m, tri_o, object_names, selected, position_scale, masked)
    return {obj: FREE_REPEAT for group in groups if touched.isdisjoint(group) for obj in group}


def rule_groups(selected):
    """Object ids by rule index, preserving equal rules across derived shapes."""
    rules, groups = [], {}
    for obj, rule in selected.items():
        if rule not in rules:
            rules.append(rule)
        groups.setdefault(rules.index(rule), []).append(obj)
    return groups
