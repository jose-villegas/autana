/* clock_chip: the chip table selected by BOARD_RTC_CHIP. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "driver/i2c_master.h"

#include "board_config.h"

/*
 * The table carries every chip operation.
 * read_second and write have no release caller; release uses open and read at boot.
 */
typedef struct {
    bool (*open)(i2c_master_bus_handle_t bus, uint8_t address, i2c_master_dev_handle_t* out);
    bool (*present)(i2c_master_dev_handle_t rtc);
    bool (*read)(i2c_master_dev_handle_t rtc, int64_t* utc_s);
    bool (*read_second)(i2c_master_dev_handle_t rtc, uint8_t* second);
    bool (*write)(i2c_master_dev_handle_t rtc, int64_t utc_s);
} clock_chip_t;

extern const clock_chip_t BOARD_RTC_CHIP;
