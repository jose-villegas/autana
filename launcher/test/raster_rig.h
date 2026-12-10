/*
 * raster_rig: quads drawn by a raster with further attachments, allocated
 * for one test and released after it, for suites that test what the raster
 * writes beside colour and depth.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdlib.h>

#include "core/memory.h"
#include "r3d_quad_mesh.h"
#include "render/raster_internal.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "unity.h"

#define RASTER_RIG_QUADS 2

/* A wall 800 square on z = 0, facing +z: behind everything a test camera
 * on +z looks at, and filling its picture. */
static const int16_t raster_rig_wall[4][3] = {{-400, -400, 0}, {400, -400, 0}, {400, 400, 0}, {-400, 400, 0}};
/* A card 80 square in front of the wall, also facing +z; the two as rig quads. */
static const int16_t raster_rig_card[4][3] = {{-40, -40, -100}, {40, -40, -100}, {40, 40, -100}, {-40, 40, -100}};
static const int16_t (*const raster_rig_wall_and_card[RASTER_RIG_QUADS])[3] = {raster_rig_wall, raster_rig_card};
/* A camera on the z axis looking at both. */
static const fixture_camera_t raster_rig_camera = {{0.0F, 0.0F, -300.0F}, {0.0F, 0.0F, 1.0F}, 0.5F, 1.0F};

typedef struct {
    r3d_quad_t quad[RASTER_RIG_QUADS];
    mat4f_t model[RASTER_RIG_QUADS]; /* each placed quad's, set before a draw */
    r3d_instance_t instance[RASTER_RIG_QUADS];
    raster_t raster;
    render_view_t view;
    r3d_lens_t lens;
    int width, height; /* the largest picture its scratch holds */
    max_align_t own[]; /* the suite's own state, as many bytes as it asked for */
} raster_rig_t;

static raster_rig_t* raster_rig_now;

static void
raster_rig_release(void) {
    if (raster_rig_now != NULL) {
        memory_free(raster_rig_now->raster.scratch);
        free(raster_rig_now);
        raster_rig_now = NULL;
    }
}

/* Attaches `attachments` and gives the raster scratch for them at the rig's
 * largest picture. */
static inline void
raster_rig_attach(raster_rig_t* r, const raster_attachment_t* const* attachments, int count) {
    memory_free(r->raster.scratch);
    r->raster.attachments = attachments;
    r->raster.attachment_count = count;
    r->raster.width = r->width;
    r->raster.height = r->height;
    r->raster.scratch = memory_alloc(raster_scratch_bytes(&r->raster), MEMORY_APP);
    TEST_ASSERT_NOT_NULL(r->raster.scratch);
}

/* `count` quads at `positions`, drawn in that order, quad i placed by
 * model[i] when `placed` has bit i; pictures up to `width` by `height`,
 * the size it draws at until changed; `own_bytes` of zeroed room in `own`.
 * Nothing is attached until raster_rig_attach(). */
static inline raster_rig_t*
raster_rig_open(const int16_t (*const positions[])[3], int count, unsigned placed, int width, int height,
                size_t own_bytes) {
    raster_rig_t* r = calloc(1, sizeof(*r) + own_bytes);
    TEST_ASSERT_NOT_NULL(r);
    TEST_ASSERT_TRUE(count <= RASTER_RIG_QUADS);
    raster_rig_now = r;
    suite_set_test_cleanup(raster_rig_release);
    for (int i = 0; i < count; i++) {
        r3d_quad_init(&r->quad[i], positions[i]);
        r->instance[i] = (r3d_instance_t){
            &r->quad[i].mesh,         (placed & (1U << i)) != 0 ? &r->model[i] : NULL, NULL, NULL, false,
            R3D_INSTANCE_ALL_CLUSTERS};
    }
    r->raster = (raster_t){.instances = r->instance, .instance_count = count, .clear = 0x1234};
    r->width = width;
    r->height = height;
    raster_rig_attach(r, NULL, 0);
    return r;
}

/* Further attachment `k`'s pixels, every row, as the last draw left them. */
static inline const void*
raster_rig_attachment(const raster_rig_t* r, int k) {
    return raster_carve(&r->raster).picture.attachment[GFX_ATTACHMENT_FURTHER + k].pixels;
}
