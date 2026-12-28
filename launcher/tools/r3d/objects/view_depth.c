/* view_depth: the nearest and farthest depth of triangles in each pixel of a square orthographic view, for
 * r3d/objects/view_raster.py. Build without fused multiply-add contraction, so every host gives the same depths. */

#include <math.h>
#include <stdbool.h>
#include <stddef.h>

#define AXES           2
#define CORNERS        3
#define PIXEL_HALF     0.5
#define EDGE_TOLERANCE 1e-6

typedef struct {
    double front;
    double back;
} range_t;

/* Unlike fmin and fmax these inline, and a NaN second argument leaves the first. */
static double
smaller(double a, double b) {
    return b < a ? b : a;
}

static double
larger(double a, double b) {
    return b > a ? b : a;
}

static void
include(range_t* range, double depth) {
    range->front = smaller(range->front, depth);
    range->back = larger(range->back, depth);
}

/* Covers the pixel around `sample` where the edge a-b passes through it, so edge-on triangles and subpixel strips
 * still draw. */
static void
cover_edge(const double* sample, const double* a, const double* b, double depth_a, double depth_b, range_t* range) {
    double enter = 0.0, leave = 1.0;
    for (int k = 0; k < AXES; k++) {
        const double edge = b[k] - a[k], delta = sample[k] - a[k];
        if (edge != 0) {
            const double start = (delta - PIXEL_HALF) / edge, end = (delta + PIXEL_HALF) / edge;
            enter = larger(enter, smaller(start, end));
            leave = smaller(leave, larger(start, end));
        } else if (fabs(delta) > PIXEL_HALF) {
            return;
        }
    }
    if (enter <= leave) {
        const double step = depth_b - depth_a;
        include(range, depth_a + enter * step);
        include(range, depth_a + leave * step);
    }
}

static void
draw_triangle(const double* corners, const double* depths, int side, bool conservative, double* front, double* back) {
    const double *a = corners, *b = a + AXES, *c = b + AXES;
    const double abx = b[0] - a[0], aby = b[1] - a[1], acx = c[0] - a[0], acy = c[1] - a[1];
    const double area = abx * acy - aby * acx;
    if (area == 0 && !conservative) {
        return;
    }
    const double reach = conservative ? PIXEL_HALF : 0.0;
    double low[AXES], high[AXES];
    for (int k = 0; k < AXES; k++) {
        low[k] = larger(ceil(smaller(smaller(a[k], b[k]), c[k]) - PIXEL_HALF - reach), 0.0);
        high[k] = smaller(floor(larger(larger(a[k], b[k]), c[k]) - PIXEL_HALF + reach), side - 1);
        if (!(low[k] <= high[k])) {
            return;
        }
    }
    for (int y = (int)low[1]; y <= (int)high[1]; y++) {
        for (int x = (int)low[0]; x <= (int)high[0]; x++) {
            const double sample[AXES] = {x + PIXEL_HALF, y + PIXEL_HALF};
            const double dx = sample[0] - a[0], dy = sample[1] - a[1];
            const size_t pixel = (size_t)y * (size_t)side + (size_t)x;
            range_t range = {front[pixel], back[pixel]};
            bool inside = false;
            if (area != 0) {
                const double u = (dx * acy - dy * acx) / area, v = (abx * dy - aby * dx) / area, w = 1 - u - v;
                inside = u >= -EDGE_TOLERANCE && v >= -EDGE_TOLERANCE && w >= -EDGE_TOLERANCE;
                if (inside) {
                    include(&range, (w * depths[0] + u * depths[1]) + v * depths[2]);
                }
            }
            if (!inside && conservative) {
                for (int i = 0; i < CORNERS; i++) {
                    const int next = (i + 1) % CORNERS;
                    cover_edge(sample, corners + i * AXES, corners + next * AXES, depths[i], depths[next], &range);
                }
            }
            front[pixel] = range.front;
            back[pixel] = range.back;
        }
    }
}

/* Widens `front` and `back`, `side` pixels square, by `count` triangles. Conservative drawing also covers pixels an
 * edge only crosses. */
void
view_depth_draw(const double* corners, const double* depths, size_t count, int side, int conservative, double* front,
                double* back) {
    for (size_t i = 0; i < count; i++) {
        draw_triangle(corners + i * CORNERS * AXES, depths + i * CORNERS, side, conservative != 0, front, back);
    }
}