/* Host suite: the launcher ridge's incremental repaint, audited every frame. */
#include "asset/asset_store.h"
#include "suites.h"

#ifndef DEVICE_BUILD

#include <stdio.h>
#include <string.h>

#include "testkit/cleanup.h"
#include "unity.h"

#include "core/memory.h"
#include "core/tune.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "gfx/present/gfx_test.h"
#include "gfx/present/send/gfx_dirty.h"
#include "ridge_arms.h"
#include "shell/ui/ui_ridge.h"

#define FB_PIXELS    ((size_t)GFX_WIDTH * GFX_HEIGHT)
#define FB_BYTES     (FB_PIXELS * sizeof(gfx_color_t))
/* The tilt sweep crosses the diagonal within these. */
#define SWEEP_FRAMES 150

typedef struct {
    int frames, dissolved;
    int unsent_px, first_unsent_frame;
    int unlike_px, first_unlike_frame;
    int unfresh_px, first_unfresh_frame, fresh_frames, overflowed;
    int moved_px, kept_px, painted_px, kept_boxes; /* over the fresh frames */
} audit_t;

/* What a frame is compared with: the frame before it, and a full paint that
 * never touches the ridge's or gfx's state. */
typedef struct {
    gfx_color_t* before;
    gfx_color_t* reference;
    audit_t audit;
} rig_t;

static void
release(void) {
    (void)tune_reset(tune_shared(), TUNE_NAME(ridge, axis_dissolve_ms));
    (void)tune_reset(tune_shared(), TUNE_NAME(ridge, level_tau_ms));
    gfx_reset_for_test();
}

static void
fixture(void) {
    if (gfx_mode_current()->width == 0) {
        TEST_ASSERT_TRUE(gfx_init());
    }
    suite_set_test_cleanup(release);
    ui_ridge_reset_for_test();
}

static void
prime(void) {
    ui_ridge_step(&ridge_arm_idle_input, RIDGE_ARM_FRAME_DT_MS);
    gfx_present();
}

static void
rig_open(rig_t* rig) {
    *rig = (rig_t){.audit = {.first_unsent_frame = -1, .first_unlike_frame = -1, .first_unfresh_frame = -1}};
    rig->before = memory_alloc(FB_BYTES, MEMORY_APP);
    rig->reference = memory_alloc(FB_BYTES, MEMORY_APP);
    if (rig->before == NULL || rig->reference == NULL) {
        memory_free(rig->before);
        memory_free(rig->reference);
        TEST_FAIL_MESSAGE("no room for the frame copies");
    }
    memcpy(rig->before, gfx_framebuffer(), FB_BYTES);
}

static audit_t
rig_close(rig_t* rig) {
    memory_free(rig->before);
    memory_free(rig->reference);
    return rig->audit;
}

/* Every pixel the step changed must lie in a region the next present sends. */
static int
unsent_changes(const gfx_color_t* before) {
    const gfx_color_t* const now = gfx_framebuffer();
    int unsent = 0;
    for (size_t i = 0; i < FB_PIXELS; i++) {
        if (now[i] != before[i] && !gfx_region_dirty((int)(i % GFX_WIDTH), (int)(i / GFX_WIDTH), 1, 1)) {
            unsent++;
        }
    }
    return unsent;
}

static int
unlike_a_full_paint(gfx_color_t* reference) {
    const gfx_color_t* const now = gfx_framebuffer();
    ui_ridge_paint_reference_for_test(reference);
    int unlike = 0;
    for (size_t i = 0; i < FB_PIXELS; i++) {
        unlike += now[i] != reference[i];
    }
    return unlike;
}

static bool
in_fresh(const ui_fresh_t* fresh, int x, int y) {
    for (int i = 0; i < fresh->count; i++) {
        if (recti_contains(fresh->rects[i], x, y)) {
            return true;
        }
    }
    return false;
}

/* Where the step says it painted fresh, each pixel is a full paint's, and
 * it changed nothing outside: what ui_end_over() replays the UI over alone.
 * `reference` holds the full paint. */
static int
unfresh(const gfx_color_t* before, const gfx_color_t* reference) {
    const ui_fresh_t* const fresh = ui_ridge_fresh();
    const gfx_color_t* const now = gfx_framebuffer();
    int wrong = 0;
    for (size_t i = 0; i < FB_PIXELS; i++) {
        const bool inside = in_fresh(fresh, (int)(i % GFX_WIDTH), (int)(i / GFX_WIDTH));
        wrong += inside ? now[i] != reference[i] : now[i] != before[i];
    }
    return wrong;
}

/* A strip switch still dissolving in is by design unlike a full paint, but
 * what it changed must still be sent. */
static void
rig_frame(rig_t* rig, const input_t* input) {
    audit_t* const audit = &rig->audit;
    const int turns_before = ui_ridge_gradient_turns_for_test();
    ui_ridge_step(input, RIDGE_ARM_FRAME_DT_MS);
    const bool turned = ui_ridge_gradient_turns_for_test() != turns_before;
    const int unsent = unsent_changes(rig->before);
    const bool dissolving = ui_ridge_dissolving_for_test();
    const int unlike = dissolving ? 0 : unlike_a_full_paint(rig->reference);
    const bool fresh = !dissolving && !ui_ridge_fresh()->overflow;
    const int wrong = fresh ? unfresh(rig->before, rig->reference) : 0;
    gfx_present();
    if (wrong > 0 && audit->first_unfresh_frame < 0) {
        audit->first_unfresh_frame = audit->frames;
    }
    audit->unfresh_px += wrong;
    int moved = 0;
    int kept_px = 0;
    int kept = 0;
    if (fresh && ui_ridge_boxes_for_test(&moved, &kept_px, &kept)) {
        audit->moved_px += moved;
        audit->kept_px += kept_px;
        audit->kept_boxes += kept;
        for (int i = 0; i < ui_ridge_fresh()->count; i++) {
            audit->painted_px += recti_area(ui_ridge_fresh()->rects[i]);
        }
    }
    audit->fresh_frames += fresh;
    audit->overflowed += !dissolving && !turned && ui_ridge_fresh()->overflow;
    if (unsent > 0 && audit->first_unsent_frame < 0) {
        audit->first_unsent_frame = audit->frames;
    }
    if (unlike > 0 && audit->first_unlike_frame < 0) {
        audit->first_unlike_frame = audit->frames;
    }
    audit->unsent_px += unsent;
    audit->unlike_px += unlike;
    audit->dissolved += dissolving;
    audit->frames++;
    memcpy(rig->before, gfx_framebuffer(), FB_BYTES);
}

static void
assert_audit(const char* name, const audit_t* audit) {
    if (audit->unsent_px > 0) {
        printf("ridge repaint %s: %d changed px not dirty, first at frame %d\n", name, audit->unsent_px,
               audit->first_unsent_frame);
    }
    if (audit->unlike_px > 0) {
        printf("ridge repaint %s: %d px unlike a full paint, first at frame %d\n", name, audit->unlike_px,
               audit->first_unlike_frame);
    }
    if (audit->unfresh_px > 0) {
        printf("ridge repaint %s: %d px wrong for the fresh places, first at frame %d\n", name, audit->unfresh_px,
               audit->first_unfresh_frame);
    }
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, audit->unsent_px, name);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, audit->unlike_px, name);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, audit->unfresh_px, name);
}

/* assert_audit, and the step said where it painted, overflowing its places
 * on no frame but a turn's or a dissolve's; its boxes held at most each
 * one's slack past the moves, and the merge painted no pixel past them. */
static void
assert_fresh_audit(const char* name, const audit_t* audit) {
    assert_audit(name, audit);
    const int most =
        audit->moved_px + (audit->moved_px >> RIDGE_BOX_SLACK_SHIFT) + (RIDGE_BOX_SLACK_PX * audit->kept_boxes);
    printf("ridge repaint %s: %d moved px, %d boxed (at most %d) in %d boxes, %d painted\n", name, audit->moved_px,
           audit->kept_px, most, audit->kept_boxes, audit->painted_px);
    TEST_ASSERT_LESS_OR_EQUAL_INT_MESSAGE(most, audit->kept_px, "the boxes grew past their slack");
    TEST_ASSERT_LESS_OR_EQUAL_INT_MESSAGE(audit->kept_px, audit->painted_px, "the merge painted past the boxes");
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, audit->fresh_frames, "the step said where it painted");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, audit->overflowed, "a step with no turn or dissolve overflowed its places");
}

static void
start_arm(arm_t arm) {
    ui_ridge_set_ambient(arm >= ARM_AMBIENT);
    if (arm == ARM_AMBIENT_PORTRAIT) {
        ui_ridge_set_gravity(vec3f_unit_y(), 0);
    }
    if (arm == ARM_AMBIENT_BOOT) {
        ui_ridge_restart_boot_for_test();
    }
    prime();
}

static audit_t
audit_arm(arm_t arm, int frames) {
    start_arm(arm);
    rig_t rig;
    rig_open(&rig);
    for (int frame = 0; frame < frames; frame++) {
        input_t input;
        ridge_arm_drive(arm, frame, &input);
        rig_frame(&rig, &input);
    }
    return rig_close(&rig);
}

static void
test_a_pluck_and_strum_repaint_as_a_full_paint_and_are_sent(void) {
    fixture();
    const audit_t audit = audit_arm(ARM_PLUCK_STRUM, 90);
    assert_fresh_audit("pluck and strum", &audit);
}

static void
test_a_tilt_sweep_repaints_as_a_full_paint_and_is_sent(void) {
    fixture();
    const audit_t audit = audit_arm(ARM_TILT_SWEEP, SWEEP_FRAMES);
    assert_audit("tilt sweep", &audit);
}

static void
test_a_wobble_repaints_as_a_full_paint_and_is_sent(void) {
    fixture();
    const audit_t audit = audit_arm(ARM_TILT_WOBBLE, 150);
    assert_audit("tilt wobble", &audit);
}

static void
test_the_ambient_ridge_repaints_as_a_full_paint_and_is_sent(void) {
    fixture();
    const audit_t audit = audit_arm(ARM_AMBIENT, 200);
    assert_fresh_audit("ambient landscape", &audit);
}

static void
test_the_ambient_ridge_held_upright_repaints_as_a_full_paint_and_is_sent(void) {
    fixture();
    const audit_t audit = audit_arm(ARM_AMBIENT_PORTRAIT, 300);
    /* The level fallback can exhaust the box list. Its overflow repaint must still match and be sent. */
    if (ui_ridge_curve() == NULL) {
        assert_audit("level ambient portrait", &audit);
    } else {
        assert_fresh_audit("ambient portrait", &audit);
    }
}

/* Past the boxes a step may list, each box is still repainted whole and the
 * step says its list overflowed, so the UI puts the backdrop back. */
static void
test_boxes_past_a_full_list_are_repainted_and_overflow_it(void) {
    enum { ONE_BOX = 1 };

    fixture();
    ui_ridge_cap_boxes_for_test(ONE_BOX);
    const audit_t audit = audit_arm(ARM_AMBIENT, 200);
    assert_audit("boxes past a full list", &audit);
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, audit.overflowed, "a step past its cap said its list overflowed");
}

/* A merge whose split leaves more boxes than the cap repaints the rest at
 * once and says the list overflowed; the screen is still a full paint's,
 * and all it changed is sent. */
static void
test_a_split_past_the_cap_is_repainted_and_overflows_the_list(void) {
    enum { TWO_BOXES = 2 };

    fixture();
    start_arm(ARM_AMBIENT);
    rig_t rig;
    rig_open(&rig);
    TEST_ASSERT_FALSE_MESSAGE(ui_ridge_fresh()->overflow, "the primed step's list held");
    ui_ridge_cap_boxes_for_test(TWO_BOXES);
    /* Their bounding box adds pixels, so the second splits in two around
     * the first: three boxes for a cap of two. */
    recti_t boxes[TWO_BOXES] = {{0, 0, 10, 10}, {4, 4, 10, 10}};
    const int left = ui_ridge_merge_boxes_for_test(boxes, TWO_BOXES);
    TEST_ASSERT_EQUAL_INT(TWO_BOXES, left);
    TEST_ASSERT_TRUE_MESSAGE(ui_ridge_fresh()->overflow, "a split past the cap said its list overflowed");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, unlike_a_full_paint(rig.reference), "the repainted piece is a full paint's");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, unsent_changes(rig.before), "the repainted piece is sent");
    rig_close(&rig);
}

static void
test_shaking_plucks_repaint_as_a_full_paint_and_are_sent(void) {
    fixture();
    const audit_t audit = audit_arm(ARM_AMBIENT_SHAKE, 150);
    assert_audit("ambient shaking", &audit);
}

/* From the boot hold through the whole ease-in of the ambient motion. */
static void
test_the_boot_hold_and_ease_in_repaint_as_a_full_paint_and_are_sent(void) {
    fixture();
    const audit_t audit = audit_arm(ARM_AMBIENT_BOOT, 320);
    assert_audit("boot and ease-in", &audit);
}

/* The dissolve a development build can turn on for the strip switch: every
 * pixel it changes is sent, and it ends on a full paint's frame. */
static void
test_a_dissolved_strip_switch_is_sent_and_ends_on_a_full_paint(void) {
    fixture();
    (void)tune_set(tune_shared(), TUNE_NAME(ridge, axis_dissolve_ms), 400);
    const audit_t audit = audit_arm(ARM_TILT_SWEEP, SWEEP_FRAMES);
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, audit.dissolved, "the sweep never dissolved a strip switch");
    TEST_ASSERT_FALSE_MESSAGE(ui_ridge_dissolving_for_test(), "the strip switch never finished dissolving in");
    assert_audit("dissolved switch", &audit);
}

/* A part of the backdrop asked for mid-dissolve (ui_end_over() putting it
 * back under the UI) cannot be painted as the screen mixes it, so the
 * dissolve ends: the whole screen a full paint. */
static void
test_a_part_painted_mid_dissolve_ends_the_dissolve(void) {
    fixture();
    (void)tune_set(tune_shared(), TUNE_NAME(ridge, axis_dissolve_ms), 400);
    start_arm(ARM_TILT_SWEEP);
    int frame = 0;
    while (!ui_ridge_dissolving_for_test() && frame < SWEEP_FRAMES) {
        input_t input;
        ridge_arm_drive(ARM_TILT_SWEEP, frame++, &input);
        ui_ridge_step(&input, RIDGE_ARM_FRAME_DT_MS);
        gfx_present();
    }
    TEST_ASSERT_TRUE_MESSAGE(ui_ridge_dissolving_for_test(), "the sweep never started a dissolve");
    ui_ridge_paint((recti_t){0, 0, GFX_WIDTH / 2, GFX_HEIGHT / 2});
    TEST_ASSERT_FALSE(ui_ridge_dissolving_for_test());
    gfx_color_t* reference = memory_alloc(FB_BYTES, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(reference);
    const int unlike = unlike_a_full_paint(reference);
    memory_free(reference);
    TEST_ASSERT_EQUAL_INT(0, unlike);
}

/* Crossing the diagonal again before the first dissolve is over restarts
 * it: the levels already painted must not be left showing the old picture. */
static void
test_a_strip_switch_inside_a_running_dissolve_is_sent_and_ends_on_a_full_paint(void) {
    fixture();
    (void)tune_set(tune_shared(), TUNE_NAME(ridge, axis_dissolve_ms), 400);
    (void)tune_set(tune_shared(), TUNE_NAME(ridge, level_tau_ms), 60);
    start_arm(ARM_TILT_SWEEP);
    rig_t rig;
    rig_open(&rig);
    for (int frame = 0; frame < 144; frame++) {
        const bool upright = frame / 12 % 2 == 0;
        ui_ridge_set_gravity((vec3f_t){upright ? -0.33984375F : -0.94140625F, upright ? 0.94140625F : 0.33984375F, 0},
                             0);
        rig_frame(&rig, &ridge_arm_idle_input);
    }
    for (int frame = 0; frame < 60; frame++) {
        rig_frame(&rig, &ridge_arm_idle_input);
    }
    const int restarts = ui_ridge_dissolve_restarts_for_test();
    const bool dissolving = ui_ridge_dissolving_for_test();
    const audit_t audit = rig_close(&rig);
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, restarts, "no switch began inside a running dissolve");
    TEST_ASSERT_FALSE_MESSAGE(dissolving, "the restarted dissolve never finished");
    assert_audit("restarted dissolve", &audit);
}

/* Once the tilting stops, the gradient catches up with the ridge (even a
 * turn of about a degree, less than it follows in one step) and every
 * frame on the way is a full paint's. */
static void
test_the_gradient_catches_up_once_the_tilt_stops(void) {
    fixture();
    start_arm(ARM_TILT_WOBBLE);
    rig_t rig;
    rig_open(&rig);
    input_t input;
    for (int frame = 0; frame < 160; frame++) {
        ridge_arm_drive(ARM_TILT_WOBBLE, frame, &input);
        rig_frame(&rig, &input);
    }
    ui_ridge_set_gravity((vec3f_t){-0.9375F, 0.34375F, 0}, 0);
    for (int frame = 0; frame < 150; frame++) {
        rig_frame(&rig, &ridge_arm_idle_input);
    }
    ui_ridge_set_gravity((vec3f_t){-0.94140625F, 0.328125F, 0}, 0);
    for (int frame = 0; frame < 150; frame++) {
        rig_frame(&rig, &ridge_arm_idle_input);
    }
    const int lag = ui_ridge_gradient_lag_for_test();
    const audit_t audit = rig_close(&rig);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, lag, "the gradient never caught up with the ridge");
    assert_audit("settling", &audit);
}

/* The tracker only narrows a cell's box back after a send, so each frame
 * starts from an empty tracker: its boxes then hold this step's marks alone. */
static void
clear_dirty_boxes(void) {
    for (int row = 0; row < STRIP_COUNT; row++) {
        dirty_row_sent(row);
    }
    dirty_frame_sent();
}

/* The bounding box of the pixels changed within `area`. */
static recti_t
changed_box(const gfx_color_t* before, recti_t area) {
    const gfx_color_t* const now = gfx_framebuffer();
    recti_t box = recti_empty();
    for (int y = area.y; y < recti_bottom(area); y++) {
        for (int x = area.x; x < recti_right(area); x++) {
            if (now[(y * GFX_WIDTH) + x] != before[(y * GFX_WIDTH) + x]) {
                box = recti_union(box, (recti_t){x, y, 1, 1});
            }
        }
    }
    return box;
}

static recti_t
cell_rect(int row, int col) {
    return (recti_t){col * COL_WIDTH, row * STRIP_HEIGHT, COL_WIDTH, STRIP_HEIGHT};
}

/* The most a cell's box may hold: each column group's changed box, as far
 * as it reaches into the cell, and each row's span from its first changed
 * pixel to its last (the gradient's marks, which cross unchanged groups). */
static recti_t
marks_bounds_in_cell(const gfx_color_t* before, int row, int col) {
    recti_t bounds = recti_empty();
    for (int y = row * STRIP_HEIGHT; y < (row + 1) * STRIP_HEIGHT; y++) {
        const recti_t span = changed_box(before, (recti_t){0, y, GFX_WIDTH, 1});
        bounds = recti_union(bounds, recti_intersect(span, cell_rect(row, col)));
    }
    for (int x0 = 0; x0 < GFX_WIDTH; x0 += RIDGE_COLUMN_GROUP) {
        const recti_t group =
            changed_box(before, (recti_t){x0, 0, mathi_min(RIDGE_COLUMN_GROUP, GFX_WIDTH - x0), GFX_HEIGHT});
        bounds = recti_union(bounds, recti_intersect(group, cell_rect(row, col)));
    }
    return bounds;
}

static bool
holds(recti_t outer, recti_t inner) {
    return recti_is_empty(inner)
           || recti_intersect(outer, inner).w * recti_intersect(outer, inner).h == inner.w * inner.h;
}

enum { MERGE_FIELD = 24, MERGE_BOXES_MAX = 16, MERGE_ANY_COUNT = -1 };

/* How many of `boxes` hold the pixel. */
static int
boxes_holding(const recti_t* boxes, int count, int x, int y) {
    int n = 0;
    for (int i = 0; i < count; i++) {
        n += recti_contains(boxes[i], x, y);
    }
    return n;
}

/* The layers' boxes merged until none overlap: every pixel a box held is
 * held by exactly one box left, and none other is, so a merge paints no
 * pixel no box held. Boxes whose bounding box adds none merge into one. */
static void
assert_boxes_merge(const recti_t* in, int count, int want_count) {
    recti_t boxes[MERGE_BOXES_MAX];
    memcpy(boxes, in, (size_t)count * sizeof *boxes);
    const int left = ui_ridge_merge_boxes_for_test(boxes, count);
    if (want_count != MERGE_ANY_COUNT) {
        TEST_ASSERT_EQUAL_INT(want_count, left);
    }
    for (int y = 0; y < MERGE_FIELD; y++) {
        for (int x = 0; x < MERGE_FIELD; x++) {
            const int held = boxes_holding(in, count, x, y) > 0;
            TEST_ASSERT_EQUAL_INT_MESSAGE(held, boxes_holding(boxes, left, x, y),
                                          "a pixel held once, iff a box held it");
        }
    }
}

static void
test_layer_boxes_merge_until_none_overlap(void) {
    fixture();
    /* Bounding boxes adding no pixel merge, in a chain. */
    assert_boxes_merge((const recti_t[]){{0, 0, 10, 10}, {0, 8, 10, 6}, {0, 12, 10, 8}}, 3, 1);
    /* Bounding boxes that would add pixels split instead, in either order. */
    assert_boxes_merge((const recti_t[]){{0, 0, 10, 10}, {8, 8, 10, 10}, {0, 16, 10, 4}}, 3, MERGE_ANY_COUNT);
    assert_boxes_merge((const recti_t[]){{0, 0, 10, 10}, {0, 16, 10, 4}, {8, 8, 10, 10}}, 3, MERGE_ANY_COUNT);
    /* One inside another is taken whole. */
    assert_boxes_merge((const recti_t[]){{0, 0, 10, 10}, {2, 2, 4, 4}}, 2, 1);
    /* Touching boxes share no pixel and stay apart. */
    assert_boxes_merge((const recti_t[]){{0, 0, 10, 10}, {10, 0, 10, 10}, {0, 10, 10, 10}}, 3, 3);
}

/* A column group's mark must reach every changed pixel and stop at their
 * bounding box: the audit above passes a box that is too big. Each cell's
 * box is held between the box of its changed pixels and the most the marks
 * may reach (marks_bounds_in_cell). Blind to: a box too big but inside that. */
static void
test_a_column_groups_dirty_box_covers_what_changed_and_no_more(void) {
    fixture();
    start_arm(ARM_AMBIENT_PORTRAIT);
    rig_t rig;
    rig_open(&rig);
    int checked = 0;
    int loose = 0;
    int short_of = 0;
    for (int frame = 0; frame < 300; frame++) {
        input_t input;
        ridge_arm_drive(ARM_AMBIENT_PORTRAIT, frame, &input);
        clear_dirty_boxes();
        ui_ridge_step(&input, RIDGE_ARM_FRAME_DT_MS);
        for (int row = 0; row < STRIP_COUNT && !all_dirty; row++) {
            for (int col = 0; col < GRID_COLS; col++) {
                const int idx = (row * GRID_COLS) + col;
                const recti_t cell = cell_rect(row, col);
                const recti_t marked = (cell_dirty & (1u << idx)) != 0
                                           ? recti_from_edges(cell_x0[idx], cell_y0[idx], cell_x1[idx], cell_y1[idx])
                                           : recti_empty();
                const recti_t changed = changed_box(rig.before, cell);
                const recti_t most = marks_bounds_in_cell(rig.before, row, col);
                checked += !recti_is_empty(marked);
                short_of += !holds(marked, changed);
                loose += !holds(most, marked);
            }
        }
        gfx_present();
        memcpy(rig.before, gfx_framebuffer(), FB_BYTES);
    }
    rig_close(&rig);
    TEST_ASSERT_GREATER_THAN_INT_MESSAGE(0, checked, "no cell was marked");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, short_of, "cells whose box misses a changed pixel");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, loose, "cells whose box reaches past their groups' changed pixels");
}

void
suite_ridge_repaint(void) {
    /* The ridge allocates its state once and keeps it: do that here, so no
     * single test is charged for it. */
    ui_ridge_reset_for_test();
    RUN_TEST(test_a_pluck_and_strum_repaint_as_a_full_paint_and_are_sent);
    RUN_TEST(test_a_tilt_sweep_repaints_as_a_full_paint_and_is_sent);
    RUN_TEST(test_a_wobble_repaints_as_a_full_paint_and_is_sent);
    RUN_TEST(test_the_ambient_ridge_repaints_as_a_full_paint_and_is_sent);
    RUN_TEST(test_the_ambient_ridge_held_upright_repaints_as_a_full_paint_and_is_sent);
    RUN_TEST(test_boxes_past_a_full_list_are_repainted_and_overflow_it);
    RUN_TEST(test_a_split_past_the_cap_is_repainted_and_overflows_the_list);
    RUN_TEST(test_shaking_plucks_repaint_as_a_full_paint_and_are_sent);
    RUN_TEST(test_the_boot_hold_and_ease_in_repaint_as_a_full_paint_and_are_sent);
    RUN_TEST(test_a_dissolved_strip_switch_is_sent_and_ends_on_a_full_paint);
    RUN_TEST(test_a_part_painted_mid_dissolve_ends_the_dissolve);
    RUN_TEST(test_a_strip_switch_inside_a_running_dissolve_is_sent_and_ends_on_a_full_paint);
    RUN_TEST(test_the_gradient_catches_up_once_the_tilt_stops);
    RUN_TEST(test_a_column_groups_dirty_box_covers_what_changed_and_no_more);
    RUN_TEST(test_layer_boxes_merge_until_none_overlap);
}

#endif

SUITE_HOST_ONLY(suite_ridge_repaint, "compares pixels using the host presentation harness");
SUITE_READS(suite_ridge_repaint, ASSET_ENGINE_PACK);
