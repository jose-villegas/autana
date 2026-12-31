"""A colour per side where a coarse cluster's surface turns back on itself.

A coarse cluster stores one vertex per position. The lit top and the dark underside of a thin sheet share their
corners there, so both would show the mean of the two. Vertices the format has left go to the corners where a
second colour saves the most error; a cluster that gets none keeps its bytes."""
import numpy as np
from scipy.sparse.csgraph import connected_components

from r3d import face_fit, lit_mesh, log
from r3d.geometry import face_normals, vertex_normals
from r3d.lod.bake_levels import Level0

# Faces around a corner are one side while their normals are under a right angle apart, directly or through others.
SIDE_COS = 0.01
# How far apart, over the 0..255 channels, two sides' mean colours at a corner are before each may get its own.
SIDE_STEP = 24.0


def finest_colours(mesh):
    """The colours of `mesh`'s finest triangles to fit sides to, or None for a mesh without vertex colours."""
    if mesh.rgb is None or mesh.lod is None:
        return None
    fine = np.repeat(lit_mesh.finest(mesh), [cluster[3] for cluster in mesh.clusters])
    return Level0(mesh.pos, lit_mesh.both_sides(mesh.rgb, mesh.back_rgb), mesh.tris[fine], None)


def corner_sides(tris, normals):
    """`tris` (T x 3 vertices, unit face `normals`) with one vertex per side of each corner, and the vertex each
    came from: the faces around a corner split where none of one part is within SIDE_COS of any of the other.
    A face without area has no side and keeps its vertices."""
    out, source = tris.copy(), list(range(int(tris.max()) + 1))
    corners = tris.reshape(-1)
    order = np.argsort(corners, kind="stable")
    for slots in np.split(order, np.flatnonzero(np.diff(corners[order])) + 1):
        slots = slots[normals[slots // 3].any(axis=1)]
        around = normals[slots // 3]
        near = around @ around.T > SIDE_COS
        if near.all():
            continue
        count, side = connected_components(near, directed=False)
        for k in range(1, count):
            out.reshape(-1)[slots[side == k]] = len(source)
            source.append(int(corners[slots[0]]))
    return out, np.array(source)


def side_gains(source, tris, face, weights, area, colours):
    """How much error a vertex of its own saves each vertex of corner_sides() against sharing its corner's first
    one: the squared distance of their mean sample colours over the smaller side's area, 0 under SIDE_STEP."""
    corner, weight = tris[face].reshape(-1), (weights * area[:, None]).reshape(-1)
    seen = np.bincount(corner, weight, len(source))
    mean = np.stack([np.bincount(corner, weight * np.repeat(channel, 3), len(source)) for channel in colours.T], axis=1)
    mean /= np.maximum(seen, 1e-30)[:, None]
    apart = np.linalg.norm(mean - mean[source], axis=1)
    return np.where(apart < SIDE_STEP, 0.0, apart ** 2 * np.minimum(seen, seen[source]))


def split_sides(mesh, level0):
    """Give coarse corners of `mesh`, in place, a vertex per side, those that gain most first, while the format has
    room, and fit their clusters' colours to `level0` (finest_colours()) again."""
    if level0 is None:
        return
    fits = []
    for c in np.flatnonzero(~lit_mesh.finest(mesh)):
        vb, vc, tb, tc = mesh.clusters[c][:4]
        local, p = mesh.tris[tb:tb + tc] - vb, np.asarray(mesh.pos[vb:vb + vc], dtype=np.float64)
        sided, source = corner_sides(local, face_normals(p, local)[0])
        if len(source) > vc:
            samples = face_fit.face_points(p[source], vertex_normals(p[source], sided), sided)
            colours = level0.vertex_colours(samples[3], samples[4])
            fits.append((c, sided, source, samples[:3], colours, side_gains(source, sided, *samples[:3], colours)))
    if not fits:
        return
    gains = np.concatenate([fit[-1] for fit in fits])
    best = np.argsort(-gains, kind="stable")[:max(lit_mesh.MAX_VERTICES - len(mesh.pos), 0)]
    apart = np.zeros(len(gains), dtype=bool)
    apart[best] = gains[best] > 0
    apart = np.split(apart, np.cumsum([len(fit[-1]) for fit in fits[:-1]], dtype=int))

    rgb = lit_mesh.both_sides(mesh.rgb, mesh.back_rgb)
    entries = [dict(double=double, tris=mesh.tris[tb:tb + tc], face=None, box=(lo, hi))
               for _, _, tb, tc, lo, hi, double in mesh.clusters]
    pos, col, base = [mesh.pos], [rgb], len(mesh.pos)
    for (c, sided, source, samples, colours, _), own in zip(fits, apart, strict=True):
        if not own.any():
            continue
        numbers = np.arange(len(source))
        used, number = np.unique(np.where(own, numbers, source), return_inverse=True)
        tris = number.reshape(-1)[sided]
        pos.append(np.asarray(mesh.pos)[mesh.clusters[c][0] + source[used]])
        col.append(face_fit.vertex_colours(len(used), tris, *samples, colours))
        entries[c]["tris"] = base + tris
        base += len(used)
    mesh.pos, mesh.rgb, mesh.tris, mesh.clusters, _ = lit_mesh.lay_out(np.concatenate(pos), np.concatenate(col), entries)
    lit_mesh.split_back(mesh, mesh.back_rgb is not None)
    lit_mesh.validate(mesh.pos, mesh.rgb, mesh.tris, mesh.clusters, mesh.nodes, mesh.face_colors)
    log(f"levels: {np.count_nonzero(np.concatenate(apart))} of {np.count_nonzero(gains)} coarse corners "
        f"with differing sides have a colour per side")