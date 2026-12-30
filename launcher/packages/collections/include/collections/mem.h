/* mem: aligned slices of caller-owned storage. */
#pragma once

#include <assert.h>
#include <stdalign.h>
#include <stddef.h>
#include <stdint.h>

/* Alignment is a nonzero power of two; the resulting end must fit size_t. */
static inline size_t
mem_align_up(size_t bytes, size_t align) {
    assert(align != 0 && (align & (align - 1)) == 0);
    assert(bytes <= SIZE_MAX - (align - 1));
    return (bytes + align - 1) & ~(align - 1);
}

static inline size_t
mem_carve(size_t* end, size_t bytes, size_t align) {
    const size_t at = mem_align_up(*end, align);
    assert(bytes <= SIZE_MAX - at);
    *end = at + bytes;
    return at;
}

#define MEM_CARVE_ARRAY(end, type, count) mem_carve((end), sizeof(type) * (size_t)(count), alignof(type))
