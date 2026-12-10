/* feed_probe: feeds a recording in caller-sized pieces and reports replay checks and pixels.
 * With --live it draws each whole frame as its piece arrives, as a live viewer does. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "core/tune.h"
#include "hash/crc32.h"
#include "stream/stream_provider.h"

static bool
play_frames(int argc, char** argv) {
    if (stream_status().frames > 0) {
        if (!stream_seek(stream_status().frames - 1) || stream_next() != stream_status().frames - 1
            || !stream_seek(0)) {
            return false;
        }
    }
    if (argc == 5 && !stream_seek(atoi(argv[4]))) {
        return false;
    }
    while (render_host_frame()->index < render_host_frame()->count) {
        render_host_step(render_host_frame()->dt_ms, &render_host_frame()->input);
        if (argc == 5) {
            break;
        }
    }
    return true;
}

/* A recording read in caller-sized pieces, each handed to stream_feed(). */
typedef struct {
    FILE* file;
    uint8_t* bytes;
    size_t chunk;
} pieces_t;

static void
pieces_close(pieces_t* pieces) {
    if (pieces->file != NULL) {
        fclose(pieces->file);
    }
    free(pieces->bytes);
    *pieces = (pieces_t){0};
}

static bool
pieces_open(pieces_t* pieces, const char* path, const char* chunk) {
    pieces->file = fopen(path, "rb");
    pieces->chunk = (size_t)strtoul(chunk, NULL, 10);
    pieces->bytes = malloc(pieces->chunk);
    if (pieces->file == NULL || pieces->bytes == NULL || pieces->chunk == 0) {
        pieces_close(pieces);
        return false;
    }
    stream_forget();
    return true;
}

/* Feeds the next piece; false at the end of the file or when the stream refuses it, *ok saying which. */
static bool
pieces_feed(pieces_t* pieces, bool* ok) {
    const size_t count = fread(pieces->bytes, 1, pieces->chunk, pieces->file);
    if (count == 0) {
        return false;
    }
    *ok = stream_feed(pieces->bytes, count);
    return *ok;
}

/* `--live FILE CHUNK OUT`: opened before any byte, then each piece fed and
 * every whole frame it completed drawn, so a draw follows each feed. */
static int
live(char** argv) {
    pieces_t pieces;
    if (!pieces_open(&pieces, argv[2], argv[3])) {
        return 2;
    }
    /* No frame yet: a run of one, as the host refuses none; the stream's own count is read live. */
    char* args[] = {argv[0], "--frames", "1", "--check", "-o", argv[4]};
    int code;
    if (!render_host_open(&stream_provider, sizeof args / sizeof args[0], args, &code)) {
        pieces_close(&pieces);
        return code;
    }
    int drawn = 0;
    bool ok = true;
    while (pieces_feed(&pieces, &ok)) {
        for (; ok && drawn < stream_status().frames; drawn++) {
            ok = stream_next() == drawn || stream_seek(drawn);
            render_host_step(stream_frame_info(drawn).dt_ms, &render_host_frame()->input);
        }
    }
    pieces_close(&pieces);
    const bool closed = render_host_close();
    const stream_status_t status = stream_status();
    printf("LIVE %d %d %d %d\n", drawn, status.frames, status.checks_same, status.checks_differ);
    stream_forget();
    return ok && closed ? 0 : 1;
}

int
main(int argc, char** argv) {
    if (argc == 5 && strcmp(argv[1], "--live") == 0) {
        return live(argv);
    }
    if (argc != 4 && argc != 5) {
        return 2;
    }
    pieces_t pieces;
    if (!pieces_open(&pieces, argv[1], argv[2])) {
        return 2;
    }
    bool ok = true;
    while (pieces_feed(&pieces, &ok)) {}
    pieces_close(&pieces);
    stream_status_t status = stream_status();
    printf("INDEX %d %d %s %s\n", status.frames, status.dropped, status.build_id, status.why);
    if (!ok) {
        stream_forget();
        return 1;
    }
    char* args[] = {argv[0], "--check", "-o", argv[3]};
    int code;
    if (!render_host_open(&stream_provider, sizeof args / sizeof args[0], args, &code)) {
        return code;
    }
    if (!play_frames(argc, argv)) {
        return 2;
    }
    const render_host_image_t image = render_host_image();
    const uint32_t crc = crc32_update(0, image.bgr, image.stride * (size_t)image.height);
    const tune_entry_t* cull = tune_find(tune_shared(), "render.cull");
    printf("TUNE %s %d\n", cull->name, (int)*cull->value);
    const bool closed = render_host_close();
    status = stream_status();
    printf("RESULT %d %d %08x\n", status.checks_same, status.checks_differ, crc);
    stream_forget();
    return closed ? 0 : 1;
}
