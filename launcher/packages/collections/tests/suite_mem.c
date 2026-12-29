#include "collections/mem.h"
#include "testkit/suite.h"
#include "unity.h"

static void
test_mem_carve_aligns_starts_and_preserves_exact_end(void) {
    size_t end = 0;
    TEST_ASSERT_EQUAL_size_t(0, MEM_CARVE_ARRAY(&end, uint8_t, 3));
    TEST_ASSERT_EQUAL_size_t(4, mem_carve(&end, 2, 4));
    TEST_ASSERT_EQUAL_size_t(6, end);
    TEST_ASSERT_EQUAL_size_t(8, mem_carve(&end, 0, 8));
    TEST_ASSERT_EQUAL_size_t(8, end);
    TEST_ASSERT_EQUAL_size_t(8, mem_align_up(end, 4));
    TEST_ASSERT_EQUAL_size_t(SIZE_MAX - 3, mem_align_up(SIZE_MAX - 4, 4));
    TEST_ASSERT_EQUAL_size_t(8, mem_carve(&end, SIZE_MAX - 8, 8));
    TEST_ASSERT_EQUAL_size_t(SIZE_MAX, end);
}

void
run_mem_suite(void) {
    RUN_TEST(test_mem_carve_aligns_starts_and_preserves_exact_end);
}

SUITE_REGISTER(run_mem_suite);
