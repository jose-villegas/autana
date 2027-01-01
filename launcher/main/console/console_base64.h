/* console_base64: independent RFC 4648 chunks with padding and no terminator, for binary streams over the console. */
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

static inline int32_t
console_base64_encoded_len(int32_t len) {
    return ((len + 2) / 3) * 4;
}

static inline void
console_base64_encode(const uint8_t* in, int32_t len, char* out) {
    static const char table[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

    int32_t i = 0, o = 0;
    for (; i + 3 <= len; i += 3) {
        const uint32_t v = ((uint32_t)in[i] << 16) | ((uint32_t)in[i + 1] << 8) | in[i + 2];
        out[o++] = table[(v >> 18) & 0x3F];
        out[o++] = table[(v >> 12) & 0x3F];
        out[o++] = table[(v >> 6) & 0x3F];
        out[o++] = table[v & 0x3F];
    }

    const int32_t rem = len - i;
    if (rem == 1) {
        const uint32_t v = (uint32_t)in[i] << 16;
        out[o++] = table[(v >> 18) & 0x3F];
        out[o++] = table[(v >> 12) & 0x3F];
        out[o++] = '=';
        out[o++] = '=';
    } else if (rem == 2) {
        const uint32_t v = ((uint32_t)in[i] << 16) | ((uint32_t)in[i + 1] << 8);
        out[o++] = table[(v >> 18) & 0x3F];
        out[o++] = table[(v >> 12) & 0x3F];
        out[o++] = table[(v >> 6) & 0x3F];
        out[o++] = '=';
    }
}

static inline int
console_base64_digit(char c) {
    if (c >= 'A' && c <= 'Z') {
        return c - 'A';
    }
    if (c >= 'a' && c <= 'z') {
        return c - 'a' + 26;
    }
    if (c >= '0' && c <= '9') {
        return c - '0' + 52;
    }
    return c == '+' ? 62 : c == '/' ? 63 : -1;
}

static inline bool
console_base64_decode_group(const char* text, uint8_t* out, size_t count) {
    const int first = console_base64_digit(text[0]);
    const int second = console_base64_digit(text[1]);
    const int third = count > 1 ? console_base64_digit(text[2]) : 0;
    const int fourth = count > 2 ? console_base64_digit(text[3]) : 0;
    if ((first | second | third | fourth) < 0 || (count == 1 && (text[2] != '=' || (second & 15) != 0))
        || (count < 3 && (text[3] != '=' || (third & 3) != 0))) {
        return false;
    }
    out[0] = (uint8_t)((first << 2) | (second >> 4));
    if (count > 1) {
        out[1] = (uint8_t)((second << 4) | (third >> 2));
    }
    if (count > 2) {
        out[2] = (uint8_t)((third << 6) | fourth);
    }
    return true;
}

static inline bool
console_base64_decode(uint8_t* dest, size_t size, const char* text, size_t length) {
    if (length != ((size + 2U) / 3U) * 4U) {
        return false;
    }
    size_t left = size;
    while (left > 0) {
        const size_t group = left < 3U ? left : 3U;
        if (!console_base64_decode_group(text, dest, group)) {
            return false;
        }
        dest += group;
        text += 4;
        left -= group;
    }
    return true;
}
