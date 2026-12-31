# The host render harness: real drawing code, real pixels, no board

Rendering a firmware screen into an image on a laptop: how a scene is
declared, what its pixels are pinned to, the same scenes under QEMU, and
diffing any of them against a device capture.
[`testing/README.md`](../testing/README.md) is the host/device test split
this sits inside.

First [install a C compiler, CMake and Python and clone the
repository](../testing/Host-Tests.md#install-what-you-need); ESP-IDF and a board
are not needed. Run the `.sh` commands below from the checkout, in Git Bash on
Windows or a terminal on Linux. A **scene** is a named screen and fixture input
for the host renderer.

```sh
./launcher/tools/render/scenes/scene_viewer_render_host.sh    # the Sponza atrium
./launcher/tools/render/scenes/launcher_home_render_host.sh   # the home screen
```

Open `landscape.bmp` in `launcher/tools/results/render/scene_viewer/` or
`launcher_home/`; with Pillow installed there is a PNG beside it. The reference below explains how scenes are declared,
checked, and compared with device captures.

## Viewing a scene file

`scene_viewer.sh` renders a scene file headlessly; bakes, doc figures and
tests call it. To look at the same file interactively, use
[Loupe](https://github.com/jose-villegas/loupe), the frame debugger.

```sh
sh launcher/tools/render/scene_viewer.sh PATH.scene.toml --object NAME --frames 2 -o out.bmp
```

The viewer needs no app. It builds the scene file's pack with
`build_pack.py`, including its baked meshes and camera clip, into the harness's
results folder and selects it through `AUTANA_ASSET_DIR`. The scene file can
live outside the repository; its mesh and clip references resolve beside it.
Meshes must already be baked.

Repeat `--object NAME` to enable only those mesh renderers; omit it to draw
all authored renderers. An unknown renderer reports the available names.
`--camera NAME` selects a camera; omitted, the first camera on a path flies,
the one the references are traced along, else the first camera.
Stderr names the camera's path duration in ms.
The camera follows its own path at `--frames N` times `--dt MS` (defaults:
30 frames, 16 ms). `--view NAME` selects the render context's view, with
shaded as the default; an unknown name lists them. The names are the
`render_debug_view_t` table's in `render/context/render_context.c`. A debug view needs an enabled mesh.
With `--view cull`, `--counts FILE` writes one CSV row per frame of what the
cull kept and drew ([Culling.md](../render/frame/Culling.md#the-cull-seen));
without it, `--counts` is refused.

`--view boxes` draws what the renderer drew: each instance's root box under its
model matrix, one hue per mesh. `--set boxview.copies=2` keeps only meshes drawn
more than once; edges behind the drawn depth are left out, and
`--set boxview.behind=1` dims them instead (2 draws them in full).

`--view probes` draws the scene's [probe grid](../render/frame/Light-Probes.md)
over the picture; `--set probeview.size=N` sets each sphere's radius in
hundredths of the grid spacing. `--set skin.albedo=1` lights every skin as
white, so its colour is the light alone, and `--set skin.direct=0` leaves out
the realtime lights, so a skin takes only its ambient or probe light.

`--set owner.name=value` sets any registered tunable before drawing; repeat it
for several values. Invalid names, values and ranges fail the render.
`--set render.FIELD=value` sets a render setting instead, as a pack's
`.render.toml` would (`render.lod.tolerance_px=4`); FIELD is a dotted name of
[`RENDER_SETTINGS_FIELDS`](../../launcher/main/render/settings/render_settings_default.h). A harness
that links no renderer refuses it.
The viewer compiles hot tunables live. `--tunables` prints every registered
tunable with its default and range on stderr. It exits without rendering.

`--size WxH` fixes the internal render resolution through a one-step ladder;
the output still has the panel's dimensions. Each render axis must fit the
panel framebuffer, 368 by 448.

`--quarter 0|1` selects portrait or landscape (default: landscape), and
`--panel` writes the panel's native orientation. `-o FILE` saves the final
frame as BMP; without it the BMP goes to stdout. `--video FILE.avi` also saves
every frame through the shared harness's video writer. `--deps` compiles
nothing and prints what the viewer is compiled from: a `flags` line, then the
compiler's `-MM` list.

## Images in these docs

The CPU and GPU stages own the files under `docs/images/`, run from the
repository root. `launcher/tools/render/doc_images_demo.sh` makes the demo's
bake comparisons, view clips, fidelity and import sheets and CPU tables through
`scene_viewer.sh`, selecting one renderer with `--object NAME`.
Run alone, it needs `PYTHON` set to an interpreter with Pillow and NumPy.
`render_doc_images.sh` passes it the demo scene file and `OBJECT`, the object
name of the scene's fitted renderer.
The CPU stage makes the launcher's and the UI toolkit's images, runs each app's
`tools/doc_images.sh` for the app's own, and runs the [declared producers](Doc-Figures.md):

```sh
./launcher/tools/render/render_doc_images.sh           # rewrite images and tables
./launcher/tools/render/render_doc_images.sh --check   # report which would change
```

It needs host C and C++ compilers, Python with Pillow and numpy, and ffmpeg
for the comparison videos. The demo's scratch bakes go through `scratch_bake.py`,
which fetches any bake `launcher/bakes.lock` holds and bakes only the rest.
Those need the pinned meshoptimizer submodule:

```sh
git submodule update --init --depth 1 third_party/upstream/meshoptimizer
```

The demo image script needs the packages in
`launcher/tools/r3d/requirements.txt`. Demo source models live in
`launcher/demo/*/source/` under Git LFS; fetch them with
`git lfs pull --exclude=""` before a reference render. The CPU workflow caches
the LFS objects.
A render failure prints the failed command and the tails of its work logs,
including logs inside bake directories.
CPU `--check` renders into `launcher/tools/results/doc_images/out/cpu/`
and compares decoded pixels with `compare_images.py`, never bytes: another
Pillow can write different bytes for the same pixels. It prints
`same` or `changed` per image, and `orphan` for a file nothing makes.
A step that fails loses only its own images: the rest are still compared, the
step is printed as `failed`, and the exit is 3.
`--orphans` renders nothing and reports an image whose name no script
mentions, whole or as a loop's name ending in its variable (`name-$key`); the Comment Rules workflow runs it on every pull request. The
`doc-images` workflow runs it on pushes to main that touch `launcher/` or
`docs/`, and opens one pull request when an image or table changed. When some
steps fail it still refreshes the rest, then ends red naming the failed steps.

### Refresh pull requests

Every workflow that opens a refresh pull request pushes its branch and opens it
as a GitHub App, so its checks start; with `GITHUB_TOKEN` they would not. The
App is installed on this repository only, with Contents and Pull requests read
and write. Its ID and private key are `secrets.DOC_REFRESH_APP_ID` and
`secrets.DOC_REFRESH_APP_PRIVATE_KEY`; without them the run fails.

CPU and GPU image refreshes merge automatically once the required checks pass,
unless a render step failed. The ESP-IDF refresh and the Mermaid pin need a
manual merge.

| Image | Shows |
|---|---|
| `overview/launcher-home.png` | the launcher listing the release build's apps, read from the app folders |
| `overview/boot-launcher.webp` | a power-on: boot dissolving into the launcher at its own timing, the board then rocking; a fade closes the loop |
| `ui/*.png` | each face example in its states, and the States tables of `docs/ui/` (`ui_examples_render_host.sh`, `ui_examples_doc.py`); source uses the [usage example rule](Generated-Files.md#usage-examples) |

### Flight videos

The README's Bistro and Sponza clips show the whole camera path, one image
pixel for each rendered one. The same render at full size and the path's own
speed is an MP4, too large for git's history: it is an asset of the
[`videos` release](https://github.com/jose-villegas/autana/releases/tag/videos),
which the `doc-images` workflow replaces on each run on main. A browser
downloads a release asset, so the Pages build copies both to pages that play
them; a new render shows there from the site's next build, a day at most.

| Video | Plays at | Shows |
|---|---|---|
| `bistro-flight.mp4` | [flights/bistro](https://jose-villegas.github.io/autana/flights/bistro.html) | the Bistro street's path, textured |
| `sponza-flight.mp4` | [flights/sponza](https://jose-villegas.github.io/autana/flights/sponza.html) | Sponza's flythrough, textured |

Measured CPU tables are refreshed with the images. `doc_images_demo.sh` and
the dynamic-resolution report write one Markdown table per block name into
the output tree's tables folder. The shared writer replaces the body between
an HTML comment containing `generated: NAME sha256=HASH` or
`generated: NAME check: COMMAND` and one containing `/generated: NAME`,
preserving the document's other text and line endings. Names use lowercase
letters, digits and hyphens and are unique across documents. The SHA-256
covers the body, including its boundary newlines, with CRLF normalized to LF.
A generator that CI reruns hands the writer its check command instead, which
starts with `python`, `python3` or `sh` and fails when the block is stale;
that marker never changes on regeneration, so two branches that each
regenerate the block do not conflict on it.
`scripts/gates/check_doc_generated.py` discovers tracked Markdown blocks and
fails on a body hash mismatch, a check command that exits non-zero from the
repository root, or malformed boundaries, without rendering.
Change a measurement's source or generator and regenerate its block; a hash
verifies recorded content, while the render check detects stale measurements.
The image script rewrites blocks by default; --check reports
changed doc-path#block-name and exits 1. The refresh PR includes changed tables
and images together.
The writer refuses a table whose mean dE76 against a reference (its Mean dE76
columns) on a row of the same table it already holds passes both
`DE_JUMP_RATIO` times and `DE_JUMP_MIN` over the published value
(`generated_blocks.py`): a figure drawn at the wrong pose scores several times
worse, and the refresh fails instead of publishing it. A change meant to raise
it regenerates the table itself, with
`generated_blocks.py --tables DIR --accept-reference-jump`. `render_doc_images.sh --stage gpu` rebuilds fitted comparisons and sweeps in
the WSL CUDA environment; the board stage consumes a board capture. Both use
this writer. A full GPU stage refuses to start unless Mitsuba traces its
reference sets on `cuda_ad_rgb`; under WSL 2 that needs the OptiX library
`launcher/tools/r3d/optix_env.sh` names (r3d README, "Reference on the GPU").

`--stage board` takes one `--capture PATH` per board run of
`run_sponza_perf_suite`, all from the same diagnostics image, and uses the
median of the bake's row; `--check` reports without writing.
It rejects a capture without that row, missing or repeated per-pose timings, failed
suites and mismatched build identities, and rewrites the board tables and
`launcher/tools/r3d/board_cost_weights.txt`. Refresh the GPU stage after the
weights change. `--build-commit SHA` accepts a capture from that commit while
the firmware sources still match.

GPU images live under `docs/images/render/gpu/`; CPU checks leave that stage
to its own `--check`. GPU `--check` verifies the saved full run and its input
fingerprint without fitting again. `--smoke` writes only scratch data.
`--stage gpu --inputs` prints that fingerprint and runs nothing; it needs
Python meeting `scripts/lib/python-min-version` (standard library only), a C
compiler and the tree, with no GPU, LFS objects or bakes.
It is a SHA-256 over what the stage's output is made from, each found from the
code rather than listed:

| Input | Found by |
|---|---|
| Python the stage runs | tokens and import bindings in `bake.py`'s closure of `doc_stages.py` and each script its code names by path |
| Native code and requirement pins | `bake.py`'s rules for that closure |
| Other files that code names | string paths resolving to tracked files, such as `board_cost_weights.txt` |
| The host renderer | `scene_viewer.sh SCENE --deps`: its compile flags and the compiler's `-MM` list (sources and project headers, excluding system headers and compiler identity/version) |
| The scene | the scene file, non-bake pack entries, and the key and locked bytes of each bake in `launcher/bakes.lock` |

A comment or blank-line edit in the Python leaves the fingerprint unchanged.
The stage's work folder is named by it, and its saved `source.json` holds it
and lists every input.

The fingerprint decides whether the stage runs, not what it remakes. Each
start, reference set, fit and bake is kept in the bake cache under a key of its
own inputs, so a run remakes only what changed. A key the run asks for twice is
made once.

| Result | Key | Folder in the bake cache |
|---|---|---|
| Reference set | `bake.py`'s reference key | `reference/<key>/`, shared with `bake.py bake` |
| Start | `bake.py`'s start key, and the code in `doc_stages.py` that makes it | `doc/<digest>/` |
| Fit, sweep point or look | `bake.py`'s fit key for the point's recipe and the start's bytes, the cost model when the point weights it, and the code | `doc/<digest>/` |
| Path scoring references | `bake.py`’s held-out key | `reference/<key>/` |

A `doc/` folder also holds the steps recorded by the run that made it, which
the bake-steps chart shows. Measures, sheets and the occlusion map run every
time.

The `doc-images-gpu` workflow fingerprints inputs on every main push.
Changed images remain pending until the board night ends; pushes do not render.

The render starts when the scheduled [nightly](../../launcher/tools/perf/README.md#nightly-scoped-chain)
run completes, whatever it reported, so it never runs while the night waits for the GPU;
a dispatched nightly starts no render.
Bakes that land during the day render after the next night.

The doc-images GPU stage waits for active board locks, then takes heavy and runs to completion.
A board claimed between these steps waits for heavy before building.
Human reservations do not block the GPU stage.

`scripts/lib/local_schedule.py` stops a stage's process tree once no task,
bake or reference pose has finished for `GPU_STAGE_PROGRESS_SECONDS`, and in any case after
`GPU_STAGE_HANG_SECONDS`. A dispatch starts at once and keeps the board-lock
wait; `force` controls freshness independently.

The images are current only when the newest unexpired record from main is a rendered record for this fingerprint. A
failed attempt is a record too, so a newer failed one makes them stale
and the next run renders again.

A dispatch with `force` bypasses both record checks. The hosted lookup defers
to the GPU gate while another run of this workflow on main is unfinished.

The gate holds the concurrency group, then checks only the latest record.
Refresh jobs queue instead of replacing each other (`queue: max`). A run
renders its trigger commit even after main moves; the refresh branch is built
on main's head without the files main has deleted since, and inputs changed since render after the next night.

The first refresh step, `scripts/ci/gpu_refresh_gate.sh`, is the flowchart's
GPU half, persisting `GPU_ENV` through `GITHUB_ENV` for later steps.

```mermaid
flowchart LR
    Fingerprint["Hosted input fingerprint"] --> Flight{"Another run in flight?"}
    Flight -->|yes| Refresh
    Flight -->|no| Latest{"Latest main record rendered<br/>and matches?"}
    Latest -->|yes| Skip["Doc images current"]
    Latest -->|no or force| Refresh["gpu_refresh_gate.sh<br/>holds GPU concurrency group"]
    Refresh --> Check{"GPU runner's fingerprint matches hosted?"}
    Check -->|no| Error["Fail with both fingerprints"]
    Check -->|yes| Again{"Latest main record rendered<br/>and matches?"}
    Again -->|yes| Skip
    Again -->|no or force| Render["Render"]
    Render -->|success| Push["Push changed images to the refresh branch"]
    Push -->|success or nothing changed| Recorded["Record rendered inputs"]
    Recorded --> Publish["Sync or close refresh PR"]
    Render -->|failure| Failed["Record failed inputs and run URL"]
    Push -->|failure| Failed
```

The record comes before the pull request calls, so a failed API call after the push
leaves the run red but the inputs current. GitHub writes retry a request that never
reached the server, such as a TLS handshake timeout.

A rendered record means rendered, not merged: closing a refresh PR leaves
these inputs current until they change or a dispatch uses `force`.

A failed record leaves inputs not current, so the next eligible nightly or dispatched run
renders again. Retention is set in `doc-images-gpu.yml`.
Runs open or update "docs: refresh GPU-rendered images" on
`feature/refresh-doc-images-gpu`, and log GPU memory use.

Inputs outside the fingerprint include compiler identity/version and system
headers, the GPU environment (its Python, CUDA, drivers and ffmpeg), the
workflow file and `run_doc_gpu.sh`. `scene_viewer_render_host.sh` and
`render_scene.sh` count only through their `--deps` output. Changes outside
the fingerprint need a dispatch with `force`.

The stage-start guard checks WSL and Windows host available memory.
[`process_budget.py`](../../launcher/tools/r3d/process_budget.py) owns the
floors and reads each worker kind's estimate from
[`admission_estimates.toml`](../../launcher/tools/r3d/admission_estimates.toml).
Estimates decide scheduling, never a baked byte, so neither file is in any
bake key's code: a new measurement never re-keys a bake. Later admission projects each active worker's
not-yet-resident allocation onto live WSL, GPU and cgroup memory, bounded
by CPU affinity. A task can run alone when the floors hold; additional
workers need room for their reservations. Smaller eligible tasks can pass
larger waiting tasks. A start, a fit and a reference trace each reserve
their measured peak plus a tenth, GPU memory included. Where WSL holds only
one start, nothing runs beside it, and on a 6 GiB GPU a fit waits for a
trace to end. Admission and worker peaks are logged.

[`task_executor.py`](../../launcher/tools/r3d/task_executor.py) samples NVML on a daemon thread.
Failed or stale queries pause admission with rate-limited warnings.
Workers keep running and are reaped; fresh samples resume admission.

A missing NVML library or a gone GPU fails the stage immediately. A query
stall fails after `GPU_QUERY_FAILURE_SECONDS` only when tasks are queued
and no workers remain active.

```mermaid
flowchart LR
    Start[Stage-start memory guard] --> Ask[Ask for every start, reference set and bake]
    Ask --> Kept{Key done in the bake cache?}
    Kept -->|yes| Result[Kept result]
    Kept -->|no| Admission{Live memory and core admission}
    Admission --> Worker[Spawn worker]
    Worker --> Kind{Task kind}
    Kind -->|Reference set| Poses[Render reference poses in the main process with bounced light, else in a pool within budget and live memory]
    Kind -->|Start, fit or bake| Made[Make it and its steps into the cache]
    Poses --> Result
    Made --> Result
    Result --> Ready[Variant inputs linked once its start and references are kept]
    Ready --> Fits[Ask for independent fits]
    Fits --> Kept
    Result --> Ordered[Consume results in recipe order]
    Ordered --> Measure[Queue measurement with priority]
    Measure --> Admission
    Kind -->|Measurement| Outputs[Ordered tables and sheets]
```

Sweep result records are the resume markers. A worker failure prints its
traceback, kills the other workers and fails the stage. SIGTERM kills the
workers too; workers die with their parent.

Reference poses render one after another in one process: on the GPU a launch
fills the device, and on the CPU Mitsuba's threads trace one pose on every core.
`worker reference_poses` reports `pose_peak_pss_bytes`, the process's largest
end-of-pose PSS sample from Linux `smaps_rollup` (zero where unavailable).
Bake and visibility sampling are serial.

The rest belong to apps, and each app's `tools/README.md` says what its
images show.

---

The firmware's drawing code compiles on a host, so a screen can be rendered
into an image without a flash cycle. A **scene** is one thing to render: it
names the translation units it needs, the quarter turn, how many frames to
draw, and what synthetic touch to feed them.

```sh
./launcher/tools/render/render_all_scenes.sh          # every scene, and the standing check
./launcher/tools/render/scenes/post_ui_render_host.sh        # one scene, into its own results/render/
./launcher/tools/render/scenes/launcher_home_render_host.sh -o /tmp/home
```

Each writes a 24bpp BMP per declared render, plus a PNG beside it when
Pillow happens to be installed. Output lands in `results/render/<scene>/`
under whichever `tools/` folder owns the scene, which is gitignored.

**This is for correctness and code shape, never for cost.** Host wall-clock
is not a perf oracle: an x86 laptop's timings say nothing about what the
work costs on the chip, and even instruction counts only answer whether
work was removed (see
[`../notes/Debugging.md`](../notes/Debugging.md#performance-seems-off)).
Time a change on the device, or under QEMU's `--icount` for counts.

## Declaring a scene

Two files, the same declare-then-source shape a report script uses:

- **`<name>_render_host.c`** defines one named `frame_provider_t`; see
  `launcher/tools/render/render_host.h` for the fields: a setup hook that runs
  once after `gfx_init()`, a draw hook that runs once per frame, and an
  options hook taking whatever arguments the harness did not recognise.
- **`<name>_render_host.sh`** declares `scene_name`, `scene_sources` and
  `scene_renders`, then sources `launcher/tools/render/render_scene.sh` and calls
  `render_scene_run "$@"`. Everything else (finding a compiler, building,
  checking each image, converting to PNG) is that one procedure. A scene that
  reads asset packs also declares `scene_assets`, the folders whose roots
  `build_pack.py` writes as packs beside the renderer; a folder with no asset
  roots fails the build.

CMake's `autana::render_host_core` supplies the host frame loop on top of
`autana::render_engine`: drawing, assets, tune, jobs, the frame recorder and packages, with no `main()` and no
allocation hooks. `launcher/tools/render/engine_sources.cmake` owns that list, and
`run_tests.sh` reads it with `cmake -P`.

`scene_target=render_host` selects `autana::render_host`, adding the renderer that
`launcher/main/renderer_sources.cmake` lists, and answers `display_quarter_now()`
(`display/display.h`) with the run's quarter (`render_host_quarter.c`); a `render_host_core`
consumer defines its own. The scene-file provider is `scene_target=scene_provider` (`scene_viewer.c`).
UI scenes link `render_host_haptics.c` for device-free `haptic_pulse()` calls.

A host consumer adds `launcher/tools/render` with `add_subdirectory()` and links
the chosen target. Its interface sources compile with the consumer's defines;
package libraries supply their own targets.

`autana_render` builds a host DLL or shared object instead. Loupe calls its
one export, `autana_render_library()`, and checks the interface number,
table size, ordered signatures and layout against `render_library.h` before
calling a slot. Set the pack folder before opening a run. One loaded image
has one host: close the run and free its checkpoints before the next open,
and call `render_library_shutdown()` before the last unload.

`scene_set_view_pose(&pose)` copies a world pose for the
active camera's lens in every debug view. Pass `NULL` to return to the
camera. Entering and leaving flight cut automatically; for a jump between
poses call `camera_cut(camera_active())`. The debug observer still controls
the second draw. Directors, constraints and animators keep running. A distant
actor seen close up in flight keeps the scene camera's animation cadence.

`render_context_depth()` hands out the drawn frame's depth, 16 bits a pixel, with its size, pitch
and scale (`render_depth_t`), to test a mark over the picture against what was drawn. It is there
exactly when `render_context_info()` has a `kept` view: as long as the raster holds the last drawn
picture, so also on a still frame that redraws nothing, after a restore and after
`stream_forget()`. Before the first frame, after a camera cut or a close, and on a generated frame
its pixels are NULL, and a caller draws its marks untested.

A backdrop's pixels read as twice their depth. In a debug view that draws a second view, such as
the cull view, the depth is that view's, from `render_context_observer_pose()`.

Declare each slot once in `RENDER_EXPORTS`. A changed signature, order or
meaning needs a new `AUTANA_RENDER_INTERFACE` and a matching consumer.
Keep the first two words fixed. For shared structs list each accessed
field in `render_layout`, including nested fields and the enum values the
consumer interprets. Include size and alignment for values and storage
the caller supplies, not private tails behind borrowed pointers. Bump the
interface for an incompatible layout. The number of debug views is not part
of it: a consumer lists them by calling `render_context_debug_view_name()`
from `RENDER_DEBUG_VIEW_SHADED` up until it returns NULL. Run `ctest --test-dir build/render-host`
after the standalone build to check loading and reopening.

Scene builds use CMake under their output folder. `--deps` reads a temporary
build's compile database without compiling or leaving output files.
The standalone compile check is
`cmake -S launcher/tools/render -B build/render-host && cmake --build build/render-host`.
It also compiles the headers `tests/render_host_cxx_check.cpp` includes as C++20,
as a C++ consumer does.

The script selects `<scene_name>_provider` with `RENDER_HOST_PROVIDER`;
`scene_provider` overrides the symbol, and an empty value builds
`render_host.c` without `main()` as a library.

```mermaid
stateDiagram-v2
    direction LR
    state "render_host_open" as Open
    state "render_host_step" as Step
    state "render_host_close" as Close
    [*] --> Open
    Open --> Step: run opened
    Step --> Step: elapsed time and input
    Step --> Close: judge warm-up frames, write outputs
    Close --> [*]: give back the scene, pack and framebuffer
```

If [`render_host_open()`](../../launcher/tools/render/render_host.c) returns false,
`exit_code` carries the command's result.

`render_host_save()`, `render_host_restore()` and `render_host_checkpoint_free()`
retain frame history in host and development builds. Saving can return NULL
on allocation failure. Checkpoints remain reusable within the open run, and
`render_host_checkpoint_bytes()` gives the memory each holds.
`render_host_image()` exposes the whole converted frame (bottom-up BGR rows,
width, height and row stride, in the BMP's row layout; `--crop` writes only a
part of it) for comparisons and viewers.

| Owner | Carried state |
|---|---|
| Host loop | Frame index, elapsed time, input, drawn box and output pixels |
| Scene | Animation playheads and poses, transforms, world caches, cameras, skin output, lights and each copy's level of detail |
| Render context | Raster scratch and upscale maps, split feedback, frame-generation pictures and costs, resolution controller and debug views |
| Graphics | Presentation flags, dirty regions, framebuffers, half picture and seams, indexed image and palettes |
| Tunables | Values and owner generations |

One checkpoint captures engine state; provider statics are excluded. Restore
returns false if captured allocations changed or a lent scratch is too small.
Keep loaded scenes, component allocations and the presentation mode alive.

Pointer guards cannot detect a free followed by a reallocation at the same address.

Restoring rewinds inputs, retained pictures and measured costs, without
rewinding output files or the wall clock. Timed choices (frame generation
and predicted resolution) replay only as exactly as their clock.
Byte comparisons use frame generation off and a fixed or declared size.

The view pose is live input. Restoring a checkpoint across the two view
modes cuts on the next draw in either direction, without replaying the flight.
After a flight the scene state is exactly what stepping the scene camera
would have produced. The drawing's level picks and resolution settle again,
so a sought frame need not match an uninterrupted run pixel for pixel.

A scene script's renderer (`render_scene.sh`) has no wall clock: its
`timing_now_us()` is the frame's elapsed time, so the same command draws the
same pixels on every run and machine. Drawing then costs no time, so frame
generation, dynamic resolution and settling choose differently from the board.
A program linking `render_host` itself
reads the real clock unless it defines `TIMING_SIMULATED`.

`stream_render.sh --stream FILE --check -o out.bmp` redraws a frame recording
with packs from `AUTANA_ASSET_DIR`. It reports each drawn CHECK and fails on
a differing picture. Without `--frames`, it draws the whole recorded stream.
The `autana::stream_provider` library also accepts live bytes through `stream_feed()`,
drawable between feeds: a feed may move the stream's bytes, so a decoded mesh keeps copies, not pointers into them.
A host recording accepts `--record-keyframe-every N` to set its restart interval.
Replay draws forward from a full keyframe snapshot and warps generated frames
through their recorded views.

Each draw receives a `provider_frame_t`. The optional `frame_count` hook
sets the default count after provider options. Optional `path_ms` and `seek` hooks
expose a provider's path duration and camera cuts; a run with `path_ms` prints
`RENDER path_ms=<n>` on stderr after setup. The scene-file provider
seeks its animators and clears render history at a cut. An optional
`render_context` hook returns the context a provider draws through, so a
caller can switch debug views; providers without one leave it NULL.
An optional `teardown` hook gives back what `setup` took; `render_host_close`
calls it, then frees the framebuffer, so one process can open a run again,
even of the same scene id from another pack folder.

An engine scene lives in `launcher/tools/render/scenes/`; an app's scene lives
in that app's own `tools/`, so nothing in the engine's tooling names an app.
`render_all_scenes.sh` finds both by name, so a new scene is one pair of
files and deleting an app deletes its scenes.

An app's scene script may find its app's sources instead of listing them:
collect every `.c` in the app folder outside `tools/` and `tests/`,
excluding `suite_*.c`, and list only the shared engine and host-shim
sources by hand, so a new source file needs no edit to the script.

The host composes active scenes before each provider draw. Scene-file providers
draw through the scene manager; stream providers replay recorded drawing commands.
Without the scene manager, composition is a no-op.

Each line of `scene_renders` is `<label>|<arguments>|<width>x<height>`,
optionally followed by flags: `|nopin`; `|nopacks`, which runs that
render with an empty pack folder to show what the scene draws when its packs
are missing; and `|crop`, which keeps only what the frame drew plus the
scene's `crop_margin` (`render_host.h`), telling the background by the colour most of
the frame's border shares. The declared size is checked against
what the binary reports it wrote, and a cropped render must fit inside it. That
is what makes the sweep a check rather than a picture nobody looks at
twice. What a render wrote to stderr is also kept beside its image as `<label>.log`,
for a scene that reports a measurement, as the UI examples' tap does.

## Frames, input and orientation

`.frames` is at least two for anything built through microui: a window is
clipped to the rect it had on the previous frame, and `ui_pointer.c`
holds a press back a frame for hover, so a settled screen is
never the first one. Touch is declared as `render_input_step_t` entries in
**panel** coordinates: where a finger lands, not where the rotated canvas
puts it, each holding until the next, so the harness derives the
pressed/released edges rather than the scene restating them.

An image comes out the way the board is READ at that quarter (448x368 for
a landscape one) unless `--panel` asks for the framebuffer the way the
panel holds it, 368x448. render_diff compares in that second shape, and
turns a device capture back to it first.

A scene that leaves gfx in band mode is refused rather than rendered: the
band ring retains no frame to read back, the same reason a device capture
refuses one.

Every `draw()` is also a frame to the frame watch (`render_watch.h`), which
judges it by the board's rule; see
[Performance and budgets](../testing/Performance-and-Budgets.md#the-frame-watch-as-a-gate). A scene
declaring fewer frames than a warm-up and a window goes on drawing past its
image until it has them, so every scene is judged at rest; its pixels and
pins do not change. A finding fails the render: a heap site's `FRAME_WATCH`
line carries an `addr2line` command naming it, a stdout one shows what that
frame printed. Each render reports `watched <scene>/<render>: N frames
judged`.

## What each scene's pixels are pinned to

An image of the right size can still be the wrong picture, so every render's
content hash is pinned in a `<scene>_render_baseline.txt` beside the scene
that owns it, and `render_all_scenes.sh` fails on a change to the pixels.
Every render is bit-identical from run to run, which is what makes this
worth pinning at all.

Hashes rather than committed images: this repository commits a binary only
as a generator's input, and a rendered frame is neither that nor something
anyone reads a diff of. A render with no pin yet says `(not pinned)` and
passes, so a new scene is not blocked on one.

**A pin only holds where the pixels are integer-exact**, since CI renders on
a different compiler and C library than anyone's desk. The self-test report
and the home screen are pinned: `draw.c` does no float maths.
The boot animation is pinned as well: its slerp uses host-exact arithmetic
with floating-point contraction disabled. A render that is not integer-exact
ends its line with `|nopin` and is checked for its declared size alone (`scene_pin=0` does
the same for a whole scene). Anything that formats a `double` for display
or rasterises in float belongs there. A scene whose pin can fail for a
reason nobody changed teaches the reader to ignore the pin.

Every scene is linked against the maths library regardless, last on the
line: the Windows toolchains fold those functions into libc, so a scene that
needs one links clean on a laptop and fails only on Linux.

```sh
./launcher/tools/render/render_all_scenes.sh --update-baseline   # re-pin, deliberately
```

Re-pin only after looking at the images and agreeing the pixels should have
changed. The failure names the file to look at and the command to run.

## Video

A BMP is one frame. `--video PATH` (`render_video.h`/`.c`) appends every
drawn frame instead, into an uncompressed RIFF AVI, so motion, a
transition, or a scene's settle time can be judged without a flash cycle,
the same reason the rest of this harness exists. The frame rate is
`1000 / --dt`, exact as a rational, not rounded. `-o` keeps working
unchanged alongside `--video`, or on its own.

`--poses FILE` writes one CSV row per saved frame of where the active camera
stands: `frame,ms`, its world position and rotation quaternion. A `--video`
run writes them to `PATH.poses.csv` and refuses `--poses`, so every video can
be held to the poses of the reference it is scored against.

`--ids DIR` saves each frame's ID map and `entries.json` from an ID view such
as `--view triangles`. It writes the pose log to `DIR/capture.poses.csv`, also
when recording video, and refuses an explicit `--poses`.

`--camera-poses FILE` drives the active camera from a source-frame poses file.
Its size must match the upright raster size. Each pose supplies one frame.
When provided, `--frames` must equal the pose count.

```sh
./launcher/tools/render/scenes/boot_anim_render_host.sh --video   # every scene's script takes this,
                                                     # writing <label>.avi beside <label>.bmp
python launcher/tools/render/check_avi.py out.avi ...      # re-reads the header and index and
                                                     # checks frame count, size and rate agree
```

A RIFF AVI 1.0 file keeps its size in a 32-bit field, so a run whose
video would pass 4 GB is refused before anything is drawn, with the frame count
that does fit stated in the refusal; `render_host_video_frames_fit()` gives
an open run that count, and a run stepped past its `--frames` stops its
video there with an error. `--video` never changes what a scene's
BMP pins: the same bytes are written whether or not it is given, so it adds
no baseline of its own.

A scene animates a `--video` run the way it animates any multi-frame
render: `boot_anim_render_host.c`'s `<now_ms>` is where the first frame
starts, and each later frame adds that frame's own `elapsed_ms` to it, the
harness's usual per-frame schedule. Like every other render this harness
writes, a video's frames are drawn from a scene's own fixture data, never a
reading from any board.

## The second backend: the real image under QEMU

The same scenes, the real Xtensa binary. `test/run_qemu_tests.sh` builds an
image that boots into the shell rather than running its suites, and its
console answers `screenshot` with the frame, the board tool's own protocol,
over a socket instead of USB.

```sh
./launcher/tools/render/render_qemu.sh -o /tmp/q \
    --row "<first row>" --row "<second row>"     # capture, then diff
./launcher/test/run_qemu_tests.sh --touch down,128,224 --touch up,128,224 \
    --screenshot /tmp/after_tap.png              # tap a row, capture the app
```

A capture takes about a minute and a half after the build, needs no board
and no lock, and any number of runs go at once. `render_qemu.sh` reads the
quarter from the capture's own sidecar, renders the home screen on the host
at that quarter, and diffs the two with the shell's chrome masked. The rows
have to be stated: only the image knows what registered itself, and its
console reports how many, never which.

**A touch goes in as a level, not an event.** `TOUCH <down|up> <x> <y>` on
the console reaches `touch_inject()`, which leaves a sample the polling task
reads ahead of the controller. With no controller answering there is nothing
else to read. That is enough to open an app and photograph it, which is the
only way to see a screen whose app cannot be linked on a host at all.

**Two limits worth knowing before comparing anything.**

*`dt` is real elapsed time.* The image runs its own frame loop against a
clock, so a QEMU run cannot reproduce a scene's declared frame schedule.
Only a screen that has SETTLED (one whose picture does not depend on how
many frames it took to get there) compares pixel-exact with a host render.
The home screen is such a screen. A scene stepped a fixed number of frames
for its animation is not: the same step count does not mean the same
accumulated time.

*Orientation comes from the injected IMU.* Until an `IMU` line
(`qemu_run.py --do "tilt ..."`) says otherwise, the stand-in reads upright
and still; set the pose before comparing at a given quarter.

## Diffing against a capture

```sh
autana screenshot -o shot.png                                # --dev build only
./launcher/tools/render/scenes/post_ui_render_host.sh -o /tmp/post
./launcher/tools/render/render_diff.sh shot.png /tmp/post/landscape-panel.bmp \
    --mask build_mark --mask home_hint --out /tmp/diff.png
```

It reports the first differing pixel, how many differ, and writes an image
with the differences in red and the masked regions in blue. Exit status is
0 only when nothing differs. Either side may be a host render, a QEMU
capture or a board capture.

**Orientation is declared, never guessed.** A capture's sidecar records the
turn its image was given (`image_turn_quarter`), and render_diff undoes it,
so a default `autana screenshot`, a `--framebuffer` one and a QEMU capture
all compare. The sidecar's `orientation_quarter` says which rotation the
shell used and is reported, not applied. A render in the read orientation
must say `--quarter-a` / `--quarter-b` or it is refused rather than turned
on a guess.

**Masks cover what the shell draws and a scene does not**: the development
build's corner mark, the swipe-home strip. They are declared per quarter in
`launcher/tools/render/render_masks.json` and named on the command line. If that
chrome moves, that file has to move with it.

## Comparing two revisions

```sh
./launcher/tools/render/render_compare.sh --script <host-render-script> \
    [-o DIR] [--clear RRGGBB] [--video [--fps N]] [--crops N] \
    [--label-a TEXT] [--label-b TEXT] <A> <B> \
    [--render LABEL "<renderer arguments>" ...]
```

```mermaid
flowchart LR
    Rev["A and B<br/>revisions or directories"] --> Run["host-render script<br/>run at each"]
    Run --> Imgs["same-named<br/>BMPs and AVIs"]
    Imgs --> Sheet["compare.png<br/>A, B, heatmap"]
    Imgs --> Vid["label.mp4<br/>and frames.csv"]
    Sheet --> Crops["crops.png<br/>zoomed places"]
    Vid --> Crops
    Sheet --> Sum["summary.txt"]
```

| Part | What it does |
|---|---|
| `A`, `B` | Revisions (each built in a temporary worktree, removed afterwards) or existing directories. |
| `--script` | The scene's own host-render script, so the tool names no scene. By default it runs at both revisions and the images of the same name are compared. |
| `--render` | Replaces that with ad-hoc renders: the script's `--build-only` builds the renderer, which runs with the arguments given. A revision from before `--build-only` runs its full script instead. |
| `--label-a`, `--label-b` | What each side shows, such as `Today (main)` or the technique and setting being tried. They name the panels of the sheet, the crops and the video in place of the short hashes. |
| `--clear` | The colour the scene clears to. A pixel clear on one side and drawn on the other is red and counted as a hole on the side that left it clear. |
| sheet | `compare.png`, a row per render: A, B, then the absolute difference as a greyscale heatmap, amplified 8 times. `summary.txt` gives the resolved short hashes and per render the changed share, mean difference and holes. |
| `--video` | Records every render's frames on both sides through the renderer's own `--video` (with `--render`, put `--frames` and `--dt` in the arguments; a scene runs from time zero). Writes `<label>.mp4`, its panels labelled as the sheet's, with the frame index and time, and `<label>.frames.csv` with per-frame changed share, mean difference, holes and temporal change. ffmpeg packs the frames into H.264 because an uncompressed side-by-side is tens of megabytes; `--fps` sets playback (default `1000/dt`). |
| `--crops N` | `compare.crops.png` and `<label>.crops.png`: the `N` places the two differ most, A above B, enlarged 4 times without smoothing. Changed pixels (a channel off by more than 8, or a hole) within 3 px are one place; holes rank first, then total difference; a place over 64 px is cut to its strongest 64 px window. A video uses its two worst frames. Nothing is written where nothing differs. |

The renderer arguments are split on spaces and never expanded as patterns.

`--reference SCENE.scene.toml --poses FILE` (with one `A` and a `--render`) scores
a whole camera path against the scene's source model instead of a second
revision: `reference_render.py` draws the poses, `FILE` sampled at the renderer's
`--dt` by `tools/anim/track_host.py --every`, once per scene, poses and
`--samples`, and the render's frames are scored against them. The traced
set keeps its poses in `poses.txt`, and a scored frame whose `.poses.csv` row
is missing or stands anywhere else is refused (`reference_poses.py`).

Scoring rejects video frames that scale the reference width and height
unequally and material ID captures whose viewport aspect differs from the
reference by more than one pixel of rounding.

`render_compare.sh` writes
`<label>.mp4` (reference, render, error heatmap) at `--fps`
30, 40, 60 or 80, and one reference line per frame in `summary.txt`. The
header of `render_compare.sh` has the details. For a direct
`render_compare.py --reference-video` call, `--csv` writes one row per frame.

| Reference score | What it measures |
|---|---|
| Mean dE76 | Average CIE76 colour distance between corresponding pixels. |
| Blurred dE76 | The same distance after blurring both images with a Gaussian σ of 6 render pixels, reducing sensitivity to small shifts. |
| Mean FLIP<sup>[[169]](../Citations.md#andersson-2020)</sup> | Average LDR-FLIP error on gamma-decoded images at flip-evaluator's default viewing condition of 67 pixels per degree. |
| Luma SSIM<sup>[[9]](../Citations.md#wang-2004)</sup> | Wang et al. 2004 index on encoded Rec.709 luma with a data range of 1 and scikit-image's default 7×7 uniform window. The paper uses an 11×11 Gaussian window. |

Zero is best for dE and FLIP. SSIM reaches 1 for identical luma. The p95 and
edge/interior scores use unblurred dE76 and take their edge mask from the
reference.

Install both dependency files in the interpreter used for reference rendering
and scoring. `--r3d-python` selects that interpreter. FLIP builds from source
with a C++ compiler on Python versions without a matching wheel.

```sh
python -m pip install -r launcher/tools/render/requirements.txt -r launcher/tools/render/requirements-scoring.txt
```

On Windows, flip-evaluator builds with whichever C++ compiler CMake finds first.
If that is MinGW, the build fails at the link step. Set `CMAKE_GENERATOR` to the
installed Visual Studio for that one command, in the same PowerShell:

```powershell
$env:CMAKE_GENERATOR = 'Visual Studio 18 2026'; python -m pip install -r launcher/tools/render/requirements-scoring.txt
```

---

### Temporal video columns

`render_compare.sh --video` adds these columns to `<label>.frames.csv` and
reports their transition means in the summary. The first frame records zero
and is excluded from the means.

| Column | Meaning |
|---|---|
| `extra_change_levels` | Mean absolute extra frame-to-frame change (levels of 255), to 3 decimals |
| `blocks_popping_pct` | Percentage of sliding 4x4 windows with extra change above 8/255 |

Each frame's RGB channels are averaged to luma, then box-blurred over 4x4
windows. The extra change is `abs((B_t - B_previous) - (A_t - A_previous))`.
This measures triangle-scale pops; ordered dither reads as noise, so judge it by eye.

`render_temporal.py --video-column LABEL AVI`, repeated left to right, makes a labelled video
of synchronized looks without a heatmap. All inputs need the same frame rate
and frame count. `--panel-width PX` scales each picture before adding its label
(0 keeps the native size).

## Related

- [`testing/README.md`](../testing/README.md): the host and device test
  runners, runsuite, and the QEMU suite run this harness's second backend
  borrows its image from.
- [`ui/Building-a-Screen.md`](../ui/Building-a-Screen.md): building the screen
  a scene renders.
- [`../notes/Debugging.md`](../notes/Debugging.md#performance-seems-off):
  why a host timing is not a cost.
