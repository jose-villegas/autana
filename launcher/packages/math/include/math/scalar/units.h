/*
 * units: integer time and calendar conversion scales.
 */
#pragma once

#define MATH_MS_PER_S             1000u

#define MATH_US_PER_MS            1000u
#define MATH_US_PER_S             (MATH_US_PER_MS * MATH_MS_PER_S)

#define MATH_NS_PER_US            1000u

#define MATH_S_PER_MIN            60u
#define MATH_MS_PER_MIN           (MATH_S_PER_MIN * MATH_MS_PER_S)
#define MATH_MIN_PER_HOUR         60u
#define MATH_HOURS_PER_DAY        24u
#define MATH_S_PER_HOUR           (MATH_S_PER_MIN * MATH_MIN_PER_HOUR)
#define MATH_S_PER_DAY            (MATH_S_PER_HOUR * MATH_HOURS_PER_DAY)

/* Signed: calendar fields are compared as int. */
#define MATH_DAYS_PER_WEEK        7
#define MATH_MONTHS_PER_YEAR      12
#define MATH_MAX_DAYS_PER_MONTH   31
#define MATH_DAYS_PER_COMMON_YEAR 365
