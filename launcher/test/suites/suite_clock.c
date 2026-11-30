#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdlib.h>
#include <string.h>

#include "clock/clock_decode.h"
#include "clock/console/console_time_reply.h"
#include "suites.h"
#include "unity.h"

static const char dst_tz[] = "CET-1CEST,M3.5.0,M10.5.0/3";

static void
test_calendar_edges(void) {
    static const struct {
        int64_t epoch;
        uint8_t regs[CLOCK_RTC_REG_COUNT];
    } cases[] = {
        {CLOCK_UTC_FIRST, {0, 0, 0, 1, 6, 1, 0}},
        {INT64_C(951782400), {0, 0, 0, 0x29, 2, 2, 0}},
        {INT64_C(1709251199), {0x59, 0x59, 0x23, 0x29, 4, 2, 0x24}},
        {CLOCK_UTC_LAST, {0x59, 0x59, 0x23, 0x31, 4, 0x12, 0x99}},
    };

    uint8_t regs[CLOCK_RTC_REG_COUNT];
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        int64_t decoded = 0;
        TEST_ASSERT_TRUE(clock_utc_to_regs(cases[i].epoch, regs));
        TEST_ASSERT_EQUAL_UINT8_ARRAY(cases[i].regs, regs, sizeof regs);
        TEST_ASSERT_TRUE(clock_regs_to_utc(regs, &decoded));
        TEST_ASSERT_EQUAL_INT64(cases[i].epoch, decoded);
    }
    TEST_ASSERT_FALSE(clock_utc_to_regs(CLOCK_UTC_FIRST - 1, regs));
    TEST_ASSERT_FALSE(clock_utc_to_regs(CLOCK_UTC_LAST + 1, regs));
}

static void
test_invalid_calendar(void) {
    uint8_t regs[] = {0, 0, 0, 1, 6, 1, 0};
    int64_t decoded;
    TEST_ASSERT_TRUE(clock_regs_to_utc(regs, &decoded));
    regs[CLOCK_RTC_SECONDS] = CLOCK_RTC_OS;
    TEST_ASSERT_FALSE(clock_regs_to_utc(regs, &decoded));
    regs[CLOCK_RTC_SECONDS] = 0x0a;
    TEST_ASSERT_FALSE(clock_regs_to_utc(regs, &decoded));
    regs[CLOCK_RTC_SECONDS] = 0x60;
    TEST_ASSERT_FALSE(clock_regs_to_utc(regs, &decoded));
    regs[CLOCK_RTC_SECONDS] = 0;
    regs[CLOCK_RTC_DAYS] = 0x29;
    regs[CLOCK_RTC_MONTHS] = 2;
    regs[CLOCK_RTC_YEARS] = 1;
    TEST_ASSERT_FALSE(clock_regs_to_utc(regs, &decoded));
}

static void
test_timezone(void) {
    char limit[CLOCK_TZ_MAX + 2];
    memset(limit, 'A', sizeof limit - 1);
    limit[sizeof limit - 1] = '\0';
    TEST_ASSERT_TRUE(clock_tz_valid(dst_tz));
    TEST_ASSERT_FALSE(clock_tz_valid(limit));
    limit[CLOCK_TZ_MAX] = '\0';
    TEST_ASSERT_TRUE(clock_tz_valid(limit));
    TEST_ASSERT_FALSE(clock_tz_valid(""));
    TEST_ASSERT_FALSE(clock_tz_valid("UTC 0"));
    TEST_ASSERT_FALSE(clock_tz_valid("UTC\n"));
    TEST_ASSERT_FALSE(clock_tz_valid("UTC\x7f"));
}

static void
test_time_parse(void) {
    char tz[CLOCK_TZ_MAX + 1];
    int64_t utc_s = 0;
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_READ, console_time_parse(" ", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_SET, console_time_parse("SET 946684800 UTC0", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT64(CLOCK_UTC_FIRST, utc_s);
    TEST_ASSERT_EQUAL_STRING(CLOCK_TZ_DEFAULT, tz);
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("SET 946684800", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("SET x UTC0", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("SET 18446744073709551616 UTC0", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("SET 946684800 UTC0 extra", &utc_s, tz));
    char command[CLOCK_TZ_MAX + sizeof "SET 946684800 " + 1];
    memcpy(command, "SET 946684800 ", sizeof "SET 946684800 " - 1);
    memset(command + sizeof "SET 946684800 " - 1, 'A', CLOCK_TZ_MAX + 1);
    command[sizeof command - 1] = '\0';
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse(command, &utc_s, tz));
}

static void
test_time_reply(void) {
    char line[CONSOLE_TIME_REPLY_MAX];
    clock_probe_t probe = {0};
    console_time_reply(line, sizeof line, NULL, CLOCK_TZ_DEFAULT, NULL, &probe);
    TEST_ASSERT_EQUAL_STRING("TIME utc=unset tz=UTC0 local=unset rtc=unset drift_ms=0 synced_s=0", line);
    const int64_t utc_s = CLOCK_UTC_FIRST;
    const struct tm local = {.tm_year = 100, .tm_mon = 0, .tm_mday = 1};
    probe = (clock_probe_t){.rtc_set = true, .rtc_utc_s = utc_s, .drift_ms = -42, .synced_s = 10};
    console_time_reply(line, sizeof line, &utc_s, CLOCK_TZ_DEFAULT, &local, &probe);
    TEST_ASSERT_EQUAL_STRING(
        "TIME utc=946684800 tz=UTC0 local=2000-01-01T00:00:00 rtc=946684800 drift_ms=-42 synced_s=10", line);
}

#ifndef _WIN32
static void
test_local_dst(void) {
    const char* current = getenv("TZ");
    char* saved = current ? strdup(current) : NULL;
    TEST_ASSERT_TRUE(!current || saved != NULL);
    const int set_result = setenv("TZ", dst_tz, 1);
    tzset();
    const time_t before = 1711846799;
    const time_t after = before + 1;
    struct tm standard = {0};
    struct tm daylight = {0};
    const bool converted = localtime_r(&before, &standard) && localtime_r(&after, &daylight);
    const int restore_result = saved ? setenv("TZ", saved, 1) : unsetenv("TZ");
    free(saved);
    tzset();
    TEST_ASSERT_EQUAL_INT(0, set_result);
    TEST_ASSERT_EQUAL_INT(0, restore_result);
    TEST_ASSERT_TRUE(converted);
    TEST_ASSERT_EQUAL_INT(1, standard.tm_hour);
    TEST_ASSERT_EQUAL_INT(59, standard.tm_min);
    TEST_ASSERT_EQUAL_INT(0, standard.tm_isdst);
    TEST_ASSERT_EQUAL_INT(3, daylight.tm_hour);
    TEST_ASSERT_EQUAL_INT(0, daylight.tm_min);
    TEST_ASSERT_EQUAL_INT(1, daylight.tm_isdst);
}
#endif

void
run_clock_suite(void) {
    RUN_TEST(test_calendar_edges);
    RUN_TEST(test_invalid_calendar);
    RUN_TEST(test_timezone);
    RUN_TEST(test_time_parse);
    RUN_TEST(test_time_reply);
#ifndef _WIN32
    RUN_TEST(test_local_dst);
#endif
}

SUITE_REGISTER(run_clock_suite);
