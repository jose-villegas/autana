/* surface_distance: the largest distance from a set of points to a triangle surface, for r3d/objects/detail.py.
 * Each point-to-triangle distance is evaluated in the operation order of geometry.closest_point_on_triangles, so
 * the result equals the array version's bit for bit; build without fused multiply-add contraction. */

#include <float.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#define AXES            3
#define CORNERS         3
#define STRIDE          (CORNERS * AXES)
#define LEAF_TRIANGLES  4
/* Median splits keep the tree no deeper than the bits of its triangle count, with one pending sibling per level. */
#define STACK_NODES     128
/* A computed nearest point can round off its triangle by a few ulps of the coordinates. */
#define ROUNDING_SLACK  1e-12
#define MIN_DENOMINATOR 1e-30

typedef struct {
    double low[AXES];
    double high[AXES];
    size_t first; /* the first triangle of a leaf, or the first of an inner node's two children */
    size_t count; /* zero for an inner node */
} node_t;

typedef struct {
    double key;
    size_t triangle;
} item_t;

typedef struct {
    double* corners; /* STRIDE per triangle, in leaf order */
    node_t* nodes;
    size_t node_count;
    double extent;
} surface_t;

typedef struct {
    size_t node;
    double distance2;
} pending_t;

/* Unlike fmin and fmax these inline, and a NaN second argument leaves the first. */
static double
smaller(double a, double b) {
    return b < a ? b : a;
}

static double
larger(double a, double b) {
    return b > a ? b : a;
}

static double
dot(const double* a, const double* b) {
    return (a[0] * b[0] + a[1] * b[1]) + a[2] * b[2];
}

static void
subtract(const double* a, const double* b, double* out) {
    for (int k = 0; k < AXES; k++) {
        out[k] = a[k] - b[k];
    }
}

/* A NaN from a collapsed edge passes through, as it does in the array version, so the triangle is never nearest. */
static double
clip_unit(double t) {
    return t < 0.0 ? 0.0 : t > 1.0 ? 1.0 : t;
}

static double
triangle_distance2(const double* q, const double* a) {
    const double *b = a + AXES, *c = b + AXES;
    double ab[AXES], ac[AXES], from[AXES];
    double on_ab[CORNERS], on_ac[CORNERS]; /* q from each corner, projected on the two edges */
    subtract(b, a, ab);
    subtract(c, a, ac);
    for (int k = 0; k < CORNERS; k++) {
        subtract(q, a + (k * AXES), from);
        on_ab[k] = dot(ab, from);
        on_ac[k] = dot(ac, from);
    }
    const double d1 = on_ab[0], d2 = on_ac[0], d3 = on_ab[1], d4 = on_ac[1], d5 = on_ab[2], d6 = on_ac[2];
    const double va = d3 * d6 - d5 * d4, vb = d5 * d2 - d1 * d6, vc = d1 * d4 - d3 * d2;

    double u = 0.0, v = 0.0, w = 0.0;
    if (d1 <= 0 && d2 <= 0) {
        u = 1.0;
    } else if (d3 >= 0 && d4 <= d3) {
        v = 1.0;
    } else if (d6 >= 0 && d5 <= d6) {
        w = 1.0;
    } else if (vc <= 0 && d1 >= 0 && d3 <= 0) {
        v = clip_unit(d1 / (d1 - d3));
        u = 1 - v;
    } else if (vb <= 0 && d2 >= 0 && d6 <= 0) {
        w = clip_unit(d2 / (d2 - d6));
        u = 1 - w;
    } else if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) {
        w = clip_unit((d4 - d3) / ((d4 - d3) + (d5 - d6)));
        v = 1 - w;
    } else {
        const double sum = va + vb + vc;
        const double denominator = fabs(sum) < MIN_DENOMINATOR ? MIN_DENOMINATOR : sum;
        v = vb / denominator;
        w = vc / denominator;
        u = 1 - v - w;
    }
    double off[AXES];
    for (int k = 0; k < AXES; k++) {
        off[k] = ((u * a[k] + v * b[k]) + w * c[k]) - q[k];
    }
    return dot(off, off);
}

static double
box_distance2(const double* q, const node_t* node) {
    double sum = 0.0;
    for (int k = 0; k < AXES; k++) {
        const double off = larger(larger(node->low[k] - q[k], q[k] - node->high[k]), 0.0);
        sum += off * off;
    }
    return sum;
}

static int
by_key(const void* a, const void* b) {
    const double x = ((const item_t*)a)->key, y = ((const item_t*)b)->key;
    return (x > y) - (x < y);
}

static void
bound(node_t* node, const item_t* items, size_t count, const double* corners) {
    for (int k = 0; k < AXES; k++) {
        node->low[k] = DBL_MAX;
        node->high[k] = -DBL_MAX;
    }
    for (size_t i = 0; i < count; i++) {
        const double* corner = corners + items[i].triangle * STRIDE;
        for (int j = 0; j < STRIDE; j++) {
            node->low[j % AXES] = smaller(node->low[j % AXES], corner[j]);
            node->high[j % AXES] = larger(node->high[j % AXES], corner[j]);
        }
    }
}

static void
split(surface_t* surface, size_t index, item_t* items, size_t first, size_t count, const double* corners) {
    node_t* node = &surface->nodes[index];
    bound(node, items + first, count, corners);
    if (count <= LEAF_TRIANGLES) {
        node->first = first;
        node->count = count;
        return;
    }
    int axis = 0;
    for (int k = 1; k < AXES; k++) {
        if (node->high[k] - node->low[k] > node->high[axis] - node->low[axis]) {
            axis = k;
        }
    }
    for (size_t i = first; i < first + count; i++) {
        const double* corner = corners + items[i].triangle * STRIDE + axis;
        items[i].key = corner[0] + corner[AXES] + corner[2 * AXES];
    }
    qsort(items + first, count, sizeof *items, by_key);
    const size_t child = surface->node_count, half = count / 2;
    surface->node_count += 2;
    node->first = child;
    node->count = 0;
    split(surface, child, items, first, half, corners);
    split(surface, child + 1, items, first + half, count - half, corners);
}

void
surface_free(surface_t* surface) {
    if (surface) {
        free(surface->corners);
        free(surface->nodes);
        free(surface);
    }
}

/* A search over `count` triangles, at least one, or NULL without memory. Free it with surface_free(). */
surface_t*
surface_build(const double* corners, size_t count) {
    surface_t* surface = calloc(1, sizeof *surface);
    item_t* items = malloc(count * sizeof *items);
    if (surface) {
        surface->corners = malloc(count * STRIDE * sizeof *surface->corners);
        surface->nodes = malloc(2 * count * sizeof *surface->nodes);
    }
    if (!surface || !items || !surface->corners || !surface->nodes) {
        free(items);
        surface_free(surface);
        return NULL;
    }
    for (size_t i = 0; i < count; i++) {
        items[i].triangle = i;
    }
    for (size_t i = 0; i < count * STRIDE; i++) {
        surface->extent = larger(surface->extent, fabs(corners[i]));
    }
    surface->node_count = 1;
    split(surface, 0, items, 0, count, corners);
    for (size_t i = 0; i < count; i++) {
        memcpy(surface->corners + i * STRIDE, corners + items[i].triangle * STRIDE, STRIDE * sizeof *corners);
    }
    free(items);
    return surface;
}

/* The squared distance from `q` to the surface, or some value within `enough` when the distance is. `hint` is the
 * triangle to try first and receives the nearest one found. */
static double
nearest2(const surface_t* surface, const double* q, double enough, size_t* hint) {
    const double reach = larger(surface->extent, larger(fabs(q[0]), larger(fabs(q[1]), fabs(q[2]))));
    const double slack = reach * ROUNDING_SLACK;
    double best = smaller(INFINITY, triangle_distance2(q, surface->corners + *hint * STRIDE));
    pending_t stack[STACK_NODES];
    size_t depth = 1;
    stack[0].node = 0;
    stack[0].distance2 = 0.0;
    while (depth && best > enough) {
        const pending_t next = stack[--depth];
        const double limit = sqrt(best) + slack;
        if (next.distance2 > limit * limit) {
            continue;
        }
        const node_t* node = &surface->nodes[next.node];
        for (size_t i = node->first; i < node->first + node->count; i++) {
            const double distance2 = triangle_distance2(q, surface->corners + i * STRIDE);
            if (distance2 < best) {
                best = distance2;
                *hint = i;
            }
        }
        if (!node->count) {
            pending_t near = {node->first, box_distance2(q, &surface->nodes[node->first])};
            pending_t far = {node->first + 1, box_distance2(q, &surface->nodes[node->first + 1])};
            if (far.distance2 < near.distance2) {
                const pending_t swap = near;
                near = far;
                far = swap;
            }
            stack[depth++] = far;
            stack[depth++] = near;
        }
    }
    return best;
}

/* The largest distance from any of `count` points to the surface; zero without points. */
double
surface_farthest(const surface_t* surface, const double* points, size_t count) {
    double farthest = 0.0;
    size_t hint = 0;
    for (size_t i = 0; i < count; i++) {
        farthest = larger(farthest, nearest2(surface, points + i * AXES, farthest, &hint));
    }
    return sqrt(farthest);
}
