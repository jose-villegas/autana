# Offline: import, bake, fit

The host half of the [render pipeline](../README.md): a source model becomes
lit meshes the board draws without lighting them. Everything here runs on the
CPU, except the fit, which needs a CUDA GPU.

```mermaid
flowchart LR
    Src[source model<br/>+ import file] --> Geo[alpha mask,<br/>visibility, thin]
    Geo --> Light[bake light]
    Light --> Simp[simplify]
    Simp --> Fit[fit<br/>optional]
    Fit --> Out[meshlets,<br/>lit mesh entry]
```

| Stage | Reads → writes | Settings | Owner |
|---|---|---|---|
| Source model | OBJ, glTF, FBX or .blend with materials → triangles with materials and UVs | `[source]` | [Mesh-Import.md](Mesh-Import.md#source) |
| Alpha mask | triangles, textures → fewer triangles; the board does not alpha-test | `geometry.alpha_mask` | [Mesh-Import.md](Mesh-Import.md#alpha_mask) |
| Visibility | triangles, the camera's region or path → the seen triangles | the renderer's `visibility` | [Scene-Files.md](../scene/Scene-Files.md#visibility-camera_region) |
| Thin | seen triangles → a share of one material's, for dense foliage | `geometry.thin` | [Mesh-Import.md](Mesh-Import.md#thin) |
| Light | triangles, the scene's lights → a colour per vertex or face; rays traced by Mitsuba<sup>[[15]](../../Citations.md#mitsuba3)</sup> on the CPU | `[bake]`, `[indirect]`, `[sky]`, `[ambient]`, `tonemap_white` | [Bake-Method.md](Bake-Method.md), [Scene-Files.md](../scene/Scene-Files.md#bake) |
| Simplify | lit triangles → the variant at its budget: the fit's start | `geometry.simplify`, the variant's `triangles` | [Mesh-Import.md](Mesh-Import.md#simplify) |
| Fit | the start, reference renders → the fitted mesh; CUDA GPU, else the start is the mesh | the renderer's `fit` | [Appearance-Fit.md](Appearance-Fit.md) |
| Meshlets | the final mesh → clusters and nodes inside a `.bundle` | `geometry.meshlet_triangles` | [Baked-Mesh.md](Baked-Mesh.md#meshlets) |
| Asset pack | a scene, its meshes and clip → one pack per root | an app's demo assets | [Building-Packs.md](../../assets/Building-Packs.md#packs) |

| Page | Covers |
|---|---|
| [Mesh-Import.md](Mesh-Import.md) | The import file and its options, the geometry steps, objects and instances, the offline tools |
| [Flattening.md](Flattening.md) | Which surfaces become pictures: signs, whole fronts, hedges; the order of the rules, what is lost and why a sign was left alone |
| [Cards.md](Cards.md) | How masked quads replace railings and foliage and keep thin bars visible at a distance |
| [Bake-Method.md](Bake-Method.md) | How a bake's light is computed: local occlusion, bounced light, the fidelity scores |
| [Appearance-Fit.md](Appearance-Fit.md) | Fitting a baked mesh to reference renders: what each `fit` key does, the stages, the loss |
| [Bake-Quality.md](Bake-Quality.md) | What each bake option buys, measured against the source, with every comparison image |
| [Impostors.md](Impostors.md) | A carved prototype's last level: its cards, when the bake keeps them, where they switch in and what they save |
| [Baked-Mesh.md](Baked-Mesh.md) | The mesh a bake writes: clusters, the tree, meshlets ([LMSH](../../assets/formats/LMSH.md)) |

The scene options that drive a bake (`bake`, `visibility`, `shading`, `fit`)
are set per renderer in the [scene file](../scene/Scene-Files.md#mesh_renderer).

## Where the time goes

Every step runs on the CPU except the fit, which needs a CUDA GPU. The chart
gives each step's share of a bake; seconds depend on the machine, so time your
own with:

```sh
python launcher/tools/render/bake_steps.py SCENE.scene.toml [--mesh NAME]
```

<!-- generated: bake-steps sha256=2695ccb79a0d5b44c01941b29d2b5f332d6d231a7cadf7a24b46cd92dfc4012a -->
![Bake steps](../../images/render/gpu/bake-steps.png)

Peak memory: 7.8 GiB of RAM (in simplify) and 5.4 GiB of VRAM (in fit).

<details><summary>Bake steps</summary>

| Variant | Step | Share of variant | Triangles in | Triangles out | Peak RAM MiB | Peak VRAM MiB |
|---|---|---|---|---|---|---|
| fit-start | source load | 1% | 0 | 262267 | 1636.9 | not available |
| fit-start | stacked copies | 0% | 262267 | 262267 | 1632.8 | not available |
| fit-start | alpha mask | 0% | 262267 | 245465 | 1635.3 | not available |
| fit-start | cards | 18% | 262267 | 300 | 2244.9 | not available |
| fit-start | midsurface | 0% | 227342 | 181580 | 2060.8 | not available |
| fit-start | visibility | 1% | 181580 | 168041 | 2299.5 | not available |
| fit-start | thin | 0% | 168041 | 169870 | 2126.2 | not available |
| fit-start | light | 10% | 169870 | 651231 | 3991.9 | not available |
| fit-start | simplify | 68% | 651231 | 23586 | 8037.2 | not available |
| fit-start | meshlets | 2% | 26765 | 29209 | 7689.6 | not available |
| fit-start | write | 0% | 23586 | 23586 | 7689.6 | not available |
| fit | fit | 100% | 23586 | 23720 | 7807.0 | 5516.0 |

</details>
<!-- /generated: bake-steps -->

The GPU stage writes the `bake-steps` chart and rows from its own rebakes and
fits. Refresh them on a machine with a CUDA GPU with:

```sh
sh launcher/tools/render/render_doc_images.sh --stage gpu
```

RAM peaks are sampled process RSS; only GPU steps read VRAM. Each fitted
input's rebake is `fit-start`, with its fit on its own row. `meshlets` builds
every mesh of the bundle, the rest and each copy mesh, so its counts sum them. The machine's
hardware and versions go in the stage's `measurements.json`.
