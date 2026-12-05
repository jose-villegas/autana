/* clock_decode: validation for console-safe timezone strings. */
#include "clock/clock_decode.h"

#include <stddef.h>
#include <string.h>

#include "math/scalar/units.h"

enum {
    DECIMAL_BASE = 10,
    TZ_NAME_MIN = 3,
    TZ_MONTH_MAX = 12,
    TZ_WEEK_MAX = 5,
    TZ_WEEKDAY_MAX = 6,
    TZ_JULIAN_DAY_MAX = 365,
    TZ_TRANSITION_HOUR_MAX = 167,
};

static const char letters[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
static const char quoted_name_chars[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+-";

static bool
tz_name(const char** cursor) {
    const char* name = *cursor;
    if (*name == '<') {
        const size_t count = strspn(name + 1, quoted_name_chars);
        if (!count || name[count + 1] != '>') {
            return false;
        }
        *cursor += count + 2;
        return true;
    }
    const size_t count = strspn(name, letters);
    *cursor += count;
    return count >= TZ_NAME_MIN && count <= CLOCK_TZ_LIBC_NAME_MAX;
}

static bool
tz_number(const char** cursor, int min, int max) {
    const char* start = *cursor;
    int value = 0;
    while (**cursor >= '0' && **cursor <= '9') {
        value = (value * DECIMAL_BASE) + (**cursor - '0');
        (*cursor)++;
        if (value > max) {
            return false;
        }
    }
    return *cursor != start && value >= min;
}

static bool
tz_take(const char** cursor, char ch) {
    if (**cursor != ch) {
        return false;
    }
    (*cursor)++;
    return true;
}

static bool
tz_hms(const char** cursor, int max_hour) {
    if (**cursor == '+' || **cursor == '-') {
        (*cursor)++;
    }
    if (!tz_number(cursor, 0, max_hour)) {
        return false;
    }
    if (!tz_take(cursor, ':')) {
        return true;
    }
    return tz_number(cursor, 0, MATH_MIN_PER_HOUR - 1)
           && (!tz_take(cursor, ':') || tz_number(cursor, 0, MATH_S_PER_MIN - 1));
}

static bool
tz_rule(const char** cursor) {
    if (tz_take(cursor, 'M')) {
        if (!tz_number(cursor, 1, TZ_MONTH_MAX) || !tz_take(cursor, '.') || !tz_number(cursor, 1, TZ_WEEK_MAX)
            || !tz_take(cursor, '.') || !tz_number(cursor, 0, TZ_WEEKDAY_MAX)) {
            return false;
        }
    } else {
        const int first = tz_take(cursor, 'J') ? 1 : 0;
        if (!tz_number(cursor, first, TZ_JULIAN_DAY_MAX)) {
            return false;
        }
    }
    /* The board's libc reads transition hours as unsigned. */
    return !tz_take(cursor, '/') || (**cursor != '-' && tz_hms(cursor, TZ_TRANSITION_HOUR_MAX));
}

bool
clock_tz_valid(const char* tz) {
    if (!tz || strlen(tz) > CLOCK_TZ_MAX || !tz_name(&tz) || !tz_hms(&tz, MATH_HOURS_PER_DAY)) {
        return false;
    }
    if (!*tz) {
        return true;
    }
    if (!tz_name(&tz)) {
        return false;
    }
    if (*tz && *tz != ',' && !tz_hms(&tz, MATH_HOURS_PER_DAY)) {
        return false;
    }
    return !*tz || (tz_take(&tz, ',') && tz_rule(&tz) && tz_take(&tz, ',') && tz_rule(&tz) && !*tz);
}

/* Bracketed names reach libc as STD or DST. Storage and replies keep the submitted rule. */
bool
clock_tz_for_libc(const char* tz, char out[CLOCK_TZ_MAX + 1]) {
    static const char standard[] = "STD";
    static const char daylight[] = "DST";
    if (!clock_tz_valid(tz)) {
        return false;
    }
    const char* tail = tz;
    const char* name;
    while ((name = strchr(tail, '<')) != NULL) {
        const char* end = strchr(name + 1, '>');
        const size_t replacement_size = sizeof standard - 1;
        const size_t prefix_size = (size_t)(name - tail);
        memcpy(out, tail, prefix_size);
        out += prefix_size;
        memcpy(out, name == tz ? standard : daylight, replacement_size);
        out += replacement_size;
        tail = end + 1;
    }
    strcpy(out, tail);
    return true;
}

int32_t
clock_drift_ms(int64_t system_s, int32_t system_us, int64_t rtc_s) {
    const int64_t drift = ((system_s - rtc_s) * MATH_MS_PER_S) + (system_us / MATH_US_PER_MS);
    return drift > INT32_MAX ? INT32_MAX : drift < INT32_MIN ? INT32_MIN : (int32_t)drift;
}

int64_t
clock_sync_age_s(int64_t now_us, int64_t synced_us) {
    return (now_us - synced_us) / MATH_US_PER_S;
}
