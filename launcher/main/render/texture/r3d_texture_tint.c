#include "render/texture/r3d_texture_tint.h"

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include "math/scalar/mathi.h"

/* Rounds of k-means after the seeds: enough for a few dozen groups' worth of
 * hues to settle; more moves no triangle a JND. */
#define TINT_ROUNDS 8
/* A chromaticity channel is the channel over the luminance, 1.0 at
 * 1 << CHROMA_FRAC. */
#define CHROMA_FRAC 8
#define CORNERS     3
#define CHANNELS    3
#define LUMA_SHIFT  8
#define LUMA_R      77
#define LUMA_G      150
#define LUMA_B      29

/* What r3d_texture_tint() lays out in its block, in this order. */
typedef struct {
    r3d_texture_t* tinted; /* every material's tints, material by material */
    int32_t (*centre)[CHANNELS];
    int64_t (*sum)[CHANNELS + 1]; /* the channels' sums, then the triangles summed */
    int32_t* bright;              /* each material's triangles that take a tint */
    int32_t* seen;                /* each material's ones passed while seeding */
    uint16_t* first;              /* each material's first tint in `tinted` */
    uint8_t* tint;                /* each triangle's: 0 its material, else 1 + its tint */
    size_t bytes;
} layout_t;

static bool
tints_material(const r3d_texture_t* material) {
    return material->format == R3D_TEXTURE_INDEX4 && material->palette != NULL;
}

/* Triangle `tri` of cluster `c`'s material when it may take a tint, else -1. */
static int
material_of(const r3d_mesh_texturing_t* t, int c, int tri) {
    const unsigned code = r3d_texture_triangle_code(t, tri);
    if (code == R3D_TEXTURE_PLAIN) {
        return -1;
    }
    const int m = t->cluster_material[c][code - 1U];
    return tints_material(&t->materials[m]) ? m : -1;
}

/* Triangle `tri`'s mean vertex colour as chromaticity, in `out`; false when
 * it is too dark to take a tint. */
static bool
chroma_of(const r3d_lit_mesh_t* mesh, int tri, int32_t out[CHANNELS]) {
    int32_t s[CHANNELS] = {0, 0, 0};
    for (int i = 0; i < CORNERS; i++) {
        const uint8_t* v = mesh->colors[mesh->triangles[tri][i]];
        for (int k = 0; k < CHANNELS; k++) {
            s[k] += v[k];
        }
    }
    const int32_t luma = ((LUMA_R * s[0]) + (LUMA_G * s[1]) + (LUMA_B * s[2])) >> LUMA_SHIFT;
    if (s[0] + s[1] + s[2] < CORNERS * R3D_TEXTURE_TINT_DARK || luma == 0) {
        return false;
    }
    for (int k = 0; k < CHANNELS; k++) {
        out[k] = (s[k] << CHROMA_FRAC) / luma;
    }
    return true;
}

/* Material `m`'s triangles that take a tint. */
static int32_t
bright_in(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, int m) {
    int32_t n = 0;
    int32_t chroma[CHANNELS];
    for (int c = 0; c < mesh->cluster_count; c++) {
        const r3d_lit_cluster_t* cluster = &mesh->clusters[c];
        for (int tri = cluster->triangle_first; tri < cluster->triangle_first + cluster->triangle_count; tri++) {
            n += material_of(t, c, tri) == m && chroma_of(mesh, tri, chroma);
        }
    }
    return n;
}

/* A material's tints: one a triangle, at most R3D_TEXTURE_TINTS. */
static int
tints_of(int32_t bright) {
    return mathi_min((int)bright, R3D_TEXTURE_TINTS);
}

/* The block's parts for `tints` tints over `t`'s materials and `mesh`'s
 * triangles, at `block` (NULL to size it). */
static layout_t
layout_of(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, int tints, uint8_t* block) {
    layout_t l;
    size_t at = 0;
    l.tinted = (r3d_texture_t*)(void*)(block + at);
    at += (size_t)tints * sizeof *l.tinted;
    l.centre = (int32_t (*)[CHANNELS])(void*)(block + at);
    at += (size_t)tints * sizeof *l.centre;
    at = (at + _Alignof(int64_t) - 1U) & ~(size_t)(_Alignof(int64_t) - 1U);
    l.sum = (int64_t (*)[CHANNELS + 1])(void*)(block + at);
    at += (size_t)tints * sizeof *l.sum;
    l.bright = (int32_t*)(void*)(block + at);
    at += (size_t)t->material_count * sizeof *l.bright;
    l.seen = (int32_t*)(void*)(block + at);
    at += (size_t)t->material_count * sizeof *l.seen;
    l.first = (uint16_t*)(void*)(block + at);
    at += (size_t)t->material_count * sizeof *l.first;
    l.tint = block + at;
    at += (size_t)mesh->triangle_count;
    l.bytes = at;
    return l;
}

static int
tint_count(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh) {
    int tints = 0;
    for (int m = 0; m < t->material_count; m++) {
        if (tints_material(&t->materials[m])) {
            tints += tints_of(bright_in(t, mesh, m));
        }
    }
    return tints;
}

size_t
r3d_texture_tint_bytes(const r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh) {
    if (mesh->colors == NULL) {
        return 0;
    }
    const int tints = tint_count(texturing, mesh);
    return tints == 0 ? 0 : layout_of(texturing, mesh, tints, NULL).bytes;
}

/* Seeds each material's tints with its bright triangles spread evenly
 * through their order. */
static void
seed(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, const layout_t* l) {
    int32_t chroma[CHANNELS];
    for (int c = 0; c < mesh->cluster_count; c++) {
        const r3d_lit_cluster_t* cluster = &mesh->clusters[c];
        for (int tri = cluster->triangle_first; tri < cluster->triangle_first + cluster->triangle_count; tri++) {
            const int m = material_of(t, c, tri);
            if (m < 0 || !chroma_of(mesh, tri, chroma)) {
                continue;
            }
            const int tints = tints_of(l->bright[m]);
            for (int k = 0; k < tints; k++) {
                if (l->seen[m] == (int32_t)(((int64_t)k * l->bright[m]) / tints)) {
                    memcpy(l->centre[l->first[m] + k], chroma, sizeof chroma);
                }
            }
            l->seen[m]++;
        }
    }
}

/* Gives each triangle its nearest tint and sums each tint's triangles. */
static void
assign(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, const layout_t* l, int tints) {
    memset(l->sum, 0, (size_t)tints * sizeof *l->sum);
    int32_t chroma[CHANNELS];
    for (int c = 0; c < mesh->cluster_count; c++) {
        const r3d_lit_cluster_t* cluster = &mesh->clusters[c];
        for (int tri = cluster->triangle_first; tri < cluster->triangle_first + cluster->triangle_count; tri++) {
            const int m = material_of(t, c, tri);
            l->tint[tri] = 0;
            if (m < 0 || !chroma_of(mesh, tri, chroma)) {
                continue;
            }
            int best = 0;
            int32_t best_d = INT32_MAX;
            for (int k = 0; k < tints_of(l->bright[m]); k++) {
                const int32_t* at = l->centre[l->first[m] + k];
                int32_t d = 0;
                for (int i = 0; i < CHANNELS; i++) {
                    d += (chroma[i] - at[i]) * (chroma[i] - at[i]);
                }
                if (d < best_d) {
                    best_d = d;
                    best = k;
                }
            }
            l->tint[tri] = (uint8_t)(best + 1);
            int64_t* s = l->sum[l->first[m] + best];
            for (int i = 0; i < CHANNELS; i++) {
                s[i] += chroma[i];
            }
            s[CHANNELS]++;
        }
    }
}

void
r3d_texture_tint(r3d_mesh_texturing_t* texturing, const r3d_lit_mesh_t* mesh, void* block) {
    const int tints = tint_count(texturing, mesh);
    const layout_t l = layout_of(texturing, mesh, tints, block);
    int at = 0;
    for (int m = 0; m < texturing->material_count; m++) {
        l.bright[m] = tints_material(&texturing->materials[m]) ? bright_in(texturing, mesh, m) : 0;
        l.seen[m] = 0;
        l.first[m] = (uint16_t)at;
        at += tints_of(l.bright[m]);
    }
    seed(texturing, mesh, &l);
    for (int round = 0; round < TINT_ROUNDS; round++) {
        assign(texturing, mesh, &l, tints);
        for (int k = 0; k < tints; k++) {
            if (l.sum[k][CHANNELS] > 0) {
                for (int i = 0; i < CHANNELS; i++) {
                    l.centre[k][i] = (int32_t)(l.sum[k][i] / l.sum[k][CHANNELS]);
                }
            }
        }
    }
    assign(texturing, mesh, &l, tints);
    for (int m = 0; m < texturing->material_count; m++) {
        for (int k = 0; k < tints_of(l.bright[m]); k++) {
            r3d_texture_t* copy = &l.tinted[l.first[m] + k];
            *copy = texturing->materials[m];
            const int32_t* c = l.centre[l.first[m] + k];
            const int32_t top = mathi_max(mathi_max(c[0], c[1]), mathi_max(c[2], 1));
            const uint8_t hue[CHANNELS] = {(uint8_t)((c[0] * UINT8_MAX) / top), (uint8_t)((c[1] * UINT8_MAX) / top),
                                           (uint8_t)((c[2] * UINT8_MAX) / top)};
            r3d_texture_light(copy, hue);
        }
    }
    texturing->tinted = l.tinted;
    texturing->tint_first = l.first;
    texturing->triangle_tint = l.tint;
}
