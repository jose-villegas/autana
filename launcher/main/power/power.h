/* PMU key events and battery snapshots. */
#pragma once
#include <stdbool.h>
#include <stdint.h>

#define POWER_BATTERY_PERIOD_US INT64_C(1000000)

typedef enum {
    POWER_CHARGE_UNKNOWN = 0,
    POWER_CHARGE_TRICKLE,
    POWER_CHARGE_PRE,
    POWER_CHARGE_CC,
    POWER_CHARGE_CV,
    POWER_CHARGE_DONE,
    POWER_CHARGE_IDLE,
} power_charge_t;

typedef enum {
    POWER_FLOW_UNKNOWN = 0,
    POWER_FLOW_STANDBY,
    POWER_FLOW_CHARGING,
    POWER_FLOW_DISCHARGING,
} power_flow_t;

typedef struct {
    bool valid;
    bool usb_present;
    bool battery_present;
    power_charge_t charge;
    power_flow_t flow;
    uint16_t battery_mv;
    uint8_t percent;
    uint8_t warning_percent; /* Zero when the PMU did not supply a threshold. */
    int64_t read_us;
} power_battery_t;

typedef struct {
    bool short_press;
    bool long_press;
} power_key_events_t;

/* The PMU's status and charge bytes, raw, as the console's BATTERY reply prints them. */
typedef struct {
    uint8_t status;
    uint8_t charge;
} power_raw_t;

void power_start(void);
/* Input task only: clears the chip's PWR-key events each tick, refreshing the battery
 * every POWER_BATTERY_PERIOD_US. This is the sole steady-state PMU bus traffic;
 * other users rely on that budget.
 * The log adds about 1-2 ms of flash write per record on the input task. */
power_key_events_t power_poll(void);
/* Any task: a cached copy, with no I2C. */
power_battery_t power_read_battery(void);
/* POST, startup, input polling and the console task: blocking I2C, then a cache store.
 * raw may be NULL when raw bytes are not needed. */
bool power_read_battery_now(power_battery_t* out, power_raw_t* raw);
const char* power_charge_name(power_charge_t charge);
const char* power_flow_name(power_flow_t flow);
