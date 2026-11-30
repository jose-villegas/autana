/* pcf85063_regs: PCF85063A clock register addresses and field masks. */
#pragma once

enum {
    PCF85063_REG_CONTROL_1 = 0x00,
    PCF85063_REG_SECONDS = 0x04,
    PCF85063_STOP = 1u << 5,
    PCF85063_12_HOUR = 1u << 1,
    PCF85063_FIRST_TICK_US = 508000, /* PCF85063A datasheet, p. 11. */
};
