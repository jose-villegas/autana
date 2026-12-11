# Impostors

An impostor is a far level of detail for a carved prototype. A batch draws a
retained far level when the projected error fits its pixel budget<sup>[[161]](../../Citations.md#schaufler-1995)</sup>.

```mermaid
flowchart LR
    Geometry[Mesh levels] --> Views[Views]
    Views --> Cards[Crossed cards]
    Cards --> Axial[Axial billboard]
```

The bake considers the levels in this order and can skip any candidate. The
[SCNE far records](../../assets/formats/SCNE.md#batches) give each retained
level its mesh, error, kind, view count and symmetry flag.

| Level kind | Mesh and [LTEX](../../assets/formats/LTEX.md) data | Facing |
|---|---|---|
| Views | One quad and texture region per upper-hemisphere octahedral cell, or per elevation bin in the symmetry strip | The eye in copy-local space picks one cluster. Octahedral quads keep their baked orientation. The strip yaws toward the eye. |
| Crossed cards | Textured quads on intersecting planes through the prototype, a billboard cloud<sup>[[133]](../../Citations.md#decoret-2003)</sup> | The planes keep the copy's orientation and draw together. |
| Axial billboard | One upright quad with coverage and lit colour combined from azimuth samples | The quad yaws around the copy's up axis. |

A symmetry test compares silhouette coverage from multiple azimuths. A
prototype that passes uses the strip, which stores one row per elevation
instead of a grid. Views below the horizon use horizon cells or the lowest
strip row. Each copy draws a single view without blending.

All far meshes use one shared white vertex colour set. The bake stores light
and albedo in INDEX4_CUT pages. Texel zero leaves colour and depth untouched.
Other indices select lit palette colours. The sampler picks a mip per
triangle and reads texels without blending.

## When `auto` makes one

The import rule's [`impostor` key](Mesh-Import.md#simplify) sets the policy.

| Policy | Bake decision |
|---|---|
| `auto` | Skips flat, single-card prototypes. A candidate must draw fewer triangles than the coarsest mesh cut and pass the switch test. |
| `always` | Starts with the first candidate that covers texels at zero error, so the copy starts at a far level. Fails if every candidate is empty. |
| `never` | Emits no far levels. |

The retained errors increase along the chain. When the first level qualifies
at every tested height, the bake can drop that prototype's mesh levels.

## The switch test

A card is flat, so a point off its plane appears shifted on screen. The shift is the point's depth off the card
times the sine of the angle between the eye and the card's normal. Its worst case is the card deviation: the
farthest any vertex sits from its nearest card.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/impostor-bound-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/impostor-bound.png">
  <img alt="A source point at depth d off its card, seen at angle θ from the card's normal, shows d sin θ from where the card draws it" src="../../images/render/impostor-bound.png">
</picture>

The bake sweeps each prototype from the camera's region at heights from `IMPOSTOR_SWEEP_MIN_PIXELS` up to the
panel's height, an octave and its half-step at a time. At each height it renders the scene with the copy drawn
as its source, as the level drawn there, and as the impostor.

| Test at a height | Passes when |
|---|---|
| Parallax | the card deviation, projected at the copy's nearest point, is at most `IMPOSTOR_MAX_DEVIATION_PX` panel pixels |
| Colour, axial billboard only | the mean CIE76 dE between the billboard and the level over the copy's pixels is at most `AXIAL_MAX_MEAN_DE76`, a just-noticeable difference<sup>[[165]](../../Citations.md#sharma-2003)</sup> |
| Silhouette | the impostor's overlap with the source, summed from the smallest height up, is at least the level's |
| Depth order | it shows no more pixels in front of or behind the wrong neighbour than the level does |

Views and crossed cards keep a fixed plane, so they take the parallax test. An axial billboard turns to face the
eye, so it has no fixed plane and takes the colour test in its place.

The largest passing height sets a lower bound on the candidate's stored
error. The [runtime pick](../frame/Levels-of-Detail.md#the-pick) projects that
error using the distance to the nearest point of the copy's sphere.

The copy advances one level when the next level's projected error is below
`lod.tolerance_px - lod.hysteresis_px`. It retreats when the current error
reaches `lod.tolerance_px + lod.hysteresis_px`. Inside the band it holds its
level. A zero-error first level sets the minimum rung.

## Switch heights

The [sweep rows](data/) compare crossed cards and octahedral grids by projected
parallax and silhouette overlap. The tables give each measured switch height
and page size.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/impostor-switch-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/impostor-switch.png">
  <img alt="Parallax error and silhouette overlap against copy height, median over each scene's prototypes, crossed cards against octahedral grids" src="../../images/render/impostor-switch.png">
</picture>

<!-- generated: impostor-switch-sponza sha256=11511728b9e8b8497d8d6399bc8671e155ef91bd71b1875a114a2ad9e4e663c3 -->
| Prototype | crossed: switch, page bytes | octahedral 8: switch, page bytes | octahedral 12: switch, page bytes | octahedral 16: switch, page bytes |
|---|---|---|---|---|
| chain | 12 px, 700 B | never, 10,780 B | never, 10,780 B | never, 21,560 B |
| fabric_a | never, 700 B | never, 10,780 B | never, 32,340 B | never, 43,120 B |
| fabric_e | never, 700 B | never, 10,780 B | never, 32,340 B | never, 43,120 B |
| leaf | never, 2,716 B | never, 21,560 B | never, 32,340 B | never, 53,900 B |
| vase | never, 2,716 B | never, 21,560 B | never, 43,120 B | never, 64,680 B |
| vase_hanging | never, 2,716 B | never, 21,560 B | never, 43,120 B | never, 64,680 B |
| vase_round | never, 2,716 B | never, 21,560 B | never, 32,340 B | never, 53,900 B |
<!-- /generated: impostor-switch-sponza -->

<!-- generated: impostor-switch-bistro sha256=572bf9944d322aca8084d0b6de32b77ba2bfa686f90847f14db7576390b6c26a -->
| Prototype | crossed: switch, page bytes | octahedral 8: switch, page bytes | octahedral 12: switch, page bytes | octahedral 16: switch, page bytes |
|---|---|---|---|---|
| Bistroawning | never, 700 B | never, 10,780 B | never, 32,340 B | never, 43,120 B |
| Italian_Cypress | never, 700 B | never, 10,780 B | never, 21,560 B | never, 43,120 B |
| Lantern_Wind | never, 2,716 B | never, 21,560 B | 4 px, 43,120 B | 6 px, 75,460 B |
| NapkinHolder | never, 700 B | never, 21,560 B | never, 32,340 B | never, 43,120 B |
| Paris_Chair_01 | 4 px, 2,716 B | 4 px, 21,560 B | 4 px, 32,340 B | 4 px, 43,120 B |
| Paris_ElectricBox | 8 px, 700 B | 4 px, 10,780 B | 4 px, 21,560 B | 6 px, 32,340 B |
| Paris_MenuSign | 12 px, 700 B | never, 10,780 B | 4 px, 21,560 B | 6 px, 43,120 B |
| Paris_PlantPot | never, 2,716 B | never, 21,560 B | 4 px, 32,340 B | 6 px, 64,680 B |
| Paris_Table_01 | never, 700 B | never, 21,560 B | never, 32,340 B | 6 px, 53,900 B |
| Paris_flowers | never, 700 B | never, 10,780 B | never, 21,560 B | 4 px, 43,120 B |
| StreetLight_Glass | never, 2,716 B | never, 21,560 B | 4 px, 32,340 B | 4 px, 53,900 B |
| TrashCanOpen | never, 2,716 B | never, 21,560 B | 4 px, 32,340 B | 6 px, 53,900 B |
| bux_hedge_ball | never, 2,716 B | 4 px, 21,560 B | 4 px, 43,120 B | 6 px, 64,680 B |
| paris_building_05 | 6 px, 700 B | never, 10,780 B | 6 px, 21,560 B | 8 px, 32,340 B |
<!-- /generated: impostor-switch-bistro -->

## Textured orbit

![The cypress and street lamp orbiting in textured source, views, crossed cards and axial billboard panels](../../images/render/gpu/impostor-orbit.gif)

Octahedral views pick the cell containing the eye direction. A change of cell
can move the image on screen. Finer grids shrink this jump and store more
views<sup>[[163]](../../Citations.md#brucks-2018)</sup>.

The source panels show albedo. The cypress and street lamp rows include
candidates baked for comparison. The lamp's source includes the glass.

## What it saves

Triangles submitted along the fitted scene's camera path, with impostors drawn and with `lod.far` off.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/impostor-path-bistro-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/impostor-path-bistro.png">
  <img alt="Triangles the impostors save per frame along the camera path, and the copies drawn far" src="../../images/render/impostor-path-bistro.png">
</picture>

![Path frames with and without far levels, magenta differences enlarged, and cypress and street lamp comparisons](../../images/render/impostor-path-bistro-sheet.png)

<!-- generated: impostor-path-bistro sha256=5d9e4b1b6f522034206c765bc6ecc540482aca5c99c64ff01dad289976af8ffa -->
| Bistro: triangles submitted per frame | Mean | p95 | Max |
|---|---|---|---|
| Impostors drawn | 21041 | 45948 | 50685 |
| render.lod.far off | 21049 | 45990 | 50727 |

Frames with a copy drawn far: 51 of 120; most copies far in one frame: 6.

| Path frames, of 120 | lod.pick_every as set | lod.pick_every 1 |
|---|---|---|
| saving below zero | 7 | 0 |
| the two runs test different clusters | 8 | 0 |
<!-- /generated: impostor-path-bistro -->

`lod.pick_every` spreads mesh level selection over several frames. The table
compares that setting with a pick every frame to distinguish changes in mesh
level selection from the savings due to the far chain.

The fit's triangle budget charges every copy at its finest cut, so it does not spend what the far copies save on
other objects.

## The offline tools

| Tool | Writes |
|---|---|
| `launcher/tools/r3d/cards/impostor_sweep.py` | a carved bake's switch rows and crops, per prototype |
| `launcher/tools/r3d/cards/octahedral/compare.py` | crossed against octahedral switch rows, the data beside this page |
| `launcher/tools/r3d/cards/octahedral/orbit.py` | the textured orbit from the source and far chains |
| `launcher/tools/render/impostor_figures.py` | the bound figure, the switch chart and tables, the path series, sheet with named object rows, and table |

Turn the far rung off with the render setting [`lod.far`](../Render-Settings.md#lod) to compare a scene without it.
