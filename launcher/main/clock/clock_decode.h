/* clock_decode: UTC calendar conversion and console-safe timezone strings. */
#pragma once

#include <stddef.h>

#include "clock/clock.h"

/* Offsets and oscillator-stop flag in the PCF85063A calendar burst. */
enum {
    CLOCK_RTC_SECONDS,
    CLOCK_RTC_MINUTES,
    CLOCK_RTC_HOURS,
    CLOCK_RTC_DAYS,
    CLOCK_RTC_WEEKDAYS,
    CLOCK_RTC_MONTHS,
    CLOCK_RTC_YEARS,
    CLOCK_RTC_REG_COUNT,
    CLOCK_RTC_OS = 1u << 7,
};

#define CLOCK_UTC_FIRST INT64_C(946684800)
#define CLOCK_UTC_LAST  INT64_C(4102444799)

bool clock_regs_to_utc(const uint8_t regs[CLOCK_RTC_REG_COUNT], int64_t* out);
bool clock_utc_to_regs(int64_t utc_s, uint8_t regs[CLOCK_RTC_REG_COUNT]);
bool clock_tz_valid(const char* tz);
