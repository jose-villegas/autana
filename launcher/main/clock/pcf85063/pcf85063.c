/* pcf85063: UTC calendar transfers on the shared I2C bus. */
#include <sys/time.h>

#include "clock/clock_chip.h"
#include "clock/pcf85063/pcf85063_decode.h"
#include "core/timing.h"
#include "math/scalar/units.h"

enum {
    PCF85063_I2C_HZ = 400000,
    PCF85063_TIMEOUT_MS = 20,
};

static bool
pcf85063_open(i2c_master_bus_handle_t bus, uint8_t address, i2c_master_dev_handle_t* out) {
    const i2c_device_config_t config = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = address,
        .scl_speed_hz = PCF85063_I2C_HZ,
    };
    return i2c_master_bus_add_device(bus, &config, out) == ESP_OK;
}

static bool
read_regs(i2c_master_dev_handle_t rtc, uint8_t reg, uint8_t* out, size_t size) {
    return i2c_master_transmit_receive(rtc, &reg, sizeof reg, out, size, PCF85063_TIMEOUT_MS) == ESP_OK;
}

static bool
write_control(i2c_master_dev_handle_t rtc, uint8_t value) {
    const uint8_t bytes[] = {PCF85063_REG_CONTROL_1, value};
    return i2c_master_transmit(rtc, bytes, sizeof bytes, PCF85063_TIMEOUT_MS) == ESP_OK;
}

static bool
pcf85063_present(i2c_master_dev_handle_t rtc) {
    uint8_t control;
    return read_regs(rtc, PCF85063_REG_CONTROL_1, &control, sizeof control);
}

static bool
pcf85063_read(i2c_master_dev_handle_t rtc, int64_t* utc_s) {
    uint8_t control;
    uint8_t regs[PCF85063_REG_COUNT];
    return read_regs(rtc, PCF85063_REG_CONTROL_1, &control, sizeof control)
           && !(control & (PCF85063_STOP | PCF85063_12_HOUR)) && read_regs(rtc, PCF85063_REG_SECONDS, regs, sizeof regs)
           && pcf85063_regs_to_utc(regs, utc_s);
}

static bool
pcf85063_read_second(i2c_master_dev_handle_t rtc, uint8_t* second) {
    return read_regs(rtc, PCF85063_REG_SECONDS, second, sizeof *second) && !(*second & PCF85063_OS);
}

static bool
restart_at_edge(i2c_master_dev_handle_t rtc, uint8_t control, int64_t utc_s) {
    struct timeval now;
    if (gettimeofday(&now, NULL) != 0 || (int64_t)now.tv_sec != utc_s) {
        (void)write_control(rtc, control);
        return false;
    }
    const int64_t wait_us = MATH_US_PER_S - PCF85063_FIRST_TICK_US - (int64_t)now.tv_usec;
    if (wait_us > 0) {
        timing_sleep_ms((uint32_t)((wait_us + MATH_US_PER_MS - 1) / MATH_US_PER_MS));
    }
    const bool in_phase = gettimeofday(&now, NULL) == 0 && (int64_t)now.tv_sec == utc_s;
    return write_control(rtc, control) && in_phase;
}

static bool
pcf85063_write(i2c_master_dev_handle_t rtc, int64_t utc_s) {
    uint8_t control;
    uint8_t bytes[1 + PCF85063_REG_COUNT] = {PCF85063_REG_SECONDS};
    if (!pcf85063_utc_to_regs(utc_s, bytes + 1) || !read_regs(rtc, PCF85063_REG_CONTROL_1, &control, sizeof control)) {
        return false;
    }
    const uint8_t running = control & ~(PCF85063_STOP | PCF85063_12_HOUR);
    /* Preserve the crystal load selection. A failed calendar burst must stay stopped. */
    return write_control(rtc, running | PCF85063_STOP)
           && i2c_master_transmit(rtc, bytes, sizeof bytes, PCF85063_TIMEOUT_MS) == ESP_OK
           && restart_at_edge(rtc, running, utc_s);
}

const clock_chip_t clock_rtc_pcf85063 = {
    .open = pcf85063_open,
    .present = pcf85063_present,
    .read = pcf85063_read,
    .read_second = pcf85063_read_second,
    .write = pcf85063_write,
};
