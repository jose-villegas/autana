# Impostors

An impostor is a carved prototype's last level of detail: a few alpha-masked cards that stand in for its
geometry once a copy is small on screen<sup>[[166]](../../Citations.md#schaufler-1995)</sup>. The bake makes it,
measures where it may switch in, and keeps it only where the switch is invisible.

```mermaid
flowchart LR
    Src[prototype's<br/>source triangles] --> Cards[crossed cards<br/>MASK1 masks]
    Src --> Levels[mesh levels<br/>finest to coarsest]
    Cards --> Test["switch test<br/>(When auto makes one)"]
    Levels --> Test
    Test --> Packed["~far mesh and<br/>its batch's far error"]
    Packed --> Pick[runtime LOD pick]
```

| What | Stored as | Drawn as |
|---|---|---|
| The cards | one masked `~far` mesh per prototype, 2 triangles a card ([MCOP](../../assets/formats/MCOP.md)) | the copy's batch draws it in place of its levels |
| The masks | one MASK1 page per prototype, a texel per panel pixel at the switch height, at most `PAIR_MASK_SIDES[-1]` along a card ([LTEX](../../assets/formats/LTEX.md)) | alpha-tested texels, no blending; a thin part stays unbroken and two texels wide at every mip, so each pixel row across it keeps a texel |
| The light | the card's vertex colours, from the light on the source's skin at each side's opaque texels | flat per card, as the levels' vertex light |
| The switch | a far error per batch ([SCNE](../../assets/formats/SCNE.md) `fars`) | the [LOD pick](../frame/Levels-of-Detail.md#the-pick)'s band, at the copy's sphere |

## The cards

Each prototype's impostor is a billboard cloud<sup>[[133]](../../Citations.md#decoret-2003)</sup> cut to two
upright planes through its centre, one across its widest side and one across its depth. Each plane's mask is the
prototype's silhouette seen along the plane's normal. Planes run around the prototype's own axis, so the same cards
serve every copy whatever its turn. Parts with a stand-in of their own, such as [open ironwork](Cards.md#what-replaces-the-source),
are left out: their cards draw at every distance.

## When `auto` makes one

The import rule's `impostor` key ([Mesh-Import](Mesh-Import.md#simplify)) picks one of three policies:

| `impostor` | The bake |
|---|---|
| `auto` (the default) | makes the cards, then follows the decision below |
| `always` | keeps the cards as the only level, overriding the flat and cost rules; an error when they cover nothing |
| `never` | makes none |

```mermaid
flowchart LR
    Make[auto: make the cards] --> Opaque{any opaque<br/>texel?}
    Opaque -- no --> None[no impostor]
    Opaque -- yes --> Flat{"more than<br/>one plane?"}
    Flat -- "no: flat" --> None
    Flat -- yes --> Cost{"fewer triangles than<br/>the coarsest cut?"}
    Cost -- "no: cost" --> None
    Cost -- yes --> Test{switch test}
    Test -- "some heights" --> Far[far rung]
    Test -- "every height" --> Only[cards only]
    Test -- none --> None
```

| Rule | Why |
|---|---|
| Flat | a flat prototype's crossed cards keep only its own plane: the card draws the same surface again and only loses the baked vertex light |
| Cost | cards that draw no fewer triangles than the geometry's coarsest cut save nothing; switching to them only pops |
| Switch test | count only heights with visible source pixels in the cumulative sweep |

## The switch test

A card is flat, so a point off its plane appears shifted on screen. The shift is the point's depth off the card
times the sine of the angle between the eye and the card's normal. Its worst case is the card deviation: the
farthest any vertex sits from its nearest card. The sweep reports it, but it decides nothing: the mesh level drawn
at that height is off too, so the cards are held to that level's picture.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/impostor-bound-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/impostor-bound.png">
  <img alt="A source point at depth d off its card, seen at angle θ from the card's normal, shows d sin θ from where the card draws it" src="../../images/render/impostor-bound.png">
</picture>

The bake sweeps each prototype from the camera's region at heights from `IMPOSTOR_SWEEP_MIN_PIXELS` up to the
panel's height, an octave and its half-step at a time. At each height it renders the scene with the copy drawn
as its source, as the coarsest level a copy coming nearer still holds there, and as the impostor.

The impostor passes at a height if its overlap with the source, summed from the smallest height up, is at least the
level's. The overlap counts what the scene lets through, so a pixel in front of or behind the wrong neighbour is lost
from it. Parts with a stand-in of their own count as neighbours.

At the height itself the views must hold too: together the cards cover no less of the source than the level, and
their worst side overlaps it no less than the level's worst side. A card with holes passes the sum against a level
that is a little too large, and fails here. A shape that fails keeps that level, and the next coarser one is tried.

A height is measured if the source shows the copy in at least one pixel at that height or a smaller one.
The impostor switches in at the largest measured height where it passes, unless a coarse level is better at a larger
one. With no measured heights, the prototype keeps its mesh.

The impostor takes the place of the first coarse level drawn at or under that height: it gets that level's error, so
it is drawn where the level would be, and the bake leaves out that level and every coarser one. Down to there the
copy draws its finer levels. A level that is better at a larger height stays, with every finer one, and the
impostor comes in below that height.

The prototype drops its mesh levels if it switches at every measured height. The runtime holds a copy far while its projected far error stays inside the LOD band, so a still
camera never flickers between rungs.

## Switch heights

The sweep's rows for each fitted scene's prototypes, crossed cards against octahedral grids of 8, 12 and 16 views
a side ([below](#crossed-cards-against-octahedral-views)): the parallax error and silhouette overlap at each height,
and each prototype's switch height and mask bytes. The rows are kept in [data/](data/).
They were measured with three 32-texel cards and a switch that also held the deviation to one panel pixel.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/impostor-switch-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/impostor-switch.png">
  <img alt="Parallax error and silhouette overlap against copy height, median over each scene's prototypes, crossed cards against octahedral grids" src="../../images/render/impostor-switch.png">
</picture>

<!-- generated: impostor-switch-sponza sha256=37f0d8c61b0e9fcab348ddd1495c3fad91b60ba2e92cec44d87698b545a287a1 -->
| Prototype | crossed: switch, masks | octahedral 8: switch, masks | octahedral 12: switch, masks | octahedral 16: switch, masks |
|---|---|---|---|---|
| chain | 12 px, 700 B | never, 10,780 B | never, 10,780 B | never, 21,560 B |
| fabric_a | never, 700 B | never, 10,780 B | never, 32,340 B | never, 43,120 B |
| fabric_e | never, 700 B | never, 10,780 B | never, 32,340 B | never, 43,120 B |
| leaf | never, 2,716 B | never, 21,560 B | never, 32,340 B | never, 53,900 B |
| vase | never, 2,716 B | never, 21,560 B | never, 43,120 B | never, 64,680 B |
| vase_hanging | never, 2,716 B | never, 21,560 B | never, 43,120 B | never, 64,680 B |
| vase_round | never, 2,716 B | never, 21,560 B | never, 32,340 B | never, 53,900 B |
<!-- /generated: impostor-switch-sponza -->

<!-- generated: impostor-switch-bistro sha256=7494332dca2cafddffb19119ba3d8461d02e0a4a6ca993a0df8e5f1db1c10eb5 -->
| Prototype | crossed: switch, masks | octahedral 8: switch, masks | octahedral 12: switch, masks | octahedral 16: switch, masks |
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

## Crossed cards against octahedral views

An octahedral impostor stores a view of the prototype for each cell of an octahedral grid over the sphere or its
upper half<sup>[[168]](../../Citations.md#brucks-2018)</sup>. A copy draws the one view whose cell holds its eye
direction, with no blend. Its error is the jump between neighbouring views, which shrinks only as the grid grows.

![A prototype circled: the source's silhouette, its crossed cards' and its octahedral views', pixels that differ from the source in magenta](../../images/render/gpu/impostor-orbit.webp)

| | Crossed cards | Octahedral views |
|---|---|---|
| Error | fixed by the cards: depth off them | the jump between neighbouring views, shrinking as the grid's side grows |
| Masks | one page | a mask per view, several pages |
| Switch heights and bytes | [the tables above](#switch-heights) | [the tables above](#switch-heights) |

The octahedral code stays in its own folder, `launcher/tools/r3d/cards/octahedral/`, for these measurements; the bake
makes crossed cards only.

## What it saves

Triangles submitted along the fitted scene's camera path, with impostors drawn and with `lod.far` off.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../images/render/impostor-path-bistro-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="../../images/render/impostor-path-bistro.png">
  <img alt="Triangles the impostors save per frame along the camera path, and the copies drawn far" src="../../images/render/impostor-path-bistro.png">
</picture>

![The path frame whose pictures differ most, with render.lod.far off and with impostors drawn, their difference, and its changed places enlarged](../../images/render/impostor-path-bistro-sheet.png)

<!-- generated: impostor-path-bistro sha256=7e03424c1265e393bf66566a1bbc3a3a9d4a565f108ea233c2126ffc0d05e4b4 -->
| Bistro: triangles submitted per frame | Mean | p95 | Max |
|---|---|---|---|
| Impostors drawn | 18821 | 42025 | 44549 |
| render.lod.far off | 20404 | 45620 | 48735 |

Frames with a copy drawn far: 111 of 120; most copies far in one frame: 43.

| Path frames, of 120 | lod.pick_every as set | lod.pick_every 1 |
|---|---|---|
| saving below zero | 0 | 0 |
| the two runs test different clusters | 108 | 108 |
<!-- /generated: impostor-path-bistro -->

On this path the far rung saves almost nothing: the two means above are nearly equal. The saving drops below
zero only on frames where the two runs pick levels for different clusters. `lod.pick_every` spreads each copy's pick
over several frames; with it at 1, both runs test the same clusters on every frame and no frame saves below zero.

The fit's triangle budget charges every copy at its finest cut, so it does not spend what the far copies save on
other objects.

## The offline tools

| Tool | Writes |
|---|---|
| `launcher/tools/r3d/cards/impostor_sweep.py` | a carved bake's switch rows and crops, per prototype |
| `launcher/tools/r3d/cards/octahedral/compare.py` | crossed against octahedral switch rows, the data beside this page |
| `launcher/tools/r3d/cards/octahedral/orbit.py` | the orbit, in the GPU doc-image stage, from the scene's sources |
| `launcher/tools/render/impostor_figures.py` | the bound figure, the switch chart and tables, the path series, sheet and table |

Turn the far rung off with the render setting [`lod.far`](../Render-Settings.md#lod) to compare a scene without it.
