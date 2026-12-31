# Frame generation by depth reprojection

Frame generation shows a warped copy of the last drawn frame between drawn
frames, so more frames reach the panel without drawing more triangles. Each
drawn frame's colour and depth are forward-warped to the camera view of the
next update<sup>[[97]](../../Citations.md#mark-1997)</sup>. The warp
extrapolates rather than interpolates, so it adds no frame of
latency<sup>[[98]](../../Citations.md#meta-asw-2016)</sup>.

The view is the camera's exact pose at that update; objects that move on
their own show one drawn frame behind ([Moving objects](#moving-objects)).
`render/framegen/` holds the warp, and the render
context runs it: `render_context_set_frame_generation()` turns it on.

```mermaid
flowchart LR
    D["Drawn frame N<br/>colour + depth, its view"] --> W["Forward warp<br/>to update N + 1's view"]
    V["Camera at update N + 1"] --> W
    W --> F["Holes take frame N's pixel"]
    F --> C["Compose and present<br/>as a drawn frame"]
    C --> D2["Drawn frame N + 2"]
```

## Method

| Step | What it does |
|---|---|
| Warp | Each pixel goes back to the world through its depth and the view it was drawn through, then into the new view, and lands on the nearest pixel; the nearer point wins. The sky has no depth and only turns |
| Holes | Pixels nothing lands on: cracks where the warp stretches the picture, background uncovered behind a near edge, and the screen edge |
| Fill | A one-pixel crack takes a landed pixel beside it ([Cracks](#cracks)); any other hole keeps the drawn frame's pixel at the same place |
| Compose | The generated picture goes through the same upscale and present as a drawn one |

Lighting is baked, so a surface's colour does not change with the view and
a warped pixel is the right colour. Depth-based warps for head motion work
the same way<sup>[[100]](../../Citations.md#meta-asw2-2019)</sup>.

A filled hole is the frame before's pixel, not the background it uncovered.
Filling holes from neighbouring background instead<sup>[[99]](../../Citations.md#didyk-2010)</sup>
scored worse on the host.

### Cracks

A surface the camera nears grows a few percent a frame, so its pixels land a
little over a pixel apart. A one-pixel splat leaves a crack line every few
dozen pixels across and down. Filled from the frame before, a crack shows
that frame's pixel at the same spot, not the surface, and the lines read as a
grid on a near wall.

Splatting each pixel at its projected size closes them<sup>[[170]](../../Citations.md#shade-1998)</sup>.
Widening the splats in the warp cost the board's warp a third, so the fill
closes the cracks with the pixel a wider splat would give. A hole between
two landed pixels on its row takes the one after it. Else a hole between two
landed pixels in its column takes the one below. Where a crack along a row
crosses one down a column, the hole takes the landed pixel below and after
it. Landed is judged as the warp left the picture. A stretch past twice
leaves its holes to the drawn frame's pixel.

Every sampled frame of each path: the cracks a one-pixel splat leaves, the
pinholes left once they are closed, and the luma error on the cracks, the
frame before's pixel there against the closed crack's:

<!-- generated: framegen-cracks sha256=e69e5e34da1e24eb73f215a88aab502cbd96bdb093a90c9de5b38bdbcbdd0499 -->
| Scene | Size | Ahead | Cracks %, one-pixel splat | Pinholes %, closed | Luma error on the cracks, frame before / closed |
|---|---|---|---|---|---|
| bistro | 184x224 | 1 | 2.33 | 0.05 | 10.41 / 10.48 |
| bistro | 184x224 | 2 | 4.28 | 0.14 | 12.43 / 10.45 |
| bistro | 184x149 | 1 | 2.23 | 0.04 | 10.15 / 10.05 |
| bistro | 184x149 | 2 | 4.19 | 0.15 | 12.11 / 10.59 |
| bistro | 184x112 | 1 | 2.36 | 0.05 | 9.89 / 9.84 |
| bistro | 184x112 | 2 | 4.13 | 0.15 | 12.04 / 10.95 |
| sponza | 184x224 | 1 | 1.35 | 0.02 | 6.76 / 7.63 |
| sponza | 184x224 | 2 | 2.71 | 0.05 | 8.73 / 7.47 |
| sponza | 184x149 | 1 | 1.32 | 0.01 | 7.54 / 7.94 |
| sponza | 184x149 | 2 | 2.72 | 0.05 | 9.02 / 7.68 |
| sponza | 184x112 | 1 | 1.31 | 0.01 | 7.11 / 6.76 |
| sponza | 184x112 | 2 | 2.61 | 0.06 | 8.79 / 7.66 |
<!-- /generated: framegen-cracks -->

One step ahead the frame before's pixel is as near the truth as the closed
crack: the picture has barely moved. Two steps ahead, and where the camera
nears a wall, the closed crack is nearer. A closed crack is its neighbour,
half a pixel or more off, where a landed pixel is at most half a pixel off.
Taking the nearer neighbour at a depth edge scored worse.

Bistro's frame with the most cracks: the frame before's pixel in the cracks,
the cracks closed, and the true frame.

![Bistro: cracks filled from the frame before, cracks closed, and the true frame](../../images/render/framegen-bistro-cracks.png)

## Picture

The host draws each scene's camera path at the half-picture sizes of the
[dynamic-resolution](Dynamic-Resolution.md) ladder, one frame per step at
30 fps. It compares sampled frames warped one and two steps ahead with the
frames drawn at those steps.

The [reference scores](../offline/Bake-Method.md) are mean CIE76 ΔE, blurred
ΔE, mean FLIP and luma SSIM. The same scores apply to repeating the last
frame, the panel's behaviour without frame generation.

<details><summary>Every scene and size</summary>

<!-- generated: framegen-scores sha256=55d7e597ce479abcd7193c79e068130467342921571891570fa43e6663cf2f8a -->
| Scene | Size | Ahead | Holes % (pinholes) | Mean dE76 warp, row fill | Mean dE76 warp, previous fill | Mean dE76 repeat | p95 frame Mean dE76 warp / repeat | Blurred dE76 warp / previous / repeat | Mean FLIP warp / previous / repeat | Luma SSIM warp / previous / repeat |
|---|---|---|---|---|---|---|---|---|---|---|
| bistro | 184x224 | 1 | 0.7 (0.0) | 2.712 | 2.693 | 3.412 | 4.551 / 7.136 | 0.618 / 0.573 / 0.756 | 0.0597 / 0.0591 / 0.0788 | 0.8499 / 0.8496 / 0.8059 |
| bistro | 184x224 | 2 | 1.5 (0.1) | 3.362 | 3.324 | 5.040 | 5.078 / 9.931 | 0.762 / 0.696 / 1.162 | 0.0715 / 0.0707 / 0.1117 | 0.8142 / 0.8133 / 0.7126 |
| bistro | 184x149 | 1 | 0.6 (0.0) | 2.734 | 2.709 | 3.335 | 4.438 / 6.945 | 0.633 / 0.567 / 0.717 | 0.0606 / 0.0598 / 0.0769 | 0.8526 / 0.8523 / 0.8148 |
| bistro | 184x149 | 2 | 1.5 (0.1) | 3.433 | 3.401 | 4.955 | 5.172 / 9.667 | 0.770 / 0.685 / 1.085 | 0.0728 / 0.0718 / 0.1088 | 0.8151 / 0.8143 / 0.7223 |
| bistro | 184x112 | 1 | 0.6 (0.1) | 2.723 | 2.704 | 3.274 | 4.533 / 6.851 | 0.622 / 0.566 / 0.698 | 0.0612 / 0.0605 / 0.0758 | 0.8557 / 0.8554 / 0.8211 |
| bistro | 184x112 | 2 | 1.4 (0.2) | 3.505 | 3.480 | 4.883 | 5.252 / 9.536 | 0.771 / 0.686 / 1.039 | 0.0748 / 0.0739 / 0.1070 | 0.8144 / 0.8133 / 0.7300 |
| sponza | 184x224 | 1 | 0.8 (0.0) | 2.088 | 1.995 | 2.837 | 4.096 / 6.025 | 0.691 / 0.510 / 0.830 | 0.0474 / 0.0448 / 0.0661 | 0.9076 / 0.9102 / 0.8733 |
| sponza | 184x224 | 2 | 1.7 (0.1) | 2.461 | 2.301 | 4.403 | 4.451 / 8.929 | 0.853 / 0.602 / 1.367 | 0.0547 / 0.0508 / 0.0975 | 0.8911 / 0.8958 / 0.7926 |
| sponza | 184x149 | 1 | 0.8 (0.0) | 2.176 | 2.079 | 2.831 | 4.084 / 6.036 | 0.724 / 0.518 / 0.764 | 0.0491 / 0.0465 / 0.0644 | 0.9059 / 0.9084 / 0.8750 |
| sponza | 184x149 | 2 | 1.6 (0.1) | 2.578 | 2.417 | 4.391 | 4.244 / 8.893 | 0.891 / 0.608 / 1.237 | 0.0571 / 0.0530 / 0.0949 | 0.8884 / 0.8930 / 0.7931 |
| sponza | 184x112 | 1 | 0.7 (0.0) | 2.218 | 2.141 | 2.825 | 3.981 / 6.035 | 0.741 / 0.537 / 0.731 | 0.0505 / 0.0481 / 0.0632 | 0.9073 / 0.9092 / 0.8774 |
| sponza | 184x112 | 2 | 1.6 (0.1) | 2.700 | 2.545 | 4.387 | 4.016 / 8.887 | 0.969 / 0.627 / 1.156 | 0.0602 / 0.0556 / 0.0929 | 0.8859 / 0.8904 / 0.7950 |
<!-- /generated: framegen-scores -->

</details>

- The warp beats repeating the frame on every scene and size: the mean dE
  drops by a fifth to a half, and the worst frames' dE (p95) by over a
  quarter to over a half, most at two steps ahead.
- One step ahead leaves under 1% holes, nearly none of them pinholes; two
  steps ahead about doubles them.
- Smaller render heights keep the gain; the warp's error grows a little with
  the coarser grid.

Bistro along its whole path at 184x224: where repeating the frame jumps
(turns and fast passes), the generated frame stays close to the true one.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/framegen-bistro-path-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/framegen-bistro-path.png">
  <img alt="Bistro: mean dE of the generated frame against the true one along the path" src="../../images/render/framegen-bistro-path.png">
</picture>

The frame with the most holes that are not pinholes, and the frame the
generated one strays from most, against the true frame, with where they
differ most enlarged:

![Bistro: true and generated frames with their difference](../../images/render/framegen-bistro-sheet.png)

![Bistro: the places the generated frame differs most, enlarged](../../images/render/framegen-bistro-sheet.crops.png)

The holes themselves, in red over the warp, before the fill:

![Bistro: true frame, generated frame and its holes](../../images/render/framegen-bistro-holes.png)

![Sponza: true frame, generated frame and its holes](../../images/render/framegen-sponza-holes.png)

The screen edge opens most holes on a turn: a guard band, drawing a few
pixels past each edge, would remove them. Uncovered background behind thin
near objects (a lamp post, chair legs) is what is left.

![Bistro: the generated frames around the one with the most holes](../../images/render/framegen-bistro.webp)

## Cost on the board

The on-request `run_framegen_perf_suite` draws each path at every
half-picture step. At 24 poses along it, it warps the drawn frame one display
step on, both cores taking half the rows, fills the holes and composes the
generated picture into the half picture; the send overlaps it.

<!-- generated: framegen-board sha256=23beb9d7729d7daf6c5d500783822e132de6d7a4f6a41a04e19344092a30edc0 -->
| Scene | Size | Drawn frame | Warp | Fill | Compose | Generated frame |
|---|---|---|---|---|---|---|
| bistro | 184x224 | 63.3 ms | 11.2 ms | 2.1 ms | 2.8 ms | 16.1 ms |
| bistro | 184x179 | 58.6 ms | 9.0 ms | 1.7 ms | 2.5 ms | 13.2 ms |
| bistro | 184x149 | 55.5 ms | 7.4 ms | 1.4 ms | 2.3 ms | 11.1 ms |
| bistro | 184x112 | 51.4 ms | 5.4 ms | 1.1 ms | 1.9 ms | 8.4 ms |
| sponza | 184x224 | 60.1 ms | 11.2 ms | 1.8 ms | 2.7 ms | 15.7 ms |
| sponza | 184x179 | 54.7 ms | 9.0 ms | 1.5 ms | 2.5 ms | 13.0 ms |
| sponza | 184x149 | 50.9 ms | 7.5 ms | 1.2 ms | 2.2 ms | 10.9 ms |
| sponza | 184x112 | 46.1 ms | 5.5 ms | 0.9 ms | 1.8 ms | 8.3 ms |
<!-- /generated: framegen-board -->

- A generated frame costs about a third of a drawn one at 184x224 and a
  fifth at 184x112.
- The fill writes only the holes, a few percent of the pixels, from the
  drawn frame into the warp's own picture, and compose reads that picture
  (`raster_upscale_picture()`). The drawn frame stays as it was drawn.

Where the warp's time goes. The same warp is timed with every splat off screen
(the clear, the maths and the source reads), to the drawn view itself (adding
every write, in order), and to the next view (adding their scatter):

<!-- generated: framegen-profile sha256=a19ebf8dd05c9584eff5cc2c146129cd346a67058a9c3f8fb01ba115c2dac982 -->
| Scene | Size | Clear | Off screen | To the drawn view | To the next view |
|---|---|---|---|---|---|
| bistro | 184x224 | 0.8 ms | 11.6 ms | 11.2 ms | 11.2 ms |
| bistro | 184x179 | 0.6 ms | 8.4 ms | 9.0 ms | 9.0 ms |
| bistro | 184x149 | 0.5 ms | 7.0 ms | 7.4 ms | 7.4 ms |
| bistro | 184x112 | 0.4 ms | 5.3 ms | 5.5 ms | 5.4 ms |
| sponza | 184x224 | 0.8 ms | 11.6 ms | 11.1 ms | 11.2 ms |
| sponza | 184x179 | 0.5 ms | 8.5 ms | 9.0 ms | 9.0 ms |
| sponza | 184x149 | 0.5 ms | 7.1 ms | 7.5 ms | 7.5 ms |
| sponza | 184x112 | 0.3 ms | 5.3 ms | 5.5 ms | 5.5 ms |
<!-- /generated: framegen-profile -->

The three warps cost the same: writing and scattering the splats is free next
to the maths. The warp is bound by its arithmetic, a reciprocal and about ten
multiply-adds per pixel, so it takes two pixels a step and lets their
dependent chains overlap. The reciprocal keeps 14 bits
(`mathf_recip_approx`), a hundredth of a pixel across the picture, which
saves 6% of the warp over a full-precision one.

## When it pays

A generated frame only helps when it costs less than a drawn one. A scene
that draws faster than the warp runs would show fewer frames with generation
on, so the render context times both and decides each frame:

| Last measured | Next frame after a drawn one |
|---|---|
| No generated frame yet | Generated |
| The generated frame cost under (100 − `FRAMEGEN_GAIN_PERCENT`)% of the drawn one | Generated |
| Already generating, and it still costs less than the drawn one | Generated |
| It saved less | Drawn |
| `FRAMEGEN_RETRY_DRAWN` drawn frames in a row | Generated, to measure it again |

A frame drawn as a held one is never generated: a warp to the same camera
shows nothing new, so its moving objects are drawn as
[partial redraw](Partial-Redraw.md#when-every-row-is-drawn) draws them. A
held view under [dynamic resolution](Dynamic-Resolution.md#a-held-camera)
that was handed back to the policy is drawn the same way, at the policy's
step.

The margin keeps a generated frame, which shows the scene less exactly than
a drawn one, from being shown for a saving too small to see.

## With dynamic resolution

A [dynamic-resolution](Dynamic-Resolution.md) budget is the cost of a shown
frame. With frame generation on, the render context prices each drawn frame
at one shown frame's budget, as without it. A generated frame is not priced;
its cost only decides whether generation pays.

A drawn frame draws at the rows a frame without generation gets, so the
slowest frames are as fast with generation as without. The budget sets the
rate: a tighter one draws coarser and shows more frames.

Each scene's path played in real time on the board, per mode:

<!-- generated: framegen-modes sha256=618078b0c2de1bff5a5006a56f920265f378ee716660995e625c74d9a1d6951d -->
| Scene | Frame generation | Budget | Shown | p95 frame | Drawn | Drawn height |
|---|---|---|---|---|---|---|
| bistro | off | off | 19.0 fps | 84.4 ms | 100% | 224 |
| bistro | on | off | 24.5 fps | 81.8 ms | 52% | 224 |
| bistro | off | 33 ms | 21.7 fps | 70.2 ms | 100% | 147 |
| bistro | on | 33 ms | 29.2 fps | 67.6 ms | 51% | 143 |
| bistro | on | 24 ms | 30.2 fps | 67.2 ms | 51% | 130 |
| bistro | on | 16 ms | 31.3 fps | 66.7 ms | 50% | 114 |
| sponza | off | off | 17.7 fps | 70.8 ms | 100% | 224 |
| sponza | on | off | 23.8 fps | 69.8 ms | 52% | 224 |
| sponza | off | 33 ms | 22.5 fps | 54.6 ms | 100% | 122 |
| sponza | on | 33 ms | 31.3 fps | 53.8 ms | 50% | 121 |
| sponza | on | 24 ms | 32.1 fps | 53.5 ms | 50% | 112 |
| sponza | on | 16 ms | 32.2 fps | 53.6 ms | 50% | 112 |
| capybara-sponza | off | off | 19.9 fps | 61.5 ms | 100% | 224 |
| capybara-sponza | on | off | 24.7 fps | 61.3 ms | 50% | 224 |
| capybara-sponza | off | 33 ms | 23.1 fps | 47.9 ms | 100% | 152 |
| capybara-sponza | on | 33 ms | 29.4 fps | 47.7 ms | 50% | 148 |
| capybara-sponza | on | 24 ms | 32.2 fps | 47.7 ms | 50% | 113 |
| capybara-sponza | on | 16 ms | 32.4 fps | 47.7 ms | 50% | 112 |
<!-- /generated: framegen-modes -->

- **At the same budget**, compare a scene's rows with generation off and on: it
  shows more frames at nearly the same drawn height, and its p95 frame is no
  slower.
- **At a tighter budget**, with generation on, a scene shows more frames, each
  drawn at a lower height. Once the height is at its lowest, a tighter budget
  changes almost nothing.
- The rate gains less than the cost table suggests: every update, drawn or
  generated, also pays the frame's own work outside the render, a few
  milliseconds.

## Pacing

A generated frame is shown as soon as it is made, right after the drawn frame
before it. The shown frames alternate between a drawn frame's interval and a
generated frame's. Each frame's view is right for when it is shown, so motion
stays correct, but the intervals are uneven.

Even intervals need the generated frame presented halfway through the next
drawn frame, while both cores draw it: a slot in the frame loop, not in the
render context, and the frame loop has no such slot.

## For an app

Frame generation and the budget are per render context, set by whoever owns
it: an app for its scenes, a player setting, or later a default the frame
loop applies. An app that starts with it on holds it off in its suites and host
renders, unless they ask for it, so timings and pictures are of drawn frames.

<!-- generated: render-framegen-example check: python launcher/tools/gen/examples_doc.py --check -->
```c
/* Frame generation with dynamic resolution: while it pays, every second frame
 * is warped from the one drawn before it, and each drawn frame is priced at
 * one shown frame's budget. */
#include "render/context/render_context.h"

static void
framegen_example(render_context_t* context, const resolution_config_t* ladder) {
    render_context_set_dynamic_resolution(context, ladder, NULL, 0); /* ladder->budget_us: per shown frame */
    render_context_set_frame_generation(context, true);
}

/* After a frame: whether it was generated rather than drawn. */
static bool
framegen_example_generated(const render_context_t* context) {
    return render_context_frame(context).generated;
}
```
<!-- /generated: render-framegen-example -->

| Call | Use |
|---|---|
| `render_context_set_frame_generation(context, on)` | On for any scene; objects that move on their own show one drawn frame behind ([Moving objects](#moving-objects)); off costs nothing. The context generates a frame only [when it pays](#when-it-pays); a debug view, a camera cut or a new viewport draws the next frame instead |
| `render_context_set_dynamic_resolution(context, config, model, step)` | `config->budget_us` is the budget per shown frame; with generation on, each drawn frame is priced at it |
| `render_context_frame(context).generated` | Whether the last frame was generated rather than drawn |

## Moving objects

The warp moves everything with the camera, so an object moving on its own
shows where the last drawn frame put it until the next drawn frame: one
drawn frame behind. An app turns generation on as for any scene. The modes
suite measures a scene with a skinned runner and a camera that follows it,
with each mode's slowest frames by stage.

## Reproducing

[`launcher/tools/r3d/framegen/`](../../../launcher/tools/r3d/framegen/) holds
the host experiment, with the host scene renderer's `--dump` option. The
board numbers come from the on-request `run_framegen_perf_suite` and
`run_framegen_modes_suite`, captured in
[`docs/render/data/framegen-board.log`](../data/framegen-board.log).

| File | Role |
|---|---|
| [`warp.py`](../../../launcher/tools/r3d/framegen/warp.py) | The warp and the fills, on a raster dump |
| [`framegen_score.py`](../../../launcher/tools/r3d/framegen/framegen_score.py) | One scene and size: render, warp, score; stills, sheet, clip and video |
| [`framegen_report.py`](../../../launcher/tools/r3d/framegen/framegen_report.py) | The tables and figures, from the scores and the board capture |
| [`framegen_docs.sh`](../../../launcher/tools/r3d/framegen/framegen_docs.sh) | Regenerates this page's tables and images |
