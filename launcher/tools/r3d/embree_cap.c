/* Applies the bake's Embree ISA cap and robust scene flag. Loaded before
 * Mitsuba, these definitions take precedence over its namespaced Embree
 * entry points and forward to the functions r3d/isa.py binds by address. */

#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>

/* RTC_SCENE_FLAG_ROBUST from Embree's rtcore_scene.h. The wheel's header requires C++. */
#define EMBREE_ROBUST (1U << 2)

typedef void* (*new_device_t)(const char* config);
typedef void (*scene_flags_t)(void* scene, unsigned flags);

static new_device_t embree_new_device;
static scene_flags_t embree_set_scene_flags;
static atomic_bool robust_scene;
static _Thread_local bool robust_requested;
static char cap[64];
static char last_config[512];

void
embree_cap_bind(new_device_t new_device, scene_flags_t set_scene_flags, const char* config_cap) {
    embree_new_device = new_device;
    embree_set_scene_flags = set_scene_flags;
    snprintf(cap, sizeof cap, "%s", config_cap);
}

/* The configuration the last device was created with, empty before one was. */
const char*
embree_cap_last_config(void) {
    return last_config;
}

void*
_ZN7mitsuba12rtcNewDeviceEPKc(const char* config) {
    const char* given = config ? config : "";
    const int length = snprintf(last_config, sizeof last_config, "%s%s%s", given, *given ? "," : "", cap);
    /* A cut configuration would lose the cap: no device, and Mitsuba stops. */
    if (length < 0 || (size_t)length >= sizeof last_config) {
        last_config[0] = '\0';
        return NULL;
    }
    return embree_new_device(last_config);
}

bool
embree_cap_robust(void) {
    return atomic_load_explicit(&robust_scene, memory_order_relaxed);
}

bool
embree_cap_set_robust(bool enable) {
    const bool previous = robust_requested;
    robust_requested = enable;
    return previous;
}

void
_ZN7mitsuba16rtcSetSceneFlagsEPNS_10RTCSceneTyENS_13RTCSceneFlagsE(void* scene, unsigned flags) {
    if (robust_requested) {
        flags |= EMBREE_ROBUST;
    }
    embree_set_scene_flags(scene, flags);
    atomic_store_explicit(&robust_scene, (flags & EMBREE_ROBUST) != 0, memory_order_relaxed);
}
