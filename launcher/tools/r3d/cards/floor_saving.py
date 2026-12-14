"""Drawn floor triangles a card frees from the geometry it replaces."""

from r3d.objects.allocate import FLOOR_SHARE, Piece, drawn_floor


def floor_saving(whole: Piece, rest: Piece | None, share: float) -> int:
    """Drawn floor triangles freed at the allocation's floor `share` when a card replaces part of `whole` and leaves
    `rest`, or all of it when `rest` is None. A card pays only when this exceeds the triangles it draws. Faces the
    pieces hold fixed, measured overruns and the split reserve are left out, so the saving errs low; a share
    finer than the one the allocation settles on errs high. Use `settle_cards` to reprice at the settled share."""
    return drawn_floor(whole, share) - (0 if rest is None else drawn_floor(rest, share))


def settle_cards(choose, allocate):
    """Return the choice from choose(share) and the SharedError from allocate(choice).

    Choices must support comparison with ==. Reprice at each new share and allocate again only if the choice
    changes. Shares come from the finite FLOOR_SHARES grid. On a repeat, return the first pair priced there.
    """
    share = FLOOR_SHARE
    results = {}
    choice = choose(share)
    while True:
        allocation = allocate(choice)
        results[share] = choice, allocation
        share = allocation.floor_share
        if share in results:
            return results[share]
        repriced = choose(share)
        if repriced == choice:
            return choice, allocation
        choice = repriced
