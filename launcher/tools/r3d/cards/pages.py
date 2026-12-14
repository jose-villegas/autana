"""Shelf-pack card masks with mip-aligned empty borders into MASK1 texture pages."""

import numpy as np

from asset.asset_pack import padded
from r3d.cards import CARD_MIP_LEVELS
from r3d.texture.texture_asset import MASK1_SIZE_LOG2_MIN, SIZE_LOG2_MAX

PAGE_SIDE = 1 << SIZE_LOG2_MAX
# Try a larger page once the interleaving search has visited this many candidate positions.
SINGLE_PAGE_TRIALS = 1 << 14


def pack_pages(masks, levels=CARD_MIP_LEVELS, *, side=PAGE_SIDE):
    """Pack mip-padded masks into fixed pages, or one smallest page with side=None."""
    if not 1 <= levels <= SIZE_LOG2_MAX - MASK1_SIZE_LOG2_MIN + 1:
        raise ValueError("card mip count is invalid")
    min_log2 = MASK1_SIZE_LOG2_MIN + levels - 1
    if side is not None and side not in (1 << log2 for log2 in range(min_log2, SIZE_LOG2_MAX + 1)):
        raise ValueError("card page side is invalid")
    padding = 1 << (levels - 1)
    if not masks:
        return [], []
    largest = max(max(mask.shape) for mask in masks)
    if any(not min(mask.shape) for mask in masks) or largest + 2 * padding > (side or PAGE_SIDE):
        raise ValueError("card mask does not fit a texture page with mip padding")
    if side is not None:
        return shelf_pages(masks, side, padding)
    area = sum(padded_side(width, padding) * padded_side(height, padding) for height, width in
               (mask.shape for mask in masks))
    for log2 in range(min_log2, SIZE_LOG2_MAX + 1):
        candidate = 1 << log2
        if area <= candidate ** 2 and largest + 2 * padding <= candidate:
            pages, rects = shelf_pages(masks, candidate, padding)
            if len(pages) == 1:
                return pages, rects
            packed = single_page(masks, candidate, padding)
            if packed is not None:
                return packed
    raise ValueError("card masks do not fit one texture page")


def padded_side(length, padding):
    """A quad's side with its border on both ends, rounded up to whole paddings."""
    return padded(length + 2 * padding, padding)


# Both the page and the empty border span whole mip paddings.
PAGE_PADDING = 1 << (CARD_MIP_LEVELS - 1)
PAGE_CONTENT_SIDE = PAGE_SIDE - padded_side(0, PAGE_PADDING)


def aligned_origins(spans, side):
    # In a packed square, sliding quads left and up can leave every offset at a sum of rectangle spans.
    positions = {0}
    for span in spans:
        positions |= {offset + span for offset in positions if offset + span < side}
    return sorted(positions)


def single_page(masks, side, padding):
    """Try interleaving the padded masks when the shelf layout spills."""
    sizes = [(padded_side(width, padding), padded_side(height, padding)) for height, width in
             (mask.shape for mask in masks)]
    order = sorted(range(len(masks)), key=lambda index: -np.prod(sizes[index]))
    widths, heights = zip(*sizes)
    xs, ys = aligned_origins(widths, side), aligned_origins(heights, side)
    page = np.zeros((side, side), dtype=bool)
    rects = [None] * len(masks)
    remaining = SINGLE_PAGE_TRIALS

    def place_next(depth):
        nonlocal remaining
        if depth == len(order):
            return True
        index = order[depth]
        width, height = sizes[index]
        for y in ys:
            for x in xs:
                if not remaining:
                    return False
                remaining -= 1
                region = page[y:y + height, x:x + width]
                if region.shape != (height, width) or region.any():
                    continue
                region[:] = True
                rects[index] = (0, x + padding, y + padding, *masks[index].shape[::-1])
                if place_next(depth + 1):
                    return True
                region[:] = False
        return False

    if not place_next(0):
        return None
    page.fill(False)
    for mask, (_, x, y, width, height) in zip(masks, rects):
        page[y:y + height, x:x + width] = mask
    return [page], rects


def shelf_pages(masks, side, padding):
    count, rects = shelf_layout([mask.shape for mask in masks], side, padding)
    pages = [np.zeros((side, side), dtype=bool) for _ in range(count)]
    for mask, (page, x, y, width, height) in zip(masks, rects, strict=True):
        pages[page][y:y + height, x:x + width] = mask
    return pages, rects


def shelf_layout(sizes, side=PAGE_SIDE, padding=PAGE_PADDING):
    """Place (height, width) pairs without allocating page pixels."""
    count, rects = 0, [None] * len(sizes)
    x = y = shelf = 0
    for i in sorted(range(len(sizes)), key=lambda i: (-sizes[i][0], -sizes[i][1], i)):
        height, width = sizes[i]
        padded_w = padded_side(width, padding)
        padded_h = padded_side(height, padding)
        if x + padded_w > side:
            x, y, shelf = 0, y + shelf, 0
        if not count or y + padded_h > side:
            count += 1
            x = y = shelf = 0
        rects[i] = (count - 1, x + padding, y + padding, width, height)
        x += padded_w
        shelf = max(shelf, padded_h)
    return count, rects
