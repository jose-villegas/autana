"""Picture pages a mesh bundle carries from its start to its texture bake: finished LTEX entries, and for each triangle
that draws one its page and corner UVs. A triangle is named by its corners' ticks, which the simplifier, the fit and
the levels cut keep (fit/held_parts.py), so the pages survive any reordering of the mesh. A pack leaves them out."""
import struct
import zlib
from typing import NamedTuple

import numpy as np

from r3d import lcol_asset, mesh_bundle
from r3d.lit_mesh import turned
from r3d.texture import texture_asset
from r3d.texture.uv_transfer import INT16, UV_SHIFT

DTYPE = "<i4"
COUNT = struct.Struct("<I")
CORNERS, AXES, UV = 3, 3, 2
TICKS = CORNERS * AXES
WIDTH = TICKS + 1 + CORNERS * UV
NONE = -1  # the page of a triangle that draws none


class Hold(NamedTuple):
    pages: list       # LTEX entries
    rows: np.ndarray  # (triangles, WIDTH) int32: corner ticks, page, corner UVs in 1/16 texel


def hold(points, tris, texels, page, pages, scale):
    """The Hold of `tris` over `points` with corner UVs `texels` (triangles, 3, 2) on `pages[page]`. A triangle with
    two corners on one tick is in no pack and is left out, as is one whose page is NONE."""
    ticks = np.rint(np.asarray(points)[tris] * scale).astype(DTYPE)
    uv = np.rint(np.asarray(texels) * (1 << UV_SHIFT)).astype(DTYPE)
    if len(uv) and (uv.min() < INT16.min or uv.max() > INT16.max):
        raise ValueError("a picture page's UVs exceed int16")
    spans = np.any(ticks != np.roll(ticks, 1, axis=1), axis=2).all(axis=1) & (np.asarray(page) != NONE)
    return Hold(list(pages), np.column_stack([ticks.reshape(-1, TICKS), page, uv.reshape(-1, CORNERS * UV)])
                .astype(DTYPE)[spans])


def entry(name, held):
    blobs = b"".join(COUNT.pack(len(blob)) + blob for blob in held.pages)
    return (lcol_asset.sibling_name(name, mesh_bundle.PAGES_SUFFIX), mesh_bundle.PAGES_TYPE,
            zlib.compress(COUNT.pack(len(held.pages)) + blobs + held.rows.astype(DTYPE).tobytes()))


def read(entries):
    """The Hold among bundle `entries`, or None."""
    blob = next((blob for _, kind, blob in entries if kind == mesh_bundle.PAGES_TYPE), None)
    if blob is None:
        return None
    data = zlib.decompress(blob)
    (count,), at, pages = COUNT.unpack_from(data), COUNT.size, []
    for _ in range(count):
        (size,), at = COUNT.unpack_from(data, at), at + COUNT.size
        pages.append(data[at:at + size])
        at += size
    return Hold(pages, np.frombuffer(data, DTYPE, offset=at).reshape(-1, WIDTH))


class Pictures(NamedTuple):
    """What a mesh's triangles draw of a Hold."""
    page: np.ndarray    # per triangle, -1 for none
    uv: np.ndarray      # (triangles, 3, 2) corner UVs in 1/16 texel
    corner: np.ndarray  # per point: whether a triangle of the Hold, in this mesh or another, has a corner there
    sides: list         # each page's side in 1/16 texel


def page_sides(pages):
    """The side of each LTEX entry of `pages` in 1/16 texel, as the UVs are stored."""
    return [texture_asset.side_of(page) << UV_SHIFT for page in pages]


def pictures(held, mesh):
    """The Pictures of `mesh` (its pos in ticks, and tris)."""
    own = np.unique(held.rows[:, :TICKS].reshape(-1, AXES), axis=0)
    points = np.asarray(mesh.pos, dtype=DTYPE)
    _, number = np.unique(np.vstack([own, points]), axis=0, return_inverse=True)
    number = number.ravel()
    return Pictures(*match(held, points, mesh.tris), np.isin(number[len(own):], number[:len(own)]), page_sides(held.pages))


def match(held, ticks, tris):
    """(page or -1, corner UVs in 1/16 texel) of each triangle of `tris` over the points `ticks`."""
    own = held.rows[:, :TICKS].reshape(-1, AXES)
    _, point = np.unique(np.vstack([own, np.asarray(ticks, dtype=DTYPE)]), axis=0, return_inverse=True)
    point = point.ravel()
    wanted, corners = point[:len(own)].reshape(-1, CORNERS), point[len(own):][np.asarray(tris)]
    named = {tuple(row): k for k, row in enumerate(turned(wanted))}
    page, uv = np.full(len(corners), -1), np.zeros((len(corners), CORNERS, UV), dtype=np.int64)
    for t, row in enumerate(turned(corners)):
        k = named.get(tuple(row))
        if k is not None:
            page[t] = held.rows[k, TICKS]
            order = [int(np.flatnonzero(wanted[k] == corner)[0]) for corner in corners[t]]
            uv[t] = held.rows[k, TICKS + 1:].reshape(CORNERS, UV)[order]
    return page, uv
