#include "lab/lab.h"

#include <assert.h>
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "app/app_arena.h"
#include "build/build_variant.h"
#include "display/display.h"
#include "esp_log.h"
#include "gfx/gfx.h"
#include "image/pixel/rgb565.h"
#include "lab/ui/lab_hud_screen.h"
#include "lab/ui/lab_menu_screen.h"
#include "math/linear/quatf.h"
#include "math/scalar/units.h"
#include "render/r3d_lit_mesh.h"
#include "scene/animator/animator.h"
#include "scene/camera/camera.h"
#include "scene/director/director.h"
#include "scene/entity/entity.h"
#include "scene/scene.h"
#include "scene/scene_shell.h"
#include "scene/transform/transform.h"
#include "ui/ui.h"

/* How long a scene's name stays on screen after the scene is entered. The
 * BOOT menu shows the name at any time, so the HUD does not keep it. */
#define SCENE_TITLE_MS      2000
#define SCENE_TITLE_FADE_MS 500
#define TITLE_OPAQUE        255

/* On-screen framerate, since the shell's report_fps() reaches only the
 * serial console. Windowed on the dt_ms lab_frame() is handed. */
#define FPS_WINDOW_MS       500

/* The longest scene list a menu frame holds: the static lists below. */
#define LAB_SCENES_MAX      64

/* "my pose <ms>": the words before the number. */
#define POSE_WORD           "pose "
#define SCENE_WORD          "scene "
#define DRAG_WORD           "drag"

/* What a long press flashes in the HUD, and what it shows while it is coming. */
static const char HOME_TITLE[] = "Home";
static const char HOLD_TITLE[] = "Hold: home";

/* What a drag does, in the order PWR steps through; a scene starts at the first. */
static const struct {
    const char* name;
    orbit_motion_touch_action_t action;
    lab_view_tunable_t strong; /* the factor the HUD names */
} drag_modes[] = {
    {"Turn", ORBIT_MOTION_TOUCH_TURN, LAB_VIEW_TURN_STRONG},
    {"Pan", ORBIT_MOTION_TOUCH_PAN, LAB_VIEW_PAN_STRONG},
    {"Zoom", ORBIT_MOTION_TOUCH_ZOOM, LAB_VIEW_ZOOM_STRONG},
};

#define DRAG_MODE_COUNT ((int)(sizeof drag_modes / sizeof drag_modes[0]))

void
lab_register(lab_t* lab) {
    size_t i = 0;
    for (; lab->console_word[i] != '\0' && i + 1 < sizeof lab->reply_tag; i++) {
        lab->reply_tag[i] = (char)toupper((unsigned char)lab->console_word[i]);
    }
    assert(lab->console_word[i] == '\0');
    lab->reply_tag[i] = '\0';
}

bool
lab_menu_open(const lab_t* lab) {
    return lab->state.menu_open;
}

const char*
lab_reply_tag(const lab_t* lab) {
    return lab->reply_tag;
}

const lab_scene_t*
lab_current(const lab_t* lab) {
    return lab->scenes[lab->state.scene];
}

int
lab_scene_index(const lab_t* lab, const char* key) {
    for (int i = 0; i < lab->scene_count; i++) {
        if (strcmp(lab->scenes[i]->key, key) == 0) {
            return i;
        }
    }
    return -1;
}

/* NULL is the first scene. A key no scene has is the caller's mistake, never
 * a quiet swap: it asserts, and a build without asserts shows the first. */
static int
start_scene(const lab_t* lab) {
    if (lab->start_key == NULL) {
        return 0;
    }
    int index = lab_scene_index(lab, lab->start_key);
    assert(index >= 0 && "start_key names no scene");
    return index < 0 ? 0 : index;
}

static uint8_t
scene_title_alpha(const lab_t* lab) {
    if (lab->state.title_ms >= SCENE_TITLE_FADE_MS) {
        return TITLE_OPAQUE;
    }
    return (uint8_t)(lab->state.title_ms * TITLE_OPAQUE / SCENE_TITLE_FADE_MS);
}

/* Lets a scene the finger paused go on. */
static void resume_scene(lab_t* lab);

static void
enter_scene(lab_t* lab) {
    orbit_motion_touch_init(&lab->state.touch);
    lab->state.drag = 0;
    lab->state.strong = false;
    lab->state.title = lab_current(lab)->name;
    lab->state.scene_mark = app_arena_mark();
    lab_current(lab)->enter(lab_current(lab));
    if (lab->hooks.scene_settle != NULL) {
        lab->hooks.scene_settle();
    }
    lab->state.title_ms = SCENE_TITLE_MS;
}

/* Everything the scene took (its scene, the render context's scratch, its
 * clip list) goes back by rewinding the arena after its exit(). */
static void
exit_scene(lab_t* lab) {
    resume_scene(lab);
    if (lab->hooks.scene_leaving != NULL) {
        lab->hooks.scene_leaving();
    }
    lab_current(lab)->exit();
    app_arena_rewind(lab->state.scene_mark);
}

typedef struct {
    gfx_layout_t layout;
    bool clear_on_send;
} layout_choice_t;

static const layout_choice_t layout_choices[LAB_LAYOUT_COUNT] = {
    [LAB_LAYOUT_FULL] = {GFX_LAYOUT_FULL_FB, false},
    [LAB_LAYOUT_DOUBLE] = {GFX_LAYOUT_DOUBLE_FB, false},
    [LAB_LAYOUT_DOUBLE_CLEAR] = {GFX_LAYOUT_DOUBLE_FB, true},
};

static void
enter_layout(const lab_t* lab) {
    const layout_choice_t* chosen = &layout_choices[lab_view_layout(lab->view)];
    const gfx_mode_request_t mode_request = {
        .layout = chosen->layout,
        .interlace_x = false,
        .interlace_y = false,
        .clear_on_send = chosen->clear_on_send,
        .clear_colour = RGB565BE(UI_BACKGROUND),
    };
    (void)gfx_mode_enter(&mode_request);
    gfx_request_full_redraw();
}

/* Always on the scene view, menu closed, with a fresh orientation baseline,
 * so a rotation while another app showed does not read as a change on the
 * first frame back. */
void
lab_enter(lab_t* lab) {
    assert(lab->scene_count <= LAB_SCENES_MAX);
    /* Whatever showed before the lab counts as UI still to take off. */
    lab->state = (lab_state_t){.scene = start_scene(lab), .requested = -1, .ui_shown = true};
    enter_layout(lab);
    enter_scene(lab);
    lab->state.layout_gen = ui_layout_generation();
}

/* The new scene clears the full framebuffer, so the composed half picture
 * is discarded first. */
static void
switch_to_scene(lab_t* lab, int index) {
    exit_scene(lab);
    lab->state.scene = index;
    lab->start_key = lab_current(lab)->key;
    gfx_mode_exit();
    enter_layout(lab);
    ui_invalidate();
    enter_scene(lab);
}

/* Scene families in the order their first scene appears. */
static int
family_names(const lab_t* lab, const char* names[LAB_SCENES_MAX]) {
    int count = 0;
    for (int i = 0; i < lab->scene_count; i++) {
        assert(lab->scenes[i]->family != NULL);
        int seen = 0;
        while (seen < count && strcmp(names[seen], lab->scenes[i]->family) != 0) {
            seen++;
        }
        if (seen == count) {
            names[count++] = lab->scenes[i]->family;
        }
    }
    return count;
}

/* The family's scenes: their variant names, the index of the showing one (-1 if another family shows). */
static int
family_variants(const lab_t* lab, const char* family, const char* variants[LAB_SCENES_MAX], int* selected) {
    int count = 0;
    *selected = -1;
    for (int i = 0; i < lab->scene_count; i++) {
        if (strcmp(lab->scenes[i]->family, family) == 0) {
            if (i == lab->state.scene) {
                *selected = count;
            }
            variants[count++] = lab->scenes[i]->variant;
        }
    }
    for (int i = 0; count > 1 && i < count; i++) {
        assert(variants[i] != NULL);
    }
    return count;
}

/* Switches to the family's index-th scene at the next frame. */
static void
request_variant(lab_t* lab, const char* family, int index) {
    int count = 0;
    for (int i = 0; i < lab->scene_count; i++) {
        if (strcmp(lab->scenes[i]->family, family) == 0 && count++ == index) {
            lab->state.requested = i;
            return;
        }
    }
}

/* A release draws only the scene title, so its HUD is gone once the title has faded. */
static bool
hud_showing(const lab_t* lab) {
    return lab->show_hud && (BUILD_VARIANT_DEVELOPMENT_OR_HOST || lab->state.title_ms > 0);
}

/* Ends the frame's UI over the scene: over a picture in the full framebuffer
 * it puts the picture back under what of the UI changed and keeps it, so the
 * scene composes only what changed; over any other it paints over what is
 * there. */
static void
end_scene_ui(void) {
    recti_t composed;
    if (!scene_shell_backdrop_ready(&composed)) {
        ui_end(UI_NO_BACKGROUND);
        return;
    }
    (void)ui_end_over_places(scene_shell_backdrop, &composed, recti_is_empty(composed) ? 0 : 1);
    scene_shell_keep_picture();
}

/* The scene changes underneath every frame, so the HUD has no opaque window. */
static void
draw_hud(const lab_t* lab, const input_t* input) {
    ui_begin(input);
    const lab_hud_screen_state_t state = {
        .scene_title = lab->state.title,
        .scene_title_alpha = scene_title_alpha(lab),
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
        .fps_value = lab->state.fps,
        .status = lab_current(lab)->status != NULL ? lab_current(lab)->status() : NULL,
#endif
    };
    lab_hud_screen_draw(&state);
    end_scene_ui();
}

/* A frame that shows no UI: an empty one takes the last frame's off the
 * picture, and later frames leave the UI alone. A status strip repaints over
 * the picture an empty one puts back, so with one every frame runs it. */
static void
clear_scene_ui(bool ui_shown, const input_t* input) {
    if (ui_shown || ui_top_inset() > 0) {
        ui_begin(input);
        end_scene_ui();
    } else {
        scene_shell_keep_picture();
    }
}

/* Its lists are static: the menu draws on the main task alone, whose stack
 * the scene list would otherwise grow with every scene. */
static void
draw_menu(lab_t* lab, const input_t* input) {
    ui_begin(input);
    static const char* families[LAB_SCENES_MAX];
    const int family_count = family_names(lab, families);
    int family = 0;
    while (strcmp(families[family], lab_current(lab)->family) != 0) {
        family++;
    }
    static const char* variants[LAB_SCENES_MAX];
    int variant = 0;
    const int variant_count = family_variants(lab, families[family], variants, &variant);
    const lab_menu_screen_state_t state = {
        .families = families,
        .family_count = family_count,
        .family = family,
        .variants = variants,
        .variant_count = variant_count,
        .variant = variant,
        .settings = lab->hooks.settings,
        .showing = lab_current(lab),
    };
    const lab_menu_screen_result_t result = lab_menu_screen_draw(&state);
    if (result.family_picked >= 0 && result.family_picked != family) {
        request_variant(lab, families[result.family_picked], 0);
    }
    if (result.variant_picked >= 0 && result.variant_picked != variant) {
        request_variant(lab, families[family], result.variant_picked);
    }
    ui_end(UI_BACKGROUND);
}

static void
update_scene_title(lab_t* lab, uint32_t dt_ms) {
    if (lab->state.title_ms == 0) {
        return;
    }
    lab->state.title_ms = lab->state.title_ms > dt_ms ? lab->state.title_ms - dt_ms : 0;
    if (lab->state.title_ms == 0) {
        gfx_request_full_redraw();
    }
}

static void
update_fps(lab_state_t* s, uint32_t dt_ms) {
    s->fps_frames++;
    s->fps_window_ms += dt_ms;
    if (s->fps_window_ms >= FPS_WINDOW_MS) {
        s->fps = (float)s->fps_frames * (float)MATH_MS_PER_S / (float)s->fps_window_ms;
        s->fps_frames = 0;
        s->fps_window_ms = 0;
    }
}

static void
toggle_menu(lab_t* lab) {
    lab->state.menu_open = !lab->state.menu_open;
    orbit_motion_touch_init(&lab->state.touch);
    scene_set_paused(lab->state.menu_open);
    gfx_request_full_redraw();
    if (lab->state.menu_open) {
        ui_invalidate();
    }
}

/* The fps counts the scene view's frames only, never the menu's. */
void
lab_frame(lab_t* lab, uint32_t dt_ms, const input_t* input) {
    if (lab->state.requested >= 0) {
        if (lab->state.requested != lab->state.scene) {
            switch_to_scene(lab, lab->state.requested);
        }
        lab->state.requested = -1;
    }
    if (input->boot.pressed) {
        toggle_menu(lab);
    }
    const uint32_t layout_gen = ui_layout_generation();
    if (layout_gen != lab->state.layout_gen) {
        lab->state.layout_gen = layout_gen;
        gfx_request_full_redraw();
    }
    if (lab->state.menu_open) {
        draw_menu(lab, input);
        lab->state.ui_shown = true;
        return;
    }
    if (BUILD_VARIANT_DEVELOPMENT_OR_HOST) {
        update_fps(&lab->state, dt_ms);
    }
    const bool hud = hud_showing(lab);
    update_scene_title(lab, dt_ms);
    if (lab->hooks.frame_begin != NULL) {
        lab->hooks.frame_begin(lab_current(lab));
    }
    lab_current(lab)->frame(dt_ms);
    if (lab->hooks.scene_settle != NULL) {
        lab->hooks.scene_settle();
    }
    if (hud) {
        draw_hud(lab, input);
    } else {
        clear_scene_ui(lab->state.ui_shown, input);
    }
    lab->state.ui_shown = hud;
}

void
lab_exit(lab_t* lab) {
    exit_scene(lab);
    gfx_mode_exit();
}

/* The showing scene's path, with no scene when it has none or has not loaded. */
static lab_path_t
shown_path(const lab_t* lab) {
    const lab_scene_t* scene = lab_current(lab);
    lab_path_t path = scene->path == NULL ? (lab_path_t){.scene = ENTITY_NONE, .entity = ENTITY_NONE} : scene->path();
    path.director = path.seek == NULL && path.clip == NULL ? camera_director(path.entity) : ENTITY_NONE;
    return path;
}

/* The path's clip, -1 when the scene has none or lacks the clip it names. */
static int
path_clip(const lab_path_t* path) {
    if (handle_is_none(path->scene) || path->clip == NULL) {
        return handle_is_none(path->scene) ? -1 : animator_current_clip(path->entity);
    }
    for (int clip = 0; clip < animator_clip_count(path->entity); clip++) {
        if (strcmp(animator_clip_name(path->entity, clip), path->clip) == 0) {
            return clip;
        }
    }
    return -1;
}

static uint32_t
path_duration_ms(const lab_path_t* path) {
    if (path->seek != NULL) {
        return path->duration_ms;
    }
    if (!handle_is_none(path->director)) {
        return director_duration_ms(path->director);
    }
    const int clip = path_clip(path);
    return clip < 0 ? 0 : animator_clip_duration_ms(path->entity, clip);
}

uint32_t
lab_path_duration_ms(const lab_t* lab) {
    const lab_path_t path = shown_path(lab);
    return path_duration_ms(&path);
}

static bool
seek_path(const lab_path_t* path, uint32_t t_ms, uint32_t duration_ms) {
    if (duration_ms == 0) {
        return false;
    }
    if (path->seek != NULL) {
        assert(path->play != NULL);
        return path->seek(t_ms % duration_ms);
    }
    if (!handle_is_none(path->director)) {
        director_seek(path->director, t_ms);
        director_pause(path->director);
        return true;
    }
    const int clip = path_clip(path);
    if (clip != animator_current_clip(path->entity) && !animator_play(path->entity, clip, 0)) {
        return false;
    }
    return animator_seek(path->entity, ANIMATOR_CURRENT, t_ms % duration_ms)
           && animator_set_paused(path->entity, ANIMATOR_CURRENT, true);
}

bool
lab_seek_path(lab_t* lab, uint32_t t_ms) {
    resume_scene(lab);
    const lab_path_t path = shown_path(lab);
    return seek_path(&path, t_ms, path_duration_ms(&path));
}

static void
play_path(const lab_path_t* path) {
    if (path->seek != NULL) {
        path->play();
    } else if (!handle_is_none(path->director)) {
        director_play(path->director);
    } else {
        (void)animator_set_paused(path->entity, ANIMATOR_CURRENT, false);
    }
}

void
lab_play_path(lab_t* lab) {
    resume_scene(lab);
    const lab_path_t path = shown_path(lab);
    play_path(&path);
}

__attribute__((noinline)) bool
lab_path_ended(const lab_t* lab) {
    const lab_path_t path = shown_path(lab);
    return path.duration_ms > 0 && path.at_ms >= path.duration_ms;
}

/* The showing scene's fitted orbit, or NULL. */
static lab_orbit_t*
fitted_orbit(const lab_t* lab) {
    const lab_scene_t* scene = lab_current(lab);
    return scene->orbit == NULL ? NULL : scene->orbit();
}

/* Puts path_orbit round what the showing path gives to orbit, from where the
 * camera stands. False when it gives nothing or the camera cannot orbit. Out
 * of line, as every path copy on the frame loop: gone before the scene runs. */
static __attribute__((noinline)) bool
take_path_camera(lab_t* lab) {
    lab_state_t* s = &lab->state;
    const entity_t camera = camera_active();
    const lab_path_orbit_t* around = shown_path(lab).orbit;
    if (around == NULL || handle_is_none(camera)) {
        return false;
    }
    s->track = transform_local(camera);
    const vec3f_t ahead = vec3f_scale(quatf_rotate(s->track.rotation, vec3f_unit_z()), around->ahead);
    const vec3f_t focus = around->ahead > 0.0F ? vec3f_add(s->track.position, ahead) : around->target;
    return lab_orbit_take(&s->path_orbit, camera, focus, &around->reach, around->room);
}

/* The box `camera`'s scene fills, in the space its orbit moves in. */
static box3f_t
scene_box_round(entity_t camera) {
    const box3f_t world = scene_bounds_no_backdrop(camera);
    if (box3f_is_empty(world)) {
        return world;
    }
    const transformf_t parent = transform_world(entity_parent(camera));
    const transformf_t origin = transformf_identity();
    const transformf_t in_parent = transformf_relative(&parent, &origin);
    const mat4f_t model = transformf_compute_matrix(&in_parent);
    return r3d_box_placed(world, &model);
}

/* Pauses the scene for the finger; does nothing where it has no camera to
 * steer. Out of line, its transforms gone before the scene draws. */
static __attribute__((noinline)) void
pause_scene(lab_t* lab, lab_orbit_t* fitted) {
    if (fitted == NULL && !take_path_camera(lab)) {
        return;
    }
    lab_orbit_t* orbit = fitted != NULL ? fitted : &lab->state.path_orbit;
    lab_orbit_set_scene(orbit, scene_box_round(orbit->camera));
    lab->state.finger_paused = true;
    scene_hold_time(true);
}

/* Lets a scene the finger paused go on from that moment, a path's camera back
 * on its track; does nothing to one it has not. */
static __attribute__((noinline)) void
resume_scene(lab_t* lab) {
    lab_state_t* s = &lab->state;
    if (!s->finger_paused) {
        return;
    }
    s->finger_paused = false;
    scene_hold_time(false);
    if (!handle_is_none(s->path_orbit.camera)) {
        transform_set_local(s->path_orbit.camera, s->track);
        camera_cut(s->path_orbit.camera);
        s->path_orbit = (lab_orbit_t){0};
    }
}

static void
flash(lab_t* lab, const char* title) {
    lab->state.title = title;
    lab->state.title_ms = SCENE_TITLE_MS;
}

/* Out of line: a path copy, gone before the scene runs. */
static __attribute__((noinline)) bool
finger_steers(const lab_t* lab) {
    return !lab->state.menu_open && (fitted_orbit(lab) != NULL || shown_path(lab).orbit != NULL)
           && !handle_is_none(camera_active());
}

/* Whether a press landing now may go home: the scene is paused or over, or a
 * fitted camera stands elsewhere, as when a touch stopped it on its way. */
static bool
offers_home(const lab_t* lab) {
    const lab_orbit_t* fitted = fitted_orbit(lab);
    const bool away = fitted != NULL && !orbit_motion_at_home(&fitted->motion);
    return finger_steers(lab) && (lab->state.finger_paused || away || lab_path_ended(lab));
}

/* The long press in the HUD: coming, come, or let go of. */
static void
show_home(lab_t* lab, bool gone) {
    lab_state_t* s = &lab->state;
    if (gone) {
        flash(lab, HOME_TITLE);
    } else if (s->touch.home_coming) {
        flash(lab, HOLD_TITLE);
    } else if (s->title == HOLD_TITLE && s->title_ms > 0) {
        s->title_ms = 1; /* over with the next frame, which clears it off the picture */
    }
}

/* "Pan", or "Pan x4" when strong. */
static void
flash_mode(lab_t* lab) {
    lab_state_t* s = &lab->state;
    const char* name = drag_modes[s->drag].name;
    const int factor = (int)lab_view_strong(lab->view, drag_modes[s->drag].strong);
    if (snprintf(s->mode_title, sizeof s->mode_title, s->strong ? "%s x%d" : "%s", name, factor) < 0) {
        s->mode_title[0] = '\0';
    }
    flash(lab, s->mode_title);
}

static void
next_drag(lab_t* lab) {
    if (!finger_steers(lab)) {
        return;
    }
    lab_state_t* s = &lab->state;
    lab_orbit_t* fitted = fitted_orbit(lab);
    orbit_motion_t* m = fitted != NULL ? &fitted->motion : &s->path_orbit.motion;
    if (!m->resetting) {
        m->velocity = (orbit_motion_state_t){0};
        m->travel_velocity = vec3f_zero();
    }
    s->drag = (s->drag + 1) % DRAG_MODE_COUNT;
    flash_mode(lab);
}

static void
set_strong(lab_t* lab, bool strong) {
    if (finger_steers(lab)) {
        lab->state.strong = strong;
        flash_mode(lab);
    }
}

static orbit_motion_touch_drag_t
drag_now(const lab_t* lab) {
    const orbit_motion_touch_action_t action = drag_modes[lab->state.drag].action;
    if (!lab->state.strong) {
        return (orbit_motion_touch_drag_t){action, 1.0F, 1.0F, 1.0F, 0};
    }
    return (orbit_motion_touch_drag_t){action, lab_view_strong(lab->view, LAB_VIEW_TURN_STRONG),
                                       lab_view_strong(lab->view, LAB_VIEW_PAN_STRONG),
                                       lab_view_strong(lab->view, LAB_VIEW_ZOOM_STRONG), 0};
}

static bool
steer_path(lab_t* lab, uint32_t dt_ms, const orbit_motion_input_t* steering) {
    lab_orbit_t* path = &lab->state.path_orbit;
    const orbit_motion_t* m = &path->motion;
    const bool returning = m->resetting || steering->reset;
    if (lab->state.finger_paused && (!steering->reset || !vec3f_equal(m->target, m->home_target))) {
        lab_orbit_steer(path, dt_ms, steering, 0);
    }
    if (returning && !steering->held && !m->resetting) {
        resume_scene(lab);
        return lab_path_ended(lab);
    }
    return false;
}

/* The finger on the showing scene. A drag or a zoom pauses it on the frame
 * shown and moves its camera about the fitted orbit's subject or the path's
 * (lab_path_orbit_t); a double tap changes how strongly; a long press lets it
 * go on, and does nothing while it plays. A scene with neither orbit is left
 * alone, as is one whose camera the app has taken. True when the long press
 * asks for an ended path again. Out of line, its frame gone before the path
 * runs again or the scene updates. */
static __attribute__((noinline)) bool
steer_scene(lab_t* lab, uint32_t dt_ms, const input_t* input) {
    if (lab->hooks.camera_taken != NULL && lab->hooks.camera_taken()) {
        orbit_motion_touch_init(&lab->state.touch);
        return false;
    }
    lab_state_t* s = &lab->state;
    if (input->power.pressed && !input->boot.pressed) {
        next_drag(lab);
    }
    const viewport_t panel = {GFX_WIDTH, GFX_HEIGHT, display_quarter_now()};
    orbit_motion_touch_drag_t drag = drag_now(lab);
    if (input->pressed && offers_home(lab)) {
        drag.home_ms = lab_view_home_ms(lab->view);
    }
    const orbit_motion_input_t steering =
        orbit_motion_touch_step(&s->touch, input, dt_ms, panel, shell_home_edge(), &drag);
    if (s->touch.double_tapped) {
        set_strong(lab, !s->strong);
    }
    show_home(lab, steering.reset && finger_steers(lab));
    lab_orbit_t* fitted = fitted_orbit(lab);
    const bool moved = steering.yaw_turn != 0.0F || steering.pitch_turn != 0.0F || steering.zoom_turn != 0.0F
                       || !vec3f_equal(steering.travel, vec3f_zero());
    if (moved && !s->finger_paused) {
        pause_scene(lab, fitted);
    }
    s->path_orbit.pace =
        (lab_orbit_pace_t){lab_view_pace(lab->view, LAB_VIEW_PAN), lab_view_pace(lab->view, LAB_VIEW_ZOOM)};
    if (fitted == NULL) {
        return steer_path(lab, dt_ms, &steering);
    }
    if (steering.reset) {
        resume_scene(lab);
    }
    lab_orbit_steer(fitted, dt_ms, &steering, s->finger_paused ? 0 : lab_view_orbit_ms(lab->view));
    return steering.reset && lab_path_ended(lab);
}

/* The finger, then the scene's own update() unless the finger has paused it,
 * overlapped with the send of the frame drawn last pass, then the app's hook,
 * last so it wins over a scene that places its own camera. A switch or the
 * menu takes effect in lab_frame(), after this, so a scene must cope with a
 * frame() that has no matching update(). */
void
lab_update(lab_t* lab, uint32_t dt_ms, const input_t* input) {
    if (!lab->state.menu_open) {
        if (steer_scene(lab, dt_ms, input)) {
            (void)lab_seek_path(lab, 0);
            lab_play_path(lab);
        }
        const lab_scene_t* scene = lab_current(lab);
        if (scene->update != NULL && !lab->state.finger_paused) {
            scene->update(dt_ms);
        }
    }
    if (lab->hooks.update_end != NULL) {
        lab->hooks.update_end(dt_ms);
    }
}

/* "pose <ms> | play": the reply to the words after "pose ". */
static __attribute__((noinline)) void
pose_console(lab_t* lab, const char* rest) {
    const char* tag = lab->reply_tag;
    char* end;
    const unsigned long t_ms = strtoul(rest, &end, 10);
    if (lab_path_duration_ms(lab) == 0) {
        (void)printf("%s_ERR scene %s has no path\n", tag, lab_current(lab)->key);
    } else if (strcmp(rest, "play") == 0) {
        lab_play_path(lab);
        (void)printf("%s pose=play\n%s_END\n", tag, tag);
    } else if (!isdigit((unsigned char)rest[0]) || *end != '\0' || t_ms > UINT32_MAX
               || !lab_seek_path(lab, (uint32_t)t_ms)) {
        (void)printf("%s_ERR usage: %s pose <ms> | %s pose play\n", tag, lab->console_word, lab->console_word);
    } else {
        (void)printf("%s pose=%lu\n%s_END\n", tag, t_ms, tag);
    }
    (void)fflush(stdout);
}

static void
list_scenes(const lab_t* lab) {
    for (int i = 0; i < lab->scene_count; i++) {
        (void)printf("%s scene=%s name=%s current=%d\n", lab->reply_tag, lab->scenes[i]->key, lab->scenes[i]->name,
                     i == lab->state.scene);
    }
    (void)printf("%s_END\n", lab->reply_tag);
    (void)fflush(stdout);
}

static void
request_scene(lab_t* lab, const char* key) {
    const int index = lab_scene_index(lab, key);
    if (index < 0) {
        (void)printf("%s_ERR unknown scene '%s'; `%s scenes` lists them\n", lab->reply_tag, key, lab->console_word);
    } else {
        lab->state.requested = index;
        (void)printf("%s scene=%s\n%s_END\n", lab->reply_tag, lab->scenes[index]->key, lab->reply_tag);
    }
    (void)fflush(stdout);
}

static __attribute__((noinline)) bool
drag_console(lab_t* lab, const char* args) {
    if (strcmp(args, DRAG_WORD " toggle") == 0) {
        next_drag(lab);
    } else if (strcmp(args, DRAG_WORD " strong") == 0 || strcmp(args, DRAG_WORD " normal") == 0) {
        set_strong(lab, strcmp(args, DRAG_WORD " strong") == 0);
    } else if (strcmp(args, DRAG_WORD) != 0) {
        return false;
    }
    (void)printf("%s drag=%s intensity=%s\n%s_END\n", lab->reply_tag, drag_modes[lab->state.drag].name,
                 lab->state.strong ? "strong" : "normal", lab->reply_tag);
    (void)fflush(stdout);
    return true;
}

/* "eye": where the drawn camera stands in the world and the way it looks. */
static __attribute__((noinline)) void
eye_console(const lab_t* lab) {
    const entity_t camera = camera_active();
    if (handle_is_none(camera)) {
        (void)printf("%s_ERR no camera is drawn\n", lab->reply_tag);
    } else {
        const transformf_t pose = transform_world(camera);
        const vec3f_t ahead = quatf_rotate(pose.rotation, vec3f_unit_z());
        (void)printf("%s eye=%.3f,%.3f,%.3f ahead=%.4f,%.4f,%.4f\n%s_END\n", lab->reply_tag, (double)pose.position.x,
                     (double)pose.position.y, (double)pose.position.z, (double)ahead.x, (double)ahead.y,
                     (double)ahead.z, lab->reply_tag);
    }
    (void)fflush(stdout);
}

bool
lab_console(lab_t* lab, const char* args) {
    if (strcmp(args, "scenes") == 0) {
        list_scenes(lab);
        return true;
    }
    if (strcmp(args, "eye") == 0) {
        eye_console(lab);
        return true;
    }
    if (strncmp(args, SCENE_WORD, sizeof SCENE_WORD - 1) == 0) {
        request_scene(lab, args + sizeof SCENE_WORD - 1);
        return true;
    }
    if (strncmp(args, POSE_WORD, sizeof POSE_WORD - 1) == 0) {
        pose_console(lab, args + sizeof POSE_WORD - 1);
        return true;
    }
    if (drag_console(lab, args) || (lab->hooks.console != NULL && lab->hooks.console(args))) {
        return true;
    }
    const lab_scene_t* scene = lab_current(lab);
    return scene->console != NULL && scene->console(args, console_reply_stdio);
}

void
lab_scene_fail(const char* tag, char* failure, size_t size, const char* what) {
    ESP_LOGE(tag, "%s; the scene stays blank", what);
    if (snprintf(failure, size, "%s", what) < 0) {
        failure[0] = '\0';
    }
}

/* Its own frame, so the reason is not on the stack while the scene loads. */
static __attribute__((noinline)) void
fail_load(const char* tag, char* failure, size_t size, entity_t root, const char* label) {
    scene_failure_t why = {.status = SCENE_ERR_FULL}; /* what scene_load() leaves when it returns no root */
    (void)scene_failure(root, &why);
    scene_release(root);
    const bool missing = why.asset == ASSET_ERR_NOT_FOUND || why.asset == ASSET_ERR_NO_PACK;
    char what[LAB_STATUS_LEN];
    if (snprintf(what, sizeof what, missing ? "no %s pack: flash it" : "%s did not load", label) < 0) {
        what[0] = '\0';
    }
    lab_scene_fail(tag, failure, size, what);
}

entity_t
lab_scene_load(const char* tag, char* failure, size_t size, const char* id, const char* label) {
    const entity_t root = scene_load(id);
    if (scene_state(root) == PENDING_READY) {
        return root;
    }
    fail_load(tag, failure, size, root, label);
    return ENTITY_NONE;
}

void*
lab_scene_take(size_t bytes) {
    return app_arena_take(bytes, _Alignof(max_align_t));
}

/* The longest copy name a lab_scene_copies() format makes, with its terminator. */
#define LAB_COPY_NAME_SIZE 16

/* The copy `scene` names `format` with `index`, or ENTITY_NONE. */
static entity_t
find_copy(entity_t scene, const char* format, int index) {
    char name[LAB_COPY_NAME_SIZE];
    const int length = snprintf(name, sizeof name, format, index);
    return length > 0 && (size_t)length < sizeof name ? entity_find(scene, name_hash(name)) : ENTITY_NONE;
}

entity_t*
lab_scene_copies(entity_t scene, const char* format, int* count) {
    assert(strchr(format, '%') != NULL); /* the copy's number */
    *count = 0;
    int found = 0;
    while (!handle_is_none(find_copy(scene, format, found))) {
        found++;
    }
    entity_t* copies = lab_scene_take(sizeof *copies * (size_t)(found > 0 ? found : 1));
    if (copies == NULL) {
        return NULL;
    }
    for (int i = 0; i < found; i++) {
        copies[i] = find_copy(scene, format, i);
    }
    *count = found;
    return copies;
}
