#include <stdlib.h>
#include <string.h>

#include "clock/clock_decode.h"
#include "clock/console/console_time_reply.h"
#include "clock/pcf85063/pcf85063_decode.h"
#include "math/scalar/units.h"
#include "suites.h"
#include "unity.h"

#include "clock_time_replies.inc"

static const char dst_tz[] = "CET-1CEST,M3.5.0,M10.5.0/3";

static void
test_calendar_edges(void) {
    static const struct {
        int64_t epoch;
        uint8_t regs[PCF85063_REG_COUNT];
    } cases[] = {
        {CLOCK_UTC_FIRST, {0, 0, 0, 1, 6, 1, 0}},
        {INT64_C(951782400), {0, 0, 0, 0x29, 2, 2, 0}},
        {INT64_C(1709251199), {0x59, 0x59, 0x23, 0x29, 4, 2, 0x24}},
        {CLOCK_UTC_LAST, {0x59, 0x59, 0x23, 0x31, 4, 0x12, 0x99}},
    };

    uint8_t regs[PCF85063_REG_COUNT];
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        int64_t decoded = 0;
        TEST_ASSERT_TRUE(pcf85063_utc_to_regs(cases[i].epoch, regs));
        TEST_ASSERT_EQUAL_UINT8_ARRAY(cases[i].regs, regs, sizeof regs);
        TEST_ASSERT_TRUE(pcf85063_regs_to_utc(regs, &decoded));
        TEST_ASSERT_EQUAL_INT64(cases[i].epoch, decoded);
    }
    TEST_ASSERT_FALSE(pcf85063_utc_to_regs(CLOCK_UTC_FIRST - 1, regs));
    TEST_ASSERT_FALSE(pcf85063_utc_to_regs(CLOCK_UTC_LAST + 1, regs));
}

static void
test_invalid_calendar(void) {
    static const uint8_t initial[] = {0, 0, 0, 1, 6, 1, 0};

    static const struct {
        int field;
        uint8_t value;
    } invalid[] = {
        {PCF85063_SECONDS, PCF85063_OS}, {PCF85063_SECONDS, 0x0a}, {PCF85063_SECONDS, 0x60},
        {PCF85063_HOURS, 0x24},          {PCF85063_MINUTES, 0x60}, {PCF85063_MONTHS, 0},
        {PCF85063_MONTHS, 0x13},         {PCF85063_DAYS, 0},       {PCF85063_WEEKDAYS, 7},
    };

    int64_t decoded;
    uint8_t regs[sizeof initial];
    for (size_t i = 0; i < sizeof invalid / sizeof invalid[0]; i++) {
        memcpy(regs, initial, sizeof regs);
        regs[invalid[i].field] = invalid[i].value;
        TEST_ASSERT_FALSE(pcf85063_regs_to_utc(regs, &decoded));
    }
    memcpy(regs, initial, sizeof regs);
    regs[PCF85063_MONTHS] = 2;
    regs[PCF85063_DAYS] = 0x30;
    TEST_ASSERT_FALSE(pcf85063_regs_to_utc(regs, &decoded));
    regs[PCF85063_DAYS] = 0x29;
    regs[PCF85063_YEARS] = 1;
    TEST_ASSERT_FALSE(pcf85063_regs_to_utc(regs, &decoded));
    regs[PCF85063_MONTHS] = 4;
    regs[PCF85063_DAYS] = 0x31;
    TEST_ASSERT_FALSE(pcf85063_regs_to_utc(regs, &decoded));
}

static void
test_calendar_day_sweep(void) {
    const int64_t year_2002 = INT64_C(1009843200);
    for (int64_t epoch = CLOCK_UTC_FIRST; epoch < year_2002; epoch += MATH_S_PER_DAY) {
        uint8_t regs[PCF85063_REG_COUNT];
        int64_t decoded;
        TEST_ASSERT_TRUE(pcf85063_utc_to_regs(epoch, regs));
        regs[PCF85063_MINUTES] |= (uint8_t)~PCF85063_MINUTES_MASK;
        regs[PCF85063_HOURS] |= (uint8_t)~PCF85063_HOURS_MASK;
        regs[PCF85063_DAYS] |= (uint8_t)~PCF85063_DAYS_MASK;
        regs[PCF85063_WEEKDAYS] |= (uint8_t)~PCF85063_WEEKDAYS_MASK;
        regs[PCF85063_MONTHS] |= (uint8_t)~PCF85063_MONTHS_MASK;
        TEST_ASSERT_TRUE(pcf85063_regs_to_utc(regs, &decoded));
        TEST_ASSERT_EQUAL_INT64(epoch, decoded);
    }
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
    char libc_tz[CLOCK_TZ_MAX + 1];
    TEST_ASSERT_TRUE(clock_tz_for_libc("<+0530>-5:30", libc_tz));
    TEST_ASSERT_EQUAL_STRING("STD-5:30", libc_tz);
    TEST_ASSERT_FALSE(clock_tz_for_libc("<+0530-5:30", libc_tz));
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
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_OUT_OF_RANGE, console_time_parse("SET 18446744073709551616 UTC0", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("SET 946684800 UTC0 extra", &utc_s, tz));
    const char* const bad[] = {
        "SET +946684800 UTC0",
        "SET -946684800 UTC0",
        "SET 946684800 UTC\x7f",
    };
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
        TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse(bad[i], &utc_s, tz));
    }
    const char* const out_of_range[] = {"SET 946684799 UTC0", "SET 4102444800 UTC0", "SET 0 UTC0"};
    for (size_t i = 0; i < sizeof out_of_range / sizeof out_of_range[0]; i++) {
        TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_OUT_OF_RANGE, console_time_parse(out_of_range[i], &utc_s, tz));
    }
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_SET, console_time_parse("\tset\t04102444799\tUTC0\t", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT64(CLOCK_UTC_LAST, utc_s);
    char command[CLOCK_TZ_MAX + sizeof "SET 946684800 " + 1];
    memcpy(command, "SET 946684800 ", sizeof "SET 946684800 " - 1);
    memset(command + sizeof "SET 946684800 " - 1, 'A', CLOCK_TZ_MAX + 1);
    command[sizeof command - 1] = '\0';
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse(command, &utc_s, tz));
    command[sizeof command - 2] = '\0';
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_SET, console_time_parse(command, &utc_s, tz));
    TEST_ASSERT_EQUAL_UINT(CLOCK_TZ_MAX, strlen(tz));
}

static void
test_time_reply(void) {
    char line[CONSOLE_TIME_REPLY_MAX];
    clock_probe_t probe = {0};
    console_time_reply(line, sizeof line, NULL, CLOCK_TZ_DEFAULT, NULL, &probe);
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_UNSET, line);
    const char* longest = strstr(TIME_SAMPLE_LONGEST, "tz=") + sizeof "tz=" - 1;
    char tz[CLOCK_TZ_MAX + 1];
    memcpy(tz, longest, CLOCK_TZ_MAX);
    tz[CLOCK_TZ_MAX] = '\0';
    console_time_reply(line, sizeof line, NULL, tz, NULL, &probe);
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_LONGEST, line);

    const int64_t utc_s = CLOCK_UTC_FIRST;
    const struct tm local = {.tm_year = 100, .tm_mon = 0, .tm_mday = 1};
    probe = (clock_probe_t){.rtc_set = true, .rtc_utc_s = utc_s, .synced_s = 10};
    console_time_reply(line, sizeof line, &utc_s, CLOCK_TZ_DEFAULT, &local, &probe);
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_SET, line);
    probe.drift_ms = -42;
    console_time_reply(line, sizeof line, &utc_s, CLOCK_TZ_DEFAULT, &local, &probe);
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_NEGATIVE, line);
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_ERROR_USAGE, console_time_error(CLOCK_SET_USAGE));
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_ERROR_RANGE, console_time_error(CLOCK_SET_RANGE));
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_ERROR_RTC, console_time_error(CLOCK_SET_RTC));
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_ERROR_TZ, console_time_error(CLOCK_SET_TZ));
}

#ifdef DEVICE_BUILD
static void
test_set_rejects_invalid_input(void) {
    char old_tz[CLOCK_TZ_MAX + 1];
    strcpy(old_tz, clock_timezone());
    TEST_ASSERT_EQUAL_INT(CLOCK_SET_USAGE, clock_set(CLOCK_UTC_FIRST, ""));
    TEST_ASSERT_EQUAL_INT(CLOCK_SET_RANGE, clock_set(CLOCK_UTC_FIRST - 1, dst_tz));
    TEST_ASSERT_EQUAL_INT(CLOCK_SET_RANGE, clock_set(CLOCK_UTC_LAST + 1, dst_tz));
    TEST_ASSERT_EQUAL_STRING(old_tz, clock_timezone());
}

static void
test_repeated_timezone_sets(void) {
    static const char* const zones[] = {CLOCK_TZ_DEFAULT, dst_tz, CLOCK_TZ_DEFAULT, dst_tz};
    char saved[CLOCK_TZ_MAX + 1];
    strcpy(saved, clock_timezone());

    bool applied = true;
    for (size_t i = 0; i < sizeof zones / sizeof zones[0]; i++) {
        applied &= clock_selftest_apply_timezone(zones[i]);
    }
    const bool restored = clock_selftest_apply_timezone(saved);
    TEST_ASSERT_TRUE(applied);
    TEST_ASSERT_TRUE(restored);
}
#endif

#ifndef _WIN32
static void
test_local_dst(void) {
    static const struct {
        const char* tz;
        time_t boundary;
        int before_hour;
        int before_min;
        int after_hour;
        int after_min;
    } cases[] = {
        {dst_tz, 1711846800, 1, 59, 3, 0},
        {"<+01>-1<+02>,M3.5.0/2,M10.5.0/3", 1711846800, 1, 59, 3, 0},
        {"<+1030>-10:30<+11>-11,M10.1.0/2:30,M4.1.0/3", 1728144000, 2, 29, 3, 0},
    };

    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
#ifdef DEVICE_BUILD
        char saved[CLOCK_TZ_MAX + 1];
        strcpy(saved, clock_timezone());
        const bool applied = clock_selftest_apply_timezone(cases[i].tz);
#else
        const char* current = getenv("TZ");
        char* saved = current ? strdup(current) : NULL;
        TEST_ASSERT_TRUE(!current || saved != NULL);
        char libc_tz[CLOCK_TZ_MAX + 1];
        TEST_ASSERT_TRUE(clock_tz_for_libc(cases[i].tz, libc_tz));
        const bool applied = setenv("TZ", libc_tz, 1) == 0;
        tzset();
#endif
        const time_t after = cases[i].boundary;
        const time_t before = after - 1;
        struct tm standard = {0};
        struct tm daylight = {0};
        const bool converted = localtime_r(&before, &standard) && localtime_r(&after, &daylight);
#ifdef DEVICE_BUILD
        const bool restored = clock_selftest_apply_timezone(saved);
#else
        const bool restored = (saved ? setenv("TZ", saved, 1) : unsetenv("TZ")) == 0;
        free(saved);
        tzset();
#endif
        TEST_ASSERT_TRUE(applied);
        TEST_ASSERT_TRUE(restored);
        TEST_ASSERT_TRUE(converted);
        TEST_ASSERT_EQUAL_INT(cases[i].before_hour, standard.tm_hour);
        TEST_ASSERT_EQUAL_INT(cases[i].before_min, standard.tm_min);
        TEST_ASSERT_EQUAL_INT(0, standard.tm_isdst);
        TEST_ASSERT_EQUAL_INT(cases[i].after_hour, daylight.tm_hour);
        TEST_ASSERT_EQUAL_INT(cases[i].after_min, daylight.tm_min);
        TEST_ASSERT_EQUAL_INT(1, daylight.tm_isdst);
    }
}
#endif

void
run_clock_suite(void) {
    RUN_TEST(test_calendar_edges);
    RUN_TEST(test_invalid_calendar);
    RUN_TEST(test_calendar_day_sweep);
    RUN_TEST(test_timezone);
    RUN_TEST(test_time_parse);
    RUN_TEST(test_time_reply);
#ifdef DEVICE_BUILD
    RUN_TEST(test_set_rejects_invalid_input);
    RUN_TEST(test_repeated_timezone_sets);
#endif
#ifndef _WIN32
    RUN_TEST(test_local_dst);
#endif
}

SUITE_REGISTER(run_clock_suite);
