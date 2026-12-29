#include <limits.h>
#include <stdio.h>
#include <stdlib.h>

#include "asset/asset_store.h"
#include "audio/audio_out_device.h"
#include "console/console_verbs.h"
#include "core/timing.h"
#include "fixtures/sound_rig.h"
#include "haptics/haptics.h"
#include "math/scalar/units.h"
#include "sound/sound_engine.h"
#include "suites.h"
#include "testkit/cleanup.h"
#include "ui/ui.h"
#include "unity.h"

#ifdef DEVICE_BUILD
#include <stdatomic.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static _Atomic(TaskHandle_t) haptic_test_task;
sound_voice_t __real_haptic_pulse(haptic_t strength);
sound_voice_t __wrap_haptic_pulse(haptic_t strength);
#endif

static console_registry_t registry;

#define HAPTIC_TEST_FRAMES       16
#define HAPTIC_TEST_MUSIC_SAMPLE 1000

typedef struct {
    sound_rig_t audio;
    unsigned tone_starts;
    char reply[CONSOLE_LINE_MAX];
} haptic_fixture_t;

static haptic_fixture_t* haptic_rig;

static void
haptic_cleanup(void) {
#ifdef DEVICE_BUILD
    atomic_store(&haptic_test_task, NULL);
#endif
    haptic_rig = NULL;
}

static void
haptic_fixture(void) {
    haptic_rig = suite_test_calloc(1, sizeof *haptic_rig);
    suite_add_test_cleanup(haptic_cleanup);
    sound_rig_begin(&haptic_rig->audio, HAPTIC_TEST_FRAMES, false);
#ifdef DEVICE_BUILD
    atomic_store(&haptic_test_task, xTaskGetCurrentTaskHandle());
#endif
}

static void
haptic_render(uint64_t now_ms) {
    sound_rig_render(&haptic_rig->audio, now_ms, HAPTIC_TEST_FRAMES, AUDIO_OUT_AMP_STARTUP_MS);
}

static void
haptic_assert_silence(void) {
    for (int i = 0; i < HAPTIC_TEST_FRAMES; i++) {
        TEST_ASSERT_EQUAL_INT16(0, haptic_rig->audio.out[i]);
    }
}

static void
haptic_collect(const char* line) {
    console_copy_text(haptic_rig->reply, sizeof haptic_rig->reply, line);
}

static sound_voice_t
haptic_test_play_tone(uint16_t hz, uint16_t ms, uint8_t gain_pct, sound_bus_t bus) {
    if (!haptic_rig) {
        return SOUND_VOICE_NULL;
    }
    ++haptic_rig->tone_starts;
    const sound_play_opts_t opts = {.bus = bus, .gain_pct = gain_pct, .priority = SOUND_PRIORITY_MAX, .loop = true};
    return sound_rig_play(&haptic_rig->audio, NULL, &opts, hz, ms);
}

static void
haptic_test_stop(sound_voice_t voice) {
    if (!haptic_rig) {
        return;
    }
    sound_rig_stop(&haptic_rig->audio, voice);
}

static bool
haptic_test_wait_audible(sound_voice_t voice, uint32_t timeout_ms) {
    if (timeout_ms && sound_control_is_playing(&haptic_rig->audio.control, voice)
        && !sound_control_is_audible(&haptic_rig->audio.control, voice)) {
        haptic_render(haptic_rig->audio.now_ms + SOUND_CONTROL_POLL_MS);
    }
    return sound_control_is_audible(&haptic_rig->audio.control, voice);
}

#ifdef DEVICE_BUILD
#define haptic_pulse haptic_test_pulse
#endif
#define sound_play_tone haptic_test_play_tone
#define sound_stop      haptic_test_stop
#include "haptics/haptics.c"
#undef sound_play_tone
#undef sound_stop

#define console_shared()         (&registry)
#define sound_voice_wait_audible haptic_test_wait_audible
#define timing_now_us()          ((int64_t)haptic_rig->audio.now_ms * MATH_US_PER_MS)
#include "haptics/console/console_haptic.c"
#undef console_shared
#undef sound_voice_wait_audible
#undef timing_now_us

#ifdef DEVICE_BUILD
/* A console command on another task keeps the real audio path while the UI test runs. */
sound_voice_t
__wrap_haptic_pulse(haptic_t strength) {
    if (xTaskGetCurrentTaskHandle() == atomic_load(&haptic_test_task)) {
        return haptic_test_pulse(strength);
    }
    return __real_haptic_pulse(strength);
}
#endif

static void
test_haptic_console_latency_and_errors(void) {
    for (haptic_t strength = 0; strength < HAPTIC_COUNT; ++strength) {
        TEST_ASSERT_NOT_NULL(strength_names[strength]);
    }
    haptic_fixture();
    haptic_render(AUDIO_OUT_AMP_STARTUP_MS);
    TEST_ASSERT_EQUAL(CONSOLE_LINE_HANDLED, console_registry_dispatch(&registry, "haptic light", haptic_collect));
    char expected[CONSOLE_LINE_MAX];
    (void)snprintf(expected, sizeof expected, "HAPTIC light audible_ms=%u", SOUND_CONTROL_POLL_MS);
    TEST_ASSERT_EQUAL_STRING(expected, haptic_rig->reply);
    TEST_ASSERT_EQUAL(CONSOLE_LINE_HANDLED, console_registry_dispatch(&registry, "haptic firm", haptic_collect));
    (void)snprintf(expected, sizeof expected, "HAPTIC firm audible_ms=%u", SOUND_CONTROL_POLL_MS);
    TEST_ASSERT_EQUAL_STRING(expected, haptic_rig->reply);
    TEST_ASSERT_EQUAL(CONSOLE_LINE_HANDLED, console_registry_dispatch(&registry, "haptic medium", haptic_collect));
    TEST_ASSERT_EQUAL_STRING("HAPTIC usage: haptic <strength>", haptic_rig->reply);
    haptic_rig->audio.control.ready = false;
    TEST_ASSERT_EQUAL(CONSOLE_LINE_HANDLED, console_registry_dispatch(&registry, "haptic light", haptic_collect));
    TEST_ASSERT_EQUAL_STRING("HAPTIC error: pulse not audible", haptic_rig->reply);
}

static void
test_haptic_strengths_and_restart(void) {
    haptic_fixture();
    const sound_voice_t first = haptic_pulse(HAPTIC_LIGHT);
    TEST_ASSERT_EQUAL_UINT16(HAPTIC_HZ, haptic_rig->audio.last.tone.hz);
    TEST_ASSERT_EQUAL_UINT16(HAPTIC_LIGHT_MS, haptic_rig->audio.last.tone.ms);
    TEST_ASSERT_EQUAL_UINT8(HAPTIC_LIGHT_GAIN_PCT, haptic_rig->audio.last.gain_pct);
    TEST_ASSERT_EQUAL_UINT8(SOUND_BUS_HAPTIC.id, haptic_rig->audio.last.bus.id);
    TEST_ASSERT_EQUAL_UINT8(SOUND_PRIORITY_MAX, haptic_rig->audio.last.priority);
    haptic_render(0);
    haptic_assert_silence();
    haptic_render(AUDIO_OUT_AMP_STARTUP_MS - 1);
    haptic_assert_silence();
    TEST_ASSERT_FALSE(sound_control_is_audible(&haptic_rig->audio.control, haptic_rig->audio.last.voice));
    haptic_render(AUDIO_OUT_AMP_STARTUP_MS);
    TEST_ASSERT_TRUE(sound_control_is_audible(&haptic_rig->audio.control, first));
    const sound_voice_t next = haptic_pulse(HAPTIC_FIRM);
    TEST_ASSERT_FALSE(sound_control_is_playing(&haptic_rig->audio.control, first));
    TEST_ASSERT_EQUAL_UINT16(HAPTIC_FIRM_MS, haptic_rig->audio.last.tone.ms);
    TEST_ASSERT_EQUAL_UINT8(HAPTIC_FIRM_GAIN_PCT, haptic_rig->audio.last.gain_pct);
    haptic_render(AUDIO_OUT_AMP_STARTUP_MS);
    size_t left = audio_out_samples(HAPTIC_FIRM_MS) - HAPTIC_TEST_FRAMES;
    for (int i = 0; i < SOUND_VOICE_COUNT; i++) {
        if (haptic_rig->audio.mixer.voices[i].playing) {
            TEST_ASSERT_EQUAL_UINT32(next.id, haptic_rig->audio.mixer.voices[i].handle.id);
            TEST_ASSERT_EQUAL_UINT32(left, haptic_rig->audio.mixer.voices[i].source.tone.frames_left);
        }
    }
    while (left) {
        haptic_render(AUDIO_OUT_AMP_STARTUP_MS);
        left = left > HAPTIC_TEST_FRAMES ? left - HAPTIC_TEST_FRAMES : 0;
        TEST_ASSERT_EQUAL(left != 0, sound_control_is_playing(&haptic_rig->audio.control, next));
    }
}

static void
test_haptic_bus_isolation_and_music(void) {
    haptic_fixture();
    const sound_bus_t muted[] = {SOUND_BUS_MASTER, SOUND_BUS_HAPTIC, SOUND_BUS_SYSTEM};
    for (size_t b = 0; b < sizeof muted / sizeof muted[0]; b++) {
        sound_mixer_init(&haptic_rig->audio.mixer);
        sound_control_init(&haptic_rig->audio.control, true);
        TEST_ASSERT_TRUE(sound_rig_bus_gain(&haptic_rig->audio, muted[b], 0));
        haptic_pulse(HAPTIC_LIGHT);
        haptic_render(0);
        haptic_render(AUDIO_OUT_AMP_STARTUP_MS);
        if (muted[b].id != SOUND_BUS_SYSTEM.id) {
            haptic_assert_silence();
        } else {
            TEST_ASSERT_NOT_EQUAL(0, haptic_rig->audio.out[HAPTIC_TEST_FRAMES - 1]);
        }
    }
    uint8_t pcm[SOUND_PCM_BYTES] = {HAPTIC_TEST_MUSIC_SAMPLE & UINT8_MAX, HAPTIC_TEST_MUSIC_SAMPLE >> CHAR_BIT};
    const sound_t music = {.data = pcm, .frames = 1, .format = SOUND_PCM16};
    const sound_play_opts_t opts = {.bus = SOUND_BUS_MUSIC, .gain_pct = SOUND_GAIN_MAX_PCT, .loop = true};
    const sound_voice_t voice = sound_rig_play(&haptic_rig->audio, &music, &opts, 0, 0);
    haptic_pulse(HAPTIC_LIGHT);
    haptic_render(AUDIO_OUT_AMP_STARTUP_MS);
    TEST_ASSERT_TRUE(sound_control_is_audible(&haptic_rig->audio.control, voice));
    TEST_ASSERT_TRUE(sound_control_is_audible(&haptic_rig->audio.control, haptic_rig->audio.last.voice));
    TEST_ASSERT_EQUAL_INT16(HAPTIC_TEST_MUSIC_SAMPLE, haptic_rig->audio.out[0]);
    TEST_ASSERT_NOT_EQUAL(HAPTIC_TEST_MUSIC_SAMPLE, haptic_rig->audio.out[HAPTIC_TEST_FRAMES - 1]);
}

static void
test_button_haptics_follow_confirmed_taps(void) {
    haptic_fixture();
    ui_init();
    ui_set_transform(affine2x_identity());

    static const struct {
        recti_t rect;
        vec2i_t press;
        vec2i_t release;
        unsigned expected_pulses;
    } gestures[] = {
        {.rect = {24, 52, 100, 44}, .press = {40, 70}, .release = {270, 70}, .expected_pulses = 0},
        {.rect = {90, 120, 150, 58}, .press = {127, 150}, .release = {127, 150}, .expected_pulses = 1},
    };

    for (size_t i = 0; i < sizeof gestures / sizeof gestures[0]; ++i) {
        const vec2i_t press = gestures[i].press;
        const input_t frames[] = {
            {0},
            {.pressed = true, .down = true, .point = press, .press = press},
            {.released = true, .point = gestures[i].release, .press = press},
            {0},
        };
        const unsigned tone_starts_before = haptic_rig->tone_starts;
        unsigned presses = 0;
        for (size_t frame = 0; frame < sizeof frames / sizeof frames[0]; ++frame) {
            ui_begin(&frames[frame]);
            ui_screen();
            presses += ui_button(gestures[i].rect, "Start");
            ui_end_for_bands(UI_NO_BACKGROUND);
            TEST_ASSERT_EQUAL_UINT(presses, haptic_rig->tone_starts - tone_starts_before);
        }
        TEST_ASSERT_EQUAL_UINT(gestures[i].expected_pulses, haptic_rig->tone_starts - tone_starts_before);
    }
    TEST_ASSERT_EQUAL_UINT8(SOUND_BUS_HAPTIC.id, haptic_rig->audio.last.bus.id);
    TEST_ASSERT_EQUAL_UINT8(HAPTIC_FIRM_GAIN_PCT, haptic_rig->audio.last.gain_pct);
}

void
run_haptics_suite(void) {
    RUN_TEST(test_button_haptics_follow_confirmed_taps);
    RUN_TEST(test_haptic_console_latency_and_errors);
    RUN_TEST(test_haptic_strengths_and_restart);
    RUN_TEST(test_haptic_bus_isolation_and_music);
}

SUITE_REGISTER(run_haptics_suite);
SUITE_READS(run_haptics_suite, ASSET_ENGINE_PACK);
