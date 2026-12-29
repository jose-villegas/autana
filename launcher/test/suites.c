/* suites: engine selection, filters and asset-pack requirements. */
#include "suites.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static suite_reads_t* reads;
static const char* waiting[SUITE_WAITING_MAX];

static int waiting_count;
static const char* current;

void
suite_reads_link(suite_reads_t* entry) {
    entry->next = reads;
    reads = entry;
}

static bool
suite_reads_pack(const char* name, const char* pack) {
    for (const suite_reads_t* entry = reads; name != NULL && entry != NULL; entry = entry->next) {
        if (strcmp(entry->name, name) != 0) {
            continue;
        }
        for (const char* const* p = entry->packs; *p != NULL; p++) {
            if (strcmp(*p, pack) == 0) {
                return true;
            }
        }
    }
    return false;
}

bool
suites_current_reads(const char* pack) {
    return suite_reads_pack(current, pack);
}

const char*
suites_current(void) {
    return current;
}

void
suites_wait_on(const char* pack) {
    if (waiting_count >= SUITE_WAITING_MAX) {
        suites_record_drop();
        printf("SUITE OVERFLOW: pack '%s' waits, past SUITE_WAITING_MAX %d\n", pack, SUITE_WAITING_MAX);
        return;
    }
    waiting[waiting_count++] = pack;
}

static bool
suite_waits(const char* name) {
    for (int i = 0; i < waiting_count; i++) {
        if (suite_reads_pack(name, waiting[i])) {
            return true;
        }
    }
    return false;
}

void
suites_print_waiting(void) {
    if (waiting_count == 0) {
        return;
    }
    printf("waiting on lock:");
    for (int i = 0; i < waiting_count; i++) {
        printf(" %s", waiting[i]);
    }
    printf(" (skipped suites:");
    int skipped = 0;
    for (size_t i = 0; i < suites_count(); i++) {
        const suite_entry_t* suite = suites_at(i);
        if (!suite->on_request && suite_waits(suite->name)) {
            printf(" %s", suite->name);
            skipped++;
        }
    }
    printf("%s)\n", skipped == 0 ? " none" : "");
}

void
suites_each(suite_each_fn each, void* context) {
    for (size_t i = 0; i < suites_count(); i++) {
        const suite_entry_t* suite = suites_at(i);
        each(suite, context);
    }
}

void
suites_run_all(void) {
    for (size_t i = 0; i < suites_count(); i++) {
        const suite_entry_t* suite = suites_at(i);
        if (suite->on_request) {
            continue;
        }
        if (suite->skipped) {
            suite_run_entry(suite);
        } else if (!suite_waits(suite->name)) {
            current = suite->name;
            suite_run_entry(suite);
#ifdef DEVICE_BUILD
            printf("SUITE_DONE name=%s\n", suite->name);
#endif
            current = NULL;
        }
    }
}

typedef struct {
    uint8_t length;
    bool matched;
} suite_filter_pattern_t;

_Static_assert(SUITE_FILTER_LEN - 1 <= UINT8_MAX, "a filter pattern length fits in one byte");
_Static_assert(SUITE_FILTER_MAX <= UINT8_MAX, "the filter pattern count fits in one byte");

typedef struct {
    /* The request outlives the run, including any nested selections. */
    const char* list;
    int selected_count;
    suite_filter_pattern_t patterns[SUITE_FILTER_MAX];
    uint8_t pattern_count;
    /* share=K/N: the tests reached whose index counts K - 1 modulo N. */
    int share_index;
    int share_count;
    int reached;
    bool report;
} suite_selection_t;

static suite_selection_t* selection;

/* Splits "a,b,c" into patterns. A refusal prints the offender, so the host
 * can tell a refused filter from one that matched nothing. */
static bool
parse_patterns(suite_selection_t* state, const char* list) {
    while (*list != '\0') {
        const char* comma = strchr(list, ',');
        const size_t length = comma != NULL ? (size_t)(comma - list) : strlen(list);
        if (length == 0 || length >= SUITE_FILTER_LEN || state->pattern_count >= SUITE_FILTER_MAX) {
            if (state->report) {
                printf("SUITE_FILTER_REFUSED pattern=%.*s\n",
                       (int)(length < SUITE_FILTER_LEN ? length : SUITE_FILTER_LEN), list);
            }
            return false;
        }
        state->patterns[state->pattern_count++].length = (uint8_t)length;
        list += length + (comma != NULL ? 1 : 0);
    }
    return true;
}

/* Reads the "K/N" after "share=" into a zero-based index and a count. Other
 * text, or K outside 1..N, is refused as a bad pattern is. */
static bool
parse_share(suite_selection_t* state, const char* text) {
    char* slash;
    char* end;
    const long index = strtol(text, &slash, 10);
    const long count = *slash == '/' ? strtol(slash + 1, &end, 10) : 0;
    if (slash == text || count == 0 || end == slash + 1 || *end != '\0' || index < 1 || index > count
        || count > SUITE_SHARE_MAX) {
        if (state->report) {
            printf("SUITE_FILTER_REFUSED pattern=%s%s\n", SUITE_SHARE_PREFIX, text);
        }
        return false;
    }
    state->share_index = (int)index - 1;
    state->share_count = (int)count;
    return true;
}

/* The length of the segment starting at `at`, up to the next separator. */
static size_t
segment_length(const char* at, size_t remaining) {
    const char* separator = memchr(at, SUITE_TEST_SEPARATOR, remaining);
    return separator != NULL ? (size_t)(separator - at) : remaining;
}

static bool
span_contains(const char* span, size_t span_length, const char* part, size_t part_length) {
    for (size_t at = 0; part_length > 0 && at + part_length <= span_length; at++) {
        if (memcmp(span + at, part, part_length) == 0) {
            return true;
        }
    }
    return false;
}

/* Matches the pattern's segments greedily, each at the earliest name segment
 * it can take, which finds an in-order match whenever there is one. */
static bool
pattern_matches(const char* pattern, size_t pattern_length, const char* name) {
    const char* end = name + strlen(name);
    size_t wanted = segment_length(pattern, pattern_length);
    for (const char* at = name;; at++) {
        const size_t length = segment_length(at, (size_t)(end - at));
        const bool hit = at == name ? span_contains(at, length, pattern, wanted)
                                    : wanted > 0 && wanted == length && memcmp(at, pattern, length) == 0;
        if (hit && wanted == pattern_length) {
            return true;
        }
        if (hit) {
            pattern += wanted + 1;
            pattern_length -= wanted + 1;
            wanted = segment_length(pattern, pattern_length);
        }
        at += length;
        if (at == end) {
            return false;
        }
    }
}

bool
suite_test_matches(const char* pattern, const char* name) {
    return pattern_matches(pattern, strlen(pattern), name);
}

bool
suites_test_runs(const char* test_name) {
    if (selection == NULL) {
        return true;
    }
    if (selection->share_count > 0) {
        const bool runs = selection->reached++ % selection->share_count == selection->share_index;
        selection->selected_count += runs ? 1 : 0;
        return runs;
    }
    if (selection->pattern_count == 0) {
        selection->selected_count++;
        return true;
    }
    bool matches = false;
    const char* text = selection->list;
    for (int i = 0; i < selection->pattern_count; i++) {
        suite_filter_pattern_t* pattern = &selection->patterns[i];
        if (pattern_matches(text, pattern->length, test_name)) {
            pattern->matched = true;
            matches = true;
        }
        text += pattern->length + 1;
    }
    if (selection->report) {
        printf("SUITE_TEST name=%s selected=%d\n", test_name, matches ? 1 : 0);
    }
    selection->selected_count += matches ? 1 : 0;
    return matches;
}

static int
unmatched_patterns(const suite_selection_t* state) {
    int unmatched = 0;
    for (int i = 0; i < state->pattern_count; i++) {
        unmatched += !state->patterns[i].matched;
    }
    return unmatched;
}

void
suites_run_request(const char* request, suite_run_t* run) {
    *run = (suite_run_t){0};
    const char* space = strchr(request, ' ');
    const size_t name_length = space != NULL ? (size_t)(space - request) : strlen(request);
    const char* list = space != NULL ? space + 1 : "";
    run->name = request;
    run->name_length = (int)name_length;

    for (size_t i = 0; i < suites_count(); i++) {
        const suite_entry_t* suite = suites_at(i);
        if (strlen(suite->name) != name_length || strncmp(suite->name, request, name_length) != 0) {
            continue;
        }
        run->found = true;
        if (suite->skipped) {
            run->skipped = true;
            suite_run_entry(suite);
            return;
        }
        suite_selection_t state = {.list = list, .report = current == NULL};
        const size_t share_prefix = sizeof SUITE_SHARE_PREFIX - 1;
        const bool parsed = strncmp(list, SUITE_SHARE_PREFIX, share_prefix) == 0
                                ? parse_share(&state, list + share_prefix)
                                : list[0] == '\0' || parse_patterns(&state, list);
        if (!parsed) {
            run->refused = true;
            return;
        }
        const char* previous_suite = current;
        suite_selection_t* previous_selection = selection;
        current = suite->name;
        selection = &state;
        suite_run_entry(suite);
        selection = previous_selection;
        current = previous_suite;
        run->selected = state.selected_count;
        run->unmatched = unmatched_patterns(&state);
        return;
    }
}

void
suites_print_run(const suite_run_t* run) {
    printf("\nRUNSUITE_COMPLETE name=%.*s found=%d selected=%d unmatched=%d skipped=%d refused=%d\n", run->name_length,
           run->name, run->found ? 1 : 0, run->selected, run->unmatched, run->skipped ? 1 : 0, run->refused ? 1 : 0);
}
