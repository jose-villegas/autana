/* curve_draw_bench: replay the raster at a held camera pose and count its curve work. */
#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "math/scalar/units.h"
#include "render/curve/r3d_curve.h"
#include "render/raster.h"
#include "render_host.h"

#ifdef R3D_CURVE_BENCH_COUNTS
#include "curve_draw_bench_counts.h"
curve_bench_counts_t* curve_bench_counts;
curve_bench_counts_t* curve_bench_scopes;

static void
report_counts(curve_bench_counts_t scopes[CURVE_BENCH_SCOPES]) {
    static const char* const label[] = {"top", "bottom", "frame"};
    for (int s = 0; s < CURVE_BENCH_SCOPES; s++) {
        const curve_bench_counts_t* c = &scopes[s];
        printf("counts/frame %s boxes=%" PRIu64 " setup=%" PRIu64 " clips=%" PRIu64 " ribbons=%" PRIu64 " rows=%" PRIu64
               " columns=%" PRIu64 " projection_divisions=%" PRIu64 " filled=%" PRIu64 " mixed=%" PRIu64
               " dropped=%" PRIu64 "\n",
               label[s], c->boxes, c->segments_setup, c->screen_clips, c->ribbons, c->rows, c->columns,
               c->projection_divisions, c->pixels_filled, c->pixels_mixed, c->segments_dropped);
    }
}
#endif

#define BENCH_FRAMES_VAR  "AUTANA_CURVE_FRAMES"
#define BENCH_CAPTURE_VAR "AUTANA_CURVE_CAPTURE"

static int frames;
static bool captured;
static bool capture_ok = true;

extern const frame_provider_t render_lab_provider;
raster_stats_t __real_raster_draw(const raster_t* raster, const render_view_t* view);

#if defined(__x86_64__)
#include <x86intrin.h>

static uint64_t setup_ticks;
static unsigned setup_calls;
#endif

int __real_r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_lens_t* lens, float radius_scale,
                             r3d_curve_segment_t* out, int capacity, const uint32_t* state, bool tint);

#if defined(__x86_64__)
static inline uint64_t
setup_clock(void) {
    _mm_lfence();
    const uint64_t ticks = __rdtsc();
    _mm_lfence();
    return ticks;
}
#endif

int
__wrap_r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_lens_t* lens, float radius_scale,
                         r3d_curve_segment_t* out, int capacity, const uint32_t* state, bool tint) {
#if defined(__x86_64__)
    const uint64_t start = setup_clock();
#endif
    const int count = __real_r3d_curve_prepare(set, index, lens, radius_scale, out, capacity, state, tint);
#if defined(__x86_64__)
    setup_ticks += setup_clock() - start;
    setup_calls++;
#endif
    return count;
}

static bool
capture_pixels(FILE* output, const raster_t* raster) {
    const size_t count = (size_t)raster->width * (size_t)raster->height;
    return fwrite(raster_color(raster), sizeof(uint16_t), count, output) == count
           && fwrite(raster_depth(raster), sizeof(uint16_t), count, output) == count;
}

raster_stats_t
__wrap_raster_draw(const raster_t* raster, const render_view_t* view) {
    if (!view->curves || captured) {
        return __real_raster_draw(raster, view);
    }
    captured = true;
#ifdef R3D_CURVE_BENCH_COUNTS
    curve_bench_counts_t scopes[CURVE_BENCH_SCOPES] = {0};
    curve_bench_scopes = scopes;
    (void)__real_raster_draw(raster, view);
    curve_bench_scopes = NULL;
    report_counts(scopes);
#endif
#if defined(__x86_64__)
    setup_ticks = 0;
    setup_calls = 0;
#endif
    const clock_t start = clock();
    raster_stats_t stats;
    for (int i = 0; i < frames; i++) {
        stats = __real_raster_draw(raster, view);
    }
    printf("draw %dx%d frames=%d cpu_us/frame=%.3f\n", raster->width, raster->height, frames,
           (double)(clock() - start) * MATH_US_PER_S / CLOCKS_PER_SEC / frames);

#if defined(__x86_64__)
    printf("prepare tsc_ticks/frame=%.3f calls/frame=%.3f\n", (double)setup_ticks / frames,
           (double)setup_calls / frames);
#endif

    const char* path = getenv(BENCH_CAPTURE_VAR);
    if (path != NULL) {
        FILE* output = fopen(path, "wb");
        if (output == NULL) {
            capture_ok = false;
        } else {
            capture_ok =
                fprintf(output, "%d %d\n", raster->width, raster->height) > 0 && capture_pixels(output, raster);
            render_view_t background = *view;
            background.curves = false;
            (void)__real_raster_draw(raster, &background);
            capture_ok = capture_pixels(output, raster) && capture_ok;
            capture_ok = fclose(output) == 0 && capture_ok;
            stats = __real_raster_draw(raster, view);
        }
    }
    return stats;
}

int
main(int argc, char** argv) {
    const char* text = getenv(BENCH_FRAMES_VAR);
    char* end = NULL;
    const long requested = text == NULL ? 0 : strtol(text, &end, 10);
    if (requested < 1 || requested > INT_MAX || *end != '\0') {
        (void)fprintf(stderr, "Set " BENCH_FRAMES_VAR " to a positive frame count.\n");
        return 2;
    }
    frames = (int)requested;
    int exit_code;
    if (!render_host_open(&render_lab_provider, argc, argv, &exit_code)) {
        return exit_code;
    }
    const input_t input = {0};
    render_host_step(render_host_frame()->dt_ms, &input);
    if (!captured || !capture_ok) {
        (void)fprintf(stderr, "Expected a raster draw with curves and a writable capture path if supplied.\n");
    }
    return render_host_close() && captured && capture_ok ? 0 : 1;
}
