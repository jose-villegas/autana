# Every frame, on the board

The board half of the [render pipeline](../README.md). An app never calls
draw: it loads a scene and activates a camera, and the shell advances and
draws it each frame ([Scene-Frame.md](../scene/Scene-Frame.md#each-frame)).
The work before the framebuffer runs while the previous frame is sent.

```mermaid
flowchart LR
    subgraph C0["core 0: shell and app"]
        direction LR
        Scene[scene and<br/>camera] --> Size[render<br/>size] --> Cull[cull]
        Cull -. "predicted: census first" .-> Size
    end
    subgraph Both["both cores, shares steered by time"]
        direction LR
        Xf[transform] --> Fill[clip and<br/>span fill] --> Up[compose<br/>and upscale]
    end
    subgraph C1["core 1"]
        Present[present<br/>over QSPI]
    end
    C0 --> Both --> C1
```

| Stage | Core | Reads → writes | Cost bracket | Owner |
|---|---|---|---|---|
| Scene and camera | 0 | the scene's pack → this frame's instances and view | part of `frame.rest` | [Scene-Frame.md](../scene/Scene-Frame.md#each-frame), [Camera.md](../scene/Camera.md) |
| Render size | 0 | recent frames' cost, or the census → render width and height | part of `frame.rest` | [Dynamic-Resolution.md](Dynamic-Resolution.md) |
| Cull | 0 | node and cluster bounds, the camera → kept clusters | `r3d.cull` | [Culling.md](Culling.md) |
| Transform | both, by cluster share | kept clusters, the lens → screen vertices, each cluster's rows | `r3d.transform` | [Mesh-Rendering.md](../Mesh-Rendering.md#on-both-cores) |
| Clip and span fill | both, by row share | triangles → colour, depth, each attachment's pixels | `r3d.draw` | [Coverage.md](Coverage.md), [Culling.md](Culling.md#per-triangle) |
| View modes | both | depth, an attachment → colour; development builds | `r3d.show` | [View-Modes.md](View-Modes.md) |
| Compose and upscale | both, by row share | the picture → the framebuffer, or a half picture | `r3d.upscale` | [gfx/Targets-and-Modes.md](../../gfx/Targets-and-Modes.md#expanded-frames) |
| Frame generation | both | the last picture and depth → a warped frame between renders | its own rows | [Frame-Generation.md](Frame-Generation.md) |
| Present | 1 | the framebuffer's dirty rows, or a half picture doubled → the panel | `present.wait` | [gfx/Present.md](../../gfx/Present.md#present-what-gets-sent) |

| Page | Covers |
|---|---|
| [Mesh-Rendering.md](../Mesh-Rendering.md) | The raster: one frame, the render context, both cores, memory |
| [Culling.md](Culling.md) | Every cull stage in order, from the bake's visibility to the per-triangle tests, what each keeps and costs |
| [Levels-of-Detail.md](Levels-of-Detail.md) | Which level of a mesh's clusters each instance draws: the baked levels, the pick, the budget and the blend that softens a switch |
| [Texture-Mapping.md](Texture-Mapping.md) | How a textured triangle's pixels take their texels: the colormap, the mip level and the divide by depth |
| [Coverage.md](Coverage.md) | Which pixels a triangle fills, and small fill: cheaper draws for triangles a few pixels wide |
| [Attachments.md](Attachments.md) | The depth buffer, and the extra per-pixel maps a draw can write: meshlet IDs |
| [Overdraw.md](Overdraw.md) | The overdraw view: how many triangles reach each pixel, how to read it and what a layer costs |
| [View-Modes.md](View-Modes.md) | Every development-build view at one pose, and the hooks a view row may carry |
| [Dynamic-Resolution.md](Dynamic-Resolution.md) | The render size picked per frame to hold a budget: the stepped controller and the predictor |
| [Frame-Generation.md](Frame-Generation.md) | Frames warped from the last render to the next camera pose, shown between renders |
| [Partial-Redraw.md](Partial-Redraw.md) | A still camera redrawing only the rows where something changed |
| [Settle.md](Settle.md) | Quiet rows of a held picture refining with live styles off |
| [Light-Probes.md](Light-Probes.md) | Dynamic GI: baked SH light probes for skinned meshes, from placement and the bake to the blend, the shading, cost and limits |
| [Contact-Shadows.md](Contact-Shadows.md) | The dithered disc under a skinned mover: placement, drawing, cost and limits |

## Where the time goes

The first bar is the shipped frame. Under it, `r3d.cull`, `r3d.transform` and
`r3d.draw` are split into their sub-stages, the laps named after the code they
time ([cull laps](../../tools/Frame-Cost.md)):

| Sub-stage | What runs |
|---|---|
| `split` | the frame core alone: setting up the stage, the share each core takes, and handing core 1 its half |
| `walk` | cull: each instance's world-box test, lens and cluster cull |
| `pick` | cull: each instance's level pick |
| `apply` | transform: one vertex through the lens matrix, and its near-plane test |
| `project` | transform: the vertex's divide, snap and screen-range test |
| `clear` | draw: clearing this core's rows of each attachment |
| `tests` | draw: a triangle's rejection tests, no pixel centre or facing away |
| `vertices` | draw: gathering a kept triangle's screen corners and colours |
| `clip` | draw: rebuilding and clipping a triangle that crosses the near plane or the guard band |
| `set_up` | draw: one triangle's set-up in `r3d_span`: its box, planes and the hidden test |
| `fill` | draw: the triangle's span fill, small or walked |
| `cluster` | what is left of the loops over clusters, vertices and triangles |
| `wait` | the frame core waiting for core 1's half |
| `laps` | what the laps themselves cost, taken out of the rows above |

The dropdown has each debug view's hatched bar, what it adds, and every stage
in ms.

<!-- generated: pipeline-frame-stages sha256=4dff6eddc0652f32e588bc0886d8d6ab0c04aea2ab1205a39454fc8de07bdccd -->
![Frame stages as shipped](../../images/render/pipeline-frame-stages.png)

![Inside cull, transform and draw](../../images/render/pipeline-frame-stages.sub-stages.png)

<details><summary>Sub-stages in milliseconds</summary>

| Sub-stage | cpu0 | cpu1 | Share of the parent on cpu0 |
|---|---|---|---|
| r3d.cull.split | 0.37 | 0.00 | 24% |
| r3d.cull.walk | 1.00 | 0.22 | 64% |
| r3d.cull.pick | 0.10 | 0.03 | 6% |
| r3d.cull.wait | 0.08 | 0.00 | 5% |
| r3d.cull laps | 0.01 | 0.00 | 1% |
| r3d.cull untimed | 0.01 |  | 1% |
| r3d.cull | 1.57 |  | 100% |
| r3d.transform.split | 0.10 | 0.00 | 3% |
| r3d.transform.cluster | 0.20 | 0.20 | 5% |
| r3d.transform.apply | 0.87 | 0.96 | 24% |
| r3d.transform.project | 1.44 | 1.48 | 39% |
| r3d.transform.wait | 0.12 | 0.00 | 3% |
| r3d.transform laps | 0.96 | 0.57 | 26% |
| r3d.transform untimed | 0.01 |  | 0% |
| r3d.transform | 3.69 |  | 100% |
| r3d.draw.split | 0.23 | 0.00 | 1% |
| r3d.draw.clear | 0.78 | 1.27 | 2% |
| r3d.draw.cluster | 1.55 | 1.46 | 5% |
| r3d.draw.clip | 0.86 | 0.98 | 3% |
| r3d.draw.set_up | 8.67 | 8.53 | 26% |
| r3d.draw.tests | 1.76 | 1.69 | 5% |
| r3d.draw.vertices | 1.27 | 1.22 | 4% |
| r3d.draw.fill | 15.47 | 15.17 | 46% |
| r3d.draw.wait | 0.20 | 0.00 | 1% |
| r3d.draw laps | 2.92 | 2.71 | 9% |
| r3d.draw untimed | 0.01 |  | 0% |
| r3d.draw | 33.73 |  | 100% |

Board ms per frame from a perf-scope image, mean of 79 lap windows. A parent is its frame-cost bracket on cpu0; its sub-stages are cycle-counter laps on each core, and cpu0's add up to the parent but for the untimed row, at most 2% of it. The laps row is what the laps cost themselves, one lap's measured cost times its starts, taken out of each sub-stage; the image runs them, so its parents are not the shipped bar's.

</details>

<details><summary>Debug views and every stage in milliseconds</summary>

![Frame stages with the depth view](../../images/render/pipeline-frame-stages.depth.png)

![Frame stages with the tiles view](../../images/render/pipeline-frame-stages.tiles.png)

![Frame stages with the meshlets view](../../images/render/pipeline-frame-stages.meshlets.png)

| Stage | As shipped | Share | depth view adds | tiles view adds | meshlets view adds |
|---|---|---|---|---|---|
| r3d.cull | 0.76 | 1% | +0.01 | +0.00 | +0.01 |
| r3d.transform | 4.87 | 10% | +0.10 | +0.02 | +0.02 |
| r3d.draw | 41.94 | 82% | +0.25 | +0.20 | +23.89 |
| r3d.show | not run | not run | +6.89 | +4.60 | +10.21 |
| present.wait | 0.00 | 0% | +0.00 | +0.00 | +0.00 |
| r3d.upscale | 2.59 | 5% | +0.16 | +0.17 | +0.16 |
| frame.rest | 1.07 | 2% | +0.06 | +0.05 | +0.12 |
| total | 51.23 | 100% | +7.47 | +5.04 | +34.40 |

Board ms per frame, mean of 78 to 79 report windows per capture; a view adds the difference between its capture and the scene as shipped. Not captured: cull, boxes, probes, overdraw, copies, triangles, wireframe.

</details>
<!-- /generated: pipeline-frame-stages -->

## Refreshing

The docs generator, `launcher/tools/render/render_doc_images.sh`, writes the
`pipeline-frame-stages` chart and table from frame-cost report windows of one
development build. Each capture runs with the app that draws the measured
scene open (`autana open <app>`) and its frame generation off
(`autana tune <app>.framegen 0`), from one report window after opening:
the window that spans the switch drops brackets, and a dropped window fails
the run. Two minutes spans several passes of the scene's camera path.

| Capture | Build | Command | Into |
|---|---|---|---|
| The scene as shipped | development | `autana monitor 120 --out docs/render/data/pipeline-present-board.log` | every bracket |
| One per debug view | development, `autana tune <app>.view N` | `autana monitor 120 --out docs/render/data/pipeline-view-<name>-board.log` | what the view adds to each bracket |
| Sub-stages | `autana flash diag --perf-scope --frame-laps` | `autana monitor 120 --out docs/render/data/pipeline-laps-board.log` | the sub-stage table ([laps](../../tools/Frame-Cost.md#laps-inside-a-bracket)) |

- View `N` is its place in the view table of `render/context/render_context.c`,
  counted from 1; 0 (`RENDER_DEBUG_VIEW_SHADED`) is the scene as shipped.
- A view without a capture is listed as not captured. A missing capture of the
  scene as shipped, or one without report windows, fails the run.
- The run fails when the frame core's laps leave more of their parent untimed
  than `UNTIMED_SHARE` in `frame_stages.py`; the dropdown states it.
- Check `autana status` and `autana buildid` before and after each capture.
