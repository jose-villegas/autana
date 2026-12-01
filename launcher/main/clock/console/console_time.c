/* console_time: wall time, RTC synchronization and second-edge measurements. */
#include "clock/console/console_time_reply.h"
#include "console/console_verbs.h"

#define TIME_EPOCH_DIGITS sizeof "4102444799"
#define TIME_ARGS_MAX     (sizeof CONSOLE_TIME_SET_WORD + TIME_EPOCH_DIGITS + 1 + CLOCK_TZ_MAX)
/* Leave room to report usage for a timezone one character over the limit. */
#define TIME_LINE_MAX     (sizeof CONSOLE_TIME_VERB + 1 + TIME_ARGS_MAX + 1)

static void
console_verb_time(const char* args, console_reply_fn reply) {
    int64_t utc_s;
    char tz[CLOCK_TZ_MAX + 1];
    const console_time_action_t action = console_time_parse(args, &utc_s, tz);
    clock_set_result_t result = CLOCK_SET_OK;
    if (action == CONSOLE_TIME_INVALID) {
        result = CLOCK_SET_USAGE;
    } else if (action == CONSOLE_TIME_OUT_OF_RANGE) {
        result = CLOCK_SET_RANGE;
    } else if (action == CONSOLE_TIME_SET) {
        result = clock_set(utc_s, tz);
    }
    const char* error = console_time_error(result);
    if (error) {
        reply(error);
        return;
    }

    clock_probe_t probe = {0};
    if (action != CONSOLE_TIME_QUICK) {
        (void)clock_probe(&probe);
    }
    struct tm local;
    const bool set = clock_snapshot(&utc_s, &local);
    char line[CONSOLE_TIME_REPLY_MAX];
    console_time_reply(line, sizeof line, set ? &utc_s : NULL, clock_timezone(), set ? &local : NULL, &probe);
    reply(line);
}

CONSOLE_VERB_LONG(time, TIME_ARGS_MAX, TIME_LINE_MAX, console_verb_time)
