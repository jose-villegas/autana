/*
 * lab_view: the view tunables every lab has, declared once here and
 * registered per lab under its name: "<name>.scale", "<name>.present",
 * "<name>.layout", "<name>.orbit_ms", "<name>.orbit_zoom" and the finger's
 * settings, "<name>.pan", ".zoom", ".turn_strong", ".pan_strong",
 * ".zoom_strong" and ".home_ms".
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "core/tune.h"
#include "scene/camera/camera.h"

#define LAB_SCALE_UNIT      100
#define LAB_SCALE_DEFAULT   (2 * LAB_SCALE_UNIT)
#define LAB_SCALE_MAX       (8 * LAB_SCALE_UNIT)

/* The slowest orbit_ms turn: one a minute. */
#define LAB_ORBIT_MAX_MS    60000

/* orbit_zoom is in hundredths of the distance that fits the subject: the
 * default fits it, and the farthest is four times that. */
#define LAB_ORBIT_ZOOM_UNIT 100
#define LAB_ORBIT_ZOOM_MAX  (4 * LAB_ORBIT_ZOOM_UNIT)

/* pan and zoom are in thousandths of the longest side of the scene's box, for
 * a drag across the picture's shorter side. */
#define LAB_PACE_UNIT       1000
#define LAB_PACE_DEFAULT    60
/* How many times over the strong intensity moves. */
#define LAB_STRONG_MAX      20
#define LAB_STRONG_TURN     2
#define LAB_STRONG_TRAVEL   4

/* How long a still finger is held for home. */
#define LAB_HOME_MIN_MS     600
#define LAB_HOME_DEFAULT_MS 1500
#define LAB_HOME_MAX_MS     3000

/* The framebuffer layout a lab asks for when it enters a scene. */
typedef enum {
    LAB_LAYOUT_FULL,
    LAB_LAYOUT_DOUBLE,
    LAB_LAYOUT_DOUBLE_CLEAR, /* double, the sent frame filled by core 1 */
    LAB_LAYOUT_COUNT,
} lab_layout_t;

typedef enum {
    LAB_VIEW_SCALE,       /* in hundredths: 200 renders at half size */
    LAB_VIEW_PRESENT,     /* a camera_present_t */
    LAB_VIEW_LAYOUT,      /* a lab_layout_t, taken at the next enter or scene switch */
    LAB_VIEW_ORBIT_MS,    /* 0 holds an orbiting camera where it is steered; otherwise
                          * it also turns once about its subject every orbit_ms */
    LAB_VIEW_ORBIT_ZOOM,  /* where an orbiting camera starts and a long press returns it, in
                          * LAB_ORBIT_ZOOM_UNITs of the distance that fits its subject from
                          * every angle; taken at the next enter or scene switch */
    LAB_VIEW_PAN,         /* how far a drag pans, and a zoom walks, in a scene the camera */
    LAB_VIEW_ZOOM,        /* walks through, in LAB_PACE_UNITs of its box */
    LAB_VIEW_TURN_STRONG, /* the strong intensity's factor for each drag */
    LAB_VIEW_PAN_STRONG,
    LAB_VIEW_ZOOM_STRONG,
    LAB_VIEW_HOME_MS, /* how long a still finger is held for home; taken as it lands */
    LAB_VIEW_COUNT,
} lab_view_tunable_t;

/* One lab's view tunables: their values, and where TUNE_ENABLED, the entries
 * the console SETs them through. */
typedef struct {
    int32_t value[LAB_VIEW_COUNT];
#if TUNE_ENABLED
    tune_owner_t owner;
    tune_entry_t entry[LAB_VIEW_COUNT];
#endif
} lab_view_t;

/* Sets every tunable to its default and, where TUNE_ENABLED, registers them
 * under `names`, which it keeps, once, before the console runs (LAB_VIEW()). */
void lab_view_register(lab_view_t* view, const char* const names[LAB_VIEW_COUNT]);

/* Constants, so they stay in flash: internal RAM is short in a diagnostics build. */
#if TUNE_ENABLED
#define LAB_VIEW_NAMES(name)                                                                                           \
    {                                                                                                                  \
        [LAB_VIEW_SCALE] = name ".scale",                                                                              \
        [LAB_VIEW_PRESENT] = name ".present",                                                                          \
        [LAB_VIEW_LAYOUT] = name ".layout",                                                                            \
        [LAB_VIEW_ORBIT_MS] = name ".orbit_ms",                                                                        \
        [LAB_VIEW_ORBIT_ZOOM] = name ".orbit_zoom",                                                                    \
        [LAB_VIEW_PAN] = name ".pan",                                                                                  \
        [LAB_VIEW_ZOOM] = name ".zoom",                                                                                \
        [LAB_VIEW_TURN_STRONG] = name ".turn_strong",                                                                  \
        [LAB_VIEW_PAN_STRONG] = name ".pan_strong",                                                                    \
        [LAB_VIEW_ZOOM_STRONG] = name ".zoom_strong",                                                                  \
        [LAB_VIEW_HOME_MS] = name ".home_ms",                                                                          \
    }
#else
#define LAB_VIEW_NAMES(name) {NULL}
#endif

/* Defines a lab's view tunables and registers them as "<name>.<tunable>"
 * before app_main(): LAB_VIEW(my_view, "my_lab") owns my_lab.scale ... */
#define LAB_VIEW(symbol, name)                                                                                         \
    lab_view_t symbol;                                                                                                 \
    _Static_assert(sizeof(name ".zoom_strong") - 1 <= TUNE_NAME_MAX, name " is too long a name to SET its tunables");  \
    __attribute__((constructor)) static void symbol##_register(void) {                                                 \
        static const char* const names[LAB_VIEW_COUNT] = LAB_VIEW_NAMES(name);                                         \
        lab_view_register(&symbol, names);                                                                             \
    }

int lab_view_scale(const lab_view_t* view);
camera_present_t lab_view_present(const lab_view_t* view);
lab_layout_t lab_view_layout(const lab_view_t* view);
int lab_view_orbit_ms(const lab_view_t* view);
/* orbit_zoom as a multiple of the fitting distance: 1 fits the subject. */
float lab_view_orbit_zoom(const lab_view_t* view);
/* LAB_VIEW_PAN or LAB_VIEW_ZOOM as a share of the scene box's longest side. */
float lab_view_pace(const lab_view_t* view, lab_view_tunable_t pace);
/* A LAB_VIEW_*_STRONG factor. */
float lab_view_strong(const lab_view_t* view, lab_view_tunable_t strong);
uint32_t lab_view_home_ms(const lab_view_t* view);
