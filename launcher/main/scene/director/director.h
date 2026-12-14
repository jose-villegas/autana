/* director: controls the timeline clip on an entity's millisecond clock. */
#pragma once

#include "scene/entity/entity.h"

void director_play(entity_t director);
void director_pause(entity_t director);
bool director_playing(entity_t director);
/* Applies the addressed frame and re-poses immediately, including while paused. Marks a cut if the director drives the active camera. */
void director_seek(entity_t director, uint32_t t_ms);
uint32_t director_time_ms(entity_t director);
uint32_t director_duration_ms(entity_t director);
