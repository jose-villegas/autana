/* live_values: applies a development value through the scene's public calls. */
#include "apps/live_viewer/live_scene.h"

#include <math.h>
#include <string.h>

#include "scene/camera/camera.h"
#include "scene/scene.h"
#include "scene/transform/transform.h"

static entity_t
named(entity_t root, const char* name) {
    entity_t found = ENTITY_NONE;
    for (entity_t entity = ENTITY_NONE; !handle_is_none(entity = entity_next(root, entity));) {
        if (strcmp(entity_name(entity), name) == 0) {
            if (!handle_is_none(found)) {
                return ENTITY_NONE;
            }
            found = entity;
        }
    }
    return found;
}

entity_t
live_named_camera(entity_t root, const char* name) {
    const entity_t camera = *name == '\0' ? camera_first(root) : named(root, name);
    return camera_lens(camera) != NULL ? camera : ENTITY_NONE;
}

live_status_t
live_candidate_camera(entity_t root, const char* name, entity_t* camera) {
    if (scene_state(root) != PENDING_READY) {
        return LIVE_LOAD;
    }
    *camera = live_named_camera(root, name);
    if (handle_is_none(*camera)) {
        entity_set_enabled(root, false);
        return LIVE_NO_CAMERA;
    }
    return LIVE_OK;
}

bool
live_candidate_drawn(entity_t root, bool composed, bool* blank) {
    scene_failure_t why;
    if (scene_failure(root, &why)) {
        return false;
    }
    *blank = !composed && box3f_is_empty(scene_bounds(root));
    return composed || *blank;
}

void
live_view_apply(const live_view_t* view, entity_t camera) {
    if (!view->active) {
        scene_set_view_pose(NULL);
        return;
    }
    lens_t lens = *camera_lens(camera);
    lens.half_fov_short_tan = view->half_fov;
    lens.near_z = view->near_z;
    lens.skip_hidden = false;
    lens.shift = vec2f_zero();
    scene_set_view(&view->pose, &lens);
}

static bool
rotation_fits(quatf_t q) {
    return fabsf(quatf_dot(q, q) - 1.0F) <= 0.001F;
}

static bool
pose_fits(const transformf_t* pose) {
    const vec3f_t position = pose->position;
    return isfinite(position.x) && isfinite(position.y) && isfinite(position.z) && rotation_fits(pose->rotation);
}

static bool
positive_scale(vec3f_t scale) {
    return lens_value_fits(scale.x) && lens_value_fits(scale.y) && lens_value_fits(scale.z);
}

static live_status_t
apply_transform(entity_t entity, const transformf_t* local) {
    if (scene_value_driven(entity, SCENE_VALUE_TRANSFORM)) {
        return LIVE_DRIVEN;
    }
    if (!pose_fits(local) || !positive_scale(local->scale) || !scene_local_scale_fits(entity, local)) {
        return LIVE_VALUE;
    }
    transform_set_local(entity, *local);
    return LIVE_OK;
}

static live_status_t
apply_enabled(entity_t entity, bool enabled) {
    if (scene_value_driven(entity, SCENE_VALUE_ENABLED)) {
        return LIVE_DRIVEN;
    }
    entity_set_enabled(entity, enabled);
    return LIVE_OK;
}

static live_status_t
apply_camera(entity_t camera, const live_edit_t* edit, live_view_t* view) {
    if (handle_is_none(camera)) {
        return LIVE_NO_CAMERA;
    }
    if (edit->has_projection) {
        if (scene_value_driven(camera, SCENE_VALUE_LENS)) {
            return LIVE_DRIVEN;
        }
        if (!camera_set_projection(camera, edit->half_fov, edit->near_z)) {
            return LIVE_VALUE;
        }
    }
    (void)camera_activate(camera);
    view->active = false;
    live_view_apply(view, camera);
    return LIVE_OK;
}

static live_status_t
apply_view(const live_edit_t* edit, live_view_t* view) {
    const entity_t camera = camera_active();
    if (handle_is_none(camera)) {
        return LIVE_NO_CAMERA;
    }
    if (!pose_fits(&edit->pose) || !lens_value_fits(edit->half_fov) || !lens_value_fits(edit->near_z)) {
        return LIVE_VALUE;
    }
    *view = (live_view_t){.active = true, .pose = edit->pose, .half_fov = edit->half_fov, .near_z = edit->near_z};
    live_view_apply(view, camera);
    return LIVE_OK;
}

live_status_t
live_edit_apply(entity_t root, const live_edit_t* edit, live_view_t* view) {
    if (edit->field == LIVE_VIEW) {
        return apply_view(edit, view);
    }
    if (edit->field == LIVE_CAMERA) {
        return apply_camera(live_named_camera(root, edit->name), edit, view);
    }
    const entity_t entity = named(root, edit->name);
    if (handle_is_none(entity)) {
        return LIVE_NO_ENTITY;
    }
    return edit->field == LIVE_TRANSFORM ? apply_transform(entity, &edit->pose) : apply_enabled(entity, edit->enabled);
}
