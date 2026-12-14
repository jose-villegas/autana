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
    changes. Shares come from the finite FLOOR_SHARES grid. Keep the current pair if the share holds.
    If shares cycle, return the stored pair whose allocation settled at the finest share.
    """
    share = FLOOR_SHARE
    results = {}
    choice = choose(share)
    while True:
        allocation = allocate(choice)
        if allocation.floor_share == share:
            return choice, allocation
        results[share] = choice, allocation
        share = allocation.floor_share
        if share in results:
            return min(results.values(), key=lambda pair: pair[1].floor_share)
        repriced = choose(share)
        if repriced == choice:
            return choice, allocation
        choice = repriced
