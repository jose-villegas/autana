/*
 * raster_internal: the raster's scratch block as its parts, and the lens it
 * draws through. Internal: render/ and any suite or host tool include it.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "math/scalar/mathi.h"
#include "render/r3d_pipeline.h"
#include "render/raster.h"

#if defined(ESP_PLATFORM)
#include "sdkconfig.h"
#endif

typedef struct {
    float depth;
    int entry;
    uint16_t cluster;
} raster_cluster_order_t;

/* One way of the data cache: addresses this far apart share a cache set. */
#if defined(ESP_PLATFORM)
#define RASTER_CACHE_WAY (CONFIG_ESP32S3_DATA_CACHE_SIZE / CONFIG_ESP32S3_DCACHE_ASSOCIATED_WAYS)
#else
#define RASTER_CACHE_WAY 8192 /* the board's 64 KB in 8 ways */
#endif

/* A raster's scratch block as its parts: the one layout, which
 * raster_scratch_bytes() sizes. The census list comes first, so it stays put
 * when the render size changes, and takes whole cache ways, so the parts
 * after it fall in the cache sets they would without it. */
typedef struct {
    r3d_pipeline_vertex_t* cs; /* mesh->vertex_count entries */
    r3d_pipeline_rows_t* rows; /* mesh->cluster_count entries */

    uint16_t* upscale;                        /* the upscale maps: destination columns, rows, then row blends */
    r3d_pipeline_work_t* work[2];             /* one block per row slice */
    float* depth_near;                        /* the census's depth scale, which a draw from its list encodes with: its
                                   * head's first field (raster_census_head_t) */
    uint16_t* culled;                         /* raster_culled_length() entries */
    r3d_pipeline_curve_row_t* visible_curves; /* one count and index list per mesh carrying curves */
    r3d_batch_draw_t* copies;
    raster_cluster_order_t* order;
    uint16_t* packed_clusters;
    int* packed_vertices;
    void* draw; /* raster-owned instance and slice state */

    union {
        gfx_target_t picture;
        GFX_TARGET_STORAGE(GFX_ATTACHMENTS_MAX) picture_storage;
    }; /* raster_picture(), every row */
} raster_buffers_t;

/* What the census's share of the scratch holds, from one walk of the
 * instances: batch copies and census list entries. */
typedef struct {
    size_t copies;
    size_t culled;
    size_t curve_rows;
    size_t ordered_clusters;
    size_t packed_clusters;
} raster_lengths_t;

raster_lengths_t raster_lengths(const raster_t* raster);

/* The head of the census's share: its depth scale, kept copies and cluster order. */
typedef struct {
    float depth_near;
    float curve_tolerance_px;
    int copy_count;
    size_t curve_segments;
    bool curve_levels;
    r3d_batch_draw_t* copies;
    const raster_cluster_order_t* order;
    int ordered_count;
} raster_census_head_t;

/* Where the census list starts, past the head. */
#define RASTER_CULLED_AT sizeof(raster_census_head_t)

/* Where the kept copies start, past the census list of `lengths`. */
static inline size_t
raster_census_copies_at(raster_lengths_t lengths) {
    return mathi_size_ceil(RASTER_CULLED_AT + (sizeof(uint16_t) * lengths.culled)
                               + (sizeof(r3d_pipeline_curve_row_t) * lengths.curve_rows),
                           _Alignof(r3d_batch_draw_t));
}

static inline size_t
raster_census_order_at(raster_lengths_t lengths) {
    return mathi_size_ceil(raster_census_copies_at(lengths) + sizeof(r3d_batch_draw_t) * lengths.copies,
                           _Alignof(raster_cluster_order_t));
}

static inline size_t
raster_census_packed_at(raster_lengths_t lengths) {
    return raster_census_order_at(lengths) + sizeof(raster_cluster_order_t) * lengths.ordered_clusters;
}

/* The census's share of scratch, rounded up to whole cache ways. */
static inline size_t
raster_culled_bytes_of(raster_lengths_t lengths) {
    return mathi_size_ceil(raster_census_packed_at(lengths)
                               + (sizeof(int) + sizeof(uint16_t)) * lengths.packed_clusters,
                           RASTER_CACHE_WAY);
}

/* raster_culled_bytes_of() for `raster`'s instances and batches. */
size_t raster_culled_bytes(const raster_t* raster);

/* The census's head: the start of `raster`'s scratch block (raster_carve()). */
static inline raster_census_head_t*
raster_census_head(const raster_t* raster) {
    return (raster_census_head_t*)raster->scratch;
}

static inline void
raster_census_place(const raster_t* raster, const raster_buffers_t* buffers) {
    raster_census_head_t* head = raster_census_head(raster);
    head->copies = buffers->copies;
    head->copy_count = 0;
    head->order = NULL;
    head->ordered_count = 0;
}

/* The kept copy entry `i` of the drawn list is, or NULL: the list is each
 * of `raster`'s instances, then the copies the last census kept. */
static inline const r3d_batch_draw_t*
raster_census_copy(const raster_t* raster, int i) {
    return i < raster->instance_count ? NULL : &raster_census_head(raster)->copies[i - raster->instance_count];
}

/* Entry `i` of the drawn list: instance `i`, or a kept copy as an instance of its own. */
static inline const r3d_instance_t*
raster_census_entry(const raster_t* raster, int i) {
    return i < raster->instance_count ? &raster->instances[i]
                                      : &raster_census_head(raster)->copies[i - raster->instance_count].instance;
}

/* The drawn list's length: the instances and the copies kept. */
static inline int
raster_census_count(const raster_t* raster) {
    return raster->instance_count + raster_census_head(raster)->copy_count;
}

/* Consecutive instances drawn with one transform and one draw fork/join:
 * as many as fit the buffers sized for the largest mesh, up to this many. */
#define RASTER_BATCH_INSTANCES    16
#define RASTER_INSERTION_SORT_MAX 64

static inline int
raster_draw_order_count(const raster_t* raster) {
    const raster_census_head_t* head = raster_census_head(raster);
    return head->order != NULL ? head->ordered_count : raster_census_count(raster);
}

/* The fewest curve runs in a set the cores share, chosen: Sponza's 18 curves (3 runs) were measured
 * cheaper culled by their owner alone than forked. */
#define RASTER_SHARED_CURVE_RUNS 4

/* The end of a draw batch in the census's draw order. A slot is a cluster
 * for an ordered draw, or an instance for a draw in census order. */
int raster_batch_end(const raster_t* raster, int first);

/* Transform fork/joins for the census, including empty batches and the clearing draw. */
static inline int
raster_batch_count(const raster_t* raster) {
    int batches = 0;
    int first = 0;
    do {
        first = raster_batch_end(raster, first);
        batches++;
    } while (first < raster_draw_order_count(raster));
    return batches;
}

/* The lens `raster` draws through: framed on its picture's shape, fitted to
 * the size it renders at, for a mesh of `position_scale`. */
void raster_lens(const raster_t* raster, const render_view_t* view, int position_scale, r3d_lens_t* lens);

/* Carved as integers, so a raster with no block yet still yields the offsets. */
static inline raster_buffers_t
raster_carve(const raster_t* raster) {
    const uintptr_t base = (uintptr_t)raster->scratch;
    uintptr_t p = base;
    raster_buffers_t b;
    b.depth_near = (float*)p;
    b.culled = (uint16_t*)(p + RASTER_CULLED_AT);
    const raster_lengths_t lengths = raster_lengths(raster);
    b.visible_curves = (r3d_pipeline_curve_row_t*)(p + RASTER_CULLED_AT + (sizeof(*b.culled) * lengths.culled));
    b.copies = (r3d_batch_draw_t*)(p + raster_census_copies_at(lengths));
    b.order = (raster_cluster_order_t*)(p + raster_census_order_at(lengths));
    const uintptr_t packed = p + raster_census_packed_at(lengths);
    b.packed_vertices = (int*)packed;
    b.packed_clusters = (uint16_t*)(packed + sizeof(int) * lengths.packed_clusters);
    p += raster_culled_bytes_of(lengths);
    const raster_capacity_t capacity = raster_capacity(raster);
    b.cs = (r3d_pipeline_vertex_t*)p;
    p += sizeof(r3d_pipeline_vertex_t) * (size_t)capacity.vertices;
    b.rows = (r3d_pipeline_rows_t*)p;
    p += sizeof(r3d_pipeline_rows_t) * (size_t)capacity.clusters;
    raster_picture(raster, &b.picture);
    p = (uintptr_t)gfx_target_carve(&b.picture, (void*)p);
    b.upscale = (uint16_t*)p;
    p += gfx_attachment_bytes(IMAGE_U16, raster->destination_width + (2 * raster->destination_height), 1);
    p = base + mathi_size_ceil((size_t)(p - base), R3D_PIPELINE_WORK_ALIGNMENT);
    b.work[0] = (r3d_pipeline_work_t*)p;
    b.work[1] = (r3d_pipeline_work_t*)(p + r3d_pipeline_work_bytes());
    b.draw = (void*)(p + (2 * r3d_pipeline_work_bytes()));
    return b;
}
