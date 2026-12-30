# Render Settings

A render context draws with one settings value, `render_settings_t`: the
renderer's quality and cost choices. An app authors it as a
[render asset](#the-render-asset) its pack holds, which the shell applies as
the app starts, and may set it with `render_context_set_settings()` on any
frame; the next frame draws with it.

In a development build each setting also has a `TUNE` knob
([Live-Tuning.md](../cli/Live-Tuning.md)). A knob that is set overrides the
app's value for every frame, without writing into it. `RESET` clears the
override, and the app's value comes back.

```mermaid
flowchart LR
    Asset["the app's pack: entry render<br/>set by the shell at start"] --> Settings
    App["app<br/>render_context_set_settings()"] --> Settings["the context's settings<br/>render_context_settings() reads them back"]
    Settings --> Pick{"knob set?<br/>development builds only"}
    Knob["TUNE render.* and anim.*:<br/>every TUNE_OVERRIDE in render_settings.c"] -->|SET| Pick
    Knob -->|RESET| Unset["unset"]
    Unset --> Pick
    Pick -->|"no"| Frame["the frame draws with them,<br/>resolved once (render_settings_tuned())"]
    Pick -->|"yes: the knob's value"| Frame
```

A release build has no knobs, so it draws with the app's settings only. A raster
drawn without a context uses its own settings as they are, or
`RENDER_SETTINGS_DEFAULT`, and no knob.

## The settings

Basic settings are for any app to weigh. Advanced ones need the renderer's
workings to judge. A member of a struct field is named `field.member`, and its key sits under
that field's table in the asset.

<!-- generated: render-settings check: python launcher/tools/render/settings/settings_table.py --check -->
| Field | Default | Range | Tier | What it trades |
|---|---|---|---|---|
| `cull` | `true` | `any` | basic | skips clusters and world boxes outside the picture |
| `depth_fit` | `true` | `any` | advanced | depth steps go where the kept scene is, not to near_z; needs cull |
| `curves` | `true` | `any` | basic | draws thin curves and fits their depth |
| `batched` | `true` | `any` | advanced | groups instances for [transform and draw](Mesh-Rendering.md#on-both-cores) |
| `partial_redraw` | `true` | `any` | basic | a still camera redraws only the rows that moved; the picture is the same |
| `lod.tolerance_px` | `2.0` | `any` | basic | the projected error a group may have and still draw coarse; more saves, pops more |
| `lod.hysteresis_px` | `0.5` | `any` | advanced | how far past the tolerance a coarse group's error goes before it turns fine |
| `lod.coverage_permille` | `250` | `any` | basic | the thousandths of the picture's height a coarse group may span; smaller pops less |
| `lod.pick_every` | `4` | `[1, RENDER_LOD_PICK_EVERY_MAX]` | advanced | the frames the pick is spread over, a scene's first frame picking all; more saves, switches later |
| `lod.triangle_budget` | `0` | `any` | basic | the triangles a frame aims to draw, the tolerance rising past tolerance_px to keep within; 0 never rises |
| `lod.blend` | `0` | `[0, RENDER_LOD_BLEND_COUNT)` | basic | 0 switches at once; 1 blends each switch, by morph where a mesh was imported with geometry.morph, else by dither |
| `lod.blend_px` | `0.25` | `(0.0, RENDER_LOD_BLEND_PX_MAX]` | advanced | the error past a switch over which a blend fades out; longer is softer, moves more |
| `lod.far` | `true` | `any` | advanced | lets distant batch copies draw their impostor meshes |
| `anim.mid_px` | `48.0` | `[0.0, RENDER_ANIM_PIXELS_MAX]` | basic | projected radius in pixels below which a copy is posed every mid_every frames |
| `anim.far_px` | `20.0` | `[0.0, RENDER_ANIM_PIXELS_MAX]` | basic | projected radius in pixels below which a copy is posed every far_every frames |
| `anim.mid_every` | `2` | `[RENDER_ANIM_EVERY_MIN, RENDER_ANIM_EVERY_MAX]` | basic | frames between mid-sized poses; 1 poses every frame |
| `anim.far_every` | `4` | `[RENDER_ANIM_EVERY_MIN, RENDER_ANIM_EVERY_MAX]` | basic | frames between far poses; 1 poses every frame |
| `anim.hysteresis_px` | `4.0` | `[0.0, RENDER_ANIM_PIXELS_MAX]` | advanced | pixels past a tier boundary before switching |
| `texture.divide_px` | `16` | `[0, RENDER_TEXTURE_DIVIDE_PX_MAX]` | basic | fewest pixels between divides by depth, fewer cost more; 0 is affine, near surfaces bend |
| `texture.affine_bend` | `1.0` | `[0.0, RENDER_TEXTURE_BEND_MAX]` | advanced | texels a triangle may bend and still step affine; larger is faster, bends more |
| `texture.far_level` | `4` | `[0, RENDER_TEXTURE_LEVEL_MAX]` | basic | first mip level drawn untextured, one colour a triangle; lower is faster; 0 textures every level |
| `texture.light_dither` | `true` | `any` | basic | mixes neighbouring light levels in an ordered 4x4 pattern; off shows smooth light in steps |
| `small_fill.ceiling` | `4` | `[0, SMALL_FILL_CEILING_MAX]` | basic | largest bounding-box side in pixel centres filled in one colour; 0 is off; more saves, blurs small detail |
| `small_fill.gate` | `0` | `[0, SMALL_FILL_GATE_MAX]` | advanced | RGB565 per-channel spread, in packed channel units, a box at the ceiling may span and still fill; 0 lets any |
| `small_fill.style` | `0` | `[0, SMALL_FILL_STYLE_COUNT)` | advanced | 0 flat, 1 grain, 2 dither (a small_fill_style_t): how a filled box above the always-flat side is coloured |
| `settle.frame_us` | `4000` | `[0, RENDER_SETTLE_FRAME_US_MAX]` | basic | microseconds a held frame may spend redrawing quiet tiles at the finest quality, at least one run once due; 0 never refines |
| `settle.hold_frames` | `6` | `[RENDER_SETTLE_HOLD_MIN, RENDER_SETTLE_HOLD_MAX]` | advanced | frames a tile stays unchanged before it refines; fewer refines sooner, redraws tiles that move again |
<!-- /generated: render-settings -->

## cull

Culling keeps only the clusters, and the instances, that can show in the
picture ([every stage](frame/Culling.md)). It changes no pixel, so the figure
is what it saves. The chase below marks each cluster's fate along Bistro's path:

![Bistro's fates from behind the camera](../images/render/cull-bistro-chase.webp)

Mean frame stages along Sponza's camera path on the board, culling on and off:

<!-- generated: render-settings-cull sha256=5d303133eed2f3851202b76f0e87e9bce6bc029ce57cb2cc3151f5e402ec8c34 -->
| Setting | Cull ms | Transform ms | Draw ms | Frame ms |
|---|---|---|---|---|
| `cull` on | 0.60 | 3.24 | 33.89 | 40.57 |
| `cull` off | 0.34 | 5.70 | 48.46 | 57.28 |
| off - on | -0.26 | 2.46 | 14.56 | 16.71 |
<!-- /generated: render-settings-cull -->

The cull stage itself costs more with culling on; the saving is in the
transform and the draw. Off is only for measuring.

## depth_fit

Depth is stored in 16 bits as `depth_near / z`. With `depth_fit` on, each
frame scales it to the nearest bound it kept, not the clip plane's `near_z`
([Attachments.md](frame/Attachments.md#depth)). Seen from high up, the scale
then gives distant surfaces many more steps.

With `depth_fit` off, a patch of ground just under Bistro's street shows through the road.
Below is one frame with each setting, and their difference:

![One Bistro frame with depth scaled by near_z and by the fit, and their difference](../images/render/depth-fit-bistro-diff.png)

The places they differ most, enlarged:

![The places the two settings differ most](../images/render/depth-fit-bistro-diff.crops.png)

The artefact moves from frame to frame:

![Consecutive frames of one window, near_z on top and the fit below](../images/render/depth-fit-bistro.webp)

The fit adds no pass of its own: the cull's walk tracks the nearest bound it
keeps, and a mesh's curve boxes join it. So `depth_fit` has an effect only
with `cull` on.

## batched

Batches group consecutive instances that fit the largest mesh's scratch,
up to `RASTER_BATCH_INSTANCES`. Batching changes scheduling. It changes no pixel.
See [On both cores](Mesh-Rendering.md#on-both-cores).

Mean and p95 frame time along each camera path on the board, batching on and
off ([the captures](data/batched-board.log)):

<!-- generated: render-settings-batched check: python launcher/tools/render/settings/batched_cost.py --check -->
| Scene | Quarter | Mean ms, on | Mean ms, off | Off - on | p95 ms, on | p95 ms, off |
|---|---|---|---|---|---|---|
| bistro-fitted-full | landscape | 37.5 | 40.1 | 2.7 | 51.1 | 53.5 |
| bistro-fitted-full | portrait | 35.8 | 38.5 | 2.7 | 53.8 | 56.4 |
| sponza-fitted-full | landscape | 45.4 | 49.2 | 3.7 | 55.4 | 59.2 |
| sponza-fitted-full | portrait | 48.2 | 51.9 | 3.7 | 59.4 | 63.0 |
<!-- /generated: render-settings-batched -->

Off is only for measuring.

## partial_redraw

While the camera holds still, a frame redraws only the rows the changed
objects cover ([Partial-Redraw.md](frame/Partial-Redraw.md)). Quiet rows can
[settle](frame/Settle.md) at refined quality.

A held view draws at the fixed scale or dynamic resolution's top step,
and is never generated. Partial redraw costs nothing on timed and generated
paths, which skip it.

## lod

The [LOD pick](frame/Levels-of-Detail.md), once a frame per instance, draws a group's coarser
level when its projected error is within `tolerance_px` and its radius spans at most
`coverage_permille` thousandths of the picture's height.

A coarse group turns fine only once its error passes the tolerance by `hysteresis_px`, and a
fine one turns coarse only once it is that far under, so a still camera never flickers:

![The hysteresis band and the coverage cap, from the default values](../images/render/lod-settings.png)

These change which clusters draw, so they change pixels. A larger tolerance saves triangles and
pops more; [Levels-of-Detail.md](frame/Levels-of-Detail.md) scores each coverage cap.

With `triangle_budget` set, the tolerance rises from `tolerance_px` until the frame fits
([the steer](frame/Levels-of-Detail.md#the-budget)). The budget is in triangles, at most 32767.
The coverage cap rises with it, in proportion: `coverage_permille` is the cap at
`tolerance_px`, so a budget can turn coarse the large groups the cap holds fine there.

**What the budget counts:** the triangles of every lit-mesh cluster the cull keeps, after the
level cut and before any triangle is drawn, which the frame reports as `raster_stats_t.triangles`.
With `curves` on, each kept curve segment adds `R3D_CURVE_SEGMENT_TRIANGLES` (2), the triangles
of its ribbon quad, so a budget pays for curves as it does for the clusters they replaced.

| Triangles | Counted |
|---|---|
| A kept cluster's, at the level the cut draws | yes |
| A kept cluster's that face away or fall outside the picture | yes: the count comes before the span fill |
| Clusters of a level the cut does not draw | no |
| Clusters and instances the cull drops | no |
| A kept curve segment, after the [curve cut](frame/Levels-of-Detail.md) and the curve box test | 2 each |
| Curve segments of a dropped curve or a skipped knot | no |
| Anything else drawn that is not a lit-mesh cluster | no |
| The import's [`[[variants]].triangles`](offline/Mesh-Import.md#variants-triangles) | no: a ceiling on the detail a mesh holds, not a frame's cost |

## settle

A held view draws quiet rows at the finest LOD without blends, texture
shortcuts or small fill ([Settle.md](frame/Settle.md)). `frame_us` budgets
each pass. `hold_frames` sets when a quiet tile is due.

## The render asset

Settings are authored in a `NAME.render.toml`, one key per field, a struct field's under its own table. The engine's
is [`default.render.toml`](../../launcher/main/render/settings/default.render.toml),
and `RENDER_SETTINGS_DEFAULT` is generated from it
([`render_asset.py`](../../launcher/tools/render/settings/render_asset.py)).
Any other file lists only the values it changes; the rest come from the
default. A key that is no field, or a value of another type, fails the build.
A field's comment in
[`render_settings.h`](../../launcher/main/render/settings/render_settings.h) may give the interval it takes, as
`/* basic [0, SMALL_FILL_CEILING_MAX]: ... */`; the generated reader refuses a
pack whose value falls outside it.

```toml
# fast.render.toml: the default, but drawn one instance at a time and a coarser LOD
batched = false

[lod]
tolerance_px = 3.0
```

An app's `.pack.toml` names one with `render = "PATH"`, relative to itself
([Building-Packs.md](../assets/Building-Packs.md#packs)), and the pack holds it
as entry `render`. The shell mounts the pack an app names in `app_t.pack`, and
before `enter()` its render system (`shell/render_system.c`) sets the main
context's settings from that entry, or to `RENDER_SETTINGS_DEFAULT` without one. So no app starts with the last app's
settings. Scenes never carry render settings.

```mermaid
flowchart LR
    Default["default.render.toml"] -->|render_asset.py| Header["RENDER_SETTINGS_DEFAULT<br/>render_settings_default.h"]
    File["NAME.render.toml"] -->|"build_pack.py<br/>missing keys from the default"| Entry["the app's pack:<br/>TABL entry render"]
    Default --> Entry
    Entry -->|"shell, at app start<br/>render_settings_read()"| Context["render_context_set_settings()<br/>on the main context"]
    Header -->|"pack without the entry"| Context
```

The entry is a [TABL v1](../assets/formats/TABL.md) table with one row per
`render_settings_t` field, named by it, one column and `frac` `RENDER_SETTINGS_FRAC_BITS` (4): a `float` is held in 1/16 steps,
a `bool` as 0 or 1 and an `int` as itself:

```mermaid
---
config:
  packet:
    bitsPerRow: 8
    bitWidth: 84
---
packet-beta
title Header, 8 bytes at 0, one cell a byte
0-1: "version = 1"
2-3: "rows = fields"
4-5: "columns = 1"
6: "frac = 4"
7: "0"
```

```mermaid
---
config:
  packet:
    bitsPerRow: 26
    bitWidth: 28
---
packet-beta
title A row, 26 bytes from byte 8, one cell a byte
0-23: "field name such as cull, NUL padded"
24-25: "int16 value"
```

| Part | At | Size |
|---|---|---|
| Header | 0 | 8 bytes |
| Rows | `8 + i * 26` | 26 bytes a row, one per field in struct order: `8 + 26 * fields` bytes in all |

| Rule | Detail |
|---|---|
| Owners | `RENDER_SETTINGS_ENTRY` and the fields in `render_settings.h`; the table layout in `asset_table_format.h` |
| Rows | exactly one per `render_settings_t` field, named `field` or `struct.member`; the reader takes any nonzero `bool` as true |
| Errors | `render_settings_read()`: `ASSET_ERR_NOT_FOUND` without the entry; `ASSET_ERR_FORMAT` for another row count, a missing field, more than one column or a `frac` other than 4; TABL's own errors. `out` is written only on `ASSET_OK` |
| Failure at start | a pack without the entry starts the app with `RENDER_SETTINGS_DEFAULT`; any other read failure is logged and does the same, so an app whose pack has the entry rebuilds that pack when a field is added |
