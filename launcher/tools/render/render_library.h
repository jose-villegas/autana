/* Host C ABI. Change the interface for a new signature, slot order or meaning.
 * The prefix through table_bytes stays fixed across interfaces. */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "anim/anim_track.h"
#include "anim/anim_tracks.h"
#include "asset/asset_store.h"
#include "core/tune.h"
#include "edit/director_edit.h"
#include "hash/name_hash64.h"
#include "render/record/frame_record_format.h"
#include "render/texture/r3d_texture.h"
#include "render_host.h"
#include "scene/animator/animator.h"
#include "scene/camera/camera.h"
#include "scene/director/director.h"
#include "scene/renderer/renderer.h"
#include "scene/scene.h"
#include "scene/transform/transform.h"
#include "scene_viewer.h"
#include "stream/stream_provider.h"

#define AUTANA_RENDER_INTERFACE 1

#define RENDER_EXPORTS(X)                                                                                              \
    X(scene_provider)                                                                                                  \
    X(stream_provider)                                                                                                 \
    X(render_host_open)                                                                                                \
    X(render_host_step)                                                                                                \
    X(render_host_close)                                                                                               \
    X(render_host_image)                                                                                               \
    X(render_host_frame)                                                                                               \
    X(render_host_video_frames_fit)                                                                                    \
    X(render_host_save)                                                                                                \
    X(render_host_restore)                                                                                             \
    X(render_host_checkpoint_bytes)                                                                                    \
    X(render_host_checkpoint_free)                                                                                     \
    X(stream_feed)                                                                                                     \
    X(stream_forget)                                                                                                   \
    X(stream_seek)                                                                                                     \
    X(stream_next)                                                                                                     \
    X(stream_frame_info)                                                                                               \
    X(stream_status)                                                                                                   \
    X(tune_shared)                                                                                                     \
    X(tune_reset)                                                                                                      \
    X(render_context_debug_view)                                                                                       \
    X(render_context_debug_view_name)                                                                                  \
    X(render_context_set_debug_view)                                                                                   \
    X(render_context_observer_pose)                                                                                    \
    X(render_context_set_observer)                                                                                     \
    X(render_view_make)                                                                                                \
    X(render_view_pose)                                                                                                \
    X(render_view_set_shift)                                                                                           \
    X(scene_bounds)                                                                                                    \
    X(name_hash)                                                                                                       \
    X(entity_find)                                                                                                     \
    X(entity_name)                                                                                                     \
    X(entity_next)                                                                                                     \
    X(entity_parent)                                                                                                   \
    X(transform_local)                                                                                                 \
    X(transform_world)                                                                                                 \
    X(transform_world_matrix)                                                                                          \
    X(transform_set_local)                                                                                             \
    X(camera_active)                                                                                                   \
    X(camera_director)                                                                                                 \
    X(camera_lens)                                                                                                     \
    X(anim_track_sample)                                                                                               \
    X(animator_set_paused)                                                                                             \
    X(director_duration_ms)                                                                                            \
    X(director_time_ms)                                                                                                \
    X(director_playing)                                                                                                \
    X(director_play)                                                                                                   \
    X(director_pause)                                                                                                  \
    X(director_seek)                                                                                                   \
    X(director_tracks_bytes)                                                                                           \
    X(director_set_tracks)                                                                                             \
    X(asset_status_text)                                                                                               \
    X(renderer_mesh)                                                                                                   \
    X(renderer_has_textures)                                                                                           \
    X(renderer_set_textured)                                                                                           \
    X(r3d_texture_texturing_cuts)

typedef struct {
    const char* name;
    uint32_t version;
} render_format_t;

typedef struct {
    uint32_t interface_number;
    uint32_t table_bytes;
    const size_t* layout;
    size_t layout_count;
    const render_format_t* formats;
    size_t format_count;
#ifdef __cplusplus
#define RENDER_SLOT(name) decltype(&::name) name;
#else
#define RENDER_SLOT(name) __typeof__ (&(name))(name);
#endif
    RENDER_EXPORTS(RENDER_SLOT)
#undef RENDER_SLOT
} render_library_t;

#if defined(autana_render_EXPORTS)
#if defined(_WIN32)
__declspec(dllexport)
#else
__attribute__((visibility("default")))
#endif
#endif
const render_library_t* autana_render_library(void);

/* Each side compiles this against its own headers. Include nested offsets
 * where a host reaches through an outer object, even for equal-size fields. */
#define TYPE(t)     sizeof(t), __alignof__(t)
#define FIELD(t, f) offsetof(t, f), sizeof(__typeof__(((t*)0)->f))
static const size_t render_layout[] = {
    TYPE(render_library_t),
    FIELD(render_library_t, layout),
    FIELD(render_library_t, layout_count),
    FIELD(render_library_t, formats),
    FIELD(render_library_t, format_count),
#define RENDER_OFFSET(name) FIELD(render_library_t, name),
    RENDER_EXPORTS(RENDER_OFFSET)
#undef RENDER_OFFSET
        TYPE(render_format_t),
    FIELD(render_format_t, name),
    FIELD(render_format_t, version),
    TYPE(frame_provider_t),
    FIELD(frame_provider_t, path_ms),
    FIELD(frame_provider_t, render_context),
    TYPE(provider_frame_t),
    FIELD(provider_frame_t, dt_ms),
    FIELD(provider_frame_t, count),
    FIELD(provider_frame_t, quarter),
    TYPE(render_host_image_t),
    FIELD(render_host_image_t, bgr),
    FIELD(render_host_image_t, stride),
    FIELD(render_host_image_t, width),
    FIELD(render_host_image_t, height),
    TYPE(input_t),
    FIELD(input_t, down),
    FIELD(input_t, pressed),
    FIELD(input_t, released),
    FIELD(input_t, point),
    FIELD(input_t, press),
    FIELD(input_t, boot),
    FIELD(input_t, power),
    TYPE(button_t),
    FIELD(button_t, down),
    FIELD(button_t, pressed),
    FIELD(button_t, released),
    FIELD(button_t, held),
    TYPE(vec2i_t),
    FIELD(vec2i_t, x),
    FIELD(vec2i_t, y),
    TYPE(tune_registry_t),
    FIELD(tune_registry_t, first),
    TYPE(tune_entry_t),
    FIELD(tune_entry_t, name),
    FIELD(tune_entry_t, next),
    TYPE(stream_status_t),
    FIELD(stream_status_t, frames),
    FIELD(stream_status_t, dropped),
    FIELD(stream_status_t, refused),
    FIELD(stream_status_t, why),
    TYPE(stream_frame_info_t),
    FIELD(stream_frame_info_t, dt_ms),
    FIELD(stream_frame_info_t, check),
    TYPE(frame_record_head_t),
    FIELD(frame_record_head_t, type),
    FIELD(frame_record_head_t, length),
    TYPE(frame_record_frame_t),
    FIELD(frame_record_frame_t, flags),
    TYPE(entity_t),
    FIELD(entity_t, id),
    TYPE(asset_view_t),
    FIELD(asset_view_t, data),
    FIELD(asset_view_t, size),
    TYPE(scene_failure_t),
    FIELD(scene_failure_t, status),
    FIELD(scene_failure_t, asset),
    FIELD(scene_failure_t, what),
    TYPE(anim_track_t),
    FIELD(anim_track_t, times),
    FIELD(anim_track_t, values),
    FIELD(anim_track_t, count),
    FIELD(anim_track_t, width),
    FIELD(anim_track_t, interp),
    FIELD(anim_track_t, quaternion),
    TYPE(r3d_lit_mesh_t),
    FIELD(r3d_lit_mesh_t, texturing),
    TYPE(render_context_t),
    FIELD(render_context_t, debug_view),
    FIELD(render_context_t, raster.width),
    FIELD(render_context_t, raster.height),
    FIELD(render_context_t, kept),
    FIELD(render_context_t, kept_view),
    TYPE(render_debug_view_t),
    FIELD(render_debug_view_t, second_view),
    TYPE(lens_t),
    FIELD(lens_t, half_fov_short_tan),
    FIELD(lens_t, near_z),
    FIELD(lens_t, shift),
    TYPE(viewport_t),
    FIELD(viewport_t, width),
    FIELD(viewport_t, height),
    FIELD(viewport_t, quarter),
    TYPE(render_view_t),
    FIELD(render_view_t, position),
    FIELD(render_view_t, screen_x),
    FIELD(render_view_t, screen_y),
    FIELD(render_view_t, forward),
    FIELD(render_view_t, lens.fx),
    FIELD(render_view_t, lens.fy),
    FIELD(render_view_t, lens.cx),
    FIELD(render_view_t, lens.cy),
    FIELD(render_view_t, lens.near_z),
    TYPE(box3f_t),
    FIELD(box3f_t, lo),
    FIELD(box3f_t, hi),
    TYPE(mat4f_t),
    FIELD(mat4f_t, m),
    TYPE(transformf_t),
    FIELD(transformf_t, position),
    FIELD(transformf_t, rotation),
    FIELD(transformf_t, scale),
    TYPE(vec2f_t),
    FIELD(vec2f_t, x),
    FIELD(vec2f_t, y),
    TYPE(vec3f_t),
    FIELD(vec3f_t, x),
    FIELD(vec3f_t, y),
    FIELD(vec3f_t, z),
    TYPE(quatf_t),
    FIELD(quatf_t, x),
    FIELD(quatf_t, y),
    FIELD(quatf_t, z),
    FIELD(quatf_t, w),
};
#undef FIELD
#undef TYPE
