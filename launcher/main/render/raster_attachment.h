/* raster_attachment: per-pixel maps and hooks for raster pictures. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "build/build_variant.h"
#include "gfx/target/gfx_target.h"
#include "render/render_view.h"

typedef struct raster raster_t;
typedef struct r3d_span_writer r3d_span_writer_t;
typedef struct raster_attachment raster_attachment_t;

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
typedef void (*raster_hidden_report_t)(void* state, int entry, int cluster, unsigned slice);
struct r3d_curve_draw_list;
struct r3d_span_target;
#endif

struct raster_attachment {
    image_format_t format; /* zero for a view without its own pixels */
    /* Optional. A new picture's `count` pixels, before anything is drawn on them. */
    void (*clear)(const raster_attachment_t* self, const raster_t* raster, void* pixels, size_t count);
    /* Optional. Once per raster_draw(), before the first instance. */
    void (*begin)(const raster_attachment_t* self, const raster_t* raster, const render_view_t* view);
    /* Optional. Chooses `out->span`, `out->value` and `out->step` for
     * drawn-list entry `entry` (raster_drawn_at(): the instances, then
     * kept copies), or returns false to leave this attachment unwritten.
     * The writer is a function of the drawn-list entry, independent of call order. */
    bool (*writer)(const raster_attachment_t* self, int entry, r3d_span_writer_t* out);
    /* Optional. Development builds: paints `picture`'s colour from this
     * attachment. */
    void (*show)(const raster_attachment_t* self, const raster_t* raster, const gfx_target_t* picture, int index);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    /* One attachment may receive skips on the draw slice that made them. */
    raster_hidden_report_t hidden_skipped;
    /* Optional. Draws the picture's curves into `target`, to the pixels
     * r3d_curve_draw_list() draws, and writes its own attachment `index` with
     * them; `slice` is the draw slice, 0 or 1. One attachment may have it. */
    void (*curves)(const raster_attachment_t* self, const struct r3d_curve_draw_list* list,
                   const struct r3d_span_target* target, int index, int slice);
#endif
    void* state; /* the attachment's own */
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    bool curve_lod_tint; /* colour curve ribbons by their kept share */
#endif
};

/* A clear hook zeroing every byte of the attachment's pixels. */
void raster_attachment_clear_zero(const raster_attachment_t* self, const raster_t* raster, void* pixels, size_t count);

/* A span writer for a 16- or 32-bit attachment: the pixels this triangle
 * won, those whose depth is the one it filled with, take `writer->value`. */
void raster_attachment_tag(const r3d_span_writer_t* writer, const gfx_target_t* rows, int y, int x_first, int x_last,
                           int32_t z, int32_t dz);
