# LUVS v2 mesh texturing

Which triangles of an LMSH draw textured, on which of their cluster's charts,
each chart's [LTEX](LTEX.md) material, and each vertex's UV per chart. Layout
defines: [`render/texture/r3d_texture.h`](../../../launcher/main/render/texture/r3d_texture.h).

The entry is the mesh's sibling `<mesh_id>.uvs`; its material k is the LTEX
sibling `<mesh_id>.t<k>`. A mesh without one draws plain, and so does every
mesh until its renderer asks for its textures
([`renderer_set_textured()`](../../../launcher/main/scene/renderer/renderer.h)),
which opens them then. The texture bake
([`bake.py`](../../../launcher/tools/bake/bake.py)'s `texture` kind) writes both from the packed mesh and its source,
for the renderers a scene's `<scene>.textures.toml` names.

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #8fb3ee !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #93d6b0 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #93d6b0 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(3) rect:nth-of-type(3) { fill: #f4a885 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #f4a885 !important; } g:nth-of-type(4) rect:nth-of-type(2) { fill: #f4a885 !important; } g:nth-of-type(4) rect:nth-of-type(3) { fill: #f4a885 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 12
    bitWidth: 60
---
packet-beta
title Header, 36 bytes at 0, one cell a byte
0-1: "version = 2"
2-3: "material_count"
4-7: "vertex_count"
8-11: "cluster_count"
12-15: "triangle_count"
16-19: "uv_count"
20-23: "uvs_off"
24-27: "shifts_off"
28-31: "clusters_off"
32-35: "triangles_off"
```

| Part | At | Size |
|---|---|---|
| Version | 0 | u16 |
| Materials | 2 | u16, 1 to 255 |
| Vertices | 4 | u32, the mesh's |
| Clusters | 8 | u32, the mesh's |
| Triangles | 12 | u32, the mesh's |
| UV count | 16 | u32, the vertices' and the chart 1 UVs after them |
| UVs | `uvs_off` | `uv_count` × {i16 u, v}, 1/16 texel of level 0, whole texture sides dropped |
| Shifts | `shifts_off` | `cluster_count` × i32: a vertex's chart 1 UV is UV `vertex + shift` |
| Cluster materials | `clusters_off` | `cluster_count` × 2 charts × u8, a material index or 255 for none |
| Triangle codes | `triangles_off` | ⌈`triangle_count` / 4⌉ bytes, triangle t at bits 2 × (t % 4) of byte t / 4: 0 plain, else 1 + its chart |

| Rule | Detail |
|---|---|
| Owners | Layout constants in [`render/texture/r3d_texture.h`](../../../launcher/main/render/texture/r3d_texture.h); Python reads them with `read_define`. Writer: [`r3d/texture/uv_transfer.py`](../../../launcher/tools/r3d/texture/uv_transfer.py), its charts cut by [`r3d/texture/source_charts.py`](../../../launcher/tools/r3d/texture/source_charts.py); C opener: `r3d_texture_texturing_from_asset()` |
| Charts | Up to 2 a cluster, each a material and one UV a vertex, read off the nearest piece of the source's own UV layout <sup>[[171]](../../Citations.md#cignoni-1998)</sup>, so a chart follows curves and folds. Chart 0 takes the material most of the cluster's area lies on; chart 1 the one most of what chart 0 left lies on, so a cluster across two materials or a UV seam textures both sides |
| UVs | A chart's UVs cover all its cluster's vertices: a vertex's texel is `uv / 16`; chart 0's sit at the vertex's index, chart 1's after every vertex's, only for the clusters with one. The texture repeats, so the bake drops the whole sides under a chart's middle: a wall many repeats long stays within int16 |
| Triangles | A triangle draws with the first chart of its material whose UVs agree with its own at the vertices they share. A corner across a UV seam takes the UV of its triangle's own source plane. It draws plain when neither chart agrees, or when its texels lie past the textures' `fill` from the source's, the median over points inside it: a quarter of a texture unless `<scene>.textures.toml` sets another. The levels cut every cluster until each triangle within it has a chart. Sharing a vertex may then move its UVs there by up to one texel. A card cluster names one MASK1 page on chart 0 and every triangle draws with it: the mask, rather than the triangles, cuts the card |
| Blends | A cluster in an LOD blend, a morph or a dither band draws its tiles plain until its blend ends, and its charts that always draw textured and whole, without the band or the morph's colours |
| Always drawn | A MASK1 chart is coverage and an INDEX4 one marked `always` stands in for geometry: neither draws plain. A scene opens the textures of every mesh whose LUVS names such a material as it loads, once per mesh id, and keeps them until it unloads. Turning textures off leaves these drawn and only the other charts, the tiles, plain. It refuses such a mesh with face colours (`ASSET_ERR_FORMAT`). The load also fails on a malformed LUVS, or a material it names missing or malformed, on any mesh |
| Writers | A pass with writers draws the charts that always draw textured, the writers following each span, and tiles plain |
| Layout | Little-endian; the UV and shift sections aligned to their element; no trailing bytes |
| Refusals | Versions other than 2 return `ASSET_ERR_VERSION`; counts that differ from the mesh's, no materials, a UV count below the vertex count, a material index past the count, a chart after one with no material, chart 1 UVs past `uv_count`, or a triangle code naming a chart its cluster lacks `ASSET_ERR_FORMAT`; a section outside the entry or misaligned `ASSET_ERR_BOUNDS`; a missing material `ASSET_ERR_NOT_FOUND` |
