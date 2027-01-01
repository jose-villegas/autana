/* live_edits: keeps pending values for the next scene frame. */
#include "apps/scene_viewer/live_scene.h"

#include <string.h>

live_status_t
live_edits_post(live_edits_t* pending, const live_edit_t* edit, uint32_t generation) {
    if (generation == 0 || edit->generation != generation) {
        return LIVE_GENERATION;
    }
    size_t at = 0;
    for (; at < pending->count; at++) {
        const live_edit_t* previous = &pending->edit[at];
        if (previous->generation == edit->generation && previous->field == edit->field
            && strcmp(previous->name, edit->name) == 0) {
            break;
        }
    }
    if (at == pending->count) {
        if (pending->count == LIVE_SCENE_EDITS_MAX) {
            return LIVE_BUSY;
        }
        pending->count++;
    } else {
        memmove(&pending->edit[at], &pending->edit[at + 1], (pending->count - at - 1) * sizeof *pending->edit);
    }
    pending->edit[pending->count - 1] = *edit;
    return LIVE_OK;
}
