"""Drawn floor triangles a card frees from the geometry it replaces."""

from r3d.objects.allocate import Piece, drawn_floor


def floor_saving(whole: Piece, rest: Piece | None, share: float) -> int:
    """Drawn floor triangles freed at the allocation's floor `share` when a card replaces part of `whole` and leaves
    `rest`, or all of it when `rest` is None. A card pays only when this exceeds the triangles it draws. Faces the
    pieces hold fixed, measured overruns and the split reserve are left out, so the saving errs low; a share
    finer than the one the allocation settles on errs high."""
    return drawn_floor(whole, share) - (0 if rest is None else drawn_floor(rest, share))
