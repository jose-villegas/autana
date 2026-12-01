#include <stdlib.h>
#include <string.h>

#include "clock/clock_decode.h"
#include "clock/console/console_time_reply.h"
#include "clock/pcf85063/pcf85063_decode.h"
#include "math/scalar/units.h"
#include "suites.h"
#include "unity.h"

#ifdef DEVICE_BUILD
#include "esp_heap_caps.h"
#else
#include "clock/clock_chip.h"
#include "clock_fake.h"
#include "console/console_verbs.h"
#endif

#include "clock_time_replies.inc"

static const char jerusalem_tz[] = "IST-2IDT,M3.4.4/26,M10.5.0";
static const char nuuk_tz[] = "<-02>2<-01>,M3.5.0/-1,M10.5.0/0";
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
    for (int64_t epoch = CLOCK_UTC_FIRST; epoch <= CLOCK_UTC_LAST; epoch += MATH_S_PER_DAY) {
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
    static const char* const valid[] = {
        CLOCK_TZ_DEFAULT, dst_tz, "CET-1CEST", "STD+0DST-1,J60/1,300/03:45:59", "<+01>-1<+02>,M3.5.0/2,M10.5.0/3",
        jerusalem_tz,
    };
    static const char* const invalid[] = {
        "",
        "garbage",
        "UTC",
        "UTC 0",
        "UTC\n",
        "UTC\x7f",
        "AB0",
        "UTC+",
        "UTC--1",
        "UTC25",
        "UTC0:60",
        "UTC0:00:60",
        "UTC0:00:",
        "UTC0,1,2",
        "UTC0DST+",
        "UTC0DST,1",
        "UTC0DST,1,2,3",
        "UTC0DST,M13.1.0,2",
        "UTC0DST,M1.6.0,2",
        "UTC0DST,M1.1.7,2",
        "UTC0DST,J0,2",
        "UTC0DST,366,2",
        "UTC0DST,1/168,2",
        "UTC0DST,1/,2",
        nuuk_tz,
        "<+01-1",
        "<>0",
        "<:>0",
    };
    for (size_t i = 0; i < sizeof valid / sizeof valid[0]; i++) {
        TEST_ASSERT_TRUE_MESSAGE(clock_tz_valid(valid[i]), valid[i]);
    }
    for (size_t i = 0; i < sizeof invalid / sizeof invalid[0]; i++) {
        TEST_ASSERT_FALSE_MESSAGE(clock_tz_valid(invalid[i]), invalid[i]);
    }
}

static void
test_timezone_libc_names(void) {
    char out[CLOCK_TZ_MAX + 2];
    out[CLOCK_TZ_MAX + 1] = '!';
    TEST_ASSERT_TRUE(clock_tz_for_libc("<+1>-1", out));
    TEST_ASSERT_EQUAL_STRING("STD-1", out);
    TEST_ASSERT_TRUE(clock_tz_for_libc("CET-1<+2>,M3.5.0,M10.5.0", out));
    TEST_ASSERT_EQUAL_STRING("CET-1DST,M3.5.0,M10.5.0", out);
    char limit[CLOCK_TZ_MAX + 1] = "<A>";
    memset(limit + sizeof "<A>" - 1, '0', sizeof limit - sizeof "<A>");
    limit[CLOCK_TZ_MAX] = '\0';
    TEST_ASSERT_TRUE(clock_tz_for_libc(limit, out));
    TEST_ASSERT_EQUAL_UINT(CLOCK_TZ_MAX, strlen(out));
    TEST_ASSERT_EQUAL_STRING_LEN("STD", out, sizeof "STD" - 1);
    TEST_ASSERT_EQUAL_STRING(limit + sizeof "<A>" - 1, out + sizeof "STD" - 1);
    TEST_ASSERT_EQUAL_CHAR('!', out[CLOCK_TZ_MAX + 1]);
}

static void
test_probe_arithmetic(void) {
    TEST_ASSERT_EQUAL_INT32(1250, clock_drift_ms(CLOCK_UTC_FIRST + 1, 250 * MATH_US_PER_MS, CLOCK_UTC_FIRST));
    TEST_ASSERT_EQUAL_INT32(-750, clock_drift_ms(CLOCK_UTC_FIRST, 250 * MATH_US_PER_MS, CLOCK_UTC_FIRST + 1));
    TEST_ASSERT_EQUAL_INT32(0, clock_drift_ms(CLOCK_UTC_FIRST, MATH_US_PER_MS - 1, CLOCK_UTC_FIRST));
    TEST_ASSERT_EQUAL_INT32(INT32_MAX, clock_drift_ms(CLOCK_UTC_LAST, 0, CLOCK_UTC_FIRST));
    TEST_ASSERT_EQUAL_INT32(INT32_MIN, clock_drift_ms(CLOCK_UTC_FIRST, 0, CLOCK_UTC_LAST));
    const int64_t sync_us = 17 * MATH_US_PER_S;
    TEST_ASSERT_EQUAL_INT64(0, clock_sync_age_s(sync_us + MATH_US_PER_S - 1, sync_us));
    TEST_ASSERT_EQUAL_INT64(2, clock_sync_age_s(sync_us + 3 * MATH_US_PER_S - 1, sync_us));
}

static void
test_time_parse(void) {
    char tz[CLOCK_TZ_MAX + 1];
    int64_t utc_s = 0;
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_READ, console_time_parse(" ", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_QUICK, console_time_parse("QUICK", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("QUICK extra", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_SET, console_time_parse("SET 946684800 UTC0", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT64(CLOCK_UTC_FIRST, utc_s);
    TEST_ASSERT_EQUAL_STRING(CLOCK_TZ_DEFAULT, tz);
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("SET 946684800", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("SET x UTC0", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_OUT_OF_RANGE, console_time_parse("SET 18446744073709551616 UTC0", &utc_s, tz));
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse("SET 946684800 UTC0 extra", &utc_s, tz));
    const char* const bad[] = {
        "SETX 946684800 UTC0", "SET946684800", "SET +946684800 UTC0", "SET -946684800 UTC0", "SET 946684800 UTC\x7f",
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
    const size_t prefix = sizeof "SET 946684800 " - 1;
    memcpy(command, "SET 946684800 ", prefix);
    memset(command + prefix, 'A', CLOCK_TZ_MAX + 1);
    command[prefix] = '<';
    memcpy(command + sizeof command - sizeof ">0", ">0", sizeof ">0");
    TEST_ASSERT_EQUAL_INT(CONSOLE_TIME_INVALID, console_time_parse(command, &utc_s, tz));
    memcpy(command + sizeof command - sizeof ">0" - 1, ">0", sizeof ">0");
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

#ifndef DEVICE_BUILD
enum {
    RTC_FAKE_IO_ERROR = -1,
    RTC_TEST_LOAD = 1,
    RTC_RELEASE_OFFSET_US = MATH_US_PER_S - PCF85063_FIRST_TICK_US,
    RTC_LATE_RELEASE_US = 800 * MATH_US_PER_MS,
    RTC_EARLY_RELEASE_US = 400 * MATH_US_PER_MS,
};

struct i2c_master_dev_t {
    uint8_t regs[PCF85063_REG_SECONDS + PCF85063_REG_COUNT];
    uint8_t written_regs[6];
    uint8_t write_count;
    uint8_t fail_write;
    bool os_stuck;
};

esp_err_t
i2c_master_bus_add_device(i2c_master_bus_handle_t bus, const i2c_device_config_t* config,
                          i2c_master_dev_handle_t* out) {
    return RTC_FAKE_IO_ERROR;
}

esp_err_t
i2c_master_transmit_receive(i2c_master_dev_handle_t rtc, const uint8_t* bytes, size_t size, uint8_t* out,
                            size_t out_size, int timeout_ms) {
    TEST_ASSERT_EQUAL_UINT(1, size);
    TEST_ASSERT_TRUE(bytes[0] + out_size <= sizeof rtc->regs);
    memcpy(out, rtc->regs + bytes[0], out_size);
    return ESP_OK;
}

esp_err_t
i2c_master_transmit(i2c_master_dev_handle_t rtc, const uint8_t* bytes, size_t size, int timeout_ms) {
    const uint8_t reg = bytes[0];
    const bool burst = reg == PCF85063_REG_SECONDS;
    TEST_ASSERT_TRUE(burst || reg == PCF85063_REG_CONTROL_1);
    TEST_ASSERT_EQUAL_UINT(burst ? 1 + PCF85063_REG_COUNT : 2, size);
    TEST_ASSERT_TRUE(rtc->write_count < sizeof rtc->written_regs);
    rtc->written_regs[rtc->write_count++] = reg;
    if (rtc->write_count == rtc->fail_write) {
        return RTC_FAKE_IO_ERROR;
    }
    if (burst) {
        TEST_ASSERT_BITS_HIGH(PCF85063_STOP, rtc->regs[PCF85063_REG_CONTROL_1]);
    }
    memcpy(rtc->regs + reg, bytes + 1, size - 1);
    if (burst && rtc->os_stuck) {
        rtc->regs[PCF85063_REG_SECONDS] |= PCF85063_OS;
    }
    return ESP_OK;
}

static void
test_rtc_set_sequence(void) {
    struct i2c_master_dev_t rtc = {.regs = {RTC_TEST_LOAD | PCF85063_12_HOUR}};
    const int64_t release = CLOCK_UTC_FIRST * MATH_US_PER_S + RTC_RELEASE_OFFSET_US;
    const int64_t readings[] = {release - MATH_US_PER_MS, release, release + MATH_US_PER_MS};
    const uint8_t expected[] = {PCF85063_REG_CONTROL_1, PCF85063_REG_SECONDS, PCF85063_REG_CONTROL_1};
    suite_add_test_cleanup(clock_fake_reset);
    clock_fake_script(readings, sizeof readings / sizeof readings[0]);
    TEST_ASSERT_TRUE(BOARD_RTC_CHIP.write(&rtc, CLOCK_UTC_FIRST));
    TEST_ASSERT_EQUAL_UINT(sizeof expected, rtc.write_count);
    TEST_ASSERT_EQUAL_UINT8_ARRAY(expected, rtc.written_regs, sizeof expected);
    TEST_ASSERT_EQUAL_UINT8(RTC_TEST_LOAD, rtc.regs[PCF85063_REG_CONTROL_1]);
    int64_t epoch;
    TEST_ASSERT_TRUE(BOARD_RTC_CHIP.read(&rtc, &epoch));
    TEST_ASSERT_EQUAL_INT64(CLOCK_UTC_FIRST, epoch);
}

static void
test_rtc_recovers_missed_phase(void) {
    const int64_t base = CLOCK_UTC_FIRST * MATH_US_PER_S;
    const int64_t release = base + RTC_RELEASE_OFFSET_US;
    const int64_t next_release = release + MATH_US_PER_S;
    const int64_t late = base + RTC_LATE_RELEASE_US;
    const uint8_t expected[] = {
        PCF85063_REG_CONTROL_1, PCF85063_REG_SECONDS, PCF85063_REG_CONTROL_1,
        PCF85063_REG_CONTROL_1, PCF85063_REG_SECONDS, PCF85063_REG_CONTROL_1,
    };
    const int64_t early = base + RTC_EARLY_RELEASE_US;
    const int64_t bad_phases[][2] = {{early, release}, {release, late}, {late, late}};
    suite_add_test_cleanup(clock_fake_reset);
    for (size_t i = 0; i < sizeof bad_phases / sizeof bad_phases[0]; i++) {
        struct i2c_master_dev_t rtc = {0};
        const int64_t readings[] = {base, bad_phases[i][0], bad_phases[i][1], late, next_release, next_release};
        clock_fake_script(readings, sizeof readings / sizeof readings[0]);
        TEST_ASSERT_TRUE(BOARD_RTC_CHIP.write(&rtc, CLOCK_UTC_FIRST));
        TEST_ASSERT_EQUAL_UINT(sizeof expected, rtc.write_count);
        TEST_ASSERT_EQUAL_UINT8_ARRAY(expected, rtc.written_regs, sizeof expected);
        int64_t epoch;
        TEST_ASSERT_TRUE(BOARD_RTC_CHIP.read(&rtc, &epoch));
        TEST_ASSERT_EQUAL_INT64(CLOCK_UTC_FIRST + 1, epoch);
        clock_fake_reset();
    }
}

static void
test_rtc_rejects_two_late_restarts(void) {
    struct i2c_master_dev_t rtc = {0};
    const int64_t late = CLOCK_UTC_FIRST * MATH_US_PER_S + RTC_LATE_RELEASE_US;
    suite_add_test_cleanup(clock_fake_reset);
    clock_fake_set(late);
    TEST_ASSERT_FALSE(BOARD_RTC_CHIP.write(&rtc, CLOCK_UTC_FIRST));
    TEST_ASSERT_EQUAL_UINT(sizeof rtc.written_regs, rtc.write_count);
    TEST_ASSERT_BITS_LOW(PCF85063_STOP, rtc.regs[PCF85063_REG_CONTROL_1]);
}

static void
test_rtc_retries_failed_stop_clear(void) {
    struct i2c_master_dev_t rtc = {.fail_write = 3};
    const uint8_t expected[] = {
        PCF85063_REG_CONTROL_1,
        PCF85063_REG_SECONDS,
        PCF85063_REG_CONTROL_1,
        PCF85063_REG_CONTROL_1,
    };
    suite_add_test_cleanup(clock_fake_reset);
    clock_fake_set(CLOCK_UTC_FIRST * MATH_US_PER_S + RTC_RELEASE_OFFSET_US);
    TEST_ASSERT_TRUE(BOARD_RTC_CHIP.write(&rtc, CLOCK_UTC_FIRST));
    TEST_ASSERT_EQUAL_UINT(sizeof expected, rtc.write_count);
    TEST_ASSERT_EQUAL_UINT8_ARRAY(expected, rtc.written_regs, sizeof expected);
    TEST_ASSERT_BITS_LOW(PCF85063_STOP, rtc.regs[PCF85063_REG_CONTROL_1]);
}

static void
test_rtc_restores_running_after_burst_failure(void) {
    struct i2c_master_dev_t rtc = {.fail_write = 2};
    TEST_ASSERT_FALSE(BOARD_RTC_CHIP.write(&rtc, CLOCK_UTC_FIRST));
    TEST_ASSERT_EQUAL_UINT(3, rtc.write_count);
    TEST_ASSERT_BITS_LOW(PCF85063_STOP, rtc.regs[PCF85063_REG_CONTROL_1]);
}

static void
test_rtc_rejects_oscillator_stop_after_set(void) {
    struct i2c_master_dev_t rtc = {.os_stuck = true};
    suite_add_test_cleanup(clock_fake_reset);
    clock_fake_set(CLOCK_UTC_FIRST * MATH_US_PER_S + RTC_RELEASE_OFFSET_US);
    TEST_ASSERT_FALSE(BOARD_RTC_CHIP.write(&rtc, CLOCK_UTC_FIRST));
    TEST_ASSERT_BITS_LOW(PCF85063_STOP, rtc.regs[PCF85063_REG_CONTROL_1]);
}

static void
test_rtc_read_rejects_invalid_flags(void) {
    struct i2c_master_dev_t rtc = {0};
    TEST_ASSERT_TRUE(pcf85063_utc_to_regs(CLOCK_UTC_FIRST, rtc.regs + PCF85063_REG_SECONDS));
    int64_t epoch;
    TEST_ASSERT_TRUE(BOARD_RTC_CHIP.read(&rtc, &epoch));
    rtc.regs[PCF85063_REG_CONTROL_1] = PCF85063_STOP;
    TEST_ASSERT_FALSE(BOARD_RTC_CHIP.read(&rtc, &epoch));
    rtc.regs[PCF85063_REG_CONTROL_1] = PCF85063_12_HOUR;
    TEST_ASSERT_FALSE(BOARD_RTC_CHIP.read(&rtc, &epoch));
    rtc.regs[PCF85063_REG_CONTROL_1] = 0;
    rtc.regs[PCF85063_REG_SECONDS] |= PCF85063_OS;
    TEST_ASSERT_FALSE(BOARD_RTC_CHIP.read(&rtc, &epoch));
}

static char* console_reply;

static void
collect_time(const char* line) {
    console_copy_text(console_reply, CONSOLE_TIME_REPLY_MAX, line);
}

static void
test_time_dispatch(void) {
    char reply[CONSOLE_TIME_REPLY_MAX];
    console_reply = reply;
    console_registry_t* registry = console_shared();
    TEST_ASSERT_EQUAL_INT(CONSOLE_LINE_HANDLED, console_registry_dispatch(registry, "TIME SET x UTC0", collect_time));
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_ERROR_USAGE, console_reply);
    TEST_ASSERT_EQUAL_INT(CONSOLE_LINE_HANDLED, console_registry_dispatch(registry, "TIME SET 0 UTC0", collect_time));
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_ERROR_RANGE, console_reply);
    TEST_ASSERT_EQUAL_INT(CONSOLE_LINE_HANDLED, console_registry_dispatch(registry, "TIME", collect_time));
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_ONLY_RTC, console_reply);
    TEST_ASSERT_EQUAL_INT(CONSOLE_LINE_HANDLED, console_registry_dispatch(registry, "TIME QUICK", collect_time));
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_UNSET, console_reply);
    char line[CLOCK_TZ_MAX + sizeof "TIME SET 4102444799 "];
    const size_t prefix = sizeof "TIME SET 4102444799 " - 1;
    memcpy(line, "TIME SET 4102444799 ", prefix);
    memset(line + prefix, 'A', CLOCK_TZ_MAX);
    line[prefix] = '<';
    memcpy(line + sizeof line - sizeof ">0", ">0", sizeof ">0");
    TEST_ASSERT_EQUAL_INT(CONSOLE_LINE_HANDLED, console_registry_dispatch(registry, line, collect_time));
    TEST_ASSERT_EQUAL_STRING(TIME_SAMPLE_ONLY_RTC, console_reply);
}
#endif

#ifdef DEVICE_BUILD
static void
test_set_rejects_invalid_input(void) {
    char old_tz[CLOCK_TZ_MAX + 1];
    strcpy(old_tz, clock_timezone());
    TEST_ASSERT_EQUAL_INT(CLOCK_SET_USAGE, clock_set(CLOCK_UTC_FIRST, ""));
    TEST_ASSERT_EQUAL_INT(CLOCK_SET_USAGE, clock_set(CLOCK_UTC_FIRST, nuuk_tz));
    TEST_ASSERT_EQUAL_INT(CLOCK_SET_RANGE, clock_set(CLOCK_UTC_FIRST - 1, dst_tz));
    TEST_ASSERT_EQUAL_INT(CLOCK_SET_RANGE, clock_set(CLOCK_UTC_LAST + 1, dst_tz));
    TEST_ASSERT_EQUAL_STRING(old_tz, clock_timezone());
}

static void
test_repeated_timezone_sets(void) {
    static const char* const zones[] = {CLOCK_TZ_DEFAULT, dst_tz, CLOCK_TZ_DEFAULT, dst_tz};
    char saved[CLOCK_TZ_MAX + 1];
    strcpy(saved, clock_timezone());

    const char* const entry = getenv("TZ");
    const size_t free_heap = heap_caps_get_free_size(MALLOC_CAP_8BIT);
    bool applied = true;
    bool same_entry = entry != NULL;
    bool same_heap = true;
    for (size_t i = 0; i < sizeof zones / sizeof zones[0]; i++) {
        applied &= clock_selftest_apply_timezone(zones[i]);
        same_entry &= getenv("TZ") == entry;
        same_heap &= heap_caps_get_free_size(MALLOC_CAP_8BIT) == free_heap;
    }
    const bool restored = clock_selftest_apply_timezone(saved);
    TEST_ASSERT_TRUE(applied);
    TEST_ASSERT_TRUE(restored);
    TEST_ASSERT_TRUE_MESSAGE(same_entry, "TZ entry moved");
    TEST_ASSERT_TRUE_MESSAGE(same_heap, "free 8-bit heap changed");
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
        {jerusalem_tz, 1711670400, 1, 59, 3, 0},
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
    RUN_TEST(test_timezone_libc_names);
    RUN_TEST(test_probe_arithmetic);
    RUN_TEST(test_time_parse);
    RUN_TEST(test_time_reply);
#ifdef DEVICE_BUILD
    RUN_TEST(test_set_rejects_invalid_input);
    RUN_TEST(test_repeated_timezone_sets);
#else
    RUN_TEST(test_time_dispatch);
    RUN_TEST(test_rtc_set_sequence);
    RUN_TEST(test_rtc_recovers_missed_phase);
    RUN_TEST(test_rtc_rejects_two_late_restarts);
    RUN_TEST(test_rtc_retries_failed_stop_clear);
    RUN_TEST(test_rtc_restores_running_after_burst_failure);
    RUN_TEST(test_rtc_rejects_oscillator_stop_after_set);
    RUN_TEST(test_rtc_read_rejects_invalid_flags);
#endif
#ifndef _WIN32
    RUN_TEST(test_local_dst);
#endif
}

SUITE_REGISTER(run_clock_suite);
