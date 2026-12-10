/* clock_chip: the chip table selected by BOARD_RTC_CHIP. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "driver/i2c_master.h"

#include "board_config.h"
#include "build/build_variant.h"

typedef struct {
    bool (*open)(i2c_master_bus_handle_t bus, uint8_t address, i2c_master_dev_handle_t* out);
    bool (*read)(i2c_master_dev_handle_t rtc, int64_t* utc_s);
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    bool (*present)(i2c_master_dev_handle_t rtc);
    bool (*read_second)(i2c_master_dev_handle_t rtc, uint8_t* second);
    bool (*write)(i2c_master_dev_handle_t rtc, int64_t utc_s);
#endif
} clock_chip_t;

extern const clock_chip_t BOARD_RTC_CHIP;

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
/* Console task only. The sync timestamp is available when out_synced is true. */
i2c_master_dev_handle_t clock_probe_rtc(int64_t* out_synced_us, bool* out_synced);
#endif
