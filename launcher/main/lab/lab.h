/*
 * lab: a set of scenes behind one HUD and one BOOT menu, for an app that
 * shows them one at a time. The lab enters and leaves its scenes, switches
 * between them from the menu or the console, gives each the app arena from
 * its entry on, and draws the scene title, fps and status over it.
 *
 * The app owns one lab_t, hands it its scenes and any hooks, registers it
 * once (LAB_REGISTER()), which defines its app_t callbacks (LAB_APP_CALLBACKS()).
 * Every hook is optional, so the least a lab needs is its view tunables, its
 * console word and its scenes:
 *
 *     LAB_VIEW(my_view, "my_lab");
 *     lab_t my_lab = {.view = &my_view, .console_word = "my", .scenes = scenes, .scene_count = 2};
 *     LAB_REGISTER(my_lab);
 *     app_t my_app = {.name = "My Lab", LAB_APP_CALLBACKS(my_lab)};
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "app/app.h"
#include "input/input.h"
#include "input/mapping/orbit_motion_touch.h"
#include "lab/lab_scene.h"
#include "lab/lab_view.h"
#include "math/linear/transformf.h"

/* The longest console word, its NUL included. */
#define LAB_WORD_MAX       16
/* The longest drag mode the HUD flashes, its strong factor and NUL included. */
#define LAB_MODE_TITLE_MAX 16

/* What the app adds around the lab's own steps; every hook is optional. */
typedef struct {
    /* After a scene's enter(), and after each frame() it draws. */
    void (*scene_settle)(void);
    /* Before a scene's exit(). */
    void (*scene_leaving)(void);
    /* Before a scene's frame(). */
    void (*frame_begin)(const lab_scene_t* scene);
    /* Whether the app is moving the showing camera itself: the lab then leaves
     * the finger and its orbit alone. */
    bool (*camera_taken)(void);
    /* After the finger's orbit and the scene's update(), menu open or not. */
    void (*update_end)(uint32_t dt_ms);
    /* The words after the console word that the lab's own commands did not
     * take, before the scene's console; false passes them on. */
    bool (*console)(const char* args);
    /* Suites only: just before a test frame renders, so a setting a test
     * changed reaches that frame (lab_test.h). */
    void (*test_render)(void);
    /* The lab's own menu rows, under the scene's, for the scene showing. */
    lab_settings_fn settings;
} lab_hooks_t;

/* The lab's running state: its own, never set by the app. */
typedef struct {
    int scene;         /* index into scenes */
    int requested;     /* a scene asked for, switched to at the next frame; -1 for none */
    bool menu_open;    /* the BOOT menu shows in place of the scene */
    size_t scene_mark; /* the app arena's use before the scene was entered */
    uint32_t title_ms; /* how long the scene title still shows */
    const char* title;
    bool ui_shown;       /* the last frame showed some UI, still on the picture */
    uint32_t layout_gen; /* ui_layout_generation() at the last frame */
    uint32_t fps_frames; /* frames in the fps window so far */
    uint32_t fps_window_ms;
    float fps;
    orbit_motion_touch_t touch;
    int drag;    /* what a drag does: an index into the lab's drag modes */
    bool strong; /* every drag moves its strong factor times as far */
    char mode_title[LAB_MODE_TITLE_MAX];
    /* A drag has paused the scene, its clocks and its update() with it, until
     * a long press. A path's camera then turns on path_orbit and goes back to
     * `track`, where the pause found it; a fitted orbit is the scene's own,
     * and path_orbit has no camera. */
    bool finger_paused;
    lab_orbit_t path_orbit;
    transformf_t track;
} lab_state_t;

typedef struct {
    /* The app's console word ("my"), named in lab_console()'s usage
     * replies; in capitals it prefixes them ("MY ..." lines). */
    const char* console_word;
    /* console_word in capitals, set by LAB_REGISTER(). */
    char reply_tag[LAB_WORD_MAX];
    /* Index 0 is the scene a start with no key shows; a family's scenes keep
     * this order in its dropdown. */
    const lab_scene_t* const* scenes;
    int scene_count;
    lab_hooks_t hooks;
    /* The scene lab_enter() shows, NULL for scenes[0]; a key no scene has
     * asserts. A switch writes it, so a later entry shows the same scene. */
    const char* start_key;
    /* The camera a scene activates on entry; NULL is its first. */
    const char* start_camera;
    /* Draws the HUD. A host render pinned to the scene alone turns it off:
     * the fps line is a float, formatted alike on no two compilers. */
    bool show_hud;
    /* The app the suites' fixtures enter (lab_test.h); NULL for a lab no suite enters. */
    const app_t* app;
    /* Suites only: the tunable their fixtures hold at 0 while entered, so no
     * suite leans on its default (lab_test.h); NULL for none. */
    const char* test_off;
    /* The view tunables (LAB_VIEW()). */
    lab_view_t* view;
    lab_state_t state;
} lab_t;

/* Sets the lab's reply prefix, once, before the console runs. */
void lab_register(lab_t* lab);

/* Registers a static lab_t and defines its app_t callbacks. */
#define LAB_REGISTER(symbol)                                                                                           \
    __attribute__((constructor)) static void symbol##_lab_register(void) { lab_register(&symbol); }                    \
    static void symbol##_enter(void) { lab_enter(&symbol); }                                                           \
    static void symbol##_frame(uint32_t dt_ms, const input_t* input) { lab_frame(&symbol, dt_ms, input); }             \
    static void symbol##_update(uint32_t dt_ms, const input_t* input) { lab_update(&symbol, dt_ms, input); }           \
    static void symbol##_exit(void) { lab_exit(&symbol); }

/* The app_t fields LAB_REGISTER(symbol) defines, for the lab's app_t initializer. */
#define LAB_APP_CALLBACKS(symbol)                                                                                      \
    .enter = symbol##_enter, .frame = symbol##_frame, .update = symbol##_update, .exit = symbol##_exit

void lab_enter(lab_t* lab);
void lab_update(lab_t* lab, uint32_t dt_ms, const input_t* input);
void lab_frame(lab_t* lab, uint32_t dt_ms, const input_t* input);
void lab_exit(lab_t* lab);

const lab_scene_t* lab_current(const lab_t* lab);

/* The index of the scene whose key is `key`, -1 when no scene has it. */
int lab_scene_index(const lab_t* lab, const char* key);

/* Whether the BOOT menu shows in place of the scene. */
bool lab_menu_open(const lab_t* lab);

/* The console word in capitals, the prefix of the lab's replies and its
 * scenes' ("MY"). */
const char* lab_reply_tag(const lab_t* lab);

/* "scenes" lists keys; "scene <key>" switches next frame. "eye" reports the
 * drawn camera's world position and view direction. "pose <ms>" holds
 * the path there; "pose play" resumes it. "drag" reports what a drag does and
 * how strongly; "drag toggle" goes on to the next mode, "drag strong" and
 * "drag normal" set the intensity. Other words go to hooks.console, then to
 * the showing scene's console. */
bool lab_console(lab_t* lab, const char* args);

/* The showing scene's path length in ms: its own duration_ms when the path
 * seeks itself, else its clip's as its `path` hook names it; 0 when the scene
 * has none, has not loaded or lacks that clip. */
uint32_t lab_path_duration_ms(const lab_t* lab);

/* Places the showing scene's path at `t_ms`, wrapped to its length, and holds
 * it there: through the path's own seek, or else cutting to its clip and
 * pausing it. A scene the finger has paused is let go first. False when the
 * scene has no path. */
bool lab_seek_path(lab_t* lab, uint32_t t_ms);
/* Lets a path held by a seek, or a scene paused by the finger, move again. */
void lab_play_path(lab_t* lab);

/* Whether the showing scene's path reports a playback (lab_path_t.at_ms) that
 * has reached its end: a long press then plays it again from its start. */
bool lab_path_ended(const lab_t* lab);
