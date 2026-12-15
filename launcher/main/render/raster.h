/*
 * raster: r3d_instance_t meshes drawn through a view on both cores into a
 * scratch block the caller hands it, then upscaled into a destination
 * picture. One mesh is a count of one. Rendering at half the destination's
 * size quarters the pixels and halves the rows and spans.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "gfx/target/gfx_target.h"
#include "math/geometry/recti.h"
#include "math/scalar/mathi.h"
#include "render/batch/r3d_batch.h"
#include "render/r3d_instance.h"
#include "render/raster_attachment.h"
#include "render/raster_split.h"
#include "render/render_view.h"
#include "render/resolution/resolution.h"
#include "render/settings/render_settings.h"
#include "render/skin/r3d_skin_light.h"
#include "render/upscale.h"

/* The tile a partial redraw draws in: a redrawn rect is a whole number of
 * them, but where the picture's edge cuts one. The depth tiles view shows the
 * picture at this size too. */
#define RASTER_TILE      8
/* The most rects one draw redraws; render/partial merges past them. */
#define RASTER_RECTS_MAX 4

/* The RASTER_TILE tiles a pixel `rect` touches inside a `width` x `height`
 * picture, as tile columns and rows; empty when it touches none. */
static inline recti_t
raster_tiles_touched(recti_t rect, int width, int height) {
    const recti_t inside = recti_intersect(rect, (recti_t){0, 0, width, height});
    if (recti_is_empty(inside)) {
        return recti_empty();
    }
    return recti_from_edges(inside.x / RASTER_TILE, inside.y / RASTER_TILE,
                            mathi_ceil_div(recti_right(inside), RASTER_TILE),
                            mathi_ceil_div(recti_bottom(inside), RASTER_TILE));
}

struct sh_probes;
struct r3d_span_target;
struct r3d_lens;

typedef struct raster_post {
    void (*draw)(const struct r3d_span_target* target, const struct r3d_lens* lens, void* scratch, void* user);
    size_t scratch_bytes; /* scratch aligned to max_align_t; zero passes NULL */
    void* user;
} raster_post_t;

typedef struct {
    void* segments;
    int capacity;
    struct r3d_curve_clip_page* clipped[2];
} raster_curve_storage_t;

/* Releases the reusable storage first allocated when visible curves draw. */
void raster_curve_storage_free(raster_curve_storage_t* storage);

/* The caller's options; the scratch block holds everything else. */
struct raster {
    /* What is drawn: each instance in turn into the one picture, nearer ones
     * covering farther ones whichever is drawn first. One mesh is a count of
     * one. Scratch holds the largest mesh's working buffers and every instance's
     * census slot. */
    const r3d_instance_t* instances;
    int instance_count;
    /* Drawn after the instances, each as the copies its cull keeps; none
     * with a count of 0. */
    const r3d_batch_draw_t* batches;
    int batch_count;
    int width, height; /* the size drawn at */
    uint16_t clear;    /* in the pixel format r3d_span.h describes */
    /* With upscaling, colour is not cleared: raster_upscale() supplies the
     * clear colour wherever depth says nothing was drawn. */
    bool upscaled;
    /* The frame's own view: culling first sets each instance's level coarse
     * bits (render/lod/r3d_lod.h), measured in the view's output pixels
     * whatever size the picture is drawn at. A second view of the frame
     * leaves it off and draws the levels the frame picked. */
    bool picks_levels;
    /* Selects the finest cut for settle's refined tiles. The lod quality fields
     * tell render_settle_refines() whether a tile can improve. */
    bool finest_levels;
    int destination_width, destination_height;
    camera_present_t present;
    upscale_t upscale;     /* maps retained in `scratch`, rebuilt when size changes */
    raster_split_t* split; /* optional feedback retained between continuous frames */
    /* Counts frames that made picks in a live draw or census. Round 0 picks
     * every instance. Later rounds pick one share. */
    uint32_t pick_round;
    /* With lod.triangle_budget set, steers the pick's tolerance from round
     * to round; NULL picks at lod.tolerance_px. */
    struct r3d_lod_steer* steer;
    void* scratch;                         /* raster_scratch_bytes() of it */
    raster_curve_storage_t* curve_storage; /* optional, zeroed by its owner */
    /* Drawn beside colour and depth, at most GFX_ATTACHMENTS_FURTHER_MAX. */
    const raster_attachment_t* const* attachments;
    int attachment_count;
    /* NULL draws with RENDER_SETTINGS_DEFAULT. Read as they are: an owner
     * that honours the development overrides passes render_settings_tuned(). */
    const render_settings_t* settings;
    /* Rows [first_row, end_row) a draw redraws over what the last one left,
     * and the destination rows they reach an upscale; equal is every row
     * (render/partial). A draw whose depth scale moved, or whose level picks
     * changed a cut, redraws every row. */
    int first_row, end_row;
    /* Within those rows, the rects a draw redraws, rect_count of them (at
     * most RASTER_RECTS_MAX); none is every column of each row. A draw of
     * every row draws them all. */
    const recti_t* rects;
    int rect_count;
    const raster_post_t* post;
    /* Borrowed scene lighting for development overlays, valid through composition. */
    const struct sh_probes* probes;
    const r3d_skin_light_transfer_t* light_transfer;
    float tonemap_white;
};

/* What a draw uses: the raster's settings. */
static inline render_settings_t
raster_settings(const raster_t* raster) {
    static const render_settings_t defaults = RENDER_SETTINGS_DEFAULT;
    return *(raster->settings != NULL ? raster->settings : &defaults);
}

/* The viewport a view frames: destination size when upscaled, otherwise drawn size. */
static inline viewport_t
raster_viewport(const raster_t* raster, int quarter) {
    return (viewport_t){raster->upscaled ? raster->destination_width : raster->width,
                        raster->upscaled ? raster->destination_height : raster->height, quarter};
}

typedef struct {
    int clusters, triangles; /* kept by the cull and level cut; lod.triangle_budget adds curve segments */
    size_t segments_dropped; /* visible source segments beyond available draw storage */
} raster_stats_t;

/* The most vertices and clusters any mesh the raster draws has: what its
 * scratch block holds room for. */
typedef struct {
    int vertices, clusters;
} raster_capacity_t;

raster_capacity_t raster_capacity(const raster_t* raster);

/* The picture's attachments, colour and depth then `attachments`, over
 * every row, not yet carved. */
void raster_picture(const raster_t* raster, gfx_target_t* picture);

/* The picture's colour and depth from its first row, as raster_draw() left
 * them: its first two attachments. */
gfx_color_t* raster_color(const raster_t* raster);
uint16_t* raster_depth(const raster_t* raster);

/* The depth encoding's scale that picture was drawn with: a stored depth d
 * is the view depth raster_depth_near() R3D_DEPTH_NEAREST / d. Each draw
 * fits it to the nearest bound of what it kept, never under the view's
 * near_z, so far surfaces keep their depth steps (r3d_lens_set_depth_near()).
 * A backdrop's pixel reads as 1 / R3D_BACKDROP_DEPTH_GAIN times its depth. */
float raster_depth_near(const raster_t* raster);

/* Whether a census since the last draw changed a cut, the curve tolerance
 * or the depth scale, so the next draw redraws every row. */
bool raster_census_changed(const raster_t* raster);
/* Whether the last draw redrew every row, asked to or not (first_row). */
bool raster_drew_every_row(const raster_t* raster);

/* Everything a raster works in (per-vertex, per-cluster, the census list,
 * the picture's attachments and the upscale maps) as one block, from its
 * instances' meshes and size: the caller obtains it once, from any memory,
 * so none of it has to live in internal RAM. */
size_t raster_scratch_bytes(const raster_t* raster);

/* The level blend (render/lod/r3d_lod.h) of `instance` drawn through
 * `lens` for `view`: off for an instance that picks no levels, or with
 * render.lod.blend switching. */
struct r3d_lens;
struct r3d_lod_morph;
void raster_lod_morph(const raster_t* raster, const render_view_t* view, const r3d_instance_t* instance,
                      const struct r3d_lens* lens, struct r3d_lod_morph* morph);

/* The blending bits whose groups `instance` dithers, drawing both levels,
 * or NULL where it draws one level. */
const uint32_t* raster_lod_dithering(const raster_t* raster, const r3d_instance_t* instance);

/* Draws every instance through the picture basis and fit in `view`:
 * raster_census(), then raster_draw_culled(). */
raster_stats_t raster_draw(const raster_t* raster, const render_view_t* view);

/* The census list's length: for each instance and each batch copy, its kept
 * count, then a slot for each of its mesh's clusters. */
size_t raster_culled_length(const raster_t* raster);
/* How many the last census drew from: each instance where it was handed
 * over, in order, then each copy of each batch its spheres kept, as an
 * instance of its own. Writers and views number instances in this list. */
int raster_drawn_count(const raster_t* raster);
/* Entry `i` of that list. */
const r3d_instance_t* raster_drawn_at(const raster_t* raster, int i);
/* The kept copy entry `i` is, or NULL for an instance. */
const r3d_batch_draw_t* raster_drawn_copy(const raster_t* raster, int i);
/* r3d_lens_place() for where entry `i` sits: its model, and a kept copy's
 * own placement after it. */
void raster_drawn_place(const raster_t* raster, int i, struct r3d_lens* lens);
/* raster_draw()'s cull alone, through the view at its own size, into the
 * scratch block's census list, so a caller can price sizes before drawing.
 * The list holds for the same instances whatever camera draws it, at the
 * census's depth scale, so with the same lens. */
raster_stats_t raster_census(const raster_t* raster, const render_view_t* view);
/* raster_draw()'s draw alone: that list at the raster's size, through the
 * lens fitted to it. An upscaled raster may change render size with a fixed
 * destination; any other keeps the census size. Returns the number of curve segments dropped. */
size_t raster_draw_culled(const raster_t* raster, const render_view_t* view);

/* The half picture can hold the width and every drawn row, the row map
 * spreading an uneven height. */
/* Presentation reduces the chosen height; composition handles uneven row maps. */
resolution_step_t raster_present_size(resolution_step_t size, camera_present_t present);
bool raster_fits_half_picture(const raster_t* raster);
resolution_step_t raster_compose_size(const raster_t* raster);

/* Fills `destination` from what was last drawn, both cores taking
 * half the destination rows. The destination is at least the drawn size. */
void raster_upscale(raster_t* raster, uint16_t* destination, int width, int height);
/* The destination rows [first, end) of `height` an upscale of rows
 * [first_row, end_row) rewrites, the rows a filter reads beside them
 * included; the row map is the last upscale's. */
void raster_destination_rows(const raster_t* raster, int height, int* first, int* end);
/* The destination pixels of a `width` x `height` upscale that `rect` of the
 * picture rewrites, the pixels a filter reads beside them included; the maps
 * are the last upscale's. */
recti_t raster_destination_rect(const raster_t* raster, int width, int height, recti_t rect);
/* raster_upscale() of `picture` (colour and depth at the drawn size; NULL is
 * what was last drawn) through raster->upscale.filter, marking `seams`
 * (GFX_SEAM_BYTES of the destination size) where it blends; NULL marks none. */
void raster_upscale_picture(raster_t* raster, const gfx_target_t* picture, uint16_t* destination, uint8_t* seams,
                            int width, int height);
/* `area` of the last upscale's destination written again from what was last
 * drawn, at that upscale's size and with no seams; the pixels around it stay,
 * kept meanwhile in `beside`, one destination row. */
void raster_upscale_again(raster_t* raster, uint16_t* destination, recti_t area, uint16_t* beside);
