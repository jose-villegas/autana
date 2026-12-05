/* clock_probe_device: measure RTC drift against a detected second edge. */
#include "clock/clock_probe.h"

#include "math/scalar/units.h"

#ifdef ESP_PLATFORM
#include <sys/time.h>

#include "clock/clock_chip.h"
#include "core/timing.h"

enum {
    CLOCK_EDGE_POLL_MS = 5,
    CLOCK_EDGE_TIMEOUT_MS = 1100,
};

static bool
wait_for_rtc_second_edge(i2c_master_dev_handle_t rtc, struct timeval* edge) {
    uint8_t first;
    if (!rtc || !BOARD_RTC_CHIP.read_second(rtc, &first)) {
        return false;
    }

    const int64_t deadline = timing_now_us() + (CLOCK_EDGE_TIMEOUT_MS * MATH_US_PER_MS);
    while (timing_now_us() < deadline) {
        timing_sleep_ms(CLOCK_EDGE_POLL_MS);
        uint8_t second;
        if (!BOARD_RTC_CHIP.read_second(rtc, &second)) {
            return false;
        }
        if (second != first) {
            return gettimeofday(edge, NULL) == 0;
        }
    }
    return false;
}

bool
clock_probe(clock_probe_t* out) {
    *out = (clock_probe_t){0};
    int64_t synced_us;
    bool synced;
    const i2c_master_dev_handle_t rtc = clock_probe_rtc(&synced_us, &synced);
    struct timeval edge;
    int64_t rtc_s;
    if (!wait_for_rtc_second_edge(rtc, &edge) || !BOARD_RTC_CHIP.read(rtc, &rtc_s)) {
        return false;
    }

    out->rtc_set = true;
    out->rtc_utc_s = rtc_s;
    if (synced) {
        out->drift_ms = clock_drift_ms((int64_t)edge.tv_sec, (int32_t)edge.tv_usec, rtc_s);
        out->synced_s = clock_sync_age_s(timing_now_us(), synced_us);
    }
    return true;
}
#endif

int32_t
clock_drift_ms(int64_t system_s, int32_t system_us, int64_t rtc_s) {
    const int64_t drift = ((system_s - rtc_s) * MATH_MS_PER_S) + (system_us / MATH_US_PER_MS);
    return drift > INT32_MAX ? INT32_MAX : drift < INT32_MIN ? INT32_MIN : (int32_t)drift;
}

int64_t
clock_sync_age_s(int64_t now_us, int64_t synced_us) {
    return (now_us - synced_us) / MATH_US_PER_S;
}
