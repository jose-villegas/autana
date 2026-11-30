/* Battery and clock states in a stack of status bars. */
#include "ui/ui.h"

typedef struct {
    bool unused;
} status_bar_example_t;

#define EXAMPLE_TIME (14 * 60 + 7)
#define EXAMPLE_LOW  10
#define EXAMPLE_OUT  8
#define EXAMPLE_MID  62
#define EXAMPLE_FULL 97
#define EXAMPLE_DONE 100
#define EXAMPLE_GAP  (UI_MARGIN / 4)

static const ui_status_t STATES[] = {
    {.minute_of_day = EXAMPLE_TIME, .battery_present = true, .percent = EXAMPLE_MID, .low_percent = EXAMPLE_LOW},
    {.minute_of_day = EXAMPLE_TIME, .battery_present = true, .percent = EXAMPLE_FULL, .low_percent = EXAMPLE_LOW},
    {.minute_of_day = EXAMPLE_TIME, .battery_present = true, .percent = EXAMPLE_OUT, .low_percent = EXAMPLE_LOW},
    {.minute_of_day = EXAMPLE_TIME,
     .battery_present = true,
     .percent = EXAMPLE_OUT,
     .low_percent = EXAMPLE_LOW,
     .charging = true},
    {.minute_of_day = EXAMPLE_TIME,
     .battery_present = true,
     .percent = EXAMPLE_MID,
     .low_percent = EXAMPLE_LOW,
     .charging = true},
    {.minute_of_day = EXAMPLE_TIME,
     .battery_present = true,
     .percent = EXAMPLE_FULL,
     .low_percent = EXAMPLE_LOW,
     .charging = true},
    {.minute_of_day = EXAMPLE_TIME,
     .battery_present = true,
     .percent = EXAMPLE_DONE,
     .low_percent = EXAMPLE_LOW,
     .charge_done = true},
    {.minute_of_day = EXAMPLE_TIME},
    {.minute_of_day = UI_STATUS_TIME_UNSET,
     .battery_present = true,
     .percent = EXAMPLE_MID,
     .low_percent = EXAMPLE_LOW},
};

bool
status_bar_example(status_bar_example_t* s) {
    (void)s;
    int y = UI_MARGIN;
    for (size_t i = 0; i < sizeof STATES / sizeof STATES[0]; i++) {
        ui_status_bar((recti_t){0, y, ui_width(), UI_STATUS_BAR_HEIGHT}, &STATES[i]);
        y += UI_STATUS_BAR_HEIGHT + EXAMPLE_GAP;
    }
    return false;
}
