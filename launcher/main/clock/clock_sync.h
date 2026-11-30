/* clock_sync: wall-clock synchronization and snapshots for the console. */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <time.h>

#define CLOCK_TZ_DEFAULT "UTC0"

typedef struct {
    bool rtc_set;
    int64_t rtc_utc_s;
    int32_t drift_ms;
    int64_t synced_s;
} clock_probe_t;

typedef enum {
    CLOCK_SET_OK,
    CLOCK_SET_USAGE,
    CLOCK_SET_RANGE,
    CLOCK_SET_RTC,
    CLOCK_SET_TZ,
} clock_set_result_t;

/*
 * Console task only. Invalid TZ, out-of-range UTC or missing RTC leaves state
 * alone. TZ is saved and applied before either clock changes. A failed RTC
 * write returns CLOCK_SET_RTC with the system clock already set and synced.
 */
clock_set_result_t clock_set(int64_t utc_s, const char* posix_tz);
bool clock_probe(clock_probe_t* out);
/* Samples the system clock once so UTC and local refer to the same second. */
bool clock_snapshot(int64_t* out_utc_s, struct tm* out_local);
const char* clock_timezone(void);
