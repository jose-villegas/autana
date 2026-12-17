/* An editor's tracks for a scene director, played in place of its clip's.
 *
 * Host builds only: tools/render's CMake and the host test runner list this
 * file, and the firmware's source globs (main/renderer_sources.cmake) never
 * reach tools/. An editor that changes a timeline's keys builds the TRCK
 * entry a pack would hold for them (scene_edit.py trck) and hands it here, so
 * the engine plays and seeks exactly what a rebuilt pack would.
 *
 * The new tracks keep the clip's shape: the same tracks, in the same order,
 * each bound to the same path, component, field and value type. Their keys,
 * key counts, interpolation and duration may differ. */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#include "asset/asset_pack.h"
#include "scene/entity/entity.h"
#include "scene/scene.h"

/* The bytes director_set_tracks needs for `entry` on `director`; 0, with
 * `why` set, when the entry is not a scene clip of the director's shape or
 * its keys would not load. */
size_t director_tracks_bytes(entity_t director, asset_view_t entry, scene_failure_t* why);

/* Plays `entry`'s tracks on `director` at its own time, re-posed as
 * director_seek does. The caller keeps `entry` and `storage` (pointer-aligned)
 * while the director plays them. A checkpoint restored puts back the tracks
 * it was taken with: set these again before the next step. False, director
 * unchanged, on any refusal. */
bool director_set_tracks(entity_t director, asset_view_t entry, void* storage, size_t bytes, scene_failure_t* why);
