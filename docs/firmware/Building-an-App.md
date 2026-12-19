# Building an App

What an app is to the shell: the callbacks it fills in, when the shell calls
them, and how it gets into and out of the launcher list. The contract is
[`launcher/main/app/app.h`](../../launcher/main/app/app.h); the caller is the shell,
[`launcher/main/shell/`](../../launcher/main/shell). For the UI inside an app see
[`Building-a-Screen.md`](../ui/Building-a-Screen.md); for why the shell is built this
way see [`firmware/README.md`](README.md).

The first result is a new launcher entry. Put one `app_<name>.c` file in
`launcher/main/apps/<name>/`, give it a display name, and register it with
`APP_REGISTER()`. The build discovers the file; the shell calls `enter()`
when selected, `frame()` once per screen update, and `exit()` when leaving.
For a board-free first run of the existing firmware, use the
[README's host render](../../README.md#try-it-without-a-board).

An app is an `app_t` (not `const`: the registry links it through its own
`next` field) plus one `APP_REGISTER()` line. It is not a task or a process:
one binary, one address space, no isolation.

## Minimal app

`launcher/main/apps/<name>/app_<name>.c`: nothing else is edited, not
the shell, not `CMakeLists.txt`:

<!-- generated: app-hello-example check: python launcher/tools/gen/examples_doc.py --check -->
```c
/* Hello: the shell calls enter, frame and exit. */
#include "app/app.h"
#include "draw/draw.h"
#include "image/pixel/rgb565.h"

static void
yours_enter(void) { /* reset state */ }

static void
yours_frame(uint32_t dt_ms, const input_t* input) {
    draw_clear(RGB565BE(0x101010));
    draw_text(20, 20, "hello", RGB565BE(0xFFFFFF));
}

static void
yours_exit(void) { /* release what enter() took */ }

app_t app_yours = {
    .name = "Your App",
    .summary = "what it does",
    .enter = yours_enter,
    .frame = yours_frame,
    .exit = yours_exit,
    .home_gesture = true,
};

APP_REGISTER(app_yours);
```
<!-- /generated: app-hello-example -->

Name the `app_t` after the folder: `apps/yours/` registers `app_yours`. The
release symbol check finds a development-only app by that name.

To check a new `app_*.c` file without the ESP32 toolchain, run
[`check_app_sources.sh`](../../launcher/test/check_app_sources.sh) in Git Bash on
Windows or a terminal on Linux. It syntax-checks the hardware-facing
app sources with host stand-in headers; it does not run the app. A new app
appears in the launcher after a firmware build and flash. To make a separate
board-free preview of its drawing, declare a scene with the
[host render harness](../tools/Render-Harness.md#declaring-a-scene).

## The endpoints

| `app_t` field | Required | Called | Contract |
|---|---|---|---|
| `name`, `summary` | yes | - | launcher list text; `name` is also the sort key |
| `pack` | no (`NULL`) | - | `NAME` of the app's `NAME.pack.toml`: mounted while the app runs; its [render settings](../render/Render-Settings.md#the-render-asset) apply before `enter()` |
| `enter()` | yes | once, on launch | reset state, take memory from the app arena, `gfx_mode_enter()`. May have run before. |
| `frame(dt_ms, input)` | yes | every pass | draw and return. `dt_ms` is clamped to `FRAME_DT_MAX_MS` (250 ms). |
| `draw_band(row0, row1, target)` | no | each dirty transient band | required with `GFX_LAYOUT_BANDS` (gfx asserts it); after `frame()`, fill full-width rows `[row0, row1)` of `target`, row0 first. gfx replays the UI over them and sends the band. |
| `exit()` | yes | once, on leave | release what `enter()` acquired, `gfx_mode_exit()` included. Arena memory needs nothing: the shell empties the arena right after `exit()`. |
| `update(dt_ms, input)` | no | every pass, before `frame()` | state only; **no `draw_*` or `gfx_*`, no framebuffer**; a dev build asserts it |
| `invalidate()` | no | once per full-redraw request, before the next `frame()` | reset a draw cache the app keeps beyond the framebuffer |
| `home_gesture` | no (`false`) | - | `true`: shell owns the way home (edge swipe + hint strip) |
| `status_bar` | no (`false`) | - | `true`: reserve the [clock and battery strip](../ui/status_bar.md). Always on for `APP_KIND_SYSTEM`. |
| `diagnostic_json(out, len)` | no | dev builds, on a screenshot capture | write one JSON object; spliced in as the capture's `"app"` key |
| `console` | no | dev builds, at most once per frame, for a line under this app's own prefix | set with `APP_CONSOLE()`/`APP_CONSOLE_PTR()`; see [App-Commands.md](../cli/App-Commands.md) |

The shell calls the three required pointers without a NULL check.

## Registration

```mermaid
flowchart LR
    SRC["apps/&lt;name&gt;/*.c"] -->|"CMake glob<br/>CONFIGURE_DEPENDS"| LIB["libmain.a<br/>WHOLE_ARCHIVE"]
    LIB -->|"APP_REGISTER<br/>.init_array constructor"| REG["app_register()<br/>sorted linked list"]
    REG --> LIST["launcher list"]
```

- `app_register()` runs before `app_main()`, threading each `app_t` into a
  list through its own `next` field; no allocation, no capacity to exceed.
- It inserts in `name` order directly, so constructor order (link order)
  never shows.
- `WHOLE_ARCHIVE` is what keeps an app nothing references by name in the
  image. Without it the app vanishes from the list with no link error.
- Anything may read the registry: `app_list()` returns its head, and `next`
  walks it.

### Deregistration

There is no runtime deregister. The registry is fixed for the life of an image;
an app leaves by leaving the build:

| To | Do |
|---|---|
| remove an app | delete `apps/<name>/`; code, tests and artwork go with it |
| keep one out of release images | add `apps/<name>/development_only.cmake`; its presence alone does it (a comment saying why is all it holds) |

## Lifecycle

The shell's state machine (the launcher and a running app) is
in [firmware/Frame-Loop.md](Frame-Loop.md#the-frame-loop). An
app only ever sees the `Running` state; it leaves by home swipe
(`home_gesture`), PWR long-press (no `home_gesture`), or its own call to
`shell_request_exit()`.

What the shell does on each transition, in order: `shell_start_app()` on
launch, `shell_leave_app()` on leave (`shell/shell_apps.c`):

| Launch | Leave |
|---|---|
| `gfx_request_full_redraw()` | `exit()` |
| `display_restore_system_state()` | the app's `pack` released |
| `app_arena_enter()` | the systems' `app_exit` phase: scenes unloaded |
| `pack` mounted, then the systems' `app_enter` phase: render settings from it | `app_arena_exit()`: arena chunks freed, heap dropped |
| `enter()` | `display_restore_system_state()` |
| next pass: `invalidate()`, then the first `frame()` | `gfx_request_full_redraw()` |
| | launcher drawn and presented the same pass |

`enter()` always precedes the first `frame()`; `exit()` always follows the
last. The pass that leaves calls neither `update()` nor `frame()`, so the app
never sees the input that closed it.

## One pass of the frame loop

`shell_run()` reads input and clamps `dt_ms`, `shell_step_app()` decides
between leaving and stepping, `step_running_app()` picks one of the two shapes
below and `shell_present_unless_deferred()` presents for the first. The
engine systems' phases
([Engine systems](Frame-Loop.md#engine-systems)) run at the points
marked.

Without `update()`: the shell presents synchronously after `frame()`.

```mermaid
sequenceDiagram
    participant S as shell
    participant A as app
    participant G as gfx
    S->>S: read touch, buttons, orientation
    S->>S: leaving? then exit() and stop here
    alt band mode: GFX_LAYOUT_BANDS
        S->>G: queue the home hint, home_gesture only
    end
    S->>A: invalidate() if a full redraw is pending
    S->>S: the systems' poll phase
    S->>A: frame(dt_ms, input)
    A->>G: draw_* calls
    alt band mode: GFX_LAYOUT_BANDS
        S->>G: gfx_band_run(draw_band, ui_replay_band)
    end
    alt full-framebuffer mode
        S->>G: draw the home hint strip, home_gesture only
    end
    S->>G: gfx_present()
```

With `update()`: the previous frame is sent on core 1 while `update()` runs on
core 0.

```mermaid
sequenceDiagram
    participant S as shell (core 0)
    participant A as app
    participant G as gfx
    participant P as present task (core 1)
    S->>P: gfx_present_begin(), previous frame
    par
        S->>A: update(dt_ms, input)
        S->>S: the systems' update phase
    and
        P->>P: send dirty strips
    end
    S->>P: gfx_present_wait()
    S->>S: the systems' compose phase
    Note over S,G: a scene drawn at exactly half marks the frame expanded, so the UI bins for the present to replay
    S->>S: the systems' poll phase
    S->>A: frame(dt_ms, input)
    alt band mode: GFX_LAYOUT_BANDS
        S->>G: gfx_band_run(draw_band, ui_replay_band)
    end
    Note over S,P: shell_present_unless_deferred() leaves this frame to the next pass's gfx_present_begin()
```

The first pass after `enter()` skips the begin/update/wait half: nothing is
drawn yet. The shape that adopts it is a retained app that steps a
simulation in `update()` and draws the result in `frame()`.

## Input

`input_t` arrives in `frame()` and `update()`; an app polls nothing. The
button fields are `button_t`, from `input/buttons/buttons.h`.

| Field | Meaning |
|---|---|
| `pressed`, `released` | edges: true for one pass. What UI wants. |
| `down` | level |
| `x`, `y` / `press_x`, `press_y` | current (or last) position / where this touch began |
| `boot` | BOOT button, a `button_t`: `down`, `pressed`, `released`, `held` |
| `power` | PWR button. Comes from the PMU as events: use `pressed` (short) and `held` (long) only |

## Getting home

| `home_gesture` | Way home | Owned by |
|---|---|---|
| `true` | swipe in from the content's bottom edge (follows rotation); shell draws the hint strip | shell |
| `false` | PWR long-press (`power.held`); a short PWR press still reaches the app | shell, no hint |

`shell_step_app()` checks both before the app runs: `gesture_is_home_swipe()`
against the edge `shell_exit_edge_for_quarter()` names, or `power.held`. Leave
`home_gesture` `false` only when the app's own input is a drag near a screen
edge. An app with an on-screen way out calls
`shell_request_exit()` instead: the shell leaves before the app's next
`frame()`, exactly as it does for the two rows above.

## Rules

| | |
|---|---|
| Draw via `gfx_*`, or into `gfx_framebuffer()`, from `frame()` | yes |
| Animate from `dt_ms` | yes |
| Ask for another draw target in `enter()`: `gfx_mode_enter()` (bands, indexed) | yes, and `gfx_mode_exit()` in `exit()` |
| Set its own panel clock: `gfx_set_panel_clock_hz()` | yes, and never restore it |
| Call `gfx_request_full_redraw()` | yes, from anywhere on core 0 |
| Call `gfx_present()` | **no**; the shell presents |
| Loop, block or pause (`timing_sleep_ms`, `timing_yield`) | **no**; return promptly |
| Keep a second framebuffer | **no**; there is one |
| Any `gfx_*` call from `update()` | **no**; the buffer may be mid-send |

Expensive work belongs in `enter()`, not `frame()`. New permanent statics cost
every app heap. Bulk memory comes from the app arena; see
[App memory](#app-memory).

### App memory

The shell takes the app region from PSRAM once at boot, leaving at least
`APP_ARENA_SYSTEM_RESERVE_BYTES` for the system. Each visit starts with an
empty TLSF heap over that region. Nothing in it survives the visit.

| Call | Who | What |
|---|---|---|
| `app_arena_take(size, align)` | the app, usually in `enter()` | the next `size` bytes, or `NULL` when the rest cannot hold them; never an abort, so keep a fallback |
| `app_arena_mark()` / `app_arena_rewind(mark)` | the app | scope a shorter lifetime inside one visit; rewinding past what is in use asserts |
| `memory_alloc(bytes, MEMORY_APP)` / `memory_free(pointer)` | the app | independently freed visit buffers; allocation and size queries assert outside a visit |
| `app_arena_enter()` / `app_arena_exit()` | the shell only | create the heap before `enter()`; free arena chunks and drop the heap after `exit()` and the systems' `app_exit` |

<!-- generated: app-arena-example check: python launcher/tools/gen/examples_doc.py --check -->
```c
/* Arena: the shell reclaims app memory after exit. */
#include "app/app_arena.h"
#include "gfx/target/gfx_color.h"

#define BUF_BYTES (1024 * sizeof(gfx_color_t))

static gfx_color_t* buf;

static void
arena_enter(void) {
    buf = app_arena_take(BUF_BYTES, _Alignof(gfx_color_t)); /* NULL: run without it */
}

static void
arena_exit(void) {
    buf = NULL; /* nothing to free */
}
```
<!-- /generated: app-arena-example -->

The scenes an app loads live in it too
([Scene-Loading.md](../render/scene/Scene-Loading.md#ownership)): mark before
`scene_load()` and rewind after `scene_release()` to reuse their memory within
one visit.

Arena takes bump within chunks from `MEMORY_APP`; a take larger than
`APP_ARENA_CHUNK_BYTES` gets one contiguous chunk. Rewind releases whole
chunks after the mark and reuses the marked chunk's tail.

| Memory | Lifetime and placement |
|---|---|
| Arena | Nested bulk lifetimes; no free per take |
| `MEMORY_APP` | Visit-owned PSRAM; explicitly free independent buffers, including partial entry failures |
| `MEMORY_INTERNAL` | Hot working data; explicitly free on exit |
| `MEMORY_PSRAM` | System buffers; outside the app region |

Development builds warn by app name about app heap allocations left after
arena cleanup, and about internal or 8-bit heap loss across the visit.

### What the shell resets for you

On every launch and leave, `display_restore_system_state()`: the panel clock goes back to the system value
(`display_system_panel_clock_hz()`, the user's 80 or 40 MHz choice, kept in NVS).
The gfx mode is **not** reset; that is `exit()`'s job. Resolution logic:
`display/panel_clock.c`.

### Full redraw

`gfx_request_full_redraw()` marks everything dirty and latches a flag. At the
top of the next pass `shell_apply_full_redraw()` clears the flag and calls
`invalidate()`. A
request made inside `frame()` is served the following pass. The shell requests
one on launch, leave, an orientation change, a screenshot and a self-test run.
Implement `invalidate()` only for a cache gfx cannot see: per-row runs of
what the last frame drew, or the bounding box it covered in each band.

## An app is a folder

```
main/apps/<name>/
├── app_<name>.c      entry point: hardware, gfx, state ownership   (NOT host-portable)
├── scene_*.c         a hardware-facing render target the app hosts (NOT host-portable)
├── *.c / *.h         the app's logic                                (pure, host-tested)
├── ui/               one file per screen - see Building-a-Screen.md
├── tests/suite_*.c   its tests - SUITE_REGISTER, same self-registration
└── tools/            host tooling that touches ONLY this app
```

| Path pattern | Firmware | Host test runner |
|---|---|---|
| `app_*.c` | yes | no: compiled against stubs by `check_app_sources.sh` |
| `scene_*.c` | yes | no: same treatment as `app_*.c` |
| other `*.c` | yes | yes |
| `suite_*.c` | only `CONFIG_LAUNCHER_SELFTEST` builds | yes |
| `scope_perf.cmake` | only `--perf-scope` builds | no |
| `tools/**` | never | never |
| `development_only.cmake` | never; its presence keeps the whole folder to `CONFIG_LAUNCHER_DEVELOPMENT` builds | no (the folder's portable files still are) |

Tooling that spans an app *and* shell code lives in `launcher/tools/`, not the
app's `tools/`. An app reaches shell headers layer-qualified: `"gfx/gfx.h"`,
`"ui/ui.h"`.

## Verify

```sh
./launcher/test/run_tests.sh          # host suites
./launcher/test/check_app_sources.sh  # compiles app_*.c without a device
autana flash dev                      # then look for the app in the list
```

Boot logs `Ready, N apps registered`; launch and leave log `Starting <name>` /
`Leaving <name>` under the `shell` tag.

An app's `IRAM_ATTR` function needs the comment directly above it to give a reason and `IRAM budget: N B`; see [Internal memory map](../memory/Internal-Memory-Map.md#placement-rules-and-gate).

## Related

- [`Building-a-Screen.md`](../ui/Building-a-Screen.md): screens built on the `ui/ui.h` face inside an app
- [`gfx/README.md`](../gfx/README.md): draw targets, dirty tracking, the present path, the panel clock
- [`firmware/README.md`](README.md): why one framebuffer and one frame loop
- [`testing/README.md`](../testing/README.md): suites and runners
- [`Build-Variants.md`](../tools/Build-Variants.md): what release, dev and
  diagnostics builds carry, and which flag gates what
