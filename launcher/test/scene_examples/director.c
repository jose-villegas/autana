/* Start playback and seek to the midpoint before pausing on that frame. */
#include "scene/director/director.h"

static uint32_t
preview_director(entity_t director) {
    director_play(director);
    director_seek(director, director_duration_ms(director) / 2);
    director_pause(director);
    return director_time_ms(director);
}
