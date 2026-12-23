/*
 * render_settle: quiet RASTER_TILE tiles of a held picture redraw at the finest LOD cut, with no
 * blend, texture shortcuts or small fill. A live rect resets the tiles it touches. Each frame
 * refines one rect of due tiles, picked middle out and grown within a budget learned from
 * measured tile costs.
 */
#pragma once

#include "build/build_variant.h"
#include "math/geometry/recti.h"
#include "render/partial/render_partial.h"

typedef struct checkpoint checkpoint_t;

/* A refined rect spans at least this share of the picture's tile rows, so a
 * held picture whose tiles all fall due at once refines in at most this many frames. */
#define RENDER_SETTLE_RUNS           32
#define RENDER_SETTLE_COST_FRAC_BITS 3

/* Per tile, the held frame a live rect last touched it, and whether it is
 * refined: a held frame writes only the tiles it draws, never every tile. */
typedef struct {
    uint16_t* live_at; /* per tile, row by row; quiet frames = frame - live_at, wrapping */
    bool* refined;     /* per tile, beside live_at in one allocation */
    uint16_t frame;    /* held frames aged */
    bool blank;        /* forgotten: the next age resets every tile first */
    int columns;       /* the tile grid the state is kept for */
    int rows;
    int capacity; /* tiles the allocation holds */
    /* Microseconds per refined tile with RENDER_SETTLE_COST_FRAC_BITS fractional bits, 0 until measured. */
    int32_t tile_us;
} render_settle_t;

/* Every tile unrefined and never quiet, from the next age on; the learned
 * cost and the allocation stay. Writes nothing to the tiles. */
void render_settle_forget(render_settle_t* settle);
/* Frees the tiles' state. */
void render_settle_release(render_settle_t* settle);
/* Ages each tile of a `width` x `height` picture: one any of the `count` `live`
 * rects touches is unrefined and loses its quiet frames, the others gain one.
 * A new tile grid forgets every tile first. False when the state cannot be
 * held: then no tile refines. */
bool render_settle_age(render_settle_t* settle, int width, int height, const recti_t* live, int count);
/* Consecutive held frames no live rect touched `tile`, up to RENDER_SETTLE_HOLD_MAX. */
int render_settle_quiet(const render_settle_t* settle, int tile);
/* The rect to refine this frame, in the picture's pixels, empty when no tile
 * is due. Its tiles are due or refined, and its edges due. */
recti_t render_settle_next(const render_settle_t* settle, int width, int height, render_settle_settings_t settings);
/* Marks the tiles inside `rect` refined and learns their cost. */
void render_settle_done(render_settle_t* settle, int width, int height, recti_t rect, int32_t cost_us);
/* How many tiles are refined. */
int render_settle_refined(const render_settle_t* settle);
render_settings_t render_settle_quality(const render_settings_t* live);
bool render_settle_refines(const render_settings_t* live);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Copies the tiles' state. The struct itself is in its owner's block. */
void render_settle_checkpoint_capture(checkpoint_t* saved, const render_settle_t* settle);
/* Readies the captured tiles and `restored`, the captured struct, to go into `settle`'s allocation,
 * grown when it is too small. Captured before any tiles were held, the restored grid is blank.
 * False without memory: the live grid then starts over at its next age. */
bool render_settle_checkpoint_prepare(checkpoint_t* saved, render_settle_t* restored, render_settle_t* settle);
#endif
