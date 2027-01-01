#include "render/raster_split.h"

#include <assert.h>

void
raster_split_forget(raster_split_t* split) {
    *split = (raster_split_t){0};
}

void
raster_split_place(raster_split_t* split, const raster_split_t* before, int place, int entry) {
    assert(place >= 0 && place < RASTER_SPLIT_INSTANCES);
    assert(entry >= RASTER_SPLIT_NOBODY && entry < UINT16_MAX);
    const uint16_t owner = (uint16_t)(entry + 1);
    int from = place;
    for (int i = 0; owner != 0 && i < RASTER_SPLIT_INSTANCES; i++) {
        if (before->owner[i] == owner) {
            from = i;
            break;
        }
    }
    split->owner[place] = owner;
    split->top_offset[place] = before->top_offset[from];
    split->transform_offset[place] = before->transform_offset[from];
}

void
raster_split_end(raster_split_t* split, int places) {
    for (int i = places; i < RASTER_SPLIT_INSTANCES; i++) {
        split->owner[i] = 0;
    }
}
