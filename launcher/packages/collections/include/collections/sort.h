/* sort: stable insertion sort for small arrays and stable LSD radix sort for integer keys. */
#pragma once

#include <assert.h>
#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* NAME_insert(items, count, item) puts item into the sorted items[0..count), after any equal to it, so items needs
 * room for count + 1; NAME_sort(items, count) sorts in place. BEFORE(a, b) is true when a must go before b. */
#define SORT_DEFINE_INSERTION(NAME, T, BEFORE)                                                                         \
    static inline void NAME##_insert(T* items, size_t count, T item) {                                                 \
        size_t at = count;                                                                                             \
        while (at > 0 && BEFORE(item, items[at - 1])) {                                                                \
            items[at] = items[at - 1];                                                                                 \
            at--;                                                                                                      \
        }                                                                                                              \
        items[at] = item;                                                                                              \
    }                                                                                                                  \
    static inline void NAME##_sort(T* items, size_t count) {                                                           \
        for (size_t i = 1; i < count; i++) {                                                                           \
            NAME##_insert(items, i, items[i]);                                                                         \
        }                                                                                                              \
    }

/* NAME_radix sorts by the unsigned integer field KEY, using count scratch elements
 * and UINT8_MAX + 1 buckets. Equal keys retain their input order. */
#define SORT_DEFINE_RADIX(NAME, T, KEY)                                                                                \
    static inline void NAME##_radix(T* items, size_t count, T* scratch, size_t* buckets) {                             \
        if (count < 2) {                                                                                               \
            return;                                                                                                    \
        }                                                                                                              \
        T* src = items;                                                                                                \
        T* dst = scratch;                                                                                              \
        for (size_t pass = 0; pass < sizeof(items->KEY); pass++) {                                                     \
            const size_t shift = pass * CHAR_BIT;                                                                      \
            memset(buckets, 0, (UINT8_MAX + 1) * sizeof(*buckets));                                                    \
            for (size_t i = 0; i < count; i++) {                                                                       \
                buckets[(src[i].KEY >> shift) & UINT8_MAX]++;                                                          \
            }                                                                                                          \
            if (buckets[(src[0].KEY >> shift) & UINT8_MAX] == count) {                                                 \
                continue;                                                                                              \
            }                                                                                                          \
            size_t start = 0;                                                                                          \
            for (size_t i = 0; i <= UINT8_MAX; i++) {                                                                  \
                const size_t n = buckets[i];                                                                           \
                buckets[i] = start;                                                                                    \
                start += n;                                                                                            \
            }                                                                                                          \
            for (size_t i = 0; i < count; i++) {                                                                       \
                dst[buckets[(src[i].KEY >> shift) & UINT8_MAX]++] = src[i];                                            \
            }                                                                                                          \
            T* swap = src;                                                                                             \
            src = dst;                                                                                                 \
            dst = swap;                                                                                                \
        }                                                                                                              \
        if (src != items) {                                                                                            \
            memcpy(items, src, count * sizeof(*items));                                                                \
        }                                                                                                              \
    }

/* Negative when a goes before b, positive when after, zero when either order will do: qsort's contract. */
typedef int (*sort_compare_t)(const void* a, const void* b);

/* The largest element sort_insertion moves, held on the stack while it moves. */
#define SORT_ELEMENT_MAX 32

static inline void
sort_insertion(void* base, size_t count, size_t size, sort_compare_t compare) {
    assert(size <= SORT_ELEMENT_MAX);
    uint8_t* const bytes = base;
    uint8_t moving[SORT_ELEMENT_MAX];
    for (size_t i = 1; i < count; i++) {
        memcpy(moving, bytes + (i * size), size);
        size_t at = i;
        while (at > 0 && compare(bytes + ((at - 1) * size), moving) > 0) {
            memmove(bytes + (at * size), bytes + ((at - 1) * size), size);
            at--;
        }
        memcpy(bytes + (at * size), moving, size);
    }
}
