# Thin curves

Thin connected parts such as poles and cables can leave the triangle start and
fit and be drawn as lit curves. Edge collapse loses small cross-sections
(Garland and Heckbert 1997, Fig. 3 [[12]](../Citations.md#garland-1997)), so a
fit drops or smears them. The import setting
[`geometry.curves`](offline/Mesh-Import.md#curves) turns this on; the curves are
stored in [LCRV](../assets/formats/LCRV.md) beside the mesh.

## What is taken

![a small scene orbiting: the posts and the hanging cable are curves, the rail lying on the block stays mesh](../images/render/curves-detection.gif)

A part is a curve when it is long, slender and narrow across its own
centreline, measured against the side of a start triangle at the object's
budget. Shape is all the rule reads: no names. A part resting on a surface
stays in the mesh, and so does the material that
[`geometry.thin`](offline/Mesh-Import.md#thin) thins.

| Stage | Behaviour |
|---|---|
| Source | Detect connected parts by budget side, length, slenderness and width across their own centreline, so a sagging cable counts as thin as a taut one. A part with half its vertices within half its width of any other triangle, thin ones included, rests on a surface and stays in the mesh |
| Start | Exclude their triangles; fit and light radius-bearing polylines against the full source, each knot over the stretch it draws, from the ring directions not facing nearby geometry |
| Fit | Exclude thin surface samples; draw frozen six-sided tubes with copies and include them in the coverage gate |

## How they draw

![four pictures drawn by the curve draw: a near ribbon, a far one fading, an end-on pole as a square, a far one over a wall and behind a pillar](../images/render/curves-ribbon.png)

| Stage | Behaviour |
|---|---|
| Switch | The `curves` render setting enables drawing and depth fit for curves. It defaults to off |
| Cull | Skip each run of neighbouring curves whose shared box is out of view, for the LOD pick too unless a triangle budget is set. Test each remaining curve box once, against the planes its run crosses, and use its bounds for depth fit. A kept curve records its box's screen reach, from the box in lens space after Arvo<sup>[[165]](../Citations.md#arvo-1990-aabb)</sup>, and its nearest depth. The cores share the largest curve set when it dominates the frame and holds at least four runs, a floor chosen because Sponza's 18 curves cull faster on their owner alone |
| Setup | After the mesh, each band tests each curve reaching its rows against drawn depth over that reach, as the cluster draw tests a cluster's box (Greene, Kass and Miller<sup>[[112]](../Citations.md#greene-1993)</sup>). A hidden curve projects no knot, except under `--view curve-lod`. The band projects the rest and prepares their ribbons in its own scratch, so a curve crossing the band edge is set up by both. Clipped polygons use overflow corners. The [band cap](../../launcher/main/render/curve/r3d_curve.h) bounds setup, and the two bands' scratch at the cap is about 110 KB of app heap |
| Setup, other view | A list drawn through another view than its cull's has no reach there, so each band sets up every curve |
| Draw | Each band fills its ribbons, opaque first, skipping those whose whole box is behind drawn depth. Each curve's reach and segment count help balance the bands. Interior quads walk rows with two edge steppers and write one span per row |
| Line | A segment at most one pixel wide at both ends and taller than wide on screen draws as a one-pixel line: setup clips it to the picture and keeps its two ends, skipping corners and the clip polygon; the fill draws one pixel a row, the coverage scaled by length over height so it carries the ink of the ribbon it replaces. A shallow one stays a ribbon, which measured faster |
| Width | Draw at least one picture pixel; an end-on segment draws one square, as wide as its wider end |
| Coverage | Subpixel ribbons fade by true width / drawn width, depth-tested, mixing over what is behind; they write depth only over empty depth, mixed with the clear colour, so upscaling shows them. Solid ribbons write depth |

Each band runs its curves through these tests, in this order:

```mermaid
flowchart LR
    Rows["curve's reach misses the band's rows?"] -- no --> Cols["misses its columns?"]
    Cols -- no --> Depth["drawn depth hides the reach?"]
    Depth -- no --> Setup["project knots, prepare ribbons"]
    Setup --> Fill["fill, opaque first"]
    Rows -- yes --> Skip["skip"]
    Cols -- yes --> Skip
    Depth -- yes --> Skip
```

The minimum width and coverage fade follow Persson's wire antialiasing
[[156]](../Citations.md#persson-2012); the line steps down its rows as
Bresenham's does [[30]](../Citations.md#bresenham-1965). Curve positions and radii share the
mesh's position units and placed lens. Where the draw sits in the frame is in
[Mesh-Rendering.md](Mesh-Rendering.md#one-frame).

## Levels of detail

![The curve LOD view of the cable stress scenes. The cables are cyan, and distant ribbons show a lower kept share](../images/render/curves-lod.png)

At load, Douglas and Peucker's farthest-point split [[141]](../Citations.md#douglas-1973)
assigns each knot a chord error in mesh ticks. Error includes the radius
difference at the closest point on the chord.

The split's error is capped by its parent's error, following the Binary Line
Generalisation tree [[157]](../Citations.md#oosterom-1990). The endpoints stay
and a cut at any tolerance keeps the splits it depends on.

The [LOD pick](frame/Levels-of-Detail.md#curves) drops small curves and records
which knots to skip. Setup joins consecutive kept knots and merges subpixel
stretches. `--view curve-lod` colours the ribbons cyan when all knots are kept
and blends toward orange as the kept share falls; a curve that drawn depth hides
is drawn over everything in magenta.

The ribbon and detection figures are made by
[`thin_figures.py`](../../launcher/tools/r3d/curves/thin_figures.py): the
pictures by the curve draw itself through a probe, the scene's colours by the
detector.
