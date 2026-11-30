/* pcf85063_decode: UTC conversion for a 24-hour PCF85063A calendar burst. */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include "clock/pcf85063/pcf85063_decode.h"

#include <time.h>

#include "clock/clock_decode.h"
#include "math/scalar/units.h"

enum {
    BCD_NIBBLE_BITS = 4,
    BCD_DIGIT_MASK = 0x0f,
    DECIMAL_BASE = 10,
    MONTHS_PER_YEAR = 12,
    DAYS_PER_WEEK = 7,
    MAX_MONTH_DAYS = 31,
    MAX_RTC_YEAR = 99,
    TM_YEAR_2000 = 100,
    DAYS_PER_YEAR = 365,
    LEAP_PERIOD = 4,
    FEBRUARY = 2,
};

static int
month_days(int year, int month) {
    static const uint8_t days[MONTHS_PER_YEAR] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    return days[month - 1] + (month == FEBRUARY && year % LEAP_PERIOD == 0);
}

static int
from_bcd(uint8_t value, int min, int max) {
    const int high = value >> BCD_NIBBLE_BITS;
    const int low = value & BCD_DIGIT_MASK;
    const int decoded = high * DECIMAL_BASE + low;
    return high < DECIMAL_BASE && low < DECIMAL_BASE && decoded >= min && decoded <= max ? decoded : -1;
}

static uint8_t
to_bcd(int value) {
    return (uint8_t)(((value / DECIMAL_BASE) << BCD_NIBBLE_BITS) | (value % DECIMAL_BASE));
}

bool
pcf85063_regs_to_utc(const uint8_t regs[PCF85063_REG_COUNT], int64_t* out) {
    if (regs[PCF85063_SECONDS] & PCF85063_OS) {
        return false;
    }
    const int second = from_bcd(regs[PCF85063_SECONDS], 0, MATH_S_PER_MIN - 1);
    const int minute = from_bcd(regs[PCF85063_MINUTES] & PCF85063_MINUTES_MASK, 0, MATH_MIN_PER_HOUR - 1);
    const int hour = from_bcd(regs[PCF85063_HOURS] & PCF85063_HOURS_MASK, 0, MATH_HOURS_PER_DAY - 1);
    const int day = from_bcd(regs[PCF85063_DAYS] & PCF85063_DAYS_MASK, 1, MAX_MONTH_DAYS);
    const int weekday = regs[PCF85063_WEEKDAYS] & PCF85063_WEEKDAYS_MASK;
    const int month = from_bcd(regs[PCF85063_MONTHS] & PCF85063_MONTHS_MASK, 1, MONTHS_PER_YEAR);
    const int year = from_bcd(regs[PCF85063_YEARS], 0, MAX_RTC_YEAR);
    if (second < 0 || minute < 0 || hour < 0 || day < 0 || weekday >= DAYS_PER_WEEK || month < 0 || year < 0
        || day > month_days(year, month)) {
        return false;
    }

    /* Year zero is 2000, so each preceding group starting at a multiple of four includes a leap day. */
    int days = year * DAYS_PER_YEAR + (year + LEAP_PERIOD - 1) / LEAP_PERIOD + day - 1;
    for (int m = 1; m < month; m++) {
        days += month_days(year, m);
    }
    *out = CLOCK_UTC_FIRST + (int64_t)days * MATH_S_PER_DAY + hour * MATH_S_PER_HOUR + minute * MATH_S_PER_MIN + second;
    return true;
}

bool
pcf85063_utc_to_regs(int64_t utc_s, uint8_t regs[PCF85063_REG_COUNT]) {
    if (utc_s < CLOCK_UTC_FIRST || utc_s > CLOCK_UTC_LAST) {
        return false;
    }
    const time_t time = (time_t)utc_s;
    struct tm calendar;
    if ((int64_t)time != utc_s || !gmtime_r(&time, &calendar)) {
        return false;
    }
    regs[PCF85063_SECONDS] = to_bcd(calendar.tm_sec);
    regs[PCF85063_MINUTES] = to_bcd(calendar.tm_min);
    regs[PCF85063_HOURS] = to_bcd(calendar.tm_hour);
    regs[PCF85063_DAYS] = to_bcd(calendar.tm_mday);
    regs[PCF85063_WEEKDAYS] = (uint8_t)calendar.tm_wday;
    regs[PCF85063_MONTHS] = to_bcd(calendar.tm_mon + 1);
    regs[PCF85063_YEARS] = to_bcd(calendar.tm_year - TM_YEAR_2000);
    return true;
}
