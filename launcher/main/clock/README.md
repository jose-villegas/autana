# Wall clock

The PCF85063A keeps UTC on the shared board I2C bus. The PMU's RTCLDO
powers it while a battery is attached. An oscillator-stop flag or an
invalid calendar leaves the clock unset at boot.

| Function | Caller | I2C |
|---|---|---|
| `clock_start()` | Boot, after board bus setup | Opens the RTC and reads UTC once |
| `clock_now_local()` | Any task | None |
| `clock_set()` | Console task | Stops, writes and restarts the RTC in phase with system time |
| `clock_probe()` | Console task | Polls until the next RTC second edge |
| `clock_snapshot()` and `clock_timezone()` | Console reply | None |

The settings service stores the POSIX timezone in space `clock`, key
`tz`. The default is `UTC0`. The ESP system clock supplies local time
between synchronizations. Newlib gets alphabetic abbreviations for
numeric TZ names. Storage and replies use the submitted rule.

A release image cannot set the time: it has no console and there is no Settings screen yet.
Its RTC keeps whatever a dev or diag image last set.

At boot, every image reads the RTC and applies the saved timezone.

## Console

| Request | Reply |
|---|---|
| `TIME` | `TIME utc=<s> tz=<posix> local=YYYY-MM-DDTHH:MM:SS rtc=<s> drift_ms=<n> synced_s=<n>` |
| `TIME SET <utc_s> <posix_tz>` | Same reply after synchronization, or `TIME error <reason>` |

An unset system clock reports `utc=unset local=unset`. An unavailable
RTC sample reports `rtc=unset drift_ms=0 synced_s=0`. Drift and elapsed
sync time are also zero when the system clock is unset. Use
[`autana time`](../../../docs/cli/Watch.md) to synchronize or query the clock.

SET validates the request before changing state. It reports
`TIME error usage` for invalid arguments, `TIME error range` for an epoch
outside 2000 through 2099 UTC, or `TIME error rtc` if the RTC is unavailable.

SET saves and applies the timezone before setting either clock.
`TIME error tz` leaves both clocks alone. Once the system clock is set,
an RTC write failure reports `TIME error rtc` and the system clock stays synced.

## Drift

`drift_ms` is system time minus RTC time at a detected RTC second edge.
`synced_s` is elapsed monotonic time since boot sync or SET. An initial
boot sample can be up to one second out of phase.

SET clears STOP about 508 ms early so the RTC's first tick lands on the
next system second and drift starts near zero.<sup>[[108]](../../../docs/Citations.md#nxp-pcf85063a)</sup>
