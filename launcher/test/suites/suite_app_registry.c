/*
 * Host-only suite: app_registry.c's own sort order. A real boot's registry
 * must never be wiped mid-run the way a test process's list is between
 * scenarios.
 */

#include "suites.h"

#ifndef DEVICE_BUILD

#include "unity.h"

#include "app/app.h"

static app_t apps[4];

static void
fixture(void) {
    app_registry_reset_for_test();
}

static void
register_named(int slot, const char* name) {
    apps[slot] = (app_t){.name = name};
    app_register(&apps[slot]);
}

static void
test_apps_end_up_sorted_by_name_regardless_of_registration_order(void) {
    fixture();
    register_named(0, "Zulu");
    register_named(1, "Alpha");
    register_named(2, "Mike");

    const app_t* app = app_list();
    TEST_ASSERT_NOT_NULL(app);
    TEST_ASSERT_EQUAL_STRING("Alpha", app->name);
    app = app->next;
    TEST_ASSERT_NOT_NULL(app);
    TEST_ASSERT_EQUAL_STRING("Mike", app->name);
    app = app->next;
    TEST_ASSERT_NOT_NULL(app);
    TEST_ASSERT_EQUAL_STRING("Zulu", app->name);
    TEST_ASSERT_NULL(app->next);
}

static void
register_kind(int slot, const char* name, app_kind_t kind) {
    apps[slot] = (app_t){.name = name, .kind = kind};
    app_register(&apps[slot]);
}

/* Home order: labs, then apps, then the system's own, by name within each,
 * whatever order they registered in. */
static void
test_labs_come_first_then_apps_then_the_system(void) {
    fixture();
    register_kind(0, "Alpha", APP_KIND_SYSTEM);
    register_kind(1, "Zulu", APP_KIND_LAB);
    register_kind(2, "Bravo", APP_KIND_APP);
    register_kind(3, "Mike", APP_KIND_LAB);

    const char* const expected[] = {"Mike", "Zulu", "Bravo", "Alpha"};
    const app_t* app = app_list();
    for (size_t i = 0; i < sizeof expected / sizeof expected[0]; i++) {
        TEST_ASSERT_NOT_NULL(app);
        TEST_ASSERT_EQUAL_STRING(expected[i], app->name);
        app = app->next;
    }
    TEST_ASSERT_NULL(app);
}

void
run_app_registry_suite(void) {
    RUN_TEST(test_apps_end_up_sorted_by_name_regardless_of_registration_order);
    RUN_TEST(test_labs_come_first_then_apps_then_the_system);
}

#endif

SUITE_HOST_ONLY(run_app_registry_suite, "injects synthetic app constructors into the host registry");
