#include "render/framegen/framegen.h"

#include <string.h>

#include "core/job.h"
#include "core/memory.h"
#include "math/scalar/mathf.h"
#include "render/r3d_span.h"
#include "render/raster_internal.h"

#define DEPTH_SCALE (1.0F / (float)R3D_DEPTH_NEAREST)
/* A warped sky pixel: farther than anything drawn, yet not a hole. */
#define DEPTH_SKY   1U
/* A source pixel that landed off the picture: no splat to widen toward. */
#define LANDED_NONE INT16_MIN
/* The cores a warp splits its source rows over, each with its own row of landings. */
#define WARP_CORES  2

bool
framegen_target_alloc(framegen_target_t* out, int width, int height) {
    const size_t bytes = (size_t)width * (size_t)height * sizeof(uint16_t);
    *out = (framegen_target_t){memory_alloc(bytes, MEMORY_APP), memory_alloc(bytes, MEMORY_APP),
                               memory_alloc(WARP_CORES * (size_t)width * sizeof(int16_t), MEMORY_FAST), width, height};
    if (out->colour == NULL || out->depth == NULL || out->landed == NULL) {
        framegen_target_free(out);
        return false;
    }
    return true;
}

void
framegen_target_free(framegen_target_t* target) {
    memory_free(target->colour);
    memory_free(target->depth);
    memory_free(target->landed);
    *target = (framegen_target_t){0};
}

/* One core's share of a warp: source rows [first, end) into the whole target. */
typedef struct {
    const uint16_t* colour;
    const uint16_t* depth;
    framegen_target_t* out;
    int first, end;
    const mat4f_t* map;
    projectf_t project;
    float depth_near; /* the drawn frame's depth scale (raster_depth_near()) */
    int16_t* above;   /* this core's: the row each source column of the row before landed on */
} warp_rows_t;

/* The map along one row, each target axis as a value at the row's first
 * pixel, its step per pixel and its gain per depth word: x and y already
 * carry the picture's centre, so x / z is the target column. */
typedef struct {
    float at[3], step[3], per_depth[3];
} row_map_t;

static void
row_map(const warp_rows_t* job, int y, float to_w, row_map_t* r) {
    const float (*m)[4] = job->map->m;
    const float u = 0.5F - job->project.cx;
    const float v = (float)y + 0.5F - job->project.cy;
    const float centre[3] = {job->project.cx, job->project.cy, 0.0F};
    for (int i = 0; i < 3; i++) {
        /* Axis i plus the centre times the z axis, so the divide lands on pixels. */
        const float du = m[i][0] + (centre[i] * m[2][0]);
        const float dv = m[i][1] + (centre[i] * m[2][1]);
        const float base = m[i][2] + (centre[i] * m[2][2]);
        const float dw = m[i][3] + (centre[i] * m[2][3]);
        r->at[i] = (du * u) + (dv * v) + base;
        r->step[i] = du;
        r->per_depth[i] = dw * to_w;
    }
}

/* The warped depth word: the sky stays the farthest, anything drawn sits above it. */
static inline uint32_t
moved_depth(uint16_t depth, float moved) {
    if (depth == R3D_DEPTH_EMPTY) {
        return DEPTH_SKY;
    }
    const uint32_t word = moved >= (float)R3D_DEPTH_NEAREST ? R3D_DEPTH_NEAREST : (uint32_t)moved;
    return word > DEPTH_SKY ? word : DEPTH_SKY + 1U;
}

/* A source pixel carried through the map: where it lands, and its inverse
 * depth's gain, not positive when it lands behind the new view. */
typedef struct {
    float px, py, inv;
} carried_t;

/* Lens space is pixels at unit depth: depth word d is the point (u, v, 1)
 * depth_near / iz, and through the map its new inverse depth is d / z. The sky
 * (d = 0) gains nothing from depth, so it only turns. No branch, so two
 * pixels' dependent chains can interleave. */
static inline carried_t
carry(const float at[3], const float per_depth[3], float d) {
    const float z = at[2] + (per_depth[2] * d);
    const float inv = mathf_recip_approx(z); /* 14 bits: a hundredth of a pixel across the picture */
    return (carried_t){(at[0] + (per_depth[0] * d)) * inv, (at[1] + (per_depth[1] * d)) * inv, inv};
}

/* Whether a carried pixel lands in front and on the picture. */
static inline bool
lands(const framegen_target_t* out, carried_t c) {
    return c.inv > 0.0F && c.px >= 0.0F && c.py >= 0.0F && c.px < (float)out->width && c.py < (float)out->height;
}

/* Writes a splat nearer than what is there; a landing also wins a tie, so a
 * widened splat never stands where a pixel landed at its depth. */
static inline void
splat(const framegen_target_t* out, size_t to, uint32_t depth, uint16_t colour, bool landing) {
    if (depth > out->depth[to] || (landing && depth == out->depth[to])) {
        out->depth[to] = (uint16_t)depth;
        out->colour[to] = colour;
    }
}

/* Writes a carried pixel where it lands when it is in front, on the picture,
 * and nearer than what is there. Where the warp stretches the picture, two
 * neighbouring source pixels land two pixels apart and leave a crack: the
 * splat widens over it toward its neighbour on the row (`left`, the column it
 * landed on) and the one above (`*above`, the row), and records its own row
 * there for the row below. Returns the column it landed on. */
static inline int
land(const framegen_target_t* out, carried_t c, uint16_t depth, uint16_t colour, int left, int16_t* above) {
    if (!lands(out, c)) {
        *above = LANDED_NONE;
        return LANDED_NONE;
    }
    const int x = (int)c.px;
    const int y = (int)c.py;
    const size_t to = ((size_t)y * (size_t)out->width) + (size_t)x;
    const uint32_t nd = moved_depth(depth, (float)depth * c.inv);
    splat(out, to, nd, colour, true);
    const bool wide = x - left == 2;
    const bool tall = y - *above == 2;
    if (wide) {
        splat(out, to - 1U, nd, colour, false);
    }
    if (tall) {
        splat(out, to - (size_t)out->width, nd, colour, false);
    }
    if (wide && tall) {
        splat(out, to - (size_t)out->width - 1U, nd, colour, false);
    }
    *above = (int16_t)y;
    return x;
}

/* Records where row `y` lands in `above`, for a core whose first row has its
 * row before on the other core. */
static void
record_rows(const warp_rows_t* job, int y, float to_w) {
    row_map_t r;
    row_map(job, y, to_w, &r);
    const uint16_t* depth = job->depth + ((size_t)y * (size_t)job->out->width);
    for (int x = 0; x < job->out->width; x++) {
        const carried_t c = carry(r.at, r.per_depth, (float)depth[x]);
        job->above[x] = lands(job->out, c) ? (int16_t)c.py : LANDED_NONE;
        for (int i = 0; i < 3; i++) {
            r.at[i] += r.step[i];
        }
    }
}

static void
warp_rows(void* ctx) {
    const warp_rows_t* job = ctx;
    const float to_w = DEPTH_SCALE / job->depth_near;
    const int width = job->out->width;
    int16_t* above = job->above;
    if (job->first > 0) {
        record_rows(job, job->first - 1, to_w);
    } else {
        for (int x = 0; x < width; x++) {
            above[x] = LANDED_NONE;
        }
    }
    for (int y = job->first; y < job->end; y++) {
        row_map_t r;
        row_map(job, y, to_w, &r);
        const uint16_t* depth = job->depth + ((size_t)y * (size_t)width);
        const uint16_t* colour = job->colour + ((size_t)y * (size_t)width);
        int x = 0;
        int left = LANDED_NONE;
        /* Two pixels a step, so one's reciprocal overlaps the other's. */
        for (; x + 1 < width; x += 2) {
            const float next[3] = {r.at[0] + r.step[0], r.at[1] + r.step[1], r.at[2] + r.step[2]};
            const carried_t a = carry(r.at, r.per_depth, (float)depth[x]);
            const carried_t b = carry(next, r.per_depth, (float)depth[x + 1]);
            left = land(job->out, a, depth[x], colour[x], left, &above[x]);
            left = land(job->out, b, depth[x + 1], colour[x + 1], left, &above[x + 1]);
            r.at[0] = next[0] + r.step[0];
            r.at[1] = next[1] + r.step[1];
            r.at[2] = next[2] + r.step[2];
        }
        if (x < width) {
            (void)land(job->out, carry(r.at, r.per_depth, (float)depth[x]), depth[x], colour[x], left, &above[x]);
        }
    }
}

void
framegen_warp(const raster_t* raster, const render_view_t* drawn, const render_view_t* now, framegen_target_t* out) {
    r3d_lens_t before;
    r3d_lens_t after;
    raster_lens(raster, drawn, 1, &before);
    raster_lens(raster, now, 1, &after);
    const mat4f_t map = mat4f_mul_affine(after.m, mat4f_invert_affine(before.m));
    memset(out->depth, 0, (size_t)out->width * (size_t)out->height * sizeof(uint16_t));
    /* Two rows may race for one target pixel; either splat is a fair pick. */
    warp_rows_t first = {raster_color(raster), raster_depth(raster),      out,        0, out->height / 2, &map,
                         before.project,       raster_depth_near(raster), out->landed};
    warp_rows_t second = first;
    second.first = first.end;
    second.end = out->height;
    second.above = out->landed + out->width;
    (void)job_run_split(warp_rows, &first, &second, sizeof second);
}

/* One core's share of the fill: pixels [first, end). */
typedef struct {
    const uint16_t* colour;
    const uint16_t* depth;
    const framegen_target_t* target;
    size_t first, end;
    int* holes; /* the caller's: core 1 runs on a copy of this context */
} fill_span_t;

static void
fill_span(void* ctx) {
    const fill_span_t* job = ctx;
    int holes = 0;
    for (size_t i = job->first; i < job->end; i++) {
        const uint16_t d = job->target->depth[i];
        if (d == R3D_DEPTH_EMPTY) {
            holes++;
            job->target->colour[i] = job->colour[i];
            job->target->depth[i] = job->depth[i];
        } else if (d == DEPTH_SKY) {
            job->target->depth[i] = R3D_DEPTH_EMPTY;
        }
    }
    *job->holes = holes;
}

int
framegen_fill(const raster_t* raster, const framegen_target_t* target) {
    const size_t pixels = (size_t)target->width * (size_t)target->height;
    int holes[2] = {0, 0};
    fill_span_t first = {raster_color(raster), raster_depth(raster), target, 0, pixels / 2, &holes[0]};
    fill_span_t second = first;
    second.first = first.end;
    second.end = pixels;
    second.holes = &holes[1];
    (void)job_run_split(fill_span, &first, &second, sizeof second);
    return holes[0] + holes[1];
}
