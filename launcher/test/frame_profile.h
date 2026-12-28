/* Plays a clip in real time: each frame advances the clip by the previous frame's wall time.
 * An untimed warm-up frame at dt 0 supplies the first step and is not sampled. */
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include "math/scalar/units.h"
#include "testkit/bench.h"

/* The samples and the trace have room for frames of this length on average over the path; a path of shorter
 * ones fails with FRAME_PROFILE_NO_ROOM. It sizes memory only: every frame is timed and kept, however short. */
#define FRAME_PROFILE_MIN_FRAME_US (8 * MATH_US_PER_MS)
#define FRAME_PROFILE_PREFIX       "frame_profile:"
#define FRAME_PROFILE_FRAMES       "frames="
#define FRAME_PROFILE_MEAN         "mean"
#define FRAME_PROFILE_MED          "med"
#define FRAME_PROFILE_P95          "p95"
#define FRAME_PROFILE_WORST        "worst"
#define FRAME_PROFILE_BEST         "best"
#define FRAME_PROFILE_FPS          "fps"
#define FRAME_PROFILE_LOW          "low"
#define FRAME_PROFILE_QUARTER      "quarter="

/* Why a profile holds no frames (frame_profile_t.failure). */
#define FRAME_PROFILE_BAD_DURATION "the path's duration is out of range"
#define FRAME_PROFILE_NO_MEMORY    "no memory for the frame samples"
#define FRAME_PROFILE_BAD_FRAME    "a frame's time is out of range"
#define FRAME_PROFILE_NO_ROOM                                                                                          \
    "more frames than there is room for: they average under FRAME_PROFILE_MIN_FRAME_US (frame_profile.h)"

/* A suite timing fixed poses logs one line per pose and one summary per row. */
#define FRAME_PROFILE_POSE         "%s t=%6ums clusters=%4d tris=%5d | both cores: frame %7lldus"

#define FRAME_PROFILE_ROW          "%s both cores: mean %lldus (%.1f fps before present), worst %lldus, med %lldus, p95 %lldus"

/* A traced playback logs every frame at its path time, then its frame peaks, highest first;
 * a suite that replays a pose logs what the cull counted there and its frame-cost report. */
#define FRAME_PROFILE_PATH_POSES   64 /* poses replayed evenly along the path, for the counter curves */
#define FRAME_PROFILE_REPLAY_DRAWS 3  /* frames drawn at a replayed pose for its frame-cost report */
#define FRAME_PROFILE_HEAP         "frame_heap: %s free=%zu largest=%zu"
/* A trace line carries up to FRAME_PROFILE_LINE_FRAMES frames, its count first, so a burst of lines between
 * two presents stays within what the frame watch queues. The trace and its peaks go out through the
 * console's waiting writer, as a log line burst of this size loses whole lines through stdio. */
#define FRAME_PROFILE_LINE_FRAMES  32
#define FRAME_PROFILE_TRACE        "frame_trace: %s n=%d%s"
#define FRAME_PROFILE_TRACE_FRAME  " %d:%d" /* path ms, frame us */
#define FRAME_PROFILE_PEAK         "frame_peak: %s rank=%d t=%dms frame=%dus prominence=%dus"
#define FRAME_PROFILE_REPLAY       "frame_replay: %s t=%dms %s | %s"
/* A lapped build's take: its row, then its laps as the shell's lap line reads (frame_laps.h), then its quarter. */
#define FRAME_PROFILE_LAPS         "frame_laps: %s "

/* A bump is a frame peak when its prominence is at least this share of its own height:
 * relative, so it reads alike on a 20 ms scene and a 60 ms one. */
#define FRAME_PROFILE_PEAK_PERCENT 8
#define FRAME_PROFILE_PERCENT      100 /* the whole a percent is a share of */

/* Advances by dt_us and returns wall time in us; warm-up receives zero. */
typedef int64_t (*frame_profile_frame_fn)(void* ctx, int64_t dt_us);

typedef struct {
    const char* row;
    int64_t duration_us;
} frame_profile_scenario_t;

typedef struct {
    int frames;
    int64_t total_us;
    bench_stats_t frame_us;
    size_t heap_free;
    size_t heap_largest;
    const char* failure; /* why there are no frames; NULL when the path played to its end */
} frame_profile_t;

/* One played frame: how far along the path it drew, and its wall time. */
typedef struct {
    int32_t path_ms;
    int32_t frame_us;
} frame_profile_frame_t;

typedef struct {
    frame_profile_frame_t* frame;
    int frames;
} frame_profile_trace_t;

/* A local maximum of a trace: its slowest frame and its height over the higher of its two saddles. */
typedef struct {
    int frame;
    int32_t prominence_us;
} frame_profile_peak_t;

/* Returns zero frames and says why in `failure` on an invalid duration, an allocation failure, a
 * non-positive frame time, or more frames than there is room for: never a part of the path. `trace`, when not NULL, keeps
 * every frame until frame_profile_trace_free(); it is empty whenever the profile is. */
frame_profile_t frame_profile_play(const frame_profile_scenario_t* s, frame_profile_frame_fn frame, void* ctx,
                                   frame_profile_trace_t* trace);
/* The app heap frame_profile_play() holds for a path of `duration_us`: its samples and, `traced`, its trace. Zero
 * for a duration it refuses. */
size_t frame_profile_bytes(int64_t duration_us, bool traced);
void frame_profile_trace_free(frame_profile_trace_t* trace);
void frame_profile_log(const char* tag, const char* row, const frame_profile_t* p, const char* quarter);
/* On a lapped perf-scope build (`autana flash diag --perf-scope --frame-laps`), the laps of the frames `p`
 * sampled, per frame, on one line: frame_profile_play() forgets the lap window after its warm-up frame. Call it
 * straight after the play, before anything else draws. Nothing on any other build. */
void frame_profile_log_laps(const char* tag, const char* row, const frame_profile_t* p, const char* quarter);

/* The frame peaks of `trace`, read as a loop so a peak split by the wrap is one: each peak whose
 * prominence reaches FRAME_PROFILE_PEAK_PERCENT of its height, or the slowest frame when none does.
 * Fills up to `capacity` in `peak`, highest first, the earlier of equal ones first, and returns how
 * many passed; a NULL `peak` only counts them. */
int frame_profile_peaks(const frame_profile_trace_t* trace, frame_profile_peak_t* peak, int capacity);

/* Every frame of `trace`, then the `count` peaks of `peak` ranked from one. */
void frame_profile_log_trace(const char* tag, const char* row, const frame_profile_trace_t* trace,
                             const frame_profile_peak_t* peak, int count, const char* quarter);
