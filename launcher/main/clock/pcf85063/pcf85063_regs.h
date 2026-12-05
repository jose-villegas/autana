/* pcf85063_regs: PCF85063A clock register addresses and field masks. */
#pragma once

enum {
    PCF85063_REG_CONTROL_1 = 0x00,
    PCF85063_REG_SECONDS = 0x04,
    PCF85063_STOP = 1u << 5,
    PCF85063_12_HOUR = 1u << 1,
    /* STOP release to first increment is 507.8 to 507.9 ms, rounded up to 508 ms.
     * NXP PCF85063A (2018), p. 11, citation 108 in docs/Citations.md. */
    PCF85063_FIRST_TICK_US = 508000,
};

/* Byte offsets within a burst starting at PCF85063_REG_SECONDS. */
enum {
    PCF85063_SECONDS,
    PCF85063_MINUTES,
    PCF85063_HOURS,
    PCF85063_DAYS,
    PCF85063_WEEKDAYS,
    PCF85063_MONTHS,
    PCF85063_YEARS,
    PCF85063_REG_COUNT,
    PCF85063_OS = 1u << 7,
    PCF85063_MINUTES_MASK = 0x7f,
    PCF85063_HOURS_MASK = 0x3f,
    PCF85063_DAYS_MASK = 0x3f,
    PCF85063_WEEKDAYS_MASK = 0x07,
    PCF85063_MONTHS_MASK = 0x1f,
};
