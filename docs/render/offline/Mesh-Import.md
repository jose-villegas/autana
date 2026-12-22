# Mesh Import

How a source mesh becomes a baked lit-mesh: the offline tools and the bake
stages. The entry a renderer consumes is [Baked-Mesh.md](Baked-Mesh.md), how
its light is computed and scored is [Bake-Method.md](Bake-Method.md), and
drawing it is [Mesh-Rendering.md](../Mesh-Rendering.md).

```mermaid
flowchart TB
    subgraph Cut["1 · Choose triangles"]
    direction LR
    Import["Import file<br/><i>one mesh asset</i>"] --> Fetch["Fetch and check<br/>the source"] --> Mask["Mask alpha cards<br/><i>import, opt in</i>"] --> Skin["Collapse to midsurface<br/><i>closed double_sided shells</i>"] --> Copies["Drop stacked copies"] --> Vis["Cull by camera visibility<br/><i>scene, opt in</i>"] --> Thin["Thin one material<br/><i>import, opt in</i>"]
    end
    subgraph Light["2 · Colour vertices"]
    direction LR
    Dense["Split long edges<br/><i>import, with simplify</i>"] --> Lit["Light per vertex<br/><i>scene, bake</i><br/>or albedo, no light"]
    end
    subgraph Finish["3 · Reduce and write"]
    direction LR
    Simp["Simplify to the budget<br/><i>import, opt in</i>"] --> Face["Light per face<br/><i>scene, flat only</i>"] --> Write["Write: quantise,<br/>meshlets, cluster tree"] --> Pack["name.bundle into<br/>build_pack.py"]
    Simp -. smooth .-> Write
    end
    Cut --> Light --> Finish
    classDef scene fill:#3d6b8a,color:#fff
    class Vis,Lit,Face scene
```

Blue steps are the scene's renderer options; the rest are the import file's.

## Import options

Keys before `;` are required; after it, optional.

### Source, output and materials

| Option | Keys | What it does | Default | Cost (bake / frame) | Option link |
|---|---|---|---|---|---|
| `[source]` | `path`, `credit` | Locates the local source file; `credit` records its attribution. | Required. | Local file / none. | [source](#source) |
| `[output]` | ; `name`, `position_scale` | Names the single mesh and position scale; bakes go to the cache. | `name` required without `[[variants]]`, rejected with them; `position_scale` 8. | Write / none. | [output](#output) |
| `[materials]` | ; `double_sided` | Draws listed material faces from both sides. | `[]`. | None / more faces drawn. | [materials](#materials) |

#### source

`[source].path` names a local file relative to the import file:

| Extension | Reads | Colour |
|---|---|---|
| `.obj` | its sibling `.mtl` and the textures the MTL names | the material's `Kd` and texture |
| `.glb` | every mesh node's triangles, placed by the node; a skinned node's in its bind pose | per vertex: `COLOR_0` times the material's base colour |
| `.fbx` | converted once to a `.glb` (`launcher/tools/fbx/fbx_to_glb.py`, cached by content), then read as one | as `.glb` |
| `.blend` | exported to a `.glb` inside Blender by `launcher/tools/bake/bake.py` (`[source] clips` names the actions), a cached bake like a mesh, then read as one | as `.glb` |

`credit` records the source attribution. Source files sit in
`launcher/demo/*/source/`, which uses Git LFS (MTL and attribution files stay
text) and which firmware clones exclude through `.lfsconfig`. Before a source
bake or reference render, run this from the repository root:

```sh
git lfs pull --exclude=""
```

The empty exclude clears the clone's default exclusion for this pull.

A model too large to commit or to trace is first reduced to an OBJ by
[`source/reduce_source.py`](../../../launcher/tools/r3d/source/reduce_source.py),
which keeps its objects and textures; the import's `simplify` then starts
from that OBJ.

#### output

`[output]` names the mesh entry. Baked meshes are stored in the bake cache. `position_scale` is the
number of quantisation ticks per model unit.

#### materials

`[materials].double_sided` lists materials whose faces draw from both sides.

A double-sided triangle carries what it shows from behind as well: its back colours, lit on the reversed
normal, which the renderer picks by winding ([LMSH](../../assets/formats/LMSH.md)). Its front is lit on its
normal alone.

Cards share one texture across both faces. Cards made from double-sided materials use the brighter side's
light for both faces.

Cloth is often a closed shell, two skins joined at the hem. Given a camera region, the import collapses it to
one sheet halfway between its skins, as midsurface abstraction does for thin walls<sup>[[152]](../../Citations.md#rezayat-1996)</sup><sup>[[153]](../../Citations.md#ye-2026-gmidsurf)</sup>.

Faces joined by smooth welded edges share a skin label. Of the two dominant components, the one facing the
camera region's centre more strongly by area is the near skin. Smaller components form the hem.

Inward rays pair the skins and measure thickness<sup>[[154]](../../Citations.md#shapira-2008)</sup>.
Pairs face back within `REACH` times the median thickness. The whole near skin stays, including faces whose rays miss.

When a shell lacks two dominant components, each component faces the region as a unit. Ray hits identify
the sheet, including unpaired patches enclosed by it. A shell without a thickness keeps both skins.

Each sheet vertex moves halfway along its inward ray, or by half the median thickness where the ray misses.
Where a move turns a triangle over, its corners take the mean move around them, as Laplacian smoothing
does<sup>[[5]](../../Citations.md#sorkine-2005)</sup>. If needed, the corners of an identified near skin shorten
their moves. A shell with a triangle still turned over keeps both skins.
The far skin stays the source of its sheet's back colours, read where a vertex's ray meets it, or at its nearest
point where the ray misses; a point farther from every sheet than half that shell's thickness reads its front.
Simplification keeps the sheet's border on its border. The sheet casts the light; open sheets stay whole.

### Skin lighting

| Option | Keys | What it does | Default | Constraint | Option link |
|---|---|---|---|---|---|
| `[skin]` | ; `lighting` | Selects the skinned renderer's runtime lighting mode, stored in SKIN. | `"direct"`. | None / none. | [skin](#skin) |

#### skin

```toml
[skin]
lighting = "direct"
```

`lighting` is stored in SKIN v2 and selects the runtime kernel on attachment.
Unknown values fail naming the import file and allowed modes.

- `direct` (default): shades the blended normal without normalising it.
- `renormalised`: normalises the blended normal before direct shading.
- `table`: samples bilinear irradiance from the scene's normal-direction table.

[Lighting modes](../animation/Skinned-Lighting.md#lighting-modes) has the comparison sheet and the
cost and error of each mode on the board.

### Process options

| Option | Keys | What it does | Default | Cost (bake / frame) | Option link |
|---|---|---|---|---|---|
| `[process]` | ; `seed` | Seeds thin's random choice. | `0`. | None / none. | [process](#process) |

#### process

`[process].seed` makes thinning and card sampling repeatable.

### Geometry

Geometry tables control the import steps. `alpha_mask` also enables automatic
card selection, with `geometry.cards` tuning its decisions.

| Option | Keys | What it does | Default | Cost (bake / frame) | Option link |
|---|---|---|---|---|---|
| `geometry.cards` | `never`, `always`, `epsilon`, `area_cost` | Selects cut-out materials for billboard clouds. | Automatic with `alpha_mask`. | Probe selection and mask tracing / cut-out quads. | [cards](#cards) |
| `geometry.alpha_mask` | `keep_alpha` | Drops alpha-tested triangles that are mostly transparent. | Off. | Seconds / fewer triangles. | [alpha_mask](#alpha_mask) |
| `geometry.openings` | `metre`, `texture_bytes` | Replaces shallow windows and flush details with lit quads. | Off. | Extra allocations and capture / textured quads and stitches. | [openings](#openings) |
| `geometry.thin` | `material`, `keep` | Keeps a share of one material's pieces, enlarged to cover the rest. | Cut-out foliage only, with simplify. | None / fewer triangles. | [thin](#thin) |
| `geometry.curves` | Boolean | Extracts long thin connected parts as lit curves before simplifying the start; requires a start triangle budget. | `false` | Surface sampling and lighting / ribbons. | [curves](#curves) |
| `geometry.simplify` | `dense_edge`, `seal_seams`, `colour_deviation` | Splits long edges and simplifies each variant to its budget, colour steering the collapses; can seal seams. | Off. | Seconds / set by the budget. | [simplify](#simplify) |
| `geometry.probes` | `spacing`, `face` | Uses probe faces for training and held-out gates. | Off. | Minutes / more triangles kept. | [probes](#probes) |

#### probes

`geometry.probes` fits a renderer from probe faces. One jittered probe sits
in each `spacing` cell of the camera region, or the source bounds when the
camera has no region.

A probe fit's start may use the scene's
[`camera_region`](../scene/Scene-Files.md#visibility-camera_region).

Probes move away from walls. A probe still inside geometry is
dropped<sup>[[119]](../../Citations.md#majercik-2021)</sup>. Each probe has
six 90-degree cube faces, each `face` pixels square. The greedy pick keeps
faces that add source coverage<sup>[[120]](../../Citations.md#minoux-1978)</sup>.

| Key | What it is | Default |
|---|---|---|
| `spacing` | World units between probes. | `PROBE_SPACING_NEAR_PLANES` near planes of the scene camera, widened to at most `PROBE_COUNT_MAX` probes. |
| `face` | A kept face's square size in pixels. | `PROBE_FACE`. |

Every probe ends in one of four fates:

| Fate | Why |
|---|---|
| kept | At least one face adds coverage of source triangles. |
| dropped by the greedy pick | Its best face adds less than `PLATEAU` of the first pick's gain. |
| dropped: inside geometry | More than `BACKFACE` of its rays still hit back faces after the move. |
| dropped: a surface too near | A front face is still nearer than `MIN_FRONT_NEARS` near planes. |

The figure places probes by each import's settings: Sponza's atrium fit in the
first row, Bistro's street fit in the second. The orbit circles the probe region
uncut; each corner view is cut through the centre and shows only the probes
behind the cut.

The source is drawn see-through, as the [cull view](../frame/View-Modes.md)
draws a culled cluster. The probes sit on top, each in its fate's colour; a kept
probe's arrows are its kept faces. Bistro's row also draws its camera path;
Sponza's scene camera has none.

| Orbit | +x +z | -x +z | -x -z | +x -z |
|---|---|---|---|---|
| ![Sponza probes, circling](../../images/render/sponza-atrium_fitted_full-probes-orbit.gif) | ![Sponza probes from above the +x +z corner](../../images/render/sponza-atrium_fitted_full-probes-1.png) | ![Sponza probes from above the -x +z corner](../../images/render/sponza-atrium_fitted_full-probes-2.png) | ![Sponza probes from above the -x -z corner](../../images/render/sponza-atrium_fitted_full-probes-3.png) | ![Sponza probes from above the +x -z corner](../../images/render/sponza-atrium_fitted_full-probes-4.png) |
| ![Bistro probes, circling](../../images/render/bistro-street_fitted_full-probes-orbit.gif) | ![Bistro probes from above the +x +z corner](../../images/render/bistro-street_fitted_full-probes-1.png) | ![Bistro probes from above the -x +z corner](../../images/render/bistro-street_fitted_full-probes-2.png) | ![Bistro probes from above the -x -z corner](../../images/render/bistro-street_fitted_full-probes-3.png) | ![Bistro probes from above the +x -z corner](../../images/render/bistro-street_fitted_full-probes-4.png) |

![Probe fates and their counts per scene](../../images/render/probe-fates.png)

The scene camera's path supplies only a held-out score when present.

A probe fit keeps the triangles set by the import's [shared shape error](#shared-shape-error).
Border positions within the seam tolerance stay at their start where the hold rule pins them.
Held bars and members kept at their floor also stay at their start. Their colours train only on the pixels they own.
A check on the stored bundle compares each held part's area with its start.

A hole pixel shows no fitted surface where the reference differs from the clear
colour by more than `HOLE_DE`. The closure gate rejects held-out hole growth of
more than `CLOSURE_GROWTH` of the held-out pixels beyond the start's holes.

#### alpha_mask

`geometry.alpha_mask` drops mostly transparent triangles from ordinary geometry.
References use [per-hit alpha testing](Bake-Method.md#fidelity-against-a-reference).

The image compares triangle removal with it disabled.

![alpha_mask off against on](../images/import-alpha-mask.png)

#### cards

Cards are what the literature calls a billboard cloud: textured quads with an
alpha cutout that stand in for geometry, chosen greedily after Décoret et
al.<sup>[[133]](../../Citations.md#decoret-2003)</sup>

`geometry.alpha_mask` enables automatic billboard clouds. Each accepted
group becomes a double-sided shape with vertex colours,
[LUVS](../../assets/formats/LUVS.md) and [MASK1 LTEX](../../assets/formats/LTEX.md) pages.

| Decision | Rule |
|---|---|
| Material candidate | A cut-out texture whose alpha test cuts at least `CARD_SEE_THROUGH_MIN` of its surface samples. The `alpha_mask` rule separately drops triangles by mean alpha. |
| Group | An uncarved material fits as one group. When a mesh rule carves part of the material, split by source object and match rigid copies within the carved and uncarved sets. |
| Acceptance | Each group must meet the coverage (`CARD_COVERED_MIN`), spill (`CARD_SPILL_MAX`), training IoU (`CARD_SILHOUETTE_MIN`) and available ring IoU (`CARD_RING_SILHOUETTE_MIN`) gates. Material cards also require coverage per object. |
| Floor saving | Per owning object, its geometry floor with the group minus its floor once the group is cards, both at the allocation's floor share; summed over owners, less the triangles every card copy draws. |
| Fidelity | Score every fitted group. A card that costs extra triangles must reduce held-out error by more than their measured price. |
| Lattices | An opaque welded part must meet the depth and fill limits and show regular gaps between slender parallel members on the median scanline across either principal axis. An opening claim on any face excludes the whole part. |
| Rows | Fit parallel bars and thin pickets with nearby rails first. If a group fails planarity, split it by picket plane normal and offset. Each run needs at least `UNIT_BARS_MIN` members. |
| Curved rows | Similar solids at a regular pitch along a bend form one unit with the rail that spans them. One mask is unrolled along the row and drawn on quads that share edges. The fit also tries the rail as a [curve](#curves) beside an ornament strip. The cost picks the segment count and the form. |
| Flush units | A window can take an opaque grille if flattening it against the surface behind it moves the 95th percentile of visible triangle centres by at most `FLAT_FRONT_SHIFT_PX` pixels in a majority of probe faces that see it. Only units touched by a retained cut leave ordinary card selection. Any uncut remainder goes through geometry and curve selection. |
| Fit order | Only accepted rows reserve triangles. Material cards can claim the rest, including rejected rows. A connected, fully masked part with visible texture gets a fallback unit fit if no material card claims any of its triangles. |
| Fallback budget | Passing fallback groups rank by training views' source pixels per drawn triangle across all copies. Each group that fits takes its cost from `CARD_FALLBACK_SHARE` of the variant's triangle budget. Rows and material cards spend none of this share. |
| Unit copies | All matched copies contribute probe weights to one fit. An accepted unit places its shared shape and pages on every copy, including copies outside the training views. |
| Unit cost | The proportional budget is capped at the source triangle count for fully masked parts. Lattices use one quad. Other units allow the grid of quads needed to fit both axes within `CARD_MAX_SIDE`. |
| Required claims | Each visible fully masked object needs at least one source triangle claimed by a stand-in. The camera region's free-space probes determine visibility. Fully transparent materials draw nothing. |
| Mixed objects | The importer logs visible parts with unclaimed alpha-dropped triangles by material, including rejected rows. It counts parts and lost triangles. Opaque triangles without a card stay in the rest geometry. |
| Overrides | For material candidates, `never` excludes and `always` skips the cut-out candidacy test. The acceptance gates still apply. |

##### Card price

Each group is kept as cards or as geometry by `D + lambda * N`<sup>[[174]](../../Citations.md#shoham-1988)</sup><sup>[[175]](../../Citations.md#sullivan-1998)</sup>,
where `N` is drawn triangles and `D` is held-out error; a tie keeps geometry.

```mermaid
flowchart LR
    Group["Accepted group"] --> Score["Score both forms<br/>D held-out error · N drawn triangles"]
    Sweep["Sweep both limits around the budget<br/>all cards, one floor share"] --> Price["lambda = hull slope<br/>at the base drawn count"]
    Score --> Pick{"card D + lambda·N<br/>below geometry's?"}
    Price --> Pick
    Pick -- yes --> Card["Cards"]
    Pick -- no --> Geo["Geometry, own floor per member"]
    Card --> Fit{"Choice fits<br/>the budget?"}
    Geo --> Fit
    Fit -- no --> Raise["Raise lambda past the lower-median<br/>break-even price, once"]
    Raise --> Again{"Fits?"}
    Again -- no --> All["All cards, as the sweep allocated"]
```

| Step | Rule |
|---|---|
| Error `D` | Blurred CIE76 summed over every pixel of the held-out probe faces that see the group, under the bake lighting and `render_compare`'s blur. Cards fit both sides to light sampled over opaque texels; the source and newly exposed background take light at ray hits. |
| Price `lambda` | The negative slope of the lower convex hull of (drawn triangles, held-out error) at the base drawn count. At a hull vertex it averages the adjacent rates; a flat count or no gain gives zero. The log lists the points, the hull and the RMS distance above it. |
| Geometry floor | Each connected member of a scored group has its own floor; a welded lattice keeps its bar count and separate openings. A masked quad that wins as geometry keeps its faces with a MASK1 page at their source UVs. |
| Held bars | An unclaimed row with at least `UNIT_BARS_MIN` slender bars whose width varies by at most `UNIT_REPEAT_CV_MAX` reserves a floor per bar; other members stay in the shared collapse. A bar at least `KEEP_ANY_COVERAGE` pixels wide, measured at its centre depth in the nearest probe face, holds a two-sided rectangle, or its source faces if they cost no more. |
| Lattice mask | Projects the full depth onto the principal plane; the middle scanlines avoid the end rails. `units.py` sets the scan range, minimum member count and aspect, gap variation, depth and fill. |
| Over budget | The raised lambda is tried once. The all-card fallback is the allocation the sweep already ran, so it fits. Every group then uses the same price and floor share. |

Material cards are fitted as follows.

1. Select and bake planes by probe-weighted area. Resume selection by the
   combined shortfall in individual object coverage or if the silhouettes
   still fail.
2. Leave objects below the coverage gate in the rest geometry and refit the
   remaining objects. Rigid copies share a card shape and get separate lighting.
3. Spill measures visible opaque texels whose probe rays see through the
   alpha-tested source. Double slab half-depth and radius until the gates
   pass or the limit `CARD_SLAB_DOUBLINGS` is reached.
4. If the best slab fails a silhouette gate, test the crossed cards against
   the same gates.

Training probe faces weight samples by visible projected size, with depth
floored at `PROBE_WEIGHT_FLOOR` probe spacings so samples beside a probe
cannot outweigh the rest. The grid
covers the scene camera's region, else the source bounds. Its default
spacing is `PROBE_SPACING_NEAR_PLANES` near planes (`views/probes.py`).

The near plane comes from the scene camera, else `PROBE_NEAR_SHARE` of the
source diagonal. `geometry.probes.spacing` overrides spacing. Selection
uses the seed in `reference_set.py` and does not read a camera path.

Seen weights average one per copy and are summed across copies. Unseen samples weigh zero. Rays use
[per-hit alpha testing](Bake-Method.md#fidelity-against-a-reference).

Silhouette IoU counts views equally wherever the source or cards show the
group. The comparison places all copies and preserves occlusion from the
rest of the source. Held-out IoU is recorded separately.

Unit silhouettes count a panel pixel when any supersample hits, on both
the source and the placed cards. Training coverage is the share of source
pixels matched, and spill is the share of card pixels without a source hit.

A scene camera region also sets the floor for a ring of
`CARD_RING_VIEWS` azimuths about the group's first copy. The ring rises
to the group's lower edge if needed and uses the median training
distance to the nearest copy as its radius. Its visible-view IoU must
reach `CARD_RING_SILHOUETTE_MIN`.

Crossed cards share the opaque samples' area centroid. Their vertical planes
are spaced evenly around world up, starting with the horizontal principal
axis as a normal. A horizontal card completes the set.

Each crossed mask projects the group's full depth onto the plane. An opaque
sample counts toward coverage when its projection lands on a kept texel.
The same seen-area weights and coverage threshold apply to slab and crossed cards.

| Key | Meaning | Default |
|---|---|---|
| `never` | Material names kept as geometry. | `[]` |
| `always` | Material names eligible even without enough see-through samples. | `[]` |
| `epsilon` | Starting slab half-depth in source units. | `CARD_EPSILON` in `cards/__init__.py` |
| `area_cost` | Penalty per unit of card area. | `CARD_AREA_COST` in `cards/__init__.py` |

| Sampling | Rule |
|---|---|
| Texel size | The first batch's median parent long side divided by `CARD_MASK_TEXELS`, shared by the set. Splitting at `CARD_MAX_SIDE` and trimming preserve it. |
| Slab hits | Fit cards use their final slab half-depth (`epsilon`). Crossed cards use the group's full extent along the plane normal. |
| Corner albedo | Mask quadrants supply corner albedos, which receive bake light. |
| Padding | Trimmed masks pack with one coarsest-mip texel of empty padding per side, on that mip's grid. |
| Mip coverage | Card pages preserve the level-zero covered fraction by sharing texels among connected parts and ranking blocks by coverage, then direction and Bayer order ([LTEX](../../assets/formats/LTEX.md)). |
| Unit sampling | The nearest training eye sets the slab and texel sizes in panel pixels. Unit depth caps the slab. Bar width and page size bound the texel size. Any supersample hit keeps the texel. |

On a unit mask, a square of equally covered partial blocks can turn bars into a checkerboard.
The importer counts source transitions along each axis and breaks ties across the bars first: the source
mask, then its half size by plain Bayer order (a checkerboard) and with ties across the bars (bars kept).

![A striped mask and its half-size mips with two different tie orders](../images/unit-mask-ties.png)

Copies share a mesh and pages per handedness. Each prototype has its own
`<shape_id>.uvs` and `<shape_id>.t<k>` bundle entries.
Each cluster uses one page on chart zero; every triangle draws with that
chart. No `textures.toml` entry is needed.

| Budget | Rule |
|---|---|
| Triangle limits | Each copy draws its card and each prototype stores it; both totals are charged before allocating the remaining geometry. |
| Fit | A card copy match names the material and, for partial coverage, lists accepted source object names in `objects`. The importer and camera references both use this match. The full source still casts and bounces light. |
| Unit match | `unit` lists pairs of source object name and zero-based unit index within that object. A material match lists accepted rows in `exclude_units` using the same pairs. Each source triangle belongs to at most one stand-in. |
| Levels | Cards bypass simplification and carry no coarser levels. |

The CSV reports coverage, spill, IoU, accepted and rest object counts, and
stored and drawn triangle costs per group. Generate it with
`cards_report.py SCENE --object NAME --docs`.
`render_doc_images.sh` turns it into a table.

<!-- generated: sponza-atrium-fitted-full-cards sha256=ca34efb276ceb7f450027c8d5ca2f44fcc68d57b46b87256d455a00632138bf3 -->
| Material | Group | Kind | See-through | Covered (seen) | Covered (all area) | Training IoU | Ring IoU | Held-out IoU | Epsilon | Copies | Drawn | Carded | Objects kept | Objects in rest | Spill | Replaced triangles | Baked cards | Stored card triangles | Pages | Texture bytes |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| leaf | leaf | fit | 50.6% | 87.6% | 80.8% | 62.7% | 63.9% | 63.8% | 5 | 1 | 236 | yes | 8 | 0 | 18.3% | 16435 | 118 | 236 | 2 | 21560 |
| Material__57 | sponza_01 | crossed | 57.0% | 100.0% | 100.0% | 67.3% | 63.0% | 77.4% |  | 4 | 32 | yes | 4 | 0 | 8.8% | 888 | 4 | 8 | 1 | 10780 |
| Material__57 | sponza_369 | crossed | 57.0% | 100.0% | 100.0% | 82.9% | 78.9% | 74.4% |  | 4 | 32 | yes | 4 | 0 | 6.9% | 800 | 4 | 8 | 1 | 10780 |

requested 37988, ceiling 35500, rest budget 23550, emitted by the unlit import 35732
<!-- /generated: sponza-atrium-fitted-full-cards -->

<!-- generated: bistro-street-fitted-full-cards sha256=41bba62e7b96ae11bbbe6a366b8ec00c039a9732e5b6705c93b915cb2732d359 -->
| Material | Group | Kind | See-through | Covered (seen) | Covered (all area) | Training IoU | Ring IoU | Held-out IoU | Epsilon | Copies | Drawn | Carded | Objects kept | Objects in rest | Spill | Replaced triangles | Baked cards | Stored card triangles | Pages | Texture bytes |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| MASTER_Glass_Dirty_MASKED | MASTER_Glass_Dirty_MASKED |  | 100.0% | 0.0% | 0.0% |  |  |  | 5 | 0 | 0 | no | 0 | 13 | 0.0% | 0 | 0 | 0 | 0 | 0 |
| Foliage_Flowers.DoubleSided | Foliage_Flowers.DoubleSided | fit | 38.7% | 77.9% | 76.7% | 73.7% | 32.3% | 36.7% | 5 | 1 | 16 | yes | 3 | 2 | 19.8% | 146 | 8 | 16 | 1 | 10780 |
| MASTER_Forge_Metal | MASTER_Forge_Metal |  | 73.3% | 75.8% | 75.0% | 29.2% |  |  | 20 | 0 | 0 | no | 0 | 27 | 14.6% | 0 | 1 | 0 | 0 | 0 |
| MASTER_Side_Letters | MASTER_Side_Letters |  | 58.3% | 30.2% | 29.0% | 1.0% | 0.0% |  | 40 | 0 | 0 | no | 0 | 1 | 17.9% | 0 | 2 | 0 | 0 | 0 |
| Foliage_Linde_Tree_Large_Orange_Leaves.DoubleSided | Foliage_Linde_Tree_Large_Orange_Leaves.DoubleSided |  | 64.6% | 66.7% | 72.6% | 41.7% | 43.8% |  | 20 | 0 | 0 | no | 0 | 1 | 23.0% | 0 | 1201 | 0 | 0 | 0 |
| Foliage_Linde_Tree_Large_Green_Leaves.DoubleSided | Foliage_Linde_Tree_Large_Green_Leaves.DoubleSided |  | 54.2% | 74.2% | 76.8% | 40.3% | 44.1% |  | 20 | 0 | 0 | no | 0 | 1 | 24.1% | 0 | 1385 | 0 | 0 | 0 |
| Foliage_Ivy_leaf_a.DoubleSided | Foliage_Ivy_leaf_a.DoubleSided | fit | 51.5% | 86.1% | 85.2% | 48.3% | 46.1% |  | 5 | 1 | 534 | yes | 4 | 7 | 13.3% | 13958 | 267 | 534 | 3 | 32340 |
| Foliage_Leaves.DoubleSided | Foliage_Leaves.DoubleSided | fit | 77.5% | 82.8% | 81.8% | 88.1% | 71.7% |  | 5 | 1 | 384 | yes | 3 | 4 | 0.6% | 13494 | 192 | 384 | 3 | 32340 |

requested 80517, ceiling 74800, rest budget 65041, emitted by the unlit import 73216
<!-- /generated: bistro-street-fitted-full-cards -->

#### openings

In `[geometry]`, set `openings = { metre = 1.0 }` for a source in metres.
`metre` is the number of source units per metre. The renderer needs baked
lighting and a camera region. Optional `texture_bytes` limits the combined
LTEX pages, including mip levels.

The importer finds enclosed gaps in vertical walls and checks for backing
with inward rays. It grows rectangles over supported wall strips, merges
overlaps and clips the covered faces. Flush grilles can go into the picture.
Free-standing rows, rails and parts projecting more than 25 cm stay separate.
In front of the wall, capture rays see only the cut faces. From the wall
to 6 m behind it they see the first visible source surface, even if another
card represents it. Sampling the backing leaves its geometry and ownership
unchanged. The full source casts shadows and supplies bounce light.
Only misses take the mean of hits in the cut slab (through 50 cm behind
the wall), or of deeper hits if the slab was empty. Black shadows count as hits.

Each texel averages 16 lit samples in linear RGB. Staggering their positions
across 16 rows and columns helps preserve thin bars between texels. This
costs extra rays at import time and leaves the atlas dimensions unchanged.

Each window's vertices carry its mean display colour. The texture stores
ratios to that mean per channel. On triangles too dark for a vertex tint
(`R3D_TEXTURE_TINT_DARK`), it stores ratios to the mean luminance instead.
Ratios top out at 255/128, so small highlights in a dark window can clip.
The page tint stays neutral. If the renderer runs out of memory for vertex
tints, bright windows lose their mean hue.

The uncut pass sets the card price and floor share. Later passes reuse a
group's score when its candidate, source faces and the free faces on each
of its objects match. The full source supplies the probe backgrounds.

Each pass checks the drawn and stored limits. If the reused choice fails,
that pass repeats the budget sweep. Each surviving window must save triangles
after paying for two faces and every stitch to the final wall. Restoring a
neighbour triggers a new comparison of the remaining windows. Local savings
can differ from scene totals because the shared error and copy groups can
change. Compare drawn and stored totals separately.

Clipping uses Shapely from `launcher/tools/r3d/requirements.txt`. The start
stores the accepted rectangles, their source rows and support points in
the offline copy manifest. The fit keeps the window atlas and its colours
fixed. When cut-out cards compete with windows, a separate reference bake
repeats selection without capturing the atlas so it hides the same source
rows as the start's cut-out cards.

`launcher/tools/r3d/cards/cards_report.py` accepts a scene, `--object NAME`
and `--choice` for the initial comparison or `--levels DIR` for a CPU start
and levels. `--audit BUNDLE` checks packed coverage and writes
`.openings.json` beside the bundle. The synthetic scene is
`launcher/demo/stress_openings/stress_openings.scene.toml`, object `wall`.

#### thin

`geometry.thin` keeps a random share `keep` of one material's pieces, each a set of triangles joined at their corners.
Each kept piece grows by √(1/`keep`) about its centre, so the kept pieces cover the area all of them did<sup>[[140]](../../Citations.md#cook-2007)</sup>.
It is for material whose geometry occupies more of the budget than it shows; `process.seed` makes the share repeatable.

With `simplify` on, automatic thinning targets foliage with at least
`AGGREGATE_PIECES_MIN` pieces of one alpha-tested material per object.

The keep ratio is the triangle budget divided by the number of triangles seen.
A piece's reach is the distance from its area centre to its farthest corner, scaled by √(1/keep ratio), the size a survivor grows to.

Multiply the count of piece centres within reach, including its own, by the keep ratio to estimate survivors.
The median must be at least one so sparse pieces, like window curtains, are not dropped.

Simplify leaves thinned pieces whole to keep the collapse from removing them first.
The rest of the mesh pays the budget.

Thinning applies to the material's geometry left after card selection.
Carved meshes keep their own per-shape thinning.

![thin off against on](../images/import-thin.png)

#### curves

`geometry.curves` takes long, thin connected parts such as poles and cables
out of the start and stores them as lit curves beside the mesh, so
simplification cannot drop or thicken them. How parts are chosen and drawn is
[Thin-Curves.md](../Thin-Curves.md).

```toml
[geometry]
curves = true
```

![the same Bistro bake without its curves and with them: the cables over the street come back](../../images/render/import-curves.png)

The `curves` render setting enables drawing them. It defaults to off.

Detection measures parts against the start's triangle budget, so every
variant needs `triangles`. The material that [`thin`](#thin) thins out is
never searched, so its parts stay triangles. An object whose shown triangles
are all thin is refused: its curves need a mesh to belong to.

#### simplify

`geometry.simplify` splits long edges and simplifies each variant to its
budget with meshoptimizer's<sup>[[11]](../../Citations.md#meshoptimizer)</sup> quadric error simplifier<sup>[[12]](../../Citations.md#garland-1997)</sup>,
with the baked colour as an appearance attribute<sup>[[13]](../../Citations.md#hoppe-1999)</sup>.

| Key | Meaning |
|---|---|
| `dense_edge` | The longest unsplit edge. |
| `seal_seams` | See [seal_seams](#seal_seams). |
| `colour_deviation` | Source units that price one panel colour step. |

The baked colour steers which edges collapse. Losing one panel colour step costs as much as moving
the surface by `colour_deviation` source units. A smaller value favours shape over colour detail.

Each `[[objects.meshes]]` rule carves out matching source objects:

| Key | Meaning |
|---|---|
| `match` | Exactly `{ object = "glob" }` or `{ material = "glob" }`; must match. |
| `seam` | Optional policy; touching defaults to `lock`, otherwise `free`. |
| `shape` | Optional: `exact` (the default) matches copies by their vertices and triangles; `surface` also joins copies whose surfaces match within `SURFACE_TOLERANCE`, whatever their triangles and materials ([by surface](#objects-and-instances)). |
| `impostor` | Optional: `auto` (the default), `always` or `never`. `auto` keeps an impostor level only where it passes the switch test; see [Impostors](Impostors.md#when-auto-makes-one). The bake reports each prototype's rows either way. |

Overlapping rules are rejected. A carved bake also carves rigid repeats whose copies touch nothing.

The scene fit trains the rest and the unmasked copies' colours. Coarse copy rows take colours from the nearest
finest rows on each stored side. The [colours stage](Appearance-Fit.md#the-colours-stage) then solves both again.

Collapses price geometry alone for stand-ins, carved shapes, and small rest objects restored by
`_Collapse.keep_objects` through `shape_at_floor`.

Stand-in candidates are compared by rendered colour error. Their initial colours are fitted to the light
across their faces<sup>[[164]](../../Citations.md#kavan-2011)</sup>, since coarse vertices can sit in darker creases.

### Shared shape error

Each carved prototype and each rest object contributes one piece. A piece
simplifies at the smaller of the shared world-space error ε and its cap. The cap
is the smaller of a share of its bounds diagonal and its outline limit.

```mermaid
flowchart LR
    Fixed[Charge cards<br/>and held faces] --> Measure[Measure<br/>piece curves]
    Measure --> Floor[Solve<br/>floor share]
    Floor --> Bisect[Bisect<br/>shared error]
    Bisect --> Emit[Measure<br/>emission]
    Bisect -->|Budget slack| Refine[Refine<br/>straddled steps]
    Refine --> Bisect
    Emit -->|Measured excess| Floor
```

All piece counts come from measured two-sided levels on a bounds-scaled √2
error grid. Each drawn copy pays in full. The stored total charges each distinct
prototype mesh once, including mirrored and sidedness variants.

| Constant in `objects/allocate.py` | Role |
|---|---|
| `FLOOR_SHARE` | Finest floor, 5% of the piece's diagonal. |
| `MAX_FLOOR_SHARE` | Coarsest floor, 20% of the diagonal. |
| `FLOOR_BUDGET_SHARE` | Piece floors may take up to 75% of each budget left after fixed triangles. |
| `REFINE_SLACK` | Refinement stops within 1% of a budget. |
| `REFINE_STEPS` | At most eight rounds of extra measurements. |

The importer chooses the smallest grid share whose floors fit both floor budgets.
When none does, the coarsest share stands as long as the floors fit the budgets themselves.
It adds geometric midpoints only for pieces whose count changes across the
bisection bracket, then bisects again.

Rest groups share a colour-aware pass. A lower cap, excessive error, or a
floor restoration that changes the group's count or overruns the target
requires its own pass. Error is measured both ways, including after leak locks.

Each source object has a floor at the smaller of its source triangle count and
its oriented box's count. A partially masked object keeps its floor on the
remaining geometry. An entirely alpha-masked object emits nothing.

A seen object under its floor uses its own mesh at the floor count. A mesh
with locked vertices can retain its source triangles. With no visibility step,
every object is treated as seen.

A material part left without a triangle gets its own floor shape beside the
collapsed surface. No triangle is removed for it, since a neighbouring part
may have spread over its area.

Both windings of a lone flap with a free edge lock their corners at
meshoptimizer's position precision.

| Pass | Count and emission | Locks |
|---|---|---|
| Standalone rest group | Rest objects connected by welded vertices form one piece. Its cap uses the group's diagonal. Count and emission call the same colour-aware collapse on the union of visible rows at the same sampled error. | Welded positions shared with objects outside the group, and lone flaps with a free edge |
| Pooled rest | The triangle target sums its groups' counts, including object minimums. At the shared error, the result must fit each group's cap. | Welded positions shared with separately simplified objects, and lone flaps with a free edge |
| Carved prototype | A prototype curve supplies the count. The stand-in is measured under its cap. Surface-matched copies share a minimum count. | Selected mesh policy and lone flaps with a free edge |
| Seen object floor | A collapse targets the floor count, with spatial clustering if the mesh remains too dense. Source faces can fill gaps to reach the count. | Explicit locks keep the source. Collapse and the sloppy floor lock lone flaps with a free edge. A trim gives sheet faces priority and keeps flap pairs whole. |
| Visibility floor | A missing object may emit its oriented box only when every row is unseen by the visibility views. It keeps its source when the box would cost more. | — |
| Source reduction | Each source part collapses to its error limit. | Lone flaps with a free edge |
| Cluster levels | Cluster groups simplify to coarser levels. | Group borders and lone flaps with a free edge |
| Fully masked object | The alpha mask rejects every source triangle. The object has no rest geometry floor and needs a card if visible. | — |

With flap locks, `simplify_sloppy` keeps the flap triangles even at a target
of zero.

A target error below `UNLIMITED_ERROR` disables regularization. A pass with
only a triangle target keeps its regularization settings.

An overrun feeds measured costs back into allocation. If those estimates predict
no fit, emission tries the loosest floor before the drawn and stored totals decide.
An empty result measures the source piece's diagonal.

Camera views do not enter the allocation. `objects_report.py SCENE --object
NAME --out DIR --carved BUNDLE` shows counts, surface error and the finest floor with
a source and baked comparison sheet.

Contacts come from the prepared mesh after visibility, midsurfaces and any
`seal_seams` repair. The graph describes the surfaces the collapse can move.
The contact tolerance is one position tick, the reciprocal of
`output.position_scale`.

```mermaid
flowchart LR
    Contact[Open contact edges] -->|Matching seam| Snap[Snap before grouping]
    Contact -->|Other touching edges| Exposed{Exposed after collapse?}
    Exposed -->|Yes| Skirt[Add a skirt]
    Exposed -->|No| Keep[Keep the edge]
```

With `seal_seams`, repair welds nearby open borders and splits T-junctions.
Rest contacts use the same weld for runs of matching edges. The weld keeps
corner attributes and locks connected moves that conflict with held positions
or would fold a triangle.

An open edge qualifies when its endpoints and midpoint touch the prepared
partner. The skirt extends opposite the nearest partner face's normal. Its
depth covers the edge's measured gap to the partner, with one tick as the
minimum.<sup>[[167]](../../Citations.md#ulrich-2002)</sup>

The parent face supplies winding, sidedness, material and final colours.
The allocator counts both triangles of each strip in the drawn and stored
costs. The report lists them under rest contacts. Outline and surface-error
checks use the simplified surface.

Selected meshes follow these seam policies.

| Policy | Simplification | Seam |
|---|---|---|
| `weld` | Join touched objects in the rest. Shared vertices collapse together in a group. Unshared contacts follow the selected mesh policy. | Closed |
| `lock` | Own pass; fix contact vertices on both sides. | Closed |
| `free` | Own pass; only the rest's side of a contact is fixed. | May open on the mesh's side; the rest stays closed |

![A pillar's contact with the floor under weld, lock and free](../../images/render/import-mesh-contact.png)

Weld and lock pin the pillar and floor at their contact. Free pins the floor's side.

Rigid copies share local simplification and their union of locks. Each copy
is lit against the full source.

A copy joined by surface is drawn with the shape's simplified triangles, placed on its own surface. Each
material of the shape becomes the copy's own material nearest most of its triangles. These are not the copy's
triangles, so a shape with a locked or welded copy stays exact. Copies whose materials differ in sidedness get
separate shapes.

A shape writes a colourless LMSH and an LCOL with one set per copy: RGB888
vertices for smooth shading, RGB565 faces for flat. Mirrored copies own a
shape with reversed winding and a positive-determinant placement.

A carved renderer's cache `.bundle` holds the coloured rest, shapes, LCOL
entries and a versioned copy manifest. Pack building unpacks assets and
discards the manifest; SCNE holds the rest renderer and placed copies.

Shape ids use the scene name and a stable name hash; the manifest retains
the rule, source object and copy names.

Rules match the alpha-masked source. Carved meshes skip per-triangle visibility;
`thin` runs once per exact shape with the import seed, before copies are joined by surface. The rest keeps its
visibility and thinning steps.

`objects/seams_report.py` accepts a scene renderer, scratch import settings and
a host viewer. Its JSON reports contacts, budgets, copies and locked input
vertices. Lock cost is emitted triangles above the pass target; locks can keep
more than the target. Each affected contact gets a `free`/`lock` comparison
and crops where pixels differ.

#### Shape match

A piece's outline limit is the coarsest error whose collapse still matches its
shape: the coarsest matching grid error, refined by three geometric halvings
toward the next grid error. Its count there is the outline floor: no piece goes
below it.

The checks use orthographic depth views along the three axes, `OUTLINE_SIDE` pixels wide.
For outline spill, thin views refine independently up to `OUTLINE_SIDE_MAX`.
Refinement stops when the mask is thick enough, fills at least `OUTLINE_HULL_FILL` of its convex hull at both resolutions, or gains too little coverage per pixel of span.

| Check, per view | Passes when |
|---|---|
| Outline IoU | The drawn and source masks overlap by at least `OUTLINE_IOU` in base views and `REFINED_OUTLINE_IOU` in refined views. |
| Outline spill | The 95th-percentile spill may reach at most the greater of `OUTLINE_SPILL` times the base-view thickness and `OUTLINE_SPILL_PIXELS` base-view pixels. Finer views use the same allowance in source units. |
| Inside depth | At least `INSIDE_AGREEMENT`, 30%, of the source's pixels keep their depth within `INSIDE_DEPTH`, 4% of the diagonal. |
| Inside depth, repeated piece | A piece drawn at two or more copies needs `REPEAT_INSIDE_AGREEMENT`, 60%, of its pixels to agree in depth within one pixel of the 64-pixel view, so its relief survives. |
| Shading, repeated piece | At least `REPEAT_SHADING_AGREEMENT`, 50%, of the source's pixels keep the normal of their depth slope within `REPEAT_SHADING_ANGLE`, 20 degrees. This keeps features that turn the surface but barely move it. |

Views rasterise conservatively: every pixel an edge crosses counts, so an
edge-on strip keeps its outline.

#### Stand-ins

Each carved shape tries regular edge simplification and a plane proxy at its
own budget. The proxy joins nearby, parallel thin parts into double-sided
rectangles and simplifies the remaining parts into the unused budget.

Each candidate is drawn unlit from the cube's face, edge and corner directions.
The mean CIE76 error against the source averages black and white backgrounds.
Equal errors within `ERROR_TIE` favour regular simplification.

Any locked vertex excludes the plane proxy. Without joinable plates, regular
simplification runs alone and skips scoring. Copies share the chosen local
geometry and retain their own placements.

`r3d/objects/stand_ins.py` owns the thresholds:

| Constant | Value | Why |
|---|---|---|
| `VIEW_DIRECTIONS` | Normalized nonzero cube directions | Cover every side without a scene camera. |
| `VIEW_PIXELS` | 96 | Approximate a copy's p95 on-screen diameter. |
| `PLATE_RATIO` | 0.25 | A part is a plate when its thickness is at most a quarter of its width (its middle extent): boards and slats, not legs or posts. |
| `PARALLEL_COS` | 0.97 | Allow small differences in plate normals. |
| `PLANE_SHARE` | 0.02 | Bound plane separation by the shape's diagonal. |
| `TOUCH_SHARE` | 0.03 | Join plates separated by small gaps relative to that diagonal. |
| `ERROR_TIE` | 1e-9 | Keep candidate order for numerically equal errors. |

Allocation mesh and pass rows include the choice:

| Field | Meaning |
|---|---|
| `stand_in` | Chosen kind: `regular` or `plane`. |
| `stand_ins` | Candidate rows in preference order. |
| `stand_ins[].kind` | Candidate kind. |
| `stand_ins[].triangles` | Emitted triangles per copy. |
| `stand_ins[].error` | Mean view error; null when scoring is skipped. |
| `stand_ins[].chosen` | Whether the candidate supplies the shape. |

#### seal_seams

`seal_seams = true` joins touching pieces before simplification. After the
passes, it probes the assembled mesh and re-runs passes that own leak pins.

```mermaid
flowchart LR
    load[Load and light] --> join[Join touching pieces]
    join --> pass[Simplify pass]
    pass --> probe{Sky through<br/>a wall?}
    probe -- "yes: lock one<br/>vertex per hole" --> pass
    probe -- no --> merge[Merge near colours]
    merge --> bake[Quantise, meshlets, cluster tree]
    subgraph seal_seams
        join
        pass
        probe
        merge
    end
```

| Step | What it does |
|---|---|
| Join | Welds border vertices within one quantisation step and splits border edges at the vertices lying on them, so a shared edge is one edge. |
| Pass | Runs meshoptimizer with light regularizing instead of regularizing. |
| Probe | Checks the assembled carved and rest output once. Locks one source vertex per hole and re-runs only the passes that own those vertices. Each round probes the assembled result again, up to [`ROUNDS`](../../../launcher/tools/r3d/leaks.py). |
| Merge | Gives vertices at one quantised position one colour when they differ by at most one and a half RGB565 steps. |

Joining cannot unite pieces that only overlap: a vault's end rim behind an arch
ring shares no edge with it. The simplifier keeps a seam vertex's copies together
but chords curved borders and flattens curved pieces, so the piece behind stops
covering the gap.

The probe step runs for every renderer of a scene with a camera, lit or not. Its views are
the cube faces of [probes](#probes) in the camera's region<sup>[[119]](../../Citations.md#majercik-2021)</sup>.

| Term | Meaning |
|---|---|
| Hole | In one view, a connected region of sky flagged by either rule. Flag a sky region in full if it holds no pixel of the source's own sky. Also flag sky pixels beyond the outline allowance below. |
| Lock | Of the source triangles seen through the hole, the vertex farthest from the simplified surface: the farthest-point step of line reduction<sup>[[141]](../../Citations.md#douglas-1973)</sup>, on a surface. meshoptimizer keeps a locked vertex in place. |

Flag sky more than [`REACH`](../../../launcher/tools/r3d/leaks.py) probe pixels from the source's sky.
Simplification can shift an outline within that allowance, and a hole can extend beyond it while still joining the source's sky.

A pass that exceeds its count or surface cap retries with half the new locks,
farthest pins first. The next round traces only rays that can reach changed geometry.

The allocation report records each pass's locks and the holes still showing
its source triangles.

| Field | Meaning |
|---|---|
| `leak_rounds` | Times the pass ran again with more locks. |
| `leak_locks` | Source vertices those rounds locked. |
| `leak_holes` | Holes the views still show in the result. |

The same import with `seal_seams` off against on, at a pose where it shows,
off above on: a pixel-sized hole that shows the sky is sealed.

![seal_seams off against on](../images/import-seal-seams.png)

Whether or not an import seals, the Bakes workflow's see-through test traces each
scene's camera path through the source and the drawn bundles, and fails a scene
whose bake lets the view past more of the source than its pegged ceiling.

### Geometry variants

Each `[[variants]]` entry names a geometry output and sets its [shared error limits](#shared-shape-error).
Without variants, `output.name` names the single unsimplified output.

#### variants triangles

`triangles` is the hard limit on drawn triangles, including the rest, cards and every copy.
A simplified variant requires it. Optional `ceiling` caps stored triangles, counting each stored
prototype once.

#### Split reserve

A fitted start keeps a share of its rest free in both its drawn and stored totals; the fit spends it on seam
splits. The share is [`SPLIT_RATE`](../../../launcher/tools/r3d/objects/allocate.py). Every allocation trial charges
the reserve, so a larger rest leaves less for the start.

## Objects and instances

An OBJ object is an `o` or `g` group; an ungrouped file uses its stem.
A glTF object is a mesh node, placed by its world transform. A nameless
node uses its index. Only vertices referenced by triangles belong to an object.

A source can place the same object several times on one spot, and the copies tie in depth pixel by pixel. An
object is dropped when each of its faces lies on one face of a larger object: same facing, parallel within
`COINCIDENT_PARALLEL`, within one position-scale unit.

Of equal objects the lower index stays, so the surface is still drawn once. An object only partly on another stays
whole, and so does a copy triangulated another way. The import log names each dropped copy and the object it lies on.

[`objects/objects_report.py`](../../../launcher/tools/r3d/objects/objects_report.py)
reports shared shapes after the import's alpha mask.
Its `--authoring` report projects the shared allocation's measured surface
errors into pixels at the camera's near plane. Matching is rigid:
scaled copies remain separate shapes. Reflections are recorded per instance.
`--parts` matches every object's connected parts instead of whole objects,
so a window inside a building-sized object is found. `--surface-floor D`
raises the surface limit to D source units, at most 5% of the diagonal, for
a source reduced object by object with up to D of error.

| Test | Requirement |
|---|---|
| Candidate bucket | Equal vertex and triangle counts, and material multiset |
| Correspondence | Matching topology uses Kabsch<sup>[[86]](../../Citations.md#kabsch-1976)</sup>; reordered vertices use signed PCA frames and bijective nearest neighbours, then Kabsch |
| Acceptance | Largest vertex residual within `MATCH_TOLERANCE` times the object's bounds diagonal; mapped triangle winding and materials agree as multisets |
| By surface (`--surface-tolerance`) | Shapes left apart are compared as surfaces, whatever their triangles and materials: a copy's materials are its shading. Iterative closest points<sup>[[115]](../../Citations.md#besl-1992)</sup> from 48 signed axis frames, mirrors included, must bring both surfaces, every sample and vertex, within the tolerance times the larger bounds diagonal (taken along each surface's principal axes) of each other, both ways |

Each colour below is one repeated shape, boxed at every copy in view. The
view is the camera-path pose where those boxes show the most visible edge;
`render_doc_images.sh` regenerates it.

![Detected repeated shapes in the atrium](../../images/render/sponza-instances.png)

| Report output (`--out` directory) | What it shows |
|---|---|
| objects.md / objects.json | Shapes, copies, triangles saved, match residuals |
| shapes.png | With `--surface-tolerance`: the shapes of 20 triangles or more saving the most, each copy drawn in its shape's frame from an angle |
| error.csv / error.json / error.md, error.png | With `--held-out`: every object part's path pixels and held-out error, ranked |

What levels of detail save along the camera path is measured on the fitted mesh by [`lod/lod_replay.py`](../../../launcher/tools/r3d/lod/lod_replay.py); see [frame/Levels-of-Detail.md](../frame/Levels-of-Detail.md).

### Held-out error by object

`--held-out` scores a fitted renderer's locked fit against its held-out
references ([`objects/object_error.py`](../../../launcher/tools/r3d/objects/object_error.py)).
Each pixel's dE76 is charged to the object part the reference shows there,
so the error shares add up to the held-out score's mean dE76.

```sh
python launcher/tools/r3d/objects/objects_report.py SCENE.scene.toml --object NAME --out DIR --held-out [--docs]
```

`--docs` keeps every part's row under `docs/render/data/<scene>-<object>-object-error.*`;
`render_doc_images.sh` makes the figures and tables below from those rows; the
object and shape tables sum every part, so all of them are kept.
Each figure plots error share against path-pixel share for parts, source objects
and repeated shapes. Dots above the dashed line are worse than the path's mean
dE76; the numbers are ranks in the tables under the figure.

| Term | Meaning |
|---|---|
| Object part | Triangles of one source object joined by welded positions; `name#k` when the object has several |
| Path pixels, error share | The part's share of all held-out pixels and of their summed dE76; the sky is its own row |
| Source, drawn triangles | Shares of the source, and of the fit's triangles charged to the nearest source triangle centre |
| Planar | At least `PLANAR_AREA_SHARE` of the part's source area faces its mean normal within `PLANAR_DEGREES` |
| Sheet triangles | The part's drawn triangles larger than `SHEET_GROWTH` times its median drawn triangle and turned over `SHEET_DEGREES` from their nearest source triangle |
| repeat ×N | A rigid copy of a shape placed N times, matched over parts |
| welded | Shares a position with another object |
| segment | One welded part: only sub-mesh segmentation can split it |

![Bistro error share against pixel share for parts, objects and shapes](../../images/render/bistro-street-fitted-full-object-error.png)

<!-- generated: bistro-street-fitted-full-object-error sha256=e7ac9a8f9f31abfad8b34f071c7d2e42387f700a5c70d29834b30dd5472f4baa -->
Mean dE76 over the held-out path 6.364, over 10014 object parts in view. 9.1% of the drawn triangles sit on parts no held-out pixel shows. 1397 drawn triangles sit on planar parts in view; 384 are sheets (over 4 times their part's median triangle, turned over 30° from the source).

<details><summary>Top 20 object parts, ranked by error share</summary>

Names leave out `Bistro_Research_Exterior_`.

| Rank | Object part | Material | Path pixels | Mean dE76 | Error share | Source triangles | Drawn triangles | Flags |
|---:|---|---|---:|---:|---:|---:|---:|---|
| 1 | Paris_Street_6225#2 | Pavement_Cobblestone_Wet_BLENDSHADER | 10.87% | 6.7 | 11.41% | 0.11% | 0.73% | welded |
| 2 | Paris_Street_6185#0 | Pavement_Cobblestone_Big_BLENDSHADER | 11.25% | 5.4 | 9.59% | 0.09% | 1.40% |  |
| 3 | Paris_Street_6225#1 | Pavement_Cobblestone_Wet_BLENDSHADER | 4.06% | 6.7 | 4.28% | 0.09% | 0.36% | welded |
| 4 | paris_building_09_5453 | MASTER_Roofing_Metal_01 | 2.24% | 7.2 | 2.55% | 0.06% | 0.57% |  |
| 5 | Paris_Street_6231#0 | Pavement_Cobblestone_01_BLENDSHADER | 2.07% | 4.6 | 1.50% | 0.02% | 0.09% | welded |
| 6 | Paris_Street_6231#1 | Pavement_Cobblestone_01_BLENDSHADER | 1.52% | 5.3 | 1.26% | 0.02% | 0.20% | welded |
| 7 | paris_building_02_4921 | MASTER_Brick_Large_Beige_BLENDSHADER | 1.43% | 5.0 | 1.12% | 0.04% | 0.39% | segment |
| 8 | paris_building_04_4993 | MASTER_Brick_Small_Red | 0.59% | 11.6 | 1.08% | 0.04% | 0.32% | segment |
| 9 | Paris_Building_01_paris_buildi_bc2b90d | MASTER_Concrete_Yellow | 0.78% | 7.3 | 0.90% | 0.01% | 0.10% |  |
| 10 | (sky) |  | 8.24% | 0.7 | 0.85% | 0.00% | 0.00% |  |
| 11 | paris_building_09_5443#39 | MASTER_Concrete | 1.19% | 4.1 | 0.77% | 0.13% | 0.73% |  |
| 12 | Paris_Street_6253#1 | MASTER_Brick_Small_Red_BLENDSHADER | 0.93% | 5.2 | 0.76% | 0.03% | 0.56% |  |
| 13 | Paris_Street_6253#0 | MASTER_Brick_Small_Red_BLENDSHADER | 1.02% | 4.5 | 0.72% | 0.03% | 0.41% |  |
| 14 | paris_building_05_5169#1 | MASTER_Roofing_Shingle_Grey | 0.51% | 7.9 | 0.63% | 0.01% | 0.13% | repeat ×2 |
| 15 | Paris_Building_01_paris_buildi_0095f3f | MASTER_Concrete_Grooved | 0.34% | 10.7 | 0.57% | 0.01% | 0.04% |  |
| 16 | paris_building_07_5329#1 | MASTER_Brick_Large_Beige_BLENDSHADER | 0.74% | 4.6 | 0.54% | 0.02% | 0.16% | repeat ×2 |
| 17 | paris_building_02_4907#1 | MASTER_Brick_Large_Beige_BLENDSHADER | 0.57% | 5.9 | 0.53% | 0.00% | 0.01% | repeat ×2 |
| 18 | paris_building_09_5433#103 | MASTER_Concrete_Smooth | 0.32% | 9.5 | 0.48% | 0.07% | 0.34% |  |
| 19 | paris_building_02_4909#23 | MASTER_Concrete_Smooth | 0.45% | 6.5 | 0.46% | 0.01% | 0.08% |  |
| 20 | Paris_Building_01_paris_buildi_9d4444b | MASTER_Concrete_Grooved | 0.52% | 5.5 | 0.45% | 0.01% | 0.14% | segment |

</details>

<details><summary>Top 20 source objects, every part summed</summary>

Names leave out `Bistro_Research_Exterior_`.

| Rank | Source object | Material | Parts seen / all | Path pixels | Mean dE76 | Error share | Source triangles | Drawn triangles |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | Paris_Street_6225 | Pavement_Cobblestone_Wet_BLENDSHADER | 3 / 3 | 14.99% | 6.7 | 15.75% | 721 | 236 |
| 2 | Paris_Street_6185 | Pavement_Cobblestone_Big_BLENDSHADER | 2 / 2 | 11.37% | 5.4 | 9.69% | 337 | 304 |
| 3 | paris_building_02_4909 | MASTER_Concrete_Smooth | 138 / 258 | 3.73% | 6.3 | 3.71% | 6156 | 900 |
| 4 | Paris_Street_6231 | Pavement_Cobblestone_01_BLENDSHADER | 2 / 2 | 3.59% | 4.9 | 2.77% | 116 | 57 |
| 5 | paris_building_09_5453 | MASTER_Roofing_Metal_01 | 1 / 1 | 2.24% | 7.2 | 2.55% | 208 | 114 |
| 6 | paris_building_07_1__5349 | MASTER_Concrete_Smooth_BLENDSHADER | 192 / 233 | 2.17% | 6.1 | 2.06% | 13451 | 1141 |
| 7 | paris_building_09_5433 | MASTER_Concrete_Smooth | 152 / 216 | 1.66% | 7.7 | 2.01% | 4854 | 443 |
| 8 | paris_building_07_5319 | MASTER_Concrete_Smooth_BLENDSHADER | 195 / 233 | 2.39% | 5.2 | 1.96% | 12934 | 1045 |
| 9 | paris_building_04_5019 | MASTER_Concrete | 178 / 185 | 0.95% | 11.4 | 1.70% | 2111 | 403 |
| 10 | Paris_Street_14_NormalsFix_2 | Pavement_Curbstones | 413 / 586 | 1.49% | 6.9 | 1.61% | 3229 | 289 |
| 11 | Paris_Street_6253 | MASTER_Brick_Small_Red_BLENDSHADER | 2 / 2 | 1.95% | 4.9 | 1.49% | 212 | 193 |
| 12 | paris_building_09_5443 | MASTER_Concrete | 45 / 62 | 1.97% | 4.6 | 1.42% | 1256 | 293 |
| 13 | paris_building_02_4921 | MASTER_Brick_Large_Beige_BLENDSHADER | 1 / 1 | 1.43% | 5.0 | 1.12% | 120 | 77 |
| 14 | paris_building_04_4993 | MASTER_Brick_Small_Red | 1 / 1 | 0.59% | 11.6 | 1.08% | 128 | 64 |
| 15 | paris_building_05_5137 | MASTER_Concrete | 51 / 95 | 0.52% | 13.0 | 1.07% | 1141 | 145 |
| 16 | Paris_MainBalcony_01_6103 | Balcony_Trims | 86 / 86 | 0.44% | 14.9 | 1.02% | 3205 | 70 |
| 17 | Paris_Building_01_paris_buildi_bc2b90d | MASTER_Concrete_Yellow | 1 / 1 | 0.78% | 7.3 | 0.90% | 44 | 19 |
| 18 | paris_building_05_5169 | MASTER_Roofing_Shingle_Grey | 4 / 8 | 0.69% | 7.8 | 0.85% | 67 | 43 |
| 19 | paris_building_05_5127 | MASTER_Concrete_Smooth | 55 / 107 | 0.51% | 10.1 | 0.81% | 1406 | 189 |
| 20 | paris_building_05_5129 | MASTER_Concrete_Grooved | 7 / 9 | 0.65% | 7.3 | 0.75% | 150 | 99 |

</details>

<details><summary>Top 20 repeated shapes, every copy summed</summary>

| Rank | Shape (first copy) | Material | Copies seen / placed | Path pixels | Mean dE76 | Error share | Source triangles | Drawn triangles |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | Bistro_Research_Exterior_paris_building_07_5329#1 | MASTER_Brick_Large_Beige_BLENDSHADER | 2 / 2 | 1.17% | 4.9 | 0.90% | 132 | 58 |
| 2 | Bistro_Research_Exterior_Paris_Building_01_paris_buildi_7c1faab#0 | MASTER_Curtains | 71 / 148 | 0.38% | 12.3 | 0.75% | 142 | 28 |
| 3 | Bistro_Research_Exterior_paris_building_02_4907#1 | MASTER_Brick_Large_Beige_BLENDSHADER | 2 / 2 | 0.80% | 5.4 | 0.67% | 4 | 4 |
| 4 | Bistro_Research_Exterior_paris_building_05_5169#1 | MASTER_Roofing_Shingle_Grey | 2 / 2 | 0.51% | 7.9 | 0.63% | 62 | 37 |
| 5 | Bistro_Research_Exterior_bux_hedge_box_long_low2_3977 | Foliage_Bux_Hedges46.DoubleSided | 12 / 12 | 0.80% | 4.2 | 0.53% | 504 | 120 |
| 6 | Bistro_Research_Exterior_Paris_SidewalkBarrier_01A4_6177#0 | Sidewalkbarrier | 5 / 5 | 0.38% | 8.4 | 0.51% | 2360 | 10 |
| 7 | Bistro_Research_Exterior_Paris_Building_01_paris_buildi_6a0ff93#0 | MASTER_Concrete_Smooth | 16 / 16 | 0.32% | 9.9 | 0.50% | 1568 | 105 |
| 8 | Bistro_Research_Exterior_paris_building_05_51__5261#8 | MASTER_Concrete_Grooved | 2 / 2 | 0.51% | 5.9 | 0.48% | 86 | 72 |
| 9 | Bistro_Research_Exterior_Paris_PlantPot_01A3_6141 | Plantpots | 9 / 9 | 0.29% | 9.9 | 0.45% | 720 | 49 |
| 10 | Bistro_Research_Exterior_Paris_Bollard_01A2_4137#0 | Bollards | 4 / 4 | 0.17% | 15.8 | 0.41% | 440 | 81 |
| 11 | Bistro_Research_Exterior_paris_building_05_5129#7 | MASTER_Concrete_Grooved | 2 / 2 | 0.32% | 7.7 | 0.39% | 82 | 54 |
| 12 | Bistro_Research_Exterior_Paris_BistroAwning_02B7_4127#5 | Awnings_Hotel_Fabric | 9 / 9 | 0.20% | 12.4 | 0.39% | 918 | 50 |
| 13 | StringLight_Wind_23 | Stringlights | 3 / 3 | 0.09% | 22.4 | 0.32% | 72 | 10 |
| 14 | Bistro_Research_Exterior_paris_building_10_5471#50 | MASTER_Concrete_Smooth | 2 / 2 | 0.26% | 7.8 | 0.32% | 104 | 28 |
| 15 | Bistro_Research_Exterior_paris_building_10_11__5511 | MASTER_Brick_Large_Beige_BLENDSHADER | 2 / 2 | 0.53% | 3.7 | 0.31% | 216 | 122 |
| 16 | Bistro_Research_Exterior_paris_building_10_5493#0 | MASTER_Roofing_Metal_01 | 2 / 2 | 0.25% | 7.4 | 0.29% | 152 | 55 |
| 17 | Bistro_Research_Exterior_Paris_StreetPivot_018_6387 | Paris_StreetPivot | 42 / 50 | 0.13% | 13.8 | 0.28% | 504 | 17 |
| 18 | Bistro_Research_Exterior_paris_building_04_4987#52 | MASTER_Building_Details | 52 / 64 | 0.23% | 6.9 | 0.25% | 208 | 15 |
| 19 | Bistro_Research_Exterior_Paris_SidewalkBarrier_01A3_6175#2 | Sidewalkbarrier | 5 / 5 | 0.20% | 7.7 | 0.24% | 460 | 2 |
| 20 | Bistro_Research_Exterior_Paris_Table_01___10__6493#0 | Paris_Table_Terrace | 87 / 121 | 0.15% | 10.2 | 0.23% | 1044 | 35 |

</details>
<!-- /generated: bistro-street-fitted-full-object-error -->

![Sponza error share against pixel share for parts, objects and shapes](../../images/render/sponza-atrium-fitted-full-object-error.png)

<!-- generated: sponza-atrium-fitted-full-object-error sha256=e752ae8f94ae645b97d2a067eaeefe401383c5acb71057f2f0b3fded181baf33 -->
Mean dE76 over the held-out path 5.390, over 1026 object parts in view. 8.1% of the drawn triangles sit on parts no held-out pixel shows. 61 drawn triangles sit on planar parts in view; 514 are sheets (over 4 times their part's median triangle, turned over 30° from the source).

<details><summary>Top 20 object parts, ranked by error share</summary>

Names leave out `sponza_`.

| Rank | Object part | Material | Path pixels | Mean dE76 | Error share | Source triangles | Drawn triangles | Flags |
|---:|---|---|---:|---:|---:|---:|---:|---|
| 1 | 117 | floor | 21.14% | 4.3 | 16.93% | 0.00% | 0.27% |  |
| 2 | 17 | arch | 7.32% | 5.9 | 8.01% | 1.18% | 4.44% |  |
| 3 | 06 | bricks | 4.39% | 5.5 | 4.46% | 0.04% | 0.62% |  |
| 4 | 36 | bricks | 4.79% | 3.9 | 3.50% | 0.06% | 1.92% |  |
| 5 | 123 | arch | 2.80% | 6.1 | 3.15% | 0.76% | 2.63% | repeat ×2 |
| 6 | 326 | fabric_g | 1.36% | 12.1 | 3.04% | 1.88% | 1.74% |  |
| 7 | 34 | bricks | 3.51% | 4.6 | 3.02% | 0.08% | 1.83% |  |
| 8 | 124 | arch | 3.03% | 5.3 | 3.00% | 0.76% | 2.04% | repeat ×2 |
| 9 | 324 | fabric_f | 2.87% | 5.5 | 2.91% | 1.88% | 0.96% |  |
| 10 | 19 | ceiling | 2.76% | 5.4 | 2.78% | 0.95% | 7.31% | repeat ×2 |
| 11 | 68 | bricks | 2.62% | 5.2 | 2.52% | 0.01% | 0.46% |  |
| 12 | 286 | fabric_d | 1.14% | 10.1 | 2.13% | 2.24% | 0.93% | repeat ×3 |
| 13 | 329 | fabric_g | 0.94% | 10.8 | 1.88% | 1.98% | 1.91% | repeat ×2 |
| 14 | 287 | fabric_e | 1.17% | 8.6 | 1.87% | 2.24% | 0.88% | repeat ×3 |
| 15 | 283 | fabric_d | 1.42% | 6.9 | 1.84% | 2.24% | 0.58% | repeat ×3 |
| 16 | 284 | fabric_a | 1.69% | 5.3 | 1.66% | 2.24% | 0.60% | repeat ×2 |
| 17 | 328 | fabric_c | 0.91% | 9.6 | 1.62% | 1.88% | 1.48% | repeat ×2 |
| 18 | 288 | fabric_a | 1.02% | 8.5 | 1.60% | 2.24% | 0.72% | repeat ×2 |
| 19 | 327 | fabric_f | 1.00% | 8.4 | 1.56% | 1.98% | 1.47% | repeat ×2 |
| 20 | 381 | roof | 0.94% | 8.8 | 1.53% | 5.70% | 3.58% |  |

</details>

<details><summary>Top 20 source objects, every part summed</summary>

Names leave out `sponza_`.

| Rank | Source object | Material | Parts seen / all | Path pixels | Mean dE76 | Error share | Source triangles | Drawn triangles |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | 117 | floor | 1 / 1 | 21.14% | 4.3 | 16.93% | 5 | 45 |
| 2 | 17 | arch | 1 / 1 | 7.32% | 5.9 | 8.01% | 2896 | 732 |
| 3 | 06 | bricks | 1 / 1 | 4.39% | 5.5 | 4.46% | 100 | 103 |
| 4 | 36 | bricks | 1 / 1 | 4.79% | 3.9 | 3.50% | 148 | 317 |
| 5 | 123 | arch | 1 / 1 | 2.80% | 6.1 | 3.15% | 1860 | 434 |
| 6 | 326 | fabric_g | 1 / 1 | 1.36% | 12.1 | 3.04% | 4608 | 287 |
| 7 | 34 | bricks | 1 / 1 | 3.51% | 4.6 | 3.02% | 204 | 301 |
| 8 | 124 | arch | 1 / 1 | 3.03% | 5.3 | 3.00% | 1860 | 337 |
| 9 | 324 | fabric_f | 1 / 1 | 2.87% | 5.5 | 2.91% | 4608 | 159 |
| 10 | 19 | ceiling | 1 / 1 | 2.76% | 5.4 | 2.78% | 2332 | 1205 |
| 11 | 68 | bricks | 1 / 1 | 2.62% | 5.2 | 2.52% | 18 | 76 |
| 12 | 286 | fabric_d | 1 / 1 | 1.14% | 10.1 | 2.13% | 5504 | 154 |
| 13 | 329 | fabric_g | 1 / 1 | 0.94% | 10.8 | 1.88% | 4864 | 315 |
| 14 | 287 | fabric_e | 1 / 1 | 1.17% | 8.6 | 1.87% | 5504 | 145 |
| 15 | 283 | fabric_d | 1 / 1 | 1.42% | 6.9 | 1.84% | 5504 | 95 |
| 16 | 284 | fabric_a | 1 / 1 | 1.69% | 5.3 | 1.66% | 5504 | 99 |
| 17 | 328 | fabric_c | 1 / 1 | 0.91% | 9.6 | 1.62% | 4608 | 244 |
| 18 | 288 | fabric_a | 1 / 1 | 1.02% | 8.5 | 1.60% | 5504 | 118 |
| 19 | 327 | fabric_f | 1 / 1 | 1.00% | 8.4 | 1.56% | 4864 | 242 |
| 20 | 381 | roof | 1 / 1 | 0.94% | 8.8 | 1.53% | 13988 | 590 |

</details>

<details><summary>Top 20 repeated shapes, every copy summed</summary>

Names leave out `sponza_`.

| Rank | Shape (first copy) | Material | Copies seen / placed | Path pixels | Mean dE76 | Error share | Source triangles | Drawn triangles |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | 123 | arch | 2 / 2 | 5.83% | 5.7 | 6.15% | 3720 | 771 |
| 2 | 286 | fabric_d | 3 / 3 | 3.16% | 8.6 | 5.06% | 16512 | 389 |
| 3 | 19 | ceiling | 2 / 2 | 3.73% | 5.0 | 3.48% | 4664 | 2106 |
| 4 | 287 | fabric_e | 3 / 3 | 2.58% | 6.9 | 3.30% | 16512 | 301 |
| 5 | 284 | fabric_a | 2 / 2 | 2.71% | 6.5 | 3.26% | 11008 | 217 |
| 6 | 329 | fabric_g | 2 / 2 | 2.20% | 7.9 | 3.23% | 9728 | 488 |
| 7 | 11 | column_a | 8 / 8 | 2.64% | 5.7 | 2.81% | 1456 | 183 |
| 8 | 32 | column_c | 4 / 4 | 2.15% | 6.7 | 2.69% | 1048 | 151 |
| 9 | 30 | column_c | 4 / 4 | 2.56% | 5.6 | 2.67% | 1048 | 124 |
| 10 | 328 | fabric_c | 2 / 2 | 1.80% | 7.6 | 2.55% | 9216 | 363 |
| 11 | 67 | arch | 2 / 2 | 2.65% | 5.0 | 2.47% | 560 | 355 |
| 12 | 327 | fabric_f | 2 / 2 | 1.18% | 7.8 | 1.70% | 9728 | 341 |
| 13 | 213 | column_b | 6 / 6 | 1.35% | 5.5 | 1.39% | 7320 | 195 |
| 14 | 33 | column_c | 4 / 4 | 1.10% | 5.5 | 1.13% | 1584 | 158 |
| 15 | 325 | fabric_c | 2 / 2 | 1.21% | 4.7 | 1.06% | 9728 | 302 |
| 16 | 21 | arch | 2 / 2 | 0.67% | 6.9 | 0.85% | 1096 | 131 |
| 17 | 120 | column_a | 4 / 4 | 0.69% | 4.6 | 0.59% | 1360 | 136 |
| 18 | 61 | arch | 11 / 11 | 0.43% | 6.8 | 0.54% | 440 | 382 |
| 19 | 297 | flagpole | 10 / 10 | 0.26% | 10.9 | 0.52% | 1920 | 14 |
| 20 | 369#50 | vase_round | 8 / 8 | 0.38% | 7.2 | 0.50% | 17592 | 1055 |

</details>
<!-- /generated: sponza-atrium-fitted-full-object-error -->

## The offline tools

Two kinds of file drive the mesh tools in
[`launcher/tools/r3d/`](../../../launcher/tools/r3d/README.md). An **import
file** beside a source asset describes that one mesh. A **scene file** places
meshes and owns lights, camera region and tone map
([Scene-Files.md](../scene/Scene-Files.md)).

```mermaid
flowchart LR
    subgraph Inputs["Inputs, source frame"]
    direction TB
    Asset["Source asset"]
    ImportF["Import file<br/><i>one mesh</i>"]
    SceneF["Scene file<br/><i>renderers, lights, camera<br/>region, tone map</i>"]
    Asset ~~~ ImportF ~~~ SceneF
    end
    subgraph Bake["mesh_import.py"]
    direction TB
    Albedo["Albedo mesh<br/><i>import file, or<br/>albedo renderer</i>"]
    Lit["Lit mesh<br/><i>bake = true: traced against<br/>its source with the scene</i>"]
    Albedo ~~~ Lit
    end
    subgraph Cache["Bake cache, bake.py"]
    direction TB
    Mesh["name.bundle"]
    Rebake["rebake.py, optional<br/><i>rewrites its clusters</i>"]
    Mesh -.-> Rebake
    end
    subgraph Build["build_pack.py -o DIR"]
    direction TB
    Mirror["Mirror into<br/>the engine frame"]
    Pack["One pack per root<br/><i>plus each scene's entry</i>"]
    Mirror --> Pack
    end
    Inputs --> Bake --> Cache --> Build
```

[`import_settings.py`](../../../launcher/tools/r3d/import_settings.py) reads and
checks both files with the standard library alone. Every table is closed: an
unknown key is an error.

| Command, from the repository root | What it writes |
|---|---|
| `python launcher/tools/r3d/mesh_import.py IMPORT` | The import's authored albedo mesh into the bake cache. |
| `python launcher/tools/r3d/mesh_import.py SCENE` | Each renderer's mesh: a `bake = true` renderer traced with the scene's lights, camera visibility and tone map; an albedo renderer its import's shared mesh. |
| `python launcher/tools/r3d/mesh_import.py PATH --mesh NAME` | That one mesh only. |
| `python launcher/tools/r3d/build_pack.py -o DIR` | One [pack](../../assets/Building-Packs.md#packs) per root from the `.bundle` entries it names, baking each scene's [entry](../../assets/formats/SCNE.md) on the way. |
| `python launcher/tools/r3d/rebake.py MESH.bundle` | The bundle's rest clusters and trees in place, retaining copies and applying the same index limits as import. |

A cached `<name>.bundle` holds LMSH entries, their LCOL/LLOD siblings and a
copies manifest. `build_pack.py` expands it into the [asset pack](../../assets/README.md).
LMSH carries no normals: shading is already baked.

At an LMSH index limit, import, fit and levels rebuild the rest in consecutive
ranges of whole clusters. Counts and fitting cover every part. The pack places
extra parts at the renderer's origin with its transform and their baked colours.

### Frames

| Frame | Axes | Used by |
|---|---|---|
| Source | Right-handed: +x right, +y up, camera looking down -z. | Source assets, scene TOMLs, cached bakes, bake-time tools, poses files. |
| [Engine](../../math/Conventions.md#conventions) | Source with z negated. | Built packs. |

`build_pack.py` mirrors each entry once, through
[`asset/engine_frame.py`](../../../launcher/tools/asset/engine_frame.py):

| Mirrored | Kept as authored |
|---|---|
| Position z is negated. | Triangle order. |
| A placement's matrix `M` becomes `S M S`, `S = diag(1, 1, -1)`. | Baked colours. |
| Quaternion `(x, y, z, w)` becomes `(-x, -y, z, w)`. | Key times and interpolation. |
| Clips' translation and rotation tracks, cubic tangents included. | Every other track. |
| Bounds swap their mirrored z endpoints. | |

A z equal to the int16 minimum is rejected: its negation cannot fit.

[`track_host.py`](../../../launcher/tools/anim/track_host.py) `--poses` writes a
poses file from a `.anim.toml`, baked into an unmirrored scratch pack, and
`triangle_sizes` mirrors each pose as it reads it. A built pack's clips are
already mirrored, so `--poses` on a `--pack` gives wrong poses.

### Import file

**Rule: an import brings geometry in as authored, and each geometry table
present turns its step on.** Visibility and lighting belong to the renderer in
its scene ([Scene-Files.md](../scene/Scene-Files.md)).

With only `[source]` and `[output]`:

| Aspect | Result |
|---|---|
| Triangles | The source's, kept: nothing cut, simplified or lit. |
| Vertex colour | Material albedo: the `Kd` colour times the texture. |
| Encoding | 8 bits with a 1/2.2 gamma, not the piecewise sRGB curve; no tone map. |
| Source vertex colours | Not read. |

Scene-owned bake, visibility, shading and fit settings are described in
[Scene-Files.md](../scene/Scene-Files.md#option-reference).

Another program can read an import file through
[`import_edit.py`](../../../launcher/tools/r3d/import_edit.py) `read`. It prints
the tables as JSON in file order, each key with its value and line, and an array
of tables item by item. `valid` and `error` give the import rules' verdict; an
invalid file still lists its tables. The JSON shape is in the script's header.

```sh
python launcher/tools/r3d/import_edit.py read launcher/demo/bistro/bistro.import.toml --out bistro.json
```

Each tool and its module, `rebake.py` and when to rebake rather than bake in
full, and the triangle-size report are in
[`launcher/tools/r3d/README.md`](../../../launcher/tools/r3d/README.md).
