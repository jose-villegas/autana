"""Drawn floor triangles a card frees from the geometry it replaces."""

import math

from r3d.objects.allocate import FLOOR_SHARE, Piece, piece_count


def drawn_floor(piece: Piece | None, share=FLOOR_SHARE) -> int:
    """A piece's drawn floor at `share`: its count at its capped coarsest error, once per copy."""
    return 0 if piece is None else piece.copies * piece_count(piece, math.inf, share)


def floor_saving(whole: Piece, rest: Piece | None, share=FLOOR_SHARE) -> int:
    """Drawn floor triangles freed when a card replaces part of `whole` and leaves `rest`, or all of it when `rest`
    is None. A card pays only when this exceeds the triangles it draws."""
    return drawn_floor(whole, share) - drawn_floor(rest, share)
