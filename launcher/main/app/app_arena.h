/*
 * app_arena: the shell lends each app a fresh TLSF heap in the same region.
 * Boot takes all PSRAM but the system reserve so visits cannot fragment the
 * system heap. Only a host returns the region, at shutdown.
 * Frame loop only; not safe from another task or core.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#include "gfx/gfx.h"

/* PSRAM the system holds besides its framebuffers, in the build variant that
 * holds most: a self-test build adds about 21 KB to a development build's
 * 41 KB, and the UI's band history 22 KB more. With room for the heap's own
 * fragments. */
#define APP_ARENA_SYSTEM_OTHER_BYTES   (104u * 1024u)

/* Leaves the system its framebuffer, a second buffer, and heap headroom.
 * The second buffer serves boot animation, back-buffer, audit, snapshot or
 * scene expansion. An audit that does not fit is refused with a log line. */
#define APP_ARENA_SYSTEM_RESERVE_BYTES ((2u * GFX_FRAMEBUFFER_BYTES) + APP_ARENA_SYSTEM_OTHER_BYTES)

/* The smallest chunk the arena takes from the app heap: small takes share one
 * heap block and its header, and an emptied tail is at most this much. A take
 * larger than it gets a chunk of its own size. */
#define APP_ARENA_CHUNK_BYTES          (16u * 1024u)

/* Before other allocations can split PSRAM. A fixed linker block would waste
 * spare memory. Apps need no declared size: one that does not fit fails where
 * it allocates. False if the heap cannot give the region; every take then fails. */
bool app_arena_init(void);

#ifndef ESP_PLATFORM
void app_arena_shutdown(void);
#endif

/* The region's size: the PSRAM heap less APP_ARENA_SYSTEM_RESERVE_BYTES, or 0
 * before app_arena_init() or when it failed. */
size_t app_arena_bytes(void);

/* The shell calls these around each visit: enter makes the region an empty
 * app heap before the app's enter(); exit rewinds the arena and drops the
 * heap after its exit(), whatever the app left in it. */
void app_arena_enter(void);
void app_arena_exit(void);

/* NULL when `size` is 0, `align` is not a power of two, or the app heap cannot
 * hold it; a refusal takes nothing. Contents are undefined. */
void* app_arena_take(size_t size, size_t align);

/* Where the arena stands, to rewind to: 0 on an empty arena. It counts the
 * tails left in chunks a larger take moved past, so it is a position, not
 * the bytes in use. */
size_t app_arena_mark(void);

/* Gives back everything taken since `mark`. Marks nest: rewind to them in
 * the reverse order they were made. A mark past what is in use asserts. */
void app_arena_rewind(size_t mark);
