/*
 * r3d_span_textured: r3d_texture's span fill. A triangle's u, v and light
 * level are planes set up in float once; each span steps them in fixed point,
 * u and v packed in one word. An INDEX4 span divides u and v by depth every
 * texture.divide_px pixels or more (render settings) and steps affine
 * between; 0 steps affine across the span. A tint-only span reads a scalar
 * colormap. Hued spans multiply the pattern by the interpolated vertex RGB. An INDEX4 level from
 * texture.far_level on draws untextured in one colour, its corners' mean:
 * the surface's mean lit colour. A MASK1 texture's span steps affine, skips the
 * pixels whose texel is 0 and draws the rest in its one colour.
 */
#include "render/texture/r3d_texture.h"

#include <stdbool.h>
#include <stdint.h>

#include "collections/bits.h"
#include "image/pixel/rgb565.h"
#include "math/scalar/mathf.h"
#include "math/scalar/mathi.h"
#include "profile/frame_laps.h"
#include "render/code_layout.h"
#include "render/path/r3d_path.h"
#include "render/texture/r3d_span_textured_internal.h"

/* u and v walk as 8.8 texels, packed u high and v low in one word; a carry
 * out of v moves u by 1/256 texel. 8 integer bits wrap at 256 texels, a
 * multiple of every level's side. */
#define UV_FRAC      8
#define UV_ONE       (1 << UV_FRAC)
#define UV_WRAP      256.0F
#define UV_HALF_BITS 16
#define UV_LOW_MASK  0xFFFFU
#define U_INT_SHIFT  (UV_HALF_BITS + UV_FRAC)
#define V_INT_SHIFT  UV_FRAC
#define NIBBLE_BITS  4
#define NIBBLE_MASK  0xFU
#define MASK1_KEPT   1 /* the colour a kept MASK1 texel draws */
#define LIGHT_FRAC   R3D_SPAN_COLOR_FRAC_BITS
#define LIGHT_FIELD  16
#define LIGHT_MASK   UINT16_MAX
#define LEVEL_FRAC   16
#define LEVEL_MAX    ((R3D_TEXTURE_LIGHT_LEVELS - 1) << LEVEL_FRAC)
#define LEVEL_HALF   (1U << (LEVEL_FRAC - 1))
#define RGB_MAX      (UINT8_MAX << LIGHT_FRAC)
#define PRODUCT_UNIT (R3D_TEXTURE_ONE << LIGHT_FRAC)
#define PRODUCT_C5   (PRODUCT_UNIT * (UINT8_MAX + 1U) / (RGB565_C5_MAX + 1U))
#define PRODUCT_G6   (PRODUCT_UNIT * (UINT8_MAX + 1U) / (RGB565_G6_MAX + 1U))
/* Affine bends u and v by about the triangle's texel extent times the
 * relative spread of its inverse depth, divided by this. */
#define BEND_SPREAD  4.0F

/* 1 / n for every segment length n, so a span's short last segment costs no divide. */
#define INVERSE_1(n) (1.0F / (float)(n)),
#define INVERSE_8(n)                                                                                                   \
    INVERSE_1(n)                                                                                                       \
    INVERSE_1((n) + 1)                                                                                                 \
    INVERSE_1((n) + 2) INVERSE_1((n) + 3) INVERSE_1((n) + 4) INVERSE_1((n) + 5) INVERSE_1((n) + 6) INVERSE_1((n) + 7)
static const float segment_inverse[] = {0.0F, INVERSE_8(1) INVERSE_8(9) INVERSE_8(17) INVERSE_8(25)};
_Static_assert(sizeof segment_inverse / sizeof segment_inverse[0] == RENDER_TEXTURE_DIVIDE_PX_MAX + 1,
               "an inverse for every segment length");

_Static_assert(RENDER_TEXTURE_LEVEL_MAX == R3D_TEXTURE_LEVELS_MAX - 1, "texture.far_level can name every level");
_Static_assert(RGB_MAX <= LIGHT_MASK, "packed light covers a colour channel");
_Static_assert((1 << (UV_HALF_BITS - UV_FRAC)) == (int)UV_WRAP, "u and v wrap at their integer bits");

R3D_PATH(cut, "texture.cut");
R3D_PATH(divided, "texture.divided");
R3D_PATH(affine, "texture.affine");
R3D_PATH(far, "texture.far");

static inline float
plane_at(const r3d_span_plane_t* p, float x, float y) {
    return mathf_dot2c(p->dx, x, p->dy, y, p->base);
}

/* The mip level a sampler reads: level 0's side over its side, in powers of two. */
static inline int
sampler_level(const r3d_span_texture_sampler_t* sampler) {
    return (int)sampler->texture->size_log2 - __builtin_ctz(sampler->mask + 1U);
}

/* The values a span carries from one segment to the next. */
typedef struct {
    int32_t z, dz;
    uint32_t uv, duv;
    uint32_t rg, drg;
    uint32_t blue, dblue;
} carry_t;

/* The texel under `uv`, counted row-major across the level. */
static inline __attribute__((always_inline)) uint32_t
texel_offset(const r3d_span_texture_sampler_t* s, uint32_t uv) {
    return ((uv >> s->v_shift) & s->row_mask) | ((uv >> U_INT_SHIFT) & s->mask);
}

static inline __attribute__((always_inline)) uint32_t
texel(const r3d_span_texture_sampler_t* s, uint32_t uv) {
    const uint32_t o = texel_offset(s, uv);
    return (uint32_t)(s->texels[o >> 1] >> ((o & 1U) * NIBBLE_BITS)) & NIBBLE_MASK;
}

static inline __attribute__((always_inline)) bool
kept(const r3d_span_texture_sampler_t* s, uint32_t uv) {
    return bits8_get(s->texels, texel_offset(s, uv));
}

static inline __attribute__((always_inline)) void
fill_with(uint16_t* depth, uint16_t* color, int count, const carry_t* c, const r3d_span_texture_sampler_t* s,
          bool masked, bool tint_only) {
    int32_t z = c->z;
    uint32_t uv = c->uv;
    uint32_t rg = c->rg;
    uint32_t blue = tint_only ? 0U : c->blue;
    const int32_t dz = c->dz;
    const uint32_t duv = c->duv;
    const uint32_t drg = c->drg;
    const uint32_t dblue = tint_only ? 0U : c->dblue;
    const uint16_t (*colormap)[R3D_TEXTURE_COLOURS] = s->texture->colormap;
    const uint8_t (*palette)[R3D_TEXTURE_PALETTE_STRIDE] = s->texture->palette;
    for (int i = 0; i < count; i++) {
        const uint16_t zq = (uint16_t)(z >> R3D_DEPTH_SHIFT);
        if (zq > depth[i] && (!masked || kept(s, uv))) {
            const uint32_t index = masked ? MASK1_KEPT : texel(s, uv);
            depth[i] = zq;
            if (tint_only) {
                color[i] = colormap[rg >> LEVEL_FRAC][index];
            } else {
                const uint8_t* p = palette[index];
                const uint8_t r = (uint8_t)mathi_min((int)(p[0] * (rg & LIGHT_MASK) / PRODUCT_C5), RGB565_C5_MAX);
                const uint8_t g = (uint8_t)mathi_min((int)(p[1] * (rg >> LIGHT_FIELD) / PRODUCT_G6), RGB565_G6_MAX);
                const uint8_t b = (uint8_t)mathi_min((int)(p[2] * blue / PRODUCT_C5), RGB565_C5_MAX);
                color[i] = rgb565be_pack(r, g, b);
            }
        }
        z += dz;
        uv += duv;
        rg += drg;
        if (!tint_only) {
            blue += dblue;
        }
    }
}

static __attribute__((noinline)) void
fill_colormap(uint16_t* depth, uint16_t* color, int count, const carry_t* c, const r3d_span_texture_sampler_t* s) {
    fill_with(depth, color, count, c, s, false, true);
}

static __attribute__((noinline)) void
fill_hued(uint16_t* depth, uint16_t* color, int count, const carry_t* c, const r3d_span_texture_sampler_t* s) {
    fill_with(depth, color, count, c, s, false, false);
}

/* At the flash tail: a cut texture is rare beside a plain one. */
static RENDER_TAIL_ATTR __attribute__((noinline)) void
fill_masked(uint16_t* depth, uint16_t* color, int count, const carry_t* c, const r3d_span_texture_sampler_t* s) {
    fill_with(depth, color, count, c, s, true, false);
}

/* u as 8.8, wrapped into [0, UV_WRAP) first so the half word holds it. */
static inline int32_t
fixed_uv(float u) {
    /* Library call: fmodf only past MATHF_REPEAT_FAST_QUOTIENT. A span start
     * wraps u and v once, never per pixel. */
    const float wrapped = mathf_repeat(u, UV_WRAP);
    return (int32_t)(wrapped * (float)UV_ONE) & (int32_t)UV_LOW_MASK;
}

static inline uint32_t
pack_uv(int32_t u, int32_t v) {
    return ((uint32_t)u << UV_HALF_BITS) + (uint32_t)v;
}

/* The carry at a span's first pixel, `first` to `last` on row `y`; its u
 * and v only when the span steps affine, as fill_divided() sets its own. */
static inline __attribute__((always_inline)) void
span_carry(const r3d_span_texture_setup_t* su, int y, int first, int last, bool affine, carry_t* c) {
    const float fx = (float)(first - su->x0);
    const float fy = (float)(y - su->y0);
    const int steps = last - first;
    c->z = (int32_t)mathf_clamp(plane_at(&su->z, fx, fy), -2.0e9F, 2.0e9F);
    c->dz = (int32_t)su->z.dx;
    r3d_span_clamp_to(su->depth_max, steps, &c->z, &c->dz);
    if (!affine) {
        c->uv = 0;
        c->duv = 0;
        return;
    }
    c->uv = pack_uv(fixed_uv(plane_at(&su->s, fx, fy)), fixed_uv(plane_at(&su->t, fx, fy)));
    c->duv = pack_uv((int32_t)(su->s.dx * (float)UV_ONE), 0) + (uint32_t)(int32_t)(su->t.dx * (float)UV_ONE);
}

static inline __attribute__((always_inline)) void
span_channel(const r3d_span_plane_t* p, float x, float row, int steps, float max, int32_t* level, int32_t* delta) {
    const float start = plane_at(p, x, row);
    const float end = fmaf(p->dx, (float)steps, start);
    const float lo = mathf_clamp(start, 0.0F, max);
    const float hi = mathf_clamp(end, 0.0F, max);
    *level = (int32_t)lo;
    *delta = steps == 0 ? 0 : (int32_t)(start != lo || end != hi ? (hi - lo) / (float)steps : p->dx);
}

/* Signed steps add modulo 2^32. With each component in range at both
 * ends, the sum equals the independently stepped fields. */
static inline __attribute__((always_inline)) void
span_light(const r3d_span_texture_setup_t* su, int y, int first, int last, carry_t* c) {
    const float x = (float)(first - su->x0);
    const float row = (float)(y - su->y0);
    const int steps = last - first;
    int32_t level[R3D_TEXTURE_TINT_RGB], delta[R3D_TEXTURE_TINT_RGB];
    if (su->tint_only) {
        span_channel(&su->light[0], x, row, steps, LEVEL_MAX, &level[0], &delta[0]);
        c->rg = (uint32_t)level[0] + LEVEL_HALF;
        c->drg = (uint32_t)delta[0];
        c->blue = 0;
        c->dblue = 0;
        return;
    }
    for (unsigned k = 0; k < R3D_TEXTURE_TINT_RGB; k++) {
        span_channel(&su->light[k], x, row, steps, RGB_MAX, &level[k], &delta[k]);
    }
    c->rg = (uint32_t)level[0] | ((uint32_t)level[1] << LIGHT_FIELD);
    c->drg = (uint32_t)delta[0] + ((uint32_t)delta[1] << LIGHT_FIELD);
    c->blue = (uint32_t)level[2];
    c->dblue = (uint32_t)delta[2];
}

/* Wrap u and v once, then aim each fixed-point segment at the next unwrapped divide.
 * Keep segment bounds and UV packing in the IRAM loop. */
static RENDER_DIVIDE_ATTR __attribute__((noinline, flatten)) void
fill_divided(const r3d_span_texture_setup_t* su, uint16_t* depth, uint16_t* color, int count, carry_t* c, float s,
             float t, float q) {
    float r = mathf_recip_approx(q);
    float u_at = s * r * (float)UV_ONE;
    float v_at = t * r * (float)UV_ONE;
    c->uv = pack_uv(fixed_uv(s * r), fixed_uv(t * r));
    const __typeof__(&fill_hued) fill = su->tint_only ? fill_colormap : fill_hued;
    for (int done = 0; done < count;) {
        const int n = mathi_min(su->divide, count - done);
        const float steps = (float)n;
        const float inverse = segment_inverse[n];
        s = fmaf(su->s.dx, steps, s);
        t = fmaf(su->t.dx, steps, t);
        q = fmaf(su->q.dx, steps, q);
        r = mathf_recip_approx(q);
        const int32_t du = (int32_t)(fmaf(s * r, (float)UV_ONE, -u_at) * inverse);
        const int32_t dv = (int32_t)(fmaf(t * r, (float)UV_ONE, -v_at) * inverse);
        c->duv = pack_uv(du, 0) + (uint32_t)dv;
        fill(depth + done, color + done, n, c, &su->sampler);
        c->z += c->dz * n;
        c->uv += c->duv * (uint32_t)n;
        c->rg += c->drg * (uint32_t)n;
        if (!su->tint_only) {
            c->blue += c->dblue * (uint32_t)n;
        }
        u_at += (float)(du * n);
        v_at += (float)(dv * n);
        done += n;
    }
}

/* The target's writers over each run of kept MASK1 texels in the span the
 * carry `c` starts: a hole leaves its pixel, so no writer sees it, even
 * where the stored depth ties the card's. */
static inline __attribute__((always_inline)) void
write_kept_runs(const r3d_span_target_t* target, const r3d_span_texture_sampler_t* s, int y, int first, int last,
                const carry_t* c) {
    uint32_t uv = c->uv;
    int start = first;
    bool in_run = false;
    for (int x = first; x <= last; x++, uv += c->duv) {
        const bool k = kept(s, uv);
        if (k && !in_run) {
            start = x;
        } else if (!k && in_run) {
            r3d_span_write(target, y, start, x - 1, c->z + (c->dz * (start - first)), c->dz);
        }
        in_run = k;
    }
    if (in_run) {
        r3d_span_write(target, y, start, last, c->z + (c->dz * (start - first)), c->dz);
    }
}

/* What a row walk does with each span. */
typedef enum {
    WALK_FILL,    /* the INDEX4 fill, affine */
    WALK_DIVIDED, /* the INDEX4 fill, dividing by depth */
    WALK_CUT,     /* the MASK1 fill: kept texels only */
    WALK_WRITE,   /* the target's writers over what a fill walk drew */
} walk_t;

static inline __attribute__((always_inline)) void
walk_span(const r3d_span_target_t* target, const r3d_span_texture_setup_t* su, int y, int first, int last,
          walk_t walk) {
    carry_t c;
    span_carry(su, y, first, last, walk != WALK_DIVIDED, &c);
    if (walk == WALK_WRITE) {
        if (su->sampler.texture->format == R3D_TEXTURE_MASK1) {
            write_kept_runs(target, &su->sampler, y, first, last, &c);
        } else {
            r3d_span_write(target, y, first, last, c.z, c.dz);
        }
        return;
    }
    span_light(su, y, first, last, &c);
    const r3d_span_row_t row = r3d_span_row(target, y);
    if (walk == WALK_CUT) {
        fill_masked(row.depth + first, row.color + first, last - first + 1, &c, &su->sampler);
    } else if (walk == WALK_DIVIDED) {
        const float fx = (float)(first - su->qx0);
        const float fy = (float)(y - su->qy0);
        fill_divided(su, row.depth + first, row.color + first, last - first + 1, &c, plane_at(&su->s, fx, fy),
                     plane_at(&su->t, fx, fy), plane_at(&su->q, fx, fy));
    } else if (su->tint_only) {
        fill_colormap(row.depth + first, row.color + first, last - first + 1, &c, &su->sampler);
    } else {
        fill_hued(row.depth + first, row.color + first, last - first + 1, &c, &su->sampler);
    }
}

/* The level a pixel steps about one texel of: floor(log2) of the longest
 * texel step, in level-0 texels, so the first level whose next one would
 * need a step of 2^(level + 1) or more. */
static int
pick_level(const r3d_span_texture_setup_t* su, const r3d_texture_t* texture) {
    const float dudx = su->s.dx;
    const float dvdx = su->t.dx;
    const float dudy = su->s.dy;
    const float dvdy = su->t.dy;
    const float rho2 = mathf_max(vec2f_dot((vec2f_t){dudx, dvdx}, (vec2f_t){dudx, dvdx}),
                                 vec2f_dot((vec2f_t){dudy, dvdy}, (vec2f_t){dudy, dvdy}));
    int level = 0;
    while (level + 1 < texture->levels && rho2 >= (float)(1U << (2 * (level + 1)))) {
        level++;
    }
    return level;
}

/* Whether mip `level` is an INDEX4 level from target->texture_far_level on
 * (0: none), drawn untextured. */
static inline bool
is_far(const r3d_span_target_t* target, const r3d_texture_t* texture, int level) {
    const int far = target->texture_far_level;
    return texture->format == R3D_TEXTURE_INDEX4 && far != 0 && level >= far;
}

/* What set_up() left: nothing to draw, a far level for r3d_span_triangle_mean(), or
 * `su` set up. */
typedef enum { SET_UP_EMPTY, SET_UP_FAR, SET_UP_DONE } set_up_result_t;

RENDER_TAIL_ATTR int
r3d_texture_segment_px(int divide_px, float affine_bend, float extent, float z_near, float z_far, float side) {
    const float bent = extent * (z_near - z_far);
    const float allowed = affine_bend * BEND_SPREAD * z_far;
    if (divide_px <= 0 || bent <= allowed) {
        return 0;
    }
    /* A segment of n pixels bends by (n / side)^2 of the whole: double n while that stays allowed. */
    int divide = divide_px;
    while (divide * 2 <= RENDER_TEXTURE_DIVIDE_PX_MAX && bent * (float)(4 * divide * divide) <= allowed * side * side) {
        divide *= 2;
    }
    return divide;
}

/* Use the unclipped box so every window picks the same divide interval.
 * The planes use u q and v q relative to vertex 0's tile to preserve fractions in far tiles.
 * Keep tile reduction and fused plane setup together at the flash tail. */
static RENDER_TAIL_ATTR __attribute__((noinline, flatten)) void
set_up_divide(const r3d_span_target_t* target, const r3d_span_vertex_t* const v[R3D_SPAN_CORNERS],
              const vec2f_t uv[R3D_SPAN_CORNERS], const r3d_texture_t* texture, recti_t whole,
              r3d_span_texture_setup_t* su) {
    const float z_near = mathf_max(v[0]->z, mathf_max(v[1]->z, v[2]->z));
    const float z_far = mathf_min(v[0]->z, mathf_min(v[1]->z, v[2]->z));
    const float side = (float)mathi_max(whole.w, whole.h);
    const float extent =
        mathf_max(mathf_abs(su->s.dx) + mathf_abs(su->t.dx), mathf_abs(su->s.dy) + mathf_abs(su->t.dy)) * side;
    su->divide = r3d_texture_segment_px(target->texture_divide_px,
                                        (float)target->texture_bend_steps * (1.0F / (float)RENDER_TEXTURE_BEND_STEPS),
                                        extent, z_near, z_far, side);
    r3d_span_frame_t f;
    if (su->divide == 0 || !r3d_span_frame_of(v[0], v[1], v[2], whole.x, whole.y, &f)) {
        su->divide = 0;
        return;
    }
    /* The level's side over level 0's: the scale set_up() gave u and v. */
    const float scale = 1.0F / (float)(1U << sampler_level(&su->sampler));
    /* The start of the tile holding vertex 0. */
    const float tile = (float)(1U << texture->size_log2);
    const vec2f_t origin = {uv[0].x - mathf_repeat(uv[0].x, tile), uv[0].y - mathf_repeat(uv[0].y, tile)};
    float s_q[R3D_SPAN_CORNERS];
    float t_q[R3D_SPAN_CORNERS];
    for (int i = 0; i < R3D_SPAN_CORNERS; i++) {
        s_q[i] = (uv[i].x - origin.x) * scale;
        t_q[i] = (uv[i].y - origin.y) * scale;
    }
    su->qx0 = whole.x;
    su->qy0 = whole.y;
    su->q = r3d_span_plane_of(&f, v[0]->z, v[1]->z, v[2]->z);
    const float s0 = s_q[0] * v[0]->z;
    su->s = r3d_span_plane_from_differences(&f, s0, fmaf(s_q[1], v[1]->z, -s0), fmaf(s_q[2], v[2]->z, -s0));
    const float t0 = t_q[0] * v[0]->z;
    su->t = r3d_span_plane_from_differences(&f, t0, fmaf(t_q[1], v[1]->z, -t0), fmaf(t_q[2], v[2]->z, -t0));
}

/* Anchor the planes to the triangle's first visible pixel on a full canvas.
 * A window-dependent origin rounds the depth and light differently at a split. */
static __attribute__((noinline)) set_up_result_t
set_up(const r3d_span_target_t* target, const r3d_span_vertex_t* const v[R3D_SPAN_CORNERS],
       const vec2f_t uv[R3D_SPAN_CORNERS], const r3d_texture_t* texture, recti_t whole, bool tint_only,
       r3d_span_texture_setup_t* su) {
    const int x0 = mathi_max(whole.x, 0);
    const int y0 = mathi_max(whole.y, 0);
    r3d_span_frame_t f;
    if (!r3d_span_frame_of(v[0], v[1], v[2], x0, y0, &f)) {
        return SET_UP_EMPTY;
    }
    su->s = r3d_span_plane_of(&f, uv[0].x, uv[1].x, uv[2].x);
    su->t = r3d_span_plane_of(&f, uv[0].y, uv[1].y, uv[2].y);
    const int level = pick_level(su, texture);
    if (is_far(target, texture, level)) {
        R3D_PATH_HIT(far);
        return SET_UP_FAR;
    }
    su->x0 = x0;
    su->y0 = y0;
    const float depth_scale = (float)R3D_SPAN_DEPTH_MAX;
    su->z = r3d_span_plane_scaled(&f, v[0]->z, v[1]->z, v[2]->z, depth_scale);
    su->depth_max = R3D_SPAN_DEPTH_MAX;
    if (target->skip_hidden) {
        su->depth_max = r3d_span_depth_cap_max(r3d_span_depth_cap(v[0], v[1], v[2]));
    }
    const float scale = 1.0F / (float)(1U << level);
    su->s = (r3d_span_plane_t){su->s.base * scale, su->s.dx * scale, su->s.dy * scale};
    su->t = (r3d_span_plane_t){su->t.base * scale, su->t.dx * scale, su->t.dy * scale};
    const int side_log2 = texture->size_log2 - level;
    const uint32_t mask = (1U << side_log2) - 1U;
    su->sampler = (r3d_span_texture_sampler_t){texture->texels[level], mask, mask << side_log2,
                                               (uint32_t)(V_INT_SHIFT - side_log2), texture};
    su->tint_only = tint_only && texture->format == R3D_TEXTURE_INDEX4;
    const float rgb[R3D_TEXTURE_TINT_RGB][R3D_SPAN_CORNERS] = {
        {v[0]->r, v[1]->r, v[2]->r},
        {v[0]->g, v[1]->g, v[2]->g},
        {v[0]->b, v[1]->b, v[2]->b},
    };
    if (su->tint_only) {
        const float* light = rgb[texture->tint_channel];
        su->light[0] = r3d_span_plane_scaled(&f, light[0], light[1], light[2], (float)LEVEL_MAX / UINT8_MAX);
    } else {
        for (unsigned k = 0; k < R3D_TEXTURE_TINT_RGB; k++) {
            su->light[k] = r3d_span_plane_scaled(&f, rgb[k][0], rgb[k][1], rgb[k][2], R3D_SPAN_COLOR_SCALE);
        }
    }
    return SET_UP_DONE;
}

/* r3d_span's walk: the long edge v0-v2 runs the whole height, and v1 lies
 * right of it when v0-v1-v2 winds positive; the short edge is v0-v1 above
 * v1's row and v1-v2 from it. */
static inline __attribute__((always_inline)) void
walk_rows(const r3d_span_target_t* target, const r3d_span_texture_setup_t* su, recti_t box, const r3d_span_vertex_t* v0,
          const r3d_span_vertex_t* v1, const r3d_span_vertex_t* v2, bool long_on_left, walk_t walk) {
    const int end = recti_bottom(box);
    const int split = mathi_clamp(r3d_span_first_centre(v1->y), box.y, end);
    const int last_column = target->rows.attachment[GFX_ATTACHMENT_COLOR].width - 1;
    r3d_span_walk_edge_t long_edge = r3d_span_walk_edge_at(v0, v2, box.y);
    r3d_span_walk_edge_t short_edge =
        box.y < split ? r3d_span_walk_edge_at(v0, v1, box.y) : r3d_span_walk_edge_at(v1, v2, box.y);
    for (int y = box.y; y < end; y++) {
        if (y == split && box.y < split) {
            short_edge = r3d_span_walk_edge_at(v1, v2, y);
        }
        const r3d_span_walk_edge_t* left = long_on_left ? &long_edge : &short_edge;
        const r3d_span_walk_edge_t* right = long_on_left ? &short_edge : &long_edge;
        const int first = mathi_max(left->q, 0);
        const int last = mathi_min(right->q - 1, last_column);
        if (first <= last) {
            walk_span(target, su, y, first, last, walk);
        }
        r3d_span_walk_edge_step(&long_edge);
        r3d_span_walk_edge_step(&short_edge);
    }
}

/* Keep edge stepping and span carry setup in the plain row loop. */
static __attribute__((noinline, flatten)) void
walk_plain(const r3d_span_target_t* target, const r3d_span_texture_setup_t* su, recti_t box,
           const r3d_span_vertex_t* v0, const r3d_span_vertex_t* v1, const r3d_span_vertex_t* v2, bool long_on_left) {
    walk_rows(target, su, box, v0, v1, v2, long_on_left, WALK_FILL);
}

/* In IRAM (RENDER_DIVIDE_ATTR). */
static RENDER_DIVIDE_ATTR __attribute__((noinline)) void
walk_divided(const r3d_span_target_t* target, const r3d_span_texture_setup_t* su, recti_t box,
             const r3d_span_vertex_t* v0, const r3d_span_vertex_t* v1, const r3d_span_vertex_t* v2, bool long_on_left) {
    walk_rows(target, su, box, v0, v1, v2, long_on_left, WALK_DIVIDED);
}

/* Keep edge stepping and span carry setup in the row loop beside fill_masked() at the flash tail. */
static RENDER_TAIL_ATTR __attribute__((noinline, flatten)) void
walk_cut(const r3d_span_target_t* target, const r3d_span_texture_setup_t* su, recti_t box, const r3d_span_vertex_t* v0,
         const r3d_span_vertex_t* v1, const r3d_span_vertex_t* v2, bool long_on_left) {
    walk_rows(target, su, box, v0, v1, v2, long_on_left, WALK_CUT);
}

/* After the fill, as r3d_span's writers: each pixel's depth is then the
 * triangle's where it drew. At the flash tail: only debug views write. */
static RENDER_TAIL_ATTR __attribute__((noinline, cold)) void
walk_writers(const r3d_span_target_t* target, const r3d_span_texture_setup_t* su, recti_t box,
             const r3d_span_vertex_t* v0, const r3d_span_vertex_t* v1, const r3d_span_vertex_t* v2, bool long_on_left) {
    walk_rows(target, su, box, v0, v1, v2, long_on_left, WALK_WRITE);
}

/* Whether a triangle with window box `box` and doubled area `area2` draws
 * nothing: off the window, degenerate, or past a debug stop. */
static inline bool
draws_nothing(recti_t box, int32_t area2) {
    return recti_is_empty(box) || area2 == 0 || r3d_span_stop_after != 0;
}

/* Sets up `texture` over the triangle, then walks its rows: the INDEX4
 * fill or MASK1's cut, then the target's writers over what it drew. An
 * INDEX4 level from far_level on returns false, set up no further. */
bool
r3d_span_textured_fill_with(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                            const r3d_span_vertex_t* c, const vec2f_t uv[R3D_SPAN_CORNERS],
                            const r3d_texture_t* texture, bool tint_only, r3d_span_texture_setup_t* su) {
    const recti_t whole = r3d_span_extent_limits(a, b, c, 0, 0).centres;
    const recti_t box = r3d_span_window_box(target, whole);
    const int32_t area2 = r3d_span_area2(a, b, c);
    if (draws_nothing(box, area2)) {
        return true;
    }
    const r3d_span_vertex_t* const corners[R3D_SPAN_CORNERS] = {a, b, c};
    const set_up_result_t set = set_up(target, corners, uv, texture, whole, tint_only, su);
    if (set != SET_UP_DONE) {
        return set == SET_UP_EMPTY;
    }
    const r3d_span_vertex_t* v0 = a;
    const r3d_span_vertex_t* v1 = b;
    const r3d_span_vertex_t* v2 = c;
    const bool long_on_left = (area2 > 0) != r3d_span_sort_by_y(&v0, &v1, &v2);
    FRAME_LAP("r3d.draw.fill");
    if (texture->format == R3D_TEXTURE_MASK1) {
        R3D_PATH_HIT(cut);
        walk_cut(target, su, box, v0, v1, v2, long_on_left);
    } else {
        /* A triangle no wider than one segment steps affine: its bend is at
         * most one segment's. */
        su->divide = 0;
        if (target->texture_divide_px != 0 && mathi_max(whole.w, whole.h) > target->texture_divide_px) {
            set_up_divide(target, corners, uv, texture, whole, su);
        }
        if (su->divide != 0) {
            R3D_PATH_HIT(divided);
            walk_divided(target, su, box, v0, v1, v2, long_on_left);
        } else {
            R3D_PATH_HIT(affine);
            walk_plain(target, su, box, v0, v1, v2, long_on_left);
        }
    }
    if (target->writer_count != 0) {
        walk_writers(target, su, box, v0, v1, v2, long_on_left);
    }
    return true;
}

bool
r3d_span_textured_fill(const r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b,
                       const r3d_span_vertex_t* c, const vec2f_t uv[R3D_SPAN_CORNERS], const r3d_texture_t* texture) {
    r3d_span_texture_setup_t setup;
    return r3d_span_textured_fill_with(target, a, b, c, uv, texture, false, &setup);
}
