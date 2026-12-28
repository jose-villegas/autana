/*
 * framegen: a generated frame, the last drawn picture forward-warped from the
 * view it was drawn through to a later one, by its depth (docs/render/frame/Frame-Generation.md).
 * Removable as this folder plus the render context's frame generation setting.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "render/raster.h"
#include "render/render_view.h"

/* Frames shown per drawn frame with generation on: the drawn one and the one
 * generated from it. */
#define FRAMEGEN_SHOWN_PER_DRAWN 2

/* The frame cost stages a generated frame's warp and fill are timed as. */
#define FRAMEGEN_STAGE_WARP_NAME "framegen.warp"
#define FRAMEGEN_STAGE_FILL_NAME "framegen.fill"

/* The warp's own picture at the raster's size, in PSRAM: the warped colour,
 * and the depth its splats test, R3D_DEPTH_EMPTY where nothing landed; and
 * the fill's own rows, on chip. */
typedef struct {
    uint16_t* colour;
    uint16_t* depth;
    uint16_t* fill_rows;
    int width, height;
} framegen_target_t;

/* The app-heap bytes of a target; its rows are in fast RAM. */
static inline size_t
framegen_target_bytes(int width, int height) {
    return 2U * (size_t)width * (size_t)height * sizeof(uint16_t);
}

/* Allocates `out` for a raster of `width` x `height`; false, with `out` empty,
 * when there is no memory. */
bool framegen_target_alloc(framegen_target_t* out, int width, int height);
void framegen_target_free(framegen_target_t* target);

/* Warps `raster`'s colour and depth, drawn through `drawn`, to `now`: each
 * pixel lands on the nearest target pixel, the nearer point winning; the sky
 * only turns. Both cores take half the source rows. */
void framegen_warp(const raster_t* raster, const render_view_t* drawn, const render_view_t* now,
                   framegen_target_t* out);

/* Completes the generated frame in `target`, so its picture composes as a
 * drawn frame does: a one-pixel crack between two landed pixels takes the
 * one after it, and any other hole the drawn frame's pixel. `raster` keeps
 * the drawn frame. Returns the pixels the drawn frame filled. */
int framegen_fill(const raster_t* raster, const framegen_target_t* target);
