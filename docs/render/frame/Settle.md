# Settle

[`render/settle/render_settle.h`](../../../launcher/main/render/settle/render_settle.h): quiet tiles of a held picture refine after
[partial redraw](Partial-Redraw.md) draws the live changes. A held view is
never [generated](Frame-Generation.md).

Look for the silhouette against the sky and the upper arch in Sponza,
then the brick detail and small-triangle shading on the textured wall.

![Live and settled views of Sponza and the textured wall](../../images/render/settle.png)

![Close-ups of the changed silhouette, arches, textures and shading](../../images/render/settle.crops.png)

| Live choice | Refined value |
|---|---|
| `texture.divide_px` | 1: divide at every pixel |
| `texture.affine_bend` | 0 |
| `texture.far_level` | 0: keep texturing |
| `small_fill.ceiling` | `SMALL_FILL_CEILING_OFF` |
| `lod.tolerance_px`, `lod.triangle_budget` | 0, the finest cut |
| `lod.blend` | `RENDER_LOD_BLEND_SWITCH` |

The finest cut is fixed for each mesh, so refined tiles agree at their edges.
Settle leaves the live LOD bits, pick round, budget steering and counts intact.
Settle keeps its state per `RASTER_TILE` tile, the grid of
[partial redraw's tiles](Partial-Redraw.md#tiles). A live rect redraws its
tiles at the live cut and resets them, so a moving object keeps only its own
tiles live. A frame that also refines composes the live rects and the refined
one beside them; with no room for one more rect, every column of the rows they span.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Quiet
    Quiet --> Quiet: Untouched increments, a live rect resets
    Quiet --> Due: Count reaches hold_frames
    Due --> Refined: Inside the frame's refined rect
    Due --> Quiet: A live rect resets the count
    Refined --> Quiet: A live rect resets the count
```

A non-held, timed or generated frame forgets every tile, as does a zero
budget or live settings that already match refined quality.

Each frame refines one rect:

| Step | Rule |
|---|---|
| Seed | the first due tile, tile rows middle out, each row left to right |
| Width | the seed's row, out to the nearest live tile either side, trimmed to due tiles |
| Height | up and down over rows whose tiles across that width are all due or refined; a refined row is crossed only to reach a due one |
| Budget | each grown row is paid for in tiles at the learned cost; with no cost yet, only the least height |
| Least height | `1 / RENDER_SETTLE_RUNS` of the tile rows, drawn even over the budget |

So a held picture whose tiles all fall due at once refines in at most
`RENDER_SETTLE_RUNS` frames. Due tiles scattered among refined and live ones
can take a frame per run.

Each tile keeps the held frame a live rect last touched it, so a frame writes
only the tiles it draws live or refines; forgetting writes nothing until the
next held frame.

| Setting | Meaning |
|---|---|
| `settle.frame_us` | Refine budget per held frame; 0 disables settle |
| `settle.hold_frames` | Quiet frames before a tile is due |

Defaults and pack ranges are in [Render-Settings.md](../Render-Settings.md).
The fixed-point cost per tile moves by `1 / SMOOTH_RTT_DIVISOR`
of the difference to each sample and survives when the tiles are forgotten.

Refine time goes in `frame.settle_us`, not `frame.draw_us`, and the held-frame
judgement in [Dynamic-Resolution.md](Dynamic-Resolution.md#a-held-camera)
prices only the live rows' share of the compose, so it sees live work only.
