# r3d

The offline half of `main/render/`'s r3d renderer: the Python modules that bake
a mesh into asset-pack entries, and host tools that pose, preview or measure a
mesh. Nothing here runs on the board.

| Module | What it does |
|---|---|
| [obj.py](obj.py) | Loads a Wavefront OBJ and its MTL, and the textures the MTL names as mip chains. |
| [geometry.py](geometry.py) | Welding, compaction, corner normals, closest point on a triangle, the closed shells a mesh holds. |
| [procedural/wave_sheet.py](procedural/wave_sheet.py) | Coloured wave sheets (flat, sine, zigzag, sawtooth) with their formula normals, one skin or two closed at the hem, as an OBJ source or a start bundle. |
| [tessellate.py](tessellate.py) | Conforming edge splits, used by the `seal_seams` join. |
| [repair.py](repair.py) | The join step of the `seal_seams` import option: border vertices within a tolerance are welded and border edges are split at another piece's vertices, so a shared edge is one edge and the simplifier cannot open a crack along it. Positions only; vertices are never merged. |
| [leaks.py](leaks.py) | The probe step of `seal_seams`: views of the source from probes in the camera's region, the holes a simplified mesh shows in them (sky enclosed by wall), the openings the device would show, and one source vertex to lock per hole; see [seal_seams](../../../docs/render/offline/Mesh-Import.md#seal_seams). |
| [simplify.py](simplify.py) | Colour-aware simplification under [shared shape error](../../../docs/render/offline/Mesh-Import.md#shared-shape-error). `seal_seams=True` joins touching pieces first, regularizes lightly, locks a vertex per hole a view finds and merges near colours. |
| [meshopt.py](meshopt.py) | [meshoptimizer](https://github.com/zeux/meshoptimizer)'s simplifier and meshlet clusterizer through ctypes, built once from the pinned `third_party/upstream/meshoptimizer` submodule into `.cache/`. |
| [light.py](light.py) | Baked light from a scene's typed lights (`LIGHTS`): a point sun by shadow rays, sky visibility and ambient, distance-limited local occlusion (`[bake].ao`), albedo from textures, and culling of what no point in a region can see. |
| [cluster_tree.py](cluster_tree.py) | Groups weighted boxes, here meshlets, into a tree by the surface area heuristic<sup>[[130]](../../../docs/Citations.md#macdonald-1990)</sup>, its leaves runs of them. |
| [build_pack.py](build_pack.py) | Writes one [asset pack](../../../docs/assets/README.md) per root from its meshes, scenes, clips, pictures, icons, curves and sounds, using [`tools/asset/`](../asset/asset_pack.py). `-o DIR`, `--image FILE`; standard library only. |
| [scene_asset.py](scene_asset.py) | The scene entry (`SCNE`): bakes a scene file's entities, renderers and camera, and reads the entry back as `scene_asset_open()` does. Standard library only. |
| [mesh_asset.py](mesh_asset.py) | The lit mesh entry's type and byte layout, shared by the baker and the pack builder. Standard library only. |
| [lit_mesh.py](lit_mesh.py) | `write_lit_mesh()`: cuts a lit mesh into meshlets under a cluster tree, quantizes it, checks it against `r3d_lit_mesh.h`'s invariants and writes it as a `<name>.bundle` pack entry; a flat import carries one RGB565 colour per face and welds positions without colour seams. The size defaults live here and nowhere else. `read_lit_mesh()` reads an entry back. |
| [sh_probe_bake.py](sh_probe_bake.py) | Incident-radiance L1 probe grids: shared ProbeViews placement, visible sky, path bounces and analytic sun. See [SH probe baking](../../../docs/render/offline/SH-Probes.md) and [SHPR](../../../docs/assets/formats/SHPR.md). |
| [import_settings.py](import_settings.py) | Reads and validates an import file and a scene file; standard library only, every table closed. |
| [import_edit.py](import_edit.py) | Prints an import file as JSON for another program: its tables in file order, each key's value and line, and whether `import_settings` accepts it. |
| [settings_cli.py](settings_cli.py) | The refusal, file reading and JSON output `import_edit.py` and `scene/scene_edit.py` share. |
| [cards/](cards/) | Selects cut-out materials with probe-weighted billboard clouds, bakes MASK1 pages and LUVS, and reports their coverage and budget. |
| [mesh_import.py](mesh_import.py) | Bakes an import file, or the meshes a scene file places: loads the local source, runs the steps the import opts into, lights with the scene's lights, then writes each `.bundle` entry into `--out DIR`, or beside a file outside the repository; inside it, bake/bake.py makes a mesh into the bake cache. |
| [rebake.py](rebake.py) | Rewrites a baked `.bundle`'s clusters from its own triangles and colours, with no relighting. |
| [gltf_skin.py](gltf_skin.py) | Reads a binary glTF 2.0 and poses its skinned mesh on the CPU: accessors, node tree, one skin, animation sampling (LINEAR, STEP, CUBICSPLINE), linear-blend skinning; reads through [`tools/gltf/`](../gltf/gltf_read.py), the reader and reference sampler [`tools/anim/`](../anim/README.md) shares. Standard library only. |
| [../gltf/blend_skin_to_glb.py](../gltf/blend_skin_to_glb.py) | Run inside Blender: exports any `.blend` armature and the meshes it deforms to a skinned `.glb`, every action (or `--clips`) as an animation; see its header. |
| [gltf_preview.py](gltf_preview.py) | Renders any skinned `.glb` with Pillow: a looping WebP of one animation (`--animation NAME`) or the bind pose from four sides (`--sheet`). |
| [skin_light/](skin_light/report_skin_light.sh) | Skinned-mesh lighting measured on the host, direct N.L against a lookup table: from a skinned glTF, runs the benchmark, draws the sheet and rewrites the document's tables; see [Skinned-Mesh Lighting](../../../docs/render/animation/Skinned-Lighting.md). |
| [triangle_sizes.c](triangle_sizes.c) | A baked mesh's drawn triangles by the pixel centres they cover from a view, the rasterized ones by bounding box and shading mode, host-tested by `suite_r3d_triangle_sizes.c`. |
| [triangle_sizes_main.c](triangle_sizes_main.c), [report_triangle_sizes.sh](report_triangle_sizes.sh) | The tool over a mesh and a poses file; see [Triangle sizes](#triangle-sizes). |
| [bake_fidelity.py](bake_fidelity.py) | Re-lights a flat mesh's geometry with chosen sample count, placement and sky rays into a scratch directory, renders it on the host and scores it against the reference; see [shading: flat](../../../docs/render/scene/Scene-Files.md#shading-flat). |
| [appearance_simplify.py](appearance_simplify.py) | Fits a smooth or flat mesh's vertex positions and colours to probe references with a differentiable rasterizer and splits edges at T-junctions; see [Appearance fit](#appearance-fit). |
| [fit/command.py](fit/command.py) | Runs that fit by hand on one renderer of a scene |
| [fit/wave_sweep.py](fit/wave_sweep.py) | Fits coarse wave sheets to fine ones over amplitude × frequency per wave shape and measures flipped triangles, normal error, back-face, dark and hole pixels: `wave_sweep.py --out DIR`, a CSV and heat maps drawn from it. |
| [objects/](objects/objects_report.py) | Rigid instances, triangles saved and residuals: `objects_report.py SCENE.scene.toml --object NAME --out DIR`. |
| [lod/colour_steps.py](lod/colour_steps.py) | Draws a fit's small colour steps as one colour before its levels, for the renderers `<scene>.weld.toml` names ([lod/weld_settings.py](lod/weld_settings.py)) |
| [lod/levels_stage.py](lod/levels_stage.py) | Builds a fitted rest's levels, then removes the finest triangles of the rest and its copy shapes that no free-space probe in the camera's region sees in any copy; a cluster with none left keeps its largest. |
| [colours/colours_stage.py](colours/colours_stage.py) | Solves a fitted renderer's stored colours again on its training views, with its levels and texture fixed; see [The colours stage](../../../docs/render/offline/Appearance-Fit.md#the-colours-stage). |
| [lod/seen_overlay.py](lod/seen_overlay.py) | The track scorecard's `--overlay` for the never-seen cut: marks the pixels whose ray meets a cut triangle first, or right behind the first surface. |
| [lod/](lod/lod_replay.py) | Cluster levels of a fitted mesh, picked along its camera path at fixed tolerances and budgets: `lod_replay.py SCENE.scene.toml --object NAME --out DIR`; see [Levels of detail](../../../docs/render/frame/Levels-of-Detail.md). |
| [poses.py](poses.py) | Reads the camera poses file `tools/anim/track_host.py` writes, samples a scene camera's path through it from the clip's `.anim.toml`, and casts a pose's pinhole rays. |
| [fitted_variant.py](fitted_variant.py) | Remakes a scene renderer's fitted mesh from the `fit` recipe it records; see [A fitted variant](#a-fitted-variant). |
| [cost_model.py](cost_model.py), [board_cost_weights.txt](board_cost_weights.txt) | A linear model of a mesh's frame time from a pose (submitted and drawn triangles, rows, pixels with overdraw, clusters in view), and its weights with the board frames they were fitted to; see [Cost-aware fit](#cost-aware-fit). |
| [reference_render.py](reference_render.py) | Traces the undecimated source mesh through the scene's bake lights at supersampled device resolution; writes linear arrays and RGB565-expanded PNGs for fidelity comparisons. |
| [path_bake.py](path_bake.py) | `PathLight`: the bake's bounced light, Mitsuba's path integrator along each point's fixed cosine-weighted rays against the full-detail source; see [Bounced-light implementation](../../../docs/render/offline/Bake-Method.md#bounced-light-implementation). |
| [ray_query.py](ray_query.py) | First-hit, any-hit and every-hit ray queries against a triangle mesh, traced by Mitsuba; the bake, visibility culling and the reference renderer all use it. |
| [mitsuba_reference.py](mitsuba_reference.py), [reference_sweep.py](reference_sweep.py) | The path-traced backend of `reference_render.py` (Mitsuba 3, CUDA or CPU), and the measurement of its noise, depth bias, time and GPU memory on one pose; see [Path-traced reference](#path-traced-reference). |
| [source/reduce_source.py](source/reduce_source.py), [source/blend_export_obj.py](source/blend_export_obj.py) | Reduces a model too large to commit or to trace to an OBJ an import reads: Blender exports its meshes and base-colour textures, then meshoptimizer removes what moves the surface less than an error, set by each piece's thickness, and copies stay exact copies. |
| [source/source_gate.py](source/source_gate.py) | Finds the pixels a reduced source loses to the sky or to what lies behind, as a scene's probe views see it, so `reduce_source.py --gate` refines those pieces. |
| [isa.py](isa.py) | Pins Mitsuba's CPU backend to one instruction set before Mitsuba loads: Dr.Jit's LLVM kernels for x86-64-v3 at 8 lanes, Embree capped at AVX2 through [embree_cap.c](embree_cap.c), so ray results depend on the CPU's vendor alone. |

The environment is pinned in [requirements.txt](requirements.txt), and the
simplifier needs the meshoptimizer submodule and a host C++ compiler (`CXX`,
else `c++` or `g++`). The bake traces its rays on Mitsuba's LLVM variant, so it also
needs libLLVM and Dr.Jit needs libatomic1 (`apt install libatomic1 llvm` on Linux); without them the bake stops with an error.
[isa.py](isa.py) compiles those rays for x86-64-v3 (AVX2 and FMA) at 8 lanes and caps Embree at AVX2, building a
small C library with the host C compiler (`CC`, else `cc`, `gcc` or `clang`), so a recipe bakes to the same bytes on
every x86-64 Linux host of one vendor (AMD and Intel differ by an ulp; see its docstring); elsewhere it logs that the
bake may differ.
Git LFS is a prerequisite for source bakes on Windows and Linux.
From `launcher/`:

```sh
git submodule update --init ../third_party/upstream/meshoptimizer
python -m venv tools/r3d/.cache/venv
tools/r3d/.cache/venv/Scripts/python -m pip install -r tools/r3d/requirements.txt -r tools/render/requirements-scoring.txt   # bin/python on Linux
```

An import's source files sit in `launcher/demo/*/source/`, which uses Git LFS (MTL and
attribution files stay text) and which firmware clones exclude through
`.lfsconfig`. Before a source bake or reference render, run this from the
repository root:

```sh
git lfs pull --exclude=""
```

The empty exclude clears the clone's default exclusion for this pull.
The hosted doc workflow caches these LFS objects by their content identifiers;
the self-hosted GPU runner retains its local LFS objects.

**`rebake.py` or a full import.** Recluster a bundle's rest mesh; copies and
colour sets stay intact. Re-import for source, simplification or light changes.
Run `build_pack.py` after either command.

**The `seal_seams` import option.** `simplify(seal_seams=True)`, off by default,
joins touching pieces and then locks a source vertex wherever a view shows sky
through a wall; what it does and costs is in
[Mesh-Import.md](../../../docs/render/offline/Mesh-Import.md#seal_seams). An import turns it on with `seal_seams = true` in `[geometry.simplify]`.

`mesh_import.py` is the shared full-import command. Each import file, the
scene file that places it and the `.bundle` it bakes live together.
Reference content lives in `launcher/demo/`; an app [selects](../../../docs/assets/Building-Packs.md#packs)
what ships.

## Fidelity reference

`reference_render.py` takes a scene and the pose file its camera path emits.
It keeps the full source before simplification and alpha-tests masked
materials per hit, including shadow and bounce rays. It shares the bake's
lights, albedo sampler, tone map and RGB565 quantisation.
A camera ray passes a single-sided face seen from behind, as the device culls
it, so where a reduced source's two shells cross the outer one shows.
The .npy output retains the linear, box-filtered image; the PNG is the form a
host render compares with `render_compare.py`. What the scores mean is in
[Bake-Method.md](../../../docs/render/offline/Bake-Method.md#fidelity-against-a-reference).

These commands run from `launcher/`; `PY` is the venv's interpreter
(`tools/r3d/.cache/venv/Scripts/python` on Windows, `.../bin/python` elsewhere).
`CLIP` is the `.anim.toml` the scene camera's path names, `HOST` the scene's
host-render script and `SCENE` its scene file.

```sh
python tools/anim/track_host.py CLIP.anim.toml --every 5000 --until 45000 --poses camera 184 224 0.62 6 > poses.txt
$PY tools/r3d/reference_render.py SCENE.scene.toml --poses poses.txt --skip 1     --out reference --samples 4
```

`--every 5000 --until 45000` writes nine poses, times 0 to 40000. A host render
of `--frames 8 --dt 5000` shows eight of them; why the first is skipped is in
the header of
[`render_compare.sh`](../render/render_compare.sh).

Score a host render's video against the references, with a heatmap per frame
and a sheet of two frames:

```sh
$PY tools/render/render_compare.py --out unused.png --reference-video host.avi reference     --reference-scale 2 --heatmap-dir heatmaps --reference-sheet sheet.png --sheet-frames 2,4 --label-a "flat bake"
```

The line for each frame, and for the frames' mean, has mean and 95th-percentile
CIE76 ΔE<sup>[[4]](../../../docs/Citations.md#iso-11664-4)</sup> over its pixels,
blurred ΔE, mean FLIP, luma SSIM<sup>[[9]](../../../docs/Citations.md#wang-2004)</sup>,
and mean ΔE on edge and interior
pixels; the frames-mean line averages each frame's value, p95 included. The
sheet is, left to right, the reference, the render and the ΔE heatmap, over
the heatmap's colour scale: ΔE 0 is black, about 20 red, 50 or more yellow.
Each panel is labelled; `--label-a` names the render and is required with
`--reference-sheet`. With `--reference-bakes` and a `--bake LABEL VIDEO` per
bake in place of `--reference-video`, the sheet shows every bake, then every
bake's heatmap, all on that one scale.

### Path-traced reference

`reference_render.py --backend mitsuba` renders the same source with Mitsuba 3 in
place of the bake lighting. It reads the same geometry after alpha rejection, albedo,
camera and poses, and shares exposure, tone map and RGB565 conversion. `bake` is the default backend.
This backend's variant is `cuda_ad_rgb` when a CUDA device can load a scene, else
`llvm_ad_rgb` when libLLVM is present, else `scalar_rgb` (`--variant`).

| Option | Meaning |
|---|---|
| `--spp N`, `--seed N` | Paths per pixel and sampler seed; `--samples` stays the bake backend's subpixel grid |
| `--max-depth N` | Path depth cap; 2 is direct light only |
| `--sky hosek-wilkie` | Replaces the scene lights by the Hosek–Wilkie sun and sky<sup>[[8]](../../../docs/Citations.md#hosek-2012)</sup> (`--turbidity`, `--ground-albedo`), the sun taking the first directional light's direction |

A `sky` light becomes a constant environment of the same radiance. The
backends differ in these recorded ways, besides transport:

| Case | Bake backend | Path-traced backend |
|---|---|---|
| `ambient` | Added to every point | Rejected unless black, it has no transport meaning |
| One-sided card seen from behind | Culled, as the device culls it: the ray goes on to what lies beyond | Black: the side the ray reached is unlit |
| Double-sided card | Lit on both sides, keeps the brighter | Shades the side the ray reached |
| Near plane | Ignored | Clips at the pose file's near value |
| `[bake].ao` | Scales the ambient and, if asked, the bounced light | Ignored |

`tests/test_r3d_mitsuba_reference.py` pins direct-only parity with the bake
reference, texture orientation and constant-sky energy. Measure one pose with

```sh
$PY tools/r3d/reference_sweep.py SCENE.scene.toml --poses poses.txt --pose-index 6 --sky hosek-wilkie     --spp 64 256 1024 --depths 12 24 --seeds 4 --out sweep
```

which writes `sweep.json` and `sweep.md`: per spp the seed-to-seed noise and
warm time, per depth the change against the shallowest cap, and the export,
cold-render and peak GPU memory. It stops when host memory available falls
below `--min-free-gib`.

`bake_fidelity.py` does the whole loop for flat variants of one mesh, and
sweeps the flat bake's knobs:

```sh
$PY tools/r3d/bake_fidelity.py SCENE.scene.toml --mesh FLAT_OBJECT --host HOST     --render-args "--quarter 0 --scene SCENE_ID --object FLAT_OBJECT --frames 8 --dt 5000"     --reference reference --work scratch     --variant fixed4=samples=fixed:4 --variant sky64=sky=64,place=centroid
```

It bakes the simplified geometry once, re-lights it for each variant into
`scratch/` (nothing tracked is written), writes packs with that mesh in place of
the tracked one for the host renderer (`AUTANA_ASSET_DIR`), renders
the poses and scores them with `render_compare.py`. A variant is
`samples=fixed:N` or `auto:MIN:MAX:AREA` (`median*K` for AREA), `sky=N`,
and `place=stratified|centroid`. Without `--variant` the
mesh is baked as its import file declares it, byte for byte the tracked bake.
It prints a table sorted by mean ΔE.

### Material ID differences

Compare a triangle ID capture against the full source from `launcher/`.
The comparison refuses a capture whose camera positions, directions, lens or
viewport aspect differ from `POSES`, allowing one pixel of aspect rounding.

```sh
render_host --scene ID --object OBJECT --view triangles --ids IDS_DIR -o frame.bmp
$PY tools/render/render_compare.py --material-ids SCENE.scene.toml OBJECT POSES IDS_DIR --out sheet.png
```

Capture a frame per pose with `--camera-poses POSES`. Add shaded PNGs with `--reference DIR`,
select the worst N frames with `--views N`, or show up to N crop clusters per view with `--crops N`.

Add any combination of these options. Each can be repeated, and the first
match in argument order owns the pixel.

| Option | Excluded reference pixels |
| --- | --- |
| `--exclude-material GLOB` | Source material name matches the glob. |
| `--exclude-object GLOB` | Source object name matches the glob. |
| `--exclude alpha-tested` | Source material is alpha-tested (its texture cuts texels away). |
| `--exclude thin=T` | Source object's total triangle area divided by its bounding-box diagonal is below `T` in source units. |
| `--exclude not-drawn` | No triangle in a rest mesh, placed copy or card maps to the source object by nearest source triangle. |

The sheet colours excluded pixels separately. `sheet.csv` counts them by
reference material, and `sheet.excluded.csv` lists their first selector,
source object ID and name, material name and pixel count, largest first.
`sheet.confusions.csv` counts wrong-material pairs. Each CSV begins with
a comment listing the selectors, as shown in the sheet header.

## Appearance fit

`appearance_simplify.py` takes a smooth mesh the simplifier baked at a
triangle budget and moves its vertices and changes their colours until its
renders match the probe references: appearance-driven
simplification<sup>[[1]](../../../docs/Citations.md#hasselgren-2021)</sup>.

[Appearance-Fit.md](../../../docs/render/offline/Appearance-Fit.md#against-the-paper) lists
what the fit changes from the paper.

| | |
|---|---|
| Start | a smooth or flat `NAME.bundle`, welded so the vertices of a colour seam share one position |
| Fitted | every welded position, and every vertex's sRGB colour, or every triangle's when the start is flat |
| Forward model | nvdiffrast rasterizes visibility<sup>[[2]](../../../docs/Citations.md#laine-2020)</sup>; torch carries gradients through homogeneous barycentrics<sup>[[70]](../../../docs/Citations.md#olano-1997)</sup>, Gouraud or per-triangle shading, and analytic antialiasing (Laine et al. 2020)<sup>[[2]](../../../docs/Citations.md#laine-2020)</sup>. Single-sided faces are culled, the `--scene` camera supplies the background, and rendering uses `--scale` times the reference size |
| Loss | the mean CIE76 ΔE<sup>[[4]](../../../docs/Citations.md#iso-11664-4)</sup> of `render_compare.py` against the nearest-upscaled reference PNG, over a batch of random poses, plus `--laplacian` times the drift of the positions' uniform-Laplacian coordinates<sup>[[5]](../../../docs/Citations.md#sorkine-2005)</sup> from the start's |
| Schedule | Adam<sup>[[3]](../../../docs/Citations.md#kingma-2015)</sup>; both learning rates decay tenfold over `--steps` |
| Output | `write_lit_mesh()`, the writer `mesh_import.py` and `rebake.py` end in, plus a vertex-coloured OBJ |

Beside `loss.txt`, `stretch.json` reports triangles added by splitting, plus
edge stretch, area growth and corner displacement by connected part of the
start after `--refine-to`.

The fitted colours are the bake, so the mesh enters the import at its last
stage instead of being lit again. Every `--poses`/`--reference` pair trains
one mesh together (the path-averaged mesh); `--per-shot` trains one per
pair, for a mesh swapped as the camera moves through each segment.

The fit produces identical bytes for identical inputs in the pinned
environment, on any GPU model. Per-pixel gathers accumulate gradients with fixed-point integer sums;
integer addition is order-independent. Their integer scatter locally relaxes
torch's deterministic algorithm flag and restores it on return. The fit's
scoped cuBLAS workspace and algorithm settings are also restored on return.

Compare every pose with the library reference (RGB values in 0..1):

```sh
sh launcher/tools/r3d/gpu_python.sh launcher/tools/r3d/appearance_parity.py \
    --start NAME.bundle --poses POSES.txt --scale 2 --clear 0 0 0
```

The parity tool compares the torch and library forward images for every pose,
reporting channel differences and pixels differing by more than 1/255.
The manifold-quad test allows 2e-4 in RGB 0..1; flat colour corners can differ.
Repeat `--poses` for more paths; `--clear` is the scene background divided by 255.
Larger differences sit on silhouette edges where the two antialiasers pick a different edge.

The fit runs on a CUDA GPU in its own environment with
[requirements.txt](requirements.txt).
From the repository root, one setup on WSL 2 Ubuntu 24.04 with the Windows
NVIDIA driver uses a conda environment for
the CUDA 12.8 compiler and a GCC that CUDA 12.8 accepts:

```sh
micromamba create -y -p ~/gpu/env -c nvidia/label/cuda-12.8.1 -c conda-forge \
    python=3.12 cuda-nvcc cuda-cudart-dev cuda-cccl cuda-libraries-dev ninja "gxx_linux-64=13" "gcc_linux-64=13"
GPU_ENV=~/gpu/env
"$GPU_ENV/bin/python3" -m ensurepip
"$GPU_ENV/bin/python3" -m pip install -q --progress-bar off torch==2.11.0 --index-url https://download.pytorch.org/whl/cu128
"$GPU_ENV/bin/python3" -m pip install -q --progress-bar off -r launcher/tools/r3d/requirements.txt -r launcher/tools/render/requirements-scoring.txt
"$GPU_ENV/bin/python3" -m pip install -q --progress-bar off ninja setuptools wheel
TORCH_CUDA_ARCH_LIST=$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | head -1)
export TORCH_CUDA_ARCH_LIST
. launcher/tools/r3d/gpu_env.sh
"$GPU_ENV/bin/python3" -m pip install -q --progress-bar off --no-build-isolation git+https://github.com/NVlabs/nvdiffrast.git@v0.4.0
```

That gives the PyTorch and nvdiffrast that [requirements-gpu.txt](requirements-gpu.txt) pins; a fit's
cache key counts those pins, and `bake/bake.py` refuses to fit in an environment that differs.
[gpu_env.sh](gpu_env.sh) exports the compiler, CUDA paths and libraries for `GPU_ENV`
(`~/gpu/env` by default). [gpu_python.sh](gpu_python.sh) sources it and runs a Python script. `TORCH_CUDA_ARCH_LIST`
names the target GPU's compute capability, queried above with `nvidia-smi`.
Alternatively, `"$GPU_ENV/bin/python3" -c "import torch; print('.'.join(map(str, torch.cuda.get_device_capability())))"`
prints the capability of the default CUDA device. Select the device that will
run the fit when the machine has several GPUs. With the reference images of
the training poses:

```sh
"$GPU_ENV/bin/python3" launcher/tools/r3d/fit/command.py --scene SCENE.scene.toml --start NAME.bundle \
    --poses probes.txt --reference reference_probes \
    --held-out-poses probes_held_out.txt --held-out-reference reference_probes_held_out \
    --closure --object NAME --surface-weight 10 --surface-margin 0.25 --out fitted
```

To score a fitted mesh, pack it in place of the tracked one, as
`bake_fidelity.py`'s `write_assets` does, run the scene's host renderer on those
packs (`AUTANA_ASSET_DIR`) over poses the fit never saw, and score the video
with `render_compare.py --reference-video`, as in
[Fidelity reference](#fidelity-reference). `test_r3d_appearance.py` runs
the fit itself only where CUDA, PyTorch and nvdiffrast import.

### A fitted variant

A scene renderer with a `fit` table is made by the fit, not the bake:
`mesh_import.py` skips it. `bake/bake.py bake --kind fit` makes it into the
bake cache, keyed on its recipe and code, and `launcher/bakes.lock` records the
bytes. By hand, `fitted_variant.py` remakes it from the recipe, the first step
in this environment, the second in the GPU one:

```sh
$PY tools/r3d/fitted_variant.py SCENE.scene.toml --mesh NAME --work scratch prepare   # start, poses, references
"$GPU_ENV/bin/python3" launcher/tools/r3d/fitted_variant.py SCENE.scene.toml --mesh NAME --work scratch fit
```

`NAME` is the fitted scene object, or its variant when only one object fits that variant.

`prepare` bakes the lit start at [shared shape error](../../../docs/render/offline/Mesh-Import.md#shared-shape-error)
and traces training and closure probe references. The importer pays for cards first. A fitted start keeps its
[split reserve](../../../docs/render/offline/Mesh-Import.md#split-reserve) free in both totals.
`fit` moves the rest against the training probes using `fit.optimise` and
checks the stored result against the closure probes.

The fit holds nearby borders on their neighbouring parts and splits
T-junctions around the snap-back pass. The finished bundle fits the variant's
drawn and stored limits. A camera path supplies separate [scoring views](../../../docs/render/scene/Scene-Files.md#fitscore).

The surface term anchors fitted triangles to the alpha-masked source, with a
recipe weight and a margin in each triangle's start edge scale;
[Appearance-Fit.md describes the surface term](../../../docs/render/offline/Appearance-Fit.md#surface).

### Reference on the GPU

A reference set traces its rays and bounced light on the fastest variant the machine runs
(`reference_render.reference_variant`): `cuda_ad_rgb` where Mitsuba loads a scene on the GPU, else `llvm_ad_rgb`.
A bake and the full GPU doc stage take `cuda_ad_rgb` only (`produce.require_reference_variant`) and fail on any
other, so a locked set is always a GPU trace; tools that only look at a set may trace one on the CPU.
A pose stays on the device from its camera rays to each hit's colour and normal (`reference_render.trace`), in
launches of at most `ray_query.LAUNCH` rays, so the set's poses are traced in one process, one after another.
Each pose is traced alone with its own seeds, so its files do not depend on what was traced before it.
The probe faces are chosen and the set is packed on the CPU. Mesh bakes stay on `llvm_ad_rgb`.

OptiX does not promise the same acceleration structure from the same
triangles<sup>[[116]](../../../docs/Citations.md#nvidia-optix-bvh-repeat)</sup>, and a shadow ray grazing an edge hits or
misses by the build, which the fit would turn into a different mesh. So a set is proven to repeat on the Bakes
runner's GPU: two traces of one set there make the same bytes. Its bytes differ between GPU models, so its lock row
names the `gpu`, as a fit's does.

Each traced pose is kept in the bake cache's `reference-poses` folder (`produce.PoseStore`), keyed by the pose as
`poses_text` writes it, the `reference_pose` key (the set's recipe without what only picks the poses, so its
`samples` and `denoise` too, and the code `reference_source`, `REFERENCE_NORMALS` and `write_pose` reach) and
`produce.trace_machine`: the variant, the GPU and its driver, which a set's cache folder names too. A set traces
only the poses the store lacks, puts each in as it finishes and links the rest, so moving one camera pose re-traces
that pose alone. The lock still records the packed set only.

A new card choice moves the `reference_pose` key, yet changes a picture only where its camera rays pass a hidden face.
So a pose the store lacks is looked up again by the `traced_pose` key, which leaves the card choice out, and the
hidden faces its own rays cross (`crossed_faces`). Only the poses that see another choice are traced.

Since a set differs between GPU models, the bake locks it: the Bakes reference job chooses its poses, renders
them and packs what the fit reads
(`pack_references`: the training pictures and normals and the pose files) into `<entry>.reference.tar.xz`, and a
fit's key names those bytes, as it names its start's ([Bakes](../../../docs/assets/Bakes.md)). Every GPU host fits
from the same set.

The path-traced backend runs on `cuda_ad_rgb` too where it loads a scene. Under WSL 2 the Windows driver ships only
an OptiX loader stub: Dr.Jit loads OptiX
from the Linux driver of the same version, whose `libnvoptix.so.1`, `libnvidia-rtcore`, `libnvidia-ptxjitcompiler`,
`libnvidia-gpucomp` and `nvoptix.bin` sit in `~/gpu/optix`, which [optix_env.sh](optix_env.sh) names to the shell
that traces, never to the shell's profile. [gpu_python.sh](gpu_python.sh) sources it, and it sets nothing where that
folder has no library, as on native Linux:

```sh
sh launcher/tools/r3d/gpu_python.sh launcher/tools/r3d/mitsuba_probe.py
```

The probe renders one Cornell box on `cuda_ad_rgb` or prints why it cannot. Sources: Mitsuba
3<sup>[[15]](../../../docs/Citations.md#mitsuba3)</sup> and Dr.Jit<sup>[[55]](../../../docs/Citations.md#jakob-2022)</sup>, whose CUDA
and LLVM backends the two variants run on, both used as published. The file list is Mitsuba's WSL 2 page (`docs/src/optix_setup.rst` in its
repository); what changed is where the files go: that page copies them into Windows' own WSL driver folder, a system
change, while here they stay in a user folder that `DRJIT_LIBOPTIX_PATH` (read by Dr.Jit's core library, drjit-core)
points at.

### Cost sweep

`fitted_variant.py sweep` fits at the variant's triangle budget and scores
each cost weight against the camera path's held-out views.

```sh
"$GPU_ENV/bin/python3" launcher/tools/r3d/fitted_variant.py sweep SCENE.scene.toml --variant NAME \
    --cost-weights 0,0.1 --out scratch/sweep
```

The sweep predicts frame time with `board_cost_weights.txt`. Optional
`--board-ms` readings follow cost-weight order. `--smoke` uses a few fit
steps per point. The output directory contains `sweep.csv` and `pareto.png`.

The front joins points for which no other point is no slower and no less
accurate. Its knee is the front point with the greatest perpendicular distance
from the chord between the front's end points after both axes are normalized.

The [documentation stages](../render/doc_stages.py)
rebuild fitted comparisons and sweeps with this recipe API, write measured
Markdown blocks with the shared doc writer, and consume board captures to
refit the cost weights. Host scoring uses the engine's
[scene viewer](../render/scene_viewer.sh) with the supplied scene and renderer.
[doc_images_demo.sh](../render/doc_images_demo.sh) owns the demo's CPU images
and measured tables. The GPU smoke mode publishes no images or tables.

## Cost-aware fit

The fit moves geometry and changes colour, with an optional cost term for frame time.

| Stage | What it does | Where |
|---|---|---|
| Cost term | `--cost-model board_cost_weights.txt --cost-weight L` adds L dE76 per predicted millisecond to the loss: the model's drawn-triangle, row and pixel terms, differentiable in the vertex positions | `appearance_simplify.predicted_ms`, `cost_model.triangle_terms` |
| Normal term | `--normal-weight L` adds L times the mean L1 distance between the mesh's interpolated vertex normals and the reference's normal buffer (`reference_render.py --normals`, `NNNN.normal.npy` beside each image) where both cover a pixel; `--score` fits nothing and prints the start's mean normal angle, and with `--angle-dir` writes each pose's per-pixel angle for `render_compare.py --angle-column` | `appearance_simplify.normal_l1`, `normal_error` |
| Warm start | `--refine-to N` splits the longest edge of the start's worst triangles, by dE summed over the pixels they show, both sides of an edge at once, until N; a fitted coarse mesh then starts a finer fit | `appearance_simplify.refine`, `tessellate.split_marked_edges` |

The cost model's weights come from board frame times of meshes with
different triangle counts and overdraw, fitted by non-negative least squares<sup>[[6]](../../../docs/Citations.md#lawson-1974)</sup>,
and live with those frames in
[board_cost_weights.txt](board_cost_weights.txt): a `feature` row naming the
columns, the `weight` row, and one `frame LABEL POSE MS feature...` row per
measured frame.

```sh
$PY tools/r3d/cost_model.py features NAME.bundle --poses BOARD_POSES   # a frame row's features
$PY tools/r3d/cost_model.py fit tools/r3d/board_cost_weights.txt                 # refit the frames: the weight row
$PY tools/r3d/cost_model.py predict NAME.bundle --poses BOARD_POSES --weights tools/r3d/board_cost_weights.txt
```

`BOARD_POSES` are the poses the board's frame-cost suite times, at its render
size, so a feature row lines up with a measured frame.

## Triangle sizes

```sh
./launcher/tools/r3d/report_triangle_sizes.sh --mesh NAME POSES|- [--write DIR | --against DIR]
```

How many of a baked mesh's drawn triangles cover 0, 1, 2-4 or more pixel
centres at each pose, which sizes the rasterizer's small-triangle work.
After the poses comes a Markdown table of the triangles the draw itself
hands `r3d_span`, by shading mode (one colour, a face colour over the depth
plane, or every plane): the share whose bounding box holds at most 2 x 2 up
to 5 x 5 pixel centres, which is what a centre-by-centre path with that
limit would take. The script builds the pipeline to pass each triangle
through the tool on its way to `r3d_span`, so the boxes are the ones the
rasterizer chooses its path by.
`--mesh` names the mesh's asset id, read from the pack that holds it, written from the tree or in the folder `AUTANA_ASSET_DIR` names;
`POSES` is a text file of `size`, `lens` and `pose` lines, its format in
[`triangle_sizes.h`](triangle_sizes.h), and `-` reads it from standard
input: a scene prints its poses from its own camera rather than keeping a
copy that can go stale.
`--write` keeps each pose's frame and `--against` diffs a later build's
frames with them, pixel by pixel.
