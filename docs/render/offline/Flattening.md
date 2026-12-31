# Flattening

Much of a scene has detail but little depth: a signboard, a house front with its
windows, the leaves of a clipped hedge. The importer can draw such a surface as a
picture on a few triangles, which leaves the budget to what shows an outline or
real depth.

Three [import settings](Mesh-Import.md#geometry) do this, each off by default.
They judge shape and look, so there is no list of names to keep. They look from
the [probes](Mesh-Import.md#probes): sample viewpoints the importer spreads over
the space the camera can reach.

| Setting | Takes | Draws it as | Its limits are in |
|---|---|---|---|
| [`pictures`](#signs) | A sign, a poster, a street plate | Its outline with a picture of its face | [`source/pictures.py`](../../../launcher/tools/r3d/source/pictures.py) |
| [`walls`](#walls) | A whole front: windows, blinds and lettering included | Its outline with a lit picture | [`source/walls.py`](../../../launcher/tools/r3d/source/walls.py) |
| [`bodies`](#dense-plants) | A clipped hedge, a potted ball | A closed shape that repeats a picture of its leaves | [`source/bodies.py`](../../../launcher/tools/r3d/source/bodies.py) |

```toml
[geometry]
probes = {}                        # all three need it
alpha_mask = { keep_alpha = 0.5 }  # for bodies, with a scene camera
pictures = true
bodies = true
walls = { texel = 8.0 }            # one texel is 8 source units long
```

## What becomes of a surface

```mermaid
flowchart LR
    S(["A surface of<br/>the source"]) --> P["1 · A flat print<br/>on its own<br/>thin board?"]
    P -- yes --> Pic(["Picture"])
    P -- no --> W["2 · Part of<br/>a large upright<br/>front, or set<br/>into it?"]
    W -- yes --> Wall(["Wall picture"])
    W -- no --> B["3 · A cut-out<br/>plant as good<br/>as solid?"]
    B -- yes --> Body(["Closed body"])
    B -- no --> C["4 · Bars or<br/>leaves a card<br/>shows well,<br/>and cheaper?"]
    C -- yes --> Card(["Card"])
    C -- no --> L["5 · A flat cut-out<br/>on a wall of<br/>step 2?"]
    L -- yes --> Print(["Printed on<br/>that wall"])
    L -- no --> T(["Triangles"])
    classDef ask fill:#3d6b8a,color:#fff
    class P,W,B,C,L ask
```

[`source/selection.py`](../../../launcher/tools/r3d/source/selection.py) asks in
this order, and a triangle belongs to the first rule that takes it. A rule whose
setting is off is skipped.

| Step | Leaves alone |
|---|---|
| 1. Pictures | Bars and lattices, which may become cards |
| 2. Walls | Pictures, and all that a cut-out material's cards or a leafy clump's may replace |
| 3. Bodies | Pictures and walls, and materials named in `cards.never` or `cards.always` |
| 4. [Cards](Cards.md#what-replaces-the-source) | Bodies, and bars a wall took part of |
| 5. Lettering | What any step above took |

What is left may become [curves](Mesh-Import.md#curves) or be
[thinned](Mesh-Import.md#thin), and is simplified to the budget.

## What it saves

Bistro's street, baked twice with the same allowed error: with the three
settings, and without them. The error is a distance in the shape. It says nothing
of lettering or of light, so the same error is not the same picture.

![A gallery's sign on a house front: the source, the street without the three settings and with them](../../images/render/flattening-sign.png)

Without them, the sign's lettering is gone, its window has collapsed and the
pier beside it is bent. With them all three hold, and the
[losses](#what-you-lose) show at the right.

Above each picture is the count of triangles its view draws: fewer with the
settings, at the sign, the [balcony](#walls) and the [hedge](#dense-plants).

- **At the street's triangle limit** the side without the settings would have to
  allow a larger error, and look worse than it does here.
- **The three settings changed together**, so the counts do not say what one of
  them saves. What none of them takes goes on to the cards and the simplifier.
- **The pictures** show both streets before the
  [appearance fit](Appearance-Fit.md).

[`flattening_figures.py`](../../../launcher/demo/bistro/flattening_figures.py)
draws them and counts the triangles.
[`flattening_start.py`](../../../launcher/demo/bistro/flattening_start.py) bakes
the street without the settings, at the error the shipped one settled on.

### On the board

Both streets with their textures and coarser levels, drawn at half the panel's
width and height and held still at the three places:

![Bars for the balcony, the hedge and the sign, without the three settings and with them: the triangles in the clusters kept and the time of a frame](../../images/render/flattening-board.png)

Look at the right-hand bars: with the settings a frame takes a little less time
at all three places. The left-hand bars change little, and the balcony's is even
slightly longer. At one allowed error, what the settings mostly buy is the look
above.

The left-hand count is not the one above the pictures. The board counts every
triangle in the [clusters](../frame/Culling.md), or groups of triangles, that it
keeps, even those that face away or lie off screen, and draws coarser levels far
away. The pictures' labels count the triangles in view, all at the finest level.
[`board_pairs.py`](../../../launcher/demo/board_pairs.py) draws the plot from a
capture that [`board_pairs.sh`](../../../launcher/demo/board_pairs.sh) makes.

## What you lose

| Loss | Why |
|---|---|
| Relief | A picture is flat: frames, sills and panes share one plane, which shows close up and at a slant. The bars before the gallery's window end up as a print on it. |
| Light | A wall's light and shadows are printed in its texels. A sign or a plant holds its light at its corners, so a shadow's edge across it blurs. |
| Sharpness | Nearer than the distance its texels were sized for, a picture shows them. |
| Coarser levels | Its triangles are the same at every distance ([levels](../frame/Levels-of-Detail.md)). |

| Picture | Length of a texel |
|---|---|
| Sign | A drawn pixel where a probe sees it nearest; up to `PLAIN_TEXELS` of them on a plain back |
| Wall | `texel` |
| Lettering on a wall | `PRINT` of the wall's texel |
| Plant | A drawn pixel at `CLOSE` near planes |

A drawn pixel is one of the picture the renderer's fit is scored in, or of the
panel for a renderer without a scored fit.

### Pages

Pictures are tiles on [INDEX4 pages](../../assets/formats/LTEX.md) of at most
`PAGE_SIDE` texels a side
([`picture_pages.py`](../../../launcher/tools/r3d/texture/picture_pages.py)).
A larger sign gets longer texels; a larger wall is cut into more tiles.

A mesh draws `R3D_TEXTURE_MATERIALS_MAX` pages and textured materials at most
([`r3d_texture.h`](../../../launcher/main/render/texture/r3d_texture.h)). Past
that the bake stops and asks for a longer `walls.texel`.

The pages travel in the mesh bundle and the texture stage writes them, with or
without a `<scene>.textures.toml` row. It stops the bake if one of their
triangles would draw plain or give way to a coarser level.

## What the bake reports

| Log line | What it says |
|---|---|
| `picture: OBJECT / MATERIAL: ...` | A face that left the mesh: triangles before and after, texels, loss, and what became of its board |
| `pictures: ... kept in the mesh: ...` | How many faces each [reason](#why-a-sign-was-left-alone) kept |
| `wall: ... texels, ... triangles` | A front that was taken |
| `wall kept as mesh: ... seen front ... back ...` | A front refused for the share of it the probes see from each side |
| `wall: cut-out ...`, `wall: hides ...` | Lettering printed on a wall, and curtains gone behind one |
| `body: {...}` | A plant shape, taken or not: `overlap`, `triangles`, `pixels_off`, `kept` |

For signs the log only counts the reasons. Each face's row, with its object,
measurements and reason, is in `mesh_report["pictures"]` of the geometry that
`bake_geometry()` in [`mesh_import.py`](../../../launcher/tools/r3d/mesh_import.py)
returns.

## Signs

Without `pictures`, a sign has one colour a corner on a simplified board, and its
lettering is gone, as on the [gallery's sign](#what-it-saves).

### How a sign is found

A face is one connected flat piece with a texture, at least `SHARE` of its
object's surface. These are the main tests; the [reasons](#why-a-sign-was-left-alone)
list them all:

- It is flat to a drawn pixel where a probe sees it nearest.
- Its object is a board around it: no deeper than `BOARD_DEPTH` of the face's
  short side, with the face at least `OUTLINE` of its outline seen head-on.
- It does not repeat its texture, and the texture cuts no holes in it.
- One colour in its place would lose more than `PLAIN_LOSS`.

### What happens to the board

Print and board go onto one plane, whole. The print can then neither flicker
against its board nor sink into it.

- **Edge:** where a probe sees the board's depth as more than a switch between
  [levels](../frame/Levels-of-Detail.md) may show, each side stays on its own
  plane with plain sides between them, unless that takes more triangles than its
  whole object simplified. Otherwise the board is flat.
- **What goes:** the part the face is on, the parts that close around it and
  those within their outline.
- **Both sides:** a flat board seen from both sides has a picture on each, half
  way through it; otherwise its one picture lies on its front. Several prints on
  one side are one picture.
- **Brackets:** a part that stands off stays a mesh. Its end is carried to the
  board's plane and the triangles that reach it are held there.
- **Thin objects:** one no deeper than a drawn pixel goes onto its picture
  whole.

This holds within one object. Two objects less than one
[depth step](../frame/Attachments.md#depth) apart can still flicker, such as a
small sign close in front of a curtain; a step spans more the farther away it is
seen. A sign that lies in a wall the importer took is safe: the wall is cut out
around it.

Each picture is single-sided and counted in the budget. A vertex holds its mean
colour under the scene's light, and the page holds the pattern over that mean in
each channel.

Letters fixed straight to a front are not a board. They are the wall rule's:
see [Lettering on a wall](#lettering-on-a-wall).

### Why a sign was left alone

A face smaller than `SHARE` of its whole source object, or without a texture, has
no row at all. A sign modelled as part of a building is usually such a face: make
it an object of its own. For the others, `reason` says what kept them:

| Reason | What it means |
|---|---|
| `unseen` | No probe sees it. |
| `no board` | Its object is deeper than `BOARD_DEPTH` of the face's short side: a column, a curtain, a room. |
| `a part` | It covers less than `OUTLINE` of its object seen head-on: one pane of a window. |
| `repeats` | It shows more than one of its texture. |
| `not flat` | It bends by more than a drawn pixel at the nearest view. |
| `small` | It is too small at the nearest view to hold a tile. |
| `cut out` | Its texture cuts holes into it. |
| `one colour` | One colour in its place loses no more than `PLAIN_LOSS`; vertex colours show it. |
| `mixed edge` | A probe sees its edge, and that is of more than one material. |
| `more triangles` | Even flat, its board takes more than its whole object simplified. |
| `has a hole`, `more than one part`, `outline crosses itself`, `no area` | Its outline is not one plain loop. |
| `in a unit` | It holds bars or a lattice, which may become a card. |

A face can also become a picture while its board stays a mesh. Its reason then
starts with `no flat board:`, followed by one from above or one of these:

| Reason | What it means |
|---|---|
| `faces apart` | The board has faces that look more than two ways. |
| `another board's` | The board reaches into another. |

## Walls

A wall is a connected upright stretch in one plane, whatever objects it is built
from. Its outline is a drawn pixel off at most where a probe is nearest.

![A corner house with a balcony: the source, the street without the three settings and with them](../../images/render/flattening-balcony.png)

With `walls` the round window, the white house's windows and the stone edges of
the brick house are back. The dark shop front at the bottom gains nothing: its
panels blur, and its round vent, still a disc without `walls`, is only spots.

| Part | What becomes of it |
|---|---|
| Panes, blinds and frames the outline closes around | Go with the wall, each part whole |
| A cut-out behind the wall, such as a curtain in a window | Shows in the picture and leaves the mesh, unless a card may replace it |
| A door or a closed shop entrance, open to the ground in the outline | Goes with the wall when what closes it lies no deeper than `BEHIND` |
| A part that sticks out | Stays a mesh, whole |
| A part that something staying a mesh meets in front of the wall | Stays a mesh too, unless that thing also reaches back to the wall there: then printing the part flat opens no gap |
| A passage a sight line runs through, an entrance set deeper | Stays open |
| A sign that `pictures` took | Keeps its place, cut out of the wall |

Walls of one main material share pages. A door has tiles of its own, so a dark
one can go on another page than the light stone around it: a page has 16 colours.

### What stays a mesh

- a stretch under `LEAST_AREA` square texels, or under `LEAST_TRIANGLES`
  triangles with all it would take
- a stretch that is mostly gaps
- one the probes hardly see from the front, or see too much of from behind: a
  barrier, a screen

Only the last has a line in the bake log.

A front is not always taken whole: a window surround, an open shutter or a deep
shop entrance can stay partly or wholly triangles beside its wall's picture.

Every length in [`source/walls.py`](../../../launcher/tools/r3d/source/walls.py)
counts in texels. A shorter `texel` therefore makes a sharper picture on more
pages, and also takes smaller fronts, and less of what lies in front of or
behind them.

### Lettering on a wall

Cut-out lettering that lies flat on a wall is printed on it, on tiles of its
own with a finer texel. It needs all of this:

- It faces the wall's way, at most `LAYER` in front of it.
- What shows of it lies inside the wall's outline.
- Each piece covers `SEED_AREA` square texels or more.
- Nothing else took it: [cards](Cards.md) choose first.

Letters modelled as solid shapes go with the wall as its frames do, in the
wall's own texel. Letters on a board of their own are a [sign](#signs).

## Dense plants

`bodies` takes the plants that are as good as solid before the cards and the
thinning see their leaves. A hedge or a potted ball becomes its footprint, holes
included, raised along its outline from the side.

![A clipped hedge on a pavement: the source, the street without the three settings and with them](../../images/render/flattening-hedge.png)

Without `bodies` the simplifier gets this hedge as loose leaves, and at the
street's error it leaves large shards. Some of the street's other hedges become
cards.

The shape alone decides:

| Question | Answer |
|---|---|
| What is a plant? | An object's part in one cut-out material, in `AGGREGATE_PIECES_MIN` ([`thin.py`](../../../launcher/tools/r3d/thin.py)) loose pieces or more |
| When does it leave? | When a raised footprint overlaps its outline by `OVERLAP`, over views from above and around; an airy plant stays with the [cards](Cards.md) |
| Which shape wins? | The one with the fewest triangles whose outline is within `SPARE` drawn pixels of the best one's at `WALK` near planes; rigid copies share it |
| Where does it end? | Where a pot hides the plant; it has no underside, and with the renderer's `visibility` on, faces hidden from the whole camera region are left out |

The faces repeat one square picture for each leaf material, quilted from patches
of the plants' own leaves. It has a page to itself, because the renderer repeats
a page only as a whole. The loop around a shape is a whole number of pictures.

The picture's mean is 1 and a vertex holds the light and colour of the leaves in
front of it, so the picture's coarser mips keep the colour.

A plant also stays in the mesh if one of its copies leans, or if it is so large
that its views would take more than `VIEW_RAYS` rays; the log line says so for
the second.
