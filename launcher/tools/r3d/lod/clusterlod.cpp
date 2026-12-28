// A C interface over meshoptimizer's demo/clusterlod.h, for lod/levels.py:
// builds the cluster level hierarchy of one welded, position-only mesh and
// hands it back as flat arrays. levels.py builds it with meshoptimizer's sources.
#include "lost_surface.h"
#include "meshoptimizer.h"

#include <algorithm>
#include <vector>

namespace {

// The finest clusters a caller hands lod_build: triangles per cluster, each
// cluster's indices consecutive in the mesh's index buffer. clusterlod's first
// meshlet build, the split of the whole mesh, takes these instead of cutting
// its own; every later build (a group's simplified triangles) is meshoptimizer's.
struct Given {
    const unsigned int* triangles = nullptr;
    size_t count = 0;
    bool taken = false;
    bool failed = false;
};

thread_local Given given;

size_t
given_or_built(meshopt_Meshlet* meshlets, unsigned int* meshlet_vertices, unsigned char* meshlet_triangles,
               const unsigned int* indices, size_t index_count, const float* vertex_positions, size_t vertex_count,
               size_t vertex_positions_stride, size_t max_vertices, size_t min_triangles, size_t max_triangles,
               float cone_weight, float split_factor) {
    if (given.triangles == nullptr || given.taken) {
        return meshopt_buildMeshletsFlex(meshlets, meshlet_vertices, meshlet_triangles, indices, index_count,
                                         vertex_positions, vertex_count, vertex_positions_stride, max_vertices,
                                         min_triangles, max_triangles, cone_weight, split_factor);
    }
    given.taken = true;
    // clusterlod sized the buffers for meshoptimizer's own worst case.
    if (given.count > meshopt_buildMeshletsBound(index_count, max_vertices, min_triangles)) {
        given.failed = true;
        return 0;
    }
    std::vector<int> local(vertex_count, -1);
    size_t at = 0, vertex_at = 0;
    for (size_t k = 0; k < given.count; k++) {
        const size_t count = given.triangles[k];
        if (count == 0 || count > max_triangles || at + 3 * count > index_count) {
            given.failed = true;
            return 0;
        }
        meshopt_Meshlet& m = meshlets[k];
        m.vertex_offset = static_cast<unsigned int>(vertex_at);
        m.triangle_offset = static_cast<unsigned int>(at);
        m.vertex_count = 0;
        m.triangle_count = static_cast<unsigned int>(count);
        for (size_t j = at; j < at + 3 * count; j++) {
            const unsigned int v = indices[j];
            if (local[v] < 0) {
                if (m.vertex_count == max_vertices) {
                    given.failed = true;
                    return 0;
                }
                local[v] = static_cast<int>(m.vertex_count++);
                meshlet_vertices[vertex_at++] = v;
            }
            meshlet_triangles[j] = static_cast<unsigned char>(local[v]);
        }
        for (size_t j = m.vertex_offset; j < vertex_at; j++) {
            local[meshlet_vertices[j]] = -1;
        }
        at += 3 * count;
    }
    if (at != index_count) {
        given.failed = true;
        return 0;
    }
    return given.count;
}

// How far what a group lost may pass its own error before it counts as a lost
// piece: the error is an average over the surface, so parts of it lie further.
const double lost_limit = 3;

// Times a group that lost a piece is simplified again, each time with more of
// its costliest pieces held.
const int hold_rounds = 8;

// clodConfig's factor on the fallback's error, set below.
const float sloppy_factor = 2.0f;

thread_local bool two_sided;
thread_local float simplifier_error; // of the group simplified last, without what it lost

// The group simplified last, for the fallback that may follow.
struct Last {
    const unsigned int* indices;
    const float* positions;
    size_t stride;
};

thread_local Last last;

double
most(const std::vector<double>& lost) {
    return *std::max_element(lost.begin(), lost.end());
}

// clusterlod's simplify of a group. One that loses no piece keeps the
// simplifier's result and error. One that does is simplified again with its
// costliest pieces held whole, so small ones go first; of the rounds that reach
// the target the cheapest wins, and its error covers what it still lost and is
// never below the first round's.
size_t
simplify_keeping(unsigned int* destination, const unsigned int* indices, size_t index_count, const float* positions,
                 size_t vertex_count, size_t stride, const float* attributes, size_t attribute_stride,
                 const float* attribute_weights, size_t attribute_count, const unsigned char* locks, size_t target,
                 float target_error, unsigned int options, float* error) {
    const auto simplify = [&](unsigned int* to, const unsigned char* held, float* moved) {
        return meshopt_simplifyWithAttributes(to, indices, index_count, positions, vertex_count, stride, attributes,
                                              attribute_stride, attribute_weights, attribute_count, held, target,
                                              target_error, options, moved);
    };
    size_t best = simplify(destination, locks, error);
    simplifier_error = *error;
    last = Last{indices, positions, stride};
    if (best > target) {
        return best; // the fallback follows
    }
    lost_surface::Fine fine(indices, index_count, positions, stride);
    std::vector<double> lost = fine.lost(destination, best, two_sided);
    if (most(lost) <= lost_limit * *error) {
        return best;
    }
    const float least = *error;
    float moved = *error;
    *error = static_cast<float>(most(lost));
    std::vector<unsigned char> held(locks, locks + vertex_count);
    std::vector<unsigned int> tried(index_count);
    for (int round = 0; round < hold_rounds && most(lost) > moved; round++) {
        const double costly = std::max(most(lost) / 2, static_cast<double>(moved));
        for (size_t v = 0; v < fine.vertices.size(); v++) {
            if (lost[fine.piece(static_cast<int>(v))] >= costly) {
                held[fine.vertices[v]] |= meshopt_SimplifyVertex_Lock;
            }
        }
        const size_t count = simplify(tried.data(), held.data(), &moved);
        if (count > target) {
            break;
        }
        lost = fine.lost(tried.data(), count, two_sided);
        const float cost = std::max(moved, static_cast<float>(most(lost)));
        if (cost < *error) {
            best = count;
            *error = cost;
            simplifier_error = moved;
            std::copy(tried.begin(), tried.begin() + count, destination);
        }
    }
    *error = std::max(*error, least);
    return best;
}

// clusterlod's fallback for a group the simplifier could not halve, over the
// group's corners each on its own; it holds nothing, so what it loses is only charged.
size_t
sloppy_charged(unsigned int* destination, const unsigned int* indices, size_t index_count, const float* positions,
               size_t vertex_count, size_t stride, const unsigned char* locks, size_t target, float target_error,
               float* error) {
    const size_t count = meshopt_simplifySloppy(destination, indices, index_count, positions, vertex_count, stride,
                                                locks, target, target_error, error);
    // clusterlod makes the error absolute and doubles it once this returns.
    const float scale = meshopt_simplifyScale(positions, vertex_count, stride);
    simplifier_error = *error * scale * sloppy_factor;
    std::vector<unsigned int> coarse(count);
    for (size_t i = 0; i < count; i++) {
        coarse[i] = last.indices[destination[i]];
    }
    const double lost = most(lost_surface::Fine(last.indices, index_count, last.positions, last.stride)
                                 .lost(coarse.data(), count, two_sided));
    if (lost > lost_limit * simplifier_error) {
        *error = std::max(*error, static_cast<float>(lost / (scale * sloppy_factor)));
    }
    return count;
}

} // namespace

#define meshopt_buildMeshletsFlex      given_or_built
#define meshopt_simplifyWithAttributes simplify_keeping
#define meshopt_simplifySloppy         sloppy_charged
#define CLUSTERLOD_IMPLEMENTATION
#include "clusterlod.h"
#undef meshopt_buildMeshletsFlex
#undef meshopt_simplifyWithAttributes
#undef meshopt_simplifySloppy

#ifdef _WIN32
#define LOD_API extern "C" __declspec(dllexport)
#else
#define LOD_API extern "C"
#endif

namespace {

struct Levels {
    std::vector<unsigned int> indices;
    std::vector<unsigned int> cluster_first; // first index of each cluster in indices
    std::vector<float> cluster_sphere;       // 4 per cluster
    std::vector<int> cluster_refined;        // group that produced it, or -1 on the finest level
    std::vector<int> cluster_group;          // group it belongs to
    std::vector<float> group_sphere;         // 4 per group
    std::vector<float> group_error;          // FLT_MAX on a terminal group
    std::vector<float> group_moved;          // the simplifier's own part of it, over the levels below too
};

} // namespace

// Regular (border-locked) simplify with the sloppy fallback for stuck groups,
// position error only, both charged for the pieces they lose.
// sided_twice: neither side of a triangle is culled.
// max_triangles is clusterlod's cluster size, 4..256.
// locks, one per vertex or null, holds meshopt_SimplifyVertex_Lock where a
// vertex must stay put at every level.
// cluster_triangles, cluster_count: the finest clusters, or null to let
// clusterlod cut them; a null result when they do not fit its limits.
LOD_API void*
lod_build(const float* positions, size_t vertex_count, const unsigned int* indices, size_t index_count,
          size_t max_triangles, const unsigned char* locks, const unsigned int* cluster_triangles, size_t cluster_count,
          int sided_twice) {
    clodConfig config = clodDefaultConfig(max_triangles);
    config.simplify_permissive = false;
    config.simplify_fallback_sloppy = true;
    config.simplify_error_factor_sloppy = sloppy_factor;
    clodMesh mesh = {};
    mesh.indices = indices;
    mesh.index_count = index_count;
    mesh.vertex_count = vertex_count;
    mesh.vertex_positions = positions;
    mesh.vertex_positions_stride = sizeof(float) * 3;
    mesh.vertex_lock = locks;
    given = Given{cluster_triangles, cluster_count};
    two_sided = sided_twice != 0;
    simplifier_error = 0;
    Levels* out = new Levels();
    clodBuild(config, mesh, [out](clodGroup group, const clodCluster* clusters, size_t count) -> int {
        const int id = static_cast<int>(out->group_error.size());
        out->group_sphere.insert(out->group_sphere.end(), group.simplified.center, group.simplified.center + 3);
        out->group_sphere.push_back(group.simplified.radius);
        out->group_error.push_back(group.simplified.error);
        float moved = simplifier_error;
        for (size_t i = 0; i < count; i++) {
            const clodCluster& c = clusters[i];
            out->cluster_first.push_back(static_cast<unsigned int>(out->indices.size()));
            out->indices.insert(out->indices.end(), c.indices, c.indices + c.index_count);
            out->cluster_sphere.insert(out->cluster_sphere.end(), c.bounds.center, c.bounds.center + 3);
            out->cluster_sphere.push_back(c.bounds.radius);
            out->cluster_refined.push_back(c.refined);
            if (c.refined >= 0) {
                moved = std::max(moved, out->group_moved[static_cast<size_t>(c.refined)]);
            }
            out->cluster_group.push_back(id);
        }
        out->group_moved.push_back(moved);
        return id;
    });
    const bool failed = given.failed;
    given = Given{};
    if (failed) {
        delete out;
        return nullptr;
    }
    return out;
}

LOD_API void
lod_sizes(const void* handle, size_t* clusters, size_t* indices, size_t* groups) {
    const Levels* levels = static_cast<const Levels*>(handle);
    *clusters = levels->cluster_refined.size();
    *indices = levels->indices.size();
    *groups = levels->group_error.size();
}

template <typename T>
static void
copy_out(const std::vector<T>& from, T* to) {
    std::copy(from.begin(), from.end(), to);
}

LOD_API void
lod_read(const void* handle, unsigned int* indices, unsigned int* cluster_first, float* cluster_sphere,
         int* cluster_refined, int* cluster_group, float* group_sphere, float* group_error, float* group_moved) {
    const Levels* levels = static_cast<const Levels*>(handle);
    copy_out(levels->indices, indices);
    copy_out(levels->cluster_first, cluster_first);
    copy_out(levels->cluster_sphere, cluster_sphere);
    copy_out(levels->cluster_refined, cluster_refined);
    copy_out(levels->cluster_group, cluster_group);
    copy_out(levels->group_sphere, group_sphere);
    copy_out(levels->group_error, group_error);
    copy_out(levels->group_moved, group_moved);
}

LOD_API void
lod_free(void* handle) {
    delete static_cast<Levels*>(handle);
}

// The most any piece of the fine triangles loses to the coarse ones (Fine::lost).
LOD_API double
lod_lost(const float* positions, const unsigned int* fine, size_t fine_count, const unsigned int* coarse,
         size_t coarse_count, int sided_twice) {
    const std::vector<double> lost =
        lost_surface::Fine(fine, fine_count, positions, sizeof(float) * 3).lost(coarse, coarse_count, sided_twice != 0);
    return *std::max_element(lost.begin(), lost.end());
}
