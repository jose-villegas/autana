#include "render/view/raster_meshlets.h"

#include <assert.h>
#include <limits.h>

#include "image/pixel/rgb565.h"
#include "image/pixel/rgb888.h"
#include "render/r3d_span.h"
#include "render/raster.h"
#include "render/view/raster_show.h"

uint64_t
raster_meshlets_bases(const raster_t* raster, r3d_span_step_t step, uint32_t bases[RASTER_TAG_ENTRIES_MAX]) {
    const int entries = raster_drawn_count(raster);
    assert(entries <= RASTER_TAG_ENTRIES_MAX);
    uint64_t next = 1;
    for (int i = 0; i < entries; i++) {
        const r3d_lit_mesh_t* mesh = raster_drawn_at(raster, i)->mesh;
        bases[i] = (uint32_t)next;
        next += (uint32_t)(step == R3D_SPAN_STEP_TRIANGLE ? mesh->triangle_count : mesh->cluster_count);
    }
    return next;
}

static void
begin(const raster_attachment_t* self, const raster_t* raster, const render_view_t* view) {
    (void)view;
    raster_meshlets_t* state = self->state;
    state->next = raster_meshlets_bases(raster, state->step, state->tag_base);
    assert(state->next <= (1ULL << (CHAR_BIT * IMAGE_PITCH(self->format, 1))));
}

static bool
writer(const raster_attachment_t* self, int entry, r3d_span_writer_t* out) {
    const raster_meshlets_t* state = self->state;
    *out = (r3d_span_writer_t){.span = raster_attachment_tag, .step = state->step, .value = state->tag_base[entry]};
    return true;
}

gfx_color_t
raster_meshlets_color(uint32_t id) {
    const uint32_t hash = id * 2654435761U;
    return RGB565BE(rgb888_hue((int)(((uint64_t)hash * RGB888_HUE_TURN) >> 32)));
}

static gfx_color_t
pixel_color(const void* pixel, size_t width, uint16_t clear_color) {
    const uint32_t id = width == sizeof(uint32_t) ? *(const uint32_t*)pixel : *(const uint16_t*)pixel;
    return id == 0 ? clear_color : raster_meshlets_color(id);
}

static void
show(const raster_attachment_t* self, const raster_t* raster, const gfx_target_t* picture, int index) {
    (void)self;
    raster_show_map(picture, index, raster->clear, pixel_color);
}

raster_attachment_t
raster_meshlets_view(void* state) {
    if (state != NULL) {
        ((raster_meshlets_t*)state)->step = R3D_SPAN_STEP_CLUSTER;
    }
    return raster_attachment_ids(IMAGE_U16, begin, writer, show, state);
}

raster_attachment_t
raster_triangles_view(void* state) {
    if (state != NULL) {
        ((raster_meshlets_t*)state)->step = R3D_SPAN_STEP_TRIANGLE;
    }
    return raster_attachment_ids(IMAGE_U32, begin, writer, show, state);
}
