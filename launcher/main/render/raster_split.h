/* raster_split: two-core work shares and hidden-test rates for a view. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "core/job.h"

/* Bounds the split state size; instances past this cap split evenly. */
#define RASTER_SPLIT_INSTANCES                16

/* Rotate the probe phase so even short lists are sampled. */
#define RASTER_SPLIT_HIDDEN_PROBE_EVERY       32U
/* Sample an unprofitable view once per interval. */
#define RASTER_SPLIT_HIDDEN_FRAME_PROBE_EVERY 16U

typedef struct {
    float hidden_rate, scan_rate;
    float setup_triangles_per_test, setup_triangles_per_box_pixel;
    bool valid, frame_unprofitable;
    unsigned probe_phase;
    unsigned frames_until_probe;
} raster_split_hidden_rates_t;

typedef struct {
    uint32_t box_pixels, pixels_read;
    uint32_t tested, skipped, candidates, tested_triangles;
} raster_split_hidden_tally_t;

/* Each stage's offset from an even share, in permille; per instance where a
 * stage runs per instance, and the view's previous hidden-test rates. */
typedef struct {
    int16_t top_offset[RASTER_SPLIT_INSTANCES]; /* draw: core 1 takes the top rows */
    int16_t transform_offset[RASTER_SPLIT_INSTANCES];
    int16_t upscale_offset;
    int16_t cull_offset; /* core 1 culls the last instances */
    raster_split_hidden_rates_t hidden;
} raster_split_t;

void raster_split_forget(raster_split_t* split);
bool raster_split_hidden_frame(raster_split_t* split, const raster_split_hidden_rates_t** rates);
void raster_split_fold_hidden(raster_split_t* split, const raster_split_hidden_tally_t* a,
                              const raster_split_hidden_tally_t* b);
