// How much of a surface its simplified version leaves uncovered, for
// clusterlod.cpp. meshoptimizer's own error is a distance to the planes of the
// triangles that were there, which stays near 0 while a flat shell without a
// rim slides together to nothing.
#pragma once

#include <algorithm>
#include <cmath>
#include <utility>
#include <vector>

namespace lost_surface {
struct Point {
    double x, y, z;
};

Point
operator-(Point a, Point b) {
    return {a.x - b.x, a.y - b.y, a.z - b.z};
}

double
dot(Point a, Point b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

Point
cross(Point a, Point b) {
    return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x};
}

Point
along(Point a, Point ab, double t) {
    return {a.x + ab.x * t, a.y + ab.y * t, a.z + ab.z * t};
}

struct Triangle {
    Point a, b, c, normal; // normal: twice the area long
};

double
distance_sq_segment(Point p, Point a, Point b) {
    const Point ab = b - a;
    const double length = dot(ab, ab);
    const double t = length > 0 ? std::min(std::max(dot(p - a, ab) / length, 0.0), 1.0) : 0.0;
    const Point d = p - along(a, ab, t);
    return dot(d, d);
}

double
distance_sq(Point p, const Triangle& t) {
    const Point n = t.normal;
    if (dot(cross(t.b - t.a, p - t.a), n) >= 0 && dot(cross(t.c - t.b, p - t.b), n) >= 0
        && dot(cross(t.a - t.c, p - t.c), n) >= 0) {
        const double d = dot(p - t.a, n);
        return d * d / dot(n, n);
    }
    return std::min(distance_sq_segment(p, t.a, t.b),
                    std::min(distance_sq_segment(p, t.b, t.c), distance_sq_segment(p, t.c, t.a)));
}

struct Sample {
    Point at, normal; // normal: its area long
    double area;
    int piece;
};

// Area seen from one side: per axis the greater of what faces up and down it,
// so a sheet counts once whether it is one face or two back to back.
struct SeenArea {
    double up[3] = {}, down[3] = {};

    void
    add(Point normal) {
        const double n[3] = {normal.x, normal.y, normal.z};
        for (int axis = 0; axis < 3; axis++) {
            (n[axis] > 0 ? up : down)[axis] += std::fabs(n[axis]);
        }
    }

    double
    total() const {
        double sum = 0;
        for (int axis = 0; axis < 3; axis++) {
            const double side = std::max(up[axis], down[axis]);
            sum += side * side;
        }
        return std::sqrt(sum);
    }
};

// Samples over the whole fine surface, shared out by area, at least one a triangle.
const double fine_samples = 1500;

// The fine triangles as samples, and the pieces their shared vertices join them into.
struct Fine {
    const float* positions;
    size_t stride;
    std::vector<unsigned int> vertices;
    std::vector<int> parent; // per vertex, joined over triangles into pieces
    std::vector<Sample> samples;

    Point
    point(unsigned int v) const {
        const float* p = positions + v * stride;
        return {p[0], p[1], p[2]};
    }

    Triangle
    triangle(const unsigned int* i) const {
        const Point a = point(i[0]), b = point(i[1]), c = point(i[2]);
        return {a, b, c, cross(b - a, c - a)};
    }

    int
    local(unsigned int v) const {
        return static_cast<int>(std::lower_bound(vertices.begin(), vertices.end(), v) - vertices.begin());
    }

    int
    piece(int v) {
        while (parent[v] != v) {
            v = parent[v] = parent[parent[v]];
        }
        return v;
    }

    Fine(const unsigned int* indices, size_t count, const float* p, size_t stride_bytes)
        : positions(p), stride(stride_bytes / sizeof(float)), vertices(indices, indices + count) {
        std::sort(vertices.begin(), vertices.end());
        vertices.erase(std::unique(vertices.begin(), vertices.end()), vertices.end());
        parent.resize(vertices.size());
        for (size_t i = 0; i < parent.size(); i++) {
            parent[i] = static_cast<int>(i);
        }
        double total = 0;
        for (size_t i = 0; i < count; i += 3) {
            const int a = piece(local(indices[i]));
            parent[piece(local(indices[i + 1]))] = a;
            parent[piece(local(indices[i + 2]))] = a;
            const Point n = triangle(indices + i).normal;
            total += std::sqrt(dot(n, n)) / 2;
        }
        for (size_t i = 0; i < count; i += 3) {
            const Triangle t = triangle(indices + i);
            const double area = std::sqrt(dot(t.normal, t.normal)) / 2;
            const int n = std::max(1, static_cast<int>(std::ceil(area / std::max(total, 1e-30) * fine_samples)));
            for (int k = 0; k < n; k++) {
                // The R2 sequence, folded into the triangle.
                double u = std::fmod(1.0 / 3 + k * 0.7548776662466927, 1.0);
                double v = std::fmod(1.0 / 3 + k * 0.5698402909980532, 1.0);
                if (u + v > 1) {
                    u = 1 - u;
                    v = 1 - v;
                }
                const Point at = along(along(t.a, t.b - t.a, u), t.c - t.a, v);
                samples.push_back({at, along({0, 0, 0}, t.normal, 0.5 / n), area / n, piece(local(indices[i]))});
            }
        }
    }

    // Per piece, under its root's index: the greatest half width h of the part
    // of it that lies at least h from the coarse triangles. Its outline moves by
    // that much when the part goes. Unless two_sided, only a triangle facing a
    // sample's way covers it.
    std::vector<double>
    lost(const unsigned int* coarse, size_t count, bool two_sided) const {
        std::vector<Triangle> triangles;
        for (size_t i = 0; i < count; i += 3) {
            const Triangle t = triangle(coarse + i);
            if (dot(t.normal, t.normal) > 0) {
                triangles.push_back(t);
            }
        }
        std::vector<std::pair<double, int>> far(samples.size());
        for (size_t i = 0; i < samples.size(); i++) {
            double nearest = 1e30;
            for (const Triangle& t : triangles) {
                if (two_sided || dot(samples[i].normal, t.normal) > 0) {
                    nearest = std::min(nearest, distance_sq(samples[i].at, t));
                }
            }
            far[i] = {-std::sqrt(nearest), static_cast<int>(i)};
        }
        std::sort(far.begin(), far.end());

        struct Lost {
            Point lo, hi;
            SeenArea area;
            double width;
        };

        std::vector<Lost> pieces(vertices.size(), Lost{{1e30, 1e30, 1e30}, {-1e30, -1e30, -1e30}, {}, 0});
        for (const auto& [away, i] : far) {
            const Sample& s = samples[i];
            Lost& l = pieces[s.piece];
            l.lo = {std::min(l.lo.x, s.at.x), std::min(l.lo.y, s.at.y), std::min(l.lo.z, s.at.z)};
            l.hi = {std::max(l.hi.x, s.at.x), std::max(l.hi.y, s.at.y), std::max(l.hi.z, s.at.z)};
            l.area.add(s.normal);
            const Point d = l.hi - l.lo;
            const double length = std::sqrt(dot(d, d)) + std::sqrt(s.area);
            l.width = std::max(l.width, std::min(-away, l.area.total() / (2 * length + 1e-30)));
        }
        std::vector<double> width(vertices.size());
        for (size_t i = 0; i < width.size(); i++) {
            width[i] = pieces[i].width;
        }
        return width;
    }
};

} // namespace lost_surface
