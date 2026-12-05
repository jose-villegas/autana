/* clock_probe: RTC second-edge readings for the development console. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef ESP_PLATFORM
#include "driver/i2c_master.h"
#endif

typedef struct {
    bool rtc_set;
    int64_t rtc_utc_s;
    int32_t drift_ms;
    int64_t synced_s;
} clock_probe_t;

bool clock_probe(clock_probe_t* out);

/* Both epoch inputs are within the wall clock's supported century. */
int32_t clock_drift_ms(int64_t system_s, int32_t system_us, int64_t rtc_s);
int64_t clock_sync_age_s(int64_t now_us, int64_t synced_us);

#ifdef ESP_PLATFORM
/* Console task only. The sync timestamp is available when out_synced is true. */
i2c_master_dev_handle_t clock_probe_rtc(int64_t* out_synced_us, bool* out_synced);
#endif
