#include "render/raster_split.h"

#include <math.h>
#include <stddef.h>

#include "render/hidden_gate_cost.h"

void
raster_split_forget(raster_split_t* split) {
    *split = (raster_split_t){0};
}

bool
raster_split_hidden_frame(raster_split_t* split, const raster_split_hidden_rates_t** rates) {
    if (split == NULL || !split->hidden.frame_unprofitable) {
        return true;
    }
    if (split->hidden.frames_until_probe != 0) {
        split->hidden.frames_until_probe--;
        return false;
    }
    /* Probe the view even if the cluster gate's last sample rejected every box. */
    *rates = NULL;
    return true;
}

void
raster_split_fold_hidden(raster_split_t* split, const raster_split_hidden_tally_t* a,
                         const raster_split_hidden_tally_t* b) {
    raster_split_hidden_rates_t* rates = &split->hidden;
    const uint64_t tested = (uint64_t)a->tested + b->tested;
    const uint64_t box_pixels = (uint64_t)a->box_pixels + b->box_pixels;
    if (tested == 0 || box_pixels == 0) {
        return;
    }

    rates->probe_phase = (rates->probe_phase + 1U) % RASTER_SPLIT_HIDDEN_PROBE_EVERY;
    const uint64_t pixels_read = (uint64_t)a->pixels_read + b->pixels_read;
    rates->hidden_rate = (float)((uint64_t)a->skipped + b->skipped) / (float)tested;
    rates->scan_rate = (float)pixels_read / (float)box_pixels;
    const float ns_per_triangle = rates->hidden_rate * HIDDEN_TRIANGLE_SETUP_NS;
    rates->setup_triangles_per_test = rates->hidden_rate > 0.0F ? HIDDEN_SCAN_NS_PER_TEST / ns_per_triangle : INFINITY;
    rates->setup_triangles_per_box_pixel =
        rates->hidden_rate > 0.0F ? rates->scan_rate * HIDDEN_SCAN_NS_PER_PIXEL / ns_per_triangle : INFINITY;
    rates->valid = true;
    const float setup_ns = ((float)tested * HIDDEN_CLUSTER_SETUP_NS)
                           + ((float)((uint64_t)a->tested_triangles + b->tested_triangles) * HIDDEN_TRIANGLE_SETUP_NS);
    const float scan_ns = (HIDDEN_SCAN_NS_PER_TEST * (float)tested) + (HIDDEN_SCAN_NS_PER_PIXEL * (float)pixels_read);
    rates->frame_unprofitable = (rates->hidden_rate * setup_ns) < scan_ns;
    rates->frames_until_probe = rates->frame_unprofitable ? RASTER_SPLIT_HIDDEN_FRAME_PROBE_EVERY - 1U : 0;
}
