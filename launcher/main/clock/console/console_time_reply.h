/* console_time_reply: TIME wire format and SET argument parser. */
#pragma once

#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <strings.h>

#include "clock/clock.h"
#include "clock/clock_decode.h"
#include "clock/clock_probe.h"
#include "clock/clock_sync.h"
#include "console/console_number.h"
#include "console/console_words.h"

#define CONSOLE_TIME_REPLY_MAX  192
#define CONSOLE_TIME_VERB       "TIME"
#define CONSOLE_TIME_SET_WORD   "SET"
#define CONSOLE_TIME_QUICK_WORD "QUICK"
#define CONSOLE_TIME_ERROR      CONSOLE_TIME_VERB " error "
#define CONSOLE_TIME_USAGE      "usage"
#define CONSOLE_TIME_RANGE      "range"
#define CONSOLE_TIME_RTC        "rtc"
#define CONSOLE_TIME_TZ         "tz"
#define CONSOLE_TIME_UNSET      "unset"

typedef enum {
    CONSOLE_TIME_READ,
    CONSOLE_TIME_QUICK,
    CONSOLE_TIME_SET,
    CONSOLE_TIME_INVALID,
    CONSOLE_TIME_OUT_OF_RANGE,
} console_time_action_t;

static inline console_time_action_t
console_time_parse(const char* args, int64_t* utc_s, char tz[CLOCK_TZ_MAX + 1]) {
    _Static_assert(CLOCK_UTC_LAST <= UINT32_MAX, "TIME SET epoch token must fit console_u32");
    args = console_token_skip(args);
    if (!*args) {
        return CONSOLE_TIME_READ;
    }
    const size_t quick_n = sizeof CONSOLE_TIME_QUICK_WORD - 1;
    if (strncasecmp(args, CONSOLE_TIME_QUICK_WORD, quick_n) == 0 && !*console_token_skip(args + quick_n)) {
        return CONSOLE_TIME_QUICK;
    }
    const size_t verb_n = sizeof CONSOLE_TIME_SET_WORD - 1;
    if (strncasecmp(args, CONSOLE_TIME_SET_WORD, verb_n) != 0 || !console_token_done(&args, args + verb_n, true)) {
        return CONSOLE_TIME_INVALID;
    }

    const char* end = args + strspn(args, "0123456789");
    if (end == args || !isspace((unsigned char)*end)) {
        return CONSOLE_TIME_INVALID;
    }
    uint32_t epoch;
    const bool parsed = console_u32(&args, UINT32_MAX, false, &epoch);
    args = console_token_skip(end);
    const size_t len = strcspn(args, " \t\r\n\v\f");
    if (len > CLOCK_TZ_MAX || *console_token_skip(args + len)) {
        return CONSOLE_TIME_INVALID;
    }
    memcpy(tz, args, len);
    tz[len] = '\0';
    if (!clock_tz_valid(tz)) {
        return CONSOLE_TIME_INVALID;
    }
    if (!parsed || epoch < CLOCK_UTC_FIRST || epoch > CLOCK_UTC_LAST) {
        return CONSOLE_TIME_OUT_OF_RANGE;
    }
    *utc_s = (int64_t)epoch;
    return CONSOLE_TIME_SET;
}

static inline const char*
console_time_error(clock_set_result_t result) {
    switch (result) {
        case CLOCK_SET_USAGE: return CONSOLE_TIME_ERROR CONSOLE_TIME_USAGE;
        case CLOCK_SET_RANGE: return CONSOLE_TIME_ERROR CONSOLE_TIME_RANGE;
        case CLOCK_SET_RTC: return CONSOLE_TIME_ERROR CONSOLE_TIME_RTC;
        case CLOCK_SET_TZ: return CONSOLE_TIME_ERROR CONSOLE_TIME_TZ;
        case CLOCK_SET_OK: return NULL;
    }
    return NULL;
}

/* Unavailable RTC fields are rtc=unset, drift_ms=0 and synced_s=0. An unset system clock also reports zero drift and sync age. */
static inline void
console_time_reply(char* line, size_t size, const int64_t* utc_s, const char* tz, const struct tm* local,
                   const clock_probe_t* probe) {
    char utc[sizeof "-9223372036854775808"] = CONSOLE_TIME_UNSET;
    char rtc[sizeof utc] = CONSOLE_TIME_UNSET;
    char local_iso[sizeof "YYYY-MM-DDTHH:MM:SS"] = CONSOLE_TIME_UNSET;
    if (utc_s) {
        (void)snprintf(utc, sizeof utc, "%" PRId64, *utc_s);
    }
    if (local && !strftime(local_iso, sizeof local_iso, "%Y-%m-%dT%H:%M:%S", local)) {
        memcpy(local_iso, CONSOLE_TIME_UNSET, sizeof CONSOLE_TIME_UNSET);
    }
    if (probe->rtc_set) {
        (void)snprintf(rtc, sizeof rtc, "%" PRId64, probe->rtc_utc_s);
    }
    (void)snprintf(line, size, CONSOLE_TIME_VERB " utc=%s tz=%s local=%s rtc=%s drift_ms=%" PRId32 " synced_s=%" PRId64,
                   utc, tz, local_iso, rtc, probe->rtc_set ? probe->drift_ms : 0,
                   probe->rtc_set ? probe->synced_s : INT64_C(0));
}
