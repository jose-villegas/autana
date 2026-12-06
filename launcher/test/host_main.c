/*
 * Host runner: the fast loop.
 *
 * Builds and runs in well under a second, which is what makes
 * red-green-refactor practical. It runs only the portable suites; the
 * hardware-dependent ones live in the firmware and run on the device.
 *
 * The same suite sources are compiled into the firmware's self-test, so a
 * green run here is the same set of assertions the board will make.
 */

#include <signal.h>
#include <stdio.h>
#include <string.h>

#include "app/app_arena.h"
#include "core/app_heap.h"
#include "heap_arena.h"
#include "pack_reads.h"
#include "render/record/frame_record.h"
#include "scene/scene_shell.h"
#include "shell/ui/ui_launcher.h"
#include "shell/ui/ui_ridge.h"
#include "suites.h"
#include "unity.h"

/* Unity requires these once per binary. The runner owns the memory audit. */
static size_t heap_blocks_before;
static size_t heap_bytes_before;
static size_t app_blocks_before;

void
setUp(void) {
    heap_arena_snapshot(&heap_blocks_before, &heap_bytes_before);
    app_blocks_before = app_heap_blocks();
}

void
tearDown(void) {
    suite_run_test_cleanup();

    TEST_ASSERT_EQUAL_size_t_MESSAGE(app_blocks_before, app_heap_blocks(), "test leaked app heap blocks");
    size_t heap_blocks_after;
    size_t heap_bytes_after;
    heap_arena_snapshot(&heap_blocks_after, &heap_bytes_after);
    if (heap_blocks_after != heap_blocks_before) {
        char message[128];
        (void)snprintf(message, sizeof(message), "test changed arena blocks %zu -> %zu (%zu -> %zu bytes)",
                       heap_blocks_before, heap_blocks_after, heap_bytes_before, heap_bytes_after);
        TEST_FAIL_MESSAGE(message);
    }
}

/* `host_tests --run "<suite> [patterns]"` (repeatable) is a RUNSUITE as the
 * board takes it, for the tooling tests that read its output. */
static int
run_requests(int argc, char** argv) {
    int skipped = 0;
    for (int i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], "--run") == 0) {
            suite_run_t run;
            suites_run_request(argv[i + 1], &run);
            suites_print_run(&run);
            skipped += run.skipped;
        }
    }
    return skipped;
}

/* A test that corrupts the heap, trips an assert or reads an unmapped page
 * ends the process, and Unity's buffered results go with it. Name the test that
 * was running as a failure, in Unity's own format, so the break is red by name
 * rather than a silent crash. */
static void
name_the_test_that_died(int signal_number) {
    (void)fflush(stdout);
    (void)printf(
        "%s:%u:%s:FAIL: the process died on signal %d (a sanitizer trap, assert, heap error or unmapped read)\n",
        Unity.TestFile == NULL ? "?" : Unity.TestFile, (unsigned)Unity.CurrentTestLineNumber,
        Unity.CurrentTestName == NULL ? "?" : Unity.CurrentTestName, signal_number);
    (void)fflush(stdout);
    (void)signal(signal_number, SIG_DFL);
    (void)raise(signal_number);
}

int
main(int argc, char** argv) {
    (void)signal(SIGABRT, name_the_test_that_died);
    (void)signal(SIGSEGV, name_the_test_that_died);
    (void)signal(SIGILL, name_the_test_that_died);
#ifdef SIGBUS
    (void)signal(SIGBUS, name_the_test_that_died);
#endif
    /* The engine pack, as the shell loads it before any app: kept for the
     * run, so no suite reads it first and none names it. The app region
     * first, as boot takes it. */
    if (!app_arena_init()) {
        (void)printf("FAIL: the app region did not fit the modeled PSRAM heap\n");
        return 1;
    }
    app_arena_enter();
    ui_launcher_init();
    ui_ridge_load();
    if (!scene_world_init()) {
        (void)printf("FAIL: the entity table did not fit the modeled PSRAM heap\n");
        return 1;
    }
    if (!frame_record_take_notes()) {
        (void)printf("FAIL: the frame record notes did not fit the modeled PSRAM heap\n");
        return 1;
    }
    pack_reads_begin();
    UNITY_BEGIN();

    int failures = 0;
    if (argc > 1) {
        failures = run_requests(argc, argv);
    } else {
        suites_run_all();
    }

    failures += UNITY_END();

    /* A suite that did not fit is a test that did not run, so this run must
     * not come back green having quietly checked less than the whole set. */
    if (suites_dropped() > 0) {
        printf("FAIL: %d registration(s) dropped; the SUITE OVERFLOW lines name them\n", suites_dropped());
        failures += suites_dropped();
    }
    /* Only a full run skips the suites of a pack waiting on the lock. A read
     * no SUITE_READS names fails the run, so the skip cannot miss a suite. */
    if (argc <= 1) {
        suites_print_waiting();
    }
    failures += pack_reads_undeclared();
    return failures;
}
