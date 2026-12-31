# Levels of detail

A baked mesh carries coarser levels of its clusters; the cull picks a level per
cluster group by its error in output pixels, and a blend can soften the switch.

```mermaid
flowchart TB
    subgraph Host["host, at bake"]
        direction LR
        Fit[fitted mesh] --> Levels[levels<br/>clusterlod] --> Bake[outward push,<br/>LLOD records]
        Bake --> Trim[cut finest triangles<br/>no probe sees]
    end
    subgraph Board["board, every frame"]
        direction LR
        Pick[pick<br/>per instance] --> Cull[cull walk<br/>both levels where dithered] --> Split[plain and<br/>blending clusters apart]
        Split --> Transform[transform<br/>morph moves vertices] --> Draw[draw<br/>dither through screen doors]
    end
    Host --> Board
```

| Piece | Where | Runs |
|---|---|---|
| Levels of a mesh | [`lod/levels.py`](../../../launcher/tools/r3d/lod/levels.py), [`lod/clusterlod.cpp`](../../../launcher/tools/r3d/lod/clusterlod.cpp) | host |
| Levels in the baked mesh | [`lod/bake_levels.py`](../../../launcher/tools/r3d/lod/bake_levels.py), [`r3d_lit_mesh.h`](../../../launcher/main/render/r3d_lit_mesh.h), [LLOD](../../assets/formats/LLOD.md) | bake |
| Pick | [`r3d_lod_pick()`](../../../launcher/main/render/lod/r3d_lod.h), from the main view's cull (`raster_t.picks_levels`) | board |
| Blend | [`r3d_lod.h`](../../../launcher/main/render/lod/r3d_lod.h), morph targets in [LMOR](../../assets/formats/LMOR.md) | board |
| Steer to `lod.triangle_budget` | [`r3d_lod_steer_frame()`](../../../launcher/main/render/lod/r3d_lod.h), its state per scene renderer (`raster_t.steer`) | board |
| Tolerance for a budget | [`lod/pick.py`](../../../launcher/tools/r3d/lod/pick.py), [`lod/lod_replay.py`](../../../launcher/tools/r3d/lod/lod_replay.py) | host |

## The levels

Clusters are grouped, simplified with each group's border locked, and split
again until a group no longer simplifies<sup>[[54]](../../Citations.md#karis-2021)</sup>
(meshoptimizer's<sup>[[11]](../../Citations.md#meshoptimizer)</sup> `clusterlod`).

```mermaid
flowchart TB
    Root[tree root] --> Fine[level 0's tree]
    Root --> Runs[coarse clusters,<br/>one run per group]
    Fine -. "cull walks it" .-> Cut[the cut]
    Runs -. "only the cut's groups" .-> Cut
```

| Rule | Why |
|---|---|
| Level 0 is `clusterlod`'s own clusters of the fitted mesh | one tree; a fit starts without levels |
| In a fitted rest and its copy shapes, cut level-0 triangles no free-space probe sees, in no copy of a shape. A cluster that would be empty keeps its largest triangle | the board draws fewer hidden triangles while the cluster tree and level groups keep their references |
| Positions only | a one-colour strip is not simplified alone |
| One hierarchy per sidedness, shared positions locked | the two meet without a crack |
| A triangle on a [picture page](../offline/Flattening.md#pages) joins no group, in clusters of its own, and its corners are locked | its page names it by its corners, so a simplified one would draw plain |
| Coarse vertices pushed outward up to what the simplifier moved them | a coarse level never sits inside the surface it replaces |
| A group that leaves a part uncovered whose half width is over `lost_limit` times its error is charged that half width, sampled from the finer surface ([`lost_surface.h`](../../../launcher/tools/r3d/lod/lost_surface.h)) | a sheet cannot vanish while its error is under a pixel |
| Such a group is simplified again with its costliest pieces held whole | small pieces go before large ones; every other group keeps the simplifier's result |
| Spheres and errors rounded outward into position ticks | ordering holds after rounding ([LLOD](../../assets/formats/LLOD.md)) |
| `[geometry] lod = false` | no levels; level 0 is the baked meshlets |

Coarse clusters fit vertex colours to level-0 colours sampled across their faces.
In the rest, a coarse corner where the surface folds by about a right angle or more gets a colour per side when the
sides differ, most saved error first, from the vertices the cut of unseen triangles leaves free.
Flat shading samples once per face. Both prefer the nearest level-0 surface facing the same way.

## The pick

| Rule | Effect |
|---|---|
| A cluster draws when its error ≤ tolerance < its group's error, each projected at the group's sphere | neighbours in a group switch together: no crack |
| Coarse below `tolerance - hysteresis_px`, fine above `tolerance + hysteresis_px` | a still camera never flickers |
| A copy switches to its far impostor below `tolerance - hysteresis_px` and returns to levels above `tolerance + hysteresis_px`, using error projected at its sphere | the copy keeps its current rung inside the band |
| A group whose radius spans more than `coverage_permille` of the height stays fine | no large coarse patch shimmering under drift |
| A coarse group's finer groups are coarse too; a closing pass fixes float rounding | the cut stays crack-free |
| Each instance every `lod.pick_every` frames, all on a scene's first | the cull walk only reads the bits |

Settings: [`lod.*`](../Render-Settings.md#lod). The rest mesh is one
hierarchy across welded objects. Each copy shape draws its shared mesh levels, then its impostor as the projected error falls;
one whose impostor passes the [switch test](../offline/Impostors.md#the-switch-test) at every measured height, up to the panel's
full height, draws only the impostor.

Each coverage cap along the paths, against the finest level. Blocks popping is
frame-to-frame change beyond the finest level's own; triangles are those submitted.

<!-- generated: lod-coverage sha256=c00f806b82117544844c4f01a5e0640694835f3ce1b4d93ef43b030d5b99d876 -->
| Path | Cap | Blocks popping | Mean difference /255 | Triangles, mean | Triangles, p95 |
|---|---|---|---|---|---|
| Sponza | none | 0.0516% | 0.041 | -6.6% | -6.8% |
| Sponza | 50% | 0.0516% | 0.041 | -6.6% | -6.8% |
| Sponza | 25% | 0.0516% | 0.041 | -6.6% | -6.8% |
| Sponza | 10% | 0.0495% | 0.037 | -5.7% | -6.8% |
| Bistro | none | 0.1663% | 0.155 | -10.7% | -11.5% |
| Bistro | 50% | 0.1268% | 0.104 | -8.6% | -10.6% |
| Bistro | 25% | 0.0952% | 0.062 | -6.6% | -7.6% |
| Bistro | 10% | 0.0437% | 0.028 | -4.6% | -4.5% |
<!-- /generated: lod-coverage -->

```sh
python launcher/tools/r3d/lod/coverage_table.py --script HOST_RENDER.sh \
    --morph sponza.atrium_fitted_full --morph bistro.street_fitted_full \
    --render Sponza "--scene sponza --no-hud --frames 1101 --dt 33" \
    --render Bistro "--scene bistro --no-hud --frames 900 --dt 33" --doc docs/render/frame/Levels-of-Detail.md
```

**Gate:** at the levels a pose picks, no more hidden surface shows and the
sky-through-walls test finds no more holed frames than at the finest level.

## Curves

The same pick schedule and hysteresis apply to [thin curves](../Thin-Curves.md#levels-of-detail).
At the nearest point of a curve's bounding sphere, project the box's diagonal
and each knot's load-time error. Below the threshold the curve drops or the
knot is skipped, respectively.

The flags live with each instance after its group state. Clear flags keep all
curves and knots. The finest draw uses the full curves. The budget counts a
curve segment as its ribbon's two triangles: the pick adds them to the finest,
a skipped knot's segment at its error's bin and the rest at the bin where the
curve drops, and the frame's kept segments to what it drew.

## The budget

One tolerance per frame is also the cut that meets a triangle budget at the
least error<sup>[[110]](../../Citations.md#wimmer-1998)</sup>, refining by
screen-space error<sup>[[111]](../../Citations.md#hoppe-1997)</sup>; the floor
is `lod.tolerance_px`, and a steered floor is at least the first bin's edge.
With `lod.triangle_budget` set, each pick adds a group's `saves` (LLOD) at the
half-octave bin of the least tolerance that turns it coarse, and the
instance's finest triangles once. That is its projected error, or the
tolerance whose coverage cap its radius fits: steered, the cap rises in
proportion to the tolerance.

When a round of picks has seen every instance, the finest less the saves below
each edge is the count there, scaled by what the round drew over what it
predicted, which takes in culling. The steer takes the least edge within
budget, from `lod.tolerance_px` up. It rises at once and falls a bin a round,
and only once the edge two below fits, so a held view settles and a closing
camera does not dip and climb back; with partial redraw, a still view keeps picking until
a round leaves the tolerance where it was.

```mermaid
flowchart LR
    Pick["pick: each group's saves at the bin of<br/>max(error, radius × floor / cap)"] --> Hist["histogram,<br/>one per core"]
    Hist --> Steer["round done:<br/>least edge within budget"]
    Drawn["triangles drawn"] --> Steer
    Steer -->|"next round's tolerance,<br/>cap risen with it"| Pick
```

Errors bin, and the tolerance is kept, in `lod.tolerance_px`'s pixels, so a
picture drawn at another size steers the same. A rise can overshoot by a bin
or more: the round after it still draws some instances at the old cut, and
falling one bin a round brings the tolerance back down. On the host,
`pick.py` finds the tolerance from the same bins and `lod_replay.py` scores
it along a path against the exact one.

```sh
python launcher/tools/r3d/lod/lod_replay.py SCENE.scene.toml --object NAME --out DIR [--budgets N,...] [--segment T0 T1]
```

## The blend

A fine group blends toward its parent's coarse surface as the parent nears its
switch, so the switch itself moves nothing<sup>[[117]](../../Citations.md#hoppe-1996)</sup><sup>[[118]](../../Citations.md#strugar-2009)</sup>.

| Blend | When | Draws during a blend | Flash |
|---|---|---|---|
| Switch | default (`lod.blend = 0`) | one level | none |
| Dither | `lod.blend = 1` | both levels through complementary 4×4 screen doors | none |
| Morph | `lod.blend = 1`, `[geometry] morph = true` | the fine level, moved toward the coarse surface | the LMOR sibling ([`lod/morph.py`](../../../launcher/tools/r3d/lod/morph.py)) |

![Coarse share of what is drawn as one group's error projects across its switches, walking in and out, blended and switched](../../images/render/lod-blend-weight.png)

The weight is whole at the next switch and fades to none `lod.blend_px` past
it. Two more bits per group track it, held by every instance whatever
`lod.blend` is ([`R3D_LOD_STATE_SETS`](../../../launcher/main/render/lod/r3d_lod.h)):

```mermaid
stateDiagram-v2
    direction LR
    Coarse --> Arrived: error past leave, turns fine
    Arrived --> Fine: error past leave + blend_px
    Fine --> Coarse: error under enter
    Arrived --> Coarse: error under enter
    note right of Arrived: weight above none while error is within leave + blend_px
    note right of Fine: weight above none while error is within enter + blend_px
```

![The 4x4 screen door at five points of the ramp past leave: coarse and fine pixels](../../images/render/lod-blend-dither.png)

A camera closing in on a carved relief down the fitted Sponza atrium:
finest, switch, dither and morph, at `lod.tolerance_px = 4`.

![A camera closing in on a carved relief in the fitted Sponza atrium: finest, switch, dither and morph side by side](../../images/render/lod-blend-pop.webp)

![The square where a switch pops most on that approach, before and at the pop, switched, dithered and morphed, each beside its difference from the finest level](../../images/render/lod-blend-pop.png)

| Morph target | Rule |
|---|---|
| Kept vertex | the coarse vertex it became; nearer pairs claim first |
| Removed vertex | the nearest point on the parent's coarse triangles facing its way |
| Colour | the coarse colour where it lands; face-colour meshes blend positions only |
| Shared position | stays put across clusters under different parents, so no crack |

Each path's first 10 s at a quarter of its speed and `lod.tolerance_px = 4`,
against the finest level: the Sponza approach whole, Bistro's street from its
start. The morph rows add morph targets to the locked meshes. A switch is a
frame whose coarse clusters drawn change on the switched path. An event spans
20 frames either side of its switches, merged where they overlap. Its pop is
the largest change of a 64-pixel square beyond the finest level's own within
that span, so a blend scores its fade's largest step. The 4×4
columns average luma over the screen door's tile, where a dither reads as its
blend. Each group's blending bit is set one ramp
([`R3D_LOD_BLEND_LEAD`](../../../launcher/main/render/lod/r3d_lod.h)) before
its weight rises, so a pick spread over frames never starts a blend partway.
Stacked vertices are those whose target's own level was blending too, so the
target sits off its neighbour.

<!-- generated: lod-morph sha256=20a100cb03372a1d16907b7a63ac6b789a60813d138bd6c615728f9d615443cb -->
| Path | Arm | Switch events | Blocks popping | Mean difference /255 | 4×4 | Mean switch pop /255 | 4×4 | Worst switch pop /255 | 4×4 | Vertices blended | Frames stacked | Vertices stacked | Stacked, most px |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Sponza | switches | 3 | 0.0003% | 0.054 | 0.051 | 1.26 | 1.21 | 3.52 | 3.43 | 0.0% | 0.0% | 0.00% | 0.00 |
| Sponza | blend, dither | 3 | 0.0000% | 0.059 | 0.056 | 0.19 | 0.17 | 0.33 | 0.31 | 1.8% | 0.0% | 0.00% | 0.00 |
| Sponza | blend, morph | 3 | 0.0000% | 0.058 | 0.056 | 0.36 | 0.32 | 0.85 | 0.76 | 0.8% | 0.0% | 0.00% | 0.00 |
| Bistro | switches | 8 | 0.0720% | 0.229 | 0.201 | 1.48 | 1.41 | 2.28 | 1.98 | 0.0% | 0.0% | 0.00% | 0.00 |
| Bistro | blend, dither | 8 | 0.0842% | 0.254 | 0.220 | 1.60 | 1.49 | 2.29 | 1.99 | 19.7% | 0.0% | 0.00% | 0.00 |
| Bistro | blend, morph | 8 | 0.0908% | 0.256 | 0.222 | 1.62 | 1.51 | 2.29 | 1.99 | 13.0% | 2.3% | 0.01% | 0.04 |
<!-- /generated: lod-morph -->

On the Sponza approach the blend fades the switch that shows: the worst pop
falls from 3.52 to 0.33 dithered and 0.85 morphed, for a mean difference
0.005 higher. On Bistro's street it does not: its worst switch pops
as much in every arm, and the blend adds to the mean pop and difference. At
the default `lod.tolerance_px = 2` the approach's switches do not show, so the
blend pays where the tolerance is coarser.

```sh
python launcher/tools/r3d/lod/morph_table.py --script HOST_RENDER.sh \
    --morph sponza.atrium_fitted_full --morph bistro.street_fitted_full \
    --render Sponza "--scene sponza --camera lion --no-hud --frames 1240 --dt 8 --set render.lod.tolerance_px=4" \
    --render Bistro "--scene bistro --no-hud --frames 1240 --dt 8 --set render.lod.tolerance_px=4" \
    --doc docs/render/frame/Levels-of-Detail.md
```
