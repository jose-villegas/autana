/* camera: the camera component, a lens (lens.h) posed by its entity's world transform. */
#pragma once

#include <stdbool.h>

#include "build/build_variant.h"
#include "math/linear/transformf.h"
#include "scene/camera/lens.h"
#include "scene/entity/entity.h"

/* The first camera within `within`, in load order, or ENTITY_NONE. */
entity_t camera_first(entity_t within);

/* The first camera within `within` that flies a path, else camera_first(): the
 * camera a flythrough is drawn from, the one r3d.poses.flight_camera samples
 * when tools trace references and fit meshes along the path. */
entity_t camera_flight(entity_t within);
/* The first director that writes this camera, or ENTITY_NONE. */
entity_t camera_director(entity_t camera);

/* The camera's lens, or NULL when the entity has no camera. */
const lens_t* camera_lens(entity_t camera);

/* Draws through `camera` from now on. False when the entity has no camera. */
bool camera_activate(entity_t camera);

/* The camera drawn now, for a caller that moves whichever camera is drawn;
 * ENTITY_NONE when no camera is active. */
entity_t camera_active(void);

/* For a caller that jumps `camera` when it is the active one: the renderer
 * drops what it carried from earlier frames, as it does on activation and on
 * a seek. Smaller moves converge within a few frames and need no cut. */
void camera_cut(entity_t camera);

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Draw through the active lens from a copy of this world pose, or NULL for
 * the camera's own. Switching cameras within a scene keeps the pose;
 * deactivation or changing scenes clears it. Skins keep the scene camera's
 * cadence. For a jump between poses call camera_cut(camera_active()). */
void scene_set_view_pose(const transformf_t* pose);
/* As above with a copy of an independent lens; NULL keeps the scene lens. */
void scene_set_view(const transformf_t* pose, const lens_t* lens);
#endif

/* No camera is active, so nothing is drawn, until the next camera_activate(). */
void camera_deactivate(void);

/* False for a non-camera entity or an invalid value; refusals change nothing. */
bool camera_set_present(entity_t camera, camera_present_t present);
/* render_view_t.skip_hidden for the camera's views. */
bool camera_set_skip_hidden(entity_t camera, bool skip);
/* The projection in short-axis tangent units; invalid values change nothing. */
bool camera_set_projection(entity_t camera, float half_fov_short_tan, float near_z);

/* The lens shift (render_view_t.shift): an off-axis view, as a window onto a
 * fixed rectangle needs. False also for a shift that is not finite. */
bool camera_set_shift(entity_t camera, vec2f_t shift);
