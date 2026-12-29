/* A per-test sound control and mixer with synchronous command delivery. */
#pragma once

#include "sound/sound_mixer.h"
#include "testkit/cleanup.h"

typedef struct {
    sound_control_t control;
    sound_mixer_t mixer;
    sound_command_t last;
    int16_t* out;
    int32_t* accumulator;
    int16_t* scratch;
    uint64_t now_ms;
} sound_rig_t;

static void
sound_rig_begin(sound_rig_t* rig, size_t frames, bool begin_app) {
    sound_control_init(&rig->control, true);
    if (begin_app) {
        sound_control_begin_app(&rig->control);
    }
    sound_mixer_init(&rig->mixer);
    rig->out = suite_test_calloc(frames, sizeof *rig->out);
    rig->accumulator = suite_test_calloc(frames, sizeof *rig->accumulator);
    rig->scratch = suite_test_calloc(frames, sizeof *rig->scratch);
}

static void
sound_rig_render(sound_rig_t* rig, uint64_t now_ms, size_t frames, uint32_t startup_ms) {
    rig->now_ms = now_ms;
    sound_mixer_sync(&rig->mixer, &rig->control);
    sound_mixer_render(&rig->mixer, rig->out, rig->accumulator, rig->scratch, frames, now_ms, startup_ms);
    sound_control_complete(&rig->control, &rig->mixer);
}

static sound_voice_t
sound_rig_play(sound_rig_t* rig, const sound_t* sound, const sound_play_opts_t* opts, uint16_t hz, uint16_t ms) {
    const uint32_t generation = rig->control.app_generation;
    const sound_voice_t voice = sound_control_play(&rig->control, sound, opts, hz, ms, &rig->last, generation);
    if (voice.id) {
        sound_mixer_apply(&rig->mixer, &rig->last, generation);
    }
    return voice;
}

static inline void
sound_rig_stop(sound_rig_t* rig, sound_voice_t voice) {
    sound_command_t command;
    if (sound_control_voice_command(&rig->control, voice, SOUND_COMMAND_STOP, 0, &command)) {
        sound_mixer_apply(&rig->mixer, &command, rig->control.app_generation);
    }
}

static bool
sound_rig_bus_gain(sound_rig_t* rig, sound_bus_t bus, uint8_t pct) {
    sound_command_t command;
    if (!sound_control_bus_command(&rig->control, bus, SOUND_COMMAND_BUS_GAIN, pct, &command)) {
        return false;
    }
    sound_mixer_apply(&rig->mixer, &command, rig->control.app_generation);
    return true;
}
