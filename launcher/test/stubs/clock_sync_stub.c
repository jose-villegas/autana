/* clock_sync_stub: a host console clock with an unset snapshot. */
#include "clock/clock_sync.h"

#include "clock/clock.h"
#include "clock/clock_decode.h"
#include "clock/clock_probe.h"

clock_set_result_t
clock_set(int64_t utc_s, const char* posix_tz) {
    return CLOCK_SET_OK;
}

bool
clock_probe(clock_probe_t* out) {
    *out = (clock_probe_t){.rtc_set = true, .rtc_utc_s = CLOCK_UTC_FIRST};
    return true;
}

bool
clock_snapshot(int64_t* out_utc_s, struct tm* out_local) {
    return false;
}

const char*
clock_timezone(void) {
    return CLOCK_TZ_DEFAULT;
}
