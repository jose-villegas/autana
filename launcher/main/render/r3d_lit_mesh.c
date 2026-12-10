#include "render/r3d_lit_mesh.h"
#include "render/curve/r3d_curve_lod.h"

#include <limits.h>
#include <math.h>
#include <stddef.h>
#include <string.h>
#include "asset/asset_bytes.h"
#include "asset/asset_entry.h"
#include "math/scalar/mathi.h"
#include "render/lcol_format.h"
#include "render/llod_format.h"
#include "render/lmor_format.h"

/* The entry's bytes are the structs' own layout, written by lit_mesh.py. */
_Static_assert(sizeof(r3d_lit_landing_t) == LMOR_LANDING_SIZE, "a landing point is LMOR_LANDING_SIZE bytes");
_Static_assert(sizeof(r3d_lit_cluster_t) == 24 && offsetof(r3d_lit_cluster_t, bounds) == 8
                   && offsetof(r3d_lit_cluster_t, double_sided) == 20 && offsetof(r3d_lit_cluster_t, back_first) == 22,
               "r3d_lit_cluster_t is not the layout lit_mesh.py writes");
_Static_assert(sizeof(r3d_lit_node_t) == 16 && offsetof(r3d_lit_node_t, first) == 12
                   && offsetof(r3d_lit_node_t, leaf) == 15,
               "r3d_lit_node_t is not the layout lit_mesh.py writes");
_Static_assert(sizeof(r3d_lit_cluster_lod_t) == 4 && sizeof(r3d_lit_lod_group_t) == 12
                   && offsetof(r3d_lit_lod_group_t, error) == 8 && offsetof(r3d_lit_lod_group_t, saves) == 10,
               "the LOD records are not the layout lit_mesh.py writes");

enum {
    HEADER_WORDS = 12,
    ENTRY_ALIGNMENT = 4,
    COUNT_VERTEX = 0,
    COUNT_TRIANGLE,
    COUNT_CLUSTER,
    COUNT_NODE,
    POSITION_SCALE,
    AT_POSITIONS,
    AT_COLORS,
    AT_TRIANGLES,
    AT_CLUSTERS,
    AT_NODES,
    AT_FACE_COLORS,
    AT_BACK_COLORS,
};

_Static_assert(HEADER_WORDS * sizeof(uint32_t) == R3D_LIT_MESH_HEADER_BYTES, "the header is its words");

#define VERTEX_LIMIT 65535U /* triangles index vertices with 16 bits */

static uint32_t
word(const uint8_t* data, int index) {
    return asset_read_u32(data + ((size_t)index * sizeof(uint32_t)));
}

/* A pointer to `count` items of `bytes` each at `offset`, or NULL when they
 * do not fit the entry, or sit off a 4-byte boundary the structs need. */
static const void*
array_at(const asset_view_t* asset, uint32_t offset, uint32_t count, uint32_t bytes) {
    if (offset % 4U != 0 || offset < HEADER_WORDS * 4U) {
        return NULL;
    }
    if ((uint64_t)offset + ((uint64_t)count * bytes) > asset->size) {
        return NULL;
    }
    return asset->data + offset;
}

static bool
clusters_are_inside(const r3d_lit_mesh_t* mesh) {
    for (int c = 0; c < mesh->cluster_count; c++) {
        const r3d_lit_cluster_t* cluster = &mesh->clusters[c];
        if ((int)cluster->vertex_first + cluster->vertex_count > mesh->vertex_count
            || (int)cluster->triangle_first + cluster->triangle_count > mesh->triangle_count) {
            return false;
        }
        for (int t = 0; t < cluster->triangle_count; t++) {
            for (int corner = 0; corner < 3; corner++) {
                const int vertex = mesh->triangles[cluster->triangle_first + t][corner];
                if (vertex < cluster->vertex_first || vertex >= cluster->vertex_first + cluster->vertex_count) {
                    return false;
                }
            }
        }
    }
    return true;
}

/* The clusters tile both the vertices and the triangles in order. */
static bool
clusters_tile(const r3d_lit_mesh_t* mesh) {
    int vertices = 0;
    int triangles = 0;
    for (int c = 0; c < mesh->cluster_count; c++) {
        const r3d_lit_cluster_t* cluster = &mesh->clusters[c];
        if (cluster->vertex_first != vertices || cluster->triangle_first != triangles) {
            return false;
        }
        vertices += cluster->vertex_count;
        triangles += cluster->triangle_count;
    }
    return vertices == mesh->vertex_count && triangles == mesh->triangle_count;
}

/* The back colour entries the double-sided clusters hold, one per vertex
 * (`per_vertex`) or per triangle, when their runs tile them from 0 in
 * cluster order and every single-sided cluster's back_first is 0; else -1.
 * Checked only where back colours are there to read. */
static int
back_entries(const r3d_lit_mesh_t* mesh, bool per_vertex) {
    int end = 0;
    for (int c = 0; c < mesh->cluster_count; c++) {
        const r3d_lit_cluster_t* cluster = &mesh->clusters[c];
        if (cluster->back_first != (cluster->double_sided ? end : 0) || cluster->reserved != 0) {
            return -1;
        }
        end += cluster->double_sided ? (per_vertex ? cluster->vertex_count : cluster->triangle_count) : 0;
    }
    return end;
}

static bool
nodes_are_inside(const r3d_lit_mesh_t* mesh) {
    for (int n = 0; n < mesh->node_count; n++) {
        const r3d_lit_node_t* node = &mesh->nodes[n];
        const int limit = node->leaf ? mesh->cluster_count : mesh->node_count;
        if ((int)node->first + node->count > limit) {
            return false;
        }
        /* An inner node's children come after it, so a walk down the tree
         * always ends, and they fit the walk's ordering. */
        if (!node->leaf && ((int)node->first <= n || node->count > R3D_LIT_NODE_CHILDREN_MAX)) {
            return false;
        }
    }
    return true;
}

/* A group's id names a group, or none. */
static bool
lod_id_fits(uint16_t id, int group_count) {
    return id == R3D_LOD_NONE || id < group_count;
}

/* The pick's ordering (render/r3d_lod.h): a cluster's own group, the one
 * simplified into it, sits inside its parent with R3D_LOD_ENCLOSE_MARGIN to
 * spare and has no larger error, so a parent never projects smaller. */
static bool
lod_is_ordered(const r3d_lit_mesh_t* mesh) {
    for (int c = 0; c < mesh->cluster_count; c++) {
        const r3d_lit_cluster_lod_t lod = mesh->cluster_lod[c];
        if (!lod_id_fits(lod.own, mesh->lod_group_count) || !lod_id_fits(lod.parent, mesh->lod_group_count)) {
            return false;
        }
        if (lod.own == R3D_LOD_NONE || lod.parent == R3D_LOD_NONE) {
            continue;
        }
        const r3d_lit_lod_group_t* inner = &mesh->lod_groups[lod.own];
        const r3d_lit_lod_group_t* outer = &mesh->lod_groups[lod.parent];
        if (inner->error > outer->error
            || !spheres_contains_ball(outer->bounds, inner->bounds, R3D_LOD_ENCLOSE_MARGIN)) {
            return false;
        }
    }
    for (int g = 0; g < mesh->lod_group_count; g++) {
        if (mesh->lod_groups[g].bounds.radius < 0) {
            return false;
        }
    }
    return true;
}

/* Whether every cluster under `node` is finest, or with `finest` false,
 * every one coarse. A tree deeper than R3D_LIT_TREE_DEPTH_MAX is neither:
 * the walk's stack holds R3D_LIT_WALK_DEEPEST, the least that walks a tree
 * within it, so it stays small on the open's stack. */
static bool
subtree_is(const r3d_lit_mesh_t* mesh, int node, bool finest) {
    uint16_t stack[R3D_LIT_WALK_DEEPEST];
    int top = 0;
    stack[top++] = (uint16_t)node;
    while (top > 0) {
        const r3d_lit_node_t* n = &mesh->nodes[stack[--top]];
        for (int i = 0; i < n->count; i++) {
            if (n->leaf) {
                if ((mesh->cluster_lod[n->first + i].own == R3D_LOD_NONE) != finest) {
                    return false;
                }
            } else if (top < R3D_LIT_WALK_DEEPEST) {
                stack[top++] = (uint16_t)(n->first + i);
            } else {
                return false;
            }
        }
    }
    return true;
}

/* The first coarse cluster when every finest cluster comes before every
 * coarse one and those run in the order of their own group; else -1. */
static int
coarse_run_first(const r3d_lit_mesh_t* mesh) {
    int first = mesh->cluster_count;
    for (int c = 0; c < mesh->cluster_count; c++) {
        const uint16_t own = mesh->cluster_lod[c].own;
        if (own == R3D_LOD_NONE ? first < c : (first < c && own < mesh->cluster_lod[c - 1].own)) {
            return -1;
        }
        first = own == R3D_LOD_NONE ? c + 1 : first;
    }
    return first;
}

void
r3d_lit_mesh_find_levels(r3d_lit_mesh_t* mesh) {
    mesh->lod_finest_root = 0;
    mesh->lod_coarse_first = 0;
    mesh->lod_finest_triangles = 0;
    for (int c = 0; mesh->cluster_lod != NULL && c < mesh->cluster_count; c++) {
        if (mesh->cluster_lod[c].own == R3D_LOD_NONE) {
            mesh->lod_finest_triangles += mesh->clusters[c].triangle_count;
        }
    }
    const r3d_lit_node_t* root = &mesh->nodes[0];
    const int first = mesh->cluster_lod == NULL ? -1 : coarse_run_first(mesh);
    if (first < 0 || root->leaf || root->count != 2 || !subtree_is(mesh, root->first, true)
        || !subtree_is(mesh, root->first + 1, false)) {
        return;
    }
    mesh->lod_finest_root = root->first;
    mesh->lod_coarse_first = (uint16_t)first;
}

static void
clear_levels(r3d_lit_mesh_t* mesh) {
    mesh->cluster_lod = NULL;
    mesh->lod_groups = NULL;
    mesh->lod_group_count = 0;
    mesh->lod_error_least = 0;
    mesh->lod_finest_root = 0;
    mesh->lod_coarse_first = 0;
    mesh->lod_finest_triangles = 0;
}

/* Fills the levels in place, not through a copy of the mesh: the load path's stack holds no second mesh. */
asset_status_t
r3d_lit_mesh_levels_from_asset(const asset_view_t* levels, r3d_lit_mesh_t* mesh) {
    clear_levels(mesh);
    const asset_status_t status =
        asset_entry_validate(*levels, LLOD_VERSION, LLOD_AT_VERSION, LLOD_HEADER_SIZE, ENTRY_ALIGNMENT);
    if (status != ASSET_OK) {
        return status;
    }
    const uint16_t groups = asset_read_u16(levels->data + LLOD_AT_GROUP_COUNT);
    const uint32_t clusters = asset_read_u32(levels->data + LLOD_AT_CLUSTER_COUNT);
    if (clusters != (uint32_t)mesh->cluster_count || groups == 0) {
        return ASSET_ERR_FORMAT;
    }
    if (groups >= R3D_LOD_NONE) {
        return ASSET_ERR_BOUNDS;
    }
    const uint64_t groups_at = LLOD_HEADER_SIZE + ((uint64_t)clusters * sizeof(r3d_lit_cluster_lod_t));
    if (groups_at + ((uint64_t)groups * sizeof(r3d_lit_lod_group_t)) != levels->size) {
        return ASSET_ERR_BOUNDS;
    }
    mesh->cluster_lod = (const void*)(levels->data + LLOD_HEADER_SIZE);
    mesh->lod_groups = (const void*)(levels->data + groups_at);
    mesh->lod_group_count = groups;
    if (!lod_is_ordered(mesh)) {
        clear_levels(mesh);
        return ASSET_ERR_FORMAT;
    }
    mesh->lod_error_least = UINT16_MAX;
    for (int g = 0; g < groups; g++) {
        mesh->lod_error_least =
            mesh->lod_groups[g].error < mesh->lod_error_least ? mesh->lod_groups[g].error : mesh->lod_error_least;
    }
    r3d_lit_mesh_find_levels(mesh);
    return ASSET_OK;
}

asset_status_t
r3d_lit_mesh_morph_from_asset(const asset_view_t* morph, r3d_lit_mesh_t* mesh) {
    mesh->morph_shift = NULL;
    mesh->morph_delta = NULL;
    mesh->morph_landing = NULL;
    const asset_status_t status =
        asset_entry_validate(*morph, LMOR_VERSION, LMOR_AT_VERSION, LMOR_HEADER_SIZE, ENTRY_ALIGNMENT);
    if (status != ASSET_OK) {
        return status;
    }
    const uint16_t flags = asset_read_u16(morph->data + LMOR_AT_FLAGS);
    const uint32_t clusters = asset_read_u32(morph->data + LMOR_AT_CLUSTER_COUNT);
    const uint32_t vertices = asset_read_u32(morph->data + LMOR_AT_VERTEX_COUNT);
    if (mesh->cluster_lod == NULL || clusters != (uint32_t)mesh->cluster_count
        || vertices != (uint32_t)mesh->vertex_count || (flags & ~LMOR_LANDING) != 0
        || ((flags & LMOR_LANDING) != 0 && mesh->face_colors != NULL)) {
        return ASSET_ERR_FORMAT;
    }
    const uint64_t deltas_at = LMOR_HEADER_SIZE + mathi_size_ceil(clusters, ENTRY_ALIGNMENT);
    const uint64_t landing_at = deltas_at + mathi_size_ceil((size_t)vertices * LMOR_AXES, ENTRY_ALIGNMENT);
    const uint64_t end = landing_at + ((flags & LMOR_LANDING) != 0 ? (uint64_t)vertices * LMOR_LANDING_SIZE : 0U);
    if (end != morph->size) {
        return ASSET_ERR_BOUNDS;
    }
    const uint8_t* shift = morph->data + LMOR_HEADER_SIZE;
    for (uint32_t c = 0; c < clusters; c++) {
        if (shift[c] > LMOR_SHIFT_MAX) {
            return ASSET_ERR_FORMAT;
        }
    }
    const r3d_lit_landing_t* landing = (flags & LMOR_LANDING) != 0 ? (const void*)(morph->data + landing_at) : NULL;
    for (uint32_t v = 0; landing != NULL && v < vertices; v++) {
        if (landing[v].triangle >= mesh->triangle_count
            || landing[v].weight[0] + landing[v].weight[1] > (int)LMOR_WEIGHT_WHOLE) {
            return ASSET_ERR_FORMAT;
        }
    }
    mesh->morph_shift = shift;
    mesh->morph_delta = (const void*)(morph->data + deltas_at);
    mesh->morph_landing = landing;
    return ASSET_OK;
}

/* Back colours, in the mesh's own encoding, cover every double-sided
 * cluster or none (front colours both ways); a colourless mesh takes them
 * from its colour set. */
static asset_status_t
read_backs(const asset_view_t* asset, uint32_t back_at, r3d_lit_mesh_t* mesh) {
    if (back_at == 0) {
        return ASSET_OK;
    }
    const bool per_vertex = mesh->colors != NULL;
    const int backs = per_vertex || mesh->face_colors != NULL ? back_entries(mesh, per_vertex) : 0;
    if (backs <= 0) {
        return ASSET_ERR_FORMAT;
    }
    const void* back = array_at(asset, back_at, (uint32_t)backs, per_vertex ? 3U : 2U);
    if (back == NULL) {
        return ASSET_ERR_BOUNDS;
    }
    mesh->back_colors = per_vertex ? back : NULL;
    mesh->back_face_colors = per_vertex ? NULL : back;
    mesh->back_count = backs;
    return ASSET_OK;
}

asset_status_t
r3d_lit_mesh_from_asset(const asset_view_t* asset, r3d_lit_mesh_t* mesh) {
    *mesh = (r3d_lit_mesh_t){0};
    const asset_status_t status = asset_entry_validate(*asset, ASSET_ENTRY_UNVERSIONED, ASSET_ENTRY_UNVERSIONED,
                                                       HEADER_WORDS * sizeof(uint32_t), ENTRY_ALIGNMENT);
    if (status != ASSET_OK) {
        return status;
    }
    const uint32_t vertices = word(asset->data, COUNT_VERTEX);
    const uint32_t triangles = word(asset->data, COUNT_TRIANGLE);
    const uint32_t clusters = word(asset->data, COUNT_CLUSTER);
    const uint32_t nodes = word(asset->data, COUNT_NODE);
    const uint32_t colors_at = word(asset->data, AT_COLORS);
    const uint32_t face_at = word(asset->data, AT_FACE_COLORS);
    const uint32_t back_at = word(asset->data, AT_BACK_COLORS);
    if (vertices > VERTEX_LIMIT || triangles > VERTEX_LIMIT || clusters > VERTEX_LIMIT || nodes > VERTEX_LIMIT) {
        return ASSET_ERR_BOUNDS;
    }
    const uint32_t scale = word(asset->data, POSITION_SCALE);
    /* Colourless prototypes receive their lighting at scene open. */
    if (clusters == 0 || nodes == 0 || (colors_at != 0 && face_at != 0) || scale == 0 || scale > INT_MAX) {
        return ASSET_ERR_FORMAT;
    }
    r3d_lit_mesh_t built = {
        .positions = array_at(asset, word(asset->data, AT_POSITIONS), vertices, 6),
        .colors = colors_at == 0 ? NULL : array_at(asset, colors_at, vertices, 3),
        .triangles = array_at(asset, word(asset->data, AT_TRIANGLES), triangles, 6),
        .clusters = array_at(asset, word(asset->data, AT_CLUSTERS), clusters, sizeof(r3d_lit_cluster_t)),
        .nodes = array_at(asset, word(asset->data, AT_NODES), nodes, sizeof(r3d_lit_node_t)),
        .vertex_count = (int)vertices,
        .triangle_count = (int)triangles,
        .cluster_count = (int)clusters,
        .node_count = (int)nodes,
        .position_scale = (int)scale,
        .face_colors = face_at == 0 ? NULL : array_at(asset, face_at, triangles, 2),
    };
    const bool colours_fit = (colors_at == 0 || built.colors != NULL) && (face_at == 0 || built.face_colors != NULL);
    if (built.positions == NULL || built.triangles == NULL || built.clusters == NULL || built.nodes == NULL
        || !colours_fit || !clusters_are_inside(&built) || !nodes_are_inside(&built)) {
        return ASSET_ERR_BOUNDS;
    }
    if (!clusters_tile(&built)) {
        return ASSET_ERR_FORMAT;
    }
    const asset_status_t backs = read_backs(asset, back_at, &built);
    if (backs != ASSET_OK) {
        return backs;
    }
    *mesh = built;
    return ASSET_OK;
}

static asset_status_t
sibling_name(const char* mesh_id, const char* suffix, char out[ASSET_NAME_MAX]) {
    const size_t length = strlen(mesh_id);
    const size_t tail = strlen(suffix) + 1;
    if (length == 0) {
        return ASSET_ERR_FORMAT;
    }
    if (length + tail > ASSET_NAME_MAX) {
        return ASSET_ERR_BOUNDS;
    }
    memcpy(out, mesh_id, length);
    memcpy(out + length, suffix, tail);
    return ASSET_OK;
}

asset_status_t
r3d_lit_mesh_open_sibling(const asset_pack_t* pack, const char* id, const char* suffix, uint32_t type, bool required,
                          asset_view_t* entry) {
    *entry = (asset_view_t){0};
    char name[ASSET_NAME_MAX];
    asset_status_t status = sibling_name(id, suffix, name);
    if (status == ASSET_OK) {
        status = asset_pack_find(pack, name, type, entry);
    }
    return status == ASSET_ERR_NOT_FOUND && !required ? ASSET_OK : status;
}

size_t
r3d_lit_mesh_curve_bytes(r3d_curve_set_t set) {
    return (r3d_curve_knot_count(set) * sizeof(uint16_t)) + ((size_t)R3D_CURVE_RUNS(set.curve_count) * sizeof(box3s_t));
}

void
r3d_lit_mesh_attach_curves(r3d_lit_mesh_t* mesh, r3d_curve_set_t set, uint16_t* block) {
    mesh->curves = set.curves;
    mesh->curve_count = (uint16_t)set.curve_count;
    if (block != NULL) {
        box3s_t* runs = (box3s_t*)(void*)(block + r3d_curve_knot_count(set));
        r3d_curve_knot_errors(set, block);
        r3d_curve_run_boxes(set, runs);
        mesh->curve_errors = block;
        mesh->curve_runs = runs;
    }
}

/* Out of line: its name and view stay off the stack the levels' walk adds to. */
static __attribute__((noinline)) asset_status_t
open_curves(const asset_pack_t* pack, const char* id, r3d_lit_mesh_t* mesh, memory_take_fn take) {
    asset_view_t asset;
    asset_status_t status = r3d_lit_mesh_open_sibling(pack, id, R3D_CURVE_NAME_SUFFIX, R3D_CURVE_ASSET, false, &asset);
    if (status != ASSET_OK || asset.data == NULL) {
        return status;
    }
    r3d_curve_set_t set;
    status = r3d_curve_set_from_asset(asset, &set);
    if (status == ASSET_OK) {
        uint16_t* block = NULL;
        if (take != NULL && set.curve_count != 0) {
            block = take(r3d_lit_mesh_curve_bytes(set), _Alignof(uint16_t));
            if (block == NULL) {
                return ASSET_ERR_MEMORY;
            }
        }
        r3d_lit_mesh_attach_curves(mesh, set, block);
    }
    return status;
}

asset_status_t
r3d_lit_mesh_open(const asset_pack_t* pack, const char* id, r3d_lit_mesh_t* mesh, memory_take_fn take) {
    *mesh = (r3d_lit_mesh_t){0};
    asset_view_t asset;
    asset_status_t status = asset_pack_find(pack, id, R3D_LIT_MESH_ASSET, &asset);
    if (status != ASSET_OK) {
        return status;
    }
    status = r3d_lit_mesh_from_asset(&asset, mesh);
    if (status == ASSET_OK) {
        status = r3d_lit_mesh_open_sibling(pack, id, LLOD_NAME_SUFFIX, LLOD_ASSET, false, &asset);
    }
    if (status == ASSET_OK && asset.data != NULL) {
        status = r3d_lit_mesh_levels_from_asset(&asset, mesh);
        if (status == ASSET_OK) {
            status = r3d_lit_mesh_open_sibling(pack, id, LMOR_NAME_SUFFIX, LMOR_ASSET, false, &asset);
        }
        if (status == ASSET_OK && asset.data != NULL) {
            status = r3d_lit_mesh_morph_from_asset(&asset, mesh);
        }
    }
    if (status == ASSET_OK) {
        status = open_curves(pack, id, mesh, take);
    }
    if (status != ASSET_OK) {
        *mesh = (r3d_lit_mesh_t){0};
    }
    return status;
}

uint32_t
r3d_lit_mesh_colour_stride(const r3d_lit_mesh_t* mesh) {
    return (uint32_t)((mesh->colors != NULL ? mesh->vertex_count : mesh->triangle_count) + mesh->back_count);
}

/* Where one colour set lies in an LCOL asset: front colours, then back ones. */
typedef struct {
    bool vertex;
    uint32_t count;
    uint32_t back_count;
    uint32_t stride;
    uint64_t set_bytes;
} lcol_layout_t;

static asset_status_t
lcol_layout(const asset_view_t* asset, uint16_t set, const r3d_lit_mesh_t* mesh, lcol_layout_t* layout) {
    const uint16_t encoding = asset_read_u16(asset->data + LCOL_AT_ENCODING);
    const uint32_t sets = asset_read_u32(asset->data + LCOL_AT_SET_COUNT);
    if (encoding != LCOL_ENCODING_RGB888 && encoding != LCOL_ENCODING_RGB565) {
        return ASSET_ERR_FORMAT;
    }
    layout->vertex = encoding == LCOL_ENCODING_RGB888;
    layout->count = asset_read_u32(asset->data + LCOL_AT_COUNT);
    layout->back_count = asset_read_u32(asset->data + LCOL_AT_BACK_COUNT);
    layout->stride = layout->vertex ? LCOL_RGB888_BYTES : LCOL_RGB565_BYTES;
    const uint32_t expected = (uint32_t)(layout->vertex ? mesh->vertex_count : mesh->triangle_count);
    if (sets == 0 || set >= sets || layout->count != expected
        || (layout->back_count != 0 && (int64_t)layout->back_count != back_entries(mesh, layout->vertex))) {
        return ASSET_ERR_FORMAT;
    }
    layout->set_bytes = (uint64_t)(layout->count + layout->back_count) * layout->stride;
    return LCOL_HEADER_SIZE + (layout->set_bytes * sets) == asset->size ? ASSET_OK : ASSET_ERR_BOUNDS;
}

static asset_status_t
open_colours(const asset_pack_t* pack, const char* mesh_id, uint16_t set, const r3d_lit_mesh_t* mesh,
             r3d_lit_mesh_t* out, bool single) {
    asset_view_t view;
    asset_status_t status = r3d_lit_mesh_open_sibling(pack, mesh_id, LCOL_NAME_SUFFIX, LCOL_ASSET, true, &view);
    if (status == ASSET_OK) {
        status = asset_entry_validate(view, LCOL_VERSION, LCOL_AT_VERSION, LCOL_HEADER_SIZE, ENTRY_ALIGNMENT);
    }
    if (status == ASSET_OK && single && asset_read_u32(view.data + LCOL_AT_SET_COUNT) != 1) {
        return ASSET_ERR_FORMAT;
    }
    lcol_layout_t layout;
    if (status == ASSET_OK) {
        status = lcol_layout(&view, set, mesh, &layout);
    }
    if (status != ASSET_OK || out == NULL) {
        return status;
    }
    if (mesh->colors != NULL || mesh->face_colors != NULL) {
        return ASSET_ERR_FORMAT;
    }
    const uint8_t* colors = view.data + LCOL_HEADER_SIZE + (layout.set_bytes * set);
    const void* back = layout.back_count == 0 ? NULL : colors + ((size_t)layout.count * layout.stride);
    out->colors = layout.vertex ? (const void*)colors : NULL;
    out->face_colors = layout.vertex ? NULL : (const void*)colors;
    out->back_colors = layout.vertex ? back : NULL;
    out->back_face_colors = layout.vertex ? NULL : back;
    out->back_count = (int)layout.back_count;
    return ASSET_OK;
}

asset_status_t
r3d_lit_mesh_open_colours(const asset_pack_t* pack, const char* mesh_id, uint16_t set, r3d_lit_mesh_t* mesh) {
    return open_colours(pack, mesh_id, set, mesh, mesh, false);
}

asset_status_t
r3d_lit_mesh_validate_colours(const asset_pack_t* pack, const char* mesh_id, uint16_t set, const r3d_lit_mesh_t* mesh) {
    return open_colours(pack, mesh_id, set, mesh, NULL, false);
}

asset_status_t
r3d_lit_mesh_single_colour_set(const asset_pack_t* pack, const char* mesh_id, const r3d_lit_mesh_t* mesh) {
    return open_colours(pack, mesh_id, 0, mesh, NULL, true);
}

static box3f_t
mesh_bounds(const r3d_lit_mesh_t* mesh) {
    box3f_t box = box3f_from_box3s(mesh->nodes[0].bounds, 1.0F);
    for (int i = 0; i < mesh->curve_count; i++) {
        box = box3f_union(box, box3f_from_box3s(r3d_curve_box(&mesh->curves[i]), 1.0F));
    }
    const float units = 1.0F / (float)mesh->position_scale;
    return (box3f_t){vec3f_scale(box.lo, units), vec3f_scale(box.hi, units)};
}

spheref_t
r3d_lit_mesh_bounding_sphere(const r3d_lit_mesh_t* mesh) {
    const float units = 1.0F / (float)mesh->position_scale;
    const vec3f_t mid = box3f_centre(mesh_bounds(mesh));
    float furthest = 0.0F;
    for (int i = 0; i < mesh->vertex_count; i++) {
        const vec3f_t p = vec3f_from_vec3s(vec3s_from_array(mesh->positions[i]), units);
        const vec3f_t d = vec3f_sub(p, mid);
        furthest = fmaxf(furthest, vec3f_dot(d, d));
    }
    for (int i = 0; i < mesh->curve_count; i++) {
        const box3s_t box = r3d_curve_box(&mesh->curves[i]);
        for (int k = 0; k < BOX3_CORNERS; k++) {
            const vec3f_t d = vec3f_sub(vec3f_from_vec3s(box3s_corner(box, k), units), mid);
            furthest = fmaxf(furthest, vec3f_dot(d, d));
        }
    }
    return (spheref_t){mid, sqrtf(furthest)};
}

box3f_t
r3d_lit_mesh_world_bounds(const r3d_lit_mesh_t* mesh, const mat4f_t* model) {
    return r3d_box_placed(mesh_bounds(mesh), model);
}

box3f_t
r3d_box_placed(box3f_t box, const mat4f_t* model) {
    if (model == NULL) {
        return box;
    }
    box3f_t world = box3f_empty();
    for (int k = 0; k < BOX3_CORNERS; k++) {
        world = box3f_extend(world, mat4f_apply(model, box3f_corner(box, k)));
    }
    return world;
}
