/* clock_decode: wall-clock limits and console-safe timezone strings. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define CLOCK_UTC_FIRST              INT64_C(946684800)
#define CLOCK_UTC_LAST               INT64_C(4102444799)

#define CLOCK_TZ_MAX                 64
#define CLOCK_TZ_LIBC_NAME_MAX       10
#define CLOCK_TZ_TRANSITION_HOUR_MAX 167

bool clock_tz_valid(const char* tz);
bool clock_tz_for_libc(const char* tz, char out[CLOCK_TZ_MAX + 1]);

/* Both epoch inputs are within the wall clock's supported century. */
int32_t clock_drift_ms(int64_t system_s, int32_t system_us, int64_t rtc_s);
int64_t clock_sync_age_s(int64_t now_us, int64_t synced_us);
