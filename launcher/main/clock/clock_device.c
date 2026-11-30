/* clock_device: synchronize ESP wall time from the board RTC and apply its saved timezone. */
#include "clock/clock.h"

#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>

#include "esp_log.h"

#include "clock/clock_rtc.h"
#include "core/timing.h"
#include "math/scalar/units.h"
#include "services/settings.h"

enum {
    CLOCK_EDGE_POLL_MS = 5,
    CLOCK_EDGE_TIMEOUT_MS = 1100,
};

static const char* TAG = "clock";
static const char clock_space[] = "clock";
static const char tz_key[] = "tz";
static char timezone_value[CLOCK_TZ_MAX + 1] = CLOCK_TZ_DEFAULT;
static atomic_bool clock_synced;
static int64_t synced_us;
static i2c_master_dev_handle_t rtc;

static bool
apply_timezone(const char* tz) {
    if (setenv("TZ", tz, 1) != 0) {
        return false;
    }
    tzset();
    strcpy(timezone_value, tz);
    return true;
}

static bool
set_system_time(int64_t utc_s, int64_t* out_sync_us) {
    const struct timeval value = {.tv_sec = (time_t)utc_s};
    if (settimeofday(&value, NULL) != 0) {
        return false;
    }
    *out_sync_us = timing_now_us();
    return true;
}

static void
mark_synced(int64_t sync_us) {
    synced_us = sync_us;
    atomic_store(&clock_synced, true);
}

void
clock_start(void) {
    char saved[CLOCK_TZ_MAX + 1];
    const bool has_tz = settings_read_str(clock_space, tz_key, saved, sizeof saved) && clock_tz_valid(saved);
    if (!apply_timezone(has_tz ? saved : CLOCK_TZ_DEFAULT)) {
        ESP_LOGW(TAG, "Could not apply timezone");
    }

    i2c_master_bus_handle_t bus = board_i2c_bus();
    if (!bus || !BOARD_RTC_CHIP.open(bus, BOARD_RTC_I2C_ADDR, &rtc)) {
        rtc = NULL;
    }
    int64_t utc_s;
    int64_t sync_us;
    if (!rtc || !BOARD_RTC_CHIP.read(rtc, &utc_s) || !set_system_time(utc_s, &sync_us)) {
        ESP_LOGW(TAG, "RTC time unavailable");
        return;
    }
    mark_synced(sync_us);
}

bool
clock_snapshot(int64_t* out_utc_s, struct tm* out_local) {
    if (!atomic_load(&clock_synced)) {
        return false;
    }
    const time_t now = time(NULL);
    if (!localtime_r(&now, out_local)) {
        return false;
    }
    *out_utc_s = (int64_t)now;
    return true;
}

bool
clock_now_local(struct tm* out) {
    int64_t utc_s;
    return clock_snapshot(&utc_s, out);
}

const char*
clock_timezone(void) {
    return timezone_value;
}

bool
clock_set(int64_t utc_s, const char* posix_tz) {
    int64_t sync_us;
    if (!clock_tz_valid(posix_tz) || !rtc || utc_s < CLOCK_UTC_FIRST || utc_s > CLOCK_UTC_LAST
        || !set_system_time(utc_s, &sync_us) || !BOARD_RTC_CHIP.write(rtc, utc_s)) {
        return false;
    }
    mark_synced(sync_us);
    return settings_write_str(clock_space, tz_key, posix_tz) && apply_timezone(posix_tz);
}

bool
clock_probe(clock_probe_t* out) {
    *out = (clock_probe_t){0};
    uint8_t first;
    if (!rtc || !BOARD_RTC_CHIP.read_second(rtc, &first)) {
        return false;
    }

    const int64_t deadline = timing_now_us() + CLOCK_EDGE_TIMEOUT_MS * MATH_US_PER_MS;
    while (timing_now_us() < deadline) {
        timing_sleep_ms(CLOCK_EDGE_POLL_MS);
        uint8_t second;
        if (!BOARD_RTC_CHIP.read_second(rtc, &second)) {
            return false;
        }
        if (second != first) {
            struct timeval edge;
            int64_t rtc_s;
            if (gettimeofday(&edge, NULL) != 0 || !BOARD_RTC_CHIP.read(rtc, &rtc_s)) {
                return false;
            }
            out->rtc_set = true;
            out->rtc_utc_s = rtc_s;
            if (!atomic_load(&clock_synced)) {
                return true;
            }
            const int64_t drift = ((int64_t)edge.tv_sec - rtc_s) * MATH_MS_PER_S + edge.tv_usec / MATH_US_PER_MS;
            out->drift_ms = drift > INT32_MAX ? INT32_MAX : drift < INT32_MIN ? INT32_MIN : (int32_t)drift;
            out->synced_s = (timing_now_us() - synced_us) / MATH_US_PER_S;
            return true;
        }
    }
    return false;
}
