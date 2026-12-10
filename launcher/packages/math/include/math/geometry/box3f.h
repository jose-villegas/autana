/* box3f: a closed axis-aligned box of a float. */
#pragma once
#include <math.h>
#include "math/geometry/box3_template.h"
#include "math/geometry/box3s.h"
#include "math/geometry/planef.h"
#include "math/linear/mat4f.h"
#include "math/linear/vec_convert.h"

MATH_DEFINE_BOX3(box3f, vec3f, float, mathf, -INFINITY, INFINITY)
MATH_DEFINE_BOX3_REAL(box3f, vec3f, planef, float, mathf)

/* Each corner is converted with one tick = scale units. */
static inline box3f_t
box3f_from_box3s(box3s_t b, float scale) {
    return (box3f_t){vec3f_from_vec3s(b.lo, scale), vec3f_from_vec3s(b.hi, scale)};
}

/* The least box holding nonempty `b` under affine `m` (w = 1, no divide), as Arvo's box transform (docs/Citations.md#arvo-1990-aabb) bounds one:
 * the centre moved, each row's reach the sum of |m[r][k]| half_k. */
static inline box3f_t
box3f_affine(const mat4f_t* m, box3f_t b) {
    const vec3f_t centre = mat4f_apply(m, box3f_centre(b));
    const vec3f_t e = box3f_half_extent(b);
    const vec3f_t reach = {
        mathf_dot3c(mathf_abs(m->m[0][0]), e.x, mathf_abs(m->m[0][1]), e.y, mathf_abs(m->m[0][2]), e.z, 0.0F),
        mathf_dot3c(mathf_abs(m->m[1][0]), e.x, mathf_abs(m->m[1][1]), e.y, mathf_abs(m->m[1][2]), e.z, 0.0F),
        mathf_dot3c(mathf_abs(m->m[2][0]), e.x, mathf_abs(m->m[2][1]), e.y, mathf_abs(m->m[2][2]), e.z, 0.0F),
    };
    return (box3f_t){vec3f_sub(centre, reach), vec3f_add(centre, reach)};
}
