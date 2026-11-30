/* clock_decode: validation for console-safe timezone strings. */
#include "clock/clock_decode.h"

#include <stddef.h>
#include <string.h>

enum {
    FIRST_VISIBLE_ASCII = 0x21,
    LAST_VISIBLE_ASCII = 0x7e,
};

bool
clock_tz_valid(const char* tz) {
    size_t size = 0;
    for (; tz[size]; size++) {
        const unsigned char ch = (unsigned char)tz[size];
        if (size == CLOCK_TZ_MAX || ch < FIRST_VISIBLE_ASCII || ch > LAST_VISIBLE_ASCII) {
            return false;
        }
    }
    return size != 0;
}

/* Newlib needs alphabetic abbreviations. Keep the wire rule for storage and replies. */
bool
clock_tz_for_libc(const char* tz, char out[CLOCK_TZ_MAX + 1]) {
    static const char standard[] = "STD";
    static const char daylight[] = "DST";
    if (!tz || !clock_tz_valid(tz)) {
        return false;
    }
    const char* tail = tz;
    const char* name;
    while ((name = strchr(tail, '<')) != NULL) {
        const char* end = strchr(name + 1, '>');
        const size_t replacement_size = sizeof standard - 1;
        if (!end || (size_t)(end - name) < replacement_size + 1) {
            return false;
        }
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
