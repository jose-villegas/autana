# Depth and Attachments

What a draw writes per pixel besides colour: the depth buffer every draw
tests, and the attachments a view asks for.

## Depth

The depth buffer holds 16-bit inverse depth: a point at view depth $`z`$
stores $`\mathrm{R3D\_DEPTH\_NEAREST}\cdot d_{near}/z`$, larger when nearer.
Inverse depth interpolates linearly across the screen, so a span steps it
with one add per pixel.

Two surfaces a gap $`h`$ apart, seen from height $`H`$ above them at view
depth $`z`$, are this many steps apart:

```math
N = \mathrm{R3D\_DEPTH\_NEAREST}\cdot\frac{d_{near}\,h}{H\,z}
```

Below one step they tie, and which one shows flips as the camera moves.

$`d_{near}`$ is fitted each frame, apart from the clip plane:

| Step | Owner | What it does |
|---|---|---|
| Cull every instance | `raster_draw()`, `raster_census()` | all lists first, so every instance draws with one scale |
| Bound each kept cluster | `r3d_pipeline_cull()` | the least view depth of its box inside each frustum plane it crosses, the best of them (`box3f_plane_distance_min_inside()`) |
| Bound each kept curve | `r3d_pipeline_fit_curves()` | the same bound for each curve box in the frustum, since curves draw after the clusters with the same scale |
| Fit | `raster.c` | the least bound, `inverse_depth_scale_fit()`: down to a power of two, never under `near_z` |
| Draw | `r3d_lens_set_depth_near()` | each instance's lens encodes with it; the clip plane stays `near_z` |
| Decode | `raster_depth_near()` | the scale the picture was drawn with, for readers of depth |

The bound looks only at the part of a box the frustum keeps. A cluster as
large as a ground square reaching behind the eye still bounds the nearest
ground the picture can see.

The scale is stored beside the census list, so a draw at another render
size encodes with the census's. Snapping to a power of two keeps it still
while the bound drifts, so ties do not flip from frame to frame.

### Backdrop

A ground under the whole scene lies a few units below surfaces that sit on
it, too few steps apart from far or high up. A backdrop renderer encodes its
depth with $`d_{near}`$ times `R3D_BACKDROP_DEPTH_GAIN` (½), as if it were twice
as far as it is (set where `raster.c` gives each instance its depth scale):

| A surface on the ray, against the backdrop | Shows |
|---|---|
| In front of it | the surface, by at least a factor of two in stored depth |
| Up to twice its distance | the surface |
| Beyond twice its distance | the backdrop |

The ratio holds at every distance, where a fixed gap under the ground does
not. The encoding keeps the two a whole step apart while the backdrop is
nearer than $`(1 - g) \cdot 65535 \cdot d_{near}`$, with $`g`$ the gain:
about 32 768 $`d_{near}`$. Past that they can round to the same step. A fill
may write up to `R3D_SPAN_DEPTH_DRIFT` codes above the encoding, so across a
large triangle the guarantee is the encoding's, not every pixel's. The
backdrop still bounds the fit like any instance, so its stored depth stays
within 16 bits.

Readers of the depth buffer see a backdrop pixel at twice its distance:

| Reader | What it sees |
|---|---|
| Frame generation | the backdrop moves with half its parallax in a generated frame |
| Contact shadows | nothing changes: they refuse only nearer depths, and a backdrop's is farther |
| Development line overlay | lines up to twice the backdrop's distance behind it show |
| Upscale | nothing changes: it tests only for empty pixels |

Looking down from 26 m, the nearest roof is metres away while `near_z` is
6 cm. The fitted scale gives the street about a hundred times the steps. Below,
the same six frames have depth scaled by `near_z` (top) and by the fit
(bottom). On top, a ground square 2 to 7 cm under the street shows through
as dashes that come and go.

![Six consecutive frames of a street seen from above: with depth scaled by near_z the ground under it flickers through as grey dashes; with the fitted scale it does not](../../images/render/depth-fit-bistro.png)

`render.depth_fit = 0` encodes with `near_z`, for comparisons.

## Attachments

A raster's picture is a render target
([gfx/Targets-and-Modes.md](../../gfx/Targets-and-Modes.md#render-targets)):
colour and depth, then any further attachment the caller lists in
`raster_t.attachments`.

- An attachment with pixels is carved from the scratch block at the drawn
  size, so a picture drawn at a new size carves anew, and none keeps pixels
  from one picture to the next.
- A view with `format == 0` reserves no scratch pixels.
- A development build's render context sizes its scratch for one debug
  view's pixels from the first frame, so showing a view takes no larger block.
- One whose `clear` hook is NULL is not cleared. Depth and tiles have NULL
  clear hooks and use only colour and depth in their `show` hooks.

```mermaid
flowchart LR
    Begin["begin<br/><i>once per picture</i>"] --> Draw["draw each instance<br/><i>colour, depth, and the span writer<br/>an attachment chose for it</i>"]
    Draw --> Show["raster_show()"] --> Upscale["raster_upscale()"]
```

| Hook | When | What it may do |
|---|---|---|
| `clear` | the first instance of a picture, on its rows | start its pixels; the only hook colour and depth have |
| `begin` | once per `raster_draw()`, before anything is drawn | read the `const render_view_t*` and the instances, keep its own state |
| `writer` | once per instance | return a span writer, or none. The fill calls every writer after each span's colour and depth, with the span's depth, so each writes where that triangle won. With none, the fill runs exactly as without attachments, and the writers' code sits apart from it |
| `curves` | in place of the thin curves' own draw; development builds | draw them, to the same pixels, and write its map with them: curves call no span writer |
| `show` | `raster_show()` | paint the colour from it |

A writer finds the pixels its triangle won by their depth equalling the
triangle's, so where two instances meet at exactly the same depth the pixel
takes the later one's write.

A writer sees depth and one value per instance, or its base plus the mesh
cluster or triangle index, as its `r3d_span_writer_t.step` says.

### Meshlet IDs

`raster_meshlets_view()` keeps a 16-bit map, its IDs distinct per draw for
up to 65535 clusters.

The meshlets view along the same flythrough, one hue per cluster:

![The meshlets view along a flythrough](../../images/render/sponza-meshlets.webp)

| Hook | Meshlets |
|---|---|
| `clear` | Zeroes the map |
| `begin` | Resets its next ID to one before each draw |
| `writer` | Reserves each instance's cluster count and writes the reserved base plus the mesh's cluster index |
| `show` | Maps IDs to hues through a multiplicative hash; zero takes the clear colour |
