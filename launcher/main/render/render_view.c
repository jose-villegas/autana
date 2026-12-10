#include "render/render_view.h"

#include <assert.h>
#include <string.h>

static void
view_frame(render_view_t* view, vec3f_t right, vec3f_t down, float half_fov_short_tan, viewport_t viewport) {
    const viewport_quarter_axes_t axes = viewport_quarter_axes(viewport.quarter);
    const int shorter = viewport.width < viewport.height ? viewport.width : viewport.height;
    view->screen_x = vec3f_add(vec3f_scale(right, (float)axes.x_right), vec3f_scale(down, (float)axes.x_down));
    view->screen_y = vec3f_add(vec3f_scale(right, (float)axes.y_right), vec3f_scale(down, (float)axes.y_down));
    view->lens.fx = (float)shorter / (2.0F * half_fov_short_tan);
    view->lens.fy = view->lens.fx;
    /* The shift is in camera axes; a step right lands (x_right, y_right) in
     * the picture, a step up the negated down step. */
    const float right_px = view->shift.x * (float)shorter;
    const float up_px = view->shift.y * (float)shorter;
    view->lens.cx = ((float)viewport.width * 0.5F) + (right_px * (float)axes.x_right) - (up_px * (float)axes.x_down);
    view->lens.cy = ((float)viewport.height * 0.5F) + (right_px * (float)axes.y_right) - (up_px * (float)axes.y_down);
    view->viewport = viewport;
}

render_view_t
render_view_make(const transformf_t* pose, float half_fov_short_tan, float near_z, viewport_t viewport) {
    const vec3f_t right = quatf_rotate(pose->rotation, vec3f_unit_x());
    const vec3f_t down = quatf_rotate(pose->rotation, vec3f_down());
    render_view_t view = {
        .position = pose->position,
        .forward = quatf_rotate(pose->rotation, vec3f_unit_z()),
        .lens.near_z = near_z,
    };
    view_frame(&view, right, down, half_fov_short_tan, viewport);
    return view;
}

/* The picture's axes mixed by a quarter turn's parts: the camera's own right or down. */
static vec3f_t
camera_axis(const render_view_t* view, int x_part, int y_part) {
    return vec3f_add(vec3f_scale(view->screen_x, (float)x_part), vec3f_scale(view->screen_y, (float)y_part));
}

void
render_view_refit(render_view_t* view, viewport_t viewport) {
    assert(view->lens.fx == view->lens.fy);
    const viewport_quarter_axes_t axes = viewport_quarter_axes(view->viewport.quarter);
    const vec3f_t right = camera_axis(view, axes.x_right, axes.y_right);
    const vec3f_t down = camera_axis(view, axes.x_down, axes.y_down);
    view_frame(view, right, down, render_view_half_fov_short_tan(view), viewport);
}

transformf_t
render_view_pose(const render_view_t* view) {
    const viewport_quarter_axes_t axes = viewport_quarter_axes(view->viewport.quarter);
    const vec3f_t up = vec3f_scale(camera_axis(view, axes.x_down, axes.y_down), -1.0F);
    return transformf_looking(view->position, view->forward, up);
}

float
render_view_half_fov_short_tan(const render_view_t* view) {
    const int shorter = view->viewport.width < view->viewport.height ? view->viewport.width : view->viewport.height;
    return (float)shorter / (2.0F * view->lens.fx);
}

void
render_view_set_shift(render_view_t* view, vec2f_t shift) {
    view->shift = shift;
    render_view_refit(view, view->viewport);
}

#define SAME_BYTES(field) (memcmp(&a->field, &b->field, sizeof a->field) == 0)

bool
render_view_same_picture(const render_view_t* a, const render_view_t* b) {
    return SAME_BYTES(position) && SAME_BYTES(screen_x) && SAME_BYTES(screen_y) && SAME_BYTES(forward)
           && SAME_BYTES(lens) && a->viewport.width == b->viewport.width && a->viewport.height == b->viewport.height
           && a->viewport.quarter == b->viewport.quarter && SAME_BYTES(shift);
}
