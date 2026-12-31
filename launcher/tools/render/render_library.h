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
#include "image/image.h"
#include "render/r3d_span.h"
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

#define AUTANA_RENDER_INTERFACE 6

typedef struct {
    int debug_view;
    int width, height;
    const render_view_t* kept;
} render_context_info_t;

/* The drawn frame's depth, turned as render_context_info().kept is, or the
 * observer's in the cull view; no pixels without `kept`. A stored d is the
 * view depth depth_near * R3D_DEPTH_NEAREST / d, a backdrop's twice its own;
 * R3D_DEPTH_EMPTY is nothing. Borrowed until a step, restore or close. */
typedef struct {
    image_t image; /* IMAGE_U16 */
    float depth_near;
} render_depth_t;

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
    X(bool, camera_activate, (entity_t))                                                                               \
    X(void, camera_cut, (entity_t))                                                                                    \
    X(void, scene_set_view_pose, (const transformf_t*))                                                                \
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
    X(bool, r3d_texture_texturing_always, (const r3d_mesh_texturing_t*))                                               \
    X(render_context_info_t, render_context_info, (const render_context_t*))                                           \
    X(render_depth_t, render_context_depth, (const render_context_t*))                                                 \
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
#define RENDER_FIELD(t, f)                                       offsetof(t, f), sizeof(__typeof__(((t*)0)->f))
#define RENDER_FIELDS_1(t, f)                                    RENDER_FIELD(t, f)
#define RENDER_FIELDS_2(t, f, ...)                               RENDER_FIELD(t, f), RENDER_FIELDS_1(t, __VA_ARGS__)
#define RENDER_FIELDS_3(t, f, ...)                               RENDER_FIELD(t, f), RENDER_FIELDS_2(t, __VA_ARGS__)
#define RENDER_FIELDS_4(t, f, ...)                               RENDER_FIELD(t, f), RENDER_FIELDS_3(t, __VA_ARGS__)
#define RENDER_FIELDS_5(t, f, ...)                               RENDER_FIELD(t, f), RENDER_FIELDS_4(t, __VA_ARGS__)
#define RENDER_FIELDS_6(t, f, ...)                               RENDER_FIELD(t, f), RENDER_FIELDS_5(t, __VA_ARGS__)
#define RENDER_FIELDS_7(t, f, ...)                               RENDER_FIELD(t, f), RENDER_FIELDS_6(t, __VA_ARGS__)
#define RENDER_FIELDS_8(t, f, ...)                               RENDER_FIELD(t, f), RENDER_FIELDS_7(t, __VA_ARGS__)
#define RENDER_FIELDS_9(t, f, ...)                               RENDER_FIELD(t, f), RENDER_FIELDS_8(t, __VA_ARGS__)
#define RENDER_FIELDS_OF(a, b, c, d, e, f, g, h, i, fields, ...) fields
#define TYPE(t)                                                  sizeof(t), __alignof__(t)
#define FIELDS(t, ...)                                                                                                 \
    RENDER_FIELDS_OF(__VA_ARGS__, RENDER_FIELDS_9, RENDER_FIELDS_8, RENDER_FIELDS_7, RENDER_FIELDS_6, RENDER_FIELDS_5, \
                     RENDER_FIELDS_4, RENDER_FIELDS_3, RENDER_FIELDS_2, RENDER_FIELDS_1, 0)(t, __VA_ARGS__)
#define STRUCT(t, ...) TYPE(t), FIELDS(t, __VA_ARGS__)
static const size_t render_layout[] = {
    STRUCT(render_library_t, exports, layout, layout_count, formats, format_count),
#define RENDER_OFFSET(ret, name, args) RENDER_FIELD(render_library_t, name),
    RENDER_EXPORTS(RENDER_OFFSET)
#undef RENDER_OFFSET
        STRUCT(render_format_t, name, version),
    FIELDS(frame_provider_t, frame_count, path_ms, render_context),
    FIELDS(provider_frame_t, dt_ms, count, quarter),
    STRUCT(render_host_image_t, bgr, stride, width, height),
    STRUCT(input_t, down, pressed, released, point, press, boot, power),
    STRUCT(button_t, down, pressed, released, held),
    STRUCT(vec2i_t, x, y),
    STRUCT(stream_status_t, frames, dropped, checks_same, checks_differ, build_id, refused, why),
    STRUCT(stream_frame_info_t, dt_ms, flags, check),
    STREAM_CHECK_NONE,
    STREAM_CHECK_SAME,
    STREAM_CHECK_DIFFERS,
    STREAM_CHECK_OTHER_SIZE,
    FRAME_RECORD_FRAME,
    FRAME_RECORD_KEYFRAME,
    STRUCT(frame_record_head_t, type, length),
    STRUCT(frame_record_frame_t, flags),
    STRUCT(entity_t, id),
    TYPE(name_hash_t),
    TYPE(asset_status_t),
    TYPE(animator_slot_t),
    ANIMATOR_CURRENT,
    ANIM_LINEAR,
    ANIM_CUBIC,
    ANIM_STEP,
    ANIM_WIDTH_MAX,
    STRUCT(asset_view_t, data, size),
    STRUCT(scene_failure_t, status, asset, what),
    STRUCT(anim_track_t, times, values, count, width, interp, quaternion),
    FIELDS(r3d_lit_mesh_t, texturing),
    STRUCT(render_context_info_t, debug_view, width, height, kept),
    STRUCT(render_depth_t, image, depth_near),
    STRUCT(image_t, pixels, format, width, height, pitch),
    IMAGE_U16,
    R3D_DEPTH_EMPTY,
    R3D_DEPTH_NEAREST,
    RENDER_DEBUG_VIEW_SHADED,
    FIELDS(render_debug_view_t, second_view),
    FIELDS(lens_t, half_fov_short_tan, near_z, shift),
    STRUCT(viewport_t, width, height, quarter),
    STRUCT(render_view_t, position, screen_x, screen_y, forward, lens.fx, lens.fy, lens.cx, lens.cy, lens.near_z),
    STRUCT(box3f_t, lo, hi),
    STRUCT(mat4f_t, m),
    STRUCT(transformf_t, position, rotation, scale),
    STRUCT(vec2f_t, x, y),
    STRUCT(vec3f_t, x, y, z),
    STRUCT(quatf_t, x, y, z, w),
};
#undef STRUCT
#undef FIELDS
#undef TYPE
