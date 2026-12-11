# Bake Method

How a bake's light is computed and how a bake is scored against its source:
local occlusion, bounced light, and the fidelity numbers. Measured results are
[Bake-Quality.md](Bake-Quality.md); the settings are in [Scene-Files.md](../scene/Scene-Files.md).

Every baked point, a smooth vertex or a flat face sample, gets its colour the
same way:

```mermaid
flowchart LR
    Sun["sun, point, spot: one shadow ray each"] --> Sum
    Sky["sky: share of fixed rays that escape"] --> Sum
    Ambient["ambient light"] --> AO1["times f"] --> Sum
    Bounce["bounced light: R paths, up to K bounces"] --> AO2["times f, when ao.indirect"] --> Sum
    Sum["sum the light"] --> Albedo["times the albedo"] --> Tone["tone map"] --> Encode["gamma 2.2, 8 bits"]
```

The sun, point and spot lights are point sources, so they cast hard shadows. The sky, occlusion and
bounce rays each take the first $R$ of one fixed list of directions, $R$ their
own setting, laid out in each point's tangent frame. The list is
cosine-weighted, so it is even on the disc seen from above, for any $R$.

![The first 8, 32 and 128 fixed directions seen from above](../../images/render/bake-directions.png)

A bake keeps this frame fixed, so equal surroundings give equal light. A
reference render turns each point's frame about its normal by its own angle,
hashed from the point's coordinates<sup>[[142]](../../Citations.md#steele-2014)</sup>.
With one fixed frame, neighbouring pixels on a flat surface trace the same rays
and share one error, which shows as straight-edged light and dark patches. Turned
frames leave grain instead, which the fit recipe's
[`denoise`](../scene/Scene-Files.md#fitposes) removes.

## Point and spot lights

A [point or spot light](../scene/Scene-Files.md#light) sits at its object's
position $p$. A baked point casts one shadow ray from its ray origin $o$ toward
the light; only a hit nearer than the light, at distance $`d = \lVert p - o \rVert`$,
shadows it. With $`\hat l = (p - o)/d`$, colour $c$, intensity $I$ and range $r$:

```math
E = c\,I\,\max(0,\ \hat n\cdot\hat l)\,V\,
\frac{\mathrm{clamp}\bigl(1-(d/r)^4\bigr)^2}{\max(d,\ \varepsilon)^2}\,S
```

| Term | Meaning |
|---|---|
| $V$ | 1 if the shadow ray reaches the light, else 0 |
| the window | Karis's range window<sup>[[148]](../../Citations.md#karis-2013)</sup>: most of the range keeps its light, which reaches 0 smoothly at $r$ |
| $\varepsilon$ | the bake's `ray_offset`, a floor on the distance; Karis adds 1 to $d^2$ instead, which depends on the scene's unit |
| $S$ | 1 for a point light; for a spot, the cone below |

A spot with axis $`\hat a`$ and half-angles $`\theta_i < \theta_o`$ takes glTF's
smooth cone edge<sup>[[147]](../../Citations.md#khr-lights-punctual)</sup>:

```math
S = \mathrm{clamp}\!\left(\frac{-\hat a\cdot\hat l - \cos\theta_o}{\cos\theta_i - \cos\theta_o}\right)^{2}
```

$E$ is in the sun's unit: leaving out the window, the cone and $\varepsilon$, a
point light of intensity $I$ at distance $d$ lights like a sun of intensity
$I/d^2$. A point past the range, outside the cone or facing away traces no ray.

## Local-occlusion implementation

The [`ao` setting](../scene/Scene-Files.md#bake-ao) darkens a point that has geometry
close around it: a distance-limited obscurance<sup>[[14]](../../Citations.md#zhukov-1998)</sup>.
The point casts $R$ rays. A ray that hits a surface at distance $`t_i`$ within
the reach $D$ counts $`w_i = 1 - t_i/D`$; any other ray counts nothing.

![A floor point beside a wall, its rays coloured by their hit weight](../../images/render/bake-ao-rays.png)

With strength $s$ the factor is

```math
f(x) = 1 - \frac{s}{R} \sum_{i=1}^{R} w_i
```

![A hit's weight against its distance, and f along the floor for three reaches; the dashed line marks the point shown above](../../images/render/bake-ao-falloff.png)

A point farther than $D$ from everything keeps $f = 1$. A double-sided surface
has no side it is meant to be seen from, so it takes the larger $f$ of its two
sides. In the demo scene the factor darkens the foot of every wall and column:

![The occlusion factor beside the reference](../../images/render/gpu/bake-ao-map.png)

## Bounced-light implementation

The [bake recipe](../scene/Scene-Files.md#bake-indirect) adds diffuse bounce light to
the same vertex or face colours as direct light. The renderer reads one colour,
so frame cost and mesh size do not change; only the bake takes longer.

The bake exports the full-detail source mesh, its textures at full resolution,
and the scene's baked sun, point, spot and sky lights to Mitsuba<sup>[[15]](../../Citations.md#mitsuba3)</sup> once.
A point or spot light becomes Mitsuba's own point or spot emitter of the same
intensity. Mitsuba's lights differ from the direct term in two places; only
the bounced light uses them:

| Where | Direct light | Mitsuba's light |
|---|---|---|
| past `range` | 0 | still inverse square |
| a spot's edge, between the two angles | the squared ramp in cosine above | a linear ramp in angle |

Each ray from a point is a path<sup>[[16]](../../Citations.md#kajiya-1986)</sup>: Mitsuba
follows it for up to $K$ bounces, with a shadow ray toward the lights at every
hit. What comes back holds the hit's own shadow, albedo and further bounces.

![A floor point's rays, each coloured by the light its path gathers off the sunlit wall](../../images/render/bake-bounce-rays.png)

The mean of the $R$ rays is the bounced light (irradiance over $\pi$). It adds
to the direct light before the albedo, as in the diagram above:

```math
E_{\mathrm{ind}}(x) = \frac{1}{R} \sum_{i=1}^{R} L_i(x),
\qquad
L(x) = a(x)\,\bigl(E_{\mathrm{direct}}(x) + E_{\mathrm{ind}}(x)\bigr)
```

A ray that escapes adds nothing, because the sky light already counts the sky.
Each bounce adds less than the one before, since every albedo is below 1: pick
$K$ where the next bounce is negligible beside the direct light.

The paths' noise falls as $1/\sqrt{R}$.

Only static meshes are baked. A skinned mesh takes its sky and bounce light
at run time from baked probes ([Light Probes](../frame/Light-Probes.md)).

![The light each of three bounces adds along the floor, and the relative error against the ray count](../../images/render/bake-bounce-sweep.png)

| Rule | Why |
|---|---|
| Same first directions per point in a bake, a hashed turn per point in a reference; fixed path seed | The same tree and the same partition of points give the same bytes |
| One gather for the vertex copies a crease splits | Bounced light changes slowly; copies that differ only in it would stop merging |
| A double-sided surface is lit on both sides and keeps the brighter | A card in the sun takes its sunlit side, a curtain in shade its open side |
| A ray reaching a one-sided triangle from behind finds no light | Light does not pass through shells |

The [indirect look](../scene/Scene-Files.md#indirect) controls bounced intensity and
bounce reflectance. The cost is $R$ paths of up to $K+1$ segments per baked point.

The light's resolution is the baked mesh's vertex or face spacing: bounce detail
smaller than a triangle is lost, and a coloured surface tints only the triangles
it reaches. Where bounce light changes the picture is measured in
[Bake-Quality.md](Bake-Quality.md#indirect-light).

## Fidelity against a reference

With `geometry.alpha_mask`, the reference keeps the full source and alpha-tests
each hit at its interpolated UV. Primary, shadow and bounce rays pass through
alpha below `keep_alpha`; the importer's triangle drop applies to drawn geometry.

How close is a bake to the ground truth, and where is it off? The reference
renderer lights the full source mesh per pixel, with the scene's own lights,
shadows and tone map, at the device render size and supersampled, for the
poses of the scene's camera path. A host render of any bake is scored against
it. The fit's start beside the fitted bake at two poses, each with its ΔE
heatmap on one colour scale:

![Reference, full, fitted full, and each bake's error heatmap on one scale](../../images/render/bake-fidelity-full-sheet.png)

Each number catches a different kind of error. A test picture under three
changes, scored by the same code:

![A test picture made brighter, blurred and blocky, each with its heatmap and seven scores](../../images/render/bake-scores.png)

| Number | Meaning | Catches |
|---|---|---|
| Mean ΔE76 | CIE76 colour difference per pixel, averaged per frame, then over the frames; about 2 is just visible, 20 a clearly different colour | An overall shift, such as a brighter bake |
| p95 ΔE76 | The 95th percentile of the pixels' ΔE in each frame, averaged over the frames: how bad the worst places are | Errors packed into few pixels, such as a blurred shadow |
| Blurred ΔE76 | Mean colour difference after blurring both images with Gaussian σ = 6 render pixels | Broad colour shifts with less weight on small misalignments |
| Mean FLIP | Average LDR-FLIP error at flip-evaluator's default 67 pixels per degree | Visible colour and feature differences |
| Luma SSIM | Structural similarity of luma, 1 for identical | Lost shape and contrast, such as blocky colour |
| Edge ΔE76 | Mean ΔE at a sharp luma step of the reference | Silhouette and shadow-boundary errors |
| Interior ΔE76 | Mean ΔE over the remaining pixels | Colour errors across surfaces |

Heatmaps go from black (a match) through red (about 20) to yellow (50 or
more). The commands that make the sheets are in
[`launcher/tools/r3d/README.md`](../../../launcher/tools/r3d/README.md#fidelity-reference);
a scene's scores live beside its own tools.

The ceiling for a flat bake is the smooth bake's own error. Smooth, one colour
per vertex, is not exact either, and flat adds the colour gradient across each
triangle, which no face sampling brings back.

### The scores, exactly

ΔE76 is the straight-line distance between a render pixel and the reference
pixel in CIELAB<sup>[[4]](../../Citations.md#iso-11664-4)</sup>. The steps from an 8-bit pixel,
with their constants in `colour_maths.py`, which both the scoring and the fit's
loss read:

| Step | This tree | Standard |
|---|---|---|
| Decode | $(c/255)^{2.2}$ | The piecewise sRGB curve<sup>[[10]](../../Citations.md#iec-61966-2-1)</sup> |
| To XYZ | Linear sRGB primaries<sup>[[10]](../../Citations.md#iec-61966-2-1)</sup> | Same |
| To CIELAB | Relative to the D65 white $(0.95047, 1, 1.08883)$ | Same |
| Distance | $`\Delta E_{76} = \lVert \mathrm{Lab}(R_p) - \mathrm{Lab}(T_p) \rVert`$ for render $R$, reference $T$ | Same |

Each frame's mean and p95 are averaged over the frames.
Luma SSIM uses the Wang et al. 2004 index<sup>[[9]](../../Citations.md#wang-2004)</sup>
on encoded Rec.709 luma with channels in [0, 1]. It uses scikit-image's
default 7×7 uniform window. The paper uses an 11×11 Gaussian window.

The edge pixels, magenta in the score figure, are those within one pixel of a
step in the reference's luma steeper than 0.06 a pixel. Edge ΔE averages over
them and interior ΔE over the rest.

Appearance fitting, its objective, and its budget and cost choices are
in [Appearance-Fit.md](Appearance-Fit.md).
