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

<!-- generated: sponza-fidelity sha256=b40e038e99488410dba0e5ce0459673294ac2fdd39a136b12da28d327edc4b9a -->
| Variant | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Edge dE76 | Interior dE76 |
|---|---|---|---|---|---|---|---|
| atrium_fitted_full | 5.853 | 16.942 | 2.559 | 0.1476 | 0.7362 | 11.142 | 4.708 |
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

<!-- generated: sponza-indirect sha256=78826d14bdcefdd1771d4833fff4604173b9ec00165155fe10a31a4c145ba77e -->
| Variant | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Edge dE76 | Interior dE76 |
|---|---|---|---|---|---|---|---|
| atrium_fitted_full, direct light | 10.143 | 24.441 | 8.249 | 0.2564 | 0.6288 | 16.434 | 8.945 |
| atrium_fitted_full, indirect light | 6.665 | 21.555 | 3.182 | 0.1652 | 0.7069 | 14.628 | 5.174 |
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

<!-- generated: sponza-indirect-look sha256=ad9b9a3e8989cd2dfb9ef2035ea1784ef8e0866813fef3b2b633a9c71fb2cc9e -->
| Look | Mean dE76, physical | Mean dE76, own | p95 dE76, physical | Blurred dE76, physical | Blurred dE76, own | Mean FLIP, physical | Mean FLIP, own | Luma SSIM, physical | Luma SSIM, own |
|---|---|---|---|---|---|---|---|---|---|
| Direct light only | 10.143 | - | 24.441 | 8.249 | - | 0.2564 | - | 0.6288 | - |
| intensity 1 | 6.665 | 6.665 | 21.555 | 3.182 | 3.182 | 0.1652 | 0.1652 | 0.7069 | 0.7069 |
| intensity 2 | 8.068 | 7.577 | 23.074 | 4.717 | 3.686 | 0.2080 | 0.1885 | 0.6843 | 0.6634 |
| intensity 3 | 10.216 | 8.147 | 25.296 | 7.288 | 3.994 | 0.2690 | 0.2051 | 0.6521 | 0.6306 |
| albedo boost 2 | 8.923 | 7.832 | 24.168 | 5.725 | 3.846 | 0.2319 | 0.1956 | 0.6699 | 0.6490 |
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
