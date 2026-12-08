/*
 * vec3_template: the three-component vector for one number type; see
 * docs/math/Conventions.md#templates for the macro arguments. normalize needs a square root and
 * a divide, so it is a macro of its own, for the types that have them. Its
 * swizzles are vec_swizzle_template.h's.
 */
#pragma once

#include <stdbool.h>

#include "math/linear/constant_template.h"

#include "math/linear/vec_ops_template.h"
#include "math/linear/vec_swizzle_template.h"

#define MATH_DEFINE_VEC3(P, T, W, OPS)                                                                                 \
                                                                                                                       \
    typedef struct {                                                                                                   \
        T x, y, z;                                                                                                     \
    } P##_t;                                                                                                           \
                                                                                                                       \
    /* zero = (0, 0, 0). */                                                                                            \
    MATH_DEFINE_CONSTANT(P, zero, OPS##_zero(), OPS##_zero(), OPS##_zero())                                            \
                                                                                                                       \
    /* one = (1, 1, 1). */                                                                                             \
    MATH_DEFINE_CONSTANT(P, one, OPS##_one(), OPS##_one(), OPS##_one())                                                \
                                                                                                                       \
    /* unit_x = (1, 0, 0). */                                                                                          \
    MATH_DEFINE_CONSTANT(P, unit_x, OPS##_one(), OPS##_zero(), OPS##_zero())                                           \
                                                                                                                       \
    /* right = (1, 0, 0). */                                                                                           \
    MATH_DEFINE_CONSTANT_ALIAS(P, right, unit_x)                                                                       \
                                                                                                                       \
    /* left = (-1, 0, 0). */                                                                                           \
    MATH_DEFINE_CONSTANT(P, left, OPS##_neg(OPS##_one()), OPS##_zero(), OPS##_zero())                                  \
                                                                                                                       \
    /* unit_y = (0, 1, 0). */                                                                                          \
    MATH_DEFINE_CONSTANT(P, unit_y, OPS##_zero(), OPS##_one(), OPS##_zero())                                           \
                                                                                                                       \
    /* up = (0, 1, 0). */                                                                                              \
    MATH_DEFINE_CONSTANT_ALIAS(P, up, unit_y)                                                                          \
                                                                                                                       \
    /* down = (0, -1, 0). */                                                                                           \
    MATH_DEFINE_CONSTANT(P, down, OPS##_zero(), OPS##_neg(OPS##_one()), OPS##_zero())                                  \
                                                                                                                       \
    /* unit_z = (0, 0, 1). */                                                                                          \
    MATH_DEFINE_CONSTANT(P, unit_z, OPS##_zero(), OPS##_zero(), OPS##_one())                                           \
                                                                                                                       \
    /* forward = (0, 0, 1). */                                                                                         \
    MATH_DEFINE_CONSTANT_ALIAS(P, forward, unit_z)                                                                     \
                                                                                                                       \
    /* back = (0, 0, -1). */                                                                                           \
    MATH_DEFINE_CONSTANT(P, back, OPS##_zero(), OPS##_zero(), OPS##_neg(OPS##_one()))                                  \
                                                                                                                       \
    MATH_DEFINE_VEC_OPS(P, OPS, 3)                                                                                     \
                                                                                                                       \
    /* a * s = (ax*s, ay*s, az*s), in the number type's own units (Q16.16 for fixed). */                               \
    static inline P##_t P##_scale(P##_t a, T s) {                                                                      \
        return (P##_t){OPS##_mul(a.x, s), OPS##_mul(a.y, s), OPS##_mul(a.z, s)};                                       \
    }                                                                                                                  \
                                                                                                                       \
    /* dot = ax*bx + ay*by + az*bz, summed in the wide type W so integer products cannot wrap. */                      \
    static inline W P##_dot(P##_t a, P##_t b) {                                                                        \
        return OPS##_wmadd(a.z, b.z, OPS##_wmadd(a.y, b.y, OPS##_wmul(a.x, b.x)));                                     \
    }                                                                                                                  \
                                                                                                                       \
    /* equal = (ax == bx && ay == by && az == bz), exact, no tolerance. */                                             \
    static inline bool P##_equal(P##_t a, P##_t b) { return a.x == b.x && a.y == b.y && a.z == b.z; }                  \
                                                                                                                       \
    /* Right-handed: a x b = (ay*bz - az*by, az*bx - ax*bz, ax*by - ay*bx) */                                          \
    static inline P##_t P##_cross(P##_t a, P##_t b) {                                                                  \
        return (P##_t){OPS##_diff_products(a.y, b.z, a.z, b.y), OPS##_diff_products(a.z, b.x, a.x, b.z),               \
                       OPS##_diff_products(a.x, b.y, a.y, b.x)};                                                       \
    }                                                                                                                  \
                                                                                                                       \
    /* P_c1c2c3(v) = (v.c1, v.c2, v.c3), each c one of x, y, z. */                                                     \
    MATH_DEFINE_SWIZZLE3(P, P, 3)

#define MATH_DEFINE_VEC3_NORMALIZE(P, T, OPS)                                                                          \
    /* length = sqrt(dot(a, a)). */                                                                                    \
    static inline T P##_length(P##_t a) { return OPS##_sqrt(P##_dot(a, a)); }                                          \
                                                                                                                       \
    /* out = a/|a|, *q = t/|a|. Precondition: a is nonzero. */                                                         \
    static inline P##_t P##_normalize_divide(P##_t a, T t, T* q) {                                                     \
        const T k = OPS##_rsqrt(P##_dot(a, a));                                                                        \
        *q = OPS##_mul(t, k);                                                                                          \
        return P##_scale(a, k);                                                                                        \
    }                                                                                                                  \
                                                                                                                       \
    /* normalize = a * (1 / sqrt(dot(a, a))). Precondition: `a` is not the zero vector. */                             \
    static inline P##_t P##_normalize(P##_t a) { return P##_scale(a, OPS##_rsqrt(P##_dot(a, a))); }                    \
                                                                                                                       \
    /* reject = a - b * (dot(a, b) / dot(b, b)), a's part perpendicular to b. Precondition: b is nonzero. */           \
    static inline P##_t P##_reject(P##_t a, P##_t b) {                                                                 \
        return P##_sub(a, P##_scale(b, OPS##_div(P##_dot(a, b), P##_dot(b, b))));                                      \
    }

#define MATH_DEFINE_VEC3_MADD(P, T, OPS)                                                                               \
    static inline P##_t P##_madd(P##_t a, T scale, P##_t acc) {                                                        \
        return (P##_t){OPS##_wmadd(a.x, scale, acc.x), OPS##_wmadd(a.y, scale, acc.y),                                 \
                       OPS##_wmadd(a.z, scale, acc.z)};                                                                \
    }
