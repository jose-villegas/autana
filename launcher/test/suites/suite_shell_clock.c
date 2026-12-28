/*
 * shell_clock: the steps handed to an app add up to the time that passed at
 * any frame rate, and a stall comes through as one bounded step.
 */
#include "shell/shell_clock.h"
#include "suites.h"
#include "unity.h"

#define START_US 123456

static void
test_the_steps_add_up_to_the_time_that_passed(void) {
    static const int frame_us[] = {400, 999, 1000, 2940, 16667, 41700};
    for (size_t i = 0; i < sizeof frame_us / sizeof frame_us[0]; i++) {
        int64_t previous_us = START_US;
        int64_t now_us = START_US;
        uint32_t total_ms = 0;
        while (now_us - START_US < MATH_US_PER_S) {
            now_us += frame_us[i];
            total_ms += shell_clock_step(&previous_us, now_us);
        }
        TEST_ASSERT_EQUAL_UINT32((now_us - START_US) / MATH_US_PER_MS, total_ms);
    }
}

static void
test_a_stall_is_one_bounded_step_and_is_not_made_up_for(void) {
    int64_t previous_us = START_US;
    const int64_t late_us = START_US + MATH_US_PER_S;
    TEST_ASSERT_EQUAL_UINT32(FRAME_DT_MAX_MS, shell_clock_step(&previous_us, late_us));
    TEST_ASSERT_EQUAL_UINT32(2, shell_clock_step(&previous_us, late_us + (2 * MATH_US_PER_MS)));
}

void
run_shell_clock_suite(void) {
    RUN_TEST(test_the_steps_add_up_to_the_time_that_passed);
    RUN_TEST(test_a_stall_is_one_bounded_step_and_is_not_made_up_for);
}

SUITE_REGISTER(run_shell_clock_suite);
