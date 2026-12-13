/* On request: what a generated frame costs on the board (render/framegen,
 * docs/render/frame/Frame-Generation.md). Each scenario's path is drawn at every
 * half-picture ladder step; at poses along it the drawn frame is warped one
 * display step on, filled and composed into the half picture, as the render
 * context does with frame generation on. The present is the drawn frame's
 * own compose. */
#include "suites.h"
#ifdef DEVICE_BUILD
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "apps/render_lab/baked_families.h"
#include "apps/render_lab/capybara_sponza/scene_capybara_sponza.h"
#include "apps/render_lab/render_lab.h"
#include "apps/render_lab/render_lab_dynres.h"
#include "apps/render_lab/render_lab_view.h"
#include "apps/render_lab/scene_baked.h"
#include "apps/render_lab/sponza_content.h"
#include "apps/render_lab/tests/render_lab_test.h"
#include "lab/lab_scene.h"
#include "lab/test/lab_perf_quarters.h"
#include "lab/test/lab_test.h"

#include "core/timing.h"
#include "esp_log.h"
#include "frame/test_frame.h"
#include "frame_profile.h"
#include "gfx/gfx.h"
#include "profile/frame_cost.h"
#include "render/context/render_context.h"
#include "render/framegen/framegen.h"
#include "render/r3d_stages.h"
#include "scene/camera/camera.h"
#include "scene/camera/lens.h"
#include "scene/director/director.h"
#include "scene/scene_anim_stages.h"
#include "scene/transform/transform.h"
#include "testkit/cleanup.h"
#include "unity.h"

static const char* TAG = "framegen";

/* How far ahead a generated frame looks: one displayed frame. */
#define FRAMEGEN_AHEAD_MS RENDER_LAB_FRAME_TARGET_MS
/* Poses timed along each path. */
#define FRAMEGEN_POSES    24
#define FRAMEGEN_PERCENT  100
/* A worst line: one mode's slowest FRAMEGEN_WORST_PERCENT of shown frames
 * (or all of them), each stage's mean over them; height is the drawn rows'
 * mean, other the frame's time no stage holds (scene, compose, present). */
#define FRAMEGEN_WORST_LINE                                                                                            \
    "framegen_worst: %s framegen=%d budget_ms=%d share=%s frames=%d generated=%d frame_us=%d height=%d "               \
    "warp=%d fill=%d cull=%d transform=%d draw=%d upscale=%d anim=%d other=%d"
#define FRAMEGEN_WORST_PERCENT 5

/* A modes line: one scenario's path played in real time in one mode, with the
 * `partial_redraw` setting in force (lab_test_enter() turns it off) and, under
 * dynamic resolution, the unscaled cost the context learned by its end. */
#define FRAMEGEN_MODES_LINE                                                                                            \
    "framegen_modes: %s framegen=%d budget_ms=%d partial_redraw=%d frames=%d drawn=%d mean_us=%d p95_us=%d "           \
    "mean_height=%d unscaled_us=%d"
/* A profile line: per pose, the target's clear alone, the warp with every
 * splat off screen (clear, reads and maths), to the drawn view itself
 * (in-order writes) and to the next view (the real scatter). */
#define FRAMEGEN_PROFILE_LINE    "framegen_profile: %s %dx%d clear_us=%d offscreen_us=%d same_view_us=%d warp_us=%d"
/* A lens shift, in picture short sides, that leaves every splat off screen. */
#define FRAMEGEN_OFFSCREEN_SHIFT 4.0F
#define FRAMEGEN_LINE                                                                                                  \
    "framegen: %s %dx%d poses=%d frame_us=%d present_us=%d warp_us=%d/%d fill_us=%d compose_us=%d holes_pct=%d.%02d"

typedef struct {
    const lab_scene_t* scene;
    const char* pack;
    const char* camera;
} framegen_scenario_t;

static const framegen_scenario_t scenarios[] = {
    {&scene_bistro, BISTRO_SCENE, BISTRO_CAMERA},
    {&scene_sponza, SPONZA_SCENE, NULL},
    /* A skinned capybara running through Sponza, its camera its own path's. */
    {&scene_capybara_sponza, SPONZA_SCENE, NULL},
};

static lab_test_t saved;
static const framegen_scenario_t* scenario;
static int ladder_step;
static framegen_target_t target;
static void release_played(void);

static void
release_fixture(void) {
    release_played();
    framegen_target_free(&target);
    lab_test_exit(&saved);
}

/* The view through the camera at `t_ms` along its path, as the scene draws it. */
static render_view_t
view_at(entity_t scene, entity_t camera, const lens_t* lens, uint32_t t_ms) {
    TEST_ASSERT_GREATER_THAN_UINT32(0, director_duration_ms(camera));
    director_seek(camera, t_ms);
    const transformf_t pose = transform_world(camera);
    return lens_view(lens, &pose, (viewport_t){GFX_WIDTH, GFX_HEIGHT, lab_perf_quarters[0].quarter});
}

typedef struct {
    int64_t frame, present, warp, warp_max, fill, compose, holes, pixels;
    int64_t clear, offscreen, same_view;
} totals_t;

/* The test's sums; static, so the deep frame draw below has the stack to itself. */
static totals_t sum;

/* The frame drawn at `t_ms` warped one display step on, filled and composed,
 * timed. Not inlined: its views are off the stack while the frame draws. */
static __attribute__((noinline)) void
time_warp(entity_t scene, entity_t camera, const lens_t* lens, uint32_t t_ms) {
    raster_t* raster = &render_context_main()->raster;

    struct {
        render_view_t now, next, away;
    }* const views = memory_alloc(sizeof *views, MEMORY_APP);

    TEST_ASSERT_NOT_NULL(views);
    views->now = view_at(scene, camera, lens, t_ms);
    views->next = view_at(scene, camera, lens, t_ms + FRAMEGEN_AHEAD_MS);
    const int64_t cleared = timing_now_us();
    memset(target.depth, 0, (size_t)target.width * (size_t)target.height * sizeof(uint16_t));
    sum.clear += timing_now_us() - cleared;
    views->away = views->next;
    render_view_set_shift(&views->away, (vec2f_t){FRAMEGEN_OFFSCREEN_SHIFT, 0.0F});
    const int64_t offscreen = timing_now_us();
    framegen_warp(raster, &views->now, &views->away, &target);
    sum.offscreen += timing_now_us() - offscreen;
    const int64_t same = timing_now_us();
    framegen_warp(raster, &views->now, &views->now, &target);
    sum.same_view += timing_now_us() - same;
    const int64_t start = timing_now_us();
    framegen_warp(raster, &views->now, &views->next, &target);
    const int64_t warped = timing_now_us();
    sum.holes += framegen_fill(raster, &target);
    const int64_t filled = timing_now_us();
    sum.fill += filled - warped;
    GFX_TARGET_STORAGE(GFX_ATTACHMENT_FURTHER) picture;
    gfx_target_of_color_depth(&picture.target, target.colour, target.depth, target.width, target.height, 0);
    TEST_ASSERT_TRUE(raster_fits_half_picture(raster)); /* every ladder step here is a half-picture one */
    const resolution_step_t half = raster_compose_size(raster);
    const bool blended = render_context_upscale_filter(render_context_main()) == UPSCALE_FILTER_SURFACE;
    raster_upscale_picture(raster, &picture.target, gfx_half_picture(), blended ? gfx_half_seams() : NULL, half.width,
                           half.height);
    sum.compose += timing_now_us() - filled;
    sum.warp += warped - start;
    sum.warp_max = warped - start > sum.warp_max ? warped - start : sum.warp_max;
    sum.pixels += (int64_t)raster->width * raster->height;
    memory_free(views);
}

/* The scenario's path as Render Lab shows it, portrait, its clip from the start. */
typedef struct {
    entity_t scene;
    entity_t camera;
    const lens_t* lens;
    uint32_t duration_ms;
} scenario_path_t;

/* The scenario's scene plays a path of its own (lab_path_t.seek), with no
 * camera clip to seek: the modes play it from its start, the cost suite skips it. */
static lab_path_t
own_path(void) {
    return scenario->scene->path != NULL ? scenario->scene->path() : (lab_path_t){0};
}

static scenario_path_t
enter_path(void) {
    lab_test_enter(&saved, &render_lab, scenario->scene->key);
    suite_set_test_cleanup(release_fixture);
    test_hold_quarter(lab_perf_quarters[0].quarter);
    scenario_path_t path = {.scene = lab_test_loaded_scene(scenario->pack)};
    TEST_ASSERT_FALSE(handle_is_none(path.scene));
    const lab_path_t own = own_path();
    if (own.seek != NULL) {
        TEST_ASSERT_TRUE(own.seek(0));
        own.play();
        path.duration_ms = own.duration_ms;
        return path;
    }
    const char* camera_name = scenario->camera == NULL ? sponza_cameras[0] : scenario->camera;
    path.camera = entity_find(path.scene, name_hash(camera_name));
    TEST_ASSERT_FALSE(handle_is_none(path.camera));
    path.lens = camera_lens(entity_find(path.scene, name_hash(camera_name)));
    TEST_ASSERT_NOT_NULL(path.lens);
    TEST_ASSERT_GREATER_THAN_UINT32(0, director_duration_ms(path.camera));
    director_seek(path.camera, 0);
    path.duration_ms = director_duration_ms(path.camera);
    TEST_ASSERT_GREATER_THAN_UINT32(FRAMEGEN_AHEAD_MS, path.duration_ms);
    return path;
}

static void
test_generated_frame_cost(void) {
    const scenario_path_t path = enter_path();
    entity_t scene = path.scene;
    const entity_t camera = path.camera;
    const lens_t* lens = path.lens;
    const uint32_t duration_ms = path.duration_ms;

    const resolution_step_t size = render_lab_ladder[ladder_step];
    const resolution_config_t pinned = resolution_config(&size, 1, 1, RENDER_LAB_BUDGET_MAX_MS * MATH_US_PER_MS);
    render_context_set_dynamic_resolution(render_context_main(), &pinned, NULL, 0);
    TEST_ASSERT_TRUE(framegen_target_alloc(&target, size.width, size.height));
    (void)lab_test_frame_dt(0, false, NULL); /* warm-up, not sampled */

    sum = (totals_t){0};
    for (int i = 0; i < FRAMEGEN_POSES; i++) {
        const uint32_t t_ms = (uint32_t)(((uint64_t)(duration_ms - FRAMEGEN_AHEAD_MS) * (uint64_t)i) / FRAMEGEN_POSES);
        TEST_ASSERT_GREATER_THAN_UINT32(0, director_duration_ms(camera));
        director_seek(camera, t_ms);
        const int64_t start = timing_now_us();
        (void)lab_test_frame_dt(0, false, NULL);
        sum.frame += timing_now_us() - start;
        sum.present += render_context_frame(render_context_main()).upscale_us;
        TEST_ASSERT_EQUAL_INT(size.width, render_context_main()->raster.width);
        TEST_ASSERT_EQUAL_INT(size.height, render_context_main()->raster.height);
        time_warp(scene, camera, lens, t_ms);
    }
    const int64_t hundredths = (sum.holes * FRAMEGEN_PERCENT * FRAMEGEN_PERCENT) / sum.pixels;
    ESP_LOGI(TAG, FRAMEGEN_LINE, scenario->scene->key, size.width, size.height, FRAMEGEN_POSES,
             (int)(sum.frame / FRAMEGEN_POSES), (int)(sum.present / FRAMEGEN_POSES), (int)(sum.warp / FRAMEGEN_POSES),
             (int)sum.warp_max, (int)(sum.fill / FRAMEGEN_POSES), (int)(sum.compose / FRAMEGEN_POSES),
             (int)(hundredths / FRAMEGEN_PERCENT), (int)(hundredths % FRAMEGEN_PERCENT));
    ESP_LOGI(TAG, FRAMEGEN_PROFILE_LINE, scenario->scene->key, size.width, size.height,
             (int)(sum.clear / FRAMEGEN_POSES), (int)(sum.offscreen / FRAMEGEN_POSES),
             (int)(sum.same_view / FRAMEGEN_POSES), (int)(sum.warp / FRAMEGEN_POSES));
    release_fixture();
    suite_clear_test_cleanup();
}

/* A mode: frame generation off or on, and render_lab.budget (0: dynamic
 * resolution off). The target frame first, then tighter ones, where frame
 * generation can buy speed rather than resolution. */
typedef struct {
    const char* name;
    bool generating;
    int budget_ms;
} framegen_mode_t;

static const framegen_mode_t modes[] = {
    {"plain", false, 0},
    {"framegen", true, 0},
    {"dynres", false, RENDER_LAB_FRAME_TARGET_MS},
    {"framegen-dynres", true, RENDER_LAB_FRAME_TARGET_MS},
    {"framegen-dynres-3q", true, RENDER_LAB_FRAME_TARGET_MS * 3 / 4},
    {"framegen-dynres-half", true, RENDER_LAB_FRAME_TARGET_MS / 2},
};

static const framegen_mode_t* mode;

/* A scenario's goals in one mode: its shown frames' mean goal and p95
 * ceiling. Pegged by hand from perf-board captures of this suite: the goal the worst
 * run's mean + 1%, the ceiling the worst run's p95 x 1.15. Capybara-in-Sponza's
 * from a 5-run capture with its Sponza bake textured. A scenario or mode with no
 * row is unpegged. */
typedef struct {
    const char* key;
    const char* mode;
    perf_budget_t budget;
} framegen_goal_t;

static const framegen_goal_t goals[] = {
    {"capybara-sponza", "plain", {50780, 70700}},
    {"capybara-sponza", "framegen", {40850, 70490}},
    {"capybara-sponza", "dynres", {43690, 55190}},
    {"capybara-sponza", "framegen-dynres", {34340, 54900}},
    {"capybara-sponza", "framegen-dynres-3q", {31380, 54890}},
    {"capybara-sponza", "framegen-dynres-half", {31220, 54880}},
};

/* The current scenario's goals in the current mode; zero when unpegged. */
static perf_budget_t
mode_goal(void) {
    for (size_t i = 0; i < sizeof goals / sizeof goals[0]; i++) {
        if (strcmp(goals[i].key, scenario->scene->key) == 0 && strcmp(goals[i].mode, mode->name) == 0) {
            return goals[i].budget;
        }
    }
    return (perf_budget_t){0};
}

/* What a played path drew: frames shown, how many were drawn rather than
 * generated, and the drawn rows summed; `carry_us` keeps the frame steps whole. */
typedef struct {
    int64_t carry_us, height_sum;
    int drawn;
    struct shown_chunk *first, *last; /* each shown frame's stages, in order */
    int count;
} played_t;

/* The stages a shown frame is split into, microseconds. */
enum { STAGE_WARP, STAGE_FILL, STAGE_CULL, STAGE_TRANSFORM, STAGE_DRAW, STAGE_UPSCALE, STAGE_ANIM, STAGES };

/* A stage times as up to this many frame cost names, summed. */
#define FRAMEGEN_STAGE_PARTS 4

static const char* const stage_names[STAGES][FRAMEGEN_STAGE_PARTS] = {
    [STAGE_WARP] = {FRAMEGEN_STAGE_WARP_NAME},
    [STAGE_FILL] = {FRAMEGEN_STAGE_FILL_NAME},
    [STAGE_CULL] = {R3D_STAGE_CULL_NAME},
    [STAGE_TRANSFORM] = {R3D_STAGE_TRANSFORM_NAME},
    [STAGE_DRAW] = {R3D_STAGE_DRAW_NAME},
    [STAGE_UPSCALE] = {R3D_STAGE_UPSCALE_NAME},
    [STAGE_ANIM] = {SCENE_ANIM_STAGE_POSE_NAME, SCENE_ANIM_STAGE_SKIN_NAME, SCENE_ANIM_STAGE_LIGHT_NAME,
                    SCENE_ANIM_STAGE_REFIT_NAME},
};

struct shown_stages {
    int32_t frame_us;
    int32_t height; /* the rows the frame was drawn at */
    bool generated;
    int32_t stage_us[STAGES];
};

/* Shown frames are kept in chunks of this many: a long path never needs one
 * large block, nor a copy to grow, beside a loaded scene. */
#define FRAMEGEN_CHUNK_FRAMES 256

struct shown_chunk {
    struct shown_chunk* next;
    int count;
    struct shown_stages frames[FRAMEGEN_CHUNK_FRAMES];
};

/* The path being played; freed by the fixture, so a failed mode leaks nothing. */
static played_t played;

static void
release_played(void) {
    while (played.first != NULL) {
        struct shown_chunk* next = played.first->next;
        free(played.first);
        played.first = next;
    }
    played = (played_t){0};
}

/* The stages the frame just shown spent, then the window cleared for the next. */
static void
take_stages(struct shown_stages* s) {
    for (int k = 0; k < STAGES; k++) {
        s->stage_us[k] = 0;
        for (int n = 0; n < FRAMEGEN_STAGE_PARTS && stage_names[k][n] != NULL; n++) {
            s->stage_us[k] += (int32_t)frame_cost_take_mean_us(stage_names[k][n], 1);
        }
    }
    frame_cost_take_clear();
}

static int
slower_first(const void* a, const void* b) {
    const int32_t x = *(const int32_t*)a;
    const int32_t y = *(const int32_t*)b;
    return (y > x) - (y < x);
}

/* One worst line over the frames slower than `above_us`, plus the first
 * `ties` frames at exactly it: `count` frames in all. */
static void
log_worst(const char* share, const played_t* p, int32_t above_us, int ties, int count) {
    int64_t frame = 0;
    int64_t height = 0;
    int generated = 0;
    int64_t stage[STAGES] = {0};
    for (const struct shown_chunk* c = p->first; c != NULL; c = c->next) {
        for (int i = 0; i < c->count; i++) {
            const struct shown_stages* s = &c->frames[i];
            if (s->frame_us < above_us || (s->frame_us == above_us && ties-- <= 0)) {
                continue;
            }
            frame += s->frame_us;
            height += s->height;
            generated += s->generated;
            for (int k = 0; k < STAGES; k++) {
                stage[k] += s->stage_us[k];
            }
        }
    }
    int64_t held = 0;
    for (int k = 0; k < STAGES; k++) {
        stage[k] /= count;
        held += stage[k];
    }
    frame /= count;
    ESP_LOGI(TAG, FRAMEGEN_WORST_LINE, scenario->scene->key, mode->generating, mode->budget_ms, share, count, generated,
             (int)frame, (int)(height / count), (int)stage[STAGE_WARP], (int)stage[STAGE_FILL], (int)stage[STAGE_CULL],
             (int)stage[STAGE_TRANSFORM], (int)stage[STAGE_DRAW], (int)stage[STAGE_UPSCALE], (int)stage[STAGE_ANIM],
             (int)(frame - held));
}

/* Every shown frame's stages, then the slowest share's. */
static void
log_worst_frames(played_t* p) {
    if (p->count == 0) {
        return;
    }
    log_worst("all", p, INT32_MIN, p->count, p->count);
    int32_t* times = malloc((size_t)p->count * sizeof(*times));
    TEST_ASSERT_NOT_NULL(times);
    int n = 0;
    for (const struct shown_chunk* c = p->first; c != NULL; c = c->next) {
        for (int i = 0; i < c->count; i++) {
            times[n++] = c->frames[i].frame_us;
        }
    }
    qsort(times, (size_t)n, sizeof(*times), slower_first);
    const int worst = (p->count * FRAMEGEN_WORST_PERCENT + 99) / 100;
    const int32_t threshold = times[worst - 1];
    int slower = 0;
    while (times[slower] > threshold) {
        slower++;
    }
    free(times);
    char share[sizeof "worst100"];
    (void)snprintf(share, sizeof share, "worst%d", FRAMEGEN_WORST_PERCENT);
    log_worst(share, p, threshold, worst - slower, worst);
}

/* One shown frame at the path's real pace: the time the last one took. */
static int64_t
shown_frame(void* ctx, int64_t dt_us) {
    played_t* p = ctx;
    const int64_t step_us = p->carry_us + dt_us;
    p->carry_us = step_us % MATH_US_PER_MS;
    const int64_t began = timing_now_us();
    (void)lab_test_frame_dt((uint32_t)(step_us / MATH_US_PER_MS), false, NULL);
    const int64_t took = timing_now_us() - began;
    const render_context_frame_t f = render_context_frame(render_context_main());
    if (dt_us == 0) { /* frame_profile_play()'s warm-up: not a sample */
        frame_cost_take_clear();
        return took;
    }
    if (p->last == NULL || p->last->count == FRAMEGEN_CHUNK_FRAMES) { /* outside `took`, which paces the path */
        struct shown_chunk* chunk = malloc(sizeof(*chunk));
        TEST_ASSERT_NOT_NULL(chunk);
        chunk->next = NULL;
        chunk->count = 0;
        *(p->last == NULL ? &p->first : &p->last->next) = chunk;
        p->last = chunk;
    }
    struct shown_stages* s = &p->last->frames[p->last->count++];
    p->count++;
    s->frame_us = (int32_t)took;
    s->height = f.height;
    s->generated = f.generated;
    take_stages(s);
    if (!f.generated) {
        p->drawn++;
        p->height_sum += f.height;
    }
    return took;
}

/* The path played once in real time in the current mode, as a viewer sees it. */
static __attribute__((noinline)) void
report_mode(const frame_profile_t* p) {
    TEST_ASSERT_GREATER_THAN_INT(0, played.drawn);
    TEST_ASSERT_EQUAL_INT(p->frames, played.count);
    ESP_LOGI(TAG, FRAMEGEN_MODES_LINE, scenario->scene->key, mode->generating, mode->budget_ms,
             raster_settings(&render_context_main()->raster).partial_redraw, p->frames, played.drawn,
             (int)p->frame_us.avg, (int)p->frame_us.p95, (int)(played.height_sum / played.drawn),
             (int)render_context_frame(render_context_main()).unscaled_us);
    log_worst_frames(&played);
    char row[LAB_PERF_ROW_NAME_SIZE];
    const int length = snprintf(row, sizeof row, "framegen %s %s", scenario->scene->key, mode->name);
    TEST_ASSERT_TRUE(length > 0 && (size_t)length < sizeof row);
    const perf_budget_t goal = mode_goal();
    lab_perf_named_budget(row, p->frame_us.avg, p->frame_us.p95, &goal, true);
}

/* The path returned by enter_path() is only needed before playback. */
static __attribute__((noinline)) frame_profile_scenario_t*
mode_playback(void) {
    const scenario_path_t path = enter_path();
    frame_profile_scenario_t* playback = suite_test_calloc(1, sizeof(*playback));
    *playback = (frame_profile_scenario_t){scenario->scene->key, (int64_t)path.duration_ms * MATH_US_PER_MS};
    return playback;
}

static void
test_mode(void) {
    frame_profile_scenario_t* playback = mode_playback();
    TEST_ASSERT_TRUE(render_lab_framegen_set_on(mode->generating));
    TEST_ASSERT_TRUE(render_lab_budget_set_ms(mode->budget_ms));
    (void)lab_test_frame_dt(0, false, NULL); /* warm-up, not counted */
    frame_cost_take_clear();                 /* each frame's stages, from this path alone */
    frame_profile_t* const profile = memory_alloc(sizeof *profile, MEMORY_APP);
    TEST_ASSERT_NOT_NULL(profile);
    *profile = frame_profile_play(playback, shown_frame, &played, NULL);
    report_mode(profile);
    memory_free(profile);
    TEST_ASSERT_TRUE(render_lab_framegen_set_on(false));
    TEST_ASSERT_TRUE(render_lab_budget_set_ms(0));
    release_fixture();
    suite_clear_test_cleanup();
}
#endif

/* Every scenario at every half-picture ladder step, portrait. */
#ifdef DEVICE_BUILD
void
run_framegen_perf_suite(void) {
    for (size_t i = 0; i < sizeof scenarios / sizeof scenarios[0]; i++) {
        scenario = &scenarios[i];
        const bool camera_path = own_path().seek == NULL;
        for (ladder_step = 0; camera_path && ladder_step < RENDER_LAB_LADDER_STEPS; ladder_step++) {
            if (render_lab_ladder[ladder_step].width * 2 == GFX_WIDTH) {
                RUN_TEST_CASE(test_generated_frame_cost, scenario->scene->key, render_lab_test_step_name(ladder_step));
            }
        }
    }
}
#endif

SUITE_DEVICE_ONLY_ON_REQUEST(run_framegen_perf_suite, "measures device frame generation");

/* On request: each scenario's path in real time in every mode, portrait. */
#ifdef DEVICE_BUILD
void
run_framegen_modes_suite(void) {
    for (size_t i = 0; i < sizeof scenarios / sizeof scenarios[0]; i++) {
        scenario = &scenarios[i];
        for (size_t m = 0; m < sizeof modes / sizeof modes[0]; m++) {
            mode = &modes[m];
            RUN_TEST_CASE(test_mode, scenario->scene->key, mode->name);
        }
    }
}
#endif

SUITE_DEVICE_ONLY_ON_REQUEST(run_framegen_modes_suite, "measures device frame generation");
