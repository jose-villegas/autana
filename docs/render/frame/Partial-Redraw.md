# Partial Redraw

[`render/partial/render_partial.h`](../../../launcher/main/render/partial/render_partial.h): while the camera holds still, a frame
redraws and recomposes only the tiles where something changed. The rest of
the picture stays as the last frame left it. Live tiles match a whole live
redraw; quiet rows can [settle at refined quality](Settle.md).

It is on by default, with the `partial_redraw` render setting
([Render-Settings.md](../Render-Settings.md#partial_redraw)). Under
[dynamic resolution](Dynamic-Resolution.md#a-held-camera) a held camera draws at the top step.

```mermaid
flowchart LR
    Boxes["changed boxes<br/>where each object was and is"] --> Same{"same view, size,<br/>settings, instances?"}
    Same -->|"no"| Every["every row"]
    Same -->|"yes"| Rows["the tiles the boxes cover<br/>through the view"]
    Rows -->|"none"| Owed{"level picks<br/>owed?"}
    Owed -->|"no"| Kept["nothing drawn<br/>or composed"]
    Owed -->|"yes"| Census["cull, no draw"]
    Census -->|"a cut changed"| Every
    Census -->|"no"| Kept
    Rows --> Draw["draw those tiles"] --> Scale{"depth scale or a<br/>level cut changed?"}
    Scale -->|"yes"| Every
    Scale -->|"no"| Up["upscale their rows;<br/>mark their rects, a pixel<br/>more each side for a filter"]
```

## What it is told

The caller gives the next frame's changed boxes in world units with
`render_context_set_changed()`, each the union of where an object was drawn
and where it is now. A negative count means anything may have changed.

## When every row is drawn

| Cause | Why |
|---|---|
| A new view, size, clear colour or instance count | the kept picture is of something else |
| A drawn object left as another joined | the boxes say where the new one is, not where the old one was drawn |
| A mesh of another size took an instance's place | the raster's scratch now holds its picture elsewhere |
| Any render setting changed | settings may change pixels anywhere |
| A debug view | it painted its own colours over the picture |
| The last frame was generated | its picture was warped, not drawn; a held view is never generated ([Frame-Generation.md](Frame-Generation.md#when-it-pays)) |
| The first held frame under dynamic resolution, at a step below the top | it is drawn at the top step ([Dynamic-Resolution.md](Dynamic-Resolution.md#a-held-camera)) |
| A held view handed back to dynamic resolution, at a step the policy just changed | the kept picture is of another size |
| More than `RENDER_PARTIAL_CHANGES_MAX` boxes, or a negative count | the changes are not known |
| A box corner at or behind the near plane | its tiles cannot be bounded |
| The draw refitted its depth scale | kept rows hold depth at the old scale |
| A level pick changed an instance's cut | picks spread over frames may land on a still frame, and the kept rows hold the old cut |
| The last picture went to another destination, or none (no framebuffer) | the kept rows are not in this one; the compose writes every row |
| The shell composed into the framebuffer, not the half picture, and the UI painted over it | the app and its UI paint the framebuffer after the compose; the compose writes every row, unless the UI put the picture back under what of it changed and called `scene_shell_keep_picture()` |

Level picks ([Levels-of-Detail](Levels-of-Detail.md)) are made in the
cull, before the rows are drawn, so a pick that changed any cut is known in
time to draw every row.

Picks spread over `lod.pick_every` frames are owed for that many frames
after a frame with rows to redraw. A frame in that window with no changed
rows still culls, without drawing, and draws every row if a pick changed.

## Tiles

A box's rect is its eight corners projected through the frame's lens, plus
`RENDER_PARTIAL_MARGIN` pixels each side for a vertex snapped to the next
pixel and a small fill's spill, grown out to whole `RASTER_TILE` tiles, the
grid the depth tiles view shows. Rects that overlap or touch merge; past
`RASTER_RECTS_MAX` a new rect merges into the one whose union with it grows least. The frame's rows span them.

```mermaid
flowchart LR
    Boxes["changed boxes"] --> Rects["projected rects,<br/>margin added"] --> Tiles["grown to<br/>RASTER_TILE tiles"] --> Merge["touching rects merged,<br/>at most RASTER_RECTS_MAX"]
    Merge --> Draw["draw: each core's rows,<br/>clipped to each rect"]
    Merge --> Mark["present: gfx_mark_dirty<br/>per destination rect"]
```

The draw splits the frame's rows between the two cores and, in each core's
rows, draws and clears only inside each rect: spans, lines, contact shadows
and the post pass are clipped to the rect's columns. Cull and transform run
once for the frame; each rect walks the frame's triangles again, so a
triangle's setup is paid once per rect its rows cross. A shaded or
solid triangle that starts inside a rect is filled as in a whole draw; one the
rect's left edge cuts takes a slower walk that starts at the rect. The upscale rewrites the destination rows the rects
reach, every column of them; the columns outside the rects come out as they
were.

`render_context_frame()` reports what a frame recomposed: `unchanged` when it
drew nothing, else destination rows `[rows_first, rows_end)`.
`render_context_rects()` gives the destination rects inside them, which the
shell marks dirty one by one.

An expanded frame presents only the cells and leaves those rects mark, from
the half picture. The UI, replayed over the panel, marks the rects of the
entries that changed, so text that changes over a held picture still
reaches the panel, one glyph at a time.
