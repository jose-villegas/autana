/* curve_draw_bench: replay the raster at a held camera pose and count its curve work. */
#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "math/scalar/units.h"
#include "render/curve/r3d_curve_draw.h"
#include "render/path/r3d_path.h"
#include "render/raster.h"
#include "render_host.h"

#if R3D_PATHS
static void
report_counts(void) {
    for (const r3d_path_t* path = r3d_path_first(); path != NULL; path = path->next) {
        if (strncmp(path->name, "curve.", sizeof("curve.") - 1) == 0) {
            printf("counts/frame %s=%" PRIu64 "\n", path->name, path->hits);
        }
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
static uint64_t ribbon_ticks;
static unsigned ribbon_calls;
#endif

int __real_r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_curve_prepare_t* setup, r3d_curve_segment_t* out,
                             int capacity);

#if defined(__x86_64__)
static inline uint64_t
bench_clock(void) {
    _mm_lfence();
    const uint64_t ticks = __rdtsc();
    _mm_lfence();
    return ticks;
}
#endif

int
__wrap_r3d_curve_prepare(r3d_curve_set_t set, int index, const r3d_curve_prepare_t* setup, r3d_curve_segment_t* out,
                         int capacity) {
#if defined(__x86_64__)
    const uint64_t start = bench_clock();
#endif
    const int count = __real_r3d_curve_prepare(set, index, setup, out, capacity);
#if defined(__x86_64__)
    setup_ticks += bench_clock() - start;
    setup_calls++;
#endif
    return count;
}

bool __real_r3d_span_ribbon(const r3d_span_target_t* target,
                            const r3d_span_ribbon_vertex_t corners[R3D_SPAN_RIBBON_CORNERS], recti_t box,
                            uint16_t color, unsigned coverage);

bool
__wrap_r3d_span_ribbon(const r3d_span_target_t* target, const r3d_span_ribbon_vertex_t corners[R3D_SPAN_RIBBON_CORNERS],
                       recti_t box, uint16_t color, unsigned coverage) {
#if defined(__x86_64__)
    const uint64_t start = bench_clock();
#endif
    const bool drawn = __real_r3d_span_ribbon(target, corners, box, color, coverage);
#if defined(__x86_64__)
    const uint64_t elapsed = bench_clock() - start;
    if (drawn) {
        ribbon_ticks += elapsed;
        ribbon_calls++;
    }
#endif
    return drawn;
}

static bool
capture_pixels(FILE* output, const raster_t* raster) {
    const size_t count = (size_t)raster->width * (size_t)raster->height;
    return fwrite(raster_color(raster), sizeof(uint16_t), count, output) == count
           && fwrite(raster_depth(raster), sizeof(uint16_t), count, output) == count;
}

raster_stats_t
__wrap_raster_draw(const raster_t* raster, const render_view_t* view) {
    if (!raster_settings(raster).curves || captured) {
        return __real_raster_draw(raster, view);
    }
    captured = true;
    raster_t replay = *raster;
    replay.split = NULL;
#if R3D_PATHS
    r3d_path_forget();
    (void)__real_raster_draw(&replay, view);
    report_counts();
#endif
#if defined(__x86_64__)
    setup_ticks = 0;
    setup_calls = 0;
    ribbon_ticks = 0;
    ribbon_calls = 0;
#endif
    const clock_t start = clock();
    raster_stats_t stats;
    for (int i = 0; i < frames; i++) {
        stats = __real_raster_draw(&replay, view);
    }
    printf("draw %dx%d frames=%d cpu_us/frame=%.3f\n", raster->width, raster->height, frames,
           (double)(clock() - start) * MATH_US_PER_S / CLOCKS_PER_SEC / frames);

#if defined(__x86_64__)
    printf("prepare tsc_ticks/frame=%.3f calls/frame=%.3f\n", (double)setup_ticks / frames,
           (double)setup_calls / frames);
    printf("ribbon tsc_ticks/frame=%.3f calls/frame=%.3f\n", (double)ribbon_ticks / frames,
           (double)ribbon_calls / frames);
#endif

    const char* path = getenv(BENCH_CAPTURE_VAR);
    if (path != NULL) {
        FILE* output = fopen(path, "wb");
        if (output == NULL) {
            capture_ok = false;
        } else {
            capture_ok =
                fprintf(output, "%d %d\n", raster->width, raster->height) > 0 && capture_pixels(output, raster);
            render_settings_t background = raster_settings(raster);
            background.curves = false;
            replay.settings = &background;
            (void)__real_raster_draw(&replay, view);
            capture_ok = capture_pixels(output, raster) && capture_ok;
            capture_ok = fclose(output) == 0 && capture_ok;
            replay.settings = raster->settings;
            stats = __real_raster_draw(&replay, view);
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
