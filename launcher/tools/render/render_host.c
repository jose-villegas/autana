/*
 * render_host: the shared host render procedure. Real scene code draws into
 * gfx-owned pictures; gfx_read_panel_row() supplies completed output.
 * BMP and AVI encoding use gfx/capture/screenshot.h. No device access.
 */

#include "app/app_arena.h"

#include "core/checkpoint.h"
#include "render_host.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#include "console/console_tune.h"
#include "core/timing.h"
#include "core/tune.h"
#include "display/display.h"
#include "draw/draw.h"
#include "gfx/capture/screenshot.h"
#include "gfx/gfx.h"
#include "gfx/present/gfx_internal.h"
#include "gfx/present/gfx_mode.h"
#include "gfx/present/gfx_present.h"
#include "gfx/target/gfx_color.h"
#include "math/scalar/units.h"
#include "render_video.h"
#include "render_watch.h"
#include "ui/layout/ui_transform.h"

#include "render/context/render_context.h"
#include "render/record/frame_record.h"
#include "scene/scene_shell.h"

#if defined(_WIN32)
#include <direct.h>
#include <fcntl.h>
#include <io.h>
#endif

#define DEFAULT_DT_MS         16
#define OUTPUT_DIRECTORY_MODE 0777
/* A recording's slice: a file takes any size, and a larger one writes fewer times. */
#define RECORD_SLICE_BYTES    (64 * 1024)

static void
tune_reply(const char* line) {
    fprintf(stderr, "%s\n", line);
}

bool
render_host_set_tunable(const char* name, int32_t value) {
    if (!tune_set(tune_shared(), name, value)) {
        fprintf(stderr, "render_host: unknown tunable or value outside range: %s\n", name);
        return false;
    }
    return true;
}

/* The main context's render settings, as an app's pack sets them on a board:
 * RENDER_SETTINGS_DEFAULT with each --set render.FIELD=value applied. */
#define SETTINGS_PREFIX "render."
static render_settings_t settings = RENDER_SETTINGS_DEFAULT;
static bool settings_set;

/* Sets `field`, a RENDER_SETTINGS_FIELDS name such as lod.tolerance_px, from
 * `text`; false when no field has that name or the text is not a value in its interval. */
static bool
set_setting(const char* field, const char* text) {
    char* end = NULL;
#define PARSE_bool(text)  (strtol((text), &end, 10) != 0)
#define PARSE_float(text) strtof((text), &end)
#define PARSE_int(text)   (int)strtol((text), &end, 10)
#define SET_FIELD(name, type, valid)                                                                                   \
    if (strcmp(field, #name) == 0) {                                                                                   \
        const type value = PARSE_##type(text);                                                                         \
        settings.name = value;                                                                                         \
        return end != text && *end == '\0' && (valid);                                                                 \
    }
    RENDER_SETTINGS_FIELDS(SET_FIELD)
#undef SET_FIELD
    return false;
}

bool
render_host_set_tunable_text(const char* assignment) {
    char name[TUNE_NAME_MAX + 1];
    const char* equal = strchr(assignment, '=');
    if (equal == NULL || equal == assignment || equal - assignment > TUNE_NAME_MAX) {
        fprintf(stderr, "render_host: --set needs owner.name=value\n");
        return false;
    }
    const size_t length = (size_t)(equal - assignment);
    memcpy(name, assignment, length);
    name[length] = '\0';
    const size_t prefix = sizeof SETTINGS_PREFIX - 1;
    /* render.lod.tolerance_px is a settings field; render.lod_blend a tunable. */
    if (strncmp(name, SETTINGS_PREFIX, prefix) == 0 && strchr(name + prefix, '.') != NULL) {
        if (!set_setting(name + prefix, equal + 1)) {
            fprintf(stderr, "render_host: unknown render setting or bad value: %s\n", assignment);
            return false;
        }
        settings_set = true;
        return true;
    }
    int32_t value;
    if (!tune_parse_value(equal + 1, &value)) {
        fprintf(stderr, "render_host: invalid tunable value %s\n", equal + 1);
        return false;
    }
    return render_host_set_tunable(name, value);
}

affine2x_t
render_host_picture_transform(int quarter, bool panel, int width, int height, int* out_w, int* out_h) {
    const bool upright = quarter % 2 == 0;
    *out_w = (panel || upright) ? width : height;
    *out_h = (panel || upright) ? height : width;
    affine2x_t inverse = affine2x_identity();
    if (!panel) {
        (void)affine2x_invert(ui_transform_quarter_turn(quarter, width, height), &inverse);
    }
    return inverse;
}

/* Fills `buf` (screenshot_bmp_row_stride(out_w) * out_h bytes) with one
 * frame's bottom-up 24-bit BGR pixels, the body a BMP and an AVI 'DIB '
 * chunk both carry unchanged, so the BMP write and every --video frame
 * share this instead of each walking the framebuffer on its own. */
static void
convert_frame(affine2x_t inverse, int out_w, int out_h, int32_t stride, uint8_t* buf) {
    gfx_color_t pixels[GFX_WIDTH];
    for (int py = 0; py < GFX_HEIGHT; py++) {
        gfx_read_panel_row(py, pixels);
        for (int px = 0; px < GFX_WIDTH; px++) {
            const recti_t mapped = ui_transform_rect(inverse, (recti_t){px, py, 1, 1});
            if (mapped.x < 0 || mapped.x >= out_w || mapped.y < 0 || mapped.y >= out_h) {
                continue;
            }
            uint8_t* dst = buf + (size_t)(out_h - 1 - mapped.y) * stride + mapped.x * SCREENSHOT_BMP_PIXEL_BYTES;
            screenshot_bmp_store_pixel(dst, pixels[px]);
        }
    }
}

/* The pixel at (x, y) of a converted frame, top-down. */
static const uint8_t*
frame_pixel(const uint8_t* buf, int32_t stride, int out_h, int x, int y) {
    return buf + ((size_t)(out_h - 1 - y) * stride) + (x * SCREENSHOT_BMP_PIXEL_BYTES);
}

/* The corner colour most of the frame's border shares: the background a
 * scene cleared to, even when something is drawn into one corner. */
static const uint8_t*
border_colour(const uint8_t* buf, int32_t stride, int out_w, int out_h) {
    const uint8_t* corners[] = {frame_pixel(buf, stride, out_h, 0, 0), frame_pixel(buf, stride, out_h, out_w - 1, 0),
                                frame_pixel(buf, stride, out_h, 0, out_h - 1),
                                frame_pixel(buf, stride, out_h, out_w - 1, out_h - 1)};
    const uint8_t* best = corners[0];
    int best_count = -1;
    for (size_t c = 0; c < sizeof corners / sizeof corners[0]; c++) {
        int count = 0;
        for (int x = 0; x < out_w; x++) {
            count += memcmp(frame_pixel(buf, stride, out_h, x, 0), corners[c], SCREENSHOT_BMP_PIXEL_BYTES) == 0;
            count += memcmp(frame_pixel(buf, stride, out_h, x, out_h - 1), corners[c], SCREENSHOT_BMP_PIXEL_BYTES) == 0;
        }
        for (int y = 0; y < out_h; y++) {
            count += memcmp(frame_pixel(buf, stride, out_h, 0, y), corners[c], SCREENSHOT_BMP_PIXEL_BYTES) == 0;
            count += memcmp(frame_pixel(buf, stride, out_h, out_w - 1, y), corners[c], SCREENSHOT_BMP_PIXEL_BYTES) == 0;
        }
        if (count > best_count) {
            best = corners[c];
            best_count = count;
        }
    }
    return best;
}

/* The box round every pixel of a converted frame unlike its border's
 * colour; empty for a blank frame. */
static recti_t
drawn_box(const uint8_t* buf, int32_t stride, int out_w, int out_h) {
    const uint8_t* background = border_colour(buf, stride, out_w, out_h);
    recti_t box = recti_empty();
    for (int y = 0; y < out_h; y++) {
        for (int x = 0; x < out_w; x++) {
            if (memcmp(frame_pixel(buf, stride, out_h, x, y), background, SCREENSHOT_BMP_PIXEL_BYTES) != 0) {
                box = recti_union(box, (recti_t){x, y, 1, 1});
            }
        }
    }
    return box;
}

typedef struct {
    int width, height;
    long bytes;
} render_size_t;

/* The part `box` of a converted frame `out_w` x `out_h`, as a BMP. */
static bool
write_bmp(FILE* out, const uint8_t* frame_buf, int out_w, int out_h, recti_t box, render_size_t* size) {
    const int32_t stride = screenshot_bmp_row_stride(out_w);
    const int32_t box_stride = screenshot_bmp_row_stride(box.w);
    static const uint8_t PAD[3];

    uint8_t header[SCREENSHOT_BMP_HEADER_SIZE];
    screenshot_bmp_header(header, box.w, box.h);
    fwrite(header, 1, sizeof(header), out);
    for (int y = box.y + box.h - 1; y >= box.y; y--) {
        fwrite(frame_pixel(frame_buf, stride, out_h, box.x, y), 1, (size_t)box.w * SCREENSHOT_BMP_PIXEL_BYTES, out);
        fwrite(PAD, 1, (size_t)(box_stride - box.w * SCREENSHOT_BMP_PIXEL_BYTES), out);
    }

    size->width = box.w;
    size->height = box.h;
    size->bytes = (long)SCREENSHOT_BMP_HEADER_SIZE + (long)box_stride * box.h;
    return true;
}

/* `box` grown by `margin` on every side, kept inside the frame; the whole
 * frame for an empty `box`. */
static recti_t
crop_box(recti_t box, int margin, int out_w, int out_h) {
    const recti_t frame = {0, 0, out_w, out_h};
    if (recti_is_empty(box)) {
        return frame;
    }
    const recti_t grown =
        recti_from_edges(box.x - margin, box.y - margin, recti_right(box) + margin, recti_bottom(box) + margin);
    return recti_intersect(grown, frame);
}

/* The scene manager's compose where a provider did not link it: nothing to
 * compose. scene/scene_shell.c's own definition replaces this. */
__attribute__((weak)) void
scene_shell_compose(uint32_t dt_ms) {
    (void)dt_ms;
}

__attribute__((weak)) bool
scene_render_with_setup(uint32_t dt_ms, int quarter, int width, int height, bool (*before_draw)(void)) {
    (void)dt_ms;
    (void)quarter;
    (void)width;
    (void)height;
    (void)before_draw;
    return false;
}

/* Render settings where a provider did not link the renderer: none to set.
 * render_host_settings.c's own definition replaces this. */
__attribute__((weak)) bool
render_host_apply_settings(const render_settings_t* settings) {
    (void)settings;
    return false;
}

/* The shell's app exit where a provider did not link the scene manager: no scene to unload. scene/scene.c's own
 * definition replaces this, and takes the render context with it. */
__attribute__((weak)) void
scene_unload_all(void) {}

/* The camera pose where a provider did not link the scene: none, so --poses
 * writes no rows. render_host_settings.c's own definition replaces this. */
__attribute__((weak)) bool
render_host_camera_pose(float position[3], float rotation[4]) {
    (void)position;
    (void)rotation;
    return false;
}

__attribute__((weak)) bool
render_host_camera_input(const camera_pose_t* pose, float lens, float near_z) {
    (void)pose;
    (void)lens;
    (void)near_z;
    return false;
}

FILE*
render_rows_open(const char* path, const char* header, const char* tool) {
    FILE* rows = fopen(path, "w");
    if (rows == NULL) {
        fprintf(stderr, "%s: cannot write %s\n", tool, path);
        return NULL;
    }
    fprintf(rows, "%s\n", header);
    return rows;
}

/* The declared steps turned into one frame's input_t. `down` holds from
 * the step that set it, so edges come out of the change rather than out of
 * a second declaration of the same tap. */
static void
apply_input(const frame_provider_t* provider, int index, input_t* state) {
    const bool was_down = state->down;

    for (int i = 0; i < provider->input_count; i++) {
        const render_input_step_t* step = &provider->input[i];
        if (step->frame == index) {
            state->down = step->down;
            state->point = step->point;
        }
    }

    state->pressed = state->down && !was_down;
    state->released = !state->down && was_down;
    if (state->pressed) {
        state->press = state->point;
    }
}

static int
usage(const char* argv0) {
    fprintf(stderr,
            "usage: %s [--quarter N] [--panel] [--frames N] [--dt N] [-o PATH] [--video PATH] [--record PATH]\n"
            "       [--set owner.name=value ...] [--set render.FIELD=value ...] [--tunables] [--crop]\n"
            "       docs/tools/Render-Harness.md lists options; the scene may take more.\n",
            argv0);
    return 2;
}

static bool
refuse(int* exit_code, const char* argv0) {
    *exit_code = usage(argv0);
    return false;
}

__attribute__((weak)) bool
render_host_write_ids(const char* directory, FILE* entries, int frame, int quarter) {
    (void)directory;
    (void)entries;
    (void)frame;
    (void)quarter;
    return false;
}

/* --poses rows, one per drawn frame: the frame, its ms, the active camera's
 * world position and rotation quaternion. A --video writes them to
 * VIDEO.poses.csv, and refuses --poses. */
#define POSES_HEADER       "frame,ms,px,py,pz,qx,qy,qz,qw"
#define POSES_SUFFIX       ".poses.csv"
#define ID_POSES_SUFFIX    "/capture" POSES_SUFFIX
#define ID_ENTRIES_SUFFIX  "/entries.json"
#define POSE_PROBLEM_BYTES 160

/* One open run owns the frame history, readback buffers and output streams. */
static struct {
    camera_poses_t camera_poses;
    const frame_provider_t* provider;
    bool panel, crop, video_ok, failed;
    const char *out_path, *video_path, *record_path, *poses_path, *ids_path, *camera_poses_path;
    char* owned_poses_path;
    FILE *record, *poses, *ids;
    uint32_t record_keyframe_every;
    int out_w, out_h;
    int32_t stride;
    uint8_t* frame_buf;
    render_video_t video;
    char* console_path;
    provider_frame_t frame;
    recti_t drawn;
    affine2x_t canvas_from_panel;
} host;

static void
drop_frame(void) {
    free(host.frame_buf);
    host.frame_buf = NULL;
}

/* An open that fails after --poses opened gives the file back. */
static void
drop_poses(void) {
    if (host.poses != NULL) {
        (void)fclose(host.poses);
        host.poses = NULL;
    }
    free(host.owned_poses_path);
    host.owned_poses_path = NULL;
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Replaced by scene/scene_shell.c when linked. */
__attribute__((weak)) void
scene_shell_checkpoint_capture(checkpoint_t* saved) {
    (void)saved;
}

__attribute__((weak)) bool
scene_shell_checkpoint_prepare(checkpoint_t* saved) {
    (void)saved;
    return true;
}

struct render_host_checkpoint {
    checkpoint_t state;
};

render_host_checkpoint_t*
render_host_save(void) {
    render_host_checkpoint_t* saved = calloc(1, sizeof(*saved));
    if (saved == NULL) {
        return NULL;
    }
    checkpoint_capture(&saved->state, &host.frame, sizeof host.frame);
    checkpoint_capture(&saved->state, &host.drawn, sizeof host.drawn);
    checkpoint_capture_at(&saved->state, &host.frame_buf, (size_t)host.stride * host.out_h);
    scene_shell_checkpoint_capture(&saved->state);
    gfx_checkpoint_capture(&saved->state);
    tune_checkpoint_capture(&saved->state, tune_shared());
    if (saved->state.failed) {
        render_host_checkpoint_free(saved);
        return NULL;
    }
    return saved;
}

bool
render_host_restore(render_host_checkpoint_t* saved) {
    gfx_present_drain();
    return checkpoint_validate(&saved->state) && scene_shell_checkpoint_prepare(&saved->state)
           && checkpoint_restore(&saved->state);
}

void
render_host_checkpoint_free(render_host_checkpoint_t* saved) {
    if (saved != NULL) {
        checkpoint_clear(&saved->state);
        free(saved);
    }
}

size_t
render_host_checkpoint_bytes(const render_host_checkpoint_t* saved) {
    return sizeof(*saved) + checkpoint_bytes(&saved->state);
}
#endif

render_host_image_t
render_host_image(void) {
    return (render_host_image_t){
        .bgr = host.frame_buf, .width = host.out_w, .height = host.out_h, .stride = (size_t)host.stride};
}

int64_t
render_host_video_frames_fit(void) {
    return render_video_frames_that_fit(host.out_w, host.out_h);
}

/* Gives back what a run took, as the shell does when an app exits: the provider's own first, then every scene
 * and the render context, then the framebuffer. Otherwise the next open in this process meets a mounted pack,
 * the last run's resolution and a second framebuffer. */
static void
release(void) {
    if (host.provider->teardown != NULL) {
        host.provider->teardown();
    }
    scene_unload_all();
    gfx_deinit();
    app_arena_exit();
    camera_poses_free(&host.camera_poses);
}

/* A file takes every frame whole. */
static bool
record_fits(void* sink, size_t count) {
    (void)sink;
    (void)count;
    return true;
}

static bool
record_write(void* sink, const uint8_t* bytes, size_t count) {
    return fwrite(bytes, 1, count, sink) == count;
}

/* --record PATH: each frame's render input from the first, as a board's
 * FRAMEREC sends it (render/record/frame_record_format.h). */
static bool
record_start(void) {
    host.record = fopen(host.record_path, "wb");
    const frame_record_out_t out = {record_fits, record_write, NULL, host.record, RECORD_SLICE_BYTES};
    if (host.record == NULL || !frame_record_start(&out, host.record_keyframe_every)) {
        fprintf(stderr, "%s: cannot record to %s\n", host.provider->name, host.record_path);
        if (host.record != NULL) {
            fclose(host.record);
        }
        return false;
    }
    return true;
}

/* Before the frames the watch draws past --frames, which no image shows. */
static bool
record_stop(void) {
    if (host.record == NULL) {
        return true;
    }
    const frame_record_counts_t counts = frame_record_counts();
    frame_record_stop();
    const bool closed = fclose(host.record) == 0;
    host.record = NULL;
    fprintf(stderr, "RECORD %s frames=%lu dropped=%lu resent=%lu\n", host.record_path, (unsigned long)counts.frames,
            (unsigned long)counts.dropped, (unsigned long)counts.resent);
    return closed && counts.dropped == 0;
}

static bool
render_host_output_dir(const char* directory) {
#if defined(_WIN32)
    const int made = _mkdir(directory);
#else
    const int made = mkdir(directory, OUTPUT_DIRECTORY_MODE);
#endif
    if (made == 0 || errno == EEXIST) {
        return true;
    }
    fprintf(stderr, "%s: cannot create %s\n", host.provider->name, directory);
    return false;
}

static char*
render_host_output_path(const char* base, const char* suffix) {
    const size_t size = strlen(base) + strlen(suffix) + 1;
    char* path = malloc(size);
    if (path != NULL) {
        (void)snprintf(path, size, "%s%s", base, suffix);
    } else {
        fprintf(stderr, "out of memory\n");
    }
    return path;
}

static bool
open_host(const frame_provider_t* provider, int argc, char** argv, int* exit_code) {
    memset(&host, 0, sizeof host);
    settings = RENDER_SETTINGS_DEFAULT;
    settings_set = false;
    tune_registry_t* registry = tune_shared();
    for (const tune_entry_t* entry = registry->first; entry != NULL; entry = entry->next) {
        (void)tune_reset(registry, entry->name);
    }
    *exit_code = 1;
    host.provider = provider;
    host.record_keyframe_every = FRAME_RECORD_KEYFRAME_EVERY;
    host.frame.quarter = host.provider->quarter;
    host.frame.count = host.provider->frames > 0 ? host.provider->frames : 1;
    host.frame.dt_ms = host.provider->dt_ms > 0 ? host.provider->dt_ms : DEFAULT_DT_MS;
    char* rest[64];
    int rest_count = 0;
    bool frames_set = false;
    for (int i = 1; i < argc; i++) {
        const char* a = argv[i];
        const bool has_value = i + 1 < argc;
        if (strcmp(a, "--panel") == 0) {
            host.panel = true;
        } else if (strcmp(a, "--quarter") == 0 && has_value) {
            host.frame.quarter = (int)strtol(argv[++i], NULL, 10);
        } else if (strcmp(a, "--tunables") == 0) {
            (void)console_tune_line(tune_shared(), "TUNE", tune_reply);
            *exit_code = 0;
            return false;
        } else if (strcmp(a, "--set") == 0 && has_value) {
            if (!render_host_set_tunable_text(argv[++i])) {
                return refuse(exit_code, argv[0]);
            }
        } else if (strcmp(a, "--frames") == 0 && has_value) {
            host.frame.count = (int)strtol(argv[++i], NULL, 10);
            frames_set = true;
        } else if (strcmp(a, "--dt") == 0 && has_value) {
            host.frame.dt_ms = (uint32_t)strtoul(argv[++i], NULL, 10);
        } else if (strcmp(a, "-o") == 0 && has_value) {
            host.out_path = argv[++i];
        } else if (strcmp(a, "--video") == 0 && has_value) {
            host.video_path = argv[++i];
        } else if (strcmp(a, "--camera-poses") == 0 && has_value) {
            host.camera_poses_path = argv[++i];
        } else if (strcmp(a, "--ids") == 0 && has_value) {
            host.ids_path = argv[++i];
        } else if (strcmp(a, "--poses") == 0 && has_value) {
            host.poses_path = argv[++i];
        } else if (strcmp(a, "--record-keyframe-every") == 0 && has_value) {
            host.record_keyframe_every = (uint32_t)strtoul(argv[++i], NULL, 10);
            if (host.record_keyframe_every == 0 || host.record_keyframe_every > UINT16_MAX) {
                return refuse(exit_code, argv[0]);
            }
        } else if (strcmp(a, "--record") == 0 && has_value) {
            host.record_path = argv[++i];
        } else if (strcmp(a, "--crop") == 0) {
            host.crop = true;
        } else if (rest_count < (int)(sizeof(rest) / sizeof(rest[0]))) {
            rest[rest_count++] = argv[i];
        } else {
            return refuse(exit_code, argv[0]);
        }
    }

    if (host.frame.quarter < 0 || host.frame.quarter > 3 || host.frame.count < 1) {
        return refuse(exit_code, argv[0]);
    }
    render_host_set_display_quarter(host.frame.quarter);
    if (host.provider->options != NULL ? !host.provider->options(rest_count, rest) : rest_count > 0) {
        return refuse(exit_code, argv[0]);
    }

    if (host.camera_poses_path != NULL) {
        char problem[POSE_PROBLEM_BYTES];
        if (!camera_poses_load(host.camera_poses_path, &host.camera_poses, problem, sizeof problem)) {
            fprintf(stderr, "%s: %s: %s\n", host.provider->name, host.camera_poses_path, problem);
            return false;
        }
        if (frames_set && host.frame.count != host.camera_poses.count) {
            fprintf(stderr, "%s: --frames differs from pose count\n", host.provider->name);
            return false;
        }
        host.frame.count = host.camera_poses.count;
        frames_set = true;
    }

    if (!frames_set && provider->frame_count != NULL) {
        host.frame.count = provider->frame_count();
    }

    host.canvas_from_panel =
        render_host_picture_transform(host.frame.quarter, false, GFX_WIDTH, GFX_HEIGHT, &host.out_w, &host.out_h);
    if (host.panel) {
        host.out_w = GFX_WIDTH;
        host.out_h = GFX_HEIGHT;
    }

    if (host.poses_path != NULL && (host.video_path != NULL || host.ids_path != NULL)) {
        fprintf(stderr, "%s: %s writes its own pose log; drop --poses\n", host.provider->name,
                host.ids_path != NULL ? "--ids" : "--video");
        return false;
    }
    if (host.video_path != NULL) {
        if (host.frame.dt_ms == 0) {
            fprintf(stderr, "%s: --video needs a nonzero --dt\n", host.provider->name);
            return false;
        }
        const int64_t fits = render_host_video_frames_fit();
        if (host.frame.count > fits) {
            const int64_t bytes_per_mib = 1LL << 20;
            const int64_t total = render_video_total_bytes(host.out_w, host.out_h, host.frame.count);
            fprintf(stderr,
                    "%s: %d frames at %dx%d would write %lld MB, over RIFF AVI 1.0's 4 GB limit; "
                    "at this size and --dt %u, at most %lld frames fit\n",
                    host.provider->name, host.frame.count, host.out_w, host.out_h, (long long)(total / bytes_per_mib),
                    host.frame.dt_ms, (long long)fits);
            return false;
        }
    }

#if defined(_WIN32)
    /* stdout is text mode by default on Windows, which would rewrite every
     * 0x0A pixel byte into a 0x0D 0x0A pair, silently corrupting the image
     * rather than failing loudly. */
    _setmode(_fileno(stdout), _O_BINARY);
#endif

    if (app_arena_bytes() == 0 && !app_arena_init()) {
        fprintf(stderr, "app region init failed\n");
        return false;
    }
    app_arena_enter();
    if (host.record_path != NULL && !frame_record_take_notes()) {
        app_arena_exit();
        fprintf(stderr, "%s: no memory for the frame record notes\n", host.provider->name);
        return false;
    }
    if (!gfx_init()) {
        app_arena_exit();
        fprintf(stderr, "gfx_init failed\n");
        return false;
    }
    if (host.provider->setup != NULL && !host.provider->setup(host.frame.quarter)) {
        fprintf(stderr, "%s: setup failed\n", host.provider->name);
        release();
        return false;
    }
    /* On stderr, as stdout may carry the image: what a caller covering the
     * whole camera path reads, 0 for a scene without one. */
    if (host.provider->path_ms != NULL) {
        fprintf(stderr, "RENDER path_ms=%u\n", (unsigned)host.provider->path_ms());
    }
    if (settings_set && !render_host_apply_settings(&settings)) {
        fprintf(stderr, "%s: --set render.FIELD needs the renderer linked (autana::render_host)\n",
                host.provider->name);
        release();
        return false;
    }

    if (gfx_readback_begin() != GFX_READBACK_READY) {
        /* Band mode keeps no retained frame to read back, so there is
         * nothing to write; the same refusal a device capture makes. A
         * provider wanting an image asks for the full-framebuffer layout. */
        fprintf(stderr, "no framebuffer to read: the scene left gfx in band mode\n");
        release();
        return false;
    }
    host.stride = screenshot_bmp_row_stride(host.out_w);

    host.frame_buf = malloc((size_t)host.stride * host.out_h);
    if (host.frame_buf == NULL) {
        fprintf(stderr, "out of memory\n");
        release();
        return false;
    }

    if (host.video_path != NULL
        && !render_video_open(&host.video, host.video_path, host.out_w, host.out_h, host.frame.dt_ms)) {
        fprintf(stderr, "%s: cannot write %s\n", host.provider->name, host.video_path);
        drop_frame();
        release();
        return false;
    }

    const char* pose_base = host.ids_path != NULL ? host.ids_path : host.video_path;
    if (pose_base != NULL) {
        const char* suffix = host.ids_path != NULL ? ID_POSES_SUFFIX : POSES_SUFFIX;
        host.owned_poses_path = render_host_output_path(pose_base, suffix);
        host.poses_path = host.owned_poses_path;
    }
    if ((host.ids_path != NULL && !render_host_output_dir(host.ids_path))
        || (pose_base != NULL && host.poses_path == NULL)
        || (host.poses_path != NULL
            && (host.poses = render_rows_open(host.poses_path, POSES_HEADER, host.provider->name)) == NULL)) {
        drop_poses();
        if (host.video_path != NULL) {
            (void)render_video_close(&host.video);
        }
        drop_frame();
        release();
        return false;
    }

    /* stdout is free to watch only when the image goes to a file. */
    if (host.out_path != NULL) {
        host.console_path = malloc(strlen(host.out_path) + sizeof ".console");
        if (host.console_path != NULL) {
            sprintf(host.console_path, "%s.console", host.out_path);
        }
    }
    const bool watching = render_watch_start(argv[0], host.console_path);
    if (!watching || (host.record_path != NULL && !record_start())) {
        if (watching) {
            (void)render_watch_finish();
        } else {
            fprintf(stderr, "%s: cannot capture stdout in %s\n", host.provider->name, host.console_path);
        }
        drop_poses();
        if (host.video_path != NULL) {
            (void)render_video_close(&host.video);
        }
        free(host.console_path);
        drop_frame();
        release();
        return false;
    }

    host.video_ok = true;
    return true;
}

bool
render_host_open(const frame_provider_t* provider, int argc, char** argv, int* exit_code) {
    const bool opened = open_host(provider, argc, argv, exit_code);
    if (!opened) {
        camera_poses_free(&host.camera_poses);
    }
    return opened;
}

const provider_frame_t*
render_host_frame(void) {
    return &host.frame;
}

#ifdef TIMING_SIMULATED
/* Past zero, which callers keep for "no time yet". */
#define SIMULATED_START_US MATH_US_PER_S

int64_t
timing_simulated_us(void) {
    return SIMULATED_START_US + ((int64_t)host.frame.elapsed_ms * MATH_US_PER_MS);
}
#endif

/* The drawn frame's row of --poses: where the active camera stood. A frame
 * with no active camera has no pose, so it writes no row. */
static void
write_pose(void) {
    float p[3], q[4];
    if (host.poses != NULL && render_host_camera_pose(p, q)) {
        fprintf(host.poses, "%d,%u,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g\n", host.frame.index,
                (unsigned)host.frame.elapsed_ms, (double)p[0], (double)p[1], (double)p[2], (double)q[0], (double)q[1],
                (double)q[2], (double)q[3]);
    }
}

static bool
apply_frame_camera_pose(void) {
    const camera_pose_t* pose = &host.camera_poses.poses[host.frame.index];
    return render_host_camera_input(pose, host.camera_poses.lens, host.camera_poses.near_z);
}

void
render_host_step(uint32_t dt_ms, const input_t* input) {
    host.frame.dt_ms = dt_ms;
    host.frame.input = *input;
    const bool posed = host.camera_poses.count > 0;
    if (posed && host.frame.index >= host.camera_poses.count) {
        host.failed = true;
        return;
    }
    render_watch_frame_begin();
    if (posed && !scene_render_with_setup(dt_ms, host.frame.quarter, GFX_WIDTH, GFX_HEIGHT, apply_frame_camera_pose)) {
        render_watch_frame_end();
        fprintf(stderr, "%s: --camera-poses requires an active scene camera\n", host.provider->name);
        host.failed = true;
        return;
    }
    scene_shell_compose(host.frame.dt_ms); /* what the shell does before an app's frame() */
    host.provider->draw(&host.frame);
    render_watch_frame_end();

    if (posed && host.provider->render_context != NULL) {
        const raster_t* raster = &host.provider->render_context()->raster;
        const bool sideways = host.frame.quarter % 2 != 0;
        const int width = sideways ? raster->height : raster->width;
        const int height = sideways ? raster->width : raster->height;
        if (width != host.camera_poses.width || height != host.camera_poses.height) {
            fprintf(stderr, "%s: pose size %dx%d differs from render size %dx%d\n", host.provider->name,
                    host.camera_poses.width, host.camera_poses.height, width, height);
            host.failed = true;
            return;
        }
    }
    convert_frame(host.panel ? affine2x_identity() : host.canvas_from_panel, host.out_w, host.out_h, host.stride,
                  host.frame_buf);
    if (host.crop) {
        host.drawn = drawn_box(host.frame_buf, host.stride, host.out_w, host.out_h);
        host.frame.drawn = host.panel ? ui_transform_rect(host.canvas_from_panel, host.drawn) : host.drawn;
    }
    gfx_present();
    if (host.video_path != NULL && host.video_ok) {
        /* Open checked --frames against the limit; a frame past them would
         * not have been. */
        if (host.frame.index >= host.frame.count) {
            fprintf(stderr, "%s: stepped past --frames %d; %s stops there\n", host.provider->name, host.frame.count,
                    host.video_path);
            host.video_ok = false;
        } else {
            host.video_ok = render_video_write_frame(&host.video, host.frame_buf, host.stride * host.out_h);
        }
    }
    if (host.ids_path != NULL && !host.failed) {
        if (host.ids == NULL) {
            char* path = render_host_output_path(host.ids_path, ID_ENTRIES_SUFFIX);
            if (path != NULL) {
                host.ids = fopen(path, "w");
                free(path);
            }
        }
        if (host.ids == NULL || !render_host_write_ids(host.ids_path, host.ids, host.frame.index, host.frame.quarter)) {
            fprintf(stderr, "%s: --ids requires an id attachment and writable output\n", host.provider->name);
            host.failed = true;
        }
    }
    write_pose();
    host.frame.index++;
    host.frame.elapsed_ms += dt_ms;
}

void
render_host_fail(void) {
    host.failed = true;
}

bool
render_host_close(void) {
    const bool recorded = record_stop();
    /* However few frames the image needed, the provider goes on drawing until
     * the watch has judged a whole window of it at rest. Nothing of these
     * reaches the image. */
    for (int i = host.frame.index; i < FRAME_WATCH_WARMUP + FRAME_WATCH_WINDOW; i++) {
        host.frame.index = i;
        apply_input(host.provider, i, &host.frame.input);
        render_watch_frame_begin();
        scene_shell_compose(host.frame.dt_ms); /* what the shell does before an app's frame() */
        host.provider->draw(&host.frame);
        gfx_present();
        render_watch_frame_end();
        host.frame.elapsed_ms += host.frame.dt_ms;
    }
    gfx_readback_end();
    release();

    const frame_watch_verdict_t verdict = render_watch_finish();
    free(host.console_path);
    if (host.ids != NULL) {
        const bool written = fputs("]}\n", host.ids) >= 0;
        host.failed |= fclose(host.ids) != 0 || !written;
        host.ids = NULL;
    }
    const bool posed = host.poses == NULL || fclose(host.poses) == 0;
    if (!posed) {
        fprintf(stderr, "%s: writing %s failed\n", host.provider->name, host.poses_path);
    }
    free(host.owned_poses_path);
    if (host.video_path != NULL) {
        host.video_ok = render_video_close(&host.video) && host.video_ok;
        if (!host.video_ok) {
            fprintf(stderr, "%s: writing %s failed\n", host.provider->name, host.video_path);
        }
    }
    if (host.failed || !posed || (host.video_path != NULL && !host.video_ok)) {
        drop_frame();
        return false;
    }

    FILE* out = stdout;
    if (host.out_path != NULL) {
        out = fopen(host.out_path, "wb");
        if (out == NULL) {
            fprintf(stderr, "%s: cannot write %s\n", host.provider->name, host.out_path);
            drop_frame();
            return false;
        }
    }

    render_size_t size = {0};
    recti_t box = {0, 0, host.out_w, host.out_h};
    if (host.crop) {
        box = crop_box(host.drawn, host.provider->crop_margin, host.out_w, host.out_h);
    }
    const bool ok = write_bmp(out, host.frame_buf, host.out_w, host.out_h, box, &size);
    drop_frame();
    if (out != stdout) {
        fclose(out);
        /* The shape the caller checks its own declaration against. Only for
         * a file: a render to stdout is read by a script that wants the
         * provider's own first stderr line, not this one. */
        fprintf(stderr, "RENDER %s %dx%d %ld\n", host.provider->name, size.width, size.height, size.bytes);
    }
    if (verdict.repeating > 0) {
        fprintf(stderr, "%s: %d call sites repeat frame after frame - see the FRAME_WATCH lines above\n",
                host.provider->name, verdict.repeating);
    }
    if (verdict.dropped > 0) {
        fprintf(stderr, "%s: the frame watch had no room for %lu events, so it may have missed one\n",
                host.provider->name, (unsigned long)verdict.dropped);
    }
    return ok && recorded && !host.failed && frame_watch_verdict_clean(verdict);
}

/* Selecting a provider builds the CLI; without it this file is a library. */
#ifdef RENDER_HOST_PROVIDER
extern const frame_provider_t RENDER_HOST_PROVIDER;

int
main(int argc, char** argv) {
    int exit_code;
    if (!render_host_open(&RENDER_HOST_PROVIDER, argc, argv, &exit_code)) {
        return exit_code;
    }
    input_t input = {0};
    for (int i = 0; i < host.frame.count && !host.failed; i++) {
        apply_input(host.provider, i, &input);
        render_host_step(host.frame.dt_ms, &input);
    }
    return render_host_close() ? 0 : 1;
}
#endif
