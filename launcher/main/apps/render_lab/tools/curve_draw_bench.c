/* curve_draw_bench: replay a held pose's native curve calls and the mesh depth beneath them. */
#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "math/scalar/units.h"
#include "render/curve/r3d_curve.h"
#include "render/r3d_pipeline.h"
#include "render/r3d_span.h"
#include "render_host.h"

#ifdef R3D_CURVE_BENCH_COUNTS
#include "curve_draw_bench_counts.h"
curve_bench_counts_t* curve_bench_counts;
#endif

enum { BENCH_SLICES = 2 };

#define BENCH_FRAMES_VAR "AUTANA_CURVE_FRAMES"

typedef struct {
    r3d_lens_t lens;
    r3d_span_target_t target;
    void* seed[GFX_ATTACHMENT_FURTHER];
    void* pixels[GFX_ATTACHMENT_FURTHER];
    size_t bytes[GFX_ATTACHMENT_FURTHER];
    bool covered_seen;
} bench_slice_t;

static bench_slice_t slices[BENCH_SLICES];
static r3d_curve_set_t curves;
static int slice_count;
static bool invalid;

extern const frame_provider_t render_lab_provider;
void* __real_malloc(size_t bytes);
void __real_r3d_curve_draw(r3d_curve_set_t set, const r3d_lens_t* lens, const r3d_span_target_t* target, bool covered);

static void
capture_slice(bench_slice_t* slice, const r3d_lens_t* lens, const r3d_span_target_t* target) {
    slice->lens = *lens;
    slice->target = *target;
    for (int i = 0; i < GFX_ATTACHMENT_FURTHER; i++) {
        const image_t source = target->rows.attachment[i];
        const size_t bytes = (size_t)source.height * source.pitch;
        slice->bytes[i] = bytes;
        slice->seed[i] = __real_malloc(bytes);
        slice->pixels[i] = __real_malloc(bytes);
        if (slice->seed[i] == NULL || slice->pixels[i] == NULL) {
            invalid = true;
            return;
        }
        slice->target.rows.attachment[i].pixels = slice->pixels[i];
        memcpy(slice->seed[i], source.pixels, bytes);
    }
}

void
__wrap_r3d_curve_draw(r3d_curve_set_t set, const r3d_lens_t* lens, const r3d_span_target_t* target, bool covered) {
    bench_slice_t* slice = &slices[target->rows.first_row != 0];
    if (!invalid && !covered && slice->seed[GFX_ATTACHMENT_COLOR] == NULL) {
        if (curves.curves == NULL) {
            curves = set;
        }
        invalid = set.curves != curves.curves;
        capture_slice(slice, lens, target);
        slice_count++;
    } else if (!invalid && covered && slice->target.rows.first_row == target->rows.first_row
               && set.curves == curves.curves) {
        slice->covered_seen = true;
    }
    __real_r3d_curve_draw(set, lens, target, covered);
}

static void
replay_slice(bench_slice_t* slice) {
    for (int i = 0; i < GFX_ATTACHMENT_FURTHER; i++) {
        memcpy(slice->pixels[i], slice->seed[i], slice->bytes[i]);
    }
    __real_r3d_curve_draw(curves, &slice->lens, &slice->target, false);
    __real_r3d_curve_draw(curves, &slice->lens, &slice->target, true);
}

static void
release_slices(void) {
    for (int s = 0; s < BENCH_SLICES; s++) {
        for (int i = 0; i < GFX_ATTACHMENT_FURTHER; i++) {
            free(slices[s].seed[i]);
            free(slices[s].pixels[i]);
        }
    }
}

#ifdef R3D_CURVE_BENCH_COUNTS
static void
report_counts(bench_slice_t* slice) {
    curve_bench_counts_t counts = {0};
    curve_bench_counts = &counts;
    replay_slice(slice);
    curve_bench_counts = NULL;
    printf("counts/frame first_row=%d boxes=%" PRIu64 " setup=%" PRIu64 " coalesced=%" PRIu64 " rejected=%" PRIu64
           " triangles=%" PRIu64 " rows=%" PRIu64 " filled=%" PRIu64 " mixed=%" PRIu64 "\n",
           slice->target.rows.first_row, counts.boxes, counts.segments_setup, counts.segments_coalesced,
           counts.segments_rejected, counts.triangles, counts.rows, counts.pixels_filled, counts.pixels_mixed);
}
#endif

int
main(int argc, char** argv) {
    const char* text = getenv(BENCH_FRAMES_VAR);
    char* end = NULL;
    const long frames = text == NULL ? 0 : strtol(text, &end, 10);
    if (frames < 1 || frames > INT_MAX || *end != '\0') {
        fprintf(stderr, "Set " BENCH_FRAMES_VAR " to a positive frame count.\n");
        return 2;
    }

    int exit_code;
    if (!render_host_open(&render_lab_provider, argc, argv, &exit_code)) {
        return exit_code;
    }
    const input_t input = {0};
    render_host_step(render_host_frame()->dt_ms, &input);
    const int split = gfx_target_end_row(&slices[0].target.rows);
    if (invalid || slice_count != BENCH_SLICES || !slices[0].covered_seen || !slices[1].covered_seen
        || slices[0].target.rows.first_row != 0 || slices[1].target.rows.first_row != split
        || gfx_target_end_row(&slices[1].target.rows) != slices[0].lens.height) {
        fprintf(stderr, "Expected one curve set drawn over two complete slices in both passes.\n");
        release_slices();
        (void)render_host_close();
        return 1;
    }

#ifdef R3D_CURVE_BENCH_COUNTS
    for (int s = 0; s < BENCH_SLICES; s++) {
        report_counts(&slices[s]);
    }
#endif
    const clock_t start = clock();
    for (int i = 0; i < frames; i++) {
        for (int s = 0; s < BENCH_SLICES; s++) {
            replay_slice(&slices[s]);
        }
    }
    printf("draw %dx%d split=%d curves=%d frames=%ld cpu_us/frame=%.3f\n", slices[0].lens.width, slices[0].lens.height,
           split, curves.curve_count, frames, (double)(clock() - start) * MATH_US_PER_S / CLOCKS_PER_SEC / frames);
    release_slices();
    return render_host_close() ? 0 : 1;
}
