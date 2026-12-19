# Bake Quality

What each bake option buys, measured on the Sponza atrium along its flythrough
against the source model lit per pixel. How a bake is made and scored is
[Bake-Method.md](Bake-Method.md); the settings are in [Scene-Files.md](../scene/Scene-Files.md).
Every image, chart and table here is regenerated from the source
([Render-Harness.md](../../tools/Render-Harness.md#images-in-these-docs)).

## Fidelity against the source

The scene's fitted bake scored against the source lit per pixel at the
camera-path poses; the scores are defined in
[Bake-Method.md](Bake-Method.md#fidelity-against-a-reference).

![Colour error and structure of the scene's fitted bake](../../images/render/sponza-fidelity.png)

<details>
<summary>Fidelity scores</summary>

<!-- generated: sponza-fidelity sha256=fbe76b728bbaa29fb7d0f9898b29ab9b0720aab55b9973a523b718f0163d212f -->
| Variant | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Edge dE76 | Interior dE76 |
|---|---|---|---|---|---|---|---|
| atrium_fitted_full | 5.859 | 16.925 | 2.561 | 0.1475 | 0.7362 | 11.134 | 4.718 |
<!-- /generated: sponza-fidelity -->

</details>

The reference, the [allocated import](Mesh-Import.md#shared-shape-error), and the fitted result.
The import and fit have the same triangles. Their ΔE heatmaps share one colour scale.

![Reference, simplifier, fit, and each one's error heatmap on one scale](../../images/render/bake-fidelity-full-sheet.png)

### Appearance fit

The fit is appearance-driven simplification<sup>[[1]](../../Citations.md#hasselgren-2021)</sup>;
[Against the paper](Appearance-Fit.md#against-the-paper) lists what it changes.
The GPU stage rebuilds the fit's start and the fit from the
scene's recipe and scores them against held-out poses. These are scratch
outputs; the board table measures the committed asset.

<!-- generated: sponza-gpu sha256=ceec6141c68921b93ae967041fa584e14cde2cdd889b0784fa5734911721ae6a -->
| Mesh | Triangles | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Normal angle | Predicted ms |
|---|---|---|---|---|---|---|---|---|
| start | 23836 | 7.645 | 23.138 | 3.828 | 0.1860 | 0.6704 | 18.145 | 63.394 |
| fit | 24494 | 5.868 | 17.771 | 2.586 | 0.1383 | 0.7493 | 17.421 | 64.575 |

![appearance-indirect](../../images/render/gpu/appearance-indirect.png)
![appearance-indirect.crops](../../images/render/gpu/appearance-indirect.crops.png)
<!-- /generated: sponza-gpu -->

### Cost and normal sweeps

The cost sweep varies the cost weight and compares held-out error against
predicted frame time. Predictions use the board's cost model.

<!-- generated: sponza-budget sha256=2676d51a9123d8028c2b712dc2e4315975bfd4451af171c08d814b9cb026123c -->
| Cost weight | Triangles | Mean dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Predicted ms |
|---|---|---|---|---|---|---|
| 0.0 | 24494 | 5.868 | 2.586 | 0.1383 | 0.7493 | 64.575 |
| 0.1 | 24506 | 5.881 | 2.602 | 0.1387 | 0.7482 | 63.964 |

![Cost weight sweep](../../images/render/gpu/appearance-pareto.png)
<!-- /generated: sponza-budget -->

The normal sweep varies only the recipe's normal term; the heatmaps show where
the geometry's normals leave the source's.

<!-- generated: sponza-normal sha256=90395ab33f5504f814fd23a6a136fd6de5bcd17d2d943e3cef38a6649403ad58 -->
| Normal weight | Triangles | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Normal angle | Predicted ms |
|---|---|---|---|---|---|---|---|---|
| normal-0 | 24506 | 5.866 | 17.831 | 2.585 | 0.1384 | 0.7485 | 17.831 | 64.627 |
| normal-0.1 | 24505 | 5.865 | 17.837 | 2.575 | 0.1381 | 0.7484 | 17.732 | 64.607 |
| normal-0.3 | 24512 | 5.874 | 17.840 | 2.588 | 0.1382 | 0.7491 | 17.839 | 64.469 |
| normal-1 | 24494 | 5.868 | 17.771 | 2.586 | 0.1383 | 0.7493 | 17.421 | 64.575 |

![Normal angle heatmaps](../../images/render/gpu/appearance-normal-heat.png)
<!-- /generated: sponza-normal -->

### Board measurements

The bake's frame cost along the flythrough, timed on the board by the perf
suite: the median of its mean over captures of one firmware commit. Its
per-pose timings fit the cost weights the predicted times above use.

<!-- generated: sponza-board sha256=004310de23d1d3ede4be5737fea3df96589330524e3c9e8b073803d2c099c13d -->
Run the documented stage to populate this comparison from current inputs.
<!-- /generated: sponza-board -->

<!-- generated: sponza-board-model sha256=004310de23d1d3ede4be5737fea3df96589330524e3c9e8b073803d2c099c13d -->
Run the documented stage to populate this comparison from current inputs.
<!-- /generated: sponza-board-model -->

## Indirect light

The scene's [bake-indirect settings](../scene/Scene-Files.md#bake-indirect) lift the
shadowed arcade ceilings and the column sides the sun misses, and tint a column
beside a banner with its colour. The renderer draws the precomputed colours.

Direct against indirect bakes of the scene's mesh, scored against the source
lit per pixel with physical bounced light. Both are bakes of the physical look,
the scene without its `[indirect]` table and occlusion.

![Mean and p95 error and SSIM of the direct and indirect bakes](../../images/render/sponza-indirect.png)

<details>
<summary>Indirect light scores</summary>

<!-- generated: sponza-indirect sha256=a655c6889549d17f230190aca8f2028e2658b58a5a14d11b19c6ce75d1b81837 -->
| Variant | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Edge dE76 | Interior dE76 |
|---|---|---|---|---|---|---|---|
| atrium_fitted_full, direct light | 10.095 | 24.427 | 8.193 | 0.2544 | 0.6276 | 16.569 | 8.873 |
| atrium_fitted_full, indirect light | 6.709 | 21.633 | 3.247 | 0.1663 | 0.7078 | 14.654 | 5.223 |
<!-- /generated: sponza-indirect -->

</details>

The reference beside the scene's standard mesh fitted with direct and with
indirect light, each with its ΔE heatmap against the reference.

![Reference, direct-light bake and indirect bake, with error heatmaps](../../images/render/gpu/bake-indirect-compare.png)

The places the two fits differ most, the reference above them.

![Where bounce light changes the picture](../../images/render/gpu/bake-indirect-compare.crops.png)

| Where | Why bounce barely shows |
|---|---|
| Sunlit floor under a curtain | Direct light dominates; the small coloured term vanishes in the tone map and RGB565 |
| Shaded column | Bounce can exceed direct light, but both stay near black |
| Below a triangle | The reference resolves bounce detail finer than the mesh's vertex or face spacing |

The bounce itself is checked in linear light by a floor beside a sunlit wall
in [`test_r3d_path_bake.py`](../../../launcher/tools/tests/test_r3d_path_bake.py).
A Sponza bounce measurement needs the alpha-masked source and linear radiance,
not encoded vertex colours.

### Indirect look

The scene's [`[indirect]` table](../scene/Scene-Files.md#indirect) sets `intensity`, a
multiplier on bounced light, and `albedo_boost`, a multiplier on the
reflectance bounces use. The reference reads it too, so each look is scored
twice: against the physical reference (look and bake error together) and
against its own (bake error alone). The sheet shows the physical reference
above the bakes and each look's own reference below.
The sheet fits the standard mesh in each look, at the last held-out pose.

![Physical reference and each look's own, with the bakes and their error heatmaps](../../images/render/gpu/bake-indirect-look.png)

![Mean error of each look against the physical reference and its own; direct light has no look of its own, so one bar](../../images/render/sponza-indirect-look.png)

<details>
<summary>Look scores</summary>

<!-- generated: sponza-indirect-look sha256=fee7503e952b87d577ee30a9596029e455c5102db2d90a4220f02a6e3e37b347 -->
| Look | Mean dE76, physical | Mean dE76, own | p95 dE76, physical | Blurred dE76, physical | Blurred dE76, own | Mean FLIP, physical | Mean FLIP, own | Luma SSIM, physical | Luma SSIM, own |
|---|---|---|---|---|---|---|---|---|---|
| Direct light only | 10.095 | - | 24.427 | 8.193 | - | 0.2544 | - | 0.6276 | - |
| intensity 1 | 6.709 | 6.709 | 21.633 | 3.247 | 3.247 | 0.1663 | 0.1663 | 0.7078 | 0.7078 |
| intensity 2 | 8.096 | 7.522 | 22.932 | 4.753 | 3.606 | 0.2088 | 0.1869 | 0.6836 | 0.6629 |
| intensity 3 | 10.296 | 8.155 | 25.688 | 7.330 | 4.004 | 0.2716 | 0.2066 | 0.6488 | 0.6280 |
| albedo boost 2 | 8.925 | 7.781 | 24.112 | 5.739 | 3.806 | 0.2314 | 0.1931 | 0.6711 | 0.6502 |
<!-- /generated: sponza-indirect-look -->

</details>

## Local occlusion

The scene's [`[bake].ao`](../scene/Scene-Files.md#bake-ao) scales the ambient light,
and with `indirect = true` the bounced light, by how closed in a point is.
These images start from the physical look with a brighter ambient light, so
the occlusion has something to scale. The reference applies it per pixel and
the bake per vertex.

The sheet is the reference and the standard mesh fitted without and with
occlusion, at two held-out poses, each with its error heatmap.

![Reference, bake without occlusion and bake with it, with error heatmaps](../../images/render/gpu/bake-ao-compare.png)

The places the two fits differ most, the reference above them.

![Where occlusion changes the picture](../../images/render/gpu/bake-ao-compare.crops.png)

The factor alone, beside the reference:
[Bake-Method.md](Bake-Method.md#local-occlusion-implementation).
