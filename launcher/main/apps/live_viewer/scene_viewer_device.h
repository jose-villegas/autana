/* scene_viewer_device: the frame-loop handoff between the console and viewer. */
#pragma once

#include "apps/live_viewer/live_wire.h"

void scene_viewer_request(const void* request);
void scene_viewer_console_visit(bool viewing);
void scene_viewer_console_complete(uint32_t generation);
bool scene_viewer_console_accept(const live_open_t* open);
bool scene_viewer_console_take(live_edits_t* edits);
void scene_viewer_reply_refused(uint32_t id, live_status_t status, const char* name);
