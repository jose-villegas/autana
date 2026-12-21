/* shell_frame: the shell chrome shared by raw drawing and expanded-strip replay. */
#pragma once

#include <time.h>

#include "power/power.h"
#include "ui/ui.h"

struct app;

void shell_frame_init(const char* short_id);
void shell_frame_select(const struct app* app);
ui_status_t shell_frame_status(const struct tm* local, const power_battery_t* battery);
void shell_frame_replay(int row0, int row1);
void shell_frame_overlay(int row0, int row1);
void shell_frame_extras(void);
