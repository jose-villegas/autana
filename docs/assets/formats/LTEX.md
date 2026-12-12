# LTEX v1 material texture

A material's albedo pattern as a tiled 4-bit indexed texture, which
[`render/texture/`](../../../launcher/main/render/texture/r3d_texture.h)
multiplies by a mesh's baked vertex light. Layout defines:
[`render/texture/r3d_texture.h`](../../../launcher/main/render/texture/r3d_texture.h).

The INDEX4 palette holds the pattern divided by its mean on screen, so a vertex
colour keeps its meaning (the surface's mean lit colour) and the texture only
modulates it. A mesh names its textures through its [LUVS](LUVS.md) entry.

A card cluster names one MASK1 page on chart 0 and every triangle draws with
it: the mask, rather than the plane test, cuts the card. Texel 0 preserves
the pixel; texel 1 draws palette colour 1.

INDEX4_CUT stores a colour and coverage per texel. Its palette holds display
colours with white tint, so white vertex light draws those colours. Texel 0
preserves the pixel and its depth.

Opening cards share INDEX4 pages. Their vertex colour is the card mean
used for flat far-level fill, and the palette stores the picture relative
to that luminance.

A scene names the renderers it draws textured, and their materials, in its
`<scene>.textures.toml`
([`texture_settings.py`](../../../launcher/tools/r3d/texture/texture_settings.py)):

| Scene | Object | Its textures |
|---|---|---|
| Bistro | `street_fitted_full` | [`bistro.textures.toml`](../../../launcher/demo/bistro/bistro.textures.toml) |
| Sponza | `atrium_fitted_full` | [`sponza.textures.toml`](../../../launcher/demo/sponza/sponza.textures.toml) |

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
9-11: "reserved"
12-15: "palette_off"
16-19: "texels_off"
```

| Part | At | Size |
|---|---|---|
| Version | 0 | u16 |
| Format | 2 | u16, 1: INDEX4, 2: MASK1, 3: INDEX4_CUT |
| Side | 4 | u8, level 0 is `1 << size_log2` texels square |
| Levels | 5 | u8, level 0 and each mip, each half the last |
| Tint | 6 | 3 × u8, r, g, b: the hue the colormap lights the pattern with, the mean vertex colour it is drawn on |
| Reserved | 9 | 3 bytes, zero |
| Palette | `palette_off` | {u8 r, g, b, 0} per entry. INDEX4 and INDEX4_CUT have `R3D_TEXTURE_COLOURS` entries. MASK1 has `R3D_TEXTURE_MASK1_COLOURS`. |
| Texels | `texels_off` | `side * side / 2` bytes per INDEX4 or INDEX4_CUT level, `side * side / 8` per MASK1 level. Level 0 comes first. |

| Rule | Detail |
|---|---|
| Owners | Layout in [`render/texture/r3d_texture.h`](../../../launcher/main/render/texture/r3d_texture.h). Writer in [`r3d/texture/texture_asset.py`](../../../launcher/tools/r3d/texture/texture_asset.py). C opener `r3d_texture_from_asset()`. |
| Texels | Row-major. INDEX4 and INDEX4_CUT store two texels a byte, with the even column in the low nibble. MASK1 stores eight a byte, low bit first. MASK1 and INDEX4_CUT skip texel 0. |
| Sides | `size_log2` is at most `R3D_TEXTURE_SIZE_LOG2_MAX`. The last level is at least 2 texels a side for INDEX4 and INDEX4_CUT, 4 for MASK1, so every level is whole bytes. The sampler wraps u and v by the level's side. |
| MASK1 mips | A mip texel covers 2x2 texels of the finer level. A card cloud keeps it at `R3D_TEXTURE_MASK1_MIP_KEPT` set children. An impostor keeps it if any child is set. |
| INDEX4_CUT mips | A mip keeps a texel at `R3D_TEXTURE_MASK1_MIP_KEPT` set children in its 2×2 block. It averages the kept children's colours in linear light and uses the palette from level 0. |
| Palette | `R3D_TEXTURE_ONE` is the pattern's mean in INDEX4 and full white in INDEX4_CUT. INDEX4_CUT encodes linear colours with the display gamma and stores black in entry 0. The device builds the colormap from the palette and tint at open. |
| Refusals | Versions other than 1 return `ASSET_ERR_VERSION`; another format, side or level count, or nonzero reserved bytes `ASSET_ERR_FORMAT`; a palette or level outside the entry `ASSET_ERR_BOUNDS` |
