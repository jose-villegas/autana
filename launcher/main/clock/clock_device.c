/* clock_device: synchronize ESP wall time from the board RTC and apply its saved timezone. */
#include "clock/clock.h"

#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <unistd.h>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

#include "board/board.h"
#include "clock/clock_chip.h"
#include "clock/clock_decode.h"
#include "clock/clock_probe.h"
#include "clock/clock_sync.h"
#include "core/timing.h"
#include "services/settings.h"

static const char* TAG = "clock";
static const char clock_space[] = "clock";
static const char tz_key[] = "tz";
static const char timezone_env_key[] = "TZ";
static char timezone_value[CLOCK_TZ_MAX + 1] = CLOCK_TZ_DEFAULT;
static char* timezone_env_value;
static StaticSemaphore_t timezone_mutex_storage;
static SemaphoreHandle_t timezone_mutex;
static atomic_bool clock_synced;
static i2c_master_dev_handle_t rtc;
#if CONFIG_LAUNCHER_DEVELOPMENT
static int64_t synced_us;
#endif

/*
 * Picolibc and Newlib keep the old entry when setenv() grows a value.
 * The clock owns TZ and reserves room for its longest value once.
 */
static char*
reserve_timezone_env(void) {
    char capacity[CLOCK_TZ_MAX + 1];
    memset(capacity, '0', CLOCK_TZ_MAX);
    capacity[CLOCK_TZ_MAX] = '\0';
    if (setenv(timezone_env_key, capacity, 1) != 0) {
        return NULL;
    }

    const size_t key_len = sizeof timezone_env_key - 1;
    for (char** entry = environ; *entry; entry++) {
        if (strncmp(*entry, timezone_env_key, key_len) == 0 && (*entry)[key_len] == '=') {
            return *entry + key_len + 1;
        }
    }
    return NULL;
}

static bool
apply_timezone(const char* tz, const char* libc_tz) {
    xSemaphoreTake(timezone_mutex, portMAX_DELAY);
    if (!timezone_env_value) {
        timezone_env_value = reserve_timezone_env();
    }
    const bool applied = timezone_env_value != NULL;
    if (applied) {
        strcpy(timezone_env_value, libc_tz);
        tzset();
        strcpy(timezone_value, tz);
    }
    xSemaphoreGive(timezone_mutex);
    return applied;
}

#if CONFIG_LAUNCHER_SELFTEST
bool
clock_selftest_apply_timezone(const char* posix_tz) {
    char libc_tz[CLOCK_TZ_MAX + 1];
    return clock_tz_for_libc(posix_tz, libc_tz) && apply_timezone(posix_tz, libc_tz);
}
#endif

static bool
set_system_time(int64_t utc_s) {
    const struct timeval value = {.tv_sec = (time_t)utc_s};
    if (settimeofday(&value, NULL) != 0) {
        return false;
    }
#if CONFIG_LAUNCHER_DEVELOPMENT
    synced_us = timing_now_us();
#endif
    atomic_store(&clock_synced, true);
    return true;
}

void
clock_start(void) {
    timezone_mutex = xSemaphoreCreateMutexStatic(&timezone_mutex_storage);
    char saved[CLOCK_TZ_MAX + 1];
    char libc_tz[CLOCK_TZ_MAX + 1];
    const bool has_tz =
        settings_read_str(clock_space, tz_key, saved, sizeof saved) && clock_tz_for_libc(saved, libc_tz);
    if (!apply_timezone(has_tz ? saved : CLOCK_TZ_DEFAULT, has_tz ? libc_tz : CLOCK_TZ_DEFAULT)) {
        ESP_LOGW(TAG, "Could not apply timezone");
    }

    i2c_master_bus_handle_t bus = board_i2c_bus();
    if (!bus || !BOARD_RTC_CHIP.open(bus, BOARD_RTC_I2C_ADDR, &rtc)) {
        rtc = NULL;
    }
    int64_t utc_s;
    if (!rtc || !BOARD_RTC_CHIP.read(rtc, &utc_s) || !set_system_time(utc_s)) {
        ESP_LOGW(TAG, "RTC time unavailable");
    }
}

bool
clock_snapshot(int64_t* out_utc_s, struct tm* out_local) {
    if (!atomic_load(&clock_synced)) {
        return false;
    }
    const time_t now = time(NULL);
    xSemaphoreTake(timezone_mutex, portMAX_DELAY);
    const bool converted = localtime_r(&now, out_local) != NULL;
    xSemaphoreGive(timezone_mutex);
    if (!converted) {
        return false;
    }
    if (out_utc_s) {
        *out_utc_s = (int64_t)now;
    }
    return true;
}

#if CONFIG_LAUNCHER_DEVELOPMENT
const char*
clock_timezone(void) {
    return timezone_value;
}

clock_set_result_t
clock_set(int64_t utc_s, const char* posix_tz) {
    char libc_tz[CLOCK_TZ_MAX + 1];
    if (!clock_tz_for_libc(posix_tz, libc_tz)) {
        return CLOCK_SET_USAGE;
    }
    if (utc_s < CLOCK_UTC_FIRST || utc_s > CLOCK_UTC_LAST) {
        return CLOCK_SET_RANGE;
    }
    if (!rtc || !BOARD_RTC_CHIP.present(rtc)) {
        return CLOCK_SET_RTC;
    }
    if (!settings_write_str(clock_space, tz_key, posix_tz)) {
        return CLOCK_SET_TZ;
    }
    if (!apply_timezone(posix_tz, libc_tz)) {
        if (!settings_write_str(clock_space, tz_key, timezone_value)) {
            ESP_LOGW(TAG, "Could not restore saved timezone");
        }
        return CLOCK_SET_TZ;
    }

    if (!set_system_time(utc_s)) {
        return CLOCK_SET_RTC;
    }
    return BOARD_RTC_CHIP.write(rtc, utc_s) ? CLOCK_SET_OK : CLOCK_SET_RTC;
}

i2c_master_dev_handle_t
clock_probe_rtc(int64_t* out_synced_us, bool* out_synced) {
    *out_synced = atomic_load(&clock_synced);
    if (*out_synced) {
        *out_synced_us = synced_us;
    }
    return rtc;
}
#endif
