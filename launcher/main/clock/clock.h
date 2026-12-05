/* clock: RTC-backed wall time. */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <time.h>

/* Boot only, after the board bus is up. */
void clock_start(void);
/* Any task. UTC and local time share one sample. False until synchronized. */
bool clock_snapshot(int64_t* out_utc_s, struct tm* out_local);
