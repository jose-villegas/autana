/*
 * r3d_lit_mesh, a triangle mesh whose lighting was baked into one sRGB colour
 * per vertex, split into meshlets: compact clusters of a few dozen triangles.
 * A renderer culls a cluster's vertices and triangles together. Each cluster
 * owns a contiguous range of both arrays, and its triangles index only its
 * own vertices. The clusters are the leaves of a tree rooted at nodes[0], so
 * a whole subtree is culled with one box test.
 *
 * A mesh is an asset-pack entry (docs/assets/formats/LMSH.md): its arrays sit at
 * offsets inside the entry, and r3d_lit_mesh_t is a view built once from
 * them, so the renderer reads pointers as it always did and nothing is copied.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "asset/asset_pack.h"
#include "core/memory.h"
#include "math/geometry/box3f.h"
#include "math/geometry/box3s.h"
#include "math/geometry/spheref.h"
#include "math/geometry/spheres.h"
#include "math/linear/mat4f.h"
#include "render/curve/r3d_curve.h"

typedef struct {
    uint16_t vertex_first, vertex_count;
    uint16_t triangle_first, triangle_count;
    box3s_t bounds; /* bounds of its vertices, position ticks */
    bool double_sided;
    uint8_t reserved; /* 0 */
    /* A double-sided cluster's first entry in the mesh's back colours: its
     * vertices' there, or its triangles' for face colours, in order; the
     * double-sided clusters' runs tile that array in cluster order. 0 for a
     * single-sided cluster. */
    uint16_t back_first;
} r3d_lit_cluster_t;

/* The tree lit_mesh.py writes: a node has at most eight children, and no
 * leaf lies more than R3D_LIT_TREE_DEPTH_MAX edges below the root. */
#define R3D_LIT_NODE_CHILDREN_MAX 8
#define R3D_LIT_TREE_DEPTH_MAX    10
/* What a depth-first walk of a tree within R3D_LIT_TREE_DEPTH_MAX holds
 * pending at most: each level's unvisited siblings, and the node in hand. */
#define R3D_LIT_WALK_DEEPEST      ((R3D_LIT_TREE_DEPTH_MAX * (R3D_LIT_NODE_CHILDREN_MAX - 1)) + 1)
/* A walk's stack, with room to spare. */
#define R3D_LIT_WALK_STACK_MAX    256
_Static_assert(R3D_LIT_WALK_DEEPEST <= R3D_LIT_WALK_STACK_MAX, "a deepest walk fits its stack");

typedef struct {
    box3s_t bounds; /* bounds of everything below, position ticks */
    uint16_t first; /* first child node, or a leaf's first cluster */
    uint8_t count;  /* children, or a leaf's clusters */
    bool leaf;
} r3d_lit_node_t;

/* Levels of detail (docs/render/frame/Levels-of-Detail.md): a mesh may carry coarser
 * clusters beside its finest ones, each simplified from a group of finer
 * clusters with the group's border kept. A group is drawn coarse when its
 * error, projected, is small enough (render/r3d_lod.h); then its clusters
 * give way to the ones simplified from it. Both sides of a switch read the
 * one group record, so neighbours never crack. */
#define R3D_LOD_NONE           0xFFFFU /* own: a finest cluster; parent: a group never drawn coarse */
/* Position ticks a parent group's bounds keep beyond those of each group
 * simplified into it, so float rounding in the pick cannot reorder them. */
#define R3D_LOD_ENCLOSE_MARGIN 1

typedef struct {
    uint16_t own;    /* the group simplified into this cluster */
    uint16_t parent; /* the group this cluster belongs to */
} r3d_lit_cluster_lod_t;

typedef struct {
    spheres_t bounds; /* position ticks; holds the bounds of every group simplified into it */
    uint16_t error;   /* position ticks; at least that of every group simplified into it */
    /* Triangles drawn fewer when the group turns coarse: those of the
     * clusters it holds less those simplified from it. A parent's add to
     * its sources', so a cut's triangles are the finest less the saves of
     * its coarse groups. */
    int16_t saves;
} r3d_lit_lod_group_t;

typedef struct {
    const int16_t (*positions)[3];  /* ticks; position_scale ticks per model unit */
    const uint8_t (*colors)[3];     /* NULL for face colours or a colourless prototype */
    const uint16_t (*triangles)[3]; /* counter-clockwise seen from the front */
    const r3d_lit_cluster_t* clusters;
    const r3d_lit_node_t* nodes; /* children of a node sit together */
    int vertex_count, triangle_count, cluster_count, node_count;
    int position_scale;
    const uint16_t* face_colors; /* target-format RGB565, one per triangle, or NULL */
    /* What a double-sided cluster's triangles show from behind, picked by
     * facing at triangle setup (docs/assets/formats/LMSH.md): back_colors
     * beside colors, back_face_colors beside face_colors, back_count entries
     * from each cluster's back_first; NULL draws the front colours both ways. */
    const uint8_t (*back_colors)[3];
    const uint16_t* back_face_colors;
    int back_count;
    const r3d_lit_cluster_lod_t* cluster_lod; /* one per cluster, or NULL: every cluster is finest */
    const r3d_lit_lod_group_t* lod_groups;
    int lod_group_count;
    /* Position ticks: the least error of any group, which bounds when the
     * pick can skip a pose (render/lod/r3d_lod.h); 0 never skips. */
    uint16_t lod_error_least;
    /* The node the cluster walk starts at: the root's first child when it
     * holds the finest clusters and its second the coarse ones, in the order
     * of the group simplified into each; the walk then takes the coarse
     * clusters of the picked cut from their groups. Else the root, 0
     * (r3d_lit_mesh_find_levels()). */
    uint16_t lod_finest_root;
    uint16_t lod_coarse_first; /* the first coarse cluster, with lod_finest_root set */
    uint16_t curve_count;      /* 0 when it has no LCRV sibling */
    /* Geomorph targets (render/lmor_format.h), or NULL: where each vertex
     * lands on the coarse surface of its cluster's parent group, as
     * delta << shift ticks; morph_landing, the coarse triangle and corner
     * weights there, whose colours the vertex blends toward. */
    const uint8_t* morph_shift;                  /* one per cluster */
    const int8_t (*morph_delta)[3];              /* one per vertex */
    const struct r3d_lit_landing* morph_landing; /* one per vertex, or NULL */
    int lod_finest_triangles;                    /* the finest level's, with cluster_lod set */
    /* Textures over some clusters (render/texture/r3d_texture.h), or NULL:
     * every cluster draws its vertex colours alone. Lit by vertex colours,
     * so set only on a mesh without face colours. */
    const struct r3d_mesh_texturing* texturing;

    /* Its LCRV sibling's rows, their knots after them in the entry (r3d_lit_mesh_curves()); none: 0, NULL. */
    const r3d_curve_t* curves;
    const uint16_t* curve_errors; /* one load-time error per knot, owned by the opener's allocator */
    const box3s_t* curve_runs;    /* each R3D_CURVE_RUN curves' box, in the errors' allocation; NULL: none */
    /* Its textures' materials lit in the hues of these vertex colours
     * (render/texture/r3d_texture_tint.h), or NULL: each draws its material. */
    const struct r3d_texture_tints* tints;
} r3d_lit_mesh_t;

/* Where a vertex lands on the coarse level: triangle `triangle`'s corners
 * weighted weight[0], weight[1] and LMOR_WEIGHT_WHOLE minus both. */
typedef struct r3d_lit_landing {
    uint16_t triangle;
    uint8_t weight[2];
} r3d_lit_landing_t;

/* A mesh's curves as r3d_curve_set_at() describes them. */
static inline r3d_curve_set_t
r3d_lit_mesh_curves(const r3d_lit_mesh_t* mesh) {
    return r3d_curve_set_at(mesh->curves, mesh->curve_count);
}

/* Attaches curves and their load-time data, kept in `block`: r3d_lit_mesh_curve_bytes() at uint16_t alignment, or
 * NULL for none. */
size_t r3d_lit_mesh_curve_bytes(r3d_curve_set_t set);
void r3d_lit_mesh_attach_curves(r3d_lit_mesh_t* mesh, r3d_curve_set_t set, uint16_t* block);

/* The asset type of a lit mesh entry, and the bytes of its header. */
#define R3D_LIT_MESH_ASSET        ASSET_TYPE('L', 'M', 'S', 'H')
#define R3D_LIT_MESH_HEADER_BYTES 48

/* Fills `mesh` with pointers into `asset`, which must outlive it, after
 * checking every array and every cluster and node range against the entry.
 * On failure `mesh` is zeroed and the status says what was wrong. */
asset_status_t r3d_lit_mesh_from_asset(const asset_view_t* asset, r3d_lit_mesh_t* mesh);

/* Sets lod_finest_root and lod_coarse_first of a mesh with levels laid out
 * as the levels bake lays them: the root's two children, the first holding
 * only finest clusters and the second only coarse ones, and the coarse
 * clusters after the finest in the order of the group simplified into each.
 * Any other layout sets both 0, and the walk covers the whole tree. Also
 * sets lod_finest_triangles. */
void r3d_lit_mesh_find_levels(r3d_lit_mesh_t* mesh);

/* A failed sibling clears only the levels; the geometry remains loaded. */
asset_status_t r3d_lit_mesh_levels_from_asset(const asset_view_t* levels, r3d_lit_mesh_t* mesh);

/* Attaches validated morph targets to a mesh with levels; failure clears
 * only the morph pointers. */
asset_status_t r3d_lit_mesh_morph_from_asset(const asset_view_t* morph, r3d_lit_mesh_t* mesh);

/* Opens the mesh and siblings. The caller's `take` supplies storage for curve errors and owns it on success.
 * A NULL `take` opens for inspection with no curve errors. */
asset_status_t r3d_lit_mesh_open(const asset_pack_t* pack, const char* id, r3d_lit_mesh_t* mesh, memory_take_fn take);

/* The mesh's sibling entry: its id with `suffix`, of `type`. One that is not
 * `required` and is absent leaves `entry` empty. */
asset_status_t r3d_lit_mesh_open_sibling(const asset_pack_t* pack, const char* id, const char* suffix, uint32_t type,
                                         bool required, asset_view_t* entry);

/* Colour ownership: docs/assets/formats/LCOL.md. */
asset_status_t r3d_lit_mesh_open_colours(const asset_pack_t* pack, const char* mesh_id, uint16_t set,
                                         r3d_lit_mesh_t* mesh);

/* Checks a colour set against the mesh geometry, independently of the mesh's current colours. */
asset_status_t r3d_lit_mesh_validate_colours(const asset_pack_t* pack, const char* mesh_id, uint16_t set,
                                             const r3d_lit_mesh_t* mesh);

asset_status_t r3d_lit_mesh_single_colour_set(const asset_pack_t* pack, const char* mesh_id,
                                              const r3d_lit_mesh_t* mesh);

/* The entries of one colour set of `mesh`: a colour per vertex (or per
 * triangle, with face colours), then its back colours. */
uint32_t r3d_lit_mesh_colour_stride(const r3d_lit_mesh_t* mesh);

/* Recomputes every node's bounds from its children's. An inner node's
 * children come after it, so walking from the last node back meets every
 * child before its parent. For a mesh whose vertices move. */
static inline void
r3d_lit_mesh_refit_nodes(r3d_lit_node_t* nodes, int node_count, const r3d_lit_cluster_t* clusters) {
    for (int n = node_count - 1; n >= 0; n--) {
        r3d_lit_node_t* node = &nodes[n];
        node->bounds = box3s_empty();
        for (int i = node->first; i < node->first + node->count; i++) {
            node->bounds = box3s_union(node->bounds, node->leaf ? clusters[i].bounds : nodes[i].bounds);
        }
    }
}

/* A sphere holding the vertices and curve boxes in model units, centred on
 * their union's box, reaching the furthest vertex or curve-box corner. */
spheref_t r3d_lit_mesh_bounding_sphere(const r3d_lit_mesh_t* mesh);

/* The root node and curve bounds carried through `model` (NULL: as they are),
 * in world units, holding the instance's complete geometry. */
box3f_t r3d_lit_mesh_world_bounds(const r3d_lit_mesh_t* mesh, const mat4f_t* model);

/* The box that holds `box` carried through `model` (NULL: as it is). */
box3f_t r3d_box_placed(box3f_t box, const mat4f_t* model);
