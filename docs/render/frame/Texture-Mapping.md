# Texture mapping

How the span fill draws a textured triangle: which texel each pixel takes,
from which mip level, and how bright. The texture's bytes are
[LTEX](../../assets/formats/LTEX.md); a mesh names its textures and u, v
through its [LUVS](../../assets/formats/LUVS.md) entry. The fill is
[`r3d_span_textured.c`](../../../launcher/main/render/texture/r3d_span_textured.c);
its texture type is
[`r3d_texture.h`](../../../launcher/main/render/texture/r3d_texture.h).

```mermaid
flowchart LR
    Tri["triangle<br/>with u, v"] --> Mip["mip level<br/>from u, v"]
    Mip --> Format{format}
    Format -- MASK1 --> Setup["set-up: light,<br/>u, v planes"]
    Setup -- MASK1 --> Cut["cut walk,<br/>affine"]
    Format -- INDEX4 --> Far{"level from<br/>far_level on?"}
    Far -- yes --> Plain["solid fill:<br/>corners' mean,<br/>no u, v or texel"]
    Far -- no --> Setup
    Setup -- INDEX4 --> Tests{"divide<br/>tests"}
    Tests -- "any fails" --> Affine["affine walk"]
    Tests -- "all hold" --> Divided["divided walk:<br/>u, v by depth<br/>every segment"]
    Cut --> Pixel["pixel: colormap<br/>at its<br/>light level"]
    Affine --> Pixel
    Divided --> Pixel
```

## A pixel

A pixel's colour is one load from the texture's colormap: a row per light
level, a column per palette colour. The texture builds it at open, lit by
its tint, from black at level 0 up to `R3D_TEXTURE_LIGHT_LEVELS - 1`.
A pixel takes only the vertex light's brightness, so the hue comes from the
colormap a triangle picks.

Before the first draw with textures, an INDEX4 material's triangles group by their
vertex light's hue, up to `R3D_TEXTURE_TINTS` groups (k-means). Groups too
close to tell apart merge. Each group gets a copy of the material, its
colormap lit in that hue, and a triangle draws with its group's copy, so a
red bounce stays red on fabric.

A mesh makes its tints from the colours it draws, so renderers sharing
textures in other light each draw their own hue. A triangle darker than
`R3D_TEXTURE_TINT_DARK` keeps its material's own tint, and so does a batch
whose copies draw in more than one colour set.

A tint takes about 1 KB of PSRAM, so a scene makes them last, once its meshes,
its texels and the draw's scratch have their memory, and leaves
`SCENE_TINTS_RESERVE_BYTES` free. Where they do not fit, groups merge until
they do: over every drawn renderer the merge that moves the least lit area by
the least hue goes first, and a material's last group may go too, into the
material's own hue. The log says how many fit.

A draw still refused its scratch drops more of the textures until it fits
([Scene-Loading.md](../scene/Scene-Loading.md#ownership)).

| | INDEX4 | MASK1 |
|---|---|---|
| Texel | 4 bits: a palette colour | 1 bit: kept or not |
| Pixel | the colormap at the texel's colour; a far level, the corners' mean | texel 0 leaves the pixel; texel 1 draws palette colour 1 |
| Steps | affine, or dividing by depth | affine |

The light level is the vertex light's luminance, stepped across the triangle
in 8.8, and mostly falls between two rows.

## Light dither

`texture.light_dither` picks the row. On, the default, is ordered (Bayer)
dithering: a 4x4 pattern of thresholds, fixed to the screen, gives each pixel
the row above or below its light, so a patch averages the light between them.
Off gives each pixel the nearest row: no pattern, but smooth light shows in
steps.

![Two places of Bistro's street, enlarged, with the light dither on and off: a grey wall in shade and a pale wall in sun](../../images/render/light-dither-bistro.png)

On the grey wall the light changes slowly. Off cuts it into flat patches with
hard edges; on hides the edges. The pale wall is nearly flat already, so on
adds only its checks.

![Two places of Sponza's atrium, enlarged, with the light dither on and off: the floor and a pale brick wall](../../images/render/light-dither-sponza.png)

On Sponza's floor off draws the edge of a light level across the stones. On the
pale bricks the texture hides both the steps and the pattern.

The fill reads a table of thresholds either way, all half a level when off, so
its pixel loops are the same and the second table is 16 bytes. Both take
the same frame time. The textured scenes' mean frame, on board 2124 from one
image:

| Scene | On, ms | Off, ms |
|---|---:|---:|
| Bistro's street, portrait | 61.46 | 61.44 |
| Bistro's street, landscape | 64.69 | 64.68 |
| Sponza's atrium, portrait | 66.85 | 66.82 |
| Sponza's atrium, landscape | 65.09 | 65.08 |

More light levels would also shrink the steps, but 64 would double every tint's
1 KB: about 1.2 MB more for the 1,185 tints of Bistro's street, which does not
fit.

A frame record carries the setting by name
([SETTINGS](../../tools/Frame-Record-Format.md#settings)); an engine from
before it skips the name and draws dithered.

## Mip level

Level 0 is full size; each mip halves the last
<sup>[[126]](../../Citations.md#williams-1983)</sup>. A pixel should read the
level where one screen step moves about one texel: floor(log2 ρ), ρ the longer
of the level-0 texel steps per pixel along x and y, capped at the last level.

A triangle picks one level from the steps of its affine u and v planes,
averaged over the triangle. Where it recedes the true step grows
<sup>[[127]](../../Citations.md#heckbert-1989)</sup>, so far pixels read a
finer level than they need and alias.

![A Bistro cobblestone's mip chain at true size; below, a receding floor with each triangle tinted by the level it picked, and the pixels that read a finer level than their own step](../../images/render/texture-mip-levels.png)

The red pixels are the far part of each triangle. A per-span pick would
remove them.

## Far levels

On a mesh with textures, whole clusters without a chart use the plain
draw loop. With hidden-cluster culling on, a textured triangle also
skips setup when every depth in its window box reaches its depth cap.
Draws with writers keep the triangle because a writer can tag equal depths.

A level from `texture.far_level` on reads no texel: the triangle goes to
the solid fill, `r3d_span_triangle_mean()`, in one colour, its corners'
mean, which is the surface's mean lit colour. It steps no u, v or light,
and never divides. 0 textures every level.

The default, level 4, starts where a pixel steps sixteen texels or more,
so the texels it would read average out towards that colour. The pattern is
gone there, the colour is the same:

![Bistro's street from above: the source, the street with every level's texels, with its far levels untextured, and each one's CIE76 against the source](../../images/render/bistro-street-far-levels.png)

The crops are where the two differ most: a far triangle meeting a nearer one
at a hard edge.

![The places the far levels change most, the source above every level's texels and the far levels untextured](../../images/render/bistro-street-far-levels.crops.png)

### Earlier cutoffs

At 184×224 over 1,321 frames of Bistro's path, 100 ms apart, each earlier
cutoff shows most in the frame with the largest mean absolute RGB
difference from level 4:

| Cutoff | Worst frame | What it loses |
|---|---|---|
| 3 | 76.6 s | a strip of texture beside the curb, which leaves a seam |
| 2 | 125.6 s | a band of cobbles across the street, drawn flat |

## Perspective

Stepped affine, u and v bend across a receding triangle: floor rows near the
camera curve. An INDEX4 span divides u and v by depth every few pixels,
affine between <sup>[[127]](../../Citations.md#heckbert-1989)</sup>, when all
of these hold on the triangle's unclipped box, so every row slice agrees:

| Test | Setting ([Render-Settings.md](../Render-Settings.md)) |
|---|---|
| Dividing is on | `texture.divide_px` is not 0 |
| It is wider than one segment | its box's longer side exceeds `texture.divide_px` |
| Affine would bend it too far | its estimated bend, in texels of the level it reads, exceeds `texture.affine_bend` |

A dividing triangle starts from segments of `texture.divide_px` pixels. It
doubles them, up to `RENDER_TEXTURE_DIVIDE_PX_MAX`, while one segment would
still bend no more than `texture.affine_bend`.

The dividing fill and its row walk run from IRAM
([Internal-Memory-Map.md](../../memory/Internal-Memory-Map.md)).

![The near floor's squares where affine differs most from a divide every pixel, with each column's CIE76 colour distance from that divide](../../images/render/bistro-street-divide.png)

CIE76 is the distance between two colours in CIELAB.

## Related

- [LTEX](../../assets/formats/LTEX.md): the texture's bytes, its levels and
  palette, the scenes drawn textured, and each one's textured frame
  against its source
- [Mesh-Rendering.md](../Mesh-Rendering.md): the raster this fill is part of
- [Render-Settings.md](../Render-Settings.md): `texture.divide_px`,
  `texture.affine_bend`, `texture.far_level` and `texture.light_dither`
