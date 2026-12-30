/* registry: shared suite registration and name-ordered access. */
#include "testkit/suite.h"

#include <string.h>

static int dropped;

#ifndef ESP_PLATFORM
suite_entry_t* suite_head;

void
suite_link(suite_entry_t* entry) {
    suite_entry_t** at = &suite_head;
    while (*at != NULL && strcmp((*at)->name, entry->name) <= 0) {
        at = &(*at)->next;
    }
    entry->next = *at;
    *at = entry;
}
#endif

void
suites_record_drop(void) {
    dropped++;
}

int
suites_dropped(void) {
    return dropped;
}

int
suites_run(bool on_request) {
    SUITES_FOREACH(suite) {
        if (suite->on_request == on_request) {
            suite_run_entry(suite);
        }
    }
    return suites_dropped() + SUITES_EMPTY();
}
