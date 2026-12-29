# Baked Mesh

The mesh a bake writes and a renderer reads: its clusters and tree, and the
meshlets the clusters are. Its entry is [LMSH](../../assets/formats/LMSH.md); a shared shape's
colours are [LCOL](../../assets/formats/LCOL.md) sets. How a mesh is made is
[Mesh-Import.md](Mesh-Import.md); drawing it is [Mesh-Rendering.md](../Mesh-Rendering.md).

Card shapes carry [LUVS](../../assets/formats/LUVS.md) page coordinates and
[MASK1 LTEX](../../assets/formats/LTEX.md) masks beside their mesh. Each page
has its own clusters; chart zero names the page and every triangle uses it.

Cards use corner colours through LCOL and have no coarser levels. Loading a
renderer whose LUVS names MASK1 opens its textures automatically,
including carved copies identified by their shape id.

## Clusters and the tree

Triangles group into **clusters**, the leaves of a tree rooted at `nodes[0]`:
one box test culls a subtree. Positions are `int16`, `position_scale` per unit.

![A baked mesh's clusters, then the tree level by level with one root-to-leaf path bold](../../images/render/baked-mesh-tree.webp)

*Clusters, then each level's boxes with one root-to-leaf path bold.*

![The first leaves' clusters as runs of the triangle and vertex arrays](../../images/render/baked-mesh-ranges.png)

*A cluster owns a run of each array and indexes only its own vertices.*

A vertex carries one sRGB colour, baked light times albedo. With
`shading = { flat = ... }` each triangle instead has one RGB565 colour
(`light.face_colours()`) averaged over the points `shading.flat` sets, and
vertices weld by position alone.

A point where two colours meet stores a vertex for each, and a meshlet holds few vertices, so many small colour
steps make many small clusters. For the fitted renderers a scene's `<scene>.weld.toml` names, the levels bake first
draws the colours that meet at a point as one where every channel spans at most 16 of 255
([`colour_steps.py`](../../../launcher/tools/r3d/lod/colour_steps.py)). They take the middle, so no channel moves by
more than 8, one RGB565 step of red or blue. Textured triangles keep their light.

## Meshlets

Clusters are meshoptimizer's **meshlets**<sup>[[11]](../../Citations.md#meshoptimizer)</sup>:
at most `geometry.meshlet_triangles` (4 to 256, default 32) of one sidedness.
The finest clusters' tree is built over their boxes by the surface area heuristic<sup>[[130]](../../Citations.md#macdonald-1990)</sup>:
a split is kept when the boxes' area-weighted cluster tests, plus `NODE_TEST_COST`
in [`cluster_tree.py`](../../../launcher/tools/r3d/cluster_tree.py), come below testing the run as one leaf;
a run over `LEAF_TRIANGLES` triangles always splits.
The binary splits then collapse into nodes of up to `R3D_LIT_NODE_CHILDREN_MAX` children;
a subtree past `R3D_LIT_TREE_DEPTH_MAX` is built again by median splits within the levels it has left, and the bake log says so.
Coarse clusters hang in runs under nodes of their own.

![The clusterizer cutting a small flat patch into meshlets, one per step](../../images/render/meshlet-build.webp)

*The importer's clusterizer call on a flat patch, limit 16: whole meshlets in
emitted order, since meshoptimizer has no per-triangle hook.*

![Clusters painted by the meshlets debug view](../../images/render/sponza-view-meshlets.png)

![Clusters and submitted triangles against the meshlet size](../../images/render/meshlets/meshlet-size-trade.png)

Culling clusters about halves the triangles submitted and takes roughly a
third off the frame. Meshlets of 16 and 32 tie; 64 loses, because its coarser
boxes let through more triangles than its fewer culls save. Each size on the
board, against submitting every cluster:

<!-- generated: meshlet-sizes sha256=7b9138a62b58e43fbb9da4dd918030b2d9994d8c7af7375db57f1d0603b659f3 -->
![Frame cost by meshlet size](../../images/render/meshlets/meshlet-sizes.png)

<details><summary>Meshlet sizes on the board</summary>

| Row | Clusters | Vertices/triangle | Mean submitted triangles | Cull ms | Transform ms | Draw ms | Frame ms |
|---|---|---|---|---|---|---|---|
| cull off | 605 | 1.040 | 16929.0 | 0.34 | 5.70 | 48.46 | 57.28 |
| meshlets of 16 | 1290 | 1.166 | 8082.3 | 0.94 | 3.62 | 32.98 | 40.36 |
| meshlets of 32 (shipped) | 605 | 1.040 | 8652.7 | 0.60 | 3.24 | 33.89 | 40.57 |
| meshlets of 64 | 296 | 0.959 | 9529.5 | 0.43 | 3.17 | 35.45 | 41.67 |

</details>
<!-- /generated: meshlet-sizes -->

The `meshlet-sizes` chart and rows are generated from each size's own suite capture and
regenerated bake. The [meshlet capture recipe](../../../launcher/tools/render/README.md#meshlet-size-captures)
owns preparation, capture validation and refresh commands.

Meshlets share vertices, so a frame transforms fewer than with tree-cut
leaves. The draw order they set decides depth ties, a fraction of a percent of
pixels. Levels of detail on them: [frame/Levels-of-Detail.md](../frame/Levels-of-Detail.md).
