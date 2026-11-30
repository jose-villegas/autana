/* clock_decode: portable UTC calendar and BCD conversion. */
#include "clock/clock_decode.h"

#include "math/scalar/units.h"

enum {
    CLOCK_RTC_MINUTES_MASK = 0x7f,
    CLOCK_RTC_HOURS_MASK = 0x3f,
    CLOCK_RTC_DAYS_MASK = 0x3f,
    CLOCK_RTC_WEEKDAYS_MASK = 0x07,
    CLOCK_RTC_MONTHS_MASK = 0x1f,
    BCD_NIBBLE_BITS = 4,
    BCD_DIGIT_MASK = 0x0f,
    DECIMAL_BASE = 10,
    MONTHS_PER_YEAR = 12,
    DAYS_PER_WEEK = 7,
    CLOCK_FIRST_WEEKDAY = 6,
    SECONDS_PER_MINUTE = (int)MATH_S_PER_MIN,
    MINUTES_PER_HOUR = 60,
    MAX_MONTH_DAYS = 31,
    MAX_RTC_YEAR = 99,
    HOURS_PER_DAY = 24,
    SECONDS_PER_HOUR = SECONDS_PER_MINUTE * MINUTES_PER_HOUR,
    SECONDS_PER_DAY = SECONDS_PER_HOUR * HOURS_PER_DAY,
    DAYS_PER_YEAR = 365,
    LEAP_PERIOD = 4,
    FEBRUARY = 2,
    FIRST_VISIBLE_ASCII = 0x21,
    LAST_VISIBLE_ASCII = 0x7e,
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
clock_regs_to_utc(const uint8_t regs[CLOCK_RTC_REG_COUNT], int64_t* out) {
    if (regs[CLOCK_RTC_SECONDS] & CLOCK_RTC_OS) {
        return false;
    }
    const int second = from_bcd(regs[CLOCK_RTC_SECONDS], 0, SECONDS_PER_MINUTE - 1);
    const int minute = from_bcd(regs[CLOCK_RTC_MINUTES] & CLOCK_RTC_MINUTES_MASK, 0, MINUTES_PER_HOUR - 1);
    const int hour = from_bcd(regs[CLOCK_RTC_HOURS] & CLOCK_RTC_HOURS_MASK, 0, HOURS_PER_DAY - 1);
    const int day = from_bcd(regs[CLOCK_RTC_DAYS] & CLOCK_RTC_DAYS_MASK, 1, MAX_MONTH_DAYS);
    const int weekday = regs[CLOCK_RTC_WEEKDAYS] & CLOCK_RTC_WEEKDAYS_MASK;
    const int month = from_bcd(regs[CLOCK_RTC_MONTHS] & CLOCK_RTC_MONTHS_MASK, 1, MONTHS_PER_YEAR);
    const int year = from_bcd(regs[CLOCK_RTC_YEARS], 0, MAX_RTC_YEAR);
    if (second < 0 || minute < 0 || hour < 0 || day < 0 || weekday >= DAYS_PER_WEEK || month < 0 || year < 0
        || day > month_days(year, month)) {
        return false;
    }

    /* Year zero is 2000, so each preceding group starting at a multiple of four includes a leap day. */
    int days = year * DAYS_PER_YEAR + (year + LEAP_PERIOD - 1) / LEAP_PERIOD + day - 1;
    for (int m = 1; m < month; m++) {
        days += month_days(year, m);
    }
    *out = CLOCK_UTC_FIRST + (int64_t)days * SECONDS_PER_DAY + hour * SECONDS_PER_HOUR + minute * SECONDS_PER_MINUTE
           + second;
    return true;
}

bool
clock_utc_to_regs(int64_t utc_s, uint8_t regs[CLOCK_RTC_REG_COUNT]) {
    if (utc_s < CLOCK_UTC_FIRST || utc_s > CLOCK_UTC_LAST) {
        return false;
    }
    const int64_t elapsed = utc_s - CLOCK_UTC_FIRST;
    const int day_s = (int)(elapsed % SECONDS_PER_DAY);
    int days = (int)(elapsed / SECONDS_PER_DAY);
    const int weekday = (days + CLOCK_FIRST_WEEKDAY) % DAYS_PER_WEEK;

    int year = 0;
    int year_days = DAYS_PER_YEAR + 1;
    while (days >= year_days) {
        days -= year_days;
        year++;
        year_days = DAYS_PER_YEAR + (year % LEAP_PERIOD == 0);
    }
    int month = 1;
    while (days >= month_days(year, month)) {
        days -= month_days(year, month);
        month++;
    }

    regs[CLOCK_RTC_SECONDS] = to_bcd(day_s % SECONDS_PER_MINUTE);
    regs[CLOCK_RTC_MINUTES] = to_bcd(day_s / SECONDS_PER_MINUTE % MINUTES_PER_HOUR);
    regs[CLOCK_RTC_HOURS] = to_bcd(day_s / SECONDS_PER_HOUR);
    regs[CLOCK_RTC_DAYS] = to_bcd(days + 1);
    regs[CLOCK_RTC_WEEKDAYS] = (uint8_t)weekday;
    regs[CLOCK_RTC_MONTHS] = to_bcd(month);
    regs[CLOCK_RTC_YEARS] = to_bcd(year);
    return true;
}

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
