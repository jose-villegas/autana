#include "render/texture/r3d_texture_tint.h"

#include <float.h>
#include <string.h>

#include "collections/mem.h"
#include "math/linear/vec3f.h"
#include "math/scalar/mathi.h"

/* Rounds of k-means after the seeds: more moves no triangle a JND. */
#define TINT_ROUNDS 8
/* A chromaticity channel is the channel over the luminance, 1.0 at
 * 1 << CHROMA_FRAC. */
#define CHROMA_FRAC 8
/* Groups whose every chromaticity channel is this close merge: under an
 * RGB565 red or blue step (1/32), so the copies would draw alike. */
#define TINT_MERGE  4
#define CORNERS     3
#define CHANNELS    3

/* The grouping's scratch, given back once the tints are made. */
typedef struct {
    int32_t (*centre)[CHANNELS];
    int32_t (*sum)[CHANNELS + 1]; /* the channels' sums, then the triangles summed */
    int32_t* bright;              /* each material's triangles that take a tint */
    int32_t* seen;                /* each material's passed while seeding; then whether a group went into its own hue */
    uint16_t* first;              /* each material's first group; material_count + 1 */
    float* weight;                /* each group's lit area, once priced */
    float* cost;                  /* what the merge each group goes in costs, once priced */
    bool* kept;                   /* each group's: made into a tint */
} groups_t;

/* Triangle `tri` of cluster `c`'s material, or -1 when it draws plain. */
static int
material_of(const r3d_mesh_texturing_t* t, int c, int tri) {
    const unsigned code = r3d_texture_triangle_code(t, tri);
    return code == R3D_TEXTURE_PLAIN ? -1 : t->cluster_material[c][code - 1U];
}

/* Whether material `m` can take tints. */
static bool
tints_material(const r3d_mesh_texturing_t* t, int m) {
    return m >= 0 && t->materials[m].format == R3D_TEXTURE_INDEX4 && t->materials[m].palette != NULL;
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
    const int32_t luma = r3d_texture_luma(s[0], s[1], s[2]);
    if (s[0] + s[1] + s[2] < CORNERS * R3D_TEXTURE_TINT_DARK || luma == 0) {
        return false;
    }
    for (int k = 0; k < CHANNELS; k++) {
        out[k] = (s[k] << CHROMA_FRAC) / luma;
    }
    return true;
}

/* The hue `material`'s own colormap is lit in, as chromaticity. */
static void
own_chroma(const r3d_texture_t* material, int32_t out[CHANNELS]) {
    const int luma = mathi_max(r3d_texture_luma(material->tint[0], material->tint[1], material->tint[2]), 1);
    for (int i = 0; i < CHANNELS; i++) {
        out[i] = (material->tint[i] << CHROMA_FRAC) / luma;
    }
}

static int32_t
distance(const int32_t a[CHANNELS], const int32_t b[CHANNELS]) {
    int32_t d = 0;
    for (int i = 0; i < CHANNELS; i++) {
        d += (a[i] - b[i]) * (a[i] - b[i]);
    }
    return d;
}

/* The group of `first`..`last` (exclusive) whose centre is nearest `chroma`. */
static int
nearest(const int32_t (*centre)[CHANNELS], int first, int last, const int32_t chroma[CHANNELS]) {
    int best = first;
    for (int k = first + 1; k < last; k++) {
        if (distance(centre[k], chroma) < distance(centre[best], chroma)) {
            best = k;
        }
    }
    return best;
}

typedef void (*visit_fn)(void* context, int tri, int m, const int32_t chroma[CHANNELS]);

/* Calls `visit` with each of `mesh`'s lit triangles on a material that can
 * take tints, its material and its chromaticity. */
static void
for_each_lit(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, visit_fn visit, void* context) {
    for (int c = 0; c < mesh->cluster_count; c++) {
        const r3d_lit_cluster_t* cluster = &mesh->clusters[c];
        for (int tri = cluster->triangle_first; tri < cluster->triangle_first + cluster->triangle_count; tri++) {
            const int m = material_of(t, c, tri);
            int32_t chroma[CHANNELS];
            if (tints_material(t, m) && chroma_of(mesh, tri, chroma)) {
                visit(context, tri, m, chroma);
            }
        }
    }
}

/* Gives each lit triangle its nearest group and sums each group's. */
static void
sum_nearest(void* context, int tri, int m, const int32_t chroma[CHANNELS]) {
    (void)tri;
    const groups_t* g = context;
    const int k = nearest(g->centre, g->first[m], g->first[m + 1], chroma);
    for (int i = 0; i < CHANNELS; i++) {
        g->sum[k][i] += chroma[i];
    }
    g->sum[k][CHANNELS]++;
}

static void
assign(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, groups_t* g) {
    memset(g->sum, 0, (size_t)g->first[t->material_count] * sizeof *g->sum);
    for_each_lit(t, mesh, sum_nearest, g);
}

/* Groups `mesh`'s lit triangles material by material in `g`: seeded with
 * triangles spread evenly through their order, then k-means. */
static void
seed(void* context, int tri, int m, const int32_t chroma[CHANNELS]) {
    (void)tri;
    const groups_t* g = context;
    const int groups = g->first[m + 1] - g->first[m];
    for (int k = 0; k < groups; k++) {
        if (g->seen[m] == (int32_t)(((int64_t)k * g->bright[m]) / groups)) {
            memcpy(g->centre[g->first[m] + k], chroma, sizeof(int32_t[CHANNELS]));
        }
    }
    g->seen[m]++;
}

static void
group(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, groups_t* g) {
    for_each_lit(t, mesh, seed, g);
    for (int round = 0; round < TINT_ROUNDS; round++) {
        assign(t, mesh, g);
        for (int k = 0; k < g->first[t->material_count]; k++) {
            for (int i = 0; g->sum[k][CHANNELS] > 0 && i < CHANNELS; i++) {
                g->centre[k][i] = g->sum[k][i] / g->sum[k][CHANNELS];
            }
        }
    }
    assign(t, mesh, g);
}

/* Keeps each group that holds a triangle and is not within TINT_MERGE of a
 * kept one of its material; the count kept. */
static int
keep(const r3d_mesh_texturing_t* t, const groups_t* g) {
    int kept = 0;
    for (int m = 0; m < t->material_count; m++) {
        for (int k = g->first[m]; k < g->first[m + 1]; k++) {
            g->kept[k] = g->sum[k][CHANNELS] > 0;
            for (int j = g->first[m]; g->kept[k] && j < k; j++) {
                bool near = g->kept[j];
                for (int i = 0; near && i < CHANNELS; i++) {
                    near = mathi_abs(g->centre[k][i] - g->centre[j][i]) <= TINT_MERGE;
                }
                g->kept[k] = !near;
            }
            kept += g->kept[k];
        }
    }
    return kept;
}

/* The grouping's scratch for `groups` groups over `materials` materials. */
static size_t
scratch_bytes(int materials, int groups) {
    return ((size_t)groups
            * (sizeof(int32_t[CHANNELS]) + sizeof(int32_t[CHANNELS + 1]) + (2U * sizeof(float)) + sizeof(bool)))
           + ((size_t)materials * 2U * sizeof(int32_t)) + ((size_t)(materials + 1) * sizeof(uint16_t));
}

static groups_t
scratch_at(void* scratch, int materials, int groups) {
    uint8_t* at = scratch;
    groups_t g;
    g.centre = (int32_t (*)[CHANNELS])(void*)at;
    at += (size_t)groups * sizeof *g.centre;
    g.sum = (int32_t (*)[CHANNELS + 1])(void*)at;
    at += (size_t)groups * sizeof *g.sum;
    g.weight = (float*)(void*)at;
    at += (size_t)groups * sizeof *g.weight;
    g.cost = (float*)(void*)at;
    at += (size_t)groups * sizeof *g.cost;
    g.bright = (int32_t*)(void*)at;
    at += (size_t)materials * sizeof *g.bright;
    g.seen = (int32_t*)(void*)at;
    at += (size_t)materials * sizeof *g.seen;
    g.first = (uint16_t*)(void*)at;
    at += (size_t)(materials + 1) * sizeof *g.first;
    g.kept = (bool*)(void*)at;
    return g;
}

/* Lit triangles each material holds, in `bright`; their sum. */
static void
count(void* context, int tri, int m, const int32_t chroma[CHANNELS]) {
    (void)tri;
    (void)chroma;
    ((int32_t*)context)[m]++;
}

static int32_t
count_bright(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, int32_t* bright) {
    memset(bright, 0, (size_t)t->material_count * sizeof *bright);
    for_each_lit(t, mesh, count, bright);
    int32_t all = 0;
    for (int m = 0; m < t->material_count; m++) {
        all += bright[m];
    }
    return all;
}

/* The tints' block: its header, the copies, their chromaticities, each
 * material's first, then the row. */
static size_t
tints_bytes(int materials, int tints, int triangles) {
    const size_t head = mem_align_up(sizeof(r3d_texture_tints_t), _Alignof(r3d_texture_t));
    return head + ((size_t)tints * (sizeof(r3d_texture_t) + sizeof(int16_t[CHANNELS])))
           + ((size_t)(materials + 1) * sizeof(uint16_t)) + (size_t)triangles;
}

typedef struct {
    const uint16_t* first;
    const int16_t (*chroma)[CHANNELS];
    const r3d_texture_t* materials;
    const int32_t* own; /* each material's: whether its own hue took a group in */
    uint8_t* row;
} row_t;

/* Gives triangle `tri` its nearest tint of its material's, or 0 where its
 * material's own hue took a group in and is as near. */
static void
pick(void* context, int tri, int m, const int32_t chroma[CHANNELS]) {
    const row_t* r = context;
    int32_t best_d = INT32_MAX;
    if (r->own[m] != 0) {
        int32_t own[CHANNELS];
        own_chroma(&r->materials[m], own);
        best_d = distance(own, chroma);
    }
    for (int k = r->first[m]; k < r->first[m + 1]; k++) {
        const int32_t centre[CHANNELS] = {r->chroma[k][0], r->chroma[k][1], r->chroma[k][2]};
        const int32_t d = distance(centre, chroma);
        if (d < best_d) {
            best_d = d;
            r->row[tri] = (uint8_t)(1 + k - r->first[m]);
        }
    }
}

/* Makes the kept groups of `g` into `tints` tints in `block`, with the
 * row of `mesh`'s triangles over them. */
static r3d_texture_tints_t*
make_tints(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, const groups_t* g, int tints, uint8_t* block) {
    r3d_texture_tints_t* out = (r3d_texture_tints_t*)(void*)block;
    uint8_t* at = block + mem_align_up(sizeof *out, _Alignof(r3d_texture_t));
    r3d_texture_t* tinted = (r3d_texture_t*)(void*)at;
    at += (size_t)tints * sizeof *tinted;
    int16_t (*chroma)[CHANNELS] = (int16_t (*)[CHANNELS])(void*)at;
    at += (size_t)tints * sizeof *chroma;
    uint16_t* first = (uint16_t*)(void*)at;
    at += (size_t)(t->material_count + 1) * sizeof *first;
    uint8_t* row = at;
    int n = 0;
    for (int m = 0; m < t->material_count; m++) {
        first[m] = (uint16_t)n;
        for (int k = g->first[m]; k < g->first[m + 1]; k++) {
            if (!g->kept[k]) {
                continue;
            }
            const int32_t* c = g->centre[k];
            const int32_t top = mathi_max(mathi_max(c[0], c[1]), mathi_max(c[2], 1));
            uint8_t hue[CHANNELS];
            for (int i = 0; i < CHANNELS; i++) {
                hue[i] = (uint8_t)((c[i] * UINT8_MAX) / top);
                chroma[n][i] = (int16_t)c[i];
            }
            tinted[n] = t->materials[m];
            r3d_texture_light(&tinted[n], hue);
            n++;
        }
    }
    first[t->material_count] = (uint16_t)n;
    memset(row, 0, (size_t)mesh->triangle_count);
    row_t r = {first, (const int16_t (*)[CHANNELS])chroma, t->materials, g->seen, row};
    for_each_lit(t, mesh, pick, &r);
    *out = (r3d_texture_tints_t){.tinted = tinted, .first = first, .row = row, .merged = R3D_TEXTURE_TINTS_WHOLE};
    return out;
}

/* Twice triangle `tri`'s area in model units, times its light. */
static float
lit_area(const r3d_lit_mesh_t* mesh, int tri) {
    const uint16_t* v = mesh->triangles[tri];
    const int16_t* p[CORNERS] = {mesh->positions[v[0]], mesh->positions[v[1]], mesh->positions[v[2]]};
    const vec3f_t a = {(float)(p[1][0] - p[0][0]), (float)(p[1][1] - p[0][1]), (float)(p[1][2] - p[0][2])};
    const vec3f_t b = {(float)(p[2][0] - p[0][0]), (float)(p[2][1] - p[0][1]), (float)(p[2][2] - p[0][2])};
    int32_t light = 0;
    for (int i = 0; i < CORNERS; i++) {
        const uint8_t* c = mesh->colors[v[i]];
        light += r3d_texture_luma(c[0], c[1], c[2]);
    }
    const float scale = (float)mesh->position_scale;
    return vec3f_length(vec3f_cross(a, b)) * (float)light / (scale * scale);
}

typedef struct {
    const r3d_lit_mesh_t* mesh;
    const groups_t* groups;
} weigh_t;

/* Adds triangle `tri`'s lit area to the kept group nearest it. */
static void
weigh(void* context, int tri, int m, const int32_t chroma[CHANNELS]) {
    const weigh_t* w = context;
    const groups_t* g = w->groups;
    int best = -1;
    for (int k = g->first[m]; k < g->first[m + 1]; k++) {
        if (g->kept[k] && (best < 0 || distance(g->centre[k], chroma) < distance(g->centre[best], chroma))) {
            best = k;
        }
    }
    if (best >= 0) {
        g->weight[best] += lit_area(w->mesh, tri);
    }
}

/* One material's groups while they merge. */
typedef struct {
    float centre[R3D_TEXTURE_TINTS][CHANNELS];
    float weight[R3D_TEXTURE_TINTS];
    bool stands[R3D_TEXTURE_TINTS];
    float own[CHANNELS]; /* the material's own hue */
    int count;
} merging_t;

/* Group `gone` merged into group `into`, or into the own hue when negative. */
typedef struct {
    float cost;
    int gone;
    int into;
} merge_step_t;

static void
load_merging(merging_t* s, const r3d_texture_t* material, const groups_t* g, int m) {
    const int first = g->first[m];
    s->count = g->first[m + 1] - first;
    int32_t hue[CHANNELS];
    own_chroma(material, hue);
    for (int i = 0; i < CHANNELS; i++) {
        s->own[i] = (float)hue[i];
    }
    for (int k = 0; k < s->count; k++) {
        s->stands[k] = g->kept[first + k];
        s->weight[k] = g->weight[first + k];
        for (int i = 0; i < CHANNELS; i++) {
            s->centre[k][i] = (float)g->centre[first + k][i];
        }
    }
}

/* The lit area moved times its hue's step squared (Ward's). */
static float
merge_cost(const merging_t* s, int k, int into) {
    const float* to = into < 0 ? s->own : s->centre[into];
    float step = 0.0F;
    for (int i = 0; i < CHANNELS; i++) {
        step += (s->centre[k][i] - to[i]) * (s->centre[k][i] - to[i]);
    }
    if (into < 0) {
        return s->weight[k] * step;
    }
    const float both = s->weight[k] + s->weight[into];
    const float moved = both > 0.0F ? s->weight[k] * s->weight[into] / both : 0.0F;
    return moved * step;
}

/* The cheapest merge left; `gone` is negative without any. */
static merge_step_t
cheapest_merge(const merging_t* s) {
    merge_step_t best = {FLT_MAX, -1, -1};
    for (int k = 0; k < s->count; k++) {
        for (int j = -1; s->stands[k] && j < k; j++) {
            if (j >= 0 && !s->stands[j]) {
                continue;
            }
            const float cost = merge_cost(s, k, j);
            if (cost < best.cost) {
                best = (merge_step_t){cost, k, j};
            }
        }
    }
    return best;
}

static void
apply_merge(merging_t* s, merge_step_t step) {
    s->stands[step.gone] = false;
    if (step.into < 0) {
        return;
    }
    const float* from = s->centre[step.gone];
    float* to = s->centre[step.into];
    const float both = s->weight[step.gone] + s->weight[step.into];
    for (int i = 0; i < CHANNELS && both > 0.0F; i++) {
        to[i] = ((from[i] * s->weight[step.gone]) + (to[i] * s->weight[step.into])) / both;
    }
    s->weight[step.into] = both;
}

static void
store_merging(const merging_t* s, const groups_t* g, int first) {
    for (int k = 0; k < s->count; k++) {
        g->kept[first + k] = s->stands[k];
        for (int i = 0; i < CHANNELS; i++) {
            g->centre[first + k][i] = (int32_t)(s->centre[k][i] + 0.5F);
        }
    }
}

/* Merges the cheapest pair of material `m`'s standing groups, or its cheapest
 * group into the material's own hue, while that costs at most `limit`. A merge
 * costs no less than the one before it. Each group that goes keeps its cost. */
static void
merge_material(const r3d_texture_t* material, const groups_t* g, int m, float limit) {
    const int first = g->first[m];
    const bool keeps = limit < FLT_MAX; /* or only prices the merges */
    merging_t s;
    load_merging(&s, material, g, m);
    float paid = 0.0F;
    for (;;) {
        const merge_step_t step = cheapest_merge(&s);
        paid = step.cost > paid ? step.cost : paid;
        if (step.gone < 0 || paid > limit) {
            break;
        }
        apply_merge(&s, step);
        g->cost[first + step.gone] = paid;
        if (step.into < 0 && keeps) {
            g->seen[m] = 1;
        }
    }
    if (keeps) {
        store_merging(&s, g, first);
    }
}

size_t
r3d_texture_tints_scratch_bytes(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh) {
    const int materials = t->material_count;
    if (mesh->colors == NULL || materials > (UINT16_MAX / R3D_TEXTURE_TINTS) - 1) {
        return 0;
    }
    for (int m = 0; m < materials; m++) {
        if (tints_material(t, m)) {
            return scratch_bytes(materials, materials * R3D_TEXTURE_TINTS);
        }
    }
    return 0;
}

size_t
r3d_texture_tints_group(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, void* scratch) {
    const int materials = t->material_count;
    groups_t g = scratch_at(scratch, materials, materials * R3D_TEXTURE_TINTS);
    if (count_bright(t, mesh, g.bright) == 0) {
        return 0;
    }
    int groups = 0;
    for (int m = 0; m < materials; m++) {
        g.first[m] = (uint16_t)groups;
        g.seen[m] = 0;
        groups += mathi_min((int)g.bright[m], R3D_TEXTURE_TINTS);
    }
    g.first[materials] = (uint16_t)groups;
    group(t, mesh, &g);
    memset(g.seen, 0, (size_t)materials * sizeof *g.seen);
    return tints_bytes(materials, keep(t, &g), mesh->triangle_count);
}

void
r3d_texture_tints_price(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, void* scratch) {
    const int materials = t->material_count;
    const groups_t g = scratch_at(scratch, materials, materials * R3D_TEXTURE_TINTS);
    memset(g.weight, 0, (size_t)g.first[materials] * sizeof *g.weight);
    weigh_t w = {mesh, &g};
    for_each_lit(t, mesh, weigh, &w);
    for (int m = 0; m < materials; m++) {
        merge_material(&t->materials[m], &g, m, FLT_MAX);
    }
}

int
r3d_texture_tints_left(const r3d_mesh_texturing_t* t, void* scratch, float limit) {
    const int materials = t->material_count;
    const groups_t g = scratch_at(scratch, materials, materials * R3D_TEXTURE_TINTS);
    int left = 0;
    for (int k = 0; k < g.first[materials]; k++) {
        left += g.kept[k] && g.cost[k] > limit;
    }
    return left;
}

size_t
r3d_texture_tints_bytes(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, int tints) {
    return tints == 0 ? 0 : tints_bytes(t->material_count, tints, mesh->triangle_count);
}

int
r3d_texture_tints_merge(const r3d_mesh_texturing_t* t, void* scratch, float limit) {
    const int materials = t->material_count;
    const groups_t g = scratch_at(scratch, materials, materials * R3D_TEXTURE_TINTS);
    int left = 0;
    for (int m = 0; m < materials; m++) {
        merge_material(&t->materials[m], &g, m, limit);
        for (int k = g.first[m]; k < g.first[m + 1]; k++) {
            left += g.kept[k];
        }
    }
    return left;
}

r3d_texture_tints_t*
r3d_texture_tints_make(const r3d_mesh_texturing_t* t, const r3d_lit_mesh_t* mesh, void* scratch, void* block) {
    const int materials = t->material_count;
    const groups_t g = scratch_at(scratch, materials, materials * R3D_TEXTURE_TINTS);
    int tints = 0;
    for (int k = 0; k < g.first[materials]; k++) {
        tints += g.kept[k];
    }
    return make_tints(t, mesh, &g, tints, block);
}
