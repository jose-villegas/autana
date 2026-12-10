/* r3d_batch: decoding a batch's packed copies (docs/assets/formats/SCNE.md#batches). */
#include "render/batch/r3d_batch.h"

#include <math.h>

#include "math/linear/quatf.h"
#include "math/scalar/math_const.h"
#include "math/scalar/mathf.h"
#include "math/scalar/mathi.h"
#include "render/r3d_pipeline.h"

int
r3d_batch_chunks(int copies) {
    return (copies + R3D_BATCH_CHUNK_COPIES - 1) / R3D_BATCH_CHUNK_COPIES;
}

vec3f_t
r3d_batch_copy_position(const r3d_batch_t* batch, int copy) {
    const r3d_copy_chunk_t* chunk = &batch->chunks[copy / R3D_BATCH_CHUNK_COPIES];
    return vec3f_add(chunk->centre, vec3f_from_vec3s(batch->places[copy].offset, chunk->reach / (float)R3D_COPY_STEPS));
}

mat4f_t
r3d_batch_copy_model(const r3d_batch_t* batch, int copy) {
    const r3d_copy_turn_t* turn = &batch->turns[copy];
    const vec3f_t rest = vec3f_from_vec3s(turn->rotation, R3D_COPY_TURN_RANGE / (float)R3D_COPY_STEPS);
    return mat4f_from_trs(r3d_batch_copy_position(batch, copy), quatf_from_smallest_three(rest, turn->largest),
                          vec3f_one());
}

float
r3d_batch_copy_radius(const r3d_lit_mesh_t* mesh) {
    const spheref_t root =
        spheref_from_box(box3f_from_box3s(mesh->nodes[0].bounds, 1.0F / (float)mesh->position_scale));
    return vec3f_length(root.centre) + root.radius;
}

float
r3d_batch_cull_radius(const r3d_batch_t* batch) {
    float radius = batch->copy_radius;
    for (int i = 0; i < batch->far_count; i++) {
        radius = mathf_max(radius, batch->fars[i].radius);
    }
    return radius;
}

spheref_t
r3d_batch_chunk_sphere(const r3d_batch_t* batch, int chunk, float cull_radius) {
    return (spheref_t){batch->chunks[chunk].centre, batch->chunks[chunk].reach + cull_radius};
}

void
r3d_batch_copy_mesh(const r3d_batch_t* batch, const r3d_lit_mesh_t* mesh, int copy, r3d_lit_mesh_t* out) {
    *out = *mesh;
    uint32_t stride = batch->colour_stride;
    for (int i = 0; i < batch->far_count; i++) {
        if (mesh == batch->fars[i].mesh) {
            stride = r3d_lit_mesh_colour_stride(mesh);
            break;
        }
    }
    const uint32_t at = (uint32_t)batch->places[copy].colour_set * stride;
    if (out->colors != NULL) {
        out->colors += at;
    }
    if (out->face_colors != NULL) {
        out->face_colors += at;
    }
    if (out->back_colors != NULL) {
        out->back_colors += at;
    }
    if (out->back_face_colors != NULL) {
        out->back_face_colors += at;
    }
}

int
r3d_batch_view_cluster(vec3f_t direction, uint8_t views, bool symmetric) {
    const float y = mathf_max(0.0F, direction.y);
    if (symmetric) {
        const float elevation = atan2f(y, hypotf(direction.x, direction.z));
        return mathi_min((int)(elevation * (float)views / (MATH_PI / 2.0F)), views - 1);
    }
    const vec3f_t hemi = {direction.x, direction.z, y};
    const vec2f_t square = vec3f_dot(hemi, hemi) > 0.0F ? vec3f_octahedral(hemi) : vec2f_zero();
    const float u = (square.x + square.y) * 0.5F + 0.5F;
    const float v = (square.x - square.y) * 0.5F + 0.5F;
    const int column = mathi_min((int)(u * views), views - 1);
    const int row = mathi_min((int)(v * views), views - 1);
    return row * views + column;
}

bool
r3d_batch_far_mesh_fits(const r3d_far_t* far) {
    if (far->mesh->lod_group_count != 0 || far->mesh->curve_count != 0) {
        return false;
    }
    if (far->kind != R3D_FAR_VIEWS) {
        return true;
    }
    const int clusters = far->symmetric ? far->views : far->views * far->views;
    return clusters - 1 <= INT16_MAX && far->mesh->cluster_count == clusters;
}

static mat4f_t
copy_world_model(const r3d_batch_draw_t* draw) {
    mat4f_t model = r3d_batch_copy_model(draw->batch, draw->copy);
    if (draw->instance.model != NULL) {
        mat4f_pre_mul_affine(draw->instance.model, &model);
    }
    return model;
}

void
r3d_batch_face_far(r3d_batch_draw_t* draw, vec3f_t eye) {
    const r3d_far_t* far = &draw->batch->fars[draw->rung - 1];
    if (far->kind == R3D_FAR_CARDS) {
        return;
    }
    const mat4f_t inverse = mat4f_invert_affine(copy_world_model(draw));
    const vec3f_t local = mat4f_apply(&inverse, eye);
    if (far->kind == R3D_FAR_VIEWS) {
        draw->instance.cluster = (int16_t)r3d_batch_view_cluster(local, far->views, far->symmetric != 0);
        if (!far->symmetric) {
            return;
        }
    }
    if (local.x != 0.0F || local.z != 0.0F) {
        draw->yaw = atan2f(local.x, local.z);
    }
}

void
r3d_batch_copy_place(const r3d_batch_draw_t* draw, r3d_lens_t* lens) {
    mat4f_t model = copy_world_model(draw);
    if (draw->yaw != 0.0F) {
        const quatf_t yaw = quatf_from_axis_angle(vec3f_unit_y(), draw->yaw);
        mat4f_t turned = mat4f_from_trs(vec3f_zero(), yaw, vec3f_one());
        mat4f_pre_mul_affine(&model, &turned);
        model = turned;
    }
    r3d_lens_place(lens, &model, draw->instance.mesh->position_scale);
}
