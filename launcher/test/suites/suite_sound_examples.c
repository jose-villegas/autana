/* The sound usage examples (sound_examples/) compiled and run against the real control plane and mixer.
 * The app API is replaced by static functions that queue into a sound_control_t and apply to a sound_mixer_t. */
#include <string.h>

#include "asset/asset_store.h"
#include "fixtures/sound_rig.h"
#include "sound/sound_play.h"
#include "suites.h"
#include "test_alloc.h"
#include "test_pack.h"
#include "unity.h"

enum { PACK_CAPACITY = 1024, SOUND_FRAMES = 8, BLOCK = 8, STARTUP_MS = 0, LOOP_END = 4, HALF = SOUND_GAIN_MAX_PCT / 2 };

typedef struct {
    sound_rig_t audio;
    uint8_t* pack_bytes;
    void* pack_raw;
    asset_pack_t pack;
    bool pack_missing;
    int loads;
    int releases;
} rig_t;

static rig_t* rig;

static void
cleanup(void) {
    test_free_aligned(rig->pack_raw);
    rig = NULL;
}

static void
add_sound(test_pack_t* pack, const char* name, uint32_t loop_end) {
    uint8_t* entry = test_pack_add(pack, name, SOUND_ASSET, SOUND_HEADER_SIZE + SOUND_FRAMES * SOUND_PCM_BYTES);
    test_pack_put16(entry + SOUND_AT_VERSION, SOUND_VERSION);
    entry[SOUND_AT_FORMAT] = SOUND_FORMAT_PCM16;
    entry[SOUND_AT_CHANNELS] = SOUND_CHANNELS;
    test_pack_put32(entry + SOUND_AT_SAMPLE_RATE, SOUND_SAMPLE_RATE_HZ);
    test_pack_put32(entry + SOUND_AT_FRAMES, SOUND_FRAMES);
    test_pack_put32(entry + SOUND_AT_LOOP_END, loop_end);
    test_pack_put32(entry + SOUND_AT_DATA, SOUND_HEADER_SIZE);
    for (int i = 0; i < SOUND_FRAMES; i++) {
        test_pack_put16(entry + SOUND_HEADER_SIZE + i * SOUND_PCM_BYTES, 1000);
    }
}

static rig_t*
begin(void) {
    rig = suite_test_calloc(1, sizeof *rig);
    TEST_ASSERT_NOT_NULL(rig);
    suite_add_test_cleanup(cleanup);
    rig->pack_bytes = test_alloc_aligned(PACK_CAPACITY, ASSET_PACK_BASE_ALIGN, &rig->pack_raw);
    TEST_ASSERT_NOT_NULL(rig->pack_bytes);
    sound_rig_begin(&rig->audio, BLOCK, true);
    test_pack_t builder = test_pack_begin(rig->pack_bytes, PACK_CAPACITY, 3);
    add_sound(&builder, "tap", 0);
    add_sound(&builder, "click", 0);
    add_sound(&builder, "theme", LOOP_END);
    const uint32_t size = test_pack_finish(&builder);
    TEST_ASSERT_EQUAL(ASSET_OK, asset_pack_open(&rig->pack, rig->pack_bytes, size));
    return rig;
}

static handle_t
fake_load(const char* name) {
    (void)name;
    return rig->pack_missing ? HANDLE_NONE : handle_make(HANDLE_OWNER_ASSET_LOAD, 0, (uint32_t)++rig->loads);
}

static const asset_pack_t*
fake_loaded(handle_t load) {
    return load.id ? &rig->pack : NULL;
}

static void
fake_release(handle_t load) {
    if (load.id) {
        rig->releases++;
    }
}

static sound_voice_t
fake_play(const sound_t* sound, const sound_play_opts_t* opts) {
    return sound_rig_play(&rig->audio, sound, opts, 0, 0);
}

static void
fake_stop(sound_voice_t voice) {
    sound_rig_stop(&rig->audio, voice);
}

static void
fake_bus_gain(sound_bus_t bus, uint8_t pct) {
    (void)sound_rig_bus_gain(&rig->audio, bus, pct);
}

#define asset_store_load(name)       fake_load(name)
#define asset_store_loaded(load)     fake_loaded(load)
#define asset_store_release(load)    fake_release(load)
#define sound_play(sound, opts)      fake_play(sound, opts)
#define sound_stop(voice)            fake_stop(voice)
#define sound_set_bus_gain(bus, pct) fake_bus_gain(bus, pct)

#include "../sound_examples/music.c"
#include "../sound_examples/own.c"
#include "../sound_examples/tap.c"

#undef asset_store_load
#undef asset_store_loaded
#undef asset_store_release
#undef sound_play
#undef sound_stop
#undef sound_set_bus_gain

static void
render(void) {
    sound_rig_render(&rig->audio, rig->audio.now_ms, BLOCK, STARTUP_MS);
    rig->audio.now_ms += BLOCK;
}

/* Renders blocks until one has a nonzero sample; the amplifier may warm up first. */
static bool
heard(void) {
    for (int block = 0; block < 4; block++) {
        render();
        for (int i = 0; i < BLOCK; i++) {
            if (rig->audio.out[i] != 0) {
                return true;
            }
        }
    }
    return false;
}

static void
test_tap_plays_until_cancelled_and_never_stops_itself(void) {
    begin();
    tap_example_t s = {0};
    tap_example_start(&s);
    TEST_ASSERT_NOT_EQUAL(0, s.voice.id);
    TEST_ASSERT_TRUE(sound_control_is_playing(&rig->audio.control, s.voice));
    TEST_ASSERT_TRUE(heard());
    tap_example_cancel(&s);
    TEST_ASSERT_FALSE(sound_control_is_playing(&rig->audio.control, s.voice));
    tap_example_cancel(&s); /* a stale handle is ignored */
    TEST_ASSERT_EQUAL_INT(0, rig->releases);
    tap_example_exit(&s);
    TEST_ASSERT_EQUAL_INT(rig->loads, rig->releases);
}

static void
test_unopened_tap_plays_nothing(void) {
    begin();
    tap_example_t s = {0};
    rig->pack_missing = true;
    tap_example_start(&s);
    TEST_ASSERT_EQUAL_UINT32(0, s.voice.id);
    tap_example_exit(&s); /* nothing held, nothing released twice */
    TEST_ASSERT_EQUAL_INT(0, rig->releases);
}

static void
test_a_stop_queued_with_the_play_is_never_heard(void) {
    begin();
    sound_t tap;
    TEST_ASSERT_EQUAL(ASSET_OK, sound_open(&rig->pack, "tap", &tap));
    fake_stop(fake_play(&tap, NULL));
    TEST_ASSERT_FALSE(heard());
}

static void
test_the_same_play_without_the_stop_is_heard(void) {
    begin();
    sound_t tap;
    TEST_ASSERT_EQUAL(ASSET_OK, sound_open(&rig->pack, "tap", &tap));
    (void)fake_play(&tap, NULL);
    TEST_ASSERT_TRUE(heard());
}

static void
test_music_loops_and_the_bus_gain_scales_it(void) {
    begin();
    music_example_t s = {0};
    music_example_start(&s, "music");
    TEST_ASSERT_NOT_EQUAL(0, s.voice.id);
    TEST_ASSERT_TRUE(heard());
    TEST_ASSERT_EQUAL_UINT8(SOUND_BUS_MUSIC.id, rig->audio.control.voices[0].opts.bus.id);
    for (int i = 0; i < 3; i++) {
        render(); /* a one-shot of 8 frames would have ended in the first block */
    }
    TEST_ASSERT_TRUE(rig->audio.mixer.voices[0].playing);
    render();
    const int16_t loud = rig->audio.out[0];
    music_example_quieter();
    TEST_ASSERT_EQUAL_UINT8(HALF, rig->audio.mixer.bus_gain[SOUND_BUS_MUSIC.id]);
    render();
    TEST_ASSERT_TRUE(rig->audio.out[0] < loud);
    music_example_stop(&s);
    TEST_ASSERT_FALSE(sound_control_is_playing(&rig->audio.control, s.voice));
    music_example_exit(&s);
    TEST_ASSERT_EQUAL_INT(rig->loads, rig->releases);
}

static void
test_own_sound_uses_the_system_bus_and_a_missing_one_is_silent(void) {
    begin();
    own_example_t s = {0};
    own_example_open(&s, "myapp");
    TEST_ASSERT_TRUE(s.have_click);
    own_example_confirm(&s);
    TEST_ASSERT_TRUE(heard());
    TEST_ASSERT_EQUAL_UINT8(SOUND_BUS_SYSTEM.id, rig->audio.control.voices[0].opts.bus.id);
    own_example_t missing = {0};
    rig->pack_missing = true;
    own_example_open(&missing, "myapp");
    TEST_ASSERT_FALSE(missing.have_click);
    own_example_confirm(&missing); /* nothing queued, nothing crashes */
    own_example_exit(&s);
    own_example_exit(&missing);
    TEST_ASSERT_EQUAL_INT(1, rig->releases);
}

void
suite_sound_examples(void) {
    RUN_TEST(test_tap_plays_until_cancelled_and_never_stops_itself);
    RUN_TEST(test_unopened_tap_plays_nothing);
    RUN_TEST(test_a_stop_queued_with_the_play_is_never_heard);
    RUN_TEST(test_the_same_play_without_the_stop_is_heard);
    RUN_TEST(test_music_loops_and_the_bus_gain_scales_it);
    RUN_TEST(test_own_sound_uses_the_system_bus_and_a_missing_one_is_silent);
}

SUITE_REGISTER(suite_sound_examples);
