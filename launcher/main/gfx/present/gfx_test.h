/* Gfx support for test fixtures. */
#pragma once

#include "build/build_variant.h"

#if BUILD_VARIANT_SELFTEST_OR_HOST
/* Treat the GFX_BAND_HEIGHT framebuffer rows from row as the band being drawn. */
void gfx_band_begin_for_test(int row);
/* End the band being drawn. */
void gfx_band_end_for_test(void);
#endif

#ifndef ESP_PLATFORM
void gfx_reset_for_test(void);
unsigned gfx_fb_guard_trips_for_test(void);
#endif
