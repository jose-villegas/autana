/* pcf85063: UTC calendar transfers on the shared I2C bus. */
#include <time.h>

#include "clock/clock_chip.h"
#include "clock/pcf85063/pcf85063_decode.h"
#include "core/timing.h"
#include "math/scalar/units.h"

enum {
    PCF85063_I2C_HZ = 400000,
    PCF85063_TIMEOUT_MS = 20,
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    PCF85063_RESTART_TOLERANCE_US = 25 * MATH_US_PER_MS,
    PCF85063_SET_ATTEMPTS = 2,
#endif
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
pcf85063_read(i2c_master_dev_handle_t rtc, int64_t* utc_s) {
    uint8_t control;
    uint8_t regs[PCF85063_REG_COUNT];
    return read_regs(rtc, PCF85063_REG_CONTROL_1, &control, sizeof control)
           && !(control & (PCF85063_STOP | PCF85063_12_HOUR)) && read_regs(rtc, PCF85063_REG_SECONDS, regs, sizeof regs)
           && pcf85063_regs_to_utc(regs, utc_s);
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
static bool
pcf85063_present(i2c_master_dev_handle_t rtc) {
    uint8_t control;
    return read_regs(rtc, PCF85063_REG_CONTROL_1, &control, sizeof control);
}

static bool
pcf85063_read_second(i2c_master_dev_handle_t rtc, uint8_t* second) {
    return read_regs(rtc, PCF85063_REG_SECONDS, second, sizeof *second) && !(*second & PCF85063_OS);
}

static bool
write_control(i2c_master_dev_handle_t rtc, uint8_t value) {
    const uint8_t bytes[] = {PCF85063_REG_CONTROL_1, value};
    return i2c_master_transmit(rtc, bytes, sizeof bytes, PCF85063_TIMEOUT_MS) == ESP_OK;
}

static bool
clear_stop(i2c_master_dev_handle_t rtc, uint8_t control) {
    return write_control(rtc, control) || write_control(rtc, control);
}

static int64_t
wall_time_us(void) {
    struct timespec now;
    if (timespec_get(&now, TIME_UTC) != TIME_UTC) {
        return -1;
    }
    return ((int64_t)now.tv_sec * MATH_US_PER_S) + (now.tv_nsec / MATH_NS_PER_US);
}

static bool
restart_at_edge(i2c_master_dev_handle_t rtc, uint8_t control, int64_t utc_s, bool* out_in_phase) {
    const int64_t target_us = ((utc_s + 1) * MATH_US_PER_S) - PCF85063_FIRST_TICK_US;
    const int64_t wait_us = target_us - wall_time_us();
    if (wait_us > 0 && wait_us <= MATH_US_PER_S) {
        timing_sleep_ms((uint32_t)((wait_us + MATH_US_PER_MS - 1) / MATH_US_PER_MS));
    }

    const int64_t before_us = wall_time_us();
    const bool running = clear_stop(rtc, control);
    const int64_t after_us = wall_time_us();
    *out_in_phase = before_us >= target_us - PCF85063_RESTART_TOLERANCE_US && after_us >= before_us
                    && after_us <= target_us + PCF85063_RESTART_TOLERANCE_US;
    return running;
}

static bool
pcf85063_write(i2c_master_dev_handle_t rtc, int64_t utc_s) {
    uint8_t control;
    if (!read_regs(rtc, PCF85063_REG_CONTROL_1, &control, sizeof control)) {
        return false;
    }
    const uint8_t running = control & ~(PCF85063_STOP | PCF85063_12_HOUR);

    for (int attempt = 0; attempt < PCF85063_SET_ATTEMPTS; attempt++, utc_s++) {
        uint8_t bytes[1 + PCF85063_REG_COUNT] = {PCF85063_REG_SECONDS};
        if (!pcf85063_utc_to_regs(utc_s, bytes + 1)) {
            return false;
        }
        if (!write_control(rtc, running | PCF85063_STOP)
            || i2c_master_transmit(rtc, bytes, sizeof bytes, PCF85063_TIMEOUT_MS) != ESP_OK) {
            (void)clear_stop(rtc, running);
            return false;
        }
        bool in_phase;
        if (!restart_at_edge(rtc, running, utc_s, &in_phase)) {
            return false;
        }
        if (in_phase) {
            uint8_t second;
            return pcf85063_read_second(rtc, &second);
        }
    }
    return false;
}
#endif

const clock_chip_t clock_chip_pcf85063 = {
    .open = pcf85063_open,
    .read = pcf85063_read,
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    .present = pcf85063_present,
    .read_second = pcf85063_read_second,
    .write = pcf85063_write,
#endif
};
