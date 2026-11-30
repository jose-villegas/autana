/* clock_rtc: the chip table selected by BOARD_RTC_CHIP. */
#pragma once

#include "board/board.h"
#include "clock/clock_decode.h"

typedef struct {
    bool (*open)(i2c_master_bus_handle_t bus, uint8_t address, i2c_master_dev_handle_t* out);
    bool (*read)(i2c_master_dev_handle_t rtc, int64_t* utc_s);
    bool (*read_second)(i2c_master_dev_handle_t rtc, uint8_t* second);
    bool (*write)(i2c_master_dev_handle_t rtc, int64_t utc_s);
} clock_rtc_t;

extern const clock_rtc_t BOARD_RTC_CHIP;
