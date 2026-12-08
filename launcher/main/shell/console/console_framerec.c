/*
 * console_framerec (FRAMEREC START / FRAMEREC STOP): records each drawn
 * frame's render input (render/record/frame_record.h) into a ring in
 * external RAM, which a task below the frame loop sends as binary packets:
 *
 *   FRAMEREC_BIN <bytes> <crc32 hex>\n<bytes of the stream>
 *
 * A packet goes out in one console write, so a log line never lands inside
 * one. Frames enter the ring a packet at a time; one between keyframes
 * with no room drops whole, while a keyframe or a held frame waits, and a
 * wait that runs out abandons the record. Development only.
 */
#include "console/console.h"
#include "console/console_frame_request.h"
#include "console/console_stream.h"
#include "console/console_verbs.h"
#include "core/memory.h"
#include "render/record/frame_record.h"
#include "shell/console/console_freeze.h"

#include <stdio.h>
#include <string.h>
#include <strings.h>

/* A few of the largest frames measured (the water tour's, about 20 KB): the
 * PSRAM outside the app's region has 225 to 245 KB in its largest block
 * beside a scene, and the recorder's own buffers come from there too. */
#define FRAMEREC_RING_BYTES   (96U * 1024U)
/* How long a write waits for ring room before the recording is abandoned:
 * long enough for a reader to drain the ring, short enough that a reader
 * gone away does not hold the loop. */
#define FRAMEREC_HELD_WAIT_MS 5000U
#define FRAMEREC_ARGS_MAX     (sizeof "start" - 1)
#define FRAMEREC_TAG          "FRAMEREC"
#define FRAMEREC_LINE_MAX     96

/* Set from START until the stream has sent FRAMEREC_END and ended. */
static console_stream_t* volatile stream;
static bool stopping;                /* STOP taken, the stream draining */
static frame_record_counts_t counts; /* the recorder's, taken at STOP */

static bool
sink_fits(void* state, size_t count) {
    return console_freeze_held() || console_stream_room(state) >= count;
}

static void answer(const void* payload);
CONSOLE_FRAME_SLOT(console_framerec_slot, bool, false, answer)

static bool
sink_write(void* state, const uint8_t* bytes, size_t count) {
    if (console_stream_write(state, bytes, count, FRAMEREC_HELD_WAIT_MS)) {
        return true;
    }
    return false;
}

/* The recorder gave up: the stream ends as a STOP would end it. */
static void
sink_abandon(void* state) {
    (void)state;
    static const bool stop = false;
    (void)console_frame_post(console_frame_slots(), &console_framerec_slot, &stop);
}

/* From the stream's task, once it has sent everything. */
static void
ended(uint64_t sent, uint64_t packets, void* arg) {
    (void)packets;
    (void)arg;
    char line[FRAMEREC_LINE_MAX];
    (void)snprintf(line, sizeof line, "FRAMEREC_END frames=%lu dropped=%lu resent=%lu abandoned=%d bytes=%llu",
                   (unsigned long)counts.frames, (unsigned long)counts.dropped, (unsigned long)counts.resent,
                   counts.abandoned, (unsigned long long)sent);
    console_emit_line(line, "");
    stream = NULL;
}

static void
start(void) {
    if (stream != NULL) {
        console_emit_line("FRAMEREC_REFUSED: already recording", "");
        return;
    }
    console_stream_t* opened = console_stream_open(FRAMEREC_TAG, FRAMEREC_RING_BYTES);
    if (opened == NULL) {
        char why[FRAMEREC_LINE_MAX];
        (void)snprintf(why, sizeof why, "FRAMEREC_REFUSED: no memory for the stream: psram largest=%u",
                       (unsigned)memory_largest_block(MEMORY_PSRAM));
        console_emit_line(why, "");
        return;
    }
    stopping = false;
    counts = (frame_record_counts_t){0};
    const frame_record_out_t out = {sink_fits, sink_write, sink_abandon, opened, CONSOLE_PACKET_BYTES_MAX};
    if (!frame_record_start(&out, FRAME_RECORD_KEYFRAME_EVERY)) {
        console_emit_line("FRAMEREC_REFUSED: the recorder has no memory", "");
        console_stream_close(opened, NULL, NULL);
        return;
    }
    stream = opened;
    char line[FRAMEREC_LINE_MAX];
    (void)snprintf(line, sizeof line, "FRAMEREC_BEGIN ring=%u keyframe_every=%d", (unsigned)FRAMEREC_RING_BYTES,
                   FRAME_RECORD_KEYFRAME_EVERY);
    console_emit_line(line, "");
}

static void
answer(const void* payload) {
    const bool starting = *(const bool*)payload;
    if (starting) {
        start();
    } else if (stream != NULL && !stopping) {
        stopping = true;
        counts = frame_record_counts();
        frame_record_stop();
        console_stream_close(stream, ended, NULL);
    } else {
        console_emit_line("FRAMEREC_REFUSED: not recording", "");
    }
}

static void
console_verb_framerec(const char* args, console_reply_fn reply) {
    bool starting;
    if (strcasecmp(args, "start") == 0) {
        starting = true;
    } else if (strcasecmp(args, "stop") == 0) {
        starting = false;
    } else {
        reply("FRAMEREC_REFUSED: usage FRAMEREC START or FRAMEREC STOP");
        return;
    }
    (void)console_frame_post(console_frame_slots(), &console_framerec_slot, &starting);
}

CONSOLE_VERB(framerec, FRAMEREC_ARGS_MAX, console_verb_framerec)
