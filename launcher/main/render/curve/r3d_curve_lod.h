/* Curve simplification errors in mesh position ticks. */
#pragma once

#include "render/curve/r3d_curve.h"

#define R3D_CURVE_ERROR_KEEP UINT16_MAX

void r3d_curve_knot_errors(r3d_curve_set_t set, uint16_t* errors);
