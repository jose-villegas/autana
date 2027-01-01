#include "render/raster.h"

#include <assert.h>
#include <math.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

#include "collections/mem.h"
#include "collections/sort.h"
#include "core/job.h"
#include "core/memory.h"
#include "gfx/gfx.h"
#include "profile/frame_cost.h"
#include "profile/frame_laps.h"
#include "render/batch/r3d_batch.h"
#include "render/code_layout.h"
#include "render/curve/r3d_curve_draw.h"
#include "render/lod/r3d_lod.h"
#include "render/path/r3d_path.h"
#include "render/r3d_span_internal.h"
#include "render/r3d_stages.h"
#include "render/raster_internal.h"
#include "render/upscale.h"

R3D_PATH(curve_segments_dropped, "curve.segments_dropped");

/* One instance of a batch: its lens, the clusters culling kept, where its
 * vertices and cluster rows start in the shared buffers, and its writers. */
typedef struct {
    const r3d_lit_mesh_t* mesh;
    const r3d_instance_t* instance; /* whose blend batch_blend() sets up */
    r3d_lens_t lens;
    const r3d_lod_morph_t* morph; /* NULL: it blends nothing, the plain transform and draw */
    uint16_t* visible;            /* reordered in place when it blends: the plain ones first */
    int visible_count;
    int plain_count; /* visible's first, which blend nothing; those after take the blend's copies */
    int vertex_base, cluster_base;
    int writer_count;
    r3d_span_writer_t writers[GFX_ATTACHMENTS_FURTHER_MAX];
} batch_item_t;

/* Whether `mesh` fits a batch past `*vertices` and `*clusters`, within the
 * capacities; moves them past it when it does. */
static inline __attribute__((always_inline)) bool
batch_fits(const r3d_lit_mesh_t* mesh, int vertex_capacity, int cluster_capacity, int* vertices, int* clusters) {
    if (*vertices + mesh->vertex_count > vertex_capacity || *clusters + mesh->cluster_count > cluster_capacity) {
        return false;
    }
    *vertices += mesh->vertex_count;
    *clusters += mesh->cluster_count;
    return true;
}

int
raster_batch_end(const raster_t* raster, int first) {
    const int most = raster_settings(raster).batched ? RASTER_BATCH_INSTANCES : 1;
    const raster_capacity_t capacity = raster_capacity(raster);
    const int vertex_capacity = capacity.vertices;
    const int cluster_capacity = capacity.clusters;
    int vertices = 0;
    int clusters = 0;
    int end = first;
    /* A batch holds instances or kept copies, never both. */
    if (first < raster->instance_count) {
        const raster_instance_order_t* order = raster_census_head(raster)->order;
        while (end < raster->instance_count && end - first < most) {
            const int entry = order != NULL ? order[end].entry : end;
            if (!batch_fits(raster->instances[entry].mesh, vertex_capacity, cluster_capacity, &vertices, &clusters)) {
                break;
            }
            end++;
        }
    } else {
        const int count = raster_census_count(raster);
        while (end < count && end - first < most
               && batch_fits(raster_census_copy(raster, end)->instance.mesh, vertex_capacity, cluster_capacity,
                             &vertices, &clusters)) {
            end++;
        }
    }
    return end;
}

typedef struct {
    batch_item_t items[RASTER_BATCH_INSTANCES];
    r3d_pipeline_part_t parts[RASTER_BATCH_INSTANCES];
    int count;
    int lowest_entry; /* of its items; the shares follow it through the draw order */
} batch_t;

typedef struct {
    const raster_t* raster;
    const batch_t* batch;
    int first, count; /* clusters across the batch's items, or rows */
    bool clear;       /* the first batch of a picture clears it; later ones draw over it */
    bool last;        /* the last batch's draw then draws the picture's curves in its rows */
    uint16_t* destination;
    int work_index;
    const raster_buffers_t* buffers;
    r3d_span_target_t* target;
} slice_t;

/* The picture's lens at one position scale, so instances that share it pay
 * only their placement: the draw's raster_lens() when `fitted`, else the
 * cull's, the view's own at the view's size. */
typedef struct {
    const raster_t* raster;
    const render_view_t* view;
    bool fitted;
    int position_scale; /* that of `lens`; 0 before the first */
    r3d_lens_t lens;
} picture_lens_t;

/* The picture's planes in world units and the eye's reach that
 * world_bounds_outside() takes. */
typedef struct {
    planef_t planes[PLANE_FRUSTUM_COUNT];
    float eye_reach;
    bool cull; /* the draw's settings.cull: off skips no instance */
} world_cull_t;

/* The pick a cull makes before each instance, in its picture's pixels: the
 * settings' output pixels times what the picture's focal length is to the
 * output's. */
typedef struct {
    bool picks;
    uint32_t round;            /* raster_t.pick_round */
    render_lod_settings_t lod; /* tolerance_px the steer's, when it steers */
    float floor_px;            /* lod.tolerance_px, the steer's floor, in its own pixels */
    r3d_lod_steer_t* steer;    /* set when picking within a triangle budget */
} level_pick_t;

/* One core's share of a cull: its own lens cache, pipeline work block,
 * counts and depth fit; what both read is the job's. */
typedef struct {
    raster_stats_t stats;
    r3d_depth_fit_t fit;
    size_t curve_segments;
    bool levels_changed; /* a level pick changed an instance's cut */
} cull_half_t;

typedef struct {
    const raster_t* raster;
    const render_view_t* view;
    render_settings_t settings;
    world_cull_t world;
    level_pick_t pick;
    const raster_buffers_t* buffers;
    int drawn_count;       /* the drawn list's, which both cores cull a range of */
    cull_half_t halves[2]; /* [0] this core's first instances, [1] core 1's last */
    job_range_t ranges[2]; /* job_run_range_in()'s */
    int shared_curves;
    r3d_pipeline_curve_row_t* shared_visible;
    uint16_t shared_count[2];
} cull_job_t;

typedef struct {
    const r3d_pipeline_curve_row_t* visible;
    int instance, index;
} curve_cursor_t;

typedef struct curve_job curve_job_t;

typedef struct {
    curve_job_t* job;
    int half;
} curve_work_t;

struct curve_job {
    const raster_t* raster;
    const render_view_t* view;
    r3d_curve_segment_t* segments;
    raster_curve_storage_t* storage;
    float depth_near;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    bool tint;
#endif
    curve_cursor_t cursor[2];
    int start[2], end[2], count[2];
    size_t dropped[2];
    picture_lens_t picture[2];
    r3d_lens_t lens[2];
    curve_work_t work[2];
};

typedef struct {
    union {
        batch_t batch;
        cull_job_t cull;
        curve_job_t curve_job; /* prepares both halves between the cull and the first batch */
    };

    picture_lens_t picture; /* the draw's, kept here so it is off the stack the slices run on */
    slice_t mine, other;
    r3d_span_target_t targets[2];
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    r3d_hidden_slice_t hidden[2];
    /* Keep observer entries outside the batch so the cull's lens offsets stay in reach. */
    int drawn_entries[RASTER_BATCH_INSTANCES];
#endif
    r3d_span_small_fill_t small_fill;
    bool skip_hidden; /* the view's */
    bool draw_curves;
    r3d_curve_draw_list_t curves;
    raster_curve_storage_t temporary_curves;
    render_texture_settings_t texture;
    int first_row, end_row;          /* the rows this draw redraws */
    recti_t rects[RASTER_RECTS_MAX]; /* within them, the rects it redraws; none: every column */
    int rect_count;
    /* A census since the last draw changed the curve tolerance, a cut or the depth scale. Not a
     * bool: a new scratch holds any byte, and a nonzero one only redraws. */
    uint8_t census_changed;
    bool blends;                 /* lod.blend is on: each instance's blend is set up */
    raster_split_t split_before; /* the raster's split as the last draw left it */
    raster_buffers_t buffers;    /* last: its picture storage's size varies */
} draw_work_t;

/* A kept copy's item's mesh, RASTER_BATCH_INSTANCES of them: its own, with
 * its colour set. After the draw's work in the scratch block, so the work's
 * fields stay in reach of the draw's loads. */
static inline r3d_lit_mesh_t*
copy_meshes(draw_work_t* work) {
    return (r3d_lit_mesh_t*)(work + 1);
}

_Static_assert(sizeof(draw_work_t) % _Alignof(r3d_lit_mesh_t) == 0, "copy meshes follow the draw's work");

/* Each item's blend, RASTER_BATCH_INSTANCES of them, after the copy meshes:
 * out of the draw's work, so its fields sit where a draw that blends nothing
 * has them, and a frame that blends nothing never reads them. */
static inline r3d_lod_morph_t*
batch_morphs(draw_work_t* work) {
    return (r3d_lod_morph_t*)(copy_meshes(work) + RASTER_BATCH_INSTANCES);
}

_Static_assert(sizeof(r3d_lit_mesh_t) % _Alignof(r3d_lod_morph_t) == 0, "the blends follow the copy meshes");

_Static_assert(sizeof(slice_t) <= JOB_CTX_MAX, "slice_t must fit JOB_CTX_MAX");
_Static_assert(sizeof(cull_job_t) <= sizeof(batch_t), "the cull's job takes no scratch beyond the batch's");
_Static_assert(_Alignof(draw_work_t) <= R3D_PIPELINE_WORK_ALIGNMENT, "draw work alignment");
_Static_assert(sizeof(curve_job_t) <= sizeof(batch_t), "curve jobs fit the batch scratch");

static void
transform_slice(void* ctx) {
    const slice_t* s = ctx;
    FRAME_LAP("r3d.transform.cluster");
    const raster_buffers_t b = raster_carve(s->raster);
    const int end = s->first + s->count;
    int start = 0;
    for (int k = 0; k < s->batch->count && start < end; k++) {
        const batch_item_t* item = &s->batch->items[k];
        const int lo = mathi_max(s->first, start) - start;
        const int hi = mathi_min(end, start + item->visible_count) - start;
        const int split = mathi_clamp(item->plain_count, lo, hi);
        const bool boxed = ((const draw_work_t*)b.draw)->skip_hidden;
        if (lo < split) {
            r3d_pipeline_transform(item->mesh, &item->lens, item->visible + lo, split - lo, b.cs + item->vertex_base,
                                   b.rows + item->cluster_base, boxed);
        }
        if (split < hi) {
            r3d_pipeline_transform_morphed(item->mesh, &item->lens, item->morph, item->visible + split, hi - split,
                                           b.cs + item->vertex_base, b.rows + item->cluster_base, boxed);
        }
        start += item->visible_count;
    }
    FRAME_LAP_END();
}

/* A new picture starts from the clear colour, unless upscaling supplies it. */
static void
clear_color(const raster_attachment_t* self, const raster_t* raster, void* pixels, size_t count) {
    (void)self;
    gfx_color_t* color = pixels;
    if (!raster->upscaled) {
        for (size_t i = 0; i < count; i++) {
            color[i] = raster->clear;
        }
    }
}

void
raster_attachment_clear_zero(const raster_attachment_t* self, const raster_t* raster, void* pixels, size_t count) {
    (void)raster;
    memset(pixels, 0, count * IMAGE_PITCH(self->format, 1));
}

static const raster_attachment_t color_attachment = {.format = GFX_PIXEL_FORMAT, .clear = clear_color};
static const raster_attachment_t depth_attachment = {.format = IMAGE_U16, .clear = raster_attachment_clear_zero};
_Static_assert(R3D_DEPTH_EMPTY == 0, "depth is cleared with memset");

/* Colour, depth, then the caller's, in the order raster_picture() lays them. */
static const raster_attachment_t*
attachment_at(const raster_t* raster, int index) {
    if (index == GFX_ATTACHMENT_COLOR) {
        return &color_attachment;
    }
    return index == GFX_ATTACHMENT_DEPTH ? &depth_attachment : raster->attachments[index - GFX_ATTACHMENT_FURTHER];
}

void
raster_picture(const raster_t* raster, gfx_target_t* picture) {
    assert(raster->attachment_count >= 0 && raster->attachment_count <= GFX_ATTACHMENTS_FURTHER_MAX);
    picture->first_row = 0;
    picture->count = GFX_ATTACHMENT_FURTHER + raster->attachment_count;
    for (int i = 0; i < picture->count; i++) {
        const image_format_t format = attachment_at(raster, i)->format;
        picture->attachment[i] = (image_t){NULL, format, raster->width, raster->height, 0};
    }
}

void
raster_attachment_tag(const r3d_span_writer_t* writer, const gfx_target_t* rows, int y, int x_first, int x_last,
                      int32_t z, int32_t dz) {
    const uint16_t* depth = gfx_target_depth(rows, y);
    const image_t* a = &rows->attachment[writer->attachment];
    const size_t offset = (size_t)(y - rows->first_row) * a->pitch;
    uint32_t* wide_tag = (uint32_t*)((char*)a->pixels + offset);
    uint16_t* narrow_tag = (uint16_t*)((char*)a->pixels + offset);
    /* One loop per width, so a pixel tests nothing but its depth. */
    if (a->format == IMAGE_U32) {
        for (int x = x_first; x <= x_last; x++, z += dz) {
            if ((uint16_t)(z >> R3D_DEPTH_SHIFT) == depth[x]) {
                wide_tag[x] = writer->value;
            }
        }
        return;
    }
    for (int x = x_first; x <= x_last; x++, z += dz) {
        if ((uint16_t)(z >> R3D_DEPTH_SHIFT) == depth[x]) {
            narrow_tag[x] = (uint16_t)writer->value;
        }
    }
}

gfx_color_t*
raster_color(const raster_t* raster) {
    const raster_buffers_t b = raster_carve(raster);
    return gfx_target_color(&b.picture, 0);
}

uint16_t*
raster_depth(const raster_t* raster) {
    const raster_buffers_t b = raster_carve(raster);
    return gfx_target_depth(&b.picture, 0);
}

bool
raster_census_changed(const raster_t* raster) {
    const draw_work_t* work = raster_carve(raster).draw;
    return work->census_changed != 0;
}

float
raster_depth_near(const raster_t* raster) {
    return *raster_carve(raster).depth_near;
}

static void curve_slice(const slice_t* s);

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Keep observer bookkeeping out of the draw's device stack frame. */
static __attribute__((noinline)) void
set_hidden_entry(const slice_t* s, int k) {
    draw_work_t* work = s->buffers->draw;
    work->hidden[s->work_index].entry = work->drawn_entries[k];
}
#endif

/* Clears the target's window, its columns only, in every attachment that
 * clears: the first batch of a picture starts from it. */
static void
clear_region(const raster_t* r, const r3d_span_target_t* target) {
    const int first = r3d_span_first_column(target);
    const size_t columns = (size_t)(r3d_span_end_column(target) - first);
    for (int i = 0; i < target->rows.count; i++) {
        const raster_attachment_t* a = attachment_at(r, i);
        if (a->clear == NULL) {
            continue;
        }
        const image_t* image = &target->rows.attachment[i];
        if (IMAGE_PITCH(a->format, columns) == image->pitch) {
            /* Whole rows, so the window's buffer is one run. */
            a->clear(a, r, image->pixels, columns * (size_t)image->height);
            continue;
        }
        const size_t offset = (size_t)first * IMAGE_PITCH(a->format, 1);
        for (int y = 0; y < image->height; y++) {
            a->clear(a, r, (char*)image_row(image, y) + offset, columns);
        }
    }
}

/* Aims `target` at the part of `rect` in rows [first, end) of `picture`, as
 * a row window of the rect's columns; false when they share no row. */
static bool
aim_region(r3d_span_target_t* target, const gfx_target_t* picture, int first, int end, recti_t rect) {
    const int top = mathi_max(first, rect.y);
    const int bottom = mathi_min(end, recti_bottom(rect));
    if (top >= bottom) {
        return false;
    }
    gfx_target_window(&target->rows, picture, top, bottom);
    r3d_span_set_columns(target, rect.x, recti_right(rect));
    return true;
}

/* Draws the slice's batch items, then its curves, into the target as aimed.
 * The curves leave the target set for them, so each region sets it again. */
static inline __attribute__((always_inline)) void
draw_region(const slice_t* s, r3d_span_target_t* target) {
    const raster_t* r = s->raster;
    const raster_buffers_t* b = s->buffers;
    const draw_work_t* work = b->draw;
    target->small_fill = &work->small_fill;
    target->skip_hidden = work->skip_hidden;
    r3d_span_set_texture(target, &work->texture);
    FRAME_LAP("r3d.draw.clear");
    if (s->clear) {
        clear_region(r, target);
    }
    FRAME_LAP("r3d.draw.cluster");
    for (int k = 0; k < s->batch->count; k++) {
        const batch_item_t* item = &s->batch->items[k];
        target->writers = item->writers;
        target->writer_count = item->writer_count;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
        if (target->hidden != NULL) {
            set_hidden_entry(s, k);
        }
#endif
        if (item->plain_count > 0) {
            r3d_pipeline_draw(item->mesh, &item->lens, item->visible, item->plain_count, b->cs + item->vertex_base,
                              b->rows + item->cluster_base, target, b->work[s->work_index]);
        }
        if (item->plain_count < item->visible_count) {
            r3d_pipeline_draw_blended(item->mesh, &item->lens, item->visible + item->plain_count,
                                      item->visible_count - item->plain_count, b->cs + item->vertex_base,
                                      b->rows + item->cluster_base, target, b->work[s->work_index],
                                      item->morph->dither);
        }
    }
    FRAME_LAP_END();
    curve_slice(s);
}

static void
draw_slice(void* ctx) {
    const slice_t* s = ctx;
    const raster_buffers_t* b = s->buffers;
    r3d_span_target_t* target = s->target;
    const draw_work_t* work = b->draw;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    const r3d_hidden_slice_t* hidden = &work->hidden[s->work_index];
    target->hidden = hidden->report != NULL ? hidden : NULL;
#endif
    /* Each of the draw's rects in the slice's rows, or none: every column of them. */
    for (int i = 0; i < mathi_max(work->rect_count, 1); i++) {
        const recti_t rect =
            work->rect_count == 0 ? (recti_t){0, s->first, s->raster->width, s->count} : work->rects[i];
        if (aim_region(target, &b->picture, s->first, s->first + s->count, rect)) {
            draw_region(s, target);
        }
    }
}

/* An upscale job's rows: its own type, so the draw's slice_t stays small. */
typedef struct {
    const raster_t* raster;
    int first, count;
    uint16_t* destination;
    uint8_t* seams;              /* the upscale's, or NULL */
    const gfx_target_t* picture; /* the one composed, or NULL for the raster's */
} upscale_slice_t;

static void
upscale_slice(void* ctx) {
    const upscale_slice_t* s = ctx;
    const raster_buffers_t b = raster_carve(s->raster);
    const gfx_target_t* picture = s->picture != NULL ? s->picture : &b.picture;
    if (s->raster->present != CAMERA_PRESENT_SCANLINE) {
        upscale_rows_filtered(&s->raster->upscale, picture, s->raster->clear, s->destination, s->seams, s->first,
                              s->count);
    } else {
        upscale_rows_scanlined(&s->raster->upscale, picture, s->raster->clear, s->destination, s->first, s->count);
    }
}

/* `most` grown to hold `mesh`. */
static inline raster_capacity_t
capacity_with(raster_capacity_t most, const r3d_lit_mesh_t* mesh) {
    return (raster_capacity_t){mathi_max(most.vertices, mesh->vertex_count),
                               mathi_max(most.clusters, mesh->cluster_count)};
}

raster_capacity_t
raster_capacity(const raster_t* raster) {
    raster_capacity_t most = {0, 0};
    for (int i = 0; i < raster->instance_count; i++) {
        most = capacity_with(most, raster->instances[i].mesh);
    }
    for (int i = 0; i < raster->batch_count; i++) {
        most = capacity_with(most, raster->batches[i].instance.mesh);
        const r3d_lit_mesh_t* far = raster->batches[i].batch->far;
        if (far != NULL) {
            most = capacity_with(most, far);
        }
    }
    return most;
}

static uintptr_t
raster_geometry_end(const void* draw) {
    return (uintptr_t)draw + sizeof(draw_work_t) + (sizeof(r3d_lit_mesh_t) * RASTER_BATCH_INSTANCES)
           + (sizeof(r3d_lod_morph_t) * RASTER_BATCH_INSTANCES);
}

size_t
raster_scratch_bytes(const raster_t* raster) {
    assert(raster->instance_count + raster->batch_count > 0); /* with nothing to draw it would clear nothing */
    const size_t geometry = raster_geometry_end(raster_carve(raster).draw) - (uintptr_t)raster->scratch;
    const size_t post = raster->post != NULL ? raster->post->scratch_bytes : 0;
    /* Size is queried before the allocator supplies the base address. */
    return post == 0 ? geometry : geometry + (_Alignof(max_align_t) - 1) + post;
}

/* The view's lens fitted to the size drawn at, so a render scaled more
 * in one axis than the other still shows the same view. */
RENDER_IRAM_ATTR __attribute__((noinline)) void
raster_lens(const raster_t* raster, const render_view_t* view, int position_scale, r3d_lens_t* lens) {
    r3d_lens_init(lens, view, position_scale);
    r3d_lens_fit(lens, raster->width, raster->height);
}

/* Set in place: a returned copy would be a temporary on the draw's stack. */
static void
picture_lens_init(picture_lens_t* picture, const raster_t* raster, const render_view_t* view, bool fitted) {
    picture->raster = raster;
    picture->view = view;
    picture->fitted = fitted;
    picture->position_scale = 0;
}

/* The picture's lens at `position_scale`, made into `lens`. */
static void
picture_lens_make(const picture_lens_t* picture, int position_scale, r3d_lens_t* lens) {
    if (picture->fitted) {
        raster_lens(picture->raster, picture->view, position_scale, lens);
    } else {
        r3d_lens_init(lens, picture->view, position_scale);
    }
}

static const r3d_lens_t*
picture_lens_at(picture_lens_t* picture, int position_scale) {
    if (picture->position_scale != position_scale) {
        picture_lens_make(picture, position_scale, &picture->lens);
        picture->position_scale = position_scale;
    }
    return &picture->lens;
}

/* r3d_lens_place() for drawn `instance`, kept copy `copy` when not NULL. */
static void
place(const r3d_instance_t* instance, const r3d_batch_draw_t* copy, r3d_lens_t* lens) {
    if (copy != NULL) {
        r3d_batch_copy_place(copy, lens);
    } else if (instance->model != NULL) {
        r3d_lens_place(lens, instance->model, instance->mesh->position_scale);
    }
}

static const uint32_t*
dither_blending(const r3d_lit_mesh_t* mesh, uint32_t* coarse, int blend) {
    if (blend != RENDER_LOD_BLEND_ON || coarse == NULL || !r3d_lod_dithers(mesh, blend)) {
        return NULL;
    }
    const int groups = mesh->lod_group_count;
    const uint32_t* blending = r3d_lod_blending(r3d_lod_arrived(coarse, groups), groups);
    /* No group blending this frame: the plain cull, as with lod.blend off. */
    return bits32_any(blending, BITS32_WORDS(groups)) ? blending : NULL;
}

/* The lens drawn `instance`, kept copy `copy` when not NULL, is drawn with:
 * the picture's at its mesh's scale, placed. */
static void
instance_lens(picture_lens_t* picture, const r3d_instance_t* instance, const r3d_batch_draw_t* copy, r3d_lens_t* lens) {
    *lens = *picture_lens_at(picture, instance->mesh->position_scale);
    place(instance, copy, lens);
}

/* Sets the picture's depth scale on drawn `instance`'s lens: a backdrop's
 * is R3D_BACKDROP_DEPTH_GAIN of it. */
static void
instance_depth_near(r3d_lens_t* lens, const r3d_instance_t* instance, float depth_near) {
    r3d_lens_set_depth_near(lens, instance->backdrop ? depth_near * R3D_BACKDROP_DEPTH_GAIN : depth_near);
}

/* Aims `item` at kept copy `copy` of drawn entry `instance`: its mesh,
 * written into `copy_mesh` with its colour set, and its lens. Not inlined:
 * the draw's frame stays as a batch-less draw needs it. */
static __attribute__((noinline)) void
copy_aim(picture_lens_t* picture, const r3d_batch_draw_t* copy, batch_item_t* item, r3d_lit_mesh_t* copy_mesh) {
    r3d_batch_copy_mesh(copy->batch, copy->instance.mesh, copy->copy, copy_mesh);
    item->mesh = copy_mesh;
    instance_lens(picture, &copy->instance, copy, &item->lens);
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Whether an attachment drew the curves itself. Not inlined: a view's hook stays off the draw's frame. */
static __attribute__((noinline)) bool
attachment_draws_curves(const slice_t* s, const r3d_curve_draw_list_t* list) {
    for (int i = 0; i < s->raster->attachment_count; i++) {
        const raster_attachment_t* a = s->raster->attachments[i];
        if (a->curves != NULL) {
            a->curves(a, list, s->target, GFX_ATTACHMENT_FURTHER + i, s->work_index);
            return true;
        }
    }
    return false;
}
#endif

static __attribute__((noinline)) void
curve_slice(const slice_t* s) {
    const draw_work_t* work = s->buffers->draw;
    const r3d_curve_draw_list_t* list = &work->curves;
    if (!s->last || list->count == 0) {
        return;
    }
    r3d_span_target_t* target = s->target;
    R3D_PATH_CURVES(true);
    target->skip_hidden = false;
    target->writer_count = 0;
    target->clear = s->raster->clear;
    FRAME_LAP(R3D_CURVE_FILL_LAP);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    if (!attachment_draws_curves(s, list)) {
        r3d_curve_draw_list(list, target);
    }
#else
    r3d_curve_draw_list(list, target);
#endif
    R3D_PATH_CURVES(false);
    FRAME_LAP_END();
}

/* The cull's per-instance helpers below are inlined into each caller: the
 * batches call some of them too, and out of line they would cost the
 * instances' loop a call each. */
static inline __attribute__((always_inline)) int
cull_instance(const r3d_lit_mesh_t* mesh, uint32_t* coarse, bool culls, const r3d_lens_t* lens, int blend,
              uint16_t* out, raster_stats_t* stats, r3d_pipeline_work_t* work, r3d_depth_fit_t* fit) {
    const uint32_t* blending = dither_blending(mesh, coarse, blend);
    int visible = 0;
    if (culls && blending == NULL) {
        visible = r3d_pipeline_cull(mesh, lens, coarse, out, work, fit);
    } else if (culls) {
        visible = r3d_pipeline_cull_blending(mesh, lens, coarse, blending, out, work, fit);
    } else {
        visible = r3d_lod_list_drawn(mesh, coarse, blending, out, mesh->cluster_count);
    }
    stats->clusters += visible;
    for (int i = 0; i < visible; i++) {
        stats->triangles += mesh->clusters[out[i]].triangle_count;
    }
    return visible;
}

/* Rounding moves a plane test by about 2^-23 of the coordinates it adds up, so
 * a world box grown by this share of its farthest coordinate and the eye's is
 * never rejected where the instance's own root box, tested in mesh ticks
 * through its placed lens, is kept. */
#define WORLD_SLACK (1.0F / 1024.0F)

/* Whether `box`, in world units, is wholly outside one of `planes`, the
 * picture's lens at a position scale of 1 through r3d_lens_frustum(), once
 * grown by WORLD_SLACK; `eye_reach` is the view position's largest
 * coordinate, in magnitude. */
static inline __attribute__((always_inline)) bool
world_bounds_outside(box3f_t box, const planef_t planes[PLANE_FRUSTUM_COUNT], float eye_reach) {
    const float coords[] = {box.lo.x, box.lo.y, box.lo.z, box.hi.x, box.hi.y, box.hi.z};
    float reach = eye_reach;
    for (size_t i = 0; i < sizeof coords / sizeof coords[0]; i++) {
        reach = mathf_max(reach, mathf_abs(coords[i]));
    }
    const float s = reach * WORLD_SLACK;
    const box3f_t grown = {vec3f_sub(box.lo, (vec3f_t){s, s, s}), vec3f_add(box.hi, (vec3f_t){s, s, s})};
    unsigned mask = (1U << PLANE_FRUSTUM_COUNT) - 1U;
    return box3f_outside_planes(grown, planes, PLANE_FRUSTUM_COUNT, &mask);
}

static RENDER_IRAM_ATTR void
world_cull_init(world_cull_t* world, picture_lens_t* picture, const render_view_t* view, bool cull) {
    world->cull = cull;
    r3d_lens_frustum(picture_lens_at(picture, 1), world->planes);
    const vec3f_t eye = view->position;
    world->eye_reach = mathf_max(mathf_abs(eye.x), mathf_max(mathf_abs(eye.y), mathf_abs(eye.z)));
}

/* Whether culling skips `instance` whole: its world box is outside the picture. */
static inline __attribute__((always_inline)) bool
world_cull_skips(const world_cull_t* world, const r3d_instance_t* instance) {
    return world->cull && instance->world_bounds != NULL
           && world_bounds_outside(*instance->world_bounds, world->planes, world->eye_reach);
}

const uint32_t*
raster_lod_dithering(const raster_t* raster, const r3d_instance_t* instance) {
    return dither_blending(instance->mesh, instance->lod_coarse, raster_settings(raster).lod.blend);
}

/* The settings measure in output pixels; `lens` draws at its fitted size:
 * its pixels per output pixel. */
static float
drawn_scale(const r3d_lens_t* lens, const render_view_t* view) {
    /* Library call: one divide, once per frame in the cull setup. */
    return mathf_max(lens->focal_x, lens->focal_y) / mathf_max(view->lens.fx, view->lens.fy);
}

/* The picture uses the current pick's limits even when its completed round
 * has already steered the next pick. */
static RENDER_IRAM_ATTR __attribute__((noinline)) render_lod_settings_t
picture_lod_settings(const raster_t* raster, const render_lod_settings_t* configured, float drawn, bool picking) {
    /* Library call: one LOD settings copy, once per frame in the cull setup. */
    render_lod_settings_t lod = *configured;
    if (raster->steer != NULL && lod.triangle_budget > 0) {
        r3d_lod_steer_t* steer = raster->steer;
        if (picking) {
            const float floor = mathf_max(lod.tolerance_px, r3d_lod_bin_edge(0));
            steer->picked_tolerance_px = steer->tolerance_px;
            steer->picked_coverage_permille = r3d_lod_steer_coverage(steer->tolerance_px, floor, lod.coverage_permille);
        }
        lod.tolerance_px = steer->picked_tolerance_px;
        lod.coverage_permille = steer->picked_coverage_permille;
    }
    lod.tolerance_px *= drawn;
    lod.hysteresis_px *= drawn;
    lod.blend_px *= drawn;
    return lod;
}

void
raster_lod_morph(const raster_t* raster, const render_view_t* view, const r3d_instance_t* instance,
                 const r3d_lens_t* lens, r3d_lod_morph_t* morph) {
    const render_settings_t settings = raster_settings(raster);
    const render_lod_settings_t lod = picture_lod_settings(raster, &settings.lod, drawn_scale(lens, view), false);
    r3d_lod_morph_init(morph, instance->mesh, lens, &lod, instance->lod_coarse,
                       instance->lod_coarse != NULL && settings.lod.blend == RENDER_LOD_BLEND_ON);
}

/* Whether culling skips a sphere, in world units, whole. */
static bool
world_cull_skips_sphere(const world_cull_t* world, spheref_t sphere) {
    return world->cull && world_bounds_outside(spheref_bounds(sphere), world->planes, world->eye_reach);
}

/* The placement scales spheres and model-space errors uniformly. */
static float
model_scale(const mat4f_t* model) {
    if (model == NULL) {
        return 1.0F;
    }
    const vec3f_t x = {model->m[0][0], model->m[1][0], model->m[2][0]};
    return vec3f_length(x);
}

static spheref_t
placed_sphere(const mat4f_t* model, spheref_t sphere, float scale) {
    if (model != NULL) {
        sphere.centre = mat4f_apply(model, sphere.centre);
        sphere.radius *= scale;
    }
    return sphere;
}

static inline bool
level_pick_due(const level_pick_t* pick, int index) {
    const int every = pick->lod.pick_every;
    return every <= 1 || pick->round == 0 || ((uint32_t)index + pick->round) % (uint32_t)every == 0;
}

/* Whether kept copy `kept` draws its batch's impostor: its far error,
 * projected at its sphere, inside the LOD band its rung bit holds it to.
 * A finest cut draws geometry and keeps the bit for the next live frame.
 * Writes core 0's half alone, as the copies are placed before the cull splits. */
static bool
pick_far(cull_job_t* job, r3d_batch_draw_t* kept, vec3f_t centre, float radius, float error, int index) {
    if (job->raster->finest_levels) {
        return false;
    }
    const r3d_batch_t* batch = kept->batch;
    const bool was_far = bits32_get(batch->rungs, (size_t)kept->copy);
    if (!job->pick.picks) {
        return was_far;
    }
    const float nearest = r3d_lod_nearest(vec3f_sub(centre, job->view->position), radius, job->view->lens.near_z);
    const bool far = error < r3d_lod_limit_px(&job->pick.lod, was_far) * nearest;
    if (bits32_put(batch->rungs, (size_t)kept->copy, far)) {
        job->halves[0].levels_changed = true;
    }
    if (far && job->pick.steer != NULL && level_pick_due(&job->pick, index)) {
        r3d_lod_histogram_t* histogram = &job->pick.steer->halves[0];
        const int finest = r3d_lod_finest_triangles(kept->instance.mesh);
        histogram->finest += finest;
        r3d_lod_histogram_add(histogram, error / nearest, finest - batch->far->triangle_count);
    }
    return far;
}

/* Copy `copy` of `draw`'s batch as a drawn instance: the batch's draw with
 * its own coarse bits, read by its index. */
static inline void
keep_copy(const r3d_batch_draw_t* draw, r3d_batch_draw_t* kept, int copy) {
    const r3d_batch_t* batch = draw->batch;
    *kept = *draw;
    kept->instance.world_bounds = NULL;
    kept->instance.lod_coarse =
        batch->lod_coarse != NULL ? batch->lod_coarse + ((size_t)copy * batch->lod_words) : NULL;
    kept->copy = copy;
}

/* Appends to `copies` each copy of `draw`'s batch whose chunk's sphere and
 * own are not outside the picture; returns how many there are now. A copy's
 * sphere needs only its place, so a copy is read no further until it is kept. */
static int
expand_batch(cull_job_t* job, const r3d_batch_draw_t* draw, r3d_batch_draw_t* copies, int count, float focal) {
    const r3d_batch_t* batch = draw->batch;
    /* With lod.far off no rung bit is read or written, so turning it back on
     * starts each copy from the bit it last had: the next pick moves it. */
    const bool far_enabled = job->settings.lod.far;
    const mat4f_t* model = draw->instance.model;
    const float scale = model_scale(model);
    const float cull_radius = mathf_max(batch->copy_radius, batch->far_radius);
    const float lod_radius = batch->copy_radius * scale;
    const float error = batch->far_error * scale * focal;
    for (int c = 0; c < batch->chunk_count; c++) {
        if (world_cull_skips_sphere(&job->world, placed_sphere(model, r3d_batch_chunk_sphere(batch, c), scale))) {
            continue;
        }
        const int end = mathi_min((c + 1) * R3D_BATCH_CHUNK_COPIES, batch->copy_count);
        for (int copy = c * R3D_BATCH_CHUNK_COPIES; copy < end; copy++) {
            const spheref_t local = {r3d_batch_copy_position(batch, copy), cull_radius};
            const spheref_t sphere = placed_sphere(model, local, scale);
            if (!world_cull_skips_sphere(&job->world, sphere)) {
                r3d_batch_draw_t* kept = &copies[count++];
                keep_copy(draw, kept, copy);
                const int index = job->raster->instance_count + count - 1;
                if (far_enabled && batch->far != NULL && pick_far(job, kept, sphere.centre, lod_radius, error, index)) {
                    kept->instance.mesh = batch->far;
                    kept->instance.lod_coarse = NULL;
                }
            }
        }
    }
    return count;
}

/* Keeps, after the instances in the drawn list, each batch's copies its
 * spheres keep, none when its world box is outside; the caller has checked
 * there are batches. Not inlined: the batches' locals stay off the cull's
 * frame, and its code in flash, as a frame without batches never calls it. */
static __attribute__((noinline)) void
expand_batches(cull_job_t* job, const r3d_lens_t* lens) {
    const raster_t* raster = job->raster;
    const float focal = mathf_max(lens->focal_x, lens->focal_y);
    raster_census_head_t* head = raster_census_head(raster);
    int count = 0;
    for (int i = 0; i < raster->batch_count; i++) {
        if (!world_cull_skips(&job->world, &raster->batches[i].instance)) {
            count = expand_batch(job, &raster->batches[i], head->copies, count, focal);
        }
    }
    head->copy_count = count;
}

static RENDER_IRAM_ATTR level_pick_t
level_pick_init(const raster_t* raster, picture_lens_t* picture, const render_view_t* view,
                const render_lod_settings_t* lod) {
    const float drawn = drawn_scale(picture_lens_at(picture, 1), view);
    level_pick_t pick = {raster->picks_levels, raster->pick_round, *lod, lod->tolerance_px, NULL};
    if (pick.picks && raster->steer != NULL && lod->triangle_budget > 0) {
        pick.steer = raster->steer;
        /* The steer's floor is at least the first bin's edge: the cap rises
         * from it, and the steer can fall back to it. */
        pick.floor_px = mathf_max(pick.floor_px, r3d_lod_bin_edge(0));
        /* A steer below the floor was never started, or the floor rose past it. */
        if (pick.round == 0 || pick.steer->tolerance_px < pick.floor_px) {
            r3d_lod_steer_reset(pick.steer, pick.floor_px);
        }
        /* Library call: one steering unit divide, once per frame in the cull setup. */
        pick.steer->halves[0].unit = 1.0F / drawn;
        pick.steer->halves[1].unit = pick.steer->halves[0].unit;
    }
    pick.lod = picture_lod_settings(raster, lod, drawn, pick.steer != NULL);
    /* Library call: one pick result copy, once per frame in the cull setup. */
    return pick;
}

/* A curve cut follows the mesh group's state in the same allocation. */
static inline uint32_t*
curve_levels(const r3d_instance_t* instance, bool enabled) {
    return enabled && instance->lod_coarse != NULL && instance->mesh->curve_errors != NULL
               ? instance->lod_coarse + R3D_LOD_STATE_WORDS(instance->mesh->lod_group_count)
               : NULL;
}

/* A culled instance keeps its level flags. Pick all visible instances in
 * round zero, then the share due each frame. `curves` says its curves draw:
 * without a `curve_state` to cut them, a `histogram` takes them all finest. */
static inline __attribute__((always_inline)) bool
level_pick(const level_pick_t* pick, int index, const r3d_instance_t* instance, const r3d_lens_t* lens,
           r3d_lod_histogram_t* histogram, bool curves, uint32_t* curve_state) {
    if (!pick->picks || !level_pick_due(pick, index)) {
        return false;
    }
    const bool curves_changed =
        curve_state != NULL && r3d_lod_pick_curves(instance->mesh, lens, &pick->lod, curve_state, histogram);
    if (histogram != NULL && curves && curve_state == NULL) {
        histogram->finest += R3D_CURVE_SEGMENT_TRIANGLES * r3d_curve_segment_count(r3d_lit_mesh_curves(instance->mesh));
    }
    if (instance->lod_coarse != NULL && instance->mesh->lod_group_count > 0) {
        return curves_changed
               | r3d_lod_pick(instance->mesh, lens, &pick->lod, instance->lod_coarse,
                              pick->lod.blend == RENDER_LOD_BLEND_ON, histogram);
    }
    if (histogram != NULL) {
        histogram->finest += r3d_lod_finest_triangles(instance->mesh); /* drawn whatever the tolerance */
    }
    return curves_changed;
}

static inline size_t
raster_curve_rows(const r3d_lit_mesh_t* mesh) {
    return mesh->curve_count != 0 ? 1 + (size_t)mesh->curve_count : 0;
}

static void
cull_list_seek(const raster_t* raster, int from, uint16_t** culled, r3d_pipeline_curve_row_t** visible) {
    for (int i = 0; i < mathi_min(from, raster->instance_count); i++) {
        const r3d_lit_mesh_t* mesh = raster->instances[i].mesh;
        *culled += 1 + (size_t)mesh->cluster_count;
        *visible += raster_curve_rows(mesh);
    }
    for (int i = raster->instance_count; i < from; i++) {
        *culled += 1 + (size_t)raster_census_copy(raster, i)->instance.mesh->cluster_count;
    }
}

/* The picture pixels a ribbon widened to its least width can reach past the fitted frustum, in lens rows. */
static float
curve_row_padding(const raster_t* raster, const r3d_lens_t* lens) {
    return R3D_CURVE_MIN_WIDTH_PX * (float)lens->height / (float)raster->height;
}

static void
cull_curve_list(cull_job_t* job, const r3d_lit_mesh_t* mesh, const r3d_lens_t* lens, r3d_pipeline_work_t* block,
                r3d_depth_fit_t* fit, r3d_pipeline_curve_row_t* visible, cull_half_t* mine, uint32_t* state) {
    FRAME_LAP("r3d.cull.curve");
    const float row_padding = curve_row_padding(job->raster, lens);
    visible->index = (uint16_t)r3d_pipeline_fit_curves(mesh, lens, block, fit, row_padding, visible + 1,
                                                       &mine->curve_segments, state, 0, mesh->curve_count);
    FRAME_LAP("r3d.cull.walk");
}

static inline __attribute__((always_inline)) void
cull_admitted(cull_job_t* job, picture_lens_t* picture, const r3d_instance_t* instance, const r3d_batch_draw_t* copy,
              int i, cull_half_t* mine, r3d_pipeline_work_t* block, r3d_lod_histogram_t* histogram, uint16_t* culled,
              r3d_pipeline_curve_row_t* visible, bool curves) {
    const raster_t* raster = job->raster;
    r3d_depth_fit_t* fit = job->settings.depth_fit && !raster->finest_levels ? &mine->fit : NULL;
    r3d_lens_t lens;
    instance_lens(picture, instance, copy, &lens);
    uint32_t* curve_state = curve_levels(instance, curves && raster_census_head(raster)->curve_levels);
    if (curve_state != NULL) {
        FRAME_LAP("r3d.cull.curve");
        r3d_pipeline_mark_curve_runs(instance->mesh, &lens, block, curve_row_padding(raster, &lens), curve_state);
    }
    FRAME_LAP("r3d.cull.pick");
    if (copy == NULL || instance->mesh != copy->batch->far) {
        mine->levels_changed |= level_pick(&job->pick, i, instance, &lens, histogram, curves, curve_state);
    }
    FRAME_LAP("r3d.cull.walk");
    uint32_t* coarse = raster->finest_levels ? NULL : instance->lod_coarse;
    culled[0] = (uint16_t)cull_instance(instance->mesh, coarse, job->settings.cull, &lens, job->settings.lod.blend,
                                        culled + 1, &mine->stats, block, fit);
    if (curves && i == job->shared_curves) {
        job->shared_visible = visible;
    } else if (curves) {
        cull_curve_list(job, instance->mesh, &lens, block, fit, visible, mine, curve_state);
    }
}

/* Culls instances [from, to) into their places in the census list: an
 * instance's list starts after every earlier one's count and clusters. */
static void
cull_slice(void* ctx, int from, int to) {
    cull_job_t* job = ctx;
    FRAME_LAP("r3d.cull.walk");
    const raster_t* raster = job->raster;
    const int half = from == 0 ? 0 : 1;
    cull_half_t* mine = &job->halves[half];
    r3d_pipeline_work_t* block = job->buffers->work[half];
    r3d_lod_histogram_t* histogram = job->pick.steer != NULL ? &job->pick.steer->halves[half] : NULL;
    uint16_t* culled = job->buffers->culled;
    r3d_pipeline_curve_row_t* visible = job->buffers->visible_curves;
    cull_list_seek(raster, from, &culled, &visible);
    picture_lens_t picture;
    picture_lens_init(&picture, raster, job->view, false);
    for (int i = from; i < to; i++) {
        const r3d_batch_draw_t* copy = raster_census_copy(raster, i);
        const r3d_instance_t* instance = copy == NULL ? &raster->instances[i] : &copy->instance;
        const bool has_curves = copy == NULL && instance->mesh->curve_count != 0;
        const bool curves = job->settings.curves && has_curves;
        const bool skip = world_cull_skips(&job->world, instance);
        if (has_curves) {
            visible->index = 0;
        }
        if (skip) {
            culled[0] = 0;
        } else {
            cull_admitted(job, &picture, instance, copy, i, mine, block, histogram, culled, visible, curves);
        }
        culled += 1 + (size_t)instance->mesh->cluster_count;
        if (has_curves) {
            visible += raster_curve_rows(instance->mesh);
        }
    }
    FRAME_LAP_END();
}

static void
cull_shared_curves(void* ctx, int first, int end) {
    cull_job_t* job = ctx;
    const int half = first != 0;
    cull_half_t* mine = &job->halves[half];
    const raster_t* raster = job->raster;
    const r3d_instance_t* instance = &raster->instances[job->shared_curves];
    picture_lens_t picture;
    picture_lens_init(&picture, raster, job->view, false);
    r3d_lens_t lens;
    instance_lens(&picture, instance, NULL, &lens);
    const float padding = curve_row_padding(raster, &lens);
    r3d_depth_fit_t* fit = job->settings.depth_fit && !raster->finest_levels ? &mine->fit : NULL;
    uint32_t* state = curve_levels(instance, raster_census_head(raster)->curve_levels);
    FRAME_LAP("r3d.cull.curve");
    job->shared_count[half] =
        (uint16_t)r3d_pipeline_fit_curves(instance->mesh, &lens, job->buffers->work[half], fit, padding,
                                          job->shared_visible + 1 + first, &mine->curve_segments, state, first, end);
    FRAME_LAP_END();
}

/* The largest set can dominate the instance split. Share it after its owner picks its LOD, once it holds
 * RASTER_SHARED_CURVE_RUNS runs. */
static int
shared_curve_instance(const raster_t* raster) {
    size_t total = 0;
    int largest = 0;
    int instance = -1;
    for (int i = 0; i < raster->instance_count; i++) {
        const int curves = raster->instances[i].mesh->curve_count;
        total += (size_t)curves;
        if (curves > largest) {
            largest = curves;
            instance = i;
        }
    }
    return largest >= RASTER_SHARED_CURVE_RUNS * R3D_CURVE_RUN && (size_t)largest > total / 2 ? instance : -1;
}

static void
join_shared_curves(cull_job_t* job) {
    const int count = job->raster->instances[job->shared_curves].mesh->curve_count;
    job->shared_count[0] = job->shared_count[1] = 0;
    (void)job_run_range_in(NULL, cull_shared_curves, job, count, job->ranges);
    r3d_pipeline_curve_row_t* visible = job->shared_visible + 1;
    memmove(visible + job->shared_count[0], visible + job->ranges[1].from, job->shared_count[1] * sizeof(*visible));
    job->shared_visible->index = job->shared_count[0] + job->shared_count[1];
}

/* Sets up the cull's job in the draw's scratch: what both cores read, and
 * each one's empty counts and depth fit. Out of line, so none of it is on
 * the stack the steered cull runs from. */
static RENDER_IRAM_ATTR __attribute__((noinline)) void
cull_begin(draw_work_t* work, const raster_t* raster, const render_view_t* view) {
    cull_job_t* job = &work->cull;
    job->raster = raster;
    job->view = view;
    /* Library call: one raster settings copy, once per frame in the cull setup. */
    job->settings = raster_settings(raster);
    job->buffers = &work->buffers;
    picture_lens_t* picture = &work->picture;
    picture_lens_init(picture, raster, view, false);
    world_cull_init(&job->world, picture, view, job->settings.cull);
    job->shared_visible = NULL;
    /* Library call: one level pick copy, once per frame in the cull setup. */
    job->pick = level_pick_init(raster, picture, view, &job->settings.lod);
    for (int h = 0; h < 2; h++) {
        job->halves[h] = (cull_half_t){.fit = {view->lens.near_z, INFINITY}};
    }
    if (raster->batch_count != 0) { /* placing the copies walks every instance */
        expand_batches(job, picture_lens_at(picture, 1));
    }
    job->drawn_count = raster_census_count(raster);
}

static inline bool
instance_nearer(raster_instance_order_t a, raster_instance_order_t b) {
    return a.depth < b.depth;
}

SORT_DEFINE_INSERTION(instance_order, raster_instance_order_t, instance_nearer)

static int
instance_order_compare(const void* first, const void* second) {
    const raster_instance_order_t* a = first;
    const raster_instance_order_t* b = second;
    if (instance_nearer(*a, *b)) {
        return -1;
    }
    if (instance_nearer(*b, *a)) {
        return 1;
    }
    return a->entry - b->entry;
}

/* From this many kept boxes an instance keys on their upper median depth, otherwise on the nearest. */
#define INSTANCE_ORDER_OUTLIER_BOXES 3

/* Splits depths[first..last] around `pivot`: returns the end of the low part, the high part starts at *high. */
static int
partition_depths(float* depths, int first, int last, float pivot, int* high) {
    int left = first;
    int right = last;
    while (left <= right) {
        while (depths[left] < pivot) {
            left++;
        }
        while (depths[right] > pivot) {
            right--;
        }
        if (left <= right) {
            const float swap = depths[left];
            depths[left++] = depths[right];
            depths[right--] = swap;
        }
    }
    *high = left;
    return right;
}

static float
upper_median(float* depths, int count) {
    const int middle = count / 2;
    int first = 0;
    int last = count - 1;
    while (first < last) {
        const float pivot = depths[(first + last) / 2];
        int left;
        const int right = partition_depths(depths, first, last, pivot, &left);
        if (middle <= right) {
            last = right;
        } else if (middle >= left) {
            first = left;
        } else {
            return pivot;
        }
    }
    return depths[middle];
}

/* The instance's sort depth over its kept cluster boxes `culled[1..culled[0]]`. */
static float
instance_order_depth(draw_work_t* work, const r3d_instance_t* instance, const uint16_t* culled) {
    r3d_lens_t lens;
    instance_lens(&work->picture, instance, NULL, &lens);
    const planef_t plane = r3d_lens_depth_plane(&lens);
    /* Rows are unused until transform and follow the float-aligned vertex array. */
    _Static_assert(sizeof(r3d_pipeline_rows_t) >= sizeof(float), "one depth per cluster");
    float* depths = (float*)(void*)work->buffers.rows;
    const int count = culled[0];
    for (int c = 0; c < count; c++) {
        const box3f_t bounds = box3f_from_box3s(instance->mesh->clusters[culled[c + 1]].bounds, 1.0F);
        depths[c] = box3f_plane_distance_min(bounds, plane);
    }
    if (count < INSTANCE_ORDER_OUTLIER_BOXES) {
        return count == 1 ? depths[0] : mathf_min(depths[0], depths[1]);
    }
    return upper_median(depths, count);
}

static __attribute__((noinline)) void
order_instances(const raster_t* raster, draw_work_t* work) {
    raster_instance_order_t* order = work->buffers.order;
    uint16_t* culled = work->buffers.culled;
    const int count = raster->instance_count;
    for (int i = 0; i < count; i++) {
        const r3d_instance_t* instance = &raster->instances[i];
        /* A backdrop surrounds the eye. Draw it after foreground depth can hide its clusters. */
        const float depth =
            culled[0] != 0 && !instance->backdrop ? instance_order_depth(work, instance, culled) : INFINITY;
        order[i] = (raster_instance_order_t){.culled = culled, .depth = depth, .entry = i};
        culled += 1 + (size_t)instance->mesh->cluster_count;
    }
    if (count <= RASTER_INSERTION_SORT_MAX) {
        instance_order_sort(order, (size_t)count);
    } else {
        qsort(order, (size_t)count, sizeof *order, instance_order_compare);
    }
    raster_census_head(raster)->order = order;
}

/* Adds both cores' counts to `stats`, ORs their level changes into
 * `levels_changed`, and returns the nearer depth fit, or near_z when nothing
 * was kept. */
static __attribute__((noinline)) float
cull_end(const cull_job_t* job, raster_stats_t* stats, bool* levels_changed, float near_z) {
    float depth_near = INFINITY;
    for (int h = 0; h < 2; h++) {
        stats->clusters += job->halves[h].stats.clusters;
        stats->triangles += job->halves[h].stats.triangles;
        *levels_changed |= job->halves[h].levels_changed;
        depth_near = mathf_min(depth_near, job->halves[h].fit.depth_near);
    }
    return depth_near < INFINITY ? depth_near : near_z;
}

/* Ends the frame's share of a steered pick's round: the round is done once
 * every instance has had its turn. */
static __attribute__((noinline)) void
steer_end(const level_pick_t* pick, int drawn) {
    const int every = pick->lod.pick_every;
    const bool done = every <= 1 || pick->round == 0 || pick->steer->frames + 1 >= every;
    r3d_lod_steer_frame(pick->steer, pick->floor_px, pick->lod.triangle_budget, drawn, done);
}

/* Culls every instance into the census list, both cores each a range of
 * instances, and returns the depth scale the picture is drawn with: the fit
 * of the nearest bound of what was kept, and near_z when nothing was. The
 * fit's power of two keeps the scale still while the bound drifts, so ties
 * do not flip from frame to frame, and the same at every size. Inlined with
 * its job in the draw's scratch, it adds nothing to the draw's frame. */
static inline __attribute__((always_inline)) float
cull_instances(const raster_t* raster, const render_view_t* view, raster_stats_t* stats, draw_work_t* work) {
    FRAME_LAP("r3d.cull.split");
    raster_census_head(raster)->curve_levels = raster->picks_levels && !raster->finest_levels;
    raster_census_place(raster, &work->buffers);
    cull_begin(work, raster, view);
    work->cull.shared_curves = work->cull.settings.curves ? shared_curve_instance(raster) : -1;
    int16_t* share = raster->split != NULL ? &raster->split->cull_offset : NULL;
    (void)job_run_range_in(share, cull_slice, &work->cull, work->cull.drawn_count, work->cull.ranges);
    FRAME_LAP_SINCE("r3d.cull.wait");
    if (work->cull.shared_visible != NULL) {
        join_shared_curves(&work->cull);
    }
    FRAME_LAP("r3d.cull.split");
    bool levels_changed = false;
    const float depth_near = cull_end(&work->cull, stats, &levels_changed, view->lens.near_z);
    if (view->skip_hidden && raster->instance_count > 1) {
        order_instances(raster, work);
    }
    raster_census_head_t* head = raster_census_head(raster);
    head->curve_segments = work->cull.halves[0].curve_segments + work->cull.halves[1].curve_segments;
    /* The head keeps the live cut: a finest draw refines its own rows and leaves the kept ones as they are. */
    if (!raster->finest_levels) {
        const float tolerance = work->cull.pick.lod.tolerance_px;
        work->census_changed |= levels_changed || (head->curve_segments != 0 && head->curve_tolerance_px != tolerance);
        head->curve_tolerance_px = tolerance;
    }
    if (work->cull.pick.steer != NULL) {
        const size_t curve_triangles = R3D_CURVE_SEGMENT_TRIANGLES * head->curve_segments;
        steer_end(&work->cull.pick, stats->triangles + (int)curve_triangles);
    }
    FRAME_LAP_END();
    return depth_near;
}

static void
curve_cursor_seek(const raster_t* raster, curve_cursor_t* cursor) {
    while (cursor->instance < raster->instance_count) {
        const size_t rows = raster_curve_rows(raster->instances[cursor->instance].mesh);
        if (rows != 0) {
            if (cursor->index < cursor->visible->index) {
                return;
            }
            cursor->visible += rows;
        }
        cursor->instance++;
        cursor->index = 0;
    }
}

static inline r3d_pipeline_curve_row_t
curve_cursor_row(const curve_cursor_t* cursor) {
    return cursor->visible[1 + cursor->index];
}

static void
curve_setup_slice(void* ctx) {
    const curve_work_t* work = ctx;
    const int half = work->half;
    curve_job_t* job = work->job;
    const raster_t* raster = job->raster;
    FRAME_LAP("r3d.curve.setup");
    curve_cursor_t cursor = job->cursor[half];
    picture_lens_t* picture = &job->picture[half];
    picture_lens_init(picture, raster, job->view, true);
    r3d_lens_t* lens = &job->lens[half];
    int installed = -1;
    r3d_curve_clip_t clip = {.next = &job->storage->clipped[half]};
    const raster_census_head_t* head = raster_census_head(raster);
    r3d_curve_prepare_t setup = {.lens = lens,
                                 .tolerance_px = raster->finest_levels ? 0.0F : head->curve_tolerance_px,
                                 .dropped = &job->dropped[half],
                                 .clip = &clip};
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    setup.tint = job->tint;
#endif
    int count = 0;
    for (int slot = job->start[half]; slot < job->end[half];) {
        const r3d_instance_t* instance = &raster->instances[cursor.instance];
        if (cursor.instance != installed) {
            instance_lens(picture, instance, NULL, lens);
            instance_depth_near(lens, instance, job->depth_near);
            setup.radius_scale = r3d_curve_radius_scale(lens);
            setup.state = curve_levels(instance, head->curve_levels);
            installed = cursor.instance;
        }
        const r3d_curve_set_t set = r3d_lit_mesh_curves(instance->mesh);
        const r3d_pipeline_curve_row_t row = curve_cursor_row(&cursor);
        const int capacity = mathi_min(row.segments, job->end[half] - slot);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
        setup.kept_knots = row.segments + 1;
#endif
        count += r3d_curve_prepare(set, row.index, &setup, job->segments + job->start[half] + count, capacity);
        slot += capacity;
        cursor.index++;
        curve_cursor_seek(raster, &cursor);
    }
    job->count[half] = count;
    FRAME_LAP_END();
}

void
raster_curve_storage_free(raster_curve_storage_t* storage) {
    memory_free(storage->segments);
    for (size_t half = 0; half < sizeof(storage->clipped) / sizeof(storage->clipped[0]); half++) {
        r3d_curve_clip_page_t* page = storage->clipped[half];
        while (page != NULL) {
            r3d_curve_clip_page_t* next = page->next;
            memory_free(page);
            page = next;
        }
    }
    *storage = (raster_curve_storage_t){0};
}

static void
grow_curve_storage(raster_curve_storage_t* storage, int needed) {
    if (needed <= storage->capacity) {
        return;
    }
    const int capacity = mathi_min(R3D_CURVE_SEGMENT_CAP, mathi_max(needed, 2 * storage->capacity));
    /* Not the context's take: a taken block outlives the frames that grow it. */
    void* grown = memory_alloc((size_t)capacity * (sizeof(r3d_curve_segment_t) + sizeof(uint16_t)), MEMORY_APP);
    if (grown != NULL) {
        memory_free(storage->segments);
        storage->segments = grown;
        storage->capacity = capacity;
    }
}

static __attribute__((noinline)) void
set_up_curves(const raster_t* raster, const render_view_t* view, draw_work_t* work, raster_stats_t* stats,
              size_t visible) {
    raster_curve_storage_t* storage = raster->curve_storage;
    if (storage == NULL) {
        storage = &work->temporary_curves;
        *storage = (raster_curve_storage_t){0};
    }
    const int wanted = visible < R3D_CURVE_SEGMENT_CAP ? (int)visible : R3D_CURVE_SEGMENT_CAP;
    grow_curve_storage(storage, wanted);
    const int kept = mathi_min(wanted, storage->capacity);
    stats->segments_dropped = visible - (size_t)kept;
    if (kept == 0) {
        R3D_PATH_ADD(curve_segments_dropped, stats->segments_dropped);
        return;
    }
    r3d_curve_segment_t* segments = storage->segments;
    uint16_t* order = (uint16_t*)(segments + storage->capacity);
    work->curves = (r3d_curve_draw_list_t){segments, order, 0};

    curve_cursor_t first = {.visible = work->buffers.visible_curves};
    curve_cursor_seek(raster, &first);
    curve_cursor_t other = first;
    int split = 0;
    while (split < kept / 2) {
        split += curve_cursor_row(&other).segments;
        other.index++;
        curve_cursor_seek(raster, &other);
    }
    split = mathi_min(split, kept);
    curve_job_t* job = &work->curve_job;
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    bool tint = false;
    for (int i = 0; i < raster->attachment_count; i++) {
        tint |= raster->attachments[i]->curve_lod_tint;
    }
    job->tint = tint;
#endif
    job->raster = raster;
    job->view = view;
    job->segments = segments;
    job->storage = storage;
    job->depth_near = *work->buffers.depth_near;
    job->cursor[0] = first;
    job->cursor[1] = other;
    job->start[0] = 0;
    job->start[1] = split;
    job->end[0] = split;
    job->end[1] = kept;
    job->count[0] = job->count[1] = 0;
    job->dropped[0] = job->dropped[1] = 0;
    job->work[0] = (curve_work_t){job, 0};
    job->work[1] = (curve_work_t){job, 1};
    if (split > 0 && split < kept) {
        (void)job_run_steered(NULL, curve_setup_slice, &job->work[0], &job->work[1], sizeof job->work[1]);
    } else {
        curve_setup_slice(&job->work[split == 0]);
    }
    r3d_curve_order(&work->curves, job->start, job->count);
    stats->segments_dropped += job->dropped[0] + job->dropped[1];
    R3D_PATH_ADD(curve_segments_dropped, stats->segments_dropped);
}

/* A frame with no curves to set up claims no frame-cost name. */
static void
prepare_curves(const raster_t* raster, const render_view_t* view, draw_work_t* work, raster_stats_t* stats) {
    work->curves.count = 0;
    const size_t visible = raster_census_head(raster)->curve_segments;
    if (!work->draw_curves || visible == 0) {
        return;
    }
    FRAME_COST_BEGIN(set_up_from);
    set_up_curves(raster, view, work, stats, visible);
    FRAME_COST_END(set_up_from, R3D_STAGE_CURVE_NAME);
}

/* The writers of the attachments that write while drawn-list entry `index` is
 * drawn; returns how many. */
static int
instance_writers(const raster_t* raster, int index, r3d_span_writer_t out[GFX_ATTACHMENTS_FURTHER_MAX]) {
    int count = 0;
    for (int i = 0; i < raster->attachment_count; i++) {
        const raster_attachment_t* a = raster->attachments[i];
        out[count] = (r3d_span_writer_t){0};
        if (a->writer != NULL && a->writer(a, index, &out[count])) {
            out[count++].attachment = GFX_ATTACHMENT_FURTHER + i;
        }
    }
    return count;
}

static __attribute__((noinline)) draw_work_t*
scratch_draw(const raster_t* raster) {
    const raster_buffers_t b = raster_carve(raster);
    draw_work_t* work = b.draw;
    work->buffers = b;
    return work;
}

bool
raster_drew_every_row(const raster_t* raster) {
    const draw_work_t* work = scratch_draw(raster);
    return work->first_row == 0 && work->end_row == raster->height && work->rect_count == 0;
}

/* Splits the rows this draw redraws between the two cores' slices and sets
 * the batch's draw weight; returns the share to steer by, or NULL for some
 * rows only (render/partial). Not inlined: its locals stay off the draw
 * chain's frame. */
static __attribute__((noinline)) int16_t*
plan_draw_rows(const raster_t* raster, draw_work_t* work, int16_t* draw_share, bool last, int* out_weight) {
    slice_t* mine = &work->mine;
    slice_t* other = &work->other;
    const int top = work->first_row;
    const int bottom = work->end_row;
    const bool every_row = top == 0 && bottom == raster->height;
    int mid;
    int triangle_rows = 0;
    if (every_row) {
        mid = r3d_pipeline_draw_split(work->batch.parts, work->batch.count, last ? &work->curves : NULL, raster->height,
                                      job_share_permille(draw_share), &triangle_rows);
    } else {
        draw_share = NULL;
        mid = (top + bottom) / 2;
    }
    /* Curve slices always gained from the fork, and partial redraws split at
     * their midpoint without the walk that weighs them: both fork. */
    const bool weighed = every_row && !(last && work->curves.count > 0);
    *out_weight = weighed ? triangle_rows : R3D_DRAW_FORK_WEIGHT;
    mine->work_index = 1;
    other->work_index = 0;
    mine->target = &work->targets[1];
    other->target = &work->targets[0];
    mine->first = mid;
    mine->count = bottom - mid;
    other->first = top;
    other->count = mid - top;
    return draw_share;
}

/* Draws batch `index`: the transform and the draw each fork only when their
 * weight pays for the fork/join, and otherwise run here. */
static inline __attribute__((always_inline)) void
draw_batch(const raster_t* raster, int index, bool last, draw_work_t* work) {
    batch_t* batch = &work->batch;
    int count = 0;
    for (int k = 0; k < batch->count; k++) {
        const batch_item_t* item = &batch->items[k];
        batch->parts[k] = (r3d_pipeline_part_t){item->mesh, item->visible, item->visible_count,
                                                work->buffers.rows + item->cluster_base};
        count += item->visible_count;
    }
    /* Batches past the retained state split evenly and forget it. */
    const bool retained = raster->split != NULL && index < RASTER_SPLIT_INSTANCES;
    if (retained) {
        raster_split_place(raster->split, &work->split_before, index, batch->lowest_entry);
    }
    int16_t* draw_share = retained ? &raster->split->top_offset[index] : NULL;
    FRAME_COST_BEGIN(transformed_from);
    slice_t* mine = &work->mine;
    slice_t* other = &work->other;
    *mine = (slice_t){
        .raster = raster, .batch = batch, .count = count, .clear = index == 0, .last = last, .buffers = &work->buffers};
    *other = *mine;
    const int vertices = r3d_pipeline_vertex_count(batch->parts, batch->count);
    /* Below break-even one call transforms the whole batch, with no split
     * walk and no per-half setup. */
    if (!job_fork_pays(vertices, R3D_TRANSFORM_SPLIT_VERTEX_NS)) {
        transform_slice(mine);
    } else {
        FRAME_LAP("r3d.transform.split");
        int16_t* transform_share = retained ? &raster->split->transform_offset[index] : NULL;
        const int half = r3d_pipeline_transform_split(batch->parts, batch->count, vertices,
                                                      JOB_SHARE_PERMILLE - job_share_permille(transform_share));
        mine->count = half;
        other->first = half;
        other->count = count - half;
        job_run_steered(transform_share, transform_slice, mine, other, sizeof *mine);
        FRAME_LAP_SINCE("r3d.transform.wait");
    }
    FRAME_COST_END(transformed_from, R3D_STAGE_TRANSFORM_NAME);

    FRAME_COST_BEGIN(drawn_from);
    FRAME_LAP("r3d.draw.split");
    int weight;
    draw_share = plan_draw_rows(raster, work, draw_share, last, &weight);
    if (!job_fork_pays(weight, R3D_DRAW_SPLIT_WEIGHT_NS)) {
        /* Both halves draw here, in job_run_steered()'s inline order; the
         * share keeps what the last fork learned. */
        draw_slice(other);
        draw_slice(mine);
    } else {
        job_run_steered(draw_share, draw_slice, mine, other, sizeof *other);
        FRAME_LAP_SINCE("r3d.draw.wait");
    }
    FRAME_COST_END(drawn_from, R3D_STAGE_DRAW_NAME);
}

/* Frame validation stays outside the inlined draw chain. */
static __attribute__((noinline)) void
assert_view_size(const raster_t* raster, const render_view_t* view) {
    const viewport_t picture = raster_viewport(raster, view->viewport.quarter);
    assert(view->viewport.width == picture.width);
    assert(view->viewport.height == picture.height);
}

/* Whether lod.blend is on, read apart so the settings stay off the draw's frame. */
static __attribute__((noinline)) bool
blend_on(const raster_t* raster) {
    return raster_settings(raster).lod.blend == RENDER_LOD_BLEND_ON;
}

/* Each item's blend this frame, from the picture's raster and view: its
 * morph state and, when it blends, its kept clusters with the plain ones
 * first. Called once a batch, so the draw's frame on the stack chain is the
 * same as with lod.blend off. */
static __attribute__((noinline, cold)) void
batch_blend(const picture_lens_t* picture, batch_t* batch, r3d_lod_morph_t* morphs) {
    for (int k = 0; k < batch->count; k++) {
        batch_item_t* item = &batch->items[k];
        r3d_lod_morph_t* morph = &morphs[k];
        raster_lod_morph(picture->raster, picture->view, item->instance, &item->lens, morph);
        if (morph->enabled) {
            item->morph = morph;
            item->plain_count = r3d_lod_morph_partition(morph, item->mesh, item->visible, item->visible_count);
        }
    }
}

/* Inline into both loops so the instance path specializes for no copy. */
static inline __attribute__((always_inline)) uint16_t*
batch_add(const raster_t* raster, draw_work_t* work, int entry, const r3d_instance_t* instance,
          const r3d_batch_draw_t* copy, uint16_t* culled, int* vertices, int* clusters) {
    batch_t* batch = &work->batch;
    const r3d_lit_mesh_t* mesh = instance->mesh;
    batch_item_t* item = &batch->items[batch->count];
    item->writer_count = instance_writers(raster, entry, item->writers);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    work->drawn_entries[batch->count] = entry;
#endif
    if (culled[0] > 0) {
        batch->lowest_entry = batch->count == 0 ? entry : mathi_min(batch->lowest_entry, entry);
        batch->count++;
        if (copy == NULL) {
            item->mesh = mesh;
            instance_lens(&work->picture, instance, NULL, &item->lens);
        } else {
            copy_aim(&work->picture, copy, item, &copy_meshes(work)[batch->count - 1]);
        }
        instance_depth_near(&item->lens, instance, *work->buffers.depth_near);
        item->morph = NULL;
        item->visible = culled + 1;
        item->visible_count = culled[0];
        item->plain_count = culled[0];
        item->instance = instance;
        item->vertex_base = *vertices;
        item->cluster_base = *clusters;
    }
    *vertices += mesh->vertex_count;
    *clusters += mesh->cluster_count;
    return culled + 1 + (size_t)mesh->cluster_count;
}

static inline __attribute__((always_inline)) uint16_t*
batch_fill(const raster_t* raster, draw_work_t* work, int first, int end, uint16_t* culled) {
    int vertices = 0;
    int clusters = 0;
    work->batch.count = 0;
    work->batch.lowest_entry = RASTER_SPLIT_NOBODY;
    if (first < raster->instance_count) {
        const raster_instance_order_t* order = raster_census_head(raster)->order;
        uint16_t* next = culled;
        for (int i = first; i < end; i++) {
            const int entry = order != NULL ? order[i].entry : i;
            uint16_t* list = order != NULL ? order[i].culled : next;
            next = batch_add(raster, work, entry, &raster->instances[entry], NULL, list, &vertices, &clusters);
        }
        return order != NULL ? culled : next;
    }
    for (int i = first; i < end; i++) {
        const r3d_batch_draw_t* copy = raster_census_copy(raster, i);
        culled = batch_add(raster, work, i, &copy->instance, copy, culled, &vertices, &clusters);
    }
    return culled;
}

/* Geometry has joined both slices, so its lens and row target can be reused. */
static __attribute__((noinline)) void
draw_post(const raster_t* raster, const render_view_t* view, draw_work_t* work) {
    if (raster->post != NULL) {
        FRAME_COST_BEGIN(post_from);
        r3d_lens_t* lens = &work->picture.lens;
        raster_lens(raster, view, 1, lens);
        r3d_lens_set_depth_near(lens, *work->buffers.depth_near);
        r3d_span_target_t* target = &work->targets[0];
        memset(target, 0, sizeof *target);
        void* scratch = NULL;
        if (raster->post->scratch_bytes != 0) {
            scratch = (void*)mem_align_up(raster_geometry_end(work), _Alignof(max_align_t));
        }
        /* Each of the draw's rects, or none: every column of its rows. */
        const recti_t rows = {0, work->first_row, raster->width, work->end_row - work->first_row};
        for (int i = 0; i < mathi_max(work->rect_count, 1); i++) {
            const recti_t rect = work->rect_count == 0 ? rows : work->rects[i];
            if (aim_region(target, &work->buffers.picture, work->first_row, work->end_row, rect)) {
                raster->post->draw(target, lens, scratch, raster->post->user);
            }
        }
        FRAME_COST_END(post_from, R3D_STAGE_DRAW_NAME);
    }
}

/* Culls every instance before drawing so they share one depth scale. Changes to live census settings
 * invalidate kept rows. `work` is the raster's scratch_draw(), carved once by each entry. */
static inline __attribute__((always_inline)) void
census(const raster_t* raster, const render_view_t* view, raster_stats_t* stats, draw_work_t* work) {
    assert(raster->instance_count + raster->batch_count > 0);
    assert_view_size(raster, view);
    FRAME_COST_BEGIN(culled_from);
    const float depth_near = cull_instances(raster, view, stats, work);
    /* Kept rows and the band share the live depth encoding. */
    if (!raster->finest_levels) {
        work->census_changed |= *work->buffers.depth_near != depth_near;
        *work->buffers.depth_near = depth_near;
    }
    FRAME_COST_END(culled_from, R3D_STAGE_CULL_NAME);
}

/* Resolve the settings before the stack is used by either fill path. */
static __attribute__((noinline)) void
draw_settings(const raster_t* raster, const render_view_t* view, draw_work_t* work) {
    const render_settings_t settings = raster_settings(raster);
    r3d_span_small_fill_resolve(&work->small_fill, settings.small_fill);
    work->skip_hidden = view->skip_hidden;
    work->draw_curves = settings.curves;
    work->texture = settings.texture;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
static __attribute__((noinline)) void
begin_hidden_frame(const raster_t* raster, draw_work_t* work) {
    const raster_attachment_t* observer = NULL;
    if (work->skip_hidden) {
        for (int i = 0; i < raster->attachment_count; i++) {
            if (raster->attachments[i]->hidden_skipped != NULL) {
                assert(observer == NULL);
                observer = raster->attachments[i];
            }
        }
    }
    for (unsigned i = 0; i < sizeof work->hidden / sizeof work->hidden[0]; i++) {
        r3d_hidden_slice_t* slice = &work->hidden[i];
        *slice =
            observer == NULL
                ? (r3d_hidden_slice_t){0}
                : (r3d_hidden_slice_t){.report = observer->hidden_skipped, .report_state = observer->state, .slice = i};
    }
}
#endif

/* The draw's rects: the raster's, inside the picture and the draw's rows,
 * when it redraws some rows; none (every column) otherwise. Not inlined: a
 * leaf off the draw chain. */
static __attribute__((noinline)) void
set_work_rects(const raster_t* raster, draw_work_t* work, bool some_rows) {
    const recti_t rows = {0, work->first_row, raster->width, work->end_row - work->first_row};
    work->rect_count = 0;
    for (int i = 0; some_rows && i < mathi_min(raster->rect_count, RASTER_RECTS_MAX); i++) {
        const recti_t rect = recti_intersect(raster->rects[i], rows);
        if (!recti_is_empty(rect)) {
            work->rects[work->rect_count++] = rect;
        }
    }
}

/* Draws the census list from `work`, as census() takes it. Inlining keeps
 * the draw chain to one entry's stack frame. */
static inline __attribute__((always_inline)) void
draw_instances(const raster_t* raster, const render_view_t* view, draw_work_t* work, raster_stats_t* stats) {
    assert(raster->instance_count + raster->batch_count > 0);
    assert_view_size(raster, view);
    /* Kept rows hold depth at the last draw's scale and the cuts it drew: a
     * census that changed either redraws them all. */
    const bool some_rows = raster->first_row < raster->end_row && !work->census_changed;
    work->census_changed = false; /* this draw brings every kept row up to date */
    work->first_row = some_rows ? mathi_max(raster->first_row, 0) : 0;
    work->end_row = some_rows ? mathi_min(raster->end_row, raster->height) : raster->height;
    set_work_rects(raster, work, some_rows);
    for (int i = 0; i < raster->attachment_count; i++) {
        const raster_attachment_t* a = raster->attachments[i];
        if (a->begin != NULL) {
            a->begin(a, raster, view);
        }
    }
    draw_settings(raster, view, work);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    begin_hidden_frame(raster, work);
#endif
    prepare_curves(raster, view, work, stats);
    /* A list drawn with no census, or rewritten without its scale, fails here. */
    assert(*work->buffers.depth_near >= view->lens.near_z);
    uint16_t* culled = work->buffers.culled;
    const raster_census_head_t* head = raster_census_head(raster);
    if (head->order != NULL && head->copy_count != 0) {
        r3d_pipeline_curve_row_t* visible = work->buffers.visible_curves;
        cull_list_seek(raster, raster->instance_count, &culled, &visible);
    }
    picture_lens_init(&work->picture, raster, view, true);
    /* Off, no instance blends: the morph state is set up only when it may. */
    work->blends = blend_on(raster);
    /* The first batch clears the picture, so it runs with nothing kept too.
     * The count is read where the census wrote it, held in no register. */
    int first = 0;
    int index = 0;
    if (raster->split != NULL) {
        work->split_before = *raster->split;
    }
    do {
        const int end = raster_batch_end(raster, first);
        culled = batch_fill(raster, work, first, end, culled);
        first = end;
        if (work->blends) {
            batch_blend(&work->picture, &work->batch, batch_morphs(work));
        }
        draw_batch(raster, index, first >= raster_census_count(raster), work);
        index++;
    } while (first < raster_census_count(raster));
    if (raster->split != NULL) {
        raster_split_end(raster->split, index);
    }
    if (work->draw_curves && raster->curve_storage == NULL && raster_census_head(raster)->curve_segments != 0) {
        raster_curve_storage_free(&work->temporary_curves);
    }
    draw_post(raster, view, work);
}

raster_stats_t
raster_draw(const raster_t* raster, const render_view_t* view) {
    raster_stats_t stats = {0};
    draw_work_t* work = scratch_draw(raster);
    census(raster, view, &stats, work);
    draw_instances(raster, view, work, &stats);
    return stats;
}

raster_lengths_t
raster_lengths(const raster_t* raster) {
    raster_lengths_t lengths = {
        .ordered_instances = (size_t)raster->instance_count,
    };
    for (int i = 0; i < raster->instance_count; i++) {
        const r3d_lit_mesh_t* mesh = raster->instances[i].mesh;
        lengths.culled += 1 + (size_t)mesh->cluster_count;
        lengths.curve_rows += raster_curve_rows(mesh);
    }
    for (int i = 0; i < raster->batch_count; i++) {
        const r3d_batch_draw_t* draw = &raster->batches[i];
        const r3d_lit_mesh_t* far = draw->batch->far;
        const int clusters = mathi_max(draw->instance.mesh->cluster_count, far != NULL ? far->cluster_count : 0);
        const size_t copies = draw->batch->copy_count;
        lengths.copies += copies;
        lengths.culled += copies * (1 + (size_t)clusters);
    }
    return lengths;
}

size_t
raster_culled_bytes(const raster_t* raster) {
    raster_buffers_t buffers;
    return raster_census_layout(raster, 0, &buffers);
}

size_t
raster_culled_length(const raster_t* raster) {
    return raster_lengths(raster).culled;
}

int
raster_drawn_count(const raster_t* raster) {
    return raster_census_count(raster);
}

const r3d_instance_t*
raster_drawn_at(const raster_t* raster, int i) {
    return raster_census_entry(raster, i);
}

const r3d_batch_draw_t*
raster_drawn_copy(const raster_t* raster, int i) {
    return raster_census_copy(raster, i);
}

void
raster_drawn_place(const raster_t* raster, int i, r3d_lens_t* lens) {
    place(raster_drawn_at(raster, i), raster_drawn_copy(raster, i), lens);
}

raster_stats_t
raster_census(const raster_t* raster, const render_view_t* view) {
    raster_stats_t stats = {0};
    census(raster, view, &stats, scratch_draw(raster));
    return stats;
}

size_t
raster_draw_culled(const raster_t* raster, const render_view_t* view) {
    raster_stats_t stats = {0};
    draw_instances(raster, view, scratch_draw(raster), &stats);
    return stats.segments_dropped;
}

resolution_step_t
raster_present_size(resolution_step_t size, camera_present_t present) {
    if (present != CAMERA_PRESENT_NEAREST) {
        size.height = size.height > 1 ? size.height / 2 : 1;
    }
    return size;
}

bool
raster_fits_half_picture(const raster_t* raster) {
    return raster->width > 0 && raster->height > 0 && raster->destination_height > 0
           && 2 * raster->width == raster->destination_width && raster->destination_height % 2 == 0
           && raster->height <= raster->destination_height / 2;
}

resolution_step_t
raster_compose_size(const raster_t* raster) {
    const int divisor = raster_fits_half_picture(raster) ? 2 : 1;
    return (resolution_step_t){raster->destination_width / divisor, raster->destination_height / divisor};
}

void
raster_upscale(raster_t* raster, uint16_t* destination, int width, int height) {
    raster_upscale_picture(raster, NULL, destination, NULL, width, height);
}

/* The destination run [first, end) of `count` whose map entries fall in source
 * [from - 1, to + 1): a filtered pixel reads its source's neighbours. */
static void
destination_run(const uint16_t* map, int count, int from, int to, int* first, int* end) {
    int i = 0;
    while (i < count && map[i] < from - 1) {
        i++;
    }
    *first = i;
    while (i < count && map[i] < to + 1) {
        i++;
    }
    *end = i;
}

void
raster_destination_rows(const raster_t* raster, int height, int* first, int* end) {
    destination_run(raster->upscale.rows, height, raster->first_row, raster->end_row, first, end);
}

recti_t
raster_destination_rect(const raster_t* raster, int width, int height, recti_t rect) {
    int x0;
    int x1;
    int y0;
    int y1;
    destination_run(raster->upscale.columns, width, rect.x, recti_right(rect), &x0, &x1);
    destination_run(raster->upscale.rows, height, rect.y, recti_bottom(rect), &y0, &y1);
    return recti_from_edges(x0, y0, x1, y1);
}

/* Destination rows [top, bottom) of the upscale the maps already describe,
 * split across both cores. */
static void
upscale_destination_rows(raster_t* raster, const gfx_target_t* picture, uint16_t* destination, uint8_t* seams, int top,
                         int bottom, int16_t* share) {
    const int mid = top + job_share_core1_count(share, bottom - top);
    upscale_slice_t mine = {.raster = raster,
                            .first = mid,
                            .count = bottom - mid,
                            .destination = destination,
                            .seams = seams,
                            .picture = picture};
    const upscale_slice_t other = {.raster = raster,
                                   .first = top,
                                   .count = mid - top,
                                   .destination = destination,
                                   .seams = seams,
                                   .picture = picture};
    job_run_steered(share, upscale_slice, &mine, &other, sizeof mine);
}

void
raster_upscale_picture(raster_t* raster, const gfx_target_t* picture, uint16_t* destination, uint8_t* seams, int width,
                       int height) {
    assert(raster->upscaled && destination != NULL);
    assert(picture == NULL
           || (picture->attachment[0].width == raster->width && picture->attachment[0].height == raster->height));
    assert(raster->width > 0 && raster->height > 0);
    assert(width >= raster->width && height >= raster->height);
    FRAME_COST_BEGIN(upscaled_from);
    uint16_t* columns = raster_carve(raster).upscale;
    uint16_t* rows = columns + width;
    if (raster->upscale.source_width != raster->width || raster->upscale.source_height != raster->height
        || raster->upscale.destination_width != width || raster->upscale.destination_height != height
        || raster->upscale.columns != columns || raster->upscale.rows != rows) {
        const bool initialized =
            upscale_init(&raster->upscale, raster->width, raster->height, width, height, columns, rows);
        assert(initialized);
        upscale_init_blends(&raster->upscale, rows + height);
    }
    int16_t* share = raster->split != NULL ? &raster->split->upscale_offset : NULL;
    int top = 0;
    int bottom = height;
    if (raster->first_row < raster->end_row) {
        raster_destination_rows(raster, height, &top, &bottom);
        share = NULL;
    }
    upscale_destination_rows(raster, picture, destination, seams, top, bottom, share);
    FRAME_COST_END(upscaled_from, R3D_STAGE_UPSCALE_NAME);
}

/* One destination row of `area`'s written again on this core, the pixels
 * beside the area kept aside in `beside` while it is. */
static void
upscale_row_again(raster_t* raster, uint16_t* destination, int width, recti_t area, int y, uint16_t* beside) {
    const int left = area.x;
    const int right = width - recti_right(area);
    uint16_t* row = destination + ((size_t)y * (size_t)width);
    memcpy(beside, row, sizeof *row * (size_t)left);
    memcpy(beside + left, row + recti_right(area), sizeof *row * (size_t)right);
    upscale_slice_t slice = {.raster = raster, .first = y, .count = 1, .destination = destination};
    upscale_slice(&slice);
    memcpy(row, beside, sizeof *row * (size_t)left);
    memcpy(row + recti_right(area), beside + left, sizeof *row * (size_t)right);
}

void
raster_upscale_again(raster_t* raster, uint16_t* destination, recti_t area, uint16_t* beside) {
    assert(raster->upscaled && destination != NULL);
    const int width = raster->upscale.destination_width;
    assert(width <= GFX_WIDTH); /* the framebuffer, at most */
    area = recti_intersect(area, (recti_t){0, 0, width, raster->upscale.destination_height});
    if (recti_is_empty(area)) {
        return;
    }
    if (area.w == width) {
        upscale_destination_rows(raster, NULL, destination, NULL, area.y, recti_bottom(area), NULL);
        return;
    }
    for (int y = area.y; y < recti_bottom(area); y++) {
        upscale_row_again(raster, destination, width, area, y, beside);
    }
}
