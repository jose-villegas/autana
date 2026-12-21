/* r3d_batch: decoding a batch's packed copies (docs/assets/formats/SCNE.md#batches). */
#include "render/batch/r3d_batch.h"

#include "math/linear/mat3f.h"
#include "math/linear/quatf.h"
#include "math/scalar/mathf.h"
#include "render/path/r3d_path.h"
#include "render/r3d_pipeline.h"

R3D_PATH(translate, "batch.translate");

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

spheref_t
r3d_batch_chunk_sphere(const r3d_batch_t* batch, int chunk) {
    return (spheref_t){batch->chunks[chunk].centre,
                       batch->chunks[chunk].reach + mathf_max(batch->copy_radius, batch->far_radius)};
}

void
r3d_batch_copy_mesh(const r3d_batch_t* batch, const r3d_lit_mesh_t* mesh, int copy, r3d_lit_mesh_t* out) {
    *out = *mesh;
    const uint32_t stride = mesh == batch->far ? r3d_lit_mesh_colour_stride(mesh) : batch->colour_stride;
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

void
r3d_batch_copy_place(const r3d_batch_draw_t* draw, r3d_lens_t* lens) {
    const r3d_copy_turn_t* turn = &draw->batch->turns[draw->copy];
    if (draw->instance.model == NULL && turn->largest == 3 && turn->rotation.x == 0 && turn->rotation.y == 0
        && turn->rotation.z == 0) {
        R3D_PATH_HIT(translate);
        const vec3f_t position = r3d_batch_copy_position(draw->batch, draw->copy);
        const vec3f_t ticks = vec3f_scale(position, (float)draw->instance.mesh->position_scale);
        /* Match mat4f_post_mul_affine: add the translation after the dot product. */
        for (int r = 0; r < MAT3F_AXES; r++) {
            float* row = lens->m.m[r];
            row[MAT3F_AXES] += vec3f_dot((vec3f_t){row[0], row[1], row[2]}, ticks);
        }
        return;
    }
    mat4f_t model = r3d_batch_copy_model(draw->batch, draw->copy);
    if (draw->instance.model != NULL) {
        mat4f_pre_mul_affine(draw->instance.model, &model);
    }
    r3d_lens_place(lens, &model, draw->instance.mesh->position_scale);
}
