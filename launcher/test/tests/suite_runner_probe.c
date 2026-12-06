/* Probes the suite registry and the RUNSUITE protocol in both build modes. */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "console/console_verbs.h"
#include "selftest/console_runsuite.h"
#include "testkit/suite.h"

#define HOST_REASON   "fixture uses host precision = reference input"
#define DEVICE_REASON "fixture exercises the device harness"
#define MAX_REASON    "0123456789ab0123456789ab0123456789ab0123456789ab0123456789ab0123456789ab0123456789ab0123456789ab"

static console_registry_t registry;
static bool report_nested;

console_registry_t*
console_shared(void) {
    return &registry;
}

#ifdef DEVICE_BUILD
static void
device_runner(void) {
    puts("DEVICE_RUNNER");
}
#else
static void
host_runner(void) {
    puts("HOST_RUNNER");
}

static void
suite_at_the_maximum_name_length_limit(void) {
    puts("MAX_RUNNER");
}
#endif

SUITE_HOST_ONLY(host_runner, HOST_REASON);
SUITE_DEVICE_ONLY(device_runner, DEVICE_REASON);
SUITE_HOST_ONLY_ON_REQUEST(suite_at_the_maximum_name_length_limit, MAX_REASON);

static void
inner_runner(void) {
    assert(strcmp(suites_current(), "inner_runner") == 0);
    assert(suites_test_runs("inner_item"));
    assert(!suites_test_runs("inner_unselected"));
}

SUITE_REGISTER_ON_REQUEST(inner_runner);

static void
outer_runner(void) {
    if (!report_nested) {
        return;
    }
    suite_run_t inner;
    assert(suites_test_runs("outer_before"));
    suites_run_request("inner_runner item,miss", &inner);
    assert(inner.found && !inner.refused && inner.selected == 1 && inner.unmatched == 1);
    assert(strcmp(suites_current(), "outer_runner") == 0);
    assert(!suites_test_runs("outer_excluded"));
    suites_run_request("inner_runner item,,miss", &inner);
    assert(inner.refused && inner.selected == 0 && inner.unmatched == 0);
    assert(strcmp(suites_current(), "outer_runner") == 0);
    assert(suites_test_runs("outer_after"));
}

SUITE_REGISTER(outer_runner);

static void
reply(const char* line) {
    puts(line);
}

int
main(int argc, char** argv) {
    assert(argc == 2);
    if (strcmp(argv[1], "nested") == 0) {
        report_nested = true;
        suite_run_t outer;
        suites_run_request("outer_runner before,after,absent", &outer);
        assert(suites_current() == NULL);
        assert(outer.found && !outer.refused && outer.selected == 2 && outer.unmatched == 1);
        suites_print_run(&outer);
    } else if (strcmp(argv[1], "all") == 0) {
        suites_run_all();
    } else if (strcmp(argv[1], "registry") == 0) {
        assert(suites_run(false) == 0);
    } else if (strcmp(argv[1], "on_request") == 0) {
        /* This registry path has no current selection. Avoid the nested fixture. */
        suite_run_t inner;
        suites_run_request("suite_at_the_maximum_name_length_limit", &inner);
        assert(inner.found && inner.skipped && inner.selected == 0);
        suites_print_run(&inner);
    } else if (strcmp(argv[1], "request") == 0) {
        suite_run_t run;
#ifdef DEVICE_BUILD
        suites_run_request("host_runner", &run);
#else
        suites_run_request("device_runner", &run);
#endif
        assert(run.found && run.skipped && run.selected == 0 && run.unmatched == 0);
        suites_print_run(&run);
    } else if (strcmp(argv[1], "listing") == 0) {
        assert(registry.first != NULL && strcmp(registry.first->name, "runsuite") == 0);
        registry.first->handle("?", reply);
    } else {
        assert(false);
    }
    return 0;
}
