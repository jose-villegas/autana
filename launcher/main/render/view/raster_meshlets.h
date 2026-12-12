/* raster_meshlets: cluster and triangle IDs painted as disjoint per-instance flat hues. */
#pragma once

#include <stdint.h>

#include "gfx/target/gfx_color.h"
#include "render/r3d_span.h"
#include "render/raster_attachment.h"

#define RASTER_TAG_ENTRIES_MAX 8192

uint64_t raster_meshlets_bases(const raster_t* raster, r3d_span_step_t step, uint32_t bases[RASTER_TAG_ENTRIES_MAX]);

typedef struct {
    r3d_span_step_t step;
    uint64_t next;
    uint32_t tag_base[RASTER_TAG_ENTRIES_MAX];
} raster_meshlets_t;

raster_attachment_t raster_meshlets_view(void* state);
raster_attachment_t raster_triangles_view(void* state);

/* The flat hue the view paints `id` in; ids from 1. */
gfx_color_t raster_meshlets_color(uint32_t id);
