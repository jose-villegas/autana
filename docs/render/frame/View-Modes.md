# View Modes

Development builds select one row from the `render_debug_view_t` table in
`render/context/render_context.c`: depth, tiles, meshlets, cull, boxes, probes, overdraw, copies, triangles,
curve-lod or wireframe.

Every view, drawn at the same pose:

| View | Looks like | The colour buffer becomes |
|---|---|---|
| shaded | ![The shaded view](../../images/render/sponza-view-shaded.png) | untouched: the baked colours as drawn |
| depth | ![The depth view](../../images/render/sponza-view-depth.png) | the depth as a grey ramp, nearest white and farthest black |
| tiles | ![The tiles view](../../images/render/sponza-view-tiles.png) | the same ramp, each `RASTER_TILE` square at its farthest depth |
| meshlets | ![The meshlets view](../../images/render/sponza-view-meshlets.png) | a flat hue for each cluster, with disjoint IDs for each instance |
| cull | ![The cull view](../../images/render/sponza-view-cull.png) | each cluster in the colour of its fate this frame; see [The cull, seen](Culling.md#the-cull-seen) |
| boxes | ![The boxes view](../../images/render/sponza-view-boxes.png) | untouched; its overlay draws each instance's box as the frame placed it, one hue per mesh, for meshes drawn at least `boxview.copies` times; edges behind the drawn depth hidden, dimmed or full by `boxview.behind` |
| probes | ![The probes view](../../images/render/sponza-view-probes.png) | untouched; its overlay draws each probe of the scene's [grid](Light-Probes.md) as a sphere, lit by that probe the way a skin at that spot is, with radius `probeview.size` hundredths of the smallest grid spacing; a probe the bake found inside geometry as a magenta cross; anything behind the drawn depth hidden. Without a grid it draws nothing |
| overdraw | ![The overdraw view](../../images/render/sponza-view-overdraw.png) | each pixel by how many triangle spans tested it, on a fixed ramp; how to read it: [Overdraw.md](Overdraw.md) |
| copies | ![The copies view](../../images/render/sponza-view-copies.png) | each shape drawn more than once in its own hue, the one its boxes view uses; a shape drawn once grey |
| triangles | ![The triangles view](../../images/render/sponza-view-triangles.png) | a flat hue for each triangle, with disjoint 32-bit IDs for each drawn entry |
| curve-lod | ![The curve LOD view](../../images/render/sponza-view-curve-lod.png) | untouched but for the [thin curves](../Thin-Curves.md#levels-of-detail): cyan with every knot kept, towards orange as fewer are; grey for a curve that has only two knots, so none to skip |
| wireframe | ![The wireframe view](../../images/render/sponza-view-wireframe.png) | untouched, textures included; its overlay draws a line one composed pixel wide wherever two neighbouring pixels show different triangles, so a hidden edge has none; see [The wireframe view](#the-wireframe-view) |

The depth and depth-tile views along a flythrough:

![The depth view along a flythrough](../../images/render/sponza-depth.webp)
![The depth-tile view along a flythrough](../../images/render/sponza-tiles.webp)

| Call | What it does with the row |
|---|---|
| `render_context_set_debug_view()` | Attaches it and owns its zeroed PSRAM state; switching frees the previous state |
| `RENDER_DEBUG_VIEW_SHADED` | Detaches it |
| `render_context_release()` | Frees its state |
| `render_context_debug_view()` | Exposes its name and constructor to tools |

```mermaid
flowchart LR
    Render["the draw<br/><i>colour and depth</i>"] --> Show
    Show["raster_show()<br/><i>the attached show hook<br/>repaints colour only</i>"] --> Upscale["raster_upscale()<br/><i>into the destination</i>"]
    Upscale --> Overlay["render_context_overlay()<br/><i>the row's overlay hook<br/>draws over the composed picture</i>"]
```

A row may also carry optional hooks:

| Row hook | What it does |
|---|---|
| `second_view` | After the frame's draw and after each draw it asks for, may name another view and fill the census list with the clusters to draw through it, and its depth scale; the frame's stats stay those of the first draw. It is handed the observer, a pose to draw from in place of its own |
| `overlay` | Draws over the composed picture; the shell then composes at full size, not into a half picture |

`render_context_set_observer()` sets that observer, NULL for none, and
`render_context_observer_pose()` reads where the last second draw was seen
from. The observer is input like the view pick: a checkpoint neither holds
nor restores it, and a view with no second draw ignores it.

The cull, boxes and probes overlays draw with `render/view/raster_lines.h`: segments and boxes in a lens's space, cut at the near plane, optionally dimmed or left out where the drawn depth is nearer.

- The ramp is stretched over the range this frame drew: the most detail
  within a frame, not comparable between frames.
- A pixel nothing drew takes the raster's `clear`, the colour upscaling gives
  it, so it reads as empty in every view; a tile holding one such pixel is
  empty.
- The views are at the raster's own size, before upscaling.
- `r3d_span.h` defines the depth encoding they read.

## The wireframe view

The lines are the drawn triangles' own: the levels picked this frame, after
culling, copies and skins included. They come from the triangles view's IDs,
so nothing is projected again.

| Where | What it shows |
|---|---|
| Bright or dark ground | Half white where the 5x5 raster pixels around a line are dark on average, half black where they are bright; `wireview.strength` sets that share, 0 to 32 |
| [Scanline presentation](Dynamic-Resolution.md) | The lines keep their full brightness on the dimmed rows: they are drawn after upscaling, from the raster's own colours |
| Narrow triangles | The more edges cross those pixels, the fainter the lines: whole up to `CROSSINGS_WHOLE`, gone from `CROSSINGS_NONE` ([`raster_wireframe.c`](../../../launcher/main/render/view/raster_wireframe.c)), so a distant facade keeps its shading |
| [Cutout](../../assets/formats/LUVS.md) cards | The outline of the shape the mask kept, not of the card |
| [Thin curves](../Thin-Curves.md) | A ribbon at least a raster pixel wide is outlined, by segment; a fainter one is drawn without lines. The view follows `render.curves` |
