/* Shared TIME reply fixtures for the C writer and Python parser. */
#define TIME_SAMPLE_UNSET "TIME utc=unset tz=UTC0 local=unset rtc=unset drift_ms=0 synced_s=0"
#define TIME_SAMPLE_SET "TIME utc=946684800 tz=UTC0 local=2000-01-01T00:00:00 rtc=946684800 drift_ms=0 synced_s=10"
#define TIME_SAMPLE_NEGATIVE "TIME utc=946684800 tz=UTC0 local=2000-01-01T00:00:00 rtc=946684800 drift_ms=-42 synced_s=10"
#define TIME_SAMPLE_LONGEST "TIME utc=unset tz=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA0 local=unset rtc=unset drift_ms=0 synced_s=0"
#define TIME_SAMPLE_ERROR_USAGE "TIME error usage"
#define TIME_SAMPLE_ERROR_RANGE "TIME error range"
#define TIME_SAMPLE_ERROR_RTC "TIME error rtc"
#define TIME_SAMPLE_ERROR_TZ "TIME error tz"
