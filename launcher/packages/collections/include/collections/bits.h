/* bits: one flag per index in caller-owned bytes or 32-bit words, bit 0 first; inline so an index folds into its caller. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define BITS8_BYTES(count)  (((size_t)(count) + 7U) / 8U)
/* The bits one uint32_t word holds. */
#define BITS32_WORD_BITS    32
#define BITS32_WORDS(count) (((size_t)(count) + BITS32_WORD_BITS - 1U) / BITS32_WORD_BITS)

static inline bool
bits8_get(const uint8_t* bits, size_t index) {
    return ((bits[index >> 3] >> (index & 7U)) & 1U) != 0U;
}

static inline void
bits8_set(uint8_t* bits, size_t index) {
    bits[index >> 3] |= (uint8_t)(1U << (index & 7U));
}

#define BITS32_MASK(index) (UINT32_C(1) << ((size_t)(index) % BITS32_WORD_BITS))

/* The same two forms as macros, for a caller whose words are a named array: a
 * store through the functions' pointer can keep the base live across a hot
 * loop and cost the caller registers. Each argument is read more than once. */
#define BITS32_GET(words, index)                                                                                       \
    ((((words)[(size_t)(index) / BITS32_WORD_BITS] >> ((size_t)(index) % BITS32_WORD_BITS)) & 1U) != 0U)
#define BITS32_SET(words, index) ((words)[(size_t)(index) / BITS32_WORD_BITS] |= BITS32_MASK(index))

/* `count` set bits from bit `first` up, in one word; count may be the whole
 * word. */
static inline uint32_t
bits32_run(unsigned first, unsigned count) {
    const uint32_t ones = count >= BITS32_WORD_BITS ? UINT32_MAX : (UINT32_C(1) << count) - 1U;
    return ones << first;
}

static inline bool
bits32_any(const uint32_t* bits, int words) {
    for (int w = 0; w < words; w++) {
        if (bits[w] != 0) {
            return true;
        }
    }
    return false;
}

static inline bool
bits32_get(const uint32_t* bits, size_t index) {
    return BITS32_GET(bits, index);
}

static inline void
bits32_set(uint32_t* bits, size_t index) {
    BITS32_SET(bits, index);
}

static inline bool
bits32_put(uint32_t* bits, size_t index, bool on) {
    const size_t word = index / BITS32_WORD_BITS;
    const uint32_t bit = BITS32_MASK(index);
    const uint32_t before = bits[word];
    bits[word] = on ? before | bit : before & ~bit;
    return bits[word] != before;
}
