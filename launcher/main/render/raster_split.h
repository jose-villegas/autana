/* raster_split: caller-owned core-1 shares for the raster's two-core stages (core/job.h steers them). */
#pragma once

#include <stdint.h>

#include "core/job.h"

/* Bounds the split state size; batches past this cap split evenly. */
#define RASTER_SPLIT_INSTANCES 16

/* Each stage's offset from an even share, in permille; per batch, in draw
 * order, where a stage runs per batch. Forget on a cut; NULL state keeps every
 * split even. */
typedef struct {
    int16_t top_offset[RASTER_SPLIT_INSTANCES]; /* draw: core 1 takes the top rows */
    int16_t transform_offset[RASTER_SPLIT_INSTANCES];
    uint16_t owner[RASTER_SPLIT_INSTANCES]; /* each batch's lowest kept entry plus one; 0: nobody's */
    int16_t upscale_offset;
    int16_t cull_offset; /* core 1 culls the last instances */
} raster_split_t;

void raster_split_forget(raster_split_t* split);

#define RASTER_SPLIT_NOBODY (-1)

/* Gives `place` in the draw order the shares the batch whose lowest entry is
 * `entry` had in the last draw, `before`. A batch that draw did not have, or
 * RASTER_SPLIT_NOBODY, starts from the ones at that place. */
void raster_split_place(raster_split_t* split, const raster_split_t* before, int place, int entry);

/* Ends a draw of `places` batches: nobody owns the shares past them. */
void raster_split_end(raster_split_t* split, int places);
