/* clock: RTC-backed wall time and its console reporting. */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <time.h>

#define CLOCK_TZ_MAX     64
#define CLOCK_TZ_DEFAULT "UTC0"

typedef struct {
    bool rtc_set;
    int64_t rtc_utc_s;
    int32_t drift_ms;
    int64_t synced_s;
} clock_probe_t;

/* Boot only, after the board bus is up. */
void clock_start(void);
/* Any task. False until the clock has been synchronized. */
bool clock_now_local(struct tm* out);

/* Console task only. */
bool clock_set(int64_t utc_s, const char* posix_tz);
bool clock_probe(clock_probe_t* out);
/* Samples the system clock once so UTC and local refer to the same second. */
bool clock_snapshot(int64_t* out_utc_s, struct tm* out_local);
const char* clock_timezone(void);
