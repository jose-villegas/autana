"""Drawn floor triangles a card frees from the geometry it replaces."""

from r3d.objects.allocate import FLOOR_SHARE, FLOOR_SHARES, Piece, drawn_floor


def floor_saving(whole: Piece, rest: Piece | None, share: float) -> int:
    """Drawn floor triangles freed at the allocation's floor `share` when a card replaces part of `whole` and leaves
    `rest`, or all of it when `rest` is None. A card pays only when this exceeds the triangles it draws. Faces the
    pieces hold fixed, measured overruns and the split reserve are left out, so the saving errs low; a share
    finer than the one the allocation settles on errs high. Use `settle_cards` to reprice at the settled share."""
    return drawn_floor(whole, share) - (0 if rest is None else drawn_floor(rest, share))


def settle_cards(choose, allocate):
    """Return the choice from choose(share) and the SharedError from allocate(choice).

    Reprice at each new allocation share. The allocator draws from the finite FLOOR_SHARES grid, so a share
    must repeat. A stable share repeats immediately. On a cycle keep the first pair priced at the repeated share.
    """
    share = FLOOR_SHARE
    results = {}
    for _ in FLOOR_SHARES:
        choice = choose(share)
        allocation = allocate(choice)
        results[share] = choice, allocation
        share = allocation.floor_share
        if share in results:
            break
    return results[share]
