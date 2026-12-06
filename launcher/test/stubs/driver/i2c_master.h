/* i2c_master: the host RTC suite's ESP-IDF I2C interface. */
#pragma once

#include <stddef.h>
#include <stdint.h>

enum { ESP_OK = 0, I2C_ADDR_BIT_LEN_7 = 0 };

typedef struct i2c_master_bus_t* i2c_master_bus_handle_t;
typedef struct i2c_master_dev_t* i2c_master_dev_handle_t;
typedef int esp_err_t;

typedef struct {
    int dev_addr_length;
    uint16_t device_address;
    uint32_t scl_speed_hz;
} i2c_device_config_t;

esp_err_t i2c_master_bus_add_device(i2c_master_bus_handle_t bus, const i2c_device_config_t* config,
                                    i2c_master_dev_handle_t* out);
esp_err_t i2c_master_transmit_receive(i2c_master_dev_handle_t rtc, const uint8_t* bytes, size_t size, uint8_t* out,
                                      size_t out_size, int timeout_ms);
esp_err_t i2c_master_transmit(i2c_master_dev_handle_t rtc, const uint8_t* bytes, size_t size, int timeout_ms);
