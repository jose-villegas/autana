/* The same shared edge before and after splitting one side in projected subpixels. */
#include <assert.h>
#include <stdlib.h>

#include "render/r3d_triangle_tests.h"

#define SIDE        64
#define PIXELS      (SIDE * SIDE)
#define POINT(x, y) {x, y, 0.5F, 200, 200, 200}

static void
draw(r3d_span_target_t* target, const r3d_span_vertex_t* a, const r3d_span_vertex_t* b, const r3d_span_vertex_t* c,
     bool both) {
    if (!facing_away(signed_area2(a->x, a->y, b->x, b->y, c->x, c->y), both)) {
        r3d_span_triangle(target, a, b, c);
    }
}

static void
check_edge(r3d_span_vertex_t a, r3d_span_vertex_t b, r3d_span_vertex_t c, r3d_span_vertex_t d, r3d_span_vertex_t m,
           bool both, int extra) {
    gfx_color_t* color = calloc(PIXELS, sizeof(*color));
    uint16_t* depth = malloc(PIXELS * sizeof(*depth));
    bool* reference = malloc(PIXELS * sizeof(*reference));
    assert(color && depth && reference);
    r3d_span_target_t target = r3d_span_target(color, depth, SIDE, 0, SIDE);
    for (int i = 0; i < PIXELS; i++) {
        depth[i] = R3D_DEPTH_EMPTY;
    }
    draw(&target, &b, &a, &c, both);
    draw(&target, &a, &b, &d, both);
    for (int i = 0; i < PIXELS; i++) {
        reference[i] = depth[i] != R3D_DEPTH_EMPTY;
        depth[i] = R3D_DEPTH_EMPTY;
    }
    draw(&target, &b, &a, &c, both);
    draw(&target, &a, &m, &d, both);
    draw(&target, &m, &b, &d, both);
    int gaps = 0;
    for (int i = 0; i < PIXELS; i++) {
        gaps += reference[i] && depth[i] == R3D_DEPTH_EMPTY;
        assert((!reference[i] && depth[i] != R3D_DEPTH_EMPTY) == (i == extra));
    }
    assert(gaps == (extra < 0));
    draw(&target, &b, &m, &a, both);
    for (int i = 0; i < PIXELS; i++) {
        assert((depth[i] != R3D_DEPTH_EMPTY) == (reference[i] || i == extra));
        depth[i] = R3D_DEPTH_EMPTY;
    }
    const r3d_span_vertex_t middle = POINT(300, 300);
    const r3d_span_vertex_t first = POINT(100, 100);
    const r3d_span_vertex_t last = POINT(500, 500);
    draw(&target, &first, &middle, &last, both);
    for (int i = 0; i < PIXELS; i++) {
        assert(depth[i] == R3D_DEPTH_EMPTY);
    }
    free(reference);
    free(depth);
    free(color);
}

int
main(void) {
    const r3d_span_vertex_t gap[] = {POINT(231, 335), POINT(713, 430), POINT(495, 759), POINT(413, 249),
                                     POINT(467, 381)};
    const r3d_span_vertex_t spill[] = {POINT(517, 790), POINT(650, 513), POINT(406, 1022), POINT(283, 60),
                                       POINT(575, 670)};
    /* The split wall already covers this pixel outside the unsplit pair. */
    const int extra = 36 * SIDE + 38;
    for (int side = 0; side <= 1; side++) {
        check_edge(gap[0], gap[1], gap[2], gap[3], gap[4], side, -1);
        check_edge(spill[0], spill[1], spill[2], spill[3], spill[4], side, extra);
    }
    return 0;
}
