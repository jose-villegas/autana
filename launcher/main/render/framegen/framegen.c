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
/* The shares framegen_fill() splits its rows into, one per core, and the rows
 * of its own it keeps (framegen_target_t.fill_rows): each share's hole marks
 * and list of a row's holes, and the seam's row. */
#define FILL_SHARES 2
#define FILL_ROWS   ((2 * FILL_SHARES) + 1)

bool
framegen_target_alloc(framegen_target_t* out, int width, int height) {
    const size_t bytes = (size_t)width * (size_t)height * sizeof(uint16_t);
    const size_t rows = (size_t)FILL_ROWS * (size_t)width * sizeof(uint16_t);
    *out = (framegen_target_t){memory_alloc(bytes, MEMORY_APP), memory_alloc(bytes, MEMORY_APP),
                               memory_alloc(rows, MEMORY_FAST), width, height};
    if (out->colour == NULL || out->depth == NULL || out->fill_rows == NULL) {
        framegen_target_free(out);
        return false;
    }
    return true;
}

void
framegen_target_free(framegen_target_t* target) {
    memory_free(target->colour);
    memory_free(target->depth);
    memory_free(target->fill_rows);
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

/* Writes a carried pixel where it lands when it is in front, on the
 * picture, and nearer than what is there. */
static inline void
land(const framegen_target_t* out, carried_t c, uint16_t depth, uint16_t colour) {
    if (!(c.inv > 0.0F && c.px >= 0.0F && c.py >= 0.0F && c.px < (float)out->width && c.py < (float)out->height)) {
        return;
    }
    const size_t to = ((size_t)c.py * (size_t)out->width) + (size_t)c.px;
    const uint32_t nd = moved_depth(depth, (float)depth * c.inv);
    if (nd > out->depth[to]) {
        out->depth[to] = (uint16_t)nd;
        out->colour[to] = colour;
    }
}

static void
warp_rows(void* ctx) {
    const warp_rows_t* job = ctx;
    const float to_w = DEPTH_SCALE / job->depth_near;
    const int width = job->out->width;
    for (int y = job->first; y < job->end; y++) {
        row_map_t r;
        row_map(job, y, to_w, &r);
        const uint16_t* depth = job->depth + ((size_t)y * (size_t)width);
        const uint16_t* colour = job->colour + ((size_t)y * (size_t)width);
        int x = 0;
        /* Two pixels a step, so one's reciprocal overlaps the other's. */
        for (; x + 1 < width; x += 2) {
            const float next[3] = {r.at[0] + r.step[0], r.at[1] + r.step[1], r.at[2] + r.step[2]};
            const carried_t a = carry(r.at, r.per_depth, (float)depth[x]);
            const carried_t b = carry(next, r.per_depth, (float)depth[x + 1]);
            land(job->out, a, depth[x], colour[x]);
            land(job->out, b, depth[x + 1], colour[x + 1]);
            r.at[0] = next[0] + r.step[0];
            r.at[1] = next[1] + r.step[1];
            r.at[2] = next[2] + r.step[2];
        }
        if (x < width) {
            land(job->out, carry(r.at, r.per_depth, (float)depth[x]), depth[x], colour[x]);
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
    warp_rows_t first = {raster_color(raster), raster_depth(raster),     out, 0, out->height / 2, &map,
                         before.project,       raster_depth_near(raster)};
    warp_rows_t second = first;
    second.first = first.end;
    second.end = out->height;
    (void)job_run_split(warp_rows, &first, &second, sizeof second);
}

/* One core's share of the fill: rows [first, end). */
typedef struct {
    const uint16_t* colour;
    const uint16_t* depth;
    const framegen_target_t* target;
    int first, end;
    uint16_t* hole_row;        /* per column, 1 + the last row a hole was on */
    uint16_t* holes_in_row;    /* the columns of a row's holes, left to right */
    const uint16_t* below_end; /* the target's depth on row `end`, as warped */
    int* holes;                /* the caller's: core 1 runs on a copy of this context */
} fill_rows_t;

/* A row's holes, `count` columns left to right in `at`, and the rows either
 * side of it as warped: the hole marks above, `below` under it. */
typedef struct {
    const uint16_t* at;
    size_t count;
    const uint16_t* below;
    int y;
} row_holes_t;

/* The landed pixel the k-th hole of a row takes, as an offset from it, 0 for
 * none: after it on the row when the one before landed, else below it when
 * the one above landed, else below and after where a crack along the row
 * crosses one down the column (before, above, after and below it holes,
 * above and below after it landed). */
static size_t
crack_offset(const fill_rows_t* job, const row_holes_t* row, size_t k) {
    const size_t width = (size_t)job->target->width;
    const uint16_t* marks = job->hole_row; /* the row above's from `x` on */
    const size_t x = row->at[k];
    const bool last = x + 1U == width;
    const bool before = x > 0U && (k == 0U || row->at[k - 1U] != x - 1U);
    const bool after = !last && (k + 1U == row->count || row->at[k + 1U] != x + 1U);
    if (before && after) {
        return 1U;
    }
    if (row->y == 0 || row->y + 1 == job->target->height) {
        return 0U;
    }
    const uint16_t y = (uint16_t)row->y;
    const bool above = marks[x] != y;
    if (above && row->below[x] != R3D_DEPTH_EMPTY) {
        return width;
    }
    const bool crossing = !before && !above && !after && !last && row->below[x] == R3D_DEPTH_EMPTY;
    return crossing && marks[x + 1U] != y && row->below[x + 1U] != R3D_DEPTH_EMPTY ? width + 1U : 0U;
}

/* Fills a row's holes: a one-pixel crack takes the landed pixel
 * crack_offset() finds, its splat widened over the crack; any other hole the
 * drawn frame's pixel. Returns the holes the drawn frame filled. */
static __attribute__((noinline)) int
fill_row_holes(const fill_rows_t* job, const row_holes_t* row) {
    uint16_t* colour = job->target->colour;
    uint16_t* depth = job->target->depth;
    const size_t width = (size_t)job->target->width;
    const size_t first = (size_t)row->y * width;
    int drawn = 0;
    for (size_t k = 0; k < row->count; k++) {
        const size_t x = row->at[k];
        const size_t i = first + x;
        const size_t offset = crack_offset(job, row, k);
        job->hole_row[x] = (uint16_t)(row->y + 1);
        if (offset == 0U) {
            colour[i] = job->colour[i];
            depth[i] = job->depth[i];
            drawn++;
            continue;
        }
        /* After it, the sky is already the drawn frame's empty word; below, as warped. */
        const uint16_t landed = offset == 1U ? depth[i + 1U] : row->below[x + offset - width];
        colour[i] = colour[i + offset];
        depth[i] = landed == DEPTH_SKY ? R3D_DEPTH_EMPTY : landed;
    }
    return drawn;
}

/* Fills the holes of rows [first, end): each row's landed pixels in one
 * pass, as a drawn frame's sky turns empty and its holes are listed, then the
 * holes (fill_row_holes()). Landed is judged as warped: the list, the share's
 * hole marks and the row below it hold what the fill has since changed. */
static void
fill_rows(void* ctx) {
    const fill_rows_t* job = ctx;
    uint16_t* depth = job->target->depth;
    uint16_t* at = job->holes_in_row;
    const size_t width = (size_t)job->target->width;
    int holes = 0;
    for (int y = job->first; y < job->end; y++) {
        uint16_t* row = depth + ((size_t)y * width);
        size_t count = 0;
        for (size_t x = 0; x < width; x++) {
            const uint16_t d = row[x];
            if (d == R3D_DEPTH_EMPTY) {
                at[count++] = (uint16_t)x;
            } else if (d == DEPTH_SKY) {
                row[x] = R3D_DEPTH_EMPTY;
            }
        }
        if (count > 0U) {
            const row_holes_t holes_here = {at, count, y + 1 == job->end ? job->below_end : row + width, y};
            holes += fill_row_holes(job, &holes_here);
        }
    }
    *job->holes = holes;
}

int
framegen_fill(const raster_t* raster, const framegen_target_t* target) {
    const size_t width = (size_t)target->width;
    const int seam = target->height / 2;
    /* The rows either side of the seam as warped, before either core fills them:
     * the second share's hole marks start from the row above it, and the first
     * share reads the row below it from a copy. */
    uint16_t* first_marks = target->fill_rows;
    uint16_t* second_marks = first_marks + width;
    uint16_t* seam_row = second_marks + width;
    uint16_t* lists = seam_row + width;
    memset(first_marks, 0, FILL_SHARES * width * sizeof(uint16_t));
    if (seam > 0) {
        const uint16_t* above_seam = target->depth + ((size_t)(seam - 1) * width);
        for (size_t x = 0; x < width; x++) {
            second_marks[x] = above_seam[x] == R3D_DEPTH_EMPTY ? (uint16_t)seam : 0U;
        }
    }
    memcpy(seam_row, target->depth + ((size_t)seam * width), width * sizeof(uint16_t));
    int holes[FILL_SHARES] = {0};
    fill_rows_t first = {
        raster_color(raster), raster_depth(raster), target, 0, seam, first_marks, lists, seam_row, &holes[0]};
    fill_rows_t second = first;
    second.first = seam;
    second.end = target->height;
    second.hole_row = second_marks;
    second.holes_in_row = lists + width;
    second.below_end = NULL; /* the picture's last row: nothing below */
    second.holes = &holes[1];
    (void)job_run_split(fill_rows, &first, &second, sizeof second);
    return holes[0] + holes[1];
}
