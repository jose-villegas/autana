/* Validates and views a packed LCRV entry. */
#include "render/curve/r3d_curve.h"

#include "asset/asset_bytes.h"
#include "asset/asset_entry.h"

_Static_assert(sizeof(r3d_curve_t) == 16, "LCRV curve row layout");
_Static_assert(sizeof(r3d_curve_knot_t) == 10, "LCRV knot row layout");

/* Each curve's knots follow the last curve's, at least two, every knot's tube inside the curve's box. */
static bool
curves_are_inside(r3d_curve_set_t set, unsigned knots) {
    unsigned end = 0;
    for (int i = 0; i < set.curve_count; i++) {
        const r3d_curve_t* row = &set.curves[i];
        if (row->first != end || row->count < 2 || (unsigned)row->first + row->count > knots) {
            return false;
        }
        end = (unsigned)row->first + row->count;
        for (unsigned k = row->first; k < end; k++) {
            const r3d_curve_knot_t* knot = &set.knots[k];
            const int16_t position[3] = {knot->x, knot->y, knot->z};
            for (int axis = 0; axis < 3; axis++) {
                if ((int)position[axis] - knot->radius < row->lo[axis]
                    || (int)position[axis] + knot->radius > row->hi[axis]) {
                    return false;
                }
            }
        }
    }
    return end == knots;
}

asset_status_t
r3d_curve_set_from_asset(asset_view_t asset, r3d_curve_set_t* out) {
    *out = (r3d_curve_set_t){0};
    asset_status_t status = asset_entry_validate(asset, R3D_CURVE_VERSION, R3D_CURVE_AT_VERSION, R3D_CURVE_HEADER_SIZE,
                                                 R3D_CURVE_ENTRY_ALIGNMENT);
    if (status != ASSET_OK) {
        return status;
    }
    if (asset_read_u16(asset.data + R3D_CURVE_AT_RESERVED) != 0) {
        return ASSET_ERR_FORMAT;
    }
    const unsigned count = asset_read_u16(asset.data + R3D_CURVE_AT_COUNT);
    const unsigned knots = asset_read_u16(asset.data + R3D_CURVE_AT_KNOT_COUNT);
    const size_t at = R3D_CURVE_HEADER_SIZE + (count * sizeof(r3d_curve_t));
    if (at + (knots * sizeof(r3d_curve_knot_t)) != asset.size) {
        return ASSET_ERR_BOUNDS;
    }
    const r3d_curve_set_t set =
        r3d_curve_set_at((const r3d_curve_t*)(const void*)(asset.data + R3D_CURVE_HEADER_SIZE), (int)count);
    if (!curves_are_inside(set, knots)) {
        return ASSET_ERR_BOUNDS;
    }
    *out = set;
    return ASSET_OK;
}
