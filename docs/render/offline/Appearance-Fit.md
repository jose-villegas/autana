# Appearance Fit

A fit remakes a baked mesh so it looks like the full-detail source from probe
views across the scene. It is appearance-driven simplification<sup>[[1]](../../Citations.md#hasselgren-2021)</sup>:
it starts from the renderer's bake at its budget and moves welded positions and
colours against reference renders, keeping the triangles. The budget and the
frame cost hold.

Use it for a mesh seen from known views when the simplifier's colours or
silhouettes visibly drift from the source. It needs a CUDA GPU and minutes per
mesh, and costs nothing at run time. A renderer asks for one with a `fit` table
([Scene-Files.md](../scene/Scene-Files.md#fit)); [`fitted_variant.py` remakes the mesh](../../../launcher/tools/r3d/README.md#appearance-fit)
in its GPU environment. The variant sets the triangle budget. The `fit` table
sets reference rendering, path scoring and optimisation.
Measured results are in
[Bake-Quality.md](Bake-Quality.md#appearance-fit).

![Simplifier against the reference](../../images/render/appearance-lite-reference.png)
![Fitted mesh against the reference](../../images/render/appearance-chosen-heat.png)
![Simplifier and fitted mesh, largest differences](../../images/render/appearance-lite-fitted-reference.crops.png)

| Key | Symbol | What it does |
|---|---|---|
| `fit.poses.samples` | | reference rays per pixel side |
| `fit.poses.denoise` | | Open Image Denoise on each reference render |
| `fit.score.every_ms` | | spacing of held-out path samples, starting at this time |
| `fit.score.size` | | resolution of the held-out path references |
| `fit.optimise.steps` | $`K`$ | optimiser steps |
| `fit.optimise.batch` | $`\lvert B\rvert`$ | training poses drawn each step |
| `fit.optimise.laplacian` | $`\lambda`$ | how strongly the mesh keeps its starting shape: higher holds local detail in place, lower lets it move to match colour |
| `fit.optimise.normal_weight` | $`\lambda_n`$ | how strongly fitted normals must match the source's where both cover a pixel, so geometry agrees from every view |
| `fit.optimise.surface_weight` | $`w`$ | how strongly the fit stays on the source surface |
| `fit.optimise.surface_margin` | $`\epsilon`$ | how far from the source face's plane, in local edge lengths, a sample may sit before the surface penalty starts |

## Stages

The renderer's [`visibility`](../scene/Scene-Files.md#visibility-camera_region)
selects source triangles. When enabled for a probe fit, it uses the scene's
`camera_region`. The region source keeps backing surfaces that simplification
and fitting would expose.

The start uses quadric edge collapse<sup>[[12]](../../Citations.md#garland-1997)</sup>
with baked colours as appearance attributes<sup>[[13]](../../Citations.md#hoppe-1999)</sup>.

The importer prepares the fit's start using [shared shape error](Mesh-Import.md#shared-shape-error).

```mermaid
flowchart LR
    V["Select source geometry"] --> S["Allocate at<br/>shared shape error"]
    S --> F["Fit to training probes"]
    F --> J["Split seams, snap back,<br/>and split again"]
    J --> G["Check closure and<br/>copy coverage"]
    H["Held-out probe references"] --> G
    G --> W["Write fitted mesh"]
    W --> M["Score held-out path"]
```

Training probe views count the pixels each fitted triangle shows. The fit
keeps every start triangle, including triangles the probes miss.

## Alpha and cards

References use [per-hit alpha testing](Bake-Method.md#fidelity-against-a-reference).
The depth and copy G-buffers preserve source triangle and carved flags.
Probe fits add independent, finer-spaced geometry views to front and depth
losses, so close copies constrain rest movement without colour references.

Source triangles replaced by cards stay in the light bake and are hidden
from camera references and the fit. MASK1 card copies are excluded
from the fit's copy draw and copy-coverage gate.

Training cycles through object-space LOD cuts. Copies keep their geometry
and share fitted colours by mesh, colour set and stored row. Curves keep
their baked colours in every cut.

The fitted candidate carries baked colours, with no texture alpha to test.
The importer's `alpha_mask` triangle drop applies to its drawn geometry.

## Poses

`fit.score` samples the first camera with a path every `every_ms`, excluding
time zero. `size = [width, height]` sets the reference resolution.

## Probes and closure

Fits require [`geometry.probes`](Mesh-Import.md#probes). An independent set of probe faces supplies the closure and copy-coverage gates.

The start leaves room for the fit's seam splits inside its
[`triangles` and `ceiling`](Mesh-Import.md#variants-triangles): its
[split reserve](Mesh-Import.md#split-reserve) counts against both.

The camera path supplies a separate dE76 score. Its held-out views are
traced on demand in a cache keyed by their poses and render recipe. The
locked reference archive holds the training and closure probe faces.

Triangles absent from the probe views may still face a camera those views miss.
A border point within the seam tolerance that the hold rule refuses stays at its start.

A hole pixel shows no fitted surface where the reference differs from the clear
colour by more than `HOLE_DE`. The closure gate rejects held-out hole growth of
more than `CLOSURE_GROWTH` of the held-out pixels beyond the start's holes.

## Cost model

The cost model predicts pose time $`\hat t_v`$ from a non-negative least-squares
fit<sup>[[6]](../../Citations.md#lawson-1974)</sup> to board frame times: a constant; clusters in view $`N_{s,v}`$; drawn
triangles $`D_v`$; their screen rows $`\rho_t`$; pixels covered before the depth
test $`\alpha_t`$; and clusters in view $`N_{c,v}`$:

```math
\hat{t}_v = w_0 + w_s\,N_{s,v} + w_d\,|D_v| + w_\rho \sum_{t \in D_v} \rho_t + w_\alpha \sum_{t \in D_v} \alpha_t + w_c\,N_{c,v}
```

`cost_model.py` fits and applies the weights, retaining them and their source
frames beside the model. The cost term $`\mathcal{E}_c`$ of [the loss](#the-loss)
trades appearance for predicted time at the start’s triangle count. Generated
tables and findings live in the scene tools README.

## The loss

The fit draws welded positions $`P`$ and vertex colours $`C`$ with a
differentiable rasterizer $`\mathcal{R}`$, nvdiffrast<sup>[[2]](../../Citations.md#laine-2020)</sup>, over a random batch $`B`$ of training
poses. $`\Omega`$ is the frame pixels, $`P^0`$ the start positions, $`N(i)`$
the positions sharing an edge with $`i`$, $`\bar e`$ the start mean edge
length, $`e_i`$ each vertex's mean start edge length capped at $`\bar e`$,
$`\hat n`$ the fitted normal, $`n^{\rm ref}`$ the reference normal, and
$`\hat t_v`$ the predicted frame time for pose $`v`$. It minimises:

```math
\min_{P,\,C}\; \mathcal{E}_{\Delta E}(P, C)
+ \lambda\,\mathcal{E}_{\mathcal{L}}(P)
+ \lambda_n\,\mathcal{E}_n(P)
+ \kappa\,\mathcal{E}_c(P)
+ w\,\mathcal{E}_s(P)
```

$`\lambda`$, $`\lambda_n`$ and $`w`$ are the scene keys above; $`\kappa`$ is the
cost weight, set by `fitted_variant.py sweep --cost-weights`.

| Term | Measures |
|---|---|
| $`\mathcal{E}_{\Delta E}`$ | mean $`\Delta E_{76}`$, the CIE 1976 $`\Delta E^*_{ab}`$<sup>[[4]](../../Citations.md#iso-11664-4)</sup>, between $`\mathcal{R}_v(P, C)_p`$ and reference $`T_{v,p}`$ over $`B`$ and $`\Omega`$ |
| $`\mathcal{E}_{\mathcal{L}}`$ | mean squared, edge-length-normalised change in the uniform Laplacian<sup>[[5]](../../Citations.md#sorkine-2005)</sup> |
| $`\mathcal{E}_n`$ | mean L1 normal difference over jointly covered pixels $`\Omega_v^{\cap}`$ |
| $`\mathcal{E}_c`$ | mean predicted frame time $`\hat t_v(P)`$ over $`B`$ |
| $`\mathcal{E}_s`$ | distance from the source surface beyond a margin ([Surface](#surface)) |

```math
\mathcal{L}(P)_i = P_i - \frac{1}{|N(i)|}\sum_{j \in N(i)} P_j
```

```math
\mathcal{E}_{\Delta E}(P, C) =
\frac{1}{|B|}\sum_{v \in B}\frac{1}{|\Omega|}\sum_{p \in \Omega}
\Delta E_{76}\!\left(\mathcal{R}_v(P, C)_p,\; T_{v,p}\right)
```

```math
\mathcal{E}_{\mathcal{L}}(P) =
\frac{1}{|V|}\sum_{i \in V}
\left\lVert \frac{\mathcal{L}(P)_i - \mathcal{L}(P^0)_i}{e_i} \right\rVert^2
```

```math
\mathcal{E}_n(P) =
\frac{1}{|B|}\sum_{v \in B}\frac{1}{|\Omega_v^{\cap}|}
\sum_{p \in \Omega_v^{\cap}}
\left\lVert \hat n_v(P)_p - n^{\rm ref}_{v,p} \right\rVert_1
\qquad
\mathcal{E}_c(P) = \frac{1}{|B|}\sum_{v \in B}\hat t_v(P)
```

Adam<sup>[[3]](../../Citations.md#kingma-2015)</sup> takes the steps, both learning rates decay as
$`\eta_k = \eta_0 \cdot 0.1^{k/K}`$ over $K$ steps. After each, colours are
clamped to $[0, 1]$ and every free point is held within `MOVE_REACH` of its
shortest start edge from its start (a seam-held point follows its target): the
fit refines the start in place, and a corner cannot slide across its own face.
It is also held within `MOVE_PIXELS` drawn pixels
([`fit/reach.py`](../../../launcher/tools/r3d/fit/reach.py)) at the nearest any
of the fit's views comes to its triangles, so a cornice whose edges are metres
long keeps its shape too. A border point snaps onto a neighbour within the same
limit. The stored mesh is measured against its start, and one past the limit
fails the bake.
Where nothing is drawn the renderer shows the scene's clear colour, as the
device and reference do.

The fitted colours are a bake in their own right, so the fitted mesh enters the
import at its writer and is not lit again. A fit is judged on held-out poses by
the same scores and sheets as any other bake.

### Surface

The surface term anchors fixed barycentric samples of the fitted triangles to
area-weighted samples of the alpha-masked source used for the reference renders.
A seeded RNG fixes both sample sets; CPU nearest-neighbour queries refresh the
source correspondences at `SURFACE_QUERY_EVERY` steps. Sampling counts and the
small distance-pull weight live beside it in `appearance_simplify.py`.

For a fitted sample $`x`$, its nearest source sample $`c`$ and that source
face's normal $`n`$, write $`d=(x-c)/e_x`$, where $`e_x`$ is the mean $`e_i`$ over the corners
of the triangle holding $`x`$. The surface contribution is
$`w\,\mathrm{mean}(\max(0,|n\cdot d|-\epsilon)^2+t\lVert d\rVert^2)`$,
where $`w`$ is `surface_weight`, $`\epsilon`$ is `surface_margin`, and $`t`$
is `SURFACE_TANGENTIAL_WEIGHT`. Both distances are measured in $`e_x`$.
The plane envelope is zero inside the margin; the small pull remains active there.

### Seams

A start border point within `SEAM_MARGIN` × its capped local start edge scale
of another part's triangle is moved onto that triangle. It then follows the
triangle at fixed start barycentrics. Nearest contacts win, and a held point
never anchors another hold.

A point stays free if a source hit lies inside the sweep of any of its start
edges. Each sweep ray is trimmed at both ends by `SEAM_SWEEP_CLEARANCE` × the
snapping point's capped local start edge scale to allow endpoint contact.

A hold ties points, not edges. A border edge between two held points stays
straight while the triangles under it bend, so sky can open along it. A held
point can also land on a triangle edge without sharing it: a T-junction, which
the rasterizer can leave a pixel open along. Splitting closes these cracks
before snap-back checks for holes.

### After the fit

1. Split T-junctions in the fitted mesh. Edges split through existing points
   within `T_JUNCTION_DISTANCE` where the split avoids slivers.
2. In each probe view, snap back only around connected sky regions that share
   no pixels with the start's sky. Each round tries the rim points and
   the points of start triangles seen through each hole. The rim widens each
   round up to `SNAP_BACK_ROUNDS`.
3. Split the original fit triangles at the restored positions. Each split
   pass fails if it adds more triangles than it starts with.

Each hole's restore stays only if its probe view's see-through count holds or
falls. A source hit counts when the fit misses or lies beyond `BEHIND` times
the source depth, after a square binary opening of width `OPENING`.

The fitted bundle must fit both the drawn and stored triangle limits.
When the seam splits overrun the split reserve, the fit names `SPLIT_RATE`.

The fit log reports points moved back, holes left, restores kept and reverted,
and triangles added across both splits. Remaining probe holes are informational.
The held-out dE76 score and closure gate use the final split mesh.

### Normals

Colour alone permits geometry that matches one view but differs from another.
The reference and fit turn normals toward the eye, and the normal term needs a
second drawing per view. The error reported beside $`\Delta E`$ is the mean
normal angle:

```math
\theta = \frac{1}{|\Omega^{\cap}|}\sum_{p \in \Omega^{\cap}} \arccos\!\left(\hat{n}_p \cdot n^{\mathrm{ref}}_p\right)
```

A vertex normal is the area-weighted sum of its faces' normals. A two-sided
sheet built from pairs of opposite triangles would sum to zero, which has no
direction. So each pair counts once, wound to agree with its neighbours
across shared edges, starting from the one-sided triangles.

A sum shorter than `NORMAL_FLOOR` of the mean triangle cross product is divided by that
floor instead of its length, and an interpolated pixel normal shorter than
`NORMAL_FLOOR` likewise: both bound the gradient where a normal has no
direction. The fit logs how many pairs it counted, how many could not agree
with every neighbour, and how many positions sit under the floor.

### What is reported

Colour history, `loss.txt` and the printed mean ΔE76 exclude the surface,
normal, Laplacian and cost penalties. The surface loss is reported beside
drift. The generated normal-angle
heatmaps and sweep findings live in the scene tools README.

## The colours stage

The fit moves points and colours together, and it draws no texture. Once the levels and the texture are baked,
both are fixed, so the best colours are a linear solve: vertex baking by least squares<sup>[[164]](../../Citations.md#kavan-2011)</sup>
against the fit's own training views ([`colours/`](../../../launcher/tools/r3d/colours/colours_stage.py)).

A pixel $`p`$ shows one triangle, with barycentrics $`w_{p,i}`$ of its colour rows $`C_i`$ and the texture's factor
$`x_p`$, its texel over `ONE`, or 1 where it draws plain. Both sides are display values, per channel:

```math
\min_{C}\; \sum_{p} \frac{\max(0,\, n_p \cdot N_p)}{r_p + r_0} \left(x_p \sum_i w_{p,i}\,C_i - T_p\right)^2
+ \mu \sum_i \left(C_i - C^0_i\right)^2
```

| Term | Is |
|---|---|
| $`T_p`$ | the reference's pixel; a pixel showing a back face reads the back colours |
| $`n_p`$, $`N_p`$ | the triangle's normal and the reference's, zero at its sky: a triangle takes no colour from a surface it does not stand for |
| $`r_p`$ | the pixel's error with the last round's colours, and $`r_0`$ is `ERROR_FLOOR`: pixels where the mesh shows another surface than the reference count for little |
| $`C^0`$, $`\mu`$ | the fitted colours, counted as `PRIOR_PIXELS` exact pixels of a row: rows few pixels see keep them |

Every level is solved over the same views. Clusters share no rows, so `covering_cuts` draws the surface once per
round of coarsening, and a cluster's pixels count in the first cut that draws it. A copied
shape's rows are solved once per colour set, over every copy that draws the set. Masked copies keep their colours, since the references leave out what they replace.

Curves are drawn in front of what they hide and keep their colours. Points, triangles, UVs, textures and copies keep
their bytes.

The board's textured span differs from this sum in three ways the solve leaves out:

| Board | Solve |
|---|---|
| light in 32 dithered levels | the exact light |
| the hue of the triangle's tint group, at most 16 a material | each row's own hue |
| from `far_level` on, the corners' mean without the pattern | the pattern at every level |

## A flat fit

A renderer with both `shading = { flat = ... }` and a `fit` table is fitted
flat: its start is a flat bake of its variant, and $`C`$ holds one colour per triangle
instead of one per vertex. The positions are fitted as before, so a face's
edges move to where one colour reads best, along a shading change. Each pixel
takes its triangle's colour:

```math
\mathcal{R}_v(P, C)_p = C_{\tau_v(p)}
\qquad \tau_v(p) = \text{the triangle pixel } p \text{ shows in pose } v
```

A pixel inside a face does not depend on $`P`$, so the position gradient comes
only from the edges. The fit draws every triangle with three vertices of its
own, so every edge, not only a silhouette, is antialiased and passes a
gradient to the positions on both sides; those vertices still read one welded
position each, so faces cannot part. The warm start and the writer keep each
colour with its triangle, and the device draws the result as any flat
mesh, at a flat mesh's cost.

```mermaid
flowchart LR
    B[flat bake<br/>a colour per face] --> F[fit positions and<br/>face colours]
    F --> E[edges antialiased<br/>gradient to positions]
    E --> F
    F --> W[write_lit_mesh<br/>face colours]
```

## Against the paper

The fit keeps the paper's<sup>[[1]](../../Citations.md#hasselgren-2021)</sup> method: a decimated start with
fixed triangles, a differentiable rasterizer<sup>[[2]](../../Citations.md#laine-2020)</sup>, Adam<sup>[[3]](../../Citations.md#kingma-2015)</sup>,
a uniform-Laplacian drift term relative to the start,
and a learning rate decaying geometrically. It changes the rest:

| | Paper<sup>[[1]](../../Citations.md#hasselgren-2021)</sup> | This fit |
|---|---|---|
| Fitted | positions, textures, normal maps, material parameters | welded positions and vertex or face colours, which are the lighting bake |
| Forward model | deferred physically based shading | the device's Gouraud or flat colours, no shading |
| Image term | L1 on log-tonemapped sRGB | mean CIE 1976 $`\Delta E^*_{ab}`$<sup>[[4]](../../Citations.md#iso-11664-4)</sup> |
| Position step | plain Adam on positions<sup>[[3]](../../Citations.md#kingma-2015)</sup> | Adam on an offset scaled per vertex by its capped local start scale, so small parts step in proportion to their size, within `MOVE_REACH` of its shortest start edge from the start |
| Laplacian weight | decays during the fit | constant $`\lambda`$; each vertex's drift uses its own mean start edge length, capped at the start's mean edge length |
| Further terms | none | a point-to-plane band, of half-width `surface_margin`, from the fit to the source surface and a small tangential pull, both in the mean of that capped scale over each sample's triangle; $`\mathcal{E}_n`$ against reference normals; $`\mathcal{E}_c`$, predicted frame time<sup>[[6]](../../Citations.md#lawson-1974)</sup> |
| Triangle budget | set by the start | set by the variant's `triangles`; seam splits stay within it |

A global unit gives small parts a fraction of the hold, so the image term
stretches them; local edge scales keep the hold even<sup>[[78]](../../Citations.md#desbrun-1999)</sup>.
Adam's step length does not depend on gradient size, so the position offset is scaled by the same local scale.
The same holds for a point the colour views rarely see: each sporadic gradient moves it a full step, and the
weak terms that hold it barely pull back, so without the reach it can drift many edge lengths off the source.

Section 5.3 of the paper has no distance-to-reference term<sup>[[1]](../../Citations.md#hasselgren-2021)</sup>.
Here the start is already a decimation of the reference surface, so the fit can
be held to that surface: the relative Laplacian alone is blind to smooth
drift, which the band limits.
