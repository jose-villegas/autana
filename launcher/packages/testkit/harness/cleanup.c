/* Deferred cleanups registered by test fixtures. */
#include "testkit/cleanup.h"

#include <setjmp.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "unity.h"

static void (*cleanups[TEST_CLEANUP_MAX])(void);
static size_t cleanup_count;
static char deferred[TEST_DEFERRED_FAILURE_MAX];

typedef union test_allocation test_allocation_t;

union test_allocation {
    max_align_t alignment;
    test_allocation_t* next;
};

static test_allocation_t* allocations;

void*
suite_test_calloc(size_t count, size_t size) {
    TEST_ASSERT_TRUE(size == 0 || count <= (SIZE_MAX - sizeof(test_allocation_t)) / size);
    test_allocation_t* allocation = calloc(1, sizeof(*allocation) + (count * size));
    TEST_ASSERT_NOT_NULL(allocation);
    allocation->next = allocations;
    allocations = allocation;
    return allocation + 1;
}

#define DEFERRED_SEPARATOR ", "

void
suite_add_test_cleanup(void (*cleanup)(void)) {
    for (size_t i = 0; i < cleanup_count; i++) {
        if (cleanups[i] == cleanup) {
            return;
        }
    }
    TEST_ASSERT_TRUE_MESSAGE(cleanup_count < TEST_CLEANUP_MAX, "too many test cleanups: raise TEST_CLEANUP_MAX");
    cleanups[cleanup_count++] = cleanup;
}

void
suite_set_test_cleanup(void (*cleanup)(void)) {
    suite_clear_test_cleanup();
    suite_add_test_cleanup(cleanup);
}

void
suite_clear_test_cleanup(void) {
    cleanup_count = 0;
}

void
suite_fail_after_test(const char* message) {
    const size_t used = strlen(deferred);
    (void)snprintf(deferred + used, sizeof deferred - used, "%s%s", used == 0 ? "" : DEFERRED_SEPARATOR, message);
}

const char*
suite_take_deferred_failure(void) {
    static char taken[TEST_DEFERRED_FAILURE_MAX];
    if (deferred[0] == '\0') {
        return NULL;
    }
    memcpy(taken, deferred, sizeof taken);
    deferred[0] = '\0';
    return taken;
}

void
suite_run_test_cleanup(void) {
    /* Each is dropped before it runs, so one that fails its own assertion
     * runs once. The rest still run; the failure is raised once they have. */
    jmp_buf outer;
    memcpy(outer, Unity.AbortFrame, sizeof outer);
    volatile bool failed = false;
    /* Unity aborts on any equality assertion in a test already failed or
     * ignored, so each starts as in a clean one. */
    volatile bool test_failed = Unity.CurrentTestFailed != 0;
    const bool test_ignored = Unity.CurrentTestIgnored != 0;
    while (cleanup_count > 0) {
        void (*const cleanup)(void) = cleanups[--cleanup_count];
        Unity.CurrentTestFailed = 0;
        Unity.CurrentTestIgnored = 0;
        if (TEST_PROTECT()) {
            cleanup();
        } else {
            failed = true;
        }
        test_failed = test_failed || Unity.CurrentTestFailed != 0;
    }
    Unity.CurrentTestFailed = test_failed;
    Unity.CurrentTestIgnored = test_ignored;
    while (allocations != NULL) {
        test_allocation_t* allocation = allocations;
        allocations = allocation->next;
        free(allocation);
    }
    memcpy(Unity.AbortFrame, outer, sizeof outer);
    const char* const deferred_failure = suite_take_deferred_failure();
    if (deferred_failure != NULL) {
        TEST_FAIL_MESSAGE(deferred_failure);
    }
    if (failed) {
        TEST_ABORT();
    }
}
