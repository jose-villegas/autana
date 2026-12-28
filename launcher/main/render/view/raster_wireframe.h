/*
 * raster_wireframe: the shaded frame with its triangles' edges over it, as a
 * development view. A line is wherever two neighbours' triangle IDs differ, so
 * levels, copies and hidden edges need no geometry of their own.
 * Tunable: wireview.strength, a line's share out of RGB565_SCALE_UNIT.
 */
#pragma once

#include "gfx/gfx.h"
#include "image/pixel/rgb565.h"
#include "render/raster_attachment.h"
#include "render/view/raster_meshlets.h"

/* wireview.strength's default: the ground under a line stays readable. */
#define RASTER_WIREFRAME_STRENGTH_DEFAULT (RGB565_SCALE_UNIT / 2)
/* A curve segment's ID is this bit and its place in the draw list; triangles
 * number from 1 and stay below it. */
#define RASTER_WIREFRAME_CURVE            (1U << 31)

typedef struct {
    raster_meshlets_t ids; /* first: the triangles view's own state */
    /* A row's depth before a curve segment, one for each draw slice. */
    uint16_t before[2][GFX_WIDTH];
} raster_wireframe_t;

/* The triangles view's IDs, curve segments numbered too, and no colour of its own. */
raster_attachment_t raster_wireframe_view(void* state);

/* The lines over the composed picture, `width` by `height` from (0, 0). */
void raster_wireframe_overlay(void* state, int width, int height);
