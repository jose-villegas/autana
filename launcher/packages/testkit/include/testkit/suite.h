/* suite: self-registering test entry points for a caller-owned runner. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>

/* The longest suite name a RUNSUITE request can carry; a longer one is refused at compile time. */
#define SUITE_NAME_MAX        38
#define SUITE_SKIP_REASON_MAX 96

typedef void (*suite_fn)(void);

typedef struct suite_entry {
    const char* name;

    union {
        suite_fn fn;
        const char* skip_reason;
    };

    bool on_request;
    bool skipped;
#ifndef ESP_PLATFORM
    struct suite_entry* next;
#endif
} suite_entry_t;

int suites_run(bool on_request);
/* Runners must fail on dropped suites: a boot log alone can hide tests that never ran. */
int suites_dropped(void);
/* Engine metadata shares the registration failure count. */
void suites_record_drop(void);

/* Keep the test stack for the suite body and the Unity harness. */
static inline __attribute__((always_inline)) void
suite_run_entry(const suite_entry_t* entry) {
    if (entry->skipped) {
        printf("SUITE_SKIP name=%s reason=%s\n", entry->name, entry->skip_reason);
    } else {
        entry->fn();
    }
}

#ifdef ESP_PLATFORM
extern const suite_entry_t _testkit_suites_start[], _testkit_suites_end[];
#define SUITES_EMPTY()     (&_testkit_suites_start[0] == &_testkit_suites_end[0])
#define SUITES_FOREACH(it) for (const suite_entry_t* it = _testkit_suites_start; it != _testkit_suites_end; ++it)
#define SUITE_STORE(runner, ...)                                                                                       \
    static const suite_entry_t runner##_entry __attribute__((used, section(".testkit_suite." #runner))) = {__VA_ARGS__};
#else
extern suite_entry_t* suite_head;
void suite_link(suite_entry_t* entry);
#define SUITES_EMPTY()     (suite_head == NULL)
#define SUITES_FOREACH(it) for (const suite_entry_t* it = suite_head; it != NULL; it = it->next)
#define SUITE_STORE(runner, ...)                                                                                       \
    static suite_entry_t runner##_entry = {__VA_ARGS__};                                                               \
    __attribute__((constructor)) static void runner##_register(void) { suite_link(&runner##_entry); }
#endif

#define SUITE_ENTRY(runner, ...)                                                                                       \
    _Static_assert(sizeof #runner <= SUITE_NAME_MAX + 1, #runner " is over SUITE_NAME_MAX");                           \
    SUITE_STORE(runner, .name = #runner, __VA_ARGS__)

/* SUITE_REGISTER_ON_REQUEST suites run only when the caller explicitly selects them. */
#define SUITE_REGISTER(runner)            SUITE_ENTRY(runner, .fn = runner)
#define SUITE_REGISTER_ON_REQUEST(runner) SUITE_ENTRY(runner, .fn = runner, .on_request = true)

#define SUITE_SKIP_ENTRY(runner, reason, requested)                                                                    \
    SUITE_ENTRY(runner, .skip_reason = reason, .skipped = true, .on_request = requested)

#if defined(DEVICE_BUILD) || defined(ESP_PLATFORM)
#define SUITE_HOST_ENTRY(runner, reason)           SUITE_SKIP_ENTRY(runner, reason, false)
#define SUITE_HOST_REQUEST_ENTRY(runner, reason)   SUITE_SKIP_ENTRY(runner, reason, true)
#define SUITE_DEVICE_ENTRY(runner, reason)         SUITE_REGISTER(runner)
#define SUITE_DEVICE_REQUEST_ENTRY(runner, reason) SUITE_REGISTER_ON_REQUEST(runner)
#else
#define SUITE_HOST_ENTRY(runner, reason)           SUITE_REGISTER(runner)
#define SUITE_HOST_REQUEST_ENTRY(runner, reason)   SUITE_REGISTER_ON_REQUEST(runner)
#define SUITE_DEVICE_ENTRY(runner, reason)         SUITE_SKIP_ENTRY(runner, reason, false)
#define SUITE_DEVICE_REQUEST_ENTRY(runner, reason) SUITE_SKIP_ENTRY(runner, reason, true)
#endif

#define SUITE_CHECK_REASON(reason)                                                                                     \
    _Static_assert(sizeof("" reason) > 1 && sizeof(reason) <= SUITE_SKIP_REASON_MAX + 1, "invalid suite skip reason")

#define SUITE_HOST_ONLY(runner, reason)                                                                                \
    SUITE_CHECK_REASON(reason);                                                                                        \
    SUITE_HOST_ENTRY(runner, reason)

#define SUITE_DEVICE_ONLY(runner, reason)                                                                              \
    SUITE_CHECK_REASON(reason);                                                                                        \
    SUITE_DEVICE_ENTRY(runner, reason)

#define SUITE_DEVICE_ONLY_ON_REQUEST(runner, reason)                                                                   \
    SUITE_CHECK_REASON(reason);                                                                                        \
    SUITE_DEVICE_REQUEST_ENTRY(runner, reason)

#define SUITE_HOST_ONLY_ON_REQUEST(runner, reason)                                                                     \
    SUITE_CHECK_REASON(reason);                                                                                        \
    SUITE_HOST_REQUEST_ENTRY(runner, reason)
