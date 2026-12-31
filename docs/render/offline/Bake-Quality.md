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

<!-- generated: sponza-fidelity sha256=1a0e18a4cc0933110d70aee542b9f8e79fb2f643278bfb7ef02e9508de9893d8 -->
| Variant | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Edge dE76 | Interior dE76 |
|---|---|---|---|---|---|---|---|
| atrium_fitted_full | 6.085 | 17.740 | 2.760 | 0.1522 | 0.7360 | 11.362 | 4.940 |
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

<!-- generated: sponza-gpu sha256=e12cff831108424544e82e370e0f98467c587e811d666746a384f489d18de81e -->
| Mesh | Triangles | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Normal angle | Predicted ms |
|---|---|---|---|---|---|---|---|---|
| start | 23586 | 8.136 | 24.622 | 4.593 | 0.1825 | 0.6776 | 18.411 | 66.124 |
| fit | 23720 | 6.088 | 18.835 | 2.733 | 0.1421 | 0.7410 | 18.214 | 66.202 |

![appearance-indirect](../../images/render/gpu/appearance-indirect.png)
![appearance-indirect.crops](../../images/render/gpu/appearance-indirect.crops.png)
<!-- /generated: sponza-gpu -->

### Cost and normal sweeps

The cost sweep varies the cost weight and compares held-out error against
predicted frame time. Predictions use the board's cost model.

<!-- generated: sponza-budget sha256=51873f743b4da26cbbcfdcb272ea662df442f2041053b14072a5981d306ca481 -->
| Cost weight | Triangles | Mean dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Predicted ms |
|---|---|---|---|---|---|---|
| 0.0 | 23720 | 6.088 | 2.733 | 0.1421 | 0.7410 | 66.202 |
| 0.1 | 23723 | 6.082 | 2.731 | 0.1420 | 0.7408 | 66.006 |

![Cost weight sweep](../../images/render/gpu/appearance-pareto.png)
<!-- /generated: sponza-budget -->

The normal sweep varies only the recipe's normal term; the heatmaps show where
the geometry's normals leave the source's.

<!-- generated: sponza-normal sha256=144f1628f52b4a43230c7e3c81a13f7357eeef4b0109f7dc01f0ab9fb6b8fc5e -->
| Normal weight | Triangles | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Normal angle | Predicted ms |
|---|---|---|---|---|---|---|---|---|
| normal-0 | 23719 | 6.086 | 18.829 | 2.735 | 0.1420 | 0.7411 | 18.248 | 66.203 |
| normal-0.1 | 23721 | 6.090 | 18.842 | 2.739 | 0.1421 | 0.7409 | 18.238 | 66.193 |
| normal-0.3 | 23724 | 6.085 | 18.835 | 2.737 | 0.1420 | 0.7412 | 18.233 | 66.125 |
| normal-1 | 23720 | 6.088 | 18.835 | 2.733 | 0.1421 | 0.7410 | 18.214 | 66.202 |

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

<!-- generated: sponza-indirect sha256=eaea5740d1701f02e3e11ecb3919fdd1e426930c12103e5173cb7db1cecb91dd -->
| Variant | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Edge dE76 | Interior dE76 |
|---|---|---|---|---|---|---|---|
| atrium_fitted_full, direct light | 9.532 | 22.411 | 7.523 | 0.2399 | 0.6460 | 15.122 | 8.490 |
| atrium_fitted_full, indirect light | 6.698 | 19.944 | 3.372 | 0.1599 | 0.7165 | 13.379 | 5.465 |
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

<!-- generated: sponza-indirect-look sha256=8485ccc6618c0fb98c3e845febba564b1ccb05afdbebaff2793e79644855672c -->
| Look | Mean dE76, physical | Mean dE76, own | p95 dE76, physical | Blurred dE76, physical | Blurred dE76, own | Mean FLIP, physical | Mean FLIP, own | Luma SSIM, physical | Luma SSIM, own |
|---|---|---|---|---|---|---|---|---|---|
| Direct light only | 9.532 | - | 22.411 | 7.523 | - | 0.2399 | - | 0.6460 | - |
| intensity 1 | 6.698 | 6.698 | 19.944 | 3.372 | 3.372 | 0.1599 | 0.1599 | 0.7165 | 0.7165 |
| intensity 2 | 8.049 | 7.993 | 21.542 | 5.064 | 4.401 | 0.2068 | 0.1869 | 0.6957 | 0.6700 |
| intensity 3 | 9.969 | 8.715 | 24.072 | 7.217 | 4.906 | 0.2656 | 0.2057 | 0.6687 | 0.6389 |
| albedo boost 2 | 8.642 | 8.064 | 21.742 | 5.795 | 4.372 | 0.2254 | 0.1877 | 0.6913 | 0.6650 |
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
