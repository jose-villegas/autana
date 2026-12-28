# Dynamic resolution

A scene's camera can draw each frame at a render size picked to hold a frame
budget, instead of one fixed scale. The sizes are a ladder of steps, finest
first. Below, the two presentation choices first, then how a size is chosen,
then the measurements.

## Camera presentation

A camera can draw half the rows and let the present fill the rest.
`CAMERA_PRESENT_SCANLINE` darkens every second row, `CAMERA_PRESENT_DOUBLE`
repeats it, and `CAMERA_PRESENT_NEAREST` (the default) draws the full height.

The GIFs show the same flythrough in each mode. The dark lines run along the
panel's rows, which is vertical in this orientation.

| NEAREST | SCANLINE | DOUBLE |
|---|---|---|
| ![Nearest presentation](../../images/render/sponza-present-nearest.gif) | ![Scanline presentation](../../images/render/sponza-present-scanline.gif) | ![Doubled presentation](../../images/render/sponza-present-double.gif) |

One call turns it on; there are no other settings:

<!-- generated: scene-present-example check: python launcher/tools/gen/examples_doc.py --check -->
```c
/* Presentation: choose how the camera's rendered rows reach the panel. */
#include "scene/camera/camera.h"
#include "scene/scene.h"

static bool
present_example(entity_t cam) {
    return camera_set_present(cam, CAMERA_PRESENT_SCANLINE);
}
```
<!-- /generated: scene-present-example -->

| Mode | Rows drawn | Look |
|---|---|---|
| `CAMERA_PRESENT_NEAREST` | The chosen render height | The default picture |
| `CAMERA_PRESENT_SCANLINE` | Half that height | Each row twice, the second dimmed to `UPSCALE_SCANLINE_KEEP` |
| `CAMERA_PRESENT_DOUBLE` | Half that height | Each row twice, unchanged |

The halved draw expands into [the half picture](../Rendering-Options.md#render-scale-and-the-half-picture), as in `render_context_compose()` below. When its row map is uneven, such as a dynamic-resolution step whose height does not divide the half height, the rows are copied without the dimmed line.

The saving comes from the halved draw: fewer rows, spans and edge steps. SCANLINE adds a darkened copy of every second row; DOUBLE costs a little less.

On a dense benchmark scene SCANLINE cut the frame by about a quarter; the measured tables are in the test app's tools README.

## Upscaling within a surface

Off by default: `UPSCALE_FILTER_SURFACE` in [`render/upscale.h`](../../../launcher/main/render/upscale.h), set with `render_context_set_upscale_filter()`.

It applies to the steps that compose into the half picture, and is joint bilateral upsampling<sup>[[101]](../../Citations.md#kopf-2007)</sup> with a yes-or-no range weight.

![Nearest and surface against the reference, with each one's dE](../../images/render/upscale-surface.png)

![Edge crops: reference, nearest, surface](../../images/render/upscale-surface.crops.png)

| Stage | Nearest | Surface |
|---|---|---|
| Compose, rows to the half height | each row its nearest source row | blends the two source rows around it when their depths are one surface, else takes the nearer |
| Compose, same loop | - | writes a seam bit per half-picture pixel: another surface right of it or below it |
| Present, 2x expand | each pixel to a 2x2 block | centre-aligned 2x bilinear, a quarter of each neighbour, except across a seam |

Two depths are one surface when they differ by at most the nearer's
1/2^`UPSCALE_SURFACE_STEP_SHIFT`. Clear against drawn is always a seam.

<!-- generated: dynres-upscale sha256=f8fc00f6e2577f9224f9fd9a24ffacdae155f4c00673c76f94f955200bae1121 -->
| Scene | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM |
|---|---|---|---|---|---|
| bistro-fitted-full | 7.399 → 7.370 (-0.029) | 23.249 → 22.649 (-0.600) | - | - | - |
| sponza-fitted-full | 5.956 → 5.931 (-0.026) | 16.440 → 15.931 (-0.509) | - | - | - |
| sponza-fitted | 6.609 → 6.574 (-0.035) | 18.854 → 18.355 (-0.498) | - | - | - |
| sponza-flat-fitted | 5.823 → 5.750 (-0.072) | 16.818 → 16.044 (-0.774) | - | - | - |
| sponza | 9.756 → 9.663 (-0.093) | 28.684 → 28.004 (-0.680) | - | - | - |
| sponza-flat | 12.962 → 12.733 (-0.230) | 44.304 → 43.087 (-1.217) | - | - | - |
| sponza-lite | 11.513 → 11.443 (-0.070) | 34.078 → 33.556 (-0.522) | - | - | - |

At 184x224, each cell is nearest → surface (change), the mean over the path's frames against the reference at full size; lower dE and higher SSIM are closer.

<details>
<summary>Every size, with edge and interior dE</summary>

| Scene | Size | Mean dE76 | p95 dE76 | Blurred dE76 | Mean FLIP | Luma SSIM | Edge dE76 | Interior dE76 |
|---|---|---|---|---|---|---|---|---|
| bistro-fitted-full | 184x224 | 7.399 → 7.370 | 23.249 → 22.649 | - | - | - | 11.242 → 11.180 | 4.956 → 4.951 |
| bistro-fitted-full | 184x149 | 7.538 → 7.482 | 23.832 → 22.911 | - | - | - | 11.568 → 11.441 | 4.997 → 4.988 |
| bistro-fitted-full | 184x112 | 7.580 → 7.561 | 24.038 → 23.157 | - | - | - | 11.675 → 11.599 | 5.005 → 5.024 |
| sponza-fitted-full | 184x224 | 5.956 → 5.931 | 16.440 → 15.931 | - | - | - | 10.274 → 10.178 | 4.598 → 4.597 |
| sponza-fitted-full | 184x149 | 6.128 → 6.064 | 17.212 → 16.367 | - | - | - | 10.793 → 10.566 | 4.655 → 4.645 |
| sponza-fitted-full | 184x112 | 6.174 → 6.158 | 17.454 → 16.725 | - | - | - | 10.936 → 10.824 | 4.667 → 4.684 |
| sponza-fitted | 184x224 | 6.609 → 6.574 | 18.854 → 18.355 | - | - | - | 11.554 → 11.434 | 5.059 → 5.051 |
| sponza-fitted | 184x149 | 6.741 → 6.672 | 19.467 → 18.676 | - | - | - | 11.949 → 11.732 | 5.102 → 5.083 |
| sponza-fitted | 184x112 | 6.767 → 6.734 | 19.553 → 18.836 | - | - | - | 12.029 → 11.891 | 5.110 → 5.111 |
| sponza-flat-fitted | 184x224 | 5.823 → 5.750 | 16.818 → 16.044 | - | - | - | 10.310 → 10.083 | 4.407 → 4.384 |
| sponza-flat-fitted | 184x149 | 6.000 → 5.890 | 17.748 → 16.493 | - | - | - | 10.859 → 10.500 | 4.462 → 4.432 |
| sponza-flat-fitted | 184x112 | 6.041 → 5.993 | 17.925 → 16.879 | - | - | - | 10.977 → 10.777 | 4.477 → 4.477 |
| sponza | 184x224 | 9.756 → 9.663 | 28.684 → 28.004 | - | - | - | 15.850 → 15.591 | 7.841 → 7.802 |
| sponza | 184x149 | 9.823 → 9.699 | 28.873 → 28.025 | - | - | - | 16.027 → 15.702 | 7.871 → 7.813 |
| sponza | 184x112 | 9.841 → 9.704 | 28.943 → 28.011 | - | - | - | 16.093 → 15.725 | 7.872 → 7.811 |
| sponza-flat | 184x224 | 12.962 → 12.733 | 44.304 → 43.087 | - | - | - | 20.669 → 20.063 | 10.532 → 10.423 |
| sponza-flat | 184x149 | 13.034 → 12.723 | 44.568 → 42.914 | - | - | - | 20.896 → 20.058 | 10.552 → 10.410 |
| sponza-flat | 184x112 | 13.019 → 12.708 | 44.527 → 42.834 | - | - | - | 20.849 → 20.046 | 10.547 → 10.395 |
| sponza-lite | 184x224 | 11.513 → 11.443 | 34.078 → 33.556 | - | - | - | 18.510 → 18.335 | 9.333 → 9.297 |
| sponza-lite | 184x149 | 11.554 → 11.452 | 34.200 → 33.545 | - | - | - | 18.637 → 18.372 | 9.345 → 9.296 |
| sponza-lite | 184x112 | 11.557 → 11.455 | 34.201 → 33.469 | - | - | - | 18.640 → 18.391 | 9.349 → 9.294 |

Each cell is nearest → surface.

</details>
<!-- /generated: dynres-upscale -->

Surface lowers p95 dE and raises SSIM at every step of every scored scene; mean dE moves less. Interiors blend, while depth edges keep their stairs, which is most of the edge error left.

## How a size is chosen

`render_context_compose()` expands a step that fits into the half picture
and upscales any other with [`render/upscale.h`](../../../launcher/main/render/upscale.h),
any ratio in either axis ([the rule](../Rendering-Options.md#render-scale-and-the-half-picture)).

The caller's chosen size is the top step; no policy draws finer. A frame under budget keeps its speed, and only a frame over budget steps down.

The code is `launcher/main/render/resolution/`. Resolution selection is a setting of the render context, not of a scene or a camera.

An app opts in with `render_context_set_dynamic_resolution()` ([Mesh-Rendering.md](../Mesh-Rendering.md#the-render-context)); with no call every frame draws at the context's fixed scale.

With [frame generation](Frame-Generation.md#with-dynamic-resolution) on, a
drawn frame is priced at the shown-frame budget, as without it.

| Policy | Chooses | From | Guards against flapping |
|---|---|---|---|
| Stepped controller | one step at a time, after the cost, never above the top | the mean of a window of measured frames against an up and a down threshold | a cooldown after each step that doubles when a step reverses the last one; a panic drop for one frame far over budget |
| Predictor | down any number of steps, up one, before the cost, never above the top | a linear model of the frame, priced at every step from the triangles culling kept this frame, then scaled and offset by what recent frames cost | going finer needs the next step to fit with a margin under the budget for a hold in time, which doubles when a step reverses the last one |

The predictor's model is fitted on the board on every mesh scene at every step ([below](#the-ladder-on-every-mesh-scene)). Live frames refit it with a two-state Kalman filter<sup>[[22]](../../Citations.md#kalman-1960)</sup>:

- It learns a scale and an offset on the fitted price from each frame's measured cost, and clips a single hitch frame.
- It leans back to the plain fit when frames stop disagreeing with it.
- A scale and an offset can be learnt from frames at any one step, which four separate weights cannot, so the fit's shape carries over to steps not drawn lately.

The scene's second path, which the fit never sees, measures how well the refit tracks a view the fit did not cover.

### The budget

The caller hands the whole frame's target; the cost a policy holds is the part that scales, the draw and the compose each step pays. That part's budget is the target less what shown frames paid outside it, learned:

| Piece | Rule |
|---|---|
| A frame's sample | its period, from one draw to the next, less its draw and compose and less what it waited for the panel (`gfx_present_waited_us()`), between 0 and the target |
| Which frames teach | frames a policy drew and timed, a handed-back held view's included; not generated, fixed or top-step held ones, nor a pause (`render_context_skip()`) |
| The average | exponential, with the weight TCP gives its smoothed round-trip time<sup>[[134]](../../Citations.md#rfc6298)</sup> (`SMOOTH_RTT_DIVISOR`), seeded by the first sample |
| The floor | the scaled part keeps at least `RESOLUTION_SCALED_MIN_PERCENT` of the target |

- Smoothing a measured frame time with the present's wait left out follows Binks<sup>[[135]](../../Citations.md#binks-2011)</sup>, which averages ten frames.
- The split, target less a learned unscaled cost, and its floor are this engine's own rules.
- A frame that finishes early and waits for the panel teaches the same cost as one that does not wait. The pass's yield is paid every frame, so it counts as cost.
- A new opt-in starts with nothing learned: its first frames are budgeted the whole target.

### What the scaled part covers

- Calibration uses the render context's compose decision, including expansion into the half picture.
- The present and whatever an app draws over the scene are not in it.
- The predictor culls before it chooses a size and draws from the scratch block's census list ([one entry](Culling.md#one-entry)).
- The list's offset is independent of render size, so the context reserves only the finest step's raster block.

### A held camera

While the camera holds still, with frame generation on or off, frames are drawn as [partial redraw](Partial-Redraw.md) draws them, at the top step and without being priced: the first redraws every row, later ones only the tiles that changed. A held frame that costs more than the budget hands size selection back to the policy until the view changes.

Handed back, the view is still held. Each frame is drawn at the policy's step as partial redraw draws it and [settles](Settle.md); the first at a new step redraws every row. Under `RENDER_STEPPED` a partial frame's live draw and its live rows' share of the compose teach the controller, so cheap held frames take it back up to the top; a whole one teaches nothing, as at the top. Under `RENDER_PREDICTED` the model chooses each step from the last frame's triangles but learns from none: its features are a whole frame's.

So each stop pays one whole frame at the top step, which is not judged: it says what a full redraw costs, not a held frame.

A frame that also [settles](Settle.md) is judged on its live draw and its live rows' share of the compose, never on the refined rows.

## Where a frame's time goes at each size

The raster brackets its stages for [frame cost](../../tools/Frame-Cost.md): `r3d.cull`, `r3d.transform`, `r3d.draw` and `r3d.upscale`.

The suite draws the test scene's path at every size on both cores, then again on one core with the span rasterizer stopped after each stage.

<!-- generated: dynres-stages sha256=f45bb0feea935543039fb55e97129d8be4ddcd872db439dde52516d1b2e28bb2 -->
<details>
<summary>Frame time at each of the 17 render sizes, both cores</summary>

| Render size | Divisor | Pixels | Frame mean | p50 | max |
|---|---|---|---|---|---|
| 368x448 | 1.00 | 100% | 94.1 | 92.8 | 113.2 |
| 368x358 | 1.00 x 1.25 | 80% | 79.2 | 78.7 | 95.6 |
| 368x298 | 1.00 x 1.50 | 67% | 69.5 | 68.6 | 84.4 |
| 294x358 | 1.25 | 64% | 72.7 | 72.5 | 87.2 |
| 276x336 | 1.33 | 56% | 68.2 | 68.3 | 82.2 |
| 368x224 | 1.00 x 2.00 | 50% | 58.0 | 57.9 | 71.3 |
| 184x448 | 2.00 x 1.00 | 50% | 69.2 | 69.2 | 82.2 |
| 245x298 | 1.50 | 44% | 60.3 | 60.5 | 73.1 |
| 184x358 | 2.00 x 1.25 | 40% | 59.0 | 59.4 | 70.8 |
| 245x224 | 1.50 x 2.00 | 33% | 51.9 | 52.6 | 63.4 |
| 184x298 | 2.00 x 1.50 | 33% | 52.8 | 53.6 | 64.0 |
| 210x256 | 1.75 | 33% | 54.1 | 55.3 | 64.8 |
| 184x224 | 2.00 | 25% | 45.4 | 46.4 | 57.2 |
| 184x179 | 2.00 x 2.50 | 20% | 40.5 | 40.7 | 49.9 |
| 184x149 | 2.00 x 3.01 | 17% | 37.6 | 38.9 | 47.4 |
| 147x179 | 2.50 | 16% | 40.1 | 40.2 | 49.6 |
| 122x149 | 3.02 | 11% | 35.8 | 36.6 | 43.8 |

Milliseconds.

</details>
<!-- /generated: dynres-stages -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/dynamic-resolution-stages-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/dynamic-resolution-stages.png">
  <img alt="Frame time by stage at each render size" src="../../images/render/dynamic-resolution-stages.png">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/dynamic-resolution-one-core-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/dynamic-resolution-one-core.png">
  <img alt="One-core time by span stage at each render size" src="../../images/render/dynamic-resolution-one-core.png">
</picture>

The questions the split answers, as differences between two sizes:

- A width equal to the panel's or half of it upscales whole rows or pixel pairs. Any other width pays the mapped upscale on top, so both ladders keep to those two widths.
- Halving the height saves far more than halving the width, since edges and attribute carry follow the height, so a ladder cuts the height first.
- 184x179 costs about what isotropic 2.5x (147x179) does, and 184x149 what 3x (122x149) does: the upscale they save pays for the pixels they keep.
- The one-core setup stage barely moves with size; no step goes under it.

The split times a full upscale at every size. A live frame half as wide and at most half as tall composes into the half picture instead, and the policies below are priced and flown with that compose.

<!-- generated: dynres-findings sha256=b6de6dd789bc75a2c9130251f7476144a2fa7cda1be7bffcd06b4e5a721203f0 -->
| Question | Compared | Frame | draw | upscale | 1 core: edges | carry | fill |
|---|---|---|---|---|---|---|---|
| half width, more height over half | 184x298 minus 184x224 | 7.4 | 6.9 | 0.5 | 1.0 | 3.9 | 5.6 |
| half over a fifth less height | 184x224 minus 184x179 | 4.9 | 4.7 | 0.3 | 0.7 | 2.4 | 3.6 |
| half width over 2.5x, same height | 184x179 minus 147x179 | 0.4 | 2.2 | -1.8 | 0.3 | 0.3 | 2.1 |
| half width over 3x, same height | 184x149 minus 122x149 | 1.7 | 3.5 | -1.8 | 0.5 | 0.5 | 2.7 |
| full height over half | 368x448 minus 368x224 | 36.1 | 33.1 | 3.1 | 2.7 | 12.1 | 33.9 |
| full width over half | 368x448 minus 184x448 | 24.9 | 22.0 | 3.0 | 0.8 | 1.0 | 27.6 |
<!-- /generated: dynres-findings -->

## The ladder on every mesh scene

Each scene's camera path is drawn once per step of a height-first ladder, holding the step and advancing the clock a fixed amount per frame, so frame i shows the same pose at every step. Water's simulation cannot seek, so its scripted tour restarts at each step and plays the same water. The model is fitted on all of these frames.

On these frames a scene pays 11 to 12 ms outside the draw and the compose, and Water about 64 ms, most of it simulation. The replay learns that cost as the context does ([the budget](#the-budget)).

<!-- generated: dynres-steps sha256=909696f662928a495763d13f4ca67148a6c0b2d8cdf0f69662b24c105bf67e67 -->
| Scenario | 368x448 | 368x358 | 368x298 | 368x224 | 184x224 | 184x179 | 184x149 | 184x112 |
|---|---|---|---|---|---|---|---|---|
| bistro-fitted-full | 79.0 | 68.9 | 62.2 | 54.0 | 41.3 | 38.1 | 35.9 | 33.1 |
| sponza | 98.5 | 84.6 | 75.5 | 64.6 | 49.2 | 44.9 | 41.9 | 38.2 |
| sponza-lite | 89.3 | 75.9 | 67.0 | 56.6 | 41.9 | 37.8 | 35.1 | 32.0 |
| sponza-flat | 82.2 | 70.6 | 63.2 | 54.4 | 41.6 | 38.2 | 36.0 | 33.4 |
| sponza-fitted | 83.7 | 71.4 | 63.4 | 54.0 | 40.5 | 36.6 | 34.0 | 30.9 |
| sponza-fitted-full | 94.3 | 81.6 | 73.3 | 63.4 | 49.3 | 45.0 | 42.0 | 38.2 |
| sponza-flat-fitted | 76.7 | 66.5 | 60.0 | 52.4 | 40.7 | 37.7 | 35.5 | 32.8 |
| capybara | 41.6 | 36.7 | 33.7 | 29.8 | 20.9 | 19.4 | 18.6 | 17.7 |
| compose, every scenario | 10.2 | 9.1 | 8.2 | 7.3 | 2.6 | 2.3 | 2.0 | 1.8 |

Mean whole frame in milliseconds; compose is the upscale into the panel's picture.
<!-- /generated: dynres-steps -->

The heights between the half size and the floor compose into the half picture through the row map, at about the half size's compose cost, so they keep their draw saving.

Below, the predictor flown over the same frames against the fixed half scale: it starts at the half size and holds the frame target. The captured frames include their present's wait, which the live context leaves out, so the replay learns a higher unscaled cost than the board does.

<!-- generated: dynres-flight sha256=891eaf6b7fef2016b7e236ed07a1c5dff1f4d0435d70423e780b78311c4f5f2d -->
| Scenario | Fixed mean | p95 | Dynamic mean | p95 | max | Switches |
|---|---|---|---|---|---|---|
| bistro-fitted-full | 41.3 | 60.3 | 34.6 | 47.8 | 49.6 | 17 |
| sponza | 49.2 | 58.6 | 38.2 | 45.8 | 46.7 | 3 |
| sponza-lite | 41.9 | 47.5 | 32.7 | 36.4 | 48.0 | 9 |
| sponza-flat | 41.6 | 49.8 | 34.0 | 40.1 | 40.8 | 9 |
| sponza-fitted | 40.5 | 47.2 | 32.0 | 36.1 | 48.2 | 11 |
| sponza-fitted-full | 49.3 | 60.1 | 38.4 | 46.4 | 47.7 | 3 |
| sponza-flat-fitted | 40.7 | 50.0 | 33.7 | 40.4 | 41.3 | 11 |
| capybara | 20.9 | 21.5 | 20.9 | 21.5 | 21.5 | 0 |

Whole frame in milliseconds.
<!-- /generated: dynres-flight -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/dynamic-resolution-flight-sizes-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/dynamic-resolution-flight-sizes.png">
  <img alt="Time at each render size, per scenario" src="../../images/render/dynamic-resolution-flight-sizes.png">
</picture>

- A scene under budget at the top stays there at its fixed speed.
- On a scene over budget the predictor spends most frames at the floor, which cuts the mean and cuts the p95 more.
- Its heaviest frames still run over the target: triangle count binds them, and render size cannot reduce it.
- Water is over the target at every size: its cost outside the draw alone passes it.
- One model serves every scene. Fitted to one scene alone it misses that scene by less, which `dynres_replay.py` prints for each, but the live refit is within 5% by the third frame in all of them.

## The policies on the board

Each policy flew each camera's whole path at a fixed frame step through the scene manager, at two budgets. The fixed row is the camera's half scale, the same at both budgets.

The quality columns score every frame's size against the reference render of the same pose at full size ([Render-Harness.md](../../tools/Render-Harness.md)).

<!-- generated: dynres-policies sha256=0d88a8ece683a9835030176fb745c5539f227d3c496c144edd199d1abdcefb99 -->
**camera**

| Budget | Policy | Ladder | p50 | p95 | max | Over budget | Switches | Mean dE76 | Blurred dE76 | Mean FLIP | Luma SSIM |
|---|---|---|---|---|---|---|---|---|---|---|---|
| any | fixed | half | 42.5 | 53.6 | 54.7 | 0.0% | 0 | 9.531 | - | - | - |
| 60.0 | stepped | width | 50.2 | 60.1 | 65.2 | 5.6% | 10 | 9.526 | - | - | - |
| 60.0 | predicted | width | 53.0 | 58.2 | 60.8 | 0.8% | 12 | 9.523 | - | - | - |
| 60.0 | predicted | height | 51.2 | 58.9 | 60.9 | 0.4% | 10 | 9.506 | - | - | - |
| 75.0 | stepped | width | 62.4 | 88.9 | 93.0 | 25.0% | 12 | 9.500 | - | - | - |
| 75.0 | predicted | width | 65.8 | 72.0 | 76.2 | 0.4% | 7 | 9.509 | - | - | - |
| 75.0 | predicted | height | 66.6 | 72.8 | 76.3 | 0.4% | 11 | 9.463 | - | - | - |

**tour**

| Budget | Policy | Ladder | p50 | p95 | max | Over budget | Switches | Mean dE76 | Blurred dE76 | Mean FLIP | Luma SSIM |
|---|---|---|---|---|---|---|---|---|---|---|---|
| any | fixed | half | 26.1 | 40.8 | 44.2 | 0.0% | 0 | 12.052 | - | - | - |
| 60.0 | stepped | width | 47.4 | 67.9 | 92.1 | 15.9% | 15 | 12.042 | - | - | - |
| 60.0 | predicted | width | 48.5 | 57.7 | 61.8 | 1.6% | 14 | 12.041 | - | - | - |
| 60.0 | predicted | height | 52.8 | 58.5 | 61.6 | 0.9% | 19 | 12.033 | - | - | - |
| 75.0 | stepped | width | 65.8 | 74.5 | 81.1 | 4.3% | 14 | 12.032 | - | - | - |
| 75.0 | predicted | width | 63.1 | 73.0 | 76.7 | 0.8% | 9 | 12.034 | - | - | - |
| 75.0 | predicted | height | 66.0 | 73.3 | 76.7 | 0.6% | 14 | 12.024 | - | - | - |

Frame time is the scaled part, draw plus upscale, in milliseconds; scores use full-size references. Lower dE and FLIP and higher SSIM are closer.
<!-- /generated: dynres-policies -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/dynamic-resolution-sizes-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/dynamic-resolution-sizes.png">
  <img alt="Time at each render size along each ladder, per policy and budget" src="../../images/render/dynamic-resolution-sizes.png">
</picture>

Prediction error compares each predicted frame's corrected price with its
measured cost, grouped by path, ladder and budget.

<!-- generated: dynres-prediction sha256=d1879a5ff699a7511f4d77f8afb5764e679c3329cdb81f515bf562ced67794a6 -->
| Path | Ladder | Budget | Frames | Median error | p95 error | Over budget |
|---|---|---|---|---|---|---|
| camera | height | 60.0 | 727 | 0.5% | 2.4% | 0.4% |
| camera | width | 60.0 | 727 | 0.5% | 2.2% | 0.8% |
| camera | height | 75.0 | 727 | 0.4% | 2.1% | 0.4% |
| camera | width | 75.0 | 727 | 0.4% | 2.3% | 0.4% |
| tour | height | 60.0 | 900 | 0.5% | 2.1% | 0.9% |
| tour | width | 60.0 | 900 | 0.7% | 2.4% | 1.6% |
| tour | height | 75.0 | 900 | 0.6% | 2.2% | 0.6% |
| tour | width | 75.0 | 900 | 0.6% | 2.4% | 0.8% |

Online refit: 1000 calls, mean 3.730 us, max 27 us per call.
<!-- /generated: dynres-prediction -->

What the table shows:

- **Over budget.** At the tight budget the half scale itself is often over, and both policies step down to the floor and stop there: a little over budget costs less than a harsh drop in picture.
- **Reaction.** The predictor steps on the frame the load arrives, the controller a window later.
- **Switches.** Neither flaps: the cooldown spaces the controller's steps, and the finer-step margin keeps the predictor off a step it just left.
- **Quality.** The scorer's dE is mostly the bake against the reference, a floor every size shares, so the differences are small and the order is what counts.
- **Ladder.** At the same budget, cutting the height first keeps the full width longer and scores closer to the reference than cutting the width first.

![Frame cost along the path, per policy and budget](../../images/render/dynamic-resolution-flight.png)

## Refreshing

The tables and figures are made by the docs generator, `launcher/tools/render/render_doc_images.sh`, like every other measured page. Its inputs are in `data/`:

- the board capture, made by the suite's `scale_split`, `scale_spans`, `dynres_step` and `dynres_frames` lines;
- `dynamic-resolution-quality-camera.csv` and `dynamic-resolution-quality-tour.csv`, each made by the test scene's quality script, which renders the path at each size on a host and scores it;
- `upscale-filter-quality.csv`, the upscale filter's scores.

A new board run replaces the capture, and the generator does the rest:

```sh
autana suite run_raster_scale_perf_suite --flash --out docs/render/data/dynamic-resolution-board.log
sh launcher/tools/render/render_doc_images.sh
```

The upscale filter's scores and figures come from the test app's upscale quality script, one host run per scene and filter; its tools README has the command.

For the frame-stage captures see [frame/README.md](README.md#refreshing);
for the GPU-stage bake tables, [offline/README.md](../offline/README.md#where-the-time-goes).

The raster-scale perf suite forces portrait and landscape for every timed window:

- Its rows carry `quarter=portrait` or `quarter=landscape`, including calibration, policy flights, span splits and refit costs.
- Render sizes are physical panel sizes; the viewport quarter determines their upright axes.
- `dynres_report.py --quarter portrait` selects one quarter for its tables and chart, `--quarter landscape` the other. The default is portrait.
