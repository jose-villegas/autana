# QEMU: the device image with no board

Espressif's QEMU has an `esp32s3` machine. The diagnostics image runs its
suites there: the real Xtensa binary, ESP-IDF, FreeRTOS and both cores, with
no board and no port to share. Any number of instances run at once.
Back to the [Testing Guide](README.md).

## Run it

**You need ESP-IDF** at the version in `launcher/idf-pin.json`
([which checkout `autana` picks](../tools/Build-Environment.md)), and a shell
that can `source` scripts: Git Bash on Windows, any shell on Linux. The
one-time QEMU download is a few hundred MB and needs no admin rights.

```sh
. launcher/tools/build/idf.sh
idf_init "$PWD/launcher" "$PWD/launcher/tools/build"
idf_in "$PWD/launcher" python "$IDF_PATH/tools/idf_tools.py" install qemu-xtensa # once
./launcher/test/run_qemu_tests.sh --suite suite_job --screenshot shot.png
./launcher/test/run_qemu_tests.sh                          # every suite, one instance per two CPUs
./launcher/test/run_qemu_tests.sh --perf-scope             # whole perf scope, build + run
```

The first form is the everyday one; `suite_job` is a suite name (find yours
under [Writing a test](Writing-a-Test.md#finding-the-suite-for-an-area)).
A good run ends with the suite's Unity summary and writes `shot.png`. It builds the image
(`build.qemu.shell/`), boots it into the shell, then speaks the board's console
protocol: `runsuite <name>` per `--suite`, waited out to `RUNSUITE_COMPLETE`,
then `screenshot`, decoded to a PNG and a `.json` state. `--test a,b` runs
only each suite's tests whose name contains `a` or `b`, as on a board.
With no `--suite` the run is every suite, spread over instances (see
[A full run](#a-full-run)).

| | Time |
|---|---|
| Boot, one suite, one capture | about 1.5 minutes |
| Every suite in one instance (`--jobs 1`) | about 30 minutes; twice that with `--icount` |
| Every suite over CI's four runners | about 17 minutes: 5 to build the image, 9 to 12 per part |

The screenshot is the firmware's real framebuffer, so it is a board-free way
to look at a screen, and the second backend the
[render harness](../tools/Render-Harness.md) diffs a host render against.

## What the image is

The diagnostics build with `launcher/sdkconfig.defaults.qemu` layered last, in
its own `build.qemu.shell*/`. It boots into the shell, where the console runs
suites on request. That fragment:

- drops the 120 MHz flash setting, which QEMU's flash model cannot follow (such an image resets silently in the second-stage bootloader);
- moves the console to UART0, the port QEMU exposes (the runner reaches it as a local TCP socket);
  one byte there raises the FIFO-full interrupt, since QEMU's one-shot RX timeout can expire inside the driver's interrupt on a slow host and strand a line. The image carries this, not a QEMU patch, so Windows' prebuilt QEMU gets it too;
- sets `CONFIG_LAUNCHER_QEMU`. No panel, I/O expander or touch controller exists, so `gfx_present.c` gives the unidentified board a null panel (`gfx_null_panel_device.c`).

The null panel keeps what the code depends on: a strip occupies the bus for
its transfer time at the current panel clock, one after another. So bus time
keeps its order: a window cheaper than a band, a band cheaper than a frame,
nothing sent costing nothing.

A whole present's measured cost does not keep it, because the emulator prices
the CPU work. A test comparing two presents' times reports the comparison there
instead of enforcing it.

Other missing hardware is stood in for:

| Hardware | In QEMU |
|---|---|
| Touch | `touch_inject()` leaves a sample the polling task reads; it still travels the touch state machine to `touch_read()` |
| IMU | `imu_init()` succeeds; `imu_read()` returns what `imu_inject()` last set, upright and still by default (the shell picks portrait) |
| Temperature | the read reports failure; ESP-IDF's driver would wait forever |

## Drive the shell

The console also accepts `TOUCH <down|up> <x> <y>` (panel pixels) and
`IMU <ax> <ay> <az>` (raw counts, 4096 to the g). `qemu_run.py --do` strings
them into what a user does, one step at a time. Its `screenshot`, `tap` and
`swipe` use the default `autana screenshot` view's pixels; `touch` and
`--touch` stay in panel pixels; `send` writes a console line as typed.

```sh
python launcher/test/qemu_run.py launcher/build.qemu.shell \
  --do "tap 95 187" --do "wait 2500" --do "screenshot app.png" \
  --do "tilt 0 -4096 0" --do "wait 2500" --do "screenshot landscape.png" \
  --do "swipe 222 1 222 200" --do "screenshot home.png"
```

That opens an app, turns the board on its side and swipes home in about a
minute: boot animation, frame loop, launcher, enter/leave and rotation, none
of which a suite reaches. Leave `--icount` off here; a press is timed in the
emulated clock, which then runs far slower than the host's. An app without
`home_gesture` ignores the swipe, as on the board; `--do "send home"` returns
directly.

## What a run is evidence of

**A crash fails the run.** After every step the image must answer `BUILDID`
within `HEARTBEAT_S` (`qemu_run.py`), or the remaining steps are skipped. Any
run fails on a crash line (panic, `abort()`, failed `assert`) or a second
boot banner, whatever its tests reported. Board captures give the same
verdict through `crash_signs()` in `scripts/lib/device_capture.py`.

A run is evidence of pass and fail for any test that does not read a clock.
A measured time against a ceiling pegged on the board is reported, not
enforced.

- Tests of hardware QEMU lacks skip themselves: the performance monitor (every counter reads zero) and a touch controller physically answering.
- So any failure that remains is real and worth a board look.
- A run says nothing about the real panel, touch controller, IMU or timing.

Without `--icount` each core gets a host thread, so a busy host stretches
two-core tests by minutes.

## Counting instructions: `--icount`

`--icount` puts both emulated cores on one host thread and advances virtual
time one nanosecond per instruction (`sleep=off`, so guest timers follow
instructions). A `us per step` line times 1000 is then instructions per step.

- **Valid** for a one-core step that sends nothing; time on the null panel's modelled bus passes with no instructions behind it. Captures of such a step differ by far less than the ratchet tolerance.
- **Invalid** for a step shared between two cores. The count sums both, so the idle core is charged for its spin or idle task. That floor barely moves between full work and almost none, and under host load moved up to 25%. Measure the same work on one thread and take the two-core verdict from the board.

The count says whether a change removed work, not whether it removed time on
this chip (see [`notes/Debugging.md`](../notes/Debugging.md#performance-seems-off)).
The guarded kernels and their gate are in
[Performance and budgets](Performance-and-Budgets.md#hot-kernel-instruction-ratchet).

## A full run

With no `--suite`, `--touch`, `--do` or `--screenshot`, `qemu_run.py` runs
every suite a board's full run takes, over `--jobs` instances of the one image
(default: one per two CPUs). An instance runs both emulated cores, each on a host
thread; instances sharing CPUs fail two-core and timed tests, and race QEMU.

```mermaid
flowchart LR
    List["first instance:<br/>RUNSUITE ?"] --> Plan["queue, longest first<br/>(qemu_suites.times)"]
    Plan --> I1["instance 1"]
    Plan --> I2["instance 2"]
    Plan --> IN["instance N"]
    I1 --> Verdict["one verdict over<br/>every console log"]
    I2 --> Verdict
    IN --> Verdict
```

- **What runs.** The image lists its suites; each not on request and not skipped on this platform is one request, and the skipped ones are named with their reason.
- **Order.** Longest first, by the seconds the last full run took (`qemu_suites.times` in the work directory; a suite cut short keeps the run before's). Suites no run has timed go first, as they may be long.
- **Long suites.** A suite past half of one instance's part of the run goes as `runsuite <suite> share=K/N` requests, each running every Nth test (`launcher/test/suites.h`). Without the split, the longest suite alone would set the run's length.
- **A dead instance.** A suite that never completes, or no `BUILDID` answer after it, fails that suite, and a fresh instance takes the next one.
- **Verdict.** Every instance's log counts as one run: a test reported twice across them fails it, as in one log.

Each instance has its own `qemu-<n>/` folder for its flash, eFuse and console
log, numbered in boot order.

```mermaid
flowchart LR
    Times[("qemu_suites.times<br/>(cache)")] --> Image["QEMU image job:<br/>shell build"]
    Image -- "image + times" --> P1["part 1/4"]
    Image -- "image + times" --> P2["part 2/4"]
    Image -- "image + times" --> PN["part 4/4"]
    P1 -- "qemu_shard.1.json + logs" --> Merge["Every suite under QEMU:<br/>--merge-shards"]
    P2 -- "qemu_shard.2.json + logs" --> Merge
    PN -- "qemu_shard.4.json + logs" --> Merge
    Merge -- "seconds kept" --> Times
```

`--shard K/N` runs the Kth of N parts of that run, for N machines. Each part
plans the whole run for N times `--jobs` instances from the same times file and
takes its requests: each goes to the part with the fewest seconds so far. It
writes what it planned and ran to `qemu_shard.K.json`; `--merge-shards` reads
the parts' records and logs under `--workdir`, fails a part missing, a request
run twice, never or failing, gives the one verdict and keeps the seconds. CI runs four
parts, one instance per runner (`.github/workflows/qemu-tests.yml`).

## Parallel runs

Each `qemu_run.py --workdir` holds its own flash image, eFuse file and console
log; the build directory is only read. `run_qemu_tests.sh --build-only` builds
once for a driver that launches several. How many at once depends on whose
desktop it is, not on the runner.

## A QEMU with its bugs patched

Espressif's prebuilt QEMU has races that fail a correct image, for example
`LoadStorePIFAddrError` on an ordinary register access
([espressif/qemu#174](https://github.com/espressif/qemu/issues/174)).

Each fix is a file in `launcher/test/qemu/patches/` naming its upstream issue.
`patched_qemu.py` rebuilds the QEMU version ESP-IDF installs with them into
`launcher/build.qemu-xtensa/`; `qemu_run.py` uses it when present and prints
which QEMU it started. CI builds it once per version and patch set, cached.

| Host | QEMU a run uses |
|---|---|
| CI, and Linux after `patched_qemu.py build` | patched |
| Linux before that, and Windows | Espressif's prebuilt: a crash there can be QEMU's |

```sh
sudo apt-get install $(python3 launcher/test/qemu/patched_qemu.py deps)   # once
python3 launcher/test/qemu/patched_qemu.py build                          # minutes, once per QEMU version
```
