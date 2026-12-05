/* clock_probe: RTC second-edge readings for the development console. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    bool rtc_set;
    int64_t rtc_utc_s;
    int32_t drift_ms;
    int64_t synced_s;
} clock_probe_t;

bool clock_probe(clock_probe_t* out);
