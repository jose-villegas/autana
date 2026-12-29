"""Plain boards that leave the mesh as their own shape: a cross, a shield, whose print is not worth a picture.

The sign rule (source/pictures.py) refuses a face without CONTRAST. Where that is all that refuses it and the board's
outline takes more than a rectangle's two triangles, the simplifier would tear the outline, so the board is drawn as
that outline if it takes no more triangles than the simplifier spends, in plain colours: each side on its own plane and
the board's edge between them, or both sides on one plane where no view sees the edge. It takes only what nothing else
has. A bracket stays geometry and meets it (pictures.End)."""
from types import SimpleNamespace
from typing import NamedTuple

import numpy as np

from r3d.geometry import face_normals
from r3d.source.pictures import (END_GAP, FLAT_COS, _board, _boards, _ends, _picture, _rasterised, _Rejected, _seen,
                                 upright_axes)


class Board(NamedTuple):
    owner: int
    rows: np.ndarray       # source triangles it replaces
    points: np.ndarray     # (n, 3), no two differently turned faces share one
    front: np.ndarray      # (n, 3) where each point's light falls
    faces: np.ndarray      # (t, 3) into points, counter-clockwise from outside
    materials: np.ndarray  # (t,)
    albedo: np.ndarray     # (t, 3) linear
    ends: tuple = ()       # pictures.End


def _main_colour(colours, area):
    """The linear colour most of the `area` of `colours` has: their weighted median in each channel."""
    order = np.argsort(colours, axis=0, kind="stable")
    reached = np.cumsum(area[order], axis=0)
    return np.take_along_axis(colours, order, axis=0)[(reached >= reached[-1] / 2).argmax(axis=0), np.arange(3)]


def _face_colour(picture):
    """_main_colour() of a Picture's tile within its outline."""
    height, width = picture.tile.shape[:2]
    corners = (picture.across() * [width, height])[picture.faces]
    shown = _rasterised(np.dstack([corners, np.zeros(corners.shape[:2])]), (height, width))[0] >= 0
    texels = picture.tile[shown] if shown.any() else picture.tile.reshape(-1, 3)
    return _main_colour(texels, np.ones(len(texels)))


def _main_material(src, rows, area):
    materials, at = np.unique(src.tri_m[rows], return_inverse=True)
    return int(materials[np.bincount(at.ravel(), weights=area[rows]).argmax()])


def _edge_look(src, rows, area):
    """(main material, _main_colour()) of the triangles `rows`, each looked at in its middle."""
    colours = _seen(src, rows, np.arange(len(rows)), np.full((len(rows), 3), 1 / 3), float(area[rows].mean()))[0]
    return _main_material(src, rows, area), _main_colour(colours, area[rows])


def _shape(src, whole, looks, normals, area, nearest, focal, tolerance, taken, walled, spent):
    """(Board, record) of one board. `looks` has the faces that look one way and then, if any, those that look back,
    as a list of (rows, normal, pixel, record) each, the nearest first. Raises _Rejected to leave it as it is."""
    axes = upright_axes(looks[0][0][1])
    faces = [np.concatenate([rows for rows, *_ in look]) for look in looks]
    rows, _ = _board(src, whole, faces, axes)
    if taken[rows].any() or walled[np.concatenate(faces)].any():
        raise _Rejected("taken")
    depth = src.p[src.tri_v[rows]] @ axes[2]
    low, high = float(depth.min()), float(depth.max())
    pixel, record = looks[0][0][2:]
    record = dict(record)
    front = _picture(src, rows, faces[0], axes[2], pixel, record, plane=high, edge=rows, stray=tolerance)
    if len(front.faces) <= 2:
        raise _Rejected("a rectangle")

    turn = normals[rows] @ axes[2]
    if len(faces) == 1:
        back = rows[turn <= -FLAT_COS]
        seen = len(back) and np.isfinite(nearest(src.p[src.tri_v[back]].mean(axis=1), normals[back])).any()
        faces += [back] if seen else []
    edge = rows[np.abs(turn) < FLAT_COS]
    least = nearest(src.p[src.tri_v[edge]].mean(axis=1), normals[edge]).min() if len(edge) else np.inf
    solid = (high - low) * focal > tolerance * least
    planes = (low, high) if solid else ((low + high) / 2,) * 2 if len(faces) == 2 else (high, high)

    ring = front.points - high * axes[2]
    parts = [(ring + planes[1] * axes[2], (high - planes[1]) * axes[2], front.faces, front.material,
              _face_colour(front))]
    if len(faces) == 2:
        behind = _picture(src, rows, faces[1], -axes[2], pixel, dict(record), plane=-low, edge=rows, stray=tolerance)
        parts.append((ring + planes[0] * axes[2], (low - planes[0]) * axes[2], front.faces[:, ::-1], behind.material,
                      _face_colour(behind)))
    if solid:
        material, look = _edge_look(src, edge, area)
        near, far = ring + high * axes[2], ring + low * axes[2]
        for a, b in zip(range(len(ring)), np.roll(np.arange(len(ring)), -1)):
            out = np.cross(ring[b] - ring[a], axes[2])
            # The outline may run inside the board by what it strays, where no light falls.
            parts.append((np.array([near[a], far[a], far[b], near[b]]), tolerance * pixel * out / np.linalg.norm(out),
                          np.array([[0, 1, 2], [0, 2, 3]]), material, look))
    first = np.cumsum([0, *(len(points) for points, *_ in parts)])
    counts = [len(triangles) for _, _, triangles, _, _ in parts]
    if sum(counts) > spent(rows):
        raise _Rejected("more triangles")
    rest = np.setdiff1d(whole, rows)
    ends = _ends(src, rest[~(taken | walled)[rest]], rows, (front,), axes, low, high, END_GAP * pixel, planes)
    record.update(status="picture", triangles=len(rows), outline=sum(counts), thickness=round(high - low, 1), texels="",
                  reason="plain board" if solid else "plain flat board")
    return Board(front.owner, rows, np.concatenate([points for points, *_ in parts]),
                 np.concatenate([points + lift for points, lift, *_ in parts]),
                 np.concatenate([triangles + base for (_, _, triangles, _, _), base in zip(parts, first)]),
                 np.repeat([material for *_, material, _ in parts], counts),
                 np.repeat([look for *_, look in parts], counts, axis=0), ends), record


def find_boards(src, plain, nearest, focal, tolerance, taken, walled, spent):
    """The Boards among the faces `plain` that find_pictures() refused for contrast; their report rows are updated.
    `nearest` and `focal` are find_pictures()'s, `tolerance` the drawn pixels an outline may stray and an edge must pass
    to be seen, and the mask `taken` marks the triangles that something else has. Of those a wall has, the mask `walled`,
    a Board takes what is its edge; where the wall has one of its faces the wall keeps it.
    A Board has at most `spent(rows)` triangles, the fewest the simplifier would leave of the ones it replaces."""
    normals, area = face_normals(src.p, src.tri_v)
    taken, boards, objects = taken.copy(), [], {}
    for face in plain:
        objects.setdefault(int(src.tri_o[face[1][0]]), []).append(face)
    for _, faces in sorted(objects.items()):
        whole = faces[0][0]
        sides = [(SimpleNamespace(rows=rows, axes=upright_axes(normal)), pixel, record)
                 for _, rows, normal, pixel, record in faces]
        for board, _ in _boards(src, whole, sides):
            way = np.array([sides[i][0].axes[2] @ sides[board[0]][0].axes[2] for i in board])
            looks = [[faces[i][1:] for i, on in zip(board, mask) if on]
                     for mask in (way >= FLAT_COS, way <= -FLAT_COS) if mask.any()]
            if sum(map(len, looks)) < len(board):
                continue
            try:
                shape, record = _shape(src, whole, looks, normals, area, nearest, focal, tolerance, taken,
                                       walled, spent)
            except _Rejected:
                continue
            for i in board[1:]:
                sides[i][2].update(status="picture", triangles=0, outline=0, texels="", reason="on another's board")
            sides[board[0]][2].update(record)
            taken[shape.rows] = True
            boards.append(shape)
    return boards
