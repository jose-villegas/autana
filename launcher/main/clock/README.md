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
between synchronizations.

A release image cannot set the time: it has no console and there is no Settings screen yet; its RTC keeps whatever a dev or diag image last set.

## Console

| Request | Reply |
|---|---|
| `TIME` | `TIME utc=<s> tz=<posix> local=YYYY-MM-DDTHH:MM:SS rtc=<s> drift_ms=<n> synced_s=<n>` |
| `TIME SET <utc_s> <posix_tz>` | Same reply after synchronization, or `TIME error <reason>` |

An unset system clock reports `utc=unset local=unset`. An unavailable
RTC sample reports `rtc=unset drift_ms=0 synced_s=0`. Drift and elapsed
sync time are also zero when the system clock is unset. Use
[`autana time`](../../../docs/cli/Watch.md) to synchronize or query the clock.

## Drift

`drift_ms` is system time minus RTC time at a detected RTC second edge.
`synced_s` is elapsed monotonic time since boot sync or SET. An initial
boot sample can be up to one second out of phase.

SET clears STOP about 508 ms before the next system second. The first RTC
increment then lands on that second. [PCF85063A datasheet, p. 11](../../../docs/Citations.md#nxp-pcf85063a)

The board job measures drift after SET. The result is added at review.
