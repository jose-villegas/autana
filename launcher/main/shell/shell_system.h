/*
 * shell_system: the engine systems the frame loop runs every pass, without
 * naming them. A system is a set of phase callbacks; each phase runs over
 * every system, lowest `order` first, skipping NULL callbacks.
 *
 * Systems below the shell register from a file in shell/.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "asset/asset_pack.h"

/* Every system's place in a pass, all in one list, so a new system is
 * placed against the ones already here rather than guessed. Gaps leave room
 * to insert one between two others. */
#define SHELL_ORDER_ASSET   90
/* Token users must cancel requests while their owners are still checkable. */
#define SHELL_ORDER_PENDING 95
#define SHELL_ORDER_SCENE   100
#define SHELL_ORDER_RENDER  105
#define SHELL_ORDER_CONSOLE 110

typedef struct shell_system {
    const char* name;
    int order; /* a SHELL_ORDER_* constant */

    /* Every pass, before frame(); callbacks may touch app state on core 0. */
    void (*poll)(uint32_t dt_ms);

    /* While the last frame is still being sent: no framebuffer may be
     * touched. Runs only on a pass that overlaps the present. */
    void (*update)(uint32_t dt_ms);
    /* Into the framebuffer, before the app's frame() draws over it. Runs only
     * on a pass that overlaps the present. */
    void (*compose)(uint32_t dt_ms);
    /* An app is about to enter(): `pack` is its mounted pack (app_t.pack), NULL
     * for none or a pack that failed to mount. */
    void (*app_enter)(const asset_pack_t* pack);
    /* The running app has exited: free what was held on its behalf. */
    void (*app_exit)(void);
    /* A full redraw was requested (gfx_request_full_redraw()): drop whatever
     * says the framebuffer still holds this system's last output. */
    void (*invalidate)(void);
    /* True when the app's frame must be presented a pass late, so update()
     * has the send to overlap; NULL means never. */
    bool (*overlaps_present)(void);

    /* The registry's link, set by shell_system_register(). */
    struct shell_system* next;
} shell_system_t;

/* Inserts by `order`, then by name, so link order never shows. */
void shell_system_register(shell_system_t* system);

/* Registers a static shell_system_t before app_main(), like APP_REGISTER. */
#define SHELL_SYSTEM_REGISTER(symbol)                                                                                  \
    __attribute__((constructor)) static void symbol##_register(void) { shell_system_register(&symbol); }

void shell_systems_poll(uint32_t dt_ms);
void shell_systems_update(uint32_t dt_ms);
void shell_systems_compose(uint32_t dt_ms);
void shell_systems_app_enter(const asset_pack_t* pack);
void shell_systems_app_exit(void);
void shell_systems_invalidate(void);
bool shell_systems_overlap_present(void);

/* For tests: makes `head` the list and returns the one it replaced, so a
 * test registers its own systems and puts the real ones back. Unguarded, as
 * the shell names no platform; the firmware never calls it. */
shell_system_t* shell_system_swap_for_test(shell_system_t* head);
