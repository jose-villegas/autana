// Maximum vertex error against a triangle surface. A witness within
// the larger of the limit and the running maximum ends a vertex's search.
#include <algorithm>
#include <array>
#include <cmath>
#include <limits>
#include <numeric>
#include <vector>

namespace {
using Point = std::array<double, 3>;
using Face = std::array<Point, 3>;
constexpr size_t leaf_size = 8;
constexpr double min_determinant = 1e-30;

Point
operator-(const Point& a, const Point& b) {
    return {a[0] - b[0], a[1] - b[1], a[2] - b[2]};
}

double
dot(const Point& a, const Point& b) {
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

// Keep the region order and arithmetic of geometry.closest_point_on_triangles,
// including its choice on a shared edge. The distance controls the next retry.
double
distance_squared(const Point& q, const Face& face) {
    const Point& a = face[0];
    const Point& b = face[1];
    const Point& c = face[2];
    Point ab = b - a, ac = c - a;
    double d1 = dot(ab, q - a), d2 = dot(ac, q - a);
    double d3 = dot(ab, q - b), d4 = dot(ac, q - b);
    double d5 = dot(ab, q - c), d6 = dot(ac, q - c);
    double va = d3 * d6 - d5 * d4, vb = d5 * d2 - d1 * d6, vc = d1 * d4 - d3 * d2;
    double u = 0, v = 0, w = 0;
    if (d1 <= 0 && d2 <= 0) {
        return dot(q - a, q - a);
    } else if (d3 >= 0 && d4 <= d3) {
        return dot(q - b, q - b);
    } else if (d6 >= 0 && d5 <= d6) {
        return dot(q - c, q - c);
    } else if (vc <= 0 && d1 >= 0 && d3 <= 0) {
        v = d1 / (d1 - d3);
        u = 1 - v;
    } else if (vb <= 0 && d2 >= 0 && d6 <= 0) {
        w = d2 / (d2 - d6);
        u = 1 - w;
    } else if (va <= 0 && d4 >= d3 && d5 >= d6) {
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6));
        v = 1 - w;
    } else {
        double sum = va + vb + vc;
        double denom = std::abs(sum) < min_determinant ? min_determinant : sum;
        v = vb / denom;
        w = vc / denom;
        u = 1 - v - w;
    }
    Point delta;
    for (size_t i = 0; i < q.size(); ++i) {
        delta[i] = (u * a[i] + v * b[i] + w * c[i]) - q[i];
    }
    return dot(delta, delta);
}

struct Node {
    Point low, high;
    size_t first, end, right;

    double
    bound(const Point& q) const {
        double sum = 0;
        for (size_t i = 0; i < q.size(); ++i) {
            double gap = std::max({low[i] - q[i], q[i] - high[i], 0.});
            sum += gap * gap;
        }
        return sum;
    }
};

struct Surface {
    const Face* faces;
    std::vector<size_t> order;
    std::vector<Node> nodes;

    size_t
    build(size_t first, size_t end) {
        size_t index = nodes.size();
        Point low = faces[order[first]][0], high = low;
        for (size_t k = first; k < end; ++k) {
            for (const Point& p : faces[order[k]]) {
                for (size_t i = 0; i < p.size(); ++i) {
                    low[i] = std::min(low[i], p[i]);
                    high[i] = std::max(high[i], p[i]);
                }
            }
        }
        nodes.push_back({low, high, first, end, 0});
        if (end - first > leaf_size) {
            Point span = high - low;
            size_t axis = std::max_element(span.begin(), span.end()) - span.begin();
            auto centre = [&](size_t k) {
                const Face& f = faces[k];
                return f[0][axis] + f[1][axis] + f[2][axis];
            };
            size_t mid = first + (end - first) / 2;
            std::nth_element(order.begin() + first, order.begin() + mid, order.begin() + end,
                             [&](size_t a, size_t b) { return centre(a) < centre(b); });
            build(first, mid);
            size_t right = build(mid, end);
            nodes[index].right = right;
        }
        return index;
    }

    double
    nearest(size_t index, const Point& q, double best, double limit) const {
        const Node& node = nodes[index];
        if (!node.right) {
            for (size_t k = node.first; k < node.end && best > limit; ++k) {
                best = std::min(best, distance_squared(q, faces[order[k]]));
            }
            return best;
        }
        size_t a = index + 1, b = node.right;
        double da = nodes[a].bound(q), db = nodes[b].bound(q);
        if (da > db) {
            std::swap(a, b);
            std::swap(da, db);
        }
        if (da < best) {
            best = nearest(a, q, best, limit);
        }
        return best > limit && db < best ? nearest(b, q, best, limit) : best;
    }
};
} // namespace

extern "C" Surface*
surface_build(const Face* faces, size_t size) {
    auto* surface = new Surface{faces, std::vector<size_t>(size), {}};
    std::iota(surface->order.begin(), surface->order.end(), 0);
    surface->build(0, size);
    return surface;
}

extern "C" void
surface_free(Surface* surface) {
    delete surface;
}

extern "C" double
surface_limit(const Point* points, size_t count, const Surface* surface, double limit) {
    double worst = limit * limit;
    for (size_t i = 0; i < count; ++i) {
        worst = std::max(worst, surface->nearest(0, points[i], std::numeric_limits<double>::infinity(), worst));
    }
    return std::sqrt(worst);
}
