#include "ui/ui.h"

typedef struct {
    bool unused;
} status_bar_example_t;

#define EXAMPLE_TIME (14 * 60 + 7)
#define EXAMPLE_LOW  15
#define EXAMPLE_MID  62
#define EXAMPLE_GAP  (UI_MARGIN / 2)

static const ui_status_t STATES[] = {
    {EXAMPLE_TIME, true, EXAMPLE_MID, EXAMPLE_LOW, false, false},
    {EXAMPLE_TIME, true, UI_STATUS_BATTERY_FULL_PERCENT, EXAMPLE_LOW, false, false},
    {EXAMPLE_TIME, true, EXAMPLE_LOW, EXAMPLE_LOW, false, false},
    {EXAMPLE_TIME, true, EXAMPLE_MID, EXAMPLE_LOW, true, false},
    {.minute_of_day = EXAMPLE_TIME},
    {UI_STATUS_TIME_UNSET, true, EXAMPLE_MID, EXAMPLE_LOW, false, false},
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
