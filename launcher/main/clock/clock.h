/* clock: RTC-backed wall time. */
#pragma once

#include <stdbool.h>
#include <time.h>

/* Boot only, after the board bus is up. */
void clock_start(void);
/* Any task. False until the clock has been synchronized. */
bool clock_now_local(struct tm* out);
