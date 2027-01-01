/*
 * Portable suite: raster_attachment.h. Further attachments carved beside
 * colour and depth, their writers following the fill, and their begin hook
 * before a picture. Every mesh is built inside the test.
 */

#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifndef DEVICE_BUILD
#include "clock_fake.h"
#endif
#include "math/scalar/mathf_round.h"
#include "raster_rig.h"
#include "render_view_fixture.h"
#include "suites.h"
#include "test_alloc.h"
#include "testkit/cleanup.h"
#include "unity.h"

#include "core/memory.h"
#include "display/viewport.h"
#include "math/geometry/box3f.h"
#include "math/linear/mat3f.h"
#include "math/linear/mat4f.h"
#include "render/context/render_context.h"
#include "render/r3d_lit_mesh.h"
#include "render/r3d_pipeline.h"
#include "render/raster.h"
#include "render/raster_internal.h"
#include "render/view/raster_copies.h"
#include "render/view/raster_meshlets.h"
#include "render/view/raster_overdraw.h"
#include "render/view/raster_show.h"
#include "render/view/raster_wireframe.h"
#ifdef HOST_HEAP_ARENA
#include "heap_arena.h"
#endif

#define W 64
#define H 48

/* Tags each pixel with the instance that won it, plus one, times its own
 * `state` factor, so two of them write different values. */
static bool
id_writer(const raster_attachment_t* self, int instance, r3d_span_writer_t* out) {
    out->span = raster_attachment_tag;
    out->value = (uint32_t)(instance + 1) * *(const uint32_t*)self->state;
    return true;
}

static bool
cluster_writer(const raster_attachment_t* self, int instance, r3d_span_writer_t* out) {
    id_writer(self, instance, out);
    out->step = R3D_SPAN_STEP_CLUSTER;
    return true;
}

/* Counts its begin calls. */
typedef struct {
    int begins;
} hooks_t;

static void
hooks_begin(const raster_attachment_t* self, const raster_t* raster, const render_view_t* view) {
    (void)raster;
    (void)view;
    ((hooks_t*)self->state)->begins++;
}

static raster_rig_t*
rig_open(const raster_attachment_t* const* attachments, int count) {
    raster_rig_t* r = raster_rig_open(raster_rig_wall_and_card, 2, 0, W, H, sizeof(int16_t) * 8 * 3);
    raster_rig_attach(r, attachments, count);
    return r;
}

static void
draw(raster_rig_t* r) {
    r->view = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    raster_draw(&r->raster, &r->view);
}

static void
test_two_writing_attachments_each_record_the_instance_that_won(void) {
    static uint32_t ones = 1;
    static uint32_t tens = 10;
    const raster_attachment_t a = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .writer = id_writer, .state = &ones};
    const raster_attachment_t b = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .writer = id_writer, .state = &tens};
    const raster_attachment_t* const both[] = {&a, &b};
    raster_rig_t* r = rig_open(both, 2);
    draw(r);
    const uint16_t* first = raster_rig_attachment(r, 0);
    const uint16_t* second = raster_rig_attachment(r, 1);
    const int centre = (H / 2 * W) + (W / 2);
    const int corner = (2 * W) + 2;
    TEST_ASSERT_EQUAL_UINT16(2, first[centre]); /* the card, in front */
    TEST_ASSERT_EQUAL_UINT16(1, first[corner]); /* the wall alone */
    TEST_ASSERT_EQUAL_UINT16(20, second[centre]);
    TEST_ASSERT_EQUAL_UINT16(10, second[corner]);
}

static void
test_attachments_leave_colour_and_depth_as_they_are(void) {
    uint16_t* plain = malloc(sizeof(uint16_t) * 2 * W * H);
    TEST_ASSERT_NOT_NULL(plain);
    raster_rig_t* r = rig_open(NULL, 0);
    draw(r);
    memcpy(plain, raster_color(&r->raster), sizeof(uint16_t) * W * H);
    memcpy(plain + (W * H), raster_depth(&r->raster), sizeof(uint16_t) * W * H);
    raster_rig_release();
    static uint32_t ones = 1;
    const raster_attachment_t a = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .writer = id_writer, .state = &ones};
    const raster_attachment_t* const one[] = {&a};
    r = rig_open(one, 1);
    draw(r);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(plain, raster_color(&r->raster), W * H);
    TEST_ASSERT_EQUAL_HEX16_ARRAY(plain + (W * H), raster_depth(&r->raster), W * H);
    free(plain);
}

/* Each attachment takes its bytes per pixel times the drawn size, rounded
 * to 4, and a new size carves every one anew. */
static void
test_every_attachment_is_carved_at_the_drawn_size(void) {
    const raster_attachment_t wide = {.format = IMAGE_U32, .clear = raster_attachment_clear_zero};
    const raster_attachment_t* const one[] = {&wide};
    raster_rig_t* r = raster_rig_open(raster_rig_wall_and_card, 2, 0, 2 * W, 2 * H, 0);
    raster_rig_attach(r, one, 1);
    r->raster.width = W;
    r->raster.height = H;
    raster_t plain = r->raster;
    plain.attachment_count = 0;
    TEST_ASSERT_EQUAL_size_t(raster_scratch_bytes(&plain) + (4U * W * H), raster_scratch_bytes(&r->raster));
    raster_buffers_t buffers = raster_carve(&r->raster);
    const gfx_target_t* picture = &buffers.picture;
    TEST_ASSERT_EQUAL_PTR((char*)picture->attachment[1].pixels + (2U * W * H), picture->attachment[2].pixels);
    r->raster.width = 2 * W;
    r->raster.height = 2 * H;
    buffers = raster_carve(&r->raster);
    TEST_ASSERT_EQUAL_INT(2 * W, picture->attachment[0].width);
    TEST_ASSERT_EQUAL_INT(2 * H, picture->attachment[0].height);
    TEST_ASSERT_EQUAL_PTR((char*)picture->attachment[1].pixels + (8U * W * H), picture->attachment[2].pixels);
}

static void
test_begin_runs_once_per_draw(void) {
    hooks_t* hooks = calloc(1, sizeof(*hooks));
    TEST_ASSERT_NOT_NULL(hooks);
    const raster_attachment_t a = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .begin = hooks_begin, .state = hooks};
    const raster_attachment_t* const one[] = {&a};
    raster_rig_t* r = rig_open(one, 1);
    draw(r);
    TEST_ASSERT_EQUAL_INT(1, hooks->begins);
    free(hooks);
}

/* Notes every instance its writer is asked about, and tags the pixels it
 * wins with the instance plus one. */
typedef struct {
    unsigned asked;
} asked_t;

static bool
asking_writer(const raster_attachment_t* self, int instance, r3d_span_writer_t* out) {
    ((asked_t*)self->state)->asked |= 1U << instance;
    out->span = raster_attachment_tag;
    out->value = (uint32_t)instance + 1U;
    return true;
}

enum { TRIO = 3, TRIO_CLEAR = 0x1234, TRIO_SPACING = 120, TRIO_HALF = 40, TRIO_FAR = 1000 };

/* The trio, then a fourth instance that only sets how many share a batch. */
typedef struct {
    int16_t positions[TRIO + 1][4][3];
    r3d_quad_t quad[TRIO + 1];
    box3f_t box[TRIO + 1];
    r3d_instance_t instance[TRIO + 1];
} trio_t;

/* Puts three card-sized quads A, B and C side by side in view, every one of
 * `culled` (a bit each) taken out of the picture: by a world box off to the
 * right while its quad stays in view, or, with `by_box` false, by its quad
 * standing there and no box. The kept have their own box. */
static void
place_trio(trio_t* t, unsigned culled, bool by_box) {
    for (int k = 0; k < TRIO; k++) {
        const bool out = (culled >> k & 1U) != 0;
        const int16_t centre = (int16_t)((k - 1) * TRIO_SPACING + (out && !by_box ? TRIO_FAR : 0));
        const int16_t corners[4][2] = {{-1, -1}, {1, -1}, {1, 1}, {-1, 1}};
        for (int c = 0; c < 4; c++) {
            t->positions[k][c][0] = (int16_t)(centre + corners[c][0] * TRIO_HALF);
            t->positions[k][c][1] = (int16_t)(corners[c][1] * TRIO_HALF);
            t->positions[k][c][2] = 0;
        }
        r3d_quad_init(&t->quad[k], t->positions[k]);
        t->box[k] = r3d_lit_mesh_world_bounds(&t->quad[k].mesh, NULL);
        if (out && by_box) {
            t->box[k] = (box3f_t){{TRIO_FAR, -TRIO_HALF, -TRIO_HALF}, {TRIO_FAR + 2 * TRIO_HALF, TRIO_HALF, TRIO_HALF}};
        }
        t->instance[k] = (r3d_instance_t){&t->quad[k].mesh, NULL, out && !by_box ? NULL : &t->box[k], NULL, false};
    }
    /* A batch holds instances up to the largest mesh's vertices and clusters,
     * so this one, always off to the right and so never walked, is declared
     * big enough for the trio to share a batch. */
    memset(t->positions[TRIO], 0, sizeof t->positions[TRIO]);
    r3d_quad_init(&t->quad[TRIO], t->positions[TRIO]);
    t->quad[TRIO].mesh.vertex_count = TRIO * 4;
    t->quad[TRIO].mesh.cluster_count = TRIO;
    t->box[TRIO] = (box3f_t){{TRIO_FAR, -TRIO_HALF, -TRIO_HALF}, {TRIO_FAR + 2 * TRIO_HALF, TRIO_HALF, TRIO_HALF}};
    t->instance[TRIO] = (r3d_instance_t){&t->quad[TRIO].mesh, NULL, &t->box[TRIO], NULL, false};
}

/* Draws the trio with `culled` out of it right after a frame that kept all
 * three, on the same scratch, so a slot left over from that frame is there to
 * be mistaken. Whichever are kept must write their own value, every instance
 * must be asked about, and nothing of a culled one may reach colour or
 * attachment. */
static void
check_trio(unsigned culled, bool by_box) {
    trio_t* t = malloc(sizeof *t);
    TEST_ASSERT_NOT_NULL(t);
    place_trio(t, 0, true);
    asked_t asked = {0};
    const raster_attachment_t a = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .writer = asking_writer, .state = &asked};
    const raster_attachment_t* const one[] = {&a};
    raster_t raster = {.instances = t->instance,
                       .instance_count = TRIO + 1,
                       .attachments = one,
                       .attachment_count = 1,
                       .width = W,
                       .height = H,
                       .clear = TRIO_CLEAR};
    raster.scratch = malloc(raster_scratch_bytes(&raster));
    TEST_ASSERT_NOT_NULL(raster.scratch);
    const render_view_t view = render_view_fixture(&raster_rig_camera, &raster, 0);
    TEST_ASSERT_EQUAL_INT(TRIO, raster_draw(&raster, &view).clusters);
    place_trio(t, culled, by_box);
    asked.asked = 0;
    const raster_stats_t stats = raster_draw(&raster, &view);
    const uint16_t* color = raster_color(&raster);
    const uint16_t* tagged = raster_carve(&raster).picture.attachment[GFX_ATTACHMENT_FURTHER].pixels;
    int seen[TRIO + 1] = {0};
    int stray = 0, coloured = 0, tagged_count = 0;
    for (int i = 0; i < W * H; i++) {
        coloured += color[i] != TRIO_CLEAR;
        tagged_count += tagged[i] != 0;
        if (tagged[i] <= TRIO) {
            seen[tagged[i]]++;
        } else {
            stray++;
        }
    }
    int kept = 0;
    for (int k = 0; k < TRIO; k++) {
        const bool drawn = (culled >> k & 1U) == 0;
        kept += drawn;
        TEST_ASSERT_EQUAL_INT_MESSAGE(drawn, seen[k + 1] > 0, "an instance's value is its own, or absent");
    }
    TEST_ASSERT_EQUAL_UINT_MESSAGE((1U << (TRIO + 1)) - 1U, asked.asked,
                                   "the writer is asked about every instance, culled or not");
    TEST_ASSERT_EQUAL_INT(0, stray);
    TEST_ASSERT_EQUAL_INT(kept, stats.clusters);
    TEST_ASSERT_EQUAL_INT_MESSAGE(coloured, tagged_count, "colour and attachment agree on what was drawn");
    free(raster.scratch);
    free(t);
}

static void
test_a_culled_instance_in_the_middle_leaves_the_next_one_its_own_value(void) {
    check_trio(1U << 1, true);
    check_trio(1U << 1, false);
}

static void
test_a_culled_first_or_last_instance_leaves_the_others_their_own_values(void) {
    check_trio(1U << 0, true);
    check_trio(1U << 0, false);
    check_trio(1U << 2, true);
    check_trio(1U << 2, false);
}

static void
test_every_instance_culled_draws_and_tags_nothing_yet_is_still_asked(void) {
    check_trio(7U, true);
    check_trio(7U, false);
    check_trio(0U, true);
}

static void
split_quad(raster_rig_t* rig, r3d_lit_cluster_t clusters[2]) {
    static const uint16_t white[] = {UINT16_MAX, UINT16_MAX};
    r3d_quad_t* quad = &rig->quad[0];
    int16_t (*positions)[3] = (void*)rig->own;
    memcpy(positions, quad->mesh.positions, sizeof(int16_t) * 4 * 3);
    memcpy(positions + 4, quad->mesh.positions, sizeof(int16_t) * 4 * 3);
    clusters[0] = clusters[1] = quad->cluster;
    clusters[0].triangle_count = clusters[1].triangle_count = 1;
    clusters[1].triangle_first = 1;
    clusters[1].vertex_first = 4;
    quad->mesh.positions = (const int16_t (*)[3])positions;
    quad->mesh.vertex_count = 8;
    quad->mesh.colors = NULL;
    quad->mesh.face_colors = white;
    quad->mesh.clusters = clusters;
    quad->mesh.cluster_count = 2;
    quad->node.count = 2;
}

static void
test_cluster_values_and_constant_writers(void) {
    uint32_t base = 17;
    const raster_attachment_t per = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .writer = cluster_writer, .state = &base};
    const raster_attachment_t constant = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .writer = id_writer, .state = &base};
    const raster_attachment_t* both[] = {&per, &constant};
    raster_rig_t* r = rig_open(both, 2);
    r->raster.instance_count = 1;
    r3d_lit_cluster_t* clusters = calloc(2, sizeof(*clusters));
    TEST_ASSERT_NOT_NULL(clusters);
    split_quad(r, clusters);
    raster_rig_attach(r, both, 2);
    draw(r);
    const uint16_t* ids = raster_rig_attachment(r, 0);
    const uint16_t* fixed = raster_rig_attachment(r, 1);
    int seen[2] = {0};
    for (int p = 0; p < W * H; p++) {
        TEST_ASSERT_EQUAL_UINT16(17, fixed[p]);
        TEST_ASSERT_TRUE(ids[p] == 17 || ids[p] == 18);
        seen[ids[p] - 17]++;
    }
    TEST_ASSERT_TRUE(seen[0] > 0 && seen[1] > 0);
    TEST_ASSERT_EQUAL_UINT32(17, base);

    raster_buffers_t* const buffers = malloc(sizeof *buffers);
    TEST_ASSERT_NOT_NULL(buffers);
    *buffers = raster_carve(&r->raster);
    memset(raster_depth(&r->raster), 0, sizeof(uint16_t) * W * H);
    for (int k = 0; k < 2; k++) {
        raster_attachment_clear_zero(both[k], &r->raster,
                                     buffers->picture.attachment[GFX_ATTACHMENT_FURTHER + k].pixels, W * H);
    }
    r3d_span_writer_t writers[2] = {0};
    for (int k = 0; k < 2; k++) {
        TEST_ASSERT_TRUE(both[k]->writer(both[k], 0, &writers[k]));
        writers[k].attachment = GFX_ATTACHMENT_FURTHER + k;
    }
    r3d_span_target_t target = {.writers = writers, .writer_count = 2, .small_fill = &r3d_span_small_fill_default};
    gfx_target_window(&target.rows, &buffers->picture, 0, H);
    raster_lens(&r->raster, &r->view, 1, &r->lens);
    const uint16_t visible = 1;
    r3d_pipeline_transform(&r->quad[0].mesh, &r->lens, &visible, 1, buffers->cs, buffers->rows, false);
    r3d_pipeline_draw(&r->quad[0].mesh, &r->lens, &visible, 1, buffers->cs, buffers->rows, &target, buffers->work[0]);
    int drawn = 0;
    for (int p = 0; p < W * H; p++) {
        const bool won = raster_depth(&r->raster)[p] != 0;
        TEST_ASSERT_EQUAL_UINT16(won ? 18 : 0, ids[p]);
        TEST_ASSERT_EQUAL_UINT16(won ? 17 : 0, fixed[p]);
        drawn += won;
    }
    TEST_ASSERT_TRUE(drawn > 0);
    TEST_ASSERT_EQUAL_UINT32(17, writers[0].value);
    TEST_ASSERT_EQUAL_UINT32(17, writers[1].value);
    free(buffers);
    free(clusters);
}

static uint32_t
map_id(const void* pixels, image_format_t format, int pixel) {
    return format == IMAGE_U32 ? ((const uint32_t*)pixels)[pixel] : ((const uint16_t*)pixels)[pixel];
}

static void
check_id_range(raster_rig_t* r, image_format_t format, int count) {
    const void* ids = raster_rig_attachment(r, 0);
    int* seen = calloc((size_t)count + 1, sizeof(*seen));
    TEST_ASSERT_NOT_NULL(seen);
    for (int p = 0; p < W * H; p++) {
        const uint32_t id = map_id(ids, format, p);
        TEST_ASSERT_TRUE(id >= 1 && id <= (uint32_t)count);
        seen[id]++;
    }
    for (int id = 1; id <= count; id++) {
        TEST_ASSERT_TRUE(seen[id] > 0);
    }
    free(seen);
}

static void
check_empty_id(raster_rig_t* r, image_format_t format) {
    r->raster.instance_count = 1;
    r->raster.instances = &r->instance[1];
    draw(r);
    TEST_ASSERT_EQUAL_UINT32(0, map_id(raster_rig_attachment(r, 0), format, 0));
    raster_show(&r->raster);
    TEST_ASSERT_EQUAL_UINT16(r->raster.clear, raster_color(&r->raster)[0]);
}

static void
test_triangle_ids_are_contiguous_per_instance(void) {
    const int index = render_context_debug_view_named("triangles");
    TEST_ASSERT_TRUE(index > RENDER_DEBUG_VIEW_SHADED);
    const render_debug_view_t* row = render_context_debug_view(index);
    void* state = calloc(1, row->state_bytes);
    TEST_ASSERT_NOT_NULL(state);
    const raster_attachment_t view = row->attachment(state);
    TEST_ASSERT_EQUAL_INT(IMAGE_U32, view.format);
    const raster_attachment_t* one[] = {&view};
    raster_rig_t* r = rig_open(one, 1);
    for (int frame = 0; frame < 2; frame++) {
        draw(r);
        check_id_range(r, view.format, 4);
    }
    check_empty_id(r, view.format);
    raster_meshlets_t* triangles = state;
    triangles->next = UINT16_MAX;
    r3d_span_writer_t writer = {0};
    TEST_ASSERT_TRUE(view.writer(&view, 0, &writer));
    TEST_ASSERT_EQUAL_UINT32(UINT16_MAX, writer.value);
    TEST_ASSERT_EQUAL_UINT32((uint32_t)UINT16_MAX + r->instance[1].mesh->triangle_count, triangles->next);
    free(state);
}

static void
begin_wide_triangle_ids(const raster_attachment_t* self, const raster_t* raster, const render_view_t* view) {
    (void)view;
    raster_meshlets_t* state = self->state;
    state->next = (uint32_t)UINT16_MAX + 1;
    state->raster = raster;
}

static void
test_triangle_attachment_stores_and_shows_ids_wider_than_uint16(void) {
    raster_meshlets_t state = {0};
    raster_attachment_t view = raster_triangles_view(&state);
    view.begin = begin_wide_triangle_ids;
    const raster_attachment_t* const one[] = {&view};
    raster_rig_t* r = rig_open(one, 1);
    draw(r);
    raster_show(&r->raster);

    const uint32_t first = (uint32_t)UINT16_MAX + 1;
    const uint32_t* ids = raster_rig_attachment(r, 0);
    const gfx_color_t* colours = raster_color(&r->raster);
    for (int p = 0; p < W * H; p++) {
        TEST_ASSERT_TRUE(ids[p] >= first && ids[p] < state.next);
        TEST_ASSERT_EQUAL_UINT16(raster_meshlets_color(ids[p]), colours[p]);
    }
}

static void
test_meshlet_ranges_restart_each_draw_and_show_empty_as_clear(void) {
    raster_meshlets_t state = {0};
    const raster_attachment_t view = raster_meshlets_view(&state);
    const raster_attachment_t* one[] = {&view};
    raster_rig_t* r = rig_open(one, 1);
    r3d_lit_cluster_t clusters[2];
    split_quad(r, clusters);
    raster_rig_attach(r, one, 1);
    for (int frame = 0; frame < 2; frame++) {
        draw(r);
        const uint16_t* ids = raster_rig_attachment(r, 0);
        check_id_range(r, view.format, 3);
        TEST_ASSERT_EQUAL_UINT32(4, state.next);
        raster_show(&r->raster);
        const uint16_t* colors = raster_color(&r->raster);
        uint16_t palette[4] = {0};
        for (int p = 0; p < W * H; p++) {
            if (palette[ids[p]] != 0) {
                TEST_ASSERT_EQUAL_UINT16(palette[ids[p]], colors[p]);
            }
            palette[ids[p]] = colors[p];
        }
        TEST_ASSERT_TRUE(palette[1] != palette[2] && palette[2] != palette[3] && palette[1] != palette[3]);
    }
    check_empty_id(r, view.format);
}

/* The card copy's offset from the card, in world units: still in the picture. */
#define COPY_SHIFT 20.0F

static void
test_copies_share_a_hue_and_a_shape_drawn_once_is_grey(void) {
    raster_copies_t state = {0};
    const raster_attachment_t view = raster_copies_view(&state);
    const raster_attachment_t* one[] = {&view};
    raster_rig_t* r = rig_open(one, 1);
    draw(r);
    const uint16_t* ids = raster_rig_attachment(r, 0);
    for (int p = 0; p < W * H; p++) {
        TEST_ASSERT_EQUAL_UINT16(RASTER_COPIES_UNIQUE, ids[p]);
    }
    static const uint8_t red[4][3] = {{255, 0, 0}, {255, 0, 0}, {255, 0, 0}, {255, 0, 0}};
    r3d_lit_mesh_t* const copy = malloc(sizeof *copy);
    TEST_ASSERT_NOT_NULL(copy);
    *copy = *r->instance[1].mesh;
    copy->colors = red;
    mat4f_t* shifted = suite_test_calloc(1, sizeof(*shifted));
    *shifted = mat4f_identity();
    shifted->m[0][MAT3F_AXES] = COPY_SHIFT;
    const r3d_instance_t three[] = {r->instance[0], r->instance[1], {copy, shifted, NULL, NULL, false}};
    r->raster.instances = three;
    r->raster.instance_count = 3;
    raster_rig_attach(r, one, 1);
    draw(r);
    ids = raster_rig_attachment(r, 0);
    int seen[2] = {0};
    for (int p = 0; p < W * H; p++) {
        TEST_ASSERT_TRUE(ids[p] == 2 || ids[p] == RASTER_COPIES_UNIQUE);
        seen[ids[p] == 2]++;
    }
    TEST_ASSERT_TRUE(seen[0] > 0 && seen[1] > 0);
    TEST_ASSERT_EQUAL_UINT16(2, ids[(H / 2) * W + W / 2]);
    TEST_ASSERT_EQUAL_UINT16(RASTER_COPIES_UNIQUE, ids[0]);
    raster_show(&r->raster);
    const uint16_t* colors = raster_color(&r->raster);
    for (int p = 0; p < W * H; p++) {
        TEST_ASSERT_EQUAL_UINT16(ids[p] == 2 ? raster_meshlets_color(2) : RASTER_COPIES_GREY, colors[p]);
    }
    r->raster.instances = &r->instance[1];
    r->raster.instance_count = 1;
    raster_rig_attach(r, one, 1);
    draw(r);
    TEST_ASSERT_EQUAL_UINT16(0, ((const uint16_t*)raster_rig_attachment(r, 0))[0]);
    raster_show(&r->raster);
    TEST_ASSERT_EQUAL_UINT16(r->raster.clear, raster_color(&r->raster)[0]);
    free(copy);
}

/* Each mesh its own view, as each renderer holds: a shape drawn once, a shape
 * drawn twice and one drawn three times, interleaved. */
static void
test_copies_take_their_first_instance_and_each_shape_its_own_id(void) {
    static const int16_t one[1][3], two[1][3], three[1][3];
    static const r3d_lit_mesh_t meshes[] = {{.positions = one}, {.positions = two},   {.positions = three},
                                            {.positions = two}, {.positions = three}, {.positions = three}};

    enum { MESHES = sizeof meshes / sizeof meshes[0] };

    r3d_instance_t* instances = suite_test_calloc(MESHES, sizeof(*instances));
    for (int i = 0; i < MESHES; i++) {
        instances[i] = (r3d_instance_t){.mesh = &meshes[i]};
    }
    /* The census's share of a scratch, holding the drawn list a census of
     * these instances would: each in place, no copies kept. */
    raster_t raster = {.instances = instances, .instance_count = MESHES};
    raster.scratch = malloc(raster_culled_bytes(&raster));
    TEST_ASSERT_NOT_NULL(raster.scratch);
    const raster_buffers_t buffers = raster_carve(&raster);
    raster_census_place(&raster, &buffers);
    raster_copies_t state = {0};
    const raster_attachment_t view = raster_copies_view(&state);
    const render_view_t frame_view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
    view.begin(&view, &raster, &frame_view);
    const uint32_t expected[MESHES] = {RASTER_COPIES_UNIQUE, 2, 3, 2, 3, 3};
    for (int i = 0; i < MESHES; i++) {
        r3d_span_writer_t out = {0};
        TEST_ASSERT_TRUE(view.writer(&view, i, &out));
        TEST_ASSERT_EQUAL_UINT32(expected[i], out.value);
    }
    TEST_ASSERT_TRUE(raster_meshlets_color(2) != raster_meshlets_color(3));
    free(raster.scratch);
}

/* A kept copy is entry instance_count onward of the drawn list, past the
 * instances: its meshlets number by its own mesh's clusters. The slot past
 * the instances holds another mesh, so reading it instead shows. */
static void
test_a_kept_copy_numbers_its_meshlets_by_its_own_clusters(void) {
    static const r3d_lit_mesh_t placed = {.cluster_count = 2};
    static const r3d_lit_mesh_t copied = {.cluster_count = 3};
    static const r3d_lit_mesh_t past = {.cluster_count = 7};
    const r3d_instance_t instances[] = {{.mesh = &placed}, {.mesh = &past}};
    const r3d_batch_t batch = {.copy_count = 1};
    const r3d_batch_draw_t packed = {.instance = {.mesh = &copied}, .batch = &batch};
    raster_t raster = {.instances = instances, .instance_count = 1, .batches = &packed, .batch_count = 1};
    raster.scratch = malloc(raster_culled_bytes(&raster));
    TEST_ASSERT_NOT_NULL(raster.scratch);
    const raster_buffers_t buffers = raster_carve(&raster);
    raster_census_place(&raster, &buffers);
    buffers.copies[0] = packed;
    raster_census_head(&raster)->copy_count = 1;
    raster_meshlets_t state = {0};
    const raster_attachment_t view = raster_meshlets_view(&state);
    const render_view_t frame_view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
    view.begin(&view, &raster, &frame_view);
    const uint32_t expected[] = {1, 1 + placed.cluster_count};
    for (int i = 0; i < raster_drawn_count(&raster); i++) {
        r3d_span_writer_t out = {0};
        TEST_ASSERT_TRUE(view.writer(&view, i, &out));
        TEST_ASSERT_EQUAL_UINT32(expected[i], out.value);
    }
    TEST_ASSERT_EQUAL_UINT32(1 + placed.cluster_count + copied.cluster_count, state.next);
    free(raster.scratch);
}

/* Both quads test the centre. The card writes it first in either input order. */
static void
test_overdraw_counts_every_fill_and_each_win(void) {
    static const int16_t (*const card_first[RASTER_RIG_QUADS])[3] = {raster_rig_card, raster_rig_wall};
    const int16_t (*const* const orders[])[3] = {raster_rig_wall_and_card, card_first};
    const int centre = (H / 2 * W) + (W / 2);
    const int corner = (2 * W) + 2;
    for (int i = 0; i < 2; i++) {
        raster_overdraw_t state = {0};
        const raster_attachment_t view = raster_overdraw_view(&state);
        const raster_attachment_t* one[] = {&view};
        raster_rig_t* r = raster_rig_open(orders[i], RASTER_RIG_QUADS, 0, W, H, 0);
        raster_rig_attach(r, one, 1);
        r->view = render_view_fixture(&raster_rig_camera, &r->raster, 0);
        r->view.skip_hidden = true;
        raster_draw(&r->raster, &r->view);
        const raster_overdraw_px_t* layers = raster_rig_attachment(r, 0);
        TEST_ASSERT_EQUAL_UINT8(2, layers[centre].tested);
        TEST_ASSERT_EQUAL_UINT8(1, layers[centre].written);
        TEST_ASSERT_EQUAL_UINT8(1, layers[corner].tested);
        TEST_ASSERT_EQUAL_UINT8(1, layers[corner].written);
        int32_t both = 0;
        for (int p = 0; p < W * H; p++) {
            TEST_ASSERT_TRUE(layers[p].tested >= 1);
            both += layers[p].tested == 2;
        }
        raster_show(&r->raster);
        const raster_overdraw_frame_t f = raster_overdraw_frame(&state);
        TEST_ASSERT_EQUAL_INT32(W * H, f.pixels);
        TEST_ASSERT_EQUAL_INT64(W * H + both, f.tested);
        TEST_ASSERT_EQUAL_INT64(W * H, f.written);
        TEST_ASSERT_EQUAL_INT(2, f.tested_max);
        TEST_ASSERT_EQUAL_INT(1, f.written_max);
        TEST_ASSERT_TRUE(raster_color(&r->raster)[centre] != raster_color(&r->raster)[corner]);
        raster_rig_release();
    }
}

static void
test_depth_and_tiles_rows_use_no_scratch(void) {
    raster_rig_t* r = rig_open(NULL, 0);
    const size_t plain = raster_scratch_bytes(&r->raster);
    for (int i = 0; i < 2; i++) {
        const raster_attachment_t view = render_context_debug_view(i + 1)->attachment(NULL);
        const raster_attachment_t* one[] = {&view};
        raster_rig_attach(r, one, 1);
        TEST_ASSERT_EQUAL_size_t(plain, raster_scratch_bytes(&r->raster));
        draw(r);
    }
}

static bool
partial_writer(const raster_attachment_t* self, int instance, r3d_span_writer_t* out) {
    if (instance == 0) {
        out->step = R3D_SPAN_STEP_CLUSTER;
        return false;
    }
    TEST_ASSERT_EQUAL_INT(R3D_SPAN_STEP_NONE, out->step);
    return id_writer(self, instance, out);
}

static void
test_writer_slot_is_zeroed_before_each_hook(void) {
    uint32_t base = 1;
    const raster_attachment_t view = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .writer = partial_writer, .state = &base};
    const raster_attachment_t* one[] = {&view};
    draw(rig_open(one, 1));
}

static void
test_same_view_survives_frames_and_contexts_own_their_states(void) {
    raster_rig_t* r = rig_open(NULL, 0);
    render_context_t* contexts = calloc(2, sizeof(*contexts));
    TEST_ASSERT_NOT_NULL(contexts);
    render_context_t* a = &contexts[0];
    render_context_t* b = &contexts[1];
    render_context_set_scale(a, 100);
    render_context_set_scale(b, 100);
    const int view = render_context_debug_view_named("meshlets");
    render_context_set_debug_view(a, view);
    render_context_set_debug_view(b, view);
    const void* state = a->debug_view_state;
    TEST_ASSERT_TRUE(a->debug_view_state != b->debug_view_state);
    for (int frame = 0; frame < 3; frame++) {
#ifdef HOST_HEAP_ARENA
        size_t blocks, bytes, after_blocks, after_bytes;
        heap_arena_snapshot(&blocks, &bytes);
#endif
        render_context_set_debug_view(a, view);
        TEST_ASSERT_EQUAL_PTR(state, a->debug_view_state);
#ifdef HOST_HEAP_ARENA
        heap_arena_snapshot(&after_blocks, &after_bytes);
        TEST_ASSERT_EQUAL_size_t(blocks, after_blocks);
        TEST_ASSERT_EQUAL_size_t(bytes, after_bytes);
#endif
        const render_view_t frame_view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
        TEST_ASSERT_TRUE(render_context_draw(a, r->instance, 2, &frame_view, 0));
        TEST_ASSERT_EQUAL_PTR(state, a->debug_view_state);
        TEST_ASSERT_TRUE(((const raster_meshlets_t*)state)->next > 1);
        TEST_ASSERT_EQUAL_UINT32(0, ((const raster_meshlets_t*)b->debug_view_state)->next);
    }
    render_context_release(a);
    TEST_ASSERT_NOT_NULL(b->debug_view_state);
    render_context_release(b);
    free(contexts);
}

static void
test_zero_context_draws_shaded_and_meshlet_context_paints_colour(void) {
    raster_rig_t* r = rig_open(NULL, 0);
    render_context_t* c = calloc(1, sizeof(*c)); /* too big for the device stack */
    TEST_ASSERT_NOT_NULL(c);
    TEST_ASSERT_EQUAL_INT(RENDER_DEBUG_VIEW_SHADED, c->debug_view);
    render_context_set_debug_view(c, RENDER_DEBUG_VIEW_SHADED);
    TEST_ASSERT_EQUAL_INT(0, c->debug_view);
    render_context_set_scale(c, 100);
    const render_view_t frame_view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, 2, &frame_view, 0));
    TEST_ASSERT_EQUAL_INT(0, c->raster.attachment_count);
    uint16_t* shaded = malloc(sizeof(uint16_t) * W * H);
    TEST_ASSERT_NOT_NULL(shaded);
    memcpy(shaded, raster_color(&c->raster), sizeof(uint16_t) * W * H);
    render_context_set_debug_view(c, render_context_debug_view_named("meshlets"));
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, 2, &frame_view, 0));
    TEST_ASSERT_TRUE(memcmp(shaded, raster_color(&c->raster), sizeof(uint16_t) * W * H) != 0);
    free(shaded);
    render_context_release(c);
    free(c);
}

/* A view that shows curves draws them whenever it is picked, not only when a
 * caller turned the curves setting on first; another view keeps the setting. */
static void
test_a_view_that_needs_curves_draws_them_when_picked(void) {
    raster_rig_t* r = rig_open(NULL, 0);
    render_context_t* c = calloc(1, sizeof(*c)); /* too big for the device stack */
    TEST_ASSERT_NOT_NULL(c);
    render_context_set_scale(c, 100);
    TEST_ASSERT_FALSE(c->settings.curves);
    const render_view_t frame_view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, 2, &frame_view, 0));
    TEST_ASSERT_FALSE(c->drawn_settings.curves);
    render_context_set_debug_view(c, render_context_debug_view_named("curve-lod"));
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, 2, &frame_view, 0));
    TEST_ASSERT_TRUE(c->drawn_settings.curves);
    render_context_set_debug_view(c, render_context_debug_view_named("meshlets"));
    TEST_ASSERT_TRUE(render_context_draw(c, r->instance, 2, &frame_view, 0));
    TEST_ASSERT_FALSE(c->drawn_settings.curves);
    render_context_release(c);
    free(c);
}

#ifdef HOST_HEAP_ARENA
typedef struct held_block {
    struct held_block* next;
} held_block_t;

static held_block_t*
hold_app_heap(void) {
    held_block_t* head = NULL;
    for (size_t bytes = memory_largest_block(MEMORY_APP); bytes >= sizeof(held_block_t);) {
        held_block_t* block = memory_alloc(bytes, MEMORY_APP);
        if (block == NULL) {
            bytes /= 2;
        } else {
            block->next = head;
            head = block;
            bytes = memory_largest_block(MEMORY_APP);
        }
    }
    return head;
}

static void
release_app_heap(held_block_t* head) {
    while (head != NULL) {
        held_block_t* next = head->next;
        memory_free(head);
        head = next;
    }
}

static void
test_failed_view_allocation_leaves_shaded(void) {
    render_context_t* c = calloc(1, sizeof(*c)); /* too big for the device stack */
    TEST_ASSERT_NOT_NULL(c);
    render_context_set_debug_view(c, render_context_debug_view_named("depth"));
    held_block_t* occupied = hold_app_heap();
    TEST_ASSERT_NOT_NULL(occupied);
    render_context_set_debug_view(c, render_context_debug_view_named("meshlets"));
    release_app_heap(occupied);
    TEST_ASSERT_EQUAL_INT(0, c->debug_view);
    TEST_ASSERT_NULL(c->debug_view_state);
    TEST_ASSERT_NULL(c->raster.attachments);
    TEST_ASSERT_EQUAL_INT(0, c->raster.attachment_count);
    render_context_release(c);
    free(c);
}
#endif

static void
test_view_table_and_context_ownership(void) {
    render_context_t* c = calloc(1, sizeof(*c)); /* too big for the device stack */
    TEST_ASSERT_NOT_NULL(c);
#ifdef HOST_HEAP_ARENA
    size_t before_blocks, before_bytes, blocks, bytes;
    heap_arena_snapshot(&before_blocks, &before_bytes);
    const size_t app_before = app_heap_blocks();
#endif
    static const char* const names[] = {"depth",    "tiles",  "meshlets",  "cull",      "boxes",    "probes",
                                        "overdraw", "copies", "triangles", "curve-lod", "wireframe"};
    TEST_ASSERT_EQUAL_INT(sizeof names / sizeof names[0], RENDER_DEBUG_VIEW_COUNT);
    TEST_ASSERT_EQUAL_INT(RENDER_DEBUG_VIEW_SHADED, render_context_debug_view_named("shaded"));
    TEST_ASSERT_EQUAL_INT(RENDER_DEBUG_VIEW_UNKNOWN, render_context_debug_view_named("unknown"));
    TEST_ASSERT_NULL(render_context_debug_view(RENDER_DEBUG_VIEW_SHADED));
    TEST_ASSERT_NULL(render_context_debug_view(RENDER_DEBUG_VIEW_COUNT + 1));
    TEST_ASSERT_EQUAL_STRING("shaded", render_context_debug_view_name(RENDER_DEBUG_VIEW_SHADED));
    TEST_ASSERT_NULL(render_context_debug_view_name(RENDER_DEBUG_VIEW_COUNT + 1));
    for (int i = 1; i <= RENDER_DEBUG_VIEW_COUNT; i++) {
        const render_debug_view_t* row = render_context_debug_view(i);
        TEST_ASSERT_NOT_NULL(row);
        TEST_ASSERT_EQUAL_STRING(names[i - 1], row->name);
        TEST_ASSERT_EQUAL_STRING(row->name, render_context_debug_view_name(i));
        TEST_ASSERT_EQUAL_INT(i, render_context_debug_view_named(row->name));
        for (int j = 1; j < i; j++) {
            TEST_ASSERT_TRUE(strcmp(row->name, render_context_debug_view(j)->name) != 0);
        }
        render_context_set_debug_view(c, i);
        TEST_ASSERT_EQUAL_INT(i, c->debug_view);
        TEST_ASSERT_EQUAL_INT(1, c->raster.attachment_count);
        TEST_ASSERT_EQUAL_PTR(&c->debug_view_attachment, c->raster.attachments[0]);
        const raster_attachment_t expected = row->attachment(NULL);
        TEST_ASSERT_TRUE(c->debug_view_attachment.show == expected.show);
        TEST_ASSERT_EQUAL_INT(expected.format, c->debug_view_attachment.format);
        TEST_ASSERT_EQUAL_PTR(c->debug_view_state, c->debug_view_attachment.state);
        const bool per_triangle = row->attachment == raster_triangles_view || row->attachment == raster_wireframe_view;
        if (row->attachment == raster_meshlets_view || per_triangle) {
            const raster_meshlets_t* state = c->debug_view_state;
            TEST_ASSERT_NOT_NULL(state);
            const r3d_span_step_t step = per_triangle ? R3D_SPAN_STEP_TRIANGLE : R3D_SPAN_STEP_CLUSTER;
            TEST_ASSERT_EQUAL_INT(step, state->step);
            TEST_ASSERT_EQUAL_UINT64(0, state->next);
            TEST_ASSERT_NULL(state->raster);
        } else if (row->state_bytes > 0) {
            TEST_ASSERT_NOT_NULL(c->debug_view_state);
            for (size_t k = 0; k < row->state_bytes; k++) {
                TEST_ASSERT_EQUAL_UINT8(0, ((const uint8_t*)c->debug_view_state)[k]);
            }
        }
#ifdef HOST_HEAP_ARENA
        heap_arena_snapshot(&blocks, &bytes);
        TEST_ASSERT_EQUAL_size_t(before_blocks, blocks);
        TEST_ASSERT_EQUAL_size_t(app_before + (row->state_bytes > 0), app_heap_blocks());
#endif
    }
    render_context_set_debug_view(c, RENDER_DEBUG_VIEW_SHADED);
    TEST_ASSERT_NULL(c->debug_view_state);
    TEST_ASSERT_EQUAL_INT(0, c->raster.attachment_count);
#ifdef HOST_HEAP_ARENA
    heap_arena_snapshot(&blocks, &bytes);
    TEST_ASSERT_EQUAL_size_t(before_blocks, blocks);
    TEST_ASSERT_EQUAL_size_t(before_bytes, bytes);
#endif
    render_context_set_debug_view(c, RENDER_DEBUG_VIEW_COUNT);
    render_context_release(c);
    TEST_ASSERT_NULL(c->debug_view_state);
    TEST_ASSERT_EQUAL_INT(0, c->debug_view);
#ifdef HOST_HEAP_ARENA
    heap_arena_snapshot(&blocks, &bytes);
    TEST_ASSERT_EQUAL_size_t(before_blocks, blocks);
    TEST_ASSERT_EQUAL_size_t(before_bytes, bytes);
#endif
    free(c);
}

#ifndef DEVICE_BUILD
static void
test_printed_views_match_the_declared_names(void) {
    FILE* out = tmpfile();
    TEST_ASSERT_NOT_NULL(out);
    render_context_print_debug_views(out);
    rewind(out);
    char names[128] = {0};
    const size_t bytes = fread(names, 1, sizeof names - 1, out);
    fclose(out);
    TEST_ASSERT_EQUAL_STRING(
        "shaded, depth, tiles, meshlets, cull, boxes, probes, overdraw, copies, triangles, curve-lod, wireframe",
        names);
    int count = 1;
    for (size_t i = 0; i < bytes; i++) {
        count += names[i] == ',';
    }
    TEST_ASSERT_EQUAL_INT(RENDER_DEBUG_VIEW_COUNT + 1, count);
}
#endif

static void
test_meshlet_writer_accepts_the_last_uint16_id(void) {
    static const r3d_lit_mesh_t meshes[] = {{.cluster_count = UINT16_MAX - 1}, {.cluster_count = 1}};
    const r3d_instance_t instances[] = {{.mesh = &meshes[0]}, {.mesh = &meshes[1]}};
    const raster_t raster = {.instances = instances, .instance_count = 2};
    raster_meshlets_t state = {0};
    const raster_attachment_t view = raster_meshlets_view(&state);
    const render_view_t frame_view = render_view_fixture_at(&raster_rig_camera, (viewport_t){W, H, 0});
    view.begin(&view, &raster, &frame_view);
    r3d_span_writer_t out = {0};
    TEST_ASSERT_TRUE(view.writer(&view, 0, &out));
    TEST_ASSERT_EQUAL_UINT32(1, out.value);
    TEST_ASSERT_TRUE(view.writer(&view, 1, &out));
    TEST_ASSERT_EQUAL_UINT32(UINT16_MAX, out.value);
    TEST_ASSERT_EQUAL_UINT32((uint32_t)UINT16_MAX + 1, state.next);
}

#define SMALL_FILL_CAMERA_DISTANCE 8

static raster_rig_t*
small_fill_fixture(bool at_gate) {
    static const int16_t corners[4][3] = {{-1, -1, 0}, {1, -1, 0}, {1, 1, 0}, {-1, 1, 0}};
    static const int16_t gate_corners[4][3] = {{0, 0, 0}, {1, 0, 0}, {1, 1, 0}, {0, 1, 0}};
    const int16_t (*const positions[])[3] = {at_gate ? gate_corners : corners};
    static const uint8_t colors[4][3] = {{32, 80, 96}, {128, 112, 48}, {224, 160, 144}, {48, 96, 80}};
    const float tangent = at_gate ? H / (2.0F * SMALL_FILL_CAMERA_DISTANCE * (R3D_SPAN_SMALL_MAX_SIDE + 1)) : 1.0F;
    const fixture_camera_t close = {{0, 0, -SMALL_FILL_CAMERA_DISTANCE}, {0, 0, 1}, tangent, 1};
    raster_rig_t* r = raster_rig_open(positions, 1, 0, W, H, W * H * sizeof(uint16_t) * SMALL_FILL_STYLE_COUNT);
    r->quad[0].mesh.colors = colors;
    r->view = render_view_fixture(&close, &r->raster, 0);
    return r;
}

static __attribute__((noinline)) void
small_fill_reference(raster_rig_t* r, render_small_fill_settings_t fill) {
    uint16_t* color = (uint16_t*)r->own;
    uint16_t* depth = color + W * H;
    for (int i = 0; i < W * H; i++) {
        color[i] = r->raster.clear;
        depth[i] = R3D_DEPTH_EMPTY;
    }
    r3d_span_small_fill_t resolved;
    r3d_span_small_fill_resolve(&resolved, fill);
    r3d_span_target_t target = r3d_span_target(color, depth, W, 0, H);
    target.small_fill = &resolved;
    r3d_span_vertex_t vertices[4];
    const float pixels_per_unit = r->view.lens.fx / SMALL_FILL_CAMERA_DISTANCE;
    for (int k = 0; k < 4; k++) {
        const int16_t* position = r->quad[0].mesh.positions[k];
        const uint8_t* rgb = r->quad[0].mesh.colors[k];
        vertices[k] = (r3d_span_vertex_t){mathf_round_i32((W / 2.0F + position[0] * pixels_per_unit) * R3D_SUBPIXEL),
                                          mathf_round_i32((H / 2.0F - position[1] * pixels_per_unit) * R3D_SUBPIXEL),
                                          1.0F / SMALL_FILL_CAMERA_DISTANCE,
                                          rgb[0],
                                          rgb[1],
                                          rgb[2]};
    }
    for (int triangle = 0; triangle < 2; triangle++) {
        const uint16_t* indices = r->quad[0].mesh.triangles[triangle];
        r3d_span_triangle(&target, vertices + indices[0], vertices + indices[1], vertices + indices[2]);
    }
}

/* The raster draws with `settings`, whose small fill is `fill`. */
static void
set_small_fill(raster_rig_t* r, render_settings_t* settings, render_small_fill_settings_t fill) {
    settings->small_fill = fill;
    r->raster.settings = settings;
}

static void
assert_small_fill_sequence(raster_rig_t* r, render_small_fill_settings_t fill) {
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    small_fill_reference(r, fill);
    const size_t bytes = W * H * sizeof(uint16_t);
    uint16_t* expected = (uint16_t*)r->own + 2 * W * H;
    memcpy(expected, r->own, bytes);
    set_small_fill(r, &settings, fill);
    raster_draw(&r->raster, &r->view);
    TEST_ASSERT_EQUAL_MEMORY(expected, raster_color(&r->raster), bytes);
    for (int axis = 0; axis < 2; axis++) {
        render_small_fill_settings_t other = fill;
        if (axis == 0) {
            other.gate = fill.gate == 0 ? SMALL_FILL_GATE_MAX : 0;
        } else {
            other.style = (fill.style + 1) % SMALL_FILL_STYLE_COUNT;
        }
        small_fill_reference(r, other);
        set_small_fill(r, &settings, other);
        raster_draw(&r->raster, &r->view);
        TEST_ASSERT_EQUAL_MEMORY(r->own, raster_color(&r->raster), bytes);
        set_small_fill(r, &settings, fill);
        raster_census(&r->raster, &r->view);
        raster_draw_culled(&r->raster, &r->view);
        TEST_ASSERT_EQUAL_MEMORY(expected, raster_color(&r->raster), bytes);
        raster_draw(&r->raster, &r->view);
        TEST_ASSERT_EQUAL_MEMORY(expected, raster_color(&r->raster), bytes);
    }
    r->raster.settings = NULL;
}

static void
test_settings_small_fill_styles_and_frame_isolation(void) {
    raster_rig_t* r = small_fill_fixture(false);
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_SMOOTH.ceiling, raster_settings(&r->raster).small_fill.ceiling);
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_SMOOTH.gate, raster_settings(&r->raster).small_fill.gate);
    TEST_ASSERT_EQUAL_INT(SMALL_FILL_FLAT, raster_settings(&r->raster).small_fill.style);
    render_settings_t settings = RENDER_SETTINGS_DEFAULT;
    uint16_t* frames = (uint16_t*)r->own;
    const size_t bytes = W * H * sizeof(*frames);
    for (small_fill_style_t style = SMALL_FILL_FLAT; style < SMALL_FILL_STYLE_COUNT; style++) {
        set_small_fill(r, &settings, (render_small_fill_settings_t){SMALL_FILL_CEILING_FAST, 0, style});
        raster_draw(&r->raster, &r->view);
        memcpy(frames + style * W * H, raster_color(&r->raster), bytes);
        for (int previous = SMALL_FILL_FLAT; previous < (int)style; previous++) {
            TEST_ASSERT_NOT_EQUAL(0, memcmp(frames + previous * W * H, frames + style * W * H, bytes));
        }
    }
    for (small_fill_style_t style = SMALL_FILL_FLAT; style < SMALL_FILL_STYLE_COUNT; style++) {
        set_small_fill(r, &settings, (render_small_fill_settings_t){SMALL_FILL_CEILING_FAST, 0, style});
        raster_census(&r->raster, &r->view);
        raster_draw_culled(&r->raster, &r->view);
        TEST_ASSERT_EQUAL_MEMORY(frames + style * W * H, raster_color(&r->raster), bytes);
    }
    r->raster.settings = NULL;
}

static void
test_settings_small_fill_frame_transition_limits(void) {
    raster_rig_t* r = small_fill_fixture(true);
    static const int ceilings[] = {0, R3D_SPAN_SMALL_MAX_SIDE, R3D_SPAN_SMALL_MAX_SIDE + 1, UINT8_MAX};
    static const int gates[] = {0, SMALL_FILL_GATE_FAST, SMALL_FILL_GATE_MAX};
    for (size_t ceiling = 0; ceiling < sizeof ceilings / sizeof ceilings[0]; ceiling++) {
        for (size_t gate = 0; gate < sizeof gates / sizeof gates[0]; gate++) {
            for (small_fill_style_t style = SMALL_FILL_FLAT; style < SMALL_FILL_STYLE_COUNT; style++) {
                assert_small_fill_sequence(r, (render_small_fill_settings_t){ceilings[ceiling], gates[gate], style});
            }
        }
    }
}

static void
test_split_state_forgets_every_share(void) {
    raster_split_t split;
    for (int i = 0; i < RASTER_SPLIT_INSTANCES; i++) {
        split.top_offset[i] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
        split.transform_offset[i] = JOB_SHARE_MAX - JOB_SHARE_EVEN;
    }
    split.upscale_offset = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    raster_split_forget(&split);
    for (int i = 0; i < RASTER_SPLIT_INSTANCES; i++) {
        TEST_ASSERT_EQUAL_INT(0, split.top_offset[i]);
        TEST_ASSERT_EQUAL_INT(0, split.transform_offset[i]);
    }
    TEST_ASSERT_EQUAL_INT(0, split.upscale_offset);
}

/* The draw split of the first instance's batch, which holds it alone. */
static int
first_instance_split(const r3d_lit_mesh_t* mesh, const raster_buffers_t* buffers, int height, int top_permille) {
    const r3d_pipeline_part_t part = {mesh, buffers->culled + 1, buffers->culled[0], buffers->rows};
    return r3d_pipeline_draw_split(&part, 1, NULL, height, top_permille, NULL);
}

typedef struct {
    int top, even;
} split_rows_t;

static void
split_clear(const raster_attachment_t* self, const raster_t* raster, void* pixels, size_t count) {
    memset(pixels, 0, count);
    const raster_buffers_t buffers = raster_carve(raster);
    if (pixels == gfx_target_row(&buffers.picture, GFX_ATTACHMENT_FURTHER, 0)) {
        split_rows_t* rows = self->state;
        rows->top = (int)count / raster->width;
        rows->even = first_instance_split(raster->instances[0].mesh, &buffers, raster->height, JOB_SHARE_EVEN);
    }
}

static void
test_split_feedback_preserves_pixels_and_null_uses_even_rows(void) {
    split_rows_t rows = {0};
    const uint32_t factor = 1;
    const raster_attachment_t tags = {
        .format = IMAGE_U16, .clear = raster_attachment_clear_zero, .writer = id_writer, .state = (void*)&factor};
    const raster_attachment_t attachment = {.format = IMAGE_U16, .clear = split_clear, .state = &rows};
    const raster_attachment_t* attached[] = {&attachment, &tags};
    raster_rig_t* r = rig_open(attached, 2);
    draw(r);
    TEST_ASSERT_EQUAL_INT(rows.even, rows.top);
    const gfx_color_t* picture = raster_color(&r->raster);
    const size_t bytes = gfx_attachment_bytes(IMAGE_U16, W, H);
    void* expected = malloc(2 * bytes);
    TEST_ASSERT_NOT_NULL(expected);
    memcpy(expected, picture, bytes);
    memcpy((uint8_t*)expected + bytes, raster_rig_attachment(r, 1), bytes);
    raster_split_t split = {0};
    r->raster.split = &split;
    draw(r);
    TEST_ASSERT_EQUAL_INT(rows.even, rows.top);
    for (int share = JOB_SHARE_MIN; share <= JOB_SHARE_MAX; share += (JOB_SHARE_MAX - JOB_SHARE_MIN) / 2) {
        for (int i = 0; i < r->raster.instance_count; i++) {
            split.top_offset[i] = (int16_t)(share - JOB_SHARE_EVEN);
        }
        draw(r);
        TEST_ASSERT_TRUE(share < JOB_SHARE_EVEN    ? rows.top < rows.even
                         : share == JOB_SHARE_EVEN ? rows.top == rows.even
                                                   : rows.top > rows.even);
        TEST_ASSERT_EQUAL_MEMORY(expected, picture, bytes);
        TEST_ASSERT_EQUAL_MEMORY((uint8_t*)expected + bytes, raster_rig_attachment(r, 1), bytes);
    }
    free(expected);
}

#ifndef DEVICE_BUILD
static void
test_a_tiny_batch_keeps_its_transform_and_draw_offsets(void) {
    raster_rig_t* r = raster_rig_open(raster_rig_wall_and_card, 1, 0, W, H, 0);
    const int16_t offset = JOB_SHARE_MAX - JOB_SHARE_EVEN;
    raster_split_t split = {.top_offset = {offset}, .transform_offset = {offset}};
    r->raster.split = &split;
    r->view = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    const raster_stats_t stats = raster_census(&r->raster, &r->view);
    TEST_ASSERT_EQUAL_INT(1, stats.clusters);
    TEST_ASSERT_FALSE(job_fork_pays(r->quad[0].cluster.vertex_count, R3D_TRANSFORM_SPLIT_VERTEX_NS));

    /* Steering moves the offset when the two halves take different positive times. */
    const int64_t readings_us[] = {0, 8, 15, 21, 26, 30, 33, 35, 36};
    clock_fake_script(readings_us, sizeof readings_us / sizeof readings_us[0]);
    raster_draw_culled(&r->raster, &r->view);
    clock_fake_reset();
    TEST_ASSERT_EQUAL_INT(offset, split.transform_offset[0]);
    TEST_ASSERT_EQUAL_INT(offset, split.top_offset[0]);
}

static int* observed_top;

static void
observe_split_span(const r3d_span_writer_t* writer, const gfx_target_t* rows, int y, int first, int last, int32_t z,
                   int32_t dz) {
    if (rows->first_row == 0) {
        observed_top[writer->value] = gfx_target_end_row(rows);
    }
}

static bool
observe_split_writer(const raster_attachment_t* self, int instance, r3d_span_writer_t* out) {
    out->span = observe_split_span;
    out->value = (uint32_t)instance;
    return true;
}

static void
test_draw_retains_only_the_drawn_instance_and_bounds_state(void) {
    const raster_attachment_t observer = {.format = IMAGE_U16, .writer = observe_split_writer};
    const raster_attachment_t* attached[] = {&observer};
    raster_rig_t* r = rig_open(attached, 1);
    r3d_instance_t* instances = malloc(sizeof(r3d_instance_t) * (RASTER_SPLIT_INSTANCES + 1));
    TEST_ASSERT_NOT_NULL(instances);
    for (int i = 0; i <= RASTER_SPLIT_INSTANCES; i++) {
        instances[i] = r->instance[0];
    }

    struct {
        raster_split_t split;
        int16_t sentinel;
    } state = {.sentinel = JOB_SHARE_MIN};

    r->raster.instances = instances;
    r->raster.instance_count = RASTER_SPLIT_INSTANCES + 1;
    memory_free(r->raster.scratch);
    r->raster.scratch = memory_alloc(raster_scratch_bytes(&r->raster), MEMORY_APP);
    TEST_ASSERT_NOT_NULL(r->raster.scratch);
    r->raster.split = &state.split;
    int top_rows[RASTER_SPLIT_INSTANCES + 1] = {0};
    observed_top = top_rows;
    for (int i = 0; i < RASTER_SPLIT_INSTANCES; i++) {
        state.split.top_offset[i] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    }
    draw(r);
    const raster_buffers_t buffers = raster_carve(&r->raster);
    const int even = first_instance_split(instances[0].mesh, &buffers, H, JOB_SHARE_EVEN);
    TEST_ASSERT_EQUAL_INT(even, observed_top[RASTER_SPLIT_INSTANCES]);
    const int retained = first_instance_split(instances[0].mesh, &buffers, H, JOB_SHARE_MIN);
    TEST_ASSERT_EQUAL_INT(retained, observed_top[RASTER_SPLIT_INSTANCES - 1]);
    TEST_ASSERT_EQUAL_INT(JOB_SHARE_MIN, state.sentinel);

    r->raster.instance_count = 2;
    const raster_split_t before = state.split;
    memset(top_rows, 0, sizeof top_rows);
    draw(r);
    for (int i = 0; i < r->raster.instance_count; i++) {
        TEST_ASSERT_GREATER_THAN_INT(0, observed_top[i]);
        TEST_ASSERT_INT_WITHIN((JOB_SHARE_MAX - JOB_SHARE_MIN) / 2, 0, state.split.top_offset[i]);
    }
    for (int i = 2; i < RASTER_SPLIT_INSTANCES; i++) {
        TEST_ASSERT_EQUAL_INT(0, observed_top[i]);
        TEST_ASSERT_EQUAL_INT(before.top_offset[i], state.split.top_offset[i]);
    }
    TEST_ASSERT_EQUAL_INT(JOB_SHARE_MIN, state.sentinel);
    free(instances);
}

/* Two walls side by side, neither hiding the other, each filling its half of every row. */
static const int16_t split_left[4][3] = {{-400, -400, 0}, {-10, -400, 0}, {-10, 400, 0}, {-400, 400, 0}};
static const int16_t split_right[4][3] = {{10, -400, 0}, {400, -400, 0}, {400, 400, 0}, {10, 400, 0}};

static void
draw_nearest_first(raster_rig_t* r) {
    r->view = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    r->view.skip_hidden = true;
    raster_draw(&r->raster, &r->view);
    TEST_ASSERT_NOT_NULL(raster_census_head(&r->raster)->order);
}

static void
test_a_swapped_draw_order_keeps_each_instances_share(void) {
    enum { LEFT, RIGHT, SIDES, NEARER = -40 };

    const int16_t (*const walls[SIDES])[3] = {split_left, split_right};
    const raster_attachment_t observer = {.format = IMAGE_U16, .writer = observe_split_writer};
    const raster_attachment_t* attached[] = {&observer};
    raster_rig_t* r = raster_rig_open(walls, SIDES, 1U << LEFT | 1U << RIGHT, W, H, 0);
    raster_rig_attach(r, attached, 1);
    int top_rows[SIDES] = {0};
    observed_top = top_rows;
    raster_split_t split = {0};
    r->raster.split = &split;
    r->model[LEFT] = mat4f_identity();
    r->model[RIGHT] = mat4f_identity();
    r->model[LEFT].m[2][MAT3F_AXES] = NEARER;
    draw_nearest_first(r);
    TEST_ASSERT_EQUAL_INT(LEFT, raster_census_head(&r->raster)->order[0].entry);
    split.top_offset[0] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    split.top_offset[1] = JOB_SHARE_MAX - JOB_SHARE_EVEN;
    draw_nearest_first(r);
    const int left_rows = top_rows[LEFT];
    const int right_rows = top_rows[RIGHT];
    TEST_ASSERT_LESS_THAN_INT(right_rows, left_rows);

    split.top_offset[0] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    split.top_offset[1] = JOB_SHARE_MAX - JOB_SHARE_EVEN;
    r->model[LEFT].m[2][MAT3F_AXES] = 0;
    r->model[RIGHT].m[2][MAT3F_AXES] = NEARER;
    memset(top_rows, 0, sizeof top_rows);
    draw_nearest_first(r);
    TEST_ASSERT_EQUAL_INT(RIGHT, raster_census_head(&r->raster)->order[0].entry);
    TEST_ASSERT_LESS_THAN_INT(top_rows[RIGHT], top_rows[LEFT]);
}
#endif

static void
check_place(const raster_split_t* split, int place, int entry, int share) {
    TEST_ASSERT_EQUAL_INT(entry + 1, split->owner[place]);
    TEST_ASSERT_EQUAL_INT(share, split->top_offset[place]);
    TEST_ASSERT_EQUAL_INT(-share, split->transform_offset[place]);
}

static void
test_a_batchs_shares_move_with_it_and_a_new_one_starts_from_its_place(void) {
    raster_split_t split = {.owner = {4, 7, 2}, .top_offset = {40, 70, 20}, .transform_offset = {-40, -70, -20}};
    const raster_split_t before = split;
    raster_split_place(&split, &before, 0, 1);
    raster_split_place(&split, &before, 1, 9); /* never seen */
    raster_split_place(&split, &before, 2, 3);
    check_place(&split, 0, 1, 20);
    check_place(&split, 1, 9, 70);
    check_place(&split, 2, 3, 40);
}

static void
test_shares_past_the_last_batch_or_of_an_empty_one_are_nobodys(void) {
    raster_split_t split = {.owner = {4, 7, 2}, .top_offset = {40, 70, 20}, .transform_offset = {-40, -70, -20}};
    raster_split_t before = split;
    raster_split_place(&split, &before, 0, RASTER_SPLIT_NOBODY);
    raster_split_place(&split, &before, 1, 6);
    raster_split_end(&split, 2);
    check_place(&split, 0, RASTER_SPLIT_NOBODY, 40);
    check_place(&split, 1, 6, 70);
    check_place(&split, 2, RASTER_SPLIT_NOBODY, 20);
    before = split;
    raster_split_place(&split, &before, 0, 1); /* not in the last draw: its old share is forgotten */
    check_place(&split, 0, 1, 40);
}

static void
test_two_new_batches_each_start_from_their_own_place(void) {
    raster_split_t split = {.owner = {11, 18, 25}, .top_offset = {40, 70, 20}, .transform_offset = {-40, -70, -20}};
    const raster_split_t before = split;
    raster_split_place(&split, &before, 0, 10);
    raster_split_place(&split, &before, 1, 18);
    raster_split_place(&split, &before, 2, 25);
    check_place(&split, 0, 10, 40);
    check_place(&split, 1, 18, 70);
    check_place(&split, 2, 25, 20);
}

static void
test_a_new_batch_in_a_full_list_costs_no_other_its_share(void) {
    raster_split_t split = {0};
    for (int i = 0; i < RASTER_SPLIT_INSTANCES; i++) {
        split.owner[i] = (uint16_t)(i + 1);
        split.top_offset[i] = (int16_t)i;
        split.transform_offset[i] = (int16_t)-i;
    }
    const raster_split_t before = split;
    raster_split_place(&split, &before, 0, RASTER_SPLIT_INSTANCES);
    for (int i = 1; i < RASTER_SPLIT_INSTANCES; i++) {
        raster_split_place(&split, &before, i, i);
    }
    check_place(&split, 0, RASTER_SPLIT_INSTANCES, 0);
    for (int i = 1; i < RASTER_SPLIT_INSTANCES; i++) {
        check_place(&split, i, i, i);
    }
}

#ifndef DEVICE_BUILD
enum { PAIRED = 4, PAIR_SPACING = 60, PAIR_HALF = 25, PAIR_DEPTH = 10, PAIR_AWAY = 2000 };

/* Four quads side by side in view, and a fifth, always off to the right, big
 * enough for two of them to share a batch. */
typedef struct {
    int16_t positions[PAIRED + 1][4][3];
    r3d_quad_t quad[PAIRED + 1];
    mat4f_t model[PAIRED + 1];
    r3d_instance_t instance[PAIRED + 1];
} pairs_t;

static void
test_a_batch_is_known_by_its_lowest_kept_instance(void) {
    pairs_t* p = calloc(1, sizeof *p);
    TEST_ASSERT_NOT_NULL(p);
    for (int k = 0; k <= PAIRED; k++) {
        const int centre = k < PAIRED ? (2 * k - (PAIRED - 1)) * PAIR_SPACING / 2 : PAIR_AWAY;
        for (int c = 0; c < 4; c++) {
            p->positions[k][c][0] = (int16_t)(centre + (c == 1 || c == 2 ? PAIR_HALF : -PAIR_HALF));
            p->positions[k][c][1] = (int16_t)(c >= 2 ? PAIR_HALF : -PAIR_HALF);
        }
        r3d_quad_init(&p->quad[k], p->positions[k]);
        p->model[k] = mat4f_identity();
        p->model[k].m[2][MAT3F_AXES] = (float)(k * PAIR_DEPTH);
        p->instance[k] = (r3d_instance_t){&p->quad[k].mesh, &p->model[k], NULL, NULL, false};
    }
    p->quad[PAIRED].mesh.vertex_count *= 2;
    p->quad[PAIRED].mesh.cluster_count *= 2;
    raster_rig_t* r = rig_open(NULL, 0);
    r->raster.instances = p->instance;
    r->raster.instance_count = PAIRED + 1;
    memory_free(r->raster.scratch);
    r->raster.scratch = memory_alloc(raster_scratch_bytes(&r->raster), MEMORY_APP);
    TEST_ASSERT_NOT_NULL(r->raster.scratch);
    raster_split_t split = {0};
    r->raster.split = &split;
    clock_fake_set(0); /* no time passes, so nothing is steered */

    draw_nearest_first(r); /* 0 1 | 2 3 */
    check_place(&split, 0, 0, 0);
    check_place(&split, 1, 2, 0);
    split.top_offset[0] = 40;
    split.transform_offset[0] = -40;
    split.top_offset[1] = 70;
    split.transform_offset[1] = -70;
    for (int k = 0; k < PAIRED; k++) {
        p->model[k].m[2][MAT3F_AXES] = (float)((PAIRED - k) * PAIR_DEPTH);
    }
    draw_nearest_first(r); /* 3 2 | 1 0 */
    check_place(&split, 0, 2, 70);
    check_place(&split, 1, 0, 40);

    p->model[0].m[0][MAT3F_AXES] = PAIR_AWAY;
    draw_nearest_first(r); /* 3 2 | 1, and 0 culled */
    check_place(&split, 0, 2, 70);
    check_place(&split, 1, 1, 40);
    clock_fake_reset();
    free(p);
}
#endif

static void
test_context_owns_and_forgets_split(void) {
    raster_rig_t* r = rig_open(NULL, 0);
    render_context_t* context = calloc(1, sizeof(*context)); /* too big for the device stack */
    TEST_ASSERT_NOT_NULL(context);
    context->scale_percent = 100;
    const render_view_t view = render_view_fixture(&raster_rig_camera, &r->raster, 0);
    TEST_ASSERT_TRUE(render_context_draw(context, r->instance, 2, &view, 0));
    TEST_ASSERT_EQUAL_PTR(&context->split, context->raster.split);
    context->split.top_offset[0] = JOB_SHARE_MIN - JOB_SHARE_EVEN;
    render_context_forget(context);
    TEST_ASSERT_EQUAL_INT(0, context->split.top_offset[0]);
    context->split.top_offset[RASTER_SPLIT_INSTANCES - 1] = JOB_SHARE_MAX - JOB_SHARE_EVEN;
    render_context_release(context);
    for (int i = 0; i < RASTER_SPLIT_INSTANCES; i++) {
        TEST_ASSERT_EQUAL_INT(0, context->split.top_offset[i]);
    }
    free(context);
}

void
run_raster_attachment_suite(void) {
    RUN_TEST(test_triangle_ids_are_contiguous_per_instance);
    RUN_TEST(test_triangle_attachment_stores_and_shows_ids_wider_than_uint16);
    RUN_TEST(test_context_owns_and_forgets_split);
    RUN_TEST(test_a_batchs_shares_move_with_it_and_a_new_one_starts_from_its_place);
    RUN_TEST(test_shares_past_the_last_batch_or_of_an_empty_one_are_nobodys);
    RUN_TEST(test_two_new_batches_each_start_from_their_own_place);
    RUN_TEST(test_a_new_batch_in_a_full_list_costs_no_other_its_share);
#ifndef DEVICE_BUILD
    RUN_TEST(test_a_batch_is_known_by_its_lowest_kept_instance);
#endif
#ifndef DEVICE_BUILD
    RUN_TEST(test_a_tiny_batch_keeps_its_transform_and_draw_offsets);
    RUN_TEST(test_draw_retains_only_the_drawn_instance_and_bounds_state);
    RUN_TEST(test_a_swapped_draw_order_keeps_each_instances_share);
#endif
    RUN_TEST(test_split_state_forgets_every_share);
    RUN_TEST(test_split_feedback_preserves_pixels_and_null_uses_even_rows);
    RUN_TEST(test_settings_small_fill_styles_and_frame_isolation);
    RUN_TEST(test_settings_small_fill_frame_transition_limits);
#ifndef DEVICE_BUILD
    RUN_TEST(test_printed_views_match_the_declared_names);
#endif
    RUN_TEST(test_meshlet_writer_accepts_the_last_uint16_id);
#ifdef HOST_HEAP_ARENA
    RUN_TEST(test_failed_view_allocation_leaves_shaded);
#endif
    RUN_TEST(test_cluster_values_and_constant_writers);
    RUN_TEST(test_a_culled_instance_in_the_middle_leaves_the_next_one_its_own_value);
    RUN_TEST(test_a_culled_first_or_last_instance_leaves_the_others_their_own_values);
    RUN_TEST(test_every_instance_culled_draws_and_tags_nothing_yet_is_still_asked);
    RUN_TEST(test_meshlet_ranges_restart_each_draw_and_show_empty_as_clear);
    RUN_TEST(test_copies_share_a_hue_and_a_shape_drawn_once_is_grey);
    RUN_TEST(test_copies_take_their_first_instance_and_each_shape_its_own_id);
    RUN_TEST(test_a_kept_copy_numbers_its_meshlets_by_its_own_clusters);
    RUN_TEST(test_depth_and_tiles_rows_use_no_scratch);
    RUN_TEST(test_writer_slot_is_zeroed_before_each_hook);
    RUN_TEST(test_same_view_survives_frames_and_contexts_own_their_states);
    RUN_TEST(test_zero_context_draws_shaded_and_meshlet_context_paints_colour);
    RUN_TEST(test_a_view_that_needs_curves_draws_them_when_picked);
    RUN_TEST(test_view_table_and_context_ownership);
    RUN_TEST(test_two_writing_attachments_each_record_the_instance_that_won);
    RUN_TEST(test_overdraw_counts_every_fill_and_each_win);
    RUN_TEST(test_attachments_leave_colour_and_depth_as_they_are);
    RUN_TEST(test_every_attachment_is_carved_at_the_drawn_size);
    RUN_TEST(test_begin_runs_once_per_draw);
}

SUITE_REGISTER(run_raster_attachment_suite);
