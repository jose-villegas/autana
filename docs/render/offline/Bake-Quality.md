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

<!-- generated: sponza-fidelity sha256=0dbb14e626e79c7a8894c1ca3d175a222b53d0332a574d383f9dfa477c53cd8d -->
| Variant | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Edge dE76 | Interior dE76 |
|---|---|---|---|---|---|---|---|
| atrium_fitted_full | 6.006 | 17.659 | 2.647 | 0.1489 | 0.7377 | 11.279 | 4.859 |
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

<!-- generated: sponza-gpu sha256=b3b8857a1ce04370b6f2c1398d1caddb1c557d12a188b46c94d436e147571b95 -->
| Mesh | Triangles | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Normal angle | Predicted ms |
|---|---|---|---|---|---|---|---|---|
| start | 23836 | 8.981 | 26.118 | 5.487 | 0.2041 | 0.6436 | 18.521 | 63.694 |
| fit | 24392 | 5.816 | 17.287 | 2.573 | 0.1360 | 0.7520 | 17.510 | 64.618 |

![appearance-indirect](../../images/render/gpu/appearance-indirect.png)
![appearance-indirect.crops](../../images/render/gpu/appearance-indirect.crops.png)
<!-- /generated: sponza-gpu -->

### Cost and normal sweeps

The cost sweep varies the cost weight and compares held-out error against
predicted frame time. Predictions use the board's cost model.

<!-- generated: sponza-budget sha256=5f06ffb328310ecfd93beeedb6a264e0672d32d64e1a87e4eb5b3bd65abc1392 -->
| Cost weight | Triangles | Mean dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Predicted ms |
|---|---|---|---|---|---|---|
| 0.0 | 24392 | 5.816 | 2.573 | 0.1360 | 0.7520 | 64.618 |
| 0.1 | 24394 | 5.810 | 2.572 | 0.1361 | 0.7509 | 63.833 |

![Cost weight sweep](../../images/render/gpu/appearance-pareto.png)
<!-- /generated: sponza-budget -->

The normal sweep varies only the recipe's normal term; the heatmaps show where
the geometry's normals leave the source's.

<!-- generated: sponza-normal sha256=56fe567e365f4d8be09bf23067f0d5592278bfeb91fc7cb6676cc2b17e9d88fd -->
| Normal weight | Triangles | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Normal angle | Predicted ms |
|---|---|---|---|---|---|---|---|---|
| normal-0 | 24391 | 5.823 | 17.312 | 2.576 | 0.1361 | 0.7515 | 17.936 | 64.682 |
| normal-0.1 | 24394 | 5.830 | 17.317 | 2.583 | 0.1361 | 0.7519 | 17.914 | 64.658 |
| normal-0.3 | 24355 | 5.824 | 17.291 | 2.586 | 0.1363 | 0.7510 | 17.775 | 64.431 |
| normal-1 | 24392 | 5.816 | 17.287 | 2.573 | 0.1360 | 0.7520 | 17.510 | 64.618 |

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
