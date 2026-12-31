# Masked cards

A railing can take hundreds of triangles to model. A flat row of bars can
fit on two. The importer projects the bars onto a fixed quad and stores a
one-bit mask. The renderer draws the lit colour where the bit is set and
leaves the view through the gaps untouched.

![Solid bars project onto a two-triangle quad. Its mask keeps the bars and lets the background show through the gaps.](../images/railing-card.svg)

The [import settings](Mesh-Import.md#cards) control card selection. The
[card reports](Mesh-Import.md#card-reports) list coverage, silhouette and
triangle costs by group.

## What replaces the source

The importer gives each source triangle to at most one replacement. It
removes those faces from the remaining mesh before fitting curves or
simplifying. The full source still casts shadows and bounces light.

1. **Flattened surfaces.** [Signs, walls and dense plants](Flattening.md) leave
   first, where their settings are on.
2. **Rows and lattices.** The importer treats a row of bars or a lattice
   as one unit. It looks for repeated slender bars and regular gaps.
   It projects a welded lattice through its full depth onto one plane.
   For a curved railing it wraps adjoining quads along the bend.
   A grille that barely shifts against its window across probe views
   stays with the window.
3. **Clumps.** The importer replaces a plant modelled leaf by leaf with
   [crossed cards in colour layers](#loose-leaves).
4. **Cut-out materials.** The importer fits [clouds of cards](#leaves-at-different-depths)
   to the remaining faces, favouring visible area across [probes](Mesh-Import.md#probes).
5. **Fully masked parts.** The [alpha mask](Mesh-Import.md#alpha_mask) can
   drop both triangles of a fence even when its texture contains visible
   bars. A cut-out quad counts as masked when it drops either triangle: the
   other alone would draw as a solid wedge. Unclaimed parts get another
   chance, ranked by visible training pixels per drawn triangle within
   `CARD_FALLBACK_SHARE` of the budget.

The importer and camera references identify a `unit` by source object
name and zero-based index within that object. A material match lists
units already taken in `exclude_units`.

## Keeping bars visible

The nearest training view sets the sampling scale. Bar width and page size
limit the texel size. On a unit mask, even one opaque subsample keeps the
texel.

At half resolution, several blocks can have the same coverage. Ordinary
Bayer ordering can break a vertical bar into dots. Breaking ties across
the bars keeps continuous columns at the same coverage.

![Left: source stripes. Middle: Bayer ties produce a checkerboard. Right: ties across the bars preserve stripes at half size.](../images/unit-mask-ties.png)

The importer packs the masks into [MASK1 pages](../../assets/formats/LTEX.md)
with [UV coordinates](../../assets/formats/LUVS.md). Rigid copies of the
same handedness share the shape and pages, with separate baked lighting.
Masked copies also need their texture the same way round.
Cards use mask mips and keep the same triangles at every distance.

## Leaves at different depths

A single plane can show a full crown from the front and vanish edge-on.
The importer fits several fixed planes through the leaves. Each mask
captures foliage near its plane. Together they form a *billboard cloud*.<sup>[[133]](../../Citations.md#decoret-2003)</sup>

![Leaves at three depths become three masked planes. From a second angle the same planes overlap differently and reveal gaps.](../images/leaf-cloud.svg)

If the best **fitted** cloud misses the silhouette threshold in training
views or the available ring of views around the plant, the importer tries
**crossed** planes through the centre. These capture the full depth of
the cluster. Both attempts face the same coverage, spill and silhouette
checks. Accepted cards draw at every distance. An [impostor](Impostors.md)
switches in only when its object appears small enough.

In the [Bistro report](data/bistro-street-fitted-full-cards.csv), fitted
cards cover four ivy objects; seven stay in the rest mesh. Neither the
green nor the orange linden group got cards. For leaves left as geometry,
[alpha filtering](Mesh-Import.md#alpha_mask) drops mostly transparent
triangles. Optional [thinning](Mesh-Import.md#thin) keeps a share of the
remaining pieces and enlarges them to preserve area.

### Plants left without a card

One fit covers all the leaves of a material, and may cover only some of its
plants well enough. Thinning would draw the others as a few enlarged leaves.
`foliage.recover` joins them into clusters within `CARD_RADIUS` of each other
and gives each cluster cards of its own, from up to `CARD_LIMIT` planes,
whatever the other clusters spent. Rigid copies share one set. The cards must
pass the usual checks, draw fewer triangles than the thinned leaves, and be
nearer the source than those in outline and depth, from eyes one object
diagonal away. Otherwise the thinned leaves stay. The ring counts only views
that show the cluster in `MIN_PIXELS` or more, since a ring eye can stand
behind a building.

### Covered branches

The region test cannot see the cover of a leaf that left the mesh for a
card. A simplified probe fit with region visibility checks that cover in
the training and held-out views. It uses the source textures, not solid
rectangles around their leaves.

The test applies to solid object/material parts with at least
`AGGREGATE_PIECES_MIN` separate pieces. Count their pixels without cutouts,
then trace those rays again with cutouts. Cover counts within two cutout
triangle diagonals, not across the scene.

If that cover hides at least `CARD_SEE_THROUGH_MIN` of the pixels, omit
pieces with no visible pixel. One pixel through a gap keeps the connected
stem for ordinary simplification. Leaf selection and thinning stay the same.

## Loose leaves

A potted plant or a tree's crown can be a hundred or more loose pieces, solid
or cut out. Simplification has too few triangles to keep each piece and leaves
scraps. The importer calls such an object a *clump* when four measurements
agree:

| Measurement | Limit |
|---|---|
| Loose pieces | `AGGREGATE_PIECES_MIN` or more |
| Area in pieces that are small beside the object | `SMALL_AREA_MIN` or more |
| Area that faces the object's three main directions | less than `DIRECTED_AREA_MAX` |
| Area in closed solid pieces | less than half |

Built parts face a few ways and leaves face every way, so chairs and railings
stay out. Leaves are open sheets, so loose solids such as goods on a shelf stay
out too. The cut-out leaves of an object that holds a clump, such as the
strands of a hanging plant, form a second clump.

The importer splits a clump into sets of pieces that lie together, halving the
longest side until a set fits one mask (`MASK_TEXELS`) whose texels are a panel
pixel where a camera comes nearest: at the clump's bounding sphere, or farther
off where the camera region ends (`emit.nearest_pixel`). From these finest sets
it goes on to coarser ones, with half as many sets each time, down to one. It
keeps the last whose silhouette is at most `SILHOUETTE_LOSS_MAX` below the best
so far (`clumps.coarsest_alike`). The first that loses more, fails a limit or
drops a copy ends the search. In each set, `UPRIGHT_CARDS` upright planes cross
with one level plane.
On each plane, every colour layer has its own quad, and a texel belongs to one
layer. Each layer gets the share of texels its pieces show from the plane's two
sides, so rare blossoms keep their share. A page draws in one hue, so the
layers have separate pages.

A plane flattens its set, which can move a leaf out into the open, where a near
camera sees a floating block. A connected part of a quad is dropped when more
than `PART_MISSING_MAX` of its view weight sees background.

The planes cross in the plant's own shade. Each texel therefore takes its light
at the piece it shows, once from the front and once from behind. The pieces are
finer than a pixel, so each quad is scaled to their mean in linear light.
Averaged after the gamma, a crown of sunlit and shaded leaves comes out too dark.

Leaves are finer than a pixel, so a clump's silhouette is the share of each
pixel its leaves cover, not a yes or no. That overlap counts what the cards
hide too, so spill has no limit of its own. A copy that no training view sees
takes the cards of the other copies.

A clump is judged from eyes of its own (`probes.object_views`), so the size of
the scene does not change the result. The eyes stand on a grid fixed to the
world, `PROBE_SPACING_NEAR_PLANES` near planes apart, in `EYE_OCTAVES` rings
that start `EYE_DIAGONALS` object diagonals out and double in distance. Where
the camera region is too small for that, they start near enough for the last
ring to begin inside it. Each ring gives each copy at most `OCTAVE_EYES`
training eyes and as many held-out ones, in free space inside the camera region
and aimed at the copy. Coverage, silhouette and the ring's radius all use them.
A group that none of its eyes sees is reported as `unseen` and stays geometry.

For scoring only, `clumps.apart` moves the colour layers of a plane
`LAYER_GAP_STEPS` ray steps off each other. In one plane, a ray that passes a
cut-out texel would step past the other layers too. The baked quads stay in one
plane.

## Card price

First compare silhouettes against the [alpha-tested source](Bake-Method.md#fidelity-against-a-reference).
Coverage measures how much of the source remains visible. Spill measures
how much of the card fills empty space. The importer checks intersection
over union on training views and, when available, a ring of side views.
Material groups must also cover each object they replace.

A group that passes stays a card when its cards draw fewer triangles than
the geometry they replace, counting every copy. That geometry is counted at
its [coarsest floor](Mesh-Import.md#simplify), so the saving is real however
the scene's budget settles. Geometry wins ties, and gets that floor held out
of the shared simplification. A curved railing splits until its panels stay
within 2 px of the outline, or takes its closest split.

A masked quad that wins as geometry, or whose card fails the checks,
keeps its original two triangles and gets a mask sampled at its source UVs.
Any other flat masked unit keeps its card, and so does a masked material
group that wins as geometry, since geometry would fill the openings. For unclaimed rows, the importer can reserve a two-sided
rectangle per visible bar so the shared simplification budget cannot
erase the whole row.
