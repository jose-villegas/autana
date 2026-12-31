#include "render/raster_split.h"

#include <assert.h>
#include <stdbool.h>

void
raster_split_forget(raster_split_t* split) {
    *split = (raster_split_t){0};
}

void
raster_split_place(raster_split_t* split, int place, int entry) {
    assert(place >= 0 && place < RASTER_SPLIT_INSTANCES);
    const uint16_t owner = (uint16_t)(entry + 1);
    if (split->owner[place] == owner) {
        return;
    }
    int from = place;
    while (from < RASTER_SPLIT_INSTANCES && split->owner[from] != owner) {
        from++;
    }
    const bool known = from < RASTER_SPLIT_INSTANCES;
    if (!known) {
        /* Shares nobody owns yet end the move; a full list drops its last. */
        from = place;
        while (from < RASTER_SPLIT_INSTANCES - 1 && split->owner[from] != 0) {
            from++;
        }
    }
    const int16_t top = split->top_offset[known ? from : place];
    const int16_t transform = split->transform_offset[known ? from : place];
    for (int i = from; i > place; i--) {
        split->owner[i] = split->owner[i - 1];
        split->top_offset[i] = split->top_offset[i - 1];
        split->transform_offset[i] = split->transform_offset[i - 1];
    }
    split->owner[place] = owner;
    split->top_offset[place] = top;
    split->transform_offset[place] = transform;
}
