/*
 * render_settle: quiet RASTER_TILE tiles of a held picture redraw at the finest LOD cut, with no
 * blend, texture shortcuts or small fill. A live rect resets the tiles it touches. Each frame
 * refines one rect of due tiles, picked middle out and grown within a budget learned from
 * measured tile costs.
 */
#pragma once

#include "math/geometry/recti.h"
#include "render/partial/render_partial.h"

/* A refined rect spans at least this share of the picture's tile rows, so a
 * held picture with nothing live refines in at most this many frames once due. */
#define RENDER_SETTLE_RUNS           32
#define RENDER_SETTLE_COST_FRAC_BITS 3

typedef struct {
    uint8_t* quiet; /* per tile, row by row: consecutive held frames no live rect touched it */
    bool* refined;  /* per tile, beside quiet in one allocation */
    int columns;    /* the tile grid the state is kept for */
    int rows;
    int capacity; /* tiles the allocation holds */
    /* Microseconds per refined tile with RENDER_SETTLE_COST_FRAC_BITS fractional bits, 0 until measured. */
    int32_t tile_us;
} render_settle_t;

/* Every tile unrefined and never quiet; the learned cost and the allocation stay. */
void render_settle_forget(render_settle_t* settle);
/* Frees the tiles' state. */
void render_settle_release(render_settle_t* settle);
/* Ages each tile of a `width` x `height` picture: one any of the `count` `live`
 * rects touches is unrefined and loses its quiet frames, the others gain one.
 * A new tile grid forgets every tile first. False when the state cannot be
 * held: then no tile refines. */
bool render_settle_age(render_settle_t* settle, int width, int height, const recti_t* live, int count);
/* The rect to refine this frame, in the picture's pixels, empty when no tile
 * is due. Its tiles are due or refined, and its edges due. */
recti_t render_settle_next(const render_settle_t* settle, int width, int height, render_settle_settings_t settings);
/* Marks the tiles inside `rect` refined and learns their cost. */
void render_settle_done(render_settle_t* settle, int width, int height, recti_t rect, int32_t cost_us);
/* How many tiles are refined. */
int render_settle_refined(const render_settle_t* settle);
render_settings_t render_settle_quality(const render_settings_t* live);
bool render_settle_refines(const render_settings_t* live);
