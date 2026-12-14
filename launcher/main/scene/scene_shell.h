/*
 * scene_shell: what the shell does with scenes, as opposed to what an app
 * does (scene.h): the two halves of a frame and the unload when an app
 * leaves. Apps never include this.
 *
 * scene_render() advances the clocks and draws through the render context
 * (render/context/render_context.h), for the picture it will be upscaled
 * into. It names no
 * framebuffer, so it may overlap the last frame's send. scene_compose()
 * upscales into the target, drawing first if scene_render() did not run, and
 * so waits for the framebuffer to be free.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "core/memory.h"
#include "math/geometry/recti.h"
#include "scene/scene.h"

/* The picture a frame is composed into. NULL pixels: nothing to upscale into,
 * as in band mode. */
typedef struct {
    uint16_t* pixels;
    int width, height;
    uint16_t* half_pixels; /* NULL disables expansion */
    uint8_t* half_seams;   /* the half picture's seam mask, or NULL */
} scene_target_t;

/* Whether a camera needs a frame pass, including a paused expanded picture. */
bool scene_has_active_camera(void);
void scene_render(uint32_t dt_ms, int quarter, int width, int height);
#ifndef ESP_PLATFORM
/* Calls setup after animation and before drawing. False skips the draw. */
bool scene_render_with_setup(uint32_t dt_ms, int quarter, int width, int height, bool (*before_draw)(void));
#endif
bool scene_compose(uint32_t dt_ms, int quarter, const scene_target_t* target);

/* The two above on the panel's pictures and orientation. Compose marks an
 * exact-half picture for expansion, otherwise the full framebuffer dirty;
 * it does nothing without an active camera. */
void scene_shell_render(uint32_t dt_ms);
void scene_shell_compose(uint32_t dt_ms);
/* Composes a frame already drawn through the main context; true for the half picture. */
bool scene_shell_compose_drawn(void);

/* A UI over a picture composed into the framebuffer paints over it, so by
 * default the next compose writes every row. One that keeps it instead puts
 * the picture back under itself (a backdrop, ui_end_over()) and says so with
 * scene_shell_keep_picture(): the next compose writes only what changed. */
/* Whether this frame composed its picture into the framebuffer, with no
 * debug lines over it: scene_shell_backdrop() can put it back. */
bool scene_shell_backdrop_ready(void);
/* The full-width rows this frame's compose rewrote, every pixel of them the
 * picture again; empty unless the backdrop is ready. */
recti_t scene_shell_composed_rows(void);
/* Puts the composed picture back over `area`, but for the rows this frame's
 * compose wrote, and marks it drawn. */
void scene_shell_backdrop(recti_t area);
/* The framebuffer holds this frame's picture wherever this frame's UI did not
 * paint through scene_shell_backdrop() last: the next compose writes only
 * what changed. */
void scene_shell_keep_picture(void);
/* The framebuffer no longer holds the picture (a full redraw): the next
 * compose writes every row. */
void scene_shell_forget_picture(void);

/* Allocates the world's entity table, kept for the run; does nothing once it
 * exists. Boot calls it before any app, so no visit's memory holds it; a host
 * tool may leave it to its first load. False when PSRAM cannot: loads fail. */
bool scene_world_init(void);

/* Opens async scene requests whose packs are READY and delivers their
 * completions: the frame loop's poll, after the asset store's. */
void scene_step(uint32_t dt_ms);

/* An app has exited: releases every scene, blocking and async, releases the
 * render context and lifts a pause. */
void scene_unload_all(void);

/* The id of a scene still held, in any state, or NULL when none is. */
const char* scene_held_id(void);

/* Where the memory a loaded scene keeps in PSRAM comes from, the render
 * context's scratch included; NULL, the default, is the heap. Set while no
 * scene is loaded. With a take, scene_release() gives none of it back: once
 * the last scene is unloaded nothing points into it, and the lender may
 * take it back. Internal-RAM pieces stay on the heap either way. Returns the
take it replaces. */
memory_take_fn scene_set_take(memory_take_fn take);

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
typedef struct checkpoint checkpoint_t;
void scene_shell_checkpoint_capture(checkpoint_t* saved);
bool scene_shell_checkpoint_prepare(checkpoint_t* saved);
#endif
