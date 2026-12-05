/* clock_sync: timezone settings and wall-clock writes. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "build/build_variant.h"

#define CLOCK_TZ_DEFAULT "UTC0"

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
typedef enum {
    CLOCK_SET_OK,
    CLOCK_SET_USAGE,
    CLOCK_SET_RANGE,
    CLOCK_SET_RTC,
    CLOCK_SET_TZ,
} clock_set_result_t;

/*
 * Console task only. After validating and checking the RTC, persist and apply TZ first.
 * CLOCK_SET_RTC covers an unavailable RTC or a failure to set either clock.
 */
clock_set_result_t clock_set(int64_t utc_s, const char* posix_tz);
const char* clock_timezone(void);
#endif

#if CONFIG_LAUNCHER_SELFTEST
/* Applies the timezone without changing the RTC, system time or settings. */
bool clock_selftest_apply_timezone(const char* posix_tz);
#endif
