# LTEX v1 material texture

A material's albedo pattern as a tiled 4-bit indexed texture, which
[`render/texture/`](../../../launcher/main/render/texture/r3d_texture.h)
multiplies by a mesh's baked vertex light. Layout defines:
[`render/texture/r3d_texture.h`](../../../launcher/main/render/texture/r3d_texture.h).

The palette holds the pattern divided by its mean on screen, each channel up to its own brightest texel, so a vertex
colour keeps its meaning (the surface's mean lit colour) and the texture only
modulates it. A mesh names its textures through its [LUVS](LUVS.md) entry.

A card cluster names one MASK1 page on chart 0 and every triangle draws with
it: the mask, rather than the plane test, cuts the card. Texel 0 preserves
the pixel; texel 1 draws palette colour 1.

A scene names the renderers it draws textured, and the side of their textures, in its
`<scene>.textures.toml`
([`texture_settings.py`](../../../launcher/tools/r3d/texture/texture_settings.py)):

| Scene | Object | Its settings |
|---|---|---|
| Bistro | `street_fitted_full` | [`bistro.textures.toml`](../../../launcher/demo/bistro/bistro.textures.toml) |
| Sponza | `atrium_fitted_full` | [`sponza.textures.toml`](../../../launcher/demo/sponza/sponza.textures.toml) |

The texture bake ([`texture_stage.py`](../../../launcher/tools/r3d/texture/texture_stage.py)) chooses the
materials: those whose texture brings the mesh nearer its references by more than one standard error
([`texture_gain.py`](../../../launcher/tools/r3d/colours/texture_gain.py)). The rest stay vertex coloured.

```mermaid
flowchart LR
    Levels["Levels bundle"] --> All["Every textured material<br/>as LTEX and LUVS"]
    Source["Source materials"] --> All
    All --> With["Colours solved<br/>with the textures"]
    Levels --> Without["Colours solved<br/>with none"]
    With --> Gain["Error each material<br/>takes off the training views"]
    Without --> Gain
    Gain -->|"above its standard error"| Pack["Texture pack"]
    Gain -->|"within it, or a loss"| Plain["Vertex colours"]
```

![Bistro's street on host: the source render, the vertex colours alone, and the cobblestones and beige brick textured, with each one's CIE76 error against the source](../../images/render/bistro-street-textured.png)

![The same frame's squares that differ most, zoomed: source, vertex colours and textured](../../images/render/bistro-street-textured.crops.png)

![Sponza's atrium on host: the source render, the vertex colours alone, and the floor and bricks textured, with each one's CIE76 error against the source](../../images/render/sponza-atrium-textured.png)

![The same frame's squares that differ most, zoomed: source, vertex colours and textured](../../images/render/sponza-atrium-textured.crops.png)

CIE76 is the distance between two colours in CIELAB; the error panels' scale
runs from black (matches the source) through red to yellow.

How the span fill maps these texels onto a triangle, picks a level and
divides by depth: [Texture-Mapping.md](../../render/frame/Texture-Mapping.md).

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #8fb3ee !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(5) { fill: #c7aaee !important; } g:nth-of-type(2) rect:nth-of-type(6) { fill: #ffffff !important; stroke-dasharray: 4 3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #ffffff !important; stroke-dasharray: 4 3 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #f4a885 !important; } g:nth-of-type(3) rect:nth-of-type(3) { fill: #f4a885 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 10
    bitWidth: 72
---
packet-beta
title Header, 20 bytes at 0, one cell a byte
0-1: "version = 1"
2-3: "format = 1"
4: "size_log2"
5: "levels"
6-8: "tint"
9-11: "range"
12-15: "palette_off"
16-19: "texels_off"
```

| Part | At | Size |
|---|---|---|
| Version | 0 | u16 |
| Format | 2 | u16, 1: INDEX4, 2: MASK1 |
| Side | 4 | u8, level 0 is `1 << size_log2` texels square |
| Levels | 5 | u8, level 0 and each mip, each half the last |
| Tint | 6 | 3 × u8, r, g, b: the hue the colormap lights the pattern with, the mean vertex colour it is drawn on |
| Range | 9 | INDEX4: 3 × u8, r, g, b: what a palette byte of 255 stands for, in 1/`R3D_TEXTURE_RANGE_ONE` (16) of the pattern's mean. MASK1: zero |
| Palette | `palette_off` | INDEX4: 16, MASK1: 2 × {u8 r, g, b, 0}. INDEX4: shares of the channel's range. MASK1: 128 = the vertex light |
| Texels | `texels_off` | each level's `side * side / 2` (INDEX4) or `side * side / 8` (MASK1) bytes, level 0 first |

| Rule | Detail |
|---|---|
| Owners | Layout constants in [`render/texture/r3d_texture.h`](../../../launcher/main/render/texture/r3d_texture.h); Python reads them with `read_define`. the range's in [`r3d_texture_range.h`](../../../launcher/main/render/texture/r3d_texture_range.h), outside every mesh's bake key. INDEX4 writer: [`r3d/texture/pattern.py`](../../../launcher/tools/r3d/texture/pattern.py); both formats' entry: [`r3d/texture/texture_asset.py`](../../../launcher/tools/r3d/texture/texture_asset.py); C opener: `r3d_texture_from_asset()` |
| Texels | Row-major. INDEX4: two texels a byte, the low nibble the even column. MASK1: eight a byte, the low bit the first; 0 draws nothing. A sampler wraps u and v by the level's side |
| Sides | `size_log2` up to 8; the last level is at least 2 texels a side for INDEX4, 4 for MASK1, so every level is whole bytes |
| MASK1 mips | A mip texel covers 2x2 texels of the finer level. A card cloud keeps it at `R3D_TEXTURE_MASK1_MIP_KEPT` set children. An impostor keeps it if any child is set. |
| Range | Each channel's brightest level 0 texel, rounded up, so none is cut; past 255/16 times the mean it is. Gold thread on blue cloth holds 3.3 times the cloth's mean red |
| Palette | The device builds a colormap of `R3D_TEXTURE_LIGHT_LEVELS` light levels from the palette, the range and the tint at open |
| Refusals | Versions other than 1 return `ASSET_ERR_VERSION`; another format, side or level count, a zero range in an INDEX4 entry or a nonzero one in a MASK1 entry `ASSET_ERR_FORMAT`; a palette or level outside the entry `ASSET_ERR_BOUNDS` |
