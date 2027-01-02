# Bakes

Part of the [asset docs](README.md). Meshes and sounds are bake products: keyed, locked and fetched, never committed.

How the meshes are cached
([Cached-Bakes-Design-Sketch.md](../plans/Cached-Bakes-Design-Sketch.md)):
`launcher/tools/bake/bake.py` keys each one on its recipe, its sources and
the code that bakes it; `launcher/bakes.lock`, written only by that tool,
records the bytes made for each key, and main publishes those files to the
repository's `bakes` release. `build_pack.py`, and so the firmware build, the
host tests and the render scripts, takes every mesh from the bake cache by
its lock row: the user cache, one per user and shared by every clone and
worktree, or the folder `AUTANA_BAKE_CACHE` names for one process. What the
cache lacks is downloaded from the release, or before main publishes it from
the CI run that made it (that needs a GitHub token: `GH_TOKEN`, or `gh`
signed in). **A build with a cold cache needs the network once**; offline, it
fails naming every mesh it cannot get. Files land in the cache by rename, so
builds running side by side never read half a file.

A mesh, a fit's reference set, its fit, its levels and its colours count only the functions, classes and constants their
entry functions reach (`bake/code_units.py`), so an edit to a helper a stage never runs keeps its bake. The
other stages count everything their entry scripts import.

| Change to the tools | Re-keys |
|---|---|
| A helper the stage never reaches | nothing |
| A reached line edited, renamed or moved | that stage, and the fit when it is the reference set (the fit names its key) |
| A start's or fit's code, with the same bytes out | only that bake: the fit, levels and colours keys name the bytes they read |
| A new scene field, with its define in `scene_format.h` | nothing; a field of a light moves every bake that traces or loads a source, as `light.py` reads the table of them |

A branch that changes what a mesh is made from gets its bake from the
Bakes workflow when it asks for one. A push runs only the lock check, on a hosted runner: it passes at once when
nothing is missing, and otherwise fails naming the run to request. The pre-push hook makes the same check first; a
branch whose bakes are meant to change [acknowledges that](../testing/Host-Tests.md#git-hooks) when it pushes. When it
is the branch's turn to lock, request the run:

```sh
gh workflow run bakes.yml --ref <branch>
```

That run's CPU job bakes the meshes the lock lacks and uploads them; the author then runs `bake.py lock --from-run N`
with it and commits the lock, whose push passes the check.

| Run | Bake jobs on the bakes runner | Lock check |
|---|---|---|
| a push to a branch | skipped, reported as success | runs; fails naming the run to request |
| a requested run (`workflow_dispatch`) | bake what the lock lacks | runs; fails naming `lock --from-run` with this run |
| a push to main | bake what the lock lacks | runs |

A branch keeps one run of each: a push cancels the push run before it and a request the requested run before it,
but a push never cancels a requested run. `lock --from-run` refuses a run still going.
A fit needs the CUDA GPU, so the Bakes GPU workflow makes it, started by hand on the branch; no pull request reaches that
runner. `--from-run` repeats, so the two runs lock together
(`--from-run CPU --from-run GPU`); two runs that made one key with different
bytes fail, naming both. Only a run's
files can be locked, so every locked file can be published from main. The exception is a seeded
row (`seeded = true`), written by `bake.py lock --seed` from the files the tree
held: its bytes were carried over, not made by the code its key names, and
`check` lists such rows until a run makes their keys again. A seed skips a
levels, texture or colours bake whose input it has not locked yet; the CPU run makes it afterwards. A row a run wrote
names its `host`, the system and machine that made the bytes, since a bake
repeats byte for byte only on one kind of host (a Linux and a Windows Blender
export of the same `.blend` differ in the last bit of some animation keys).
A mesh bake traces rays on the CPU and differs between CPU models (an AMD and an Intel host
trace a few rays an ulp apart); a reference set traces on the CUDA GPU and differs between GPU models. So every
Bakes job that makes a bake runs on the self-hosted runner that makes the fits (see
[The bakes runner](#the-bakes-runner)). A row records the CPU vendor it was made on, and the `gpu` of a bake made on
one; a rerun adopts an earlier attempt's bake only from a matching host.

A fit's reference set is traced on Mitsuba's CUDA variant
([Reference on the GPU](../../launcher/tools/r3d/README.md#reference-on-the-gpu)) in one process,
and each traced pose is kept by its own key so a changed pose re-traces alone. The set is a bake of its own,
locked like the start, and its row names the GPU that traced it.

The Bakes reference job traces every missing set in one job: it selects its poses on the CPU, renders them on the
GPU and packs the set on the CPU. A runner where Mitsuba cannot trace on CUDA fails the job before it traces.
The set's folder holds more pose files as it traces, and each one tells the stage guard the set still progresses.
A set hides the source triangles its fit's start replaced with cards. It reads them from the start's bundle, so the
job runs after the CPU job; a set whose start is neither locked nor in the cache imports the scene again to choose them.

A fit reads only locked bytes, so it repeats exactly on any GPU model. Its row
names the `gpu` that made it. The Bakes GPU run's `runner` input picks the
self-hosted runner by its label (default `gpu-legion`); with `again`, the run fails
when a fit makes other bytes than its lock row, which checks a fit on a GPU
other than the one that made it.

A run keeps each bake it finishes: the bake goes to the cache and the upload as
it is made, and the upload runs even when the job fails, so a failed run locks too.

| A later run on | Makes only what is left, taking the rest from |
|---|---|
| the GPU runner | its cache, which persists between runs |
| a rerun attempt | the earlier attempts' uploads made on a host like its own (`bake --from-run`) |

Each attempt uploads its own artifact; a key two attempts made locks with the later attempt's bytes.

Every mesh bake writes a `.bundle`: its LMSH entries, LCOL/LLOD siblings
and copies manifest, including when no shapes are carved.

| Fitted renderer stage | Output | Input |
|---|---|---|
| CPU start | `<entry>.start.bundle` | Source and import recipe |
| GPU reference set | `<entry>.reference.tar.xz` | Source, scene light and camera, pose size and spacing |
| GPU fit | `<entry>.fit.bundle` | Locked start and reference set bytes, and the scene's [record](#what-a-fit-reads-of-its-scene); rest without levels |
| CPU levels | `<entry>.levels.bundle` | Locked fit and start bytes, `lod`, meshlet size, and the camera region and near plane; welded first where `<scene>.weld.toml` names the renderer |
| CPU texture, with `textures` | `<entry>.texture.pack` | Locked levels bytes, the textures, the source and its two-sided materials |
| CPU colours | `<entry>.bundle` | Locked levels, reference set and texture bytes |

### What a fit reads of its scene

A fit never sees the scene file. [`fit/inputs.py`](../../launcher/tools/r3d/fit/inputs.py)
copies the values it uses into a record: the camera's background, lens, near plane and
region, the import's source and selection settings with its ticks per source unit, the triangle
limits, the fit recipe and whether the object sits at the origin. The fit's key names the record by
value and the source files by content. The levels and texture stages take a smaller record, the source alone.

Code that reads a value the record lacks stops the bake with that value's name. Add it to
`fit/inputs.py`, and the key counts it.

The later stages pass copy meshes and the [MCOP manifest](formats/MCOP.md) through unchanged. The
[colours stage](../render/offline/Appearance-Fit.md#the-colours-stage) replaces only colours. Only the final
bundle enters the scene pack.

Camera-path references live in the held-out scoring cache, keyed by sampled poses.
The bake lock covers the probe references, start, fit, levels, texture and colours.

SH incident-radiance grids are a CPU bake kind, `sh_probes`, requested by a
scene's sibling `<scene>.probes.toml`. They produce one `.shpr` payload per scene,
keyed independently of mesh and reference bakes. See
[SH probe baking](../render/offline/SH-Probes.md) for sampling and commands.

## The bakes runner

One self-hosted runner, labelled `gpu-legion`, makes every bake: the Bakes jobs
that make one (meshes, exports, sounds, levels, textures, colours, reference sets)
and the Bakes GPU fits. It is one instance, so a CPU bake and a fit queue behind
each other. A fit runs in its fit environment, `~/gpu/env`
([r3d README](../../launcher/tools/r3d/README.md)); a Bakes job makes a venv of
its own over it, so what it installs stays in the venv; only a Bakes GPU run
installs into the fit environment. Both run on that environment's Python, the
release the r3d README creates it with, not the `.python-version` one.
Neither needs root: the machine holds LLVM, Git LFS, a C compiler, the X
libraries Blender loads and the Linux driver's OptiX library the reference trace loads (`~/gpu/optix`).
A Bakes job's bake runs as a stage of [`local_schedule.py`](../../scripts/lib/local_schedule.py),
on every CPU at idle priority, under the stage's hang guard. Other work in the WSL VM, such as a build, pre-empts
it; the Windows side, the board runner included, shares the VM's CPUs with it as ordinary load.

No pull request starts the Bakes workflow, since a self-hosted runner never
takes a pull request's code ([`check_workflows.py`](../../scripts/gates/check_workflows.py)).
A pull request's bake checks are those of the Bakes runs on its head commit. A
fork's pull request has none until a maintainer pushes its branch here; until
then the hosted [`bakes-fork.yml`](../../.github/workflows/bakes-fork.yml)
fails it when it needs a bake. While the machine is off, its jobs wait in GitHub's queue,
which fails a job after a day; nothing falls back to a hosted runner, whose bytes would differ.
