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

#define AUTANA_RENDER_INTERFACE 2

typedef struct {
    int debug_view;
    int width, height;
    const render_view_t* kept;
} render_context_info_t;

#define RENDER_EXPORTS(X)                                                                                              \
    X(const frame_provider_t*, render_scene_provider, (void))                                                          \
    X(const frame_provider_t*, render_stream_provider, (void))                                                         \
    X(bool, render_host_open, (const frame_provider_t*, int, char**, int*))                                            \
    X(void, render_host_step, (uint32_t, const input_t*))                                                              \
    X(bool, render_host_close, (void))                                                                                 \
    X(render_host_image_t, render_host_image, (void))                                                                  \
    X(const provider_frame_t*, render_host_frame, (void))                                                              \
    X(int64_t, render_host_video_frames_fit, (void))                                                                   \
    X(render_host_checkpoint_t*, render_host_save, (void))                                                             \
    X(bool, render_host_restore, (render_host_checkpoint_t*))                                                          \
    X(size_t, render_host_checkpoint_bytes, (const render_host_checkpoint_t*))                                         \
    X(void, render_host_checkpoint_free, (render_host_checkpoint_t*))                                                  \
    X(void, stream_forget, (void))                                                                                     \
    X(bool, stream_feed, (const uint8_t*, size_t))                                                                     \
    X(bool, stream_seek, (int))                                                                                        \
    X(int, stream_next, (void))                                                                                        \
    X(stream_frame_info_t, stream_frame_info, (int))                                                                   \
    X(stream_status_t, stream_status, (void))                                                                          \
    X(const render_debug_view_t*, render_context_debug_view, (int))                                                    \
    X(const char*, render_context_debug_view_name, (int))                                                              \
    X(void, render_context_set_debug_view, (render_context_t*, int))                                                   \
    X(bool, render_context_observer_pose, (const render_context_t*, transformf_t*))                                    \
    X(void, render_context_set_observer, (render_context_t*, const transformf_t*))                                     \
    X(render_view_t, render_view_make, (const transformf_t*, float, float, viewport_t))                                \
    X(transformf_t, render_view_pose, (const render_view_t*))                                                          \
    X(void, render_view_set_shift, (render_view_t*, vec2f_t))                                                          \
    X(box3f_t, scene_bounds, (entity_t))                                                                               \
    X(name_hash_t, name_hash, (const char*))                                                                           \
    X(entity_t, entity_find, (entity_t, name_hash_t))                                                                  \
    X(const char*, entity_name, (entity_t))                                                                            \
    X(entity_t, entity_next, (entity_t, entity_t))                                                                     \
    X(entity_t, entity_parent, (entity_t))                                                                             \
    X(transformf_t, transform_local, (entity_t))                                                                       \
    X(transformf_t, transform_world, (entity_t))                                                                       \
    X(mat4f_t, transform_world_matrix, (entity_t))                                                                     \
    X(void, transform_set_local, (entity_t, transformf_t))                                                             \
    X(entity_t, camera_active, (void))                                                                                 \
    X(entity_t, camera_director, (entity_t))                                                                           \
    X(const lens_t*, camera_lens, (entity_t))                                                                          \
    X(void, anim_track_sample, (const anim_track_t*, float, float*))                                                   \
    X(bool, animator_set_paused, (entity_t, animator_slot_t, bool))                                                    \
    X(uint32_t, director_duration_ms, (entity_t))                                                                      \
    X(uint32_t, director_time_ms, (entity_t))                                                                          \
    X(bool, director_playing, (entity_t))                                                                              \
    X(void, director_play, (entity_t))                                                                                 \
    X(void, director_pause, (entity_t))                                                                                \
    X(void, director_seek, (entity_t, uint32_t))                                                                       \
    X(size_t, director_tracks_bytes, (entity_t, asset_view_t, scene_failure_t*))                                       \
    X(bool, director_set_tracks, (entity_t, asset_view_t, void*, size_t, scene_failure_t*))                            \
    X(const char*, asset_status_text, (asset_status_t))                                                                \
    X(const r3d_lit_mesh_t*, renderer_mesh, (entity_t))                                                                \
    X(bool, renderer_has_textures, (entity_t))                                                                         \
    X(bool, renderer_set_textured, (entity_t, bool, scene_failure_t*))                                                 \
    X(bool, r3d_texture_texturing_cuts, (const r3d_mesh_texturing_t*))                                                 \
    X(render_context_info_t, render_context_info, (const render_context_t*))                                           \
    X(bool, asset_store_set_folder, (const char*))                                                                     \
    X(void, render_library_shutdown, (void))

#define RENDER_SIGNATURE(ret, name, args) #ret " " #name #args ";"
static const char render_exports[] = RENDER_EXPORTS(RENDER_SIGNATURE);
#undef RENDER_SIGNATURE

typedef struct {
    const char* name;
    uint32_t version;
} render_format_t;

typedef struct {
    uint32_t interface_number;
    uint32_t table_bytes;
    const char* exports;
    const size_t* layout;
    size_t layout_count;
    const render_format_t* formats;
    size_t format_count;
#define RENDER_SLOT(ret, name, args) ret(*name) args;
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
    FIELD(render_library_t, exports),
    FIELD(render_library_t, layout),
    FIELD(render_library_t, layout_count),
    FIELD(render_library_t, formats),
    FIELD(render_library_t, format_count),
#define RENDER_OFFSET(ret, name, args) FIELD(render_library_t, name),
    RENDER_EXPORTS(RENDER_OFFSET)
#undef RENDER_OFFSET
        TYPE(render_format_t),
    FIELD(render_format_t, name),
    FIELD(render_format_t, version),
    FIELD(frame_provider_t, frame_count),
    FIELD(frame_provider_t, path_ms),
    FIELD(frame_provider_t, render_context),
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
    TYPE(stream_status_t),
    FIELD(stream_status_t, frames),
    FIELD(stream_status_t, dropped),
    FIELD(stream_status_t, checks_same),
    FIELD(stream_status_t, checks_differ),
    FIELD(stream_status_t, build_id),
    FIELD(stream_status_t, refused),
    FIELD(stream_status_t, why),
    TYPE(stream_frame_info_t),
    FIELD(stream_frame_info_t, dt_ms),
    FIELD(stream_frame_info_t, flags),
    FIELD(stream_frame_info_t, check),
    STREAM_CHECK_NONE,
    STREAM_CHECK_SAME,
    STREAM_CHECK_DIFFERS,
    STREAM_CHECK_OTHER_SIZE,
    FRAME_RECORD_FRAME,
    FRAME_RECORD_KEYFRAME,
    TYPE(frame_record_head_t),
    FIELD(frame_record_head_t, type),
    FIELD(frame_record_head_t, length),
    TYPE(frame_record_frame_t),
    FIELD(frame_record_frame_t, flags),
    TYPE(entity_t),
    FIELD(entity_t, id),
    TYPE(name_hash_t),
    TYPE(asset_status_t),
    TYPE(animator_slot_t),
    ANIMATOR_CURRENT,
    ANIM_LINEAR,
    ANIM_CUBIC,
    ANIM_STEP,
    ANIM_WIDTH_MAX,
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
    FIELD(r3d_lit_mesh_t, texturing),
    TYPE(render_context_info_t),
    FIELD(render_context_info_t, debug_view),
    FIELD(render_context_info_t, width),
    FIELD(render_context_info_t, height),
    FIELD(render_context_info_t, kept),
    RENDER_DEBUG_VIEW_SHADED,
    RENDER_DEBUG_VIEW_COUNT,
    FIELD(render_debug_view_t, second_view),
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
