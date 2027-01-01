/* live_wire: parses bounded lines without copying the base64 body. */
#include "apps/scene_viewer/live_wire.h"

#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    const char* text;
    size_t length;
} word_t;

static word_t
take(const char** rest) {
    const char* text = *rest;
    const size_t length = strcspn(text, " ");
    const char* end = text + length;
    *rest = *end == ' ' ? end + 1 : end;
    return (word_t){text, length};
}

static bool
is(word_t word, const char* value) {
    return strlen(value) == word.length && memcmp(word.text, value, word.length) == 0;
}

static bool
unsigned_word(word_t word, uint32_t* out) {
    if (word.length == 0) {
        return false;
    }
    uint32_t value = 0;
    for (size_t i = 0; i < word.length; i++) {
        const unsigned digit = (unsigned)(word.text[i] - '0');
        if (digit > 9U || value > (UINT32_MAX - digit) / 10U) {
            return false;
        }
        value = (value * 10U) + digit;
    }
    *out = value;
    return true;
}

static int
hex(char c) {
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    const int lower = c | 0x20;
    return lower >= 'a' && lower <= 'f' ? lower - 'a' + 10 : -1;
}

static int
hex_byte(const char* text) {
    const int hi = hex(text[0]);
    const int lo = hex(text[1]);
    return (hi | lo) < 0 ? -1 : (hi << 4) | lo;
}

static bool
hex_bytes(word_t word, uint8_t* out, size_t count) {
    if (word.length != 2U * count) {
        return false;
    }
    for (size_t i = 0; i < count; i++) {
        const int byte = hex_byte(word.text + (2U * i));
        if (byte < 0) {
            return false;
        }
        out[i] = (uint8_t)byte;
    }
    return true;
}

static bool
plain(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || strchr("._~-", (int)c) != NULL;
}

static bool
name(word_t word, char* out, size_t capacity, bool optional) {
    if (word.length == 0 || is(word, "-")) {
        out[0] = '\0';
        return optional && word.length != 0;
    }
    size_t bytes = 0;
    for (size_t i = 0; i < word.length; i++) {
        int c = (unsigned char)word.text[i];
        if (c == '%' && word.length - i >= 3U) {
            c = hex_byte(word.text + i + 1);
            i += 2U;
        } else if (!plain((unsigned char)c)) {
            return false;
        }
        if (c <= 0 || bytes + 1U >= capacity) {
            return false;
        }
        out[bytes++] = (char)c;
    }
    out[bytes] = '\0';
    return true;
}

static bool
scalar(word_t word, float* out) {
    if (word.length == 0 || strspn(word.text, "0123456789+-.eE") != word.length) {
        return false;
    }
    char* end;
    errno = 0;
    const float value = strtof(word.text, &end);
    if (end != word.text + word.length || !isfinite(value) || errno == ERANGE) {
        return false;
    }
    *out = value;
    return true;
}

static bool
pose(const char** rest, transformf_t* out, bool scale) {
    float v[] = {0, 0, 0, 0, 0, 0, 1, 1, 1, 1};
    const size_t fields = scale ? 10U : 7U;
    for (size_t i = 0; i < fields; i++) {
        if (!scalar(take(rest), &v[i])) {
            return false;
        }
    }
    *out = (transformf_t){
        .position = {v[0], v[1], v[2]}, .rotation = {v[3], v[4], v[5], v[6]}, .scale = {v[7], v[8], v[9]}};
    return true;
}

static bool
projection(const char** rest, live_edit_t* edit) {
    edit->has_projection = true;
    return scalar(take(rest), &edit->half_fov) && scalar(take(rest), &edit->near_z);
}

static bool
edit_field(const char** rest, live_edit_t* edit) {
    const word_t field = take(rest);
    if (is(field, "VIEW")) {
        edit->field = LIVE_VIEW;
        return pose(rest, &edit->pose, false) && projection(rest, edit);
    }
    if (!name(take(rest), edit->name, sizeof edit->name, false)) {
        return false;
    }
    if (is(field, "TRANSFORM")) {
        edit->field = LIVE_TRANSFORM;
        return pose(rest, &edit->pose, true);
    }
    if (is(field, "CAMERA")) {
        edit->field = LIVE_CAMERA;
        return **rest == '\0' || projection(rest, edit);
    }
    if (is(field, "ENABLED")) {
        edit->field = LIVE_ENABLED;
        const word_t value = take(rest);
        edit->enabled = is(value, "1");
        return edit->enabled || is(value, "0");
    }
    return false;
}

static bool
open_args(const char** rest, live_request_t* request) {
    live_open_t* open = &request->open;
    const size_t size = request->op == LIVE_OP_OPEN ? sizeof open->scene : ASSET_NAME_MAX;
    open->id = request->id;
    return name(take(rest), open->scene, size, false) && name(take(rest), open->camera, sizeof open->camera, true);
}

static bool
block_args(const char** rest, live_request_t* request) {
    uint8_t crc[sizeof(uint32_t)];
    if (!unsigned_word(take(rest), &request->block.offset) || !hex_bytes(take(rest), crc, sizeof crc)) {
        return false;
    }
    request->block.crc = ((uint32_t)crc[0] << 24) | ((uint32_t)crc[1] << 16) | ((uint32_t)crc[2] << 8) | crc[3];
    const word_t word = take(rest);
    request->block.text = word.text;
    request->block.length = word.length;
    return true;
}

static bool
request_args(const char** rest, live_request_t* request) {
    switch (request->op) {
        case LIVE_OP_STATUS: return true;
        case LIVE_OP_OPEN:
        case LIVE_OP_COMMIT: return open_args(rest, request);
        case LIVE_OP_BEGIN:
            return unsigned_word(take(rest), &request->offer.apak) && unsigned_word(take(rest), &request->offer.scne)
                   && unsigned_word(take(rest), &request->offer.bytes)
                   && hex_bytes(take(rest), request->offer.digest, LIVE_SCENE_DIGEST_BYTES);
        case LIVE_OP_BLOCK: return block_args(rest, request);
        case LIVE_OP_SET:
            request->edit.generation = request->id;
            if (!unsigned_word(take(rest), &request->edit.seq) || request->edit.seq == 0) {
                request->id = 0;
                return false;
            }
            request->id = request->edit.seq;
            return edit_field(rest, &request->edit);
        case LIVE_OP_CHECK:
        case LIVE_OP_ABORT: return true;
    }
    return false;
}

bool
live_wire_request(const char* args, live_request_t* request) {
    static const char* const operation[] = {
        [LIVE_OP_STATUS] = "STATUS", /* magic: subcommand scoped to LIVE */
        [LIVE_OP_BEGIN] = "BEGIN",   /* magic: subcommand scoped to LIVE */
        [LIVE_OP_BLOCK] = "BLOCK",   /* magic: subcommand scoped to LIVE */
        [LIVE_OP_CHECK] = "CHECK",   /* magic: subcommand scoped to LIVE */
        [LIVE_OP_OPEN] = "OPEN",     [LIVE_OP_COMMIT] = "COMMIT", [LIVE_OP_ABORT] = "ABORT", [LIVE_OP_SET] = "SET",
    };
    *request = (live_request_t){0};
    const word_t word = take(&args);
    for (size_t i = 0; i < sizeof operation / sizeof *operation; i++) {
        if (is(word, operation[i])) {
            request->op = (live_operation_t)i;
            const bool id = i == LIVE_OP_STATUS || (unsigned_word(take(&args), &request->id) && request->id != 0);
            return id && request_args(&args, request) && *args == '\0' && args[-1] != ' ';
        }
    }
    return false;
}

static void
wire_name(char* out, size_t capacity, const char* name) {
    static const char HEX[] = "0123456789ABCDEF";
    if (name == NULL || *name == '\0') {
        (void)snprintf(out, capacity, "-");
        return;
    }
    const bool lone_dash = strcmp(name, "-") == 0;
    size_t at = 0;
    for (; *name != '\0' && at + 3U < capacity; name++) {
        const unsigned char c = (unsigned char)*name;
        if (!lone_dash && plain(c)) {
            out[at++] = (char)c;
        } else {
            out[at++] = '%';
            out[at++] = HEX[c >> 4];
            out[at++] = HEX[c & 15U];
        }
    }
    out[at] = '\0';
}

void
live_wire_refusal(char* out, size_t capacity, uint32_t id, live_status_t status, const char* name) {
    static const char* const reason[] = {[LIVE_SYNTAX] = "SYNTAX",
                                         [LIVE_VERSION] = "VERSION", /* magic: reason scoped to LIVE_REFUSED */
                                         [LIVE_NOT_VIEWING] = "NOT_VIEWING",
                                         [LIVE_BUSY] = "BUSY",
                                         [LIVE_SIZE] = "SIZE",
                                         [LIVE_MEMORY] = "MEMORY",
                                         [LIVE_TRANSACTION] = "TRANSACTION",
                                         [LIVE_STATE] = "STATE", /* magic: reason scoped to LIVE_REFUSED */
                                         [LIVE_OFFSET] = "OFFSET",
                                         [LIVE_BLOCK] = "BLOCK", /* magic: reason scoped to LIVE_REFUSED */
                                         [LIVE_CRC] = "CRC",
                                         [LIVE_INCOMPLETE] = "INCOMPLETE",
                                         [LIVE_DIGEST] = "DIGEST",
                                         [LIVE_PACK] = "PACK",
                                         [LIVE_TIMEOUT] = "TIMEOUT",
                                         [LIVE_LOAD] = "LOAD",
                                         [LIVE_NO_CAMERA] = "NO_CAMERA",
                                         [LIVE_GENERATION] = "GENERATION",
                                         [LIVE_NO_ENTITY] = "NO_ENTITY",
                                         [LIVE_DRIVEN] = "DRIVEN",
                                         [LIVE_VALUE] = "VALUE"}; /* magic: reason scoped to LIVE_REFUSED */
    const int head = snprintf(out, capacity, "LIVE_REFUSED %" PRIu32 " %s ", id, reason[status]);
    if (head > 0 && (size_t)head < capacity) {
        wire_name(out + head, capacity - (size_t)head, name);
    }
}
