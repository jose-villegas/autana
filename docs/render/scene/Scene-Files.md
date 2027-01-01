# Scene Files

A scene file holds transformed objects and their components,
optional animators, and ambient and tone-map settings. The offline importer bakes the lit meshes
the scene places ([Mesh-Import.md](../offline/Mesh-Import.md)); the pack build bakes the
[scene entry](../../assets/formats/SCNE.md) it reads at run time.

```toml
tonemap_white = 0.35             # larger is darker

[sky]                            # scene settings, not objects
color = [0.55, 0.68, 0.9]
intensity = 0.9
rays = 48

[ambient]
color = [1.0, 1.0, 1.0]
intensity = 0.06

[bake]
ray_offset = 0.5
colour_merge_step = 6
indirect = { bounces = 2, rays = 64 }

[[objects]]
name = "sun"
rotation = [18.4, -48.7, 0.0]    # pitch, yaw, roll in degrees

[objects.light]
type = "directional"
mode = "baked"
color = [1.0, 0.92, 0.78]
intensity = 3.0

[[objects]]
name = "camera"

[objects.camera]
half_fov_short_tan = 0.62
near_z = 6.0
background = 0x9CC0E6
region = { min = [-1400.0, 20.0, -620.0], max = [1270.0, 1250.0, 550.0] }
[objects.director]
timeline = "../assets/flight"
wrap = "loop"
play = true
bind = { camera = "camera" }

[[objects]]
name = "hall"

[objects.mesh_renderer]
mesh = "hall.import.toml"
variant = "hall_fitted_full"     # a variant with `triangles`, the fit's start
bake = true
visibility = { source = "camera_region", rounds = 160 }

[objects.mesh_renderer.fit]      # fitted to reference renders of the source
poses = { samples = 4, denoise = true }
score = { every_ms = 5000, size = [184, 224] }

[objects.mesh_renderer.fit.optimise]
steps = 2000
batch = 8
laplacian = 10.0
normal_weight = 1.0
surface_weight = 10.0
surface_margin = 0.25
```

## Objects

An object has a unique `name`, a transform, and any compatible component
tables. An object without components can group its children. Each scene
needs a mesh or skinned renderer.

| Rule | Where it applies |
|---|---|
| An object may carry one component of each type. | Every object. |
| An object may carry one renderer. | `mesh_renderer` and `skinned_renderer` share this slot. |
| An animator requires a skinned renderer. | Both components belong to the same object. |
| A camera, light or skinned renderer must be at the root. | Each of these rules applies even on an object with other components. |
| Every animated field has one writer. | All directors and animators in the scene share the field claims. |

| Key | Meaning |
|---|---|
| `parent` | The name of an object listed before this one, whose transform this one's is relative to. Default: none, a root. |
| `position` | Where the object is, in model units. Default `[0, 0, 0]`. |
| `rotation` | `[pitch, yaw, roll]` in degrees, right-handed: roll about z, then pitch about x, then yaw about y. Default `[0, 0, 0]`. |
| `scale` | Per-axis scale, positive on every axis. Default `[1, 1, 1]`. |

| Component | Fields | What it is |
|---|---|---|
| `mesh_renderer` | `mesh`, `variant`, `bake`, `shading`, `visibility`, `fit`, `indirect` | Draws a mesh asset. `mesh` names an import file beside the scene; `variant` chooses its geometry variant. |
| `skinned_renderer` | `mesh`, `variant` | Draws imported albedo with its skin and skeleton, lit at runtime. Takes no `bake`. |
| `animator` | `clips`, `default_clip`, `wrap` | Selects a skinned renderer's clips and playback. |
| `contact_shadow` | `shape`, `strength` | Darkens the ground under a renderer; see [contact_shadow](#contact_shadow). |
| `director` | `timeline`, `bind`, `wrap`, `play` | Plays a timeline on bound objects. See [Director](#director). |
| `light` | `type`, `color`, `intensity`; `mode`; `range`, `inner_angle`, `outer_angle` | A directional, point or spot light; see [light](#light). |
| `camera` | `half_fov_short_tan`, `near_z`, `region`, `background` | The view; see [camera](#camera). Only the active camera renders. |

## What the scene must carry

| A scene with | Must carry | May also carry |
|---|---|---|
| a baked renderer (`bake = true`) | a light (a directional, point or spot object, `[sky]` or `[ambient]`), `tonemap_white` and `[bake]`; the camera `region` for region visibility | `[indirect]`, when a renderer bakes `[bake].indirect` |
| skinned renderers only | nothing | directional lights, `[ambient]`, `tonemap_white` |
| a mesh whose import lists `double_sided` | nothing | the camera `region`: its closed shells keep the skin the region faces ([Mesh-Import](../offline/Mesh-Import.md#materials)) |

The importer rejects a light, `tonemap_white`, a region or `[indirect]` that no
placed renderer reads; `[sky]` and point and spot lights are read only by a bake.

## Option reference

Keys before `;` are required; after it, optional. The import option reference
is in [Mesh-Import.md](../offline/Mesh-Import.md#import-options).

### Scene settings

| Option | Keys | What it does | Default | Option link |
|---|---|---|---|---|
| `[bake]` | `ray_offset`, `colour_merge_step`; `indirect = { bounces, rays }`, `ao = { distance, rays; strength, indirect }` | Scene-wide tracing settings. | Required by a baked renderer. | [bake](#bake) |
| `[indirect]` | `; intensity, albedo_boost` | Sets the appearance of the baked bounced light. | `1.0 each`; rejected unless a baked renderer uses [bake].indirect. | [indirect](#indirect) |
| `[sky]` | `color`, `intensity`, `rays` | Hemisphere light for bakes. | Rejected unless a renderer bakes. | [sky](#sky) |
| `[ambient]` | `color`, `intensity` | Constant linear light for bakes and skinned renderers. | Absent: zero intensity. | [ambient](#ambient) |
| `tonemap_white` | value | Tone-map white point for bakes and runtime lighting. | Runtime default `0` (identity); required by a baked renderer. | [tonemap_white](#tonemap_white) |

#### bake

`ray_offset` starts a tracing ray clear of its source surface. On a reduced
source it is at least the reduction's error, or two shells moved across each
other shadow one another. `colour_merge_step` controls colour merging after
the bake. The image compares albedo with the result of a renderer whose
`bake = true` light is then [fitted](../offline/Appearance-Fit.md).

![Albedo against the fitted bake](../../images/render/import-light.png)

#### bake: indirect

`[bake].indirect = { bounces = K, rays = R }` adds the light that has bounced off
the source, path-traced against the full-detail mesh with the scene's
directional and sky lights as the emitters. Both fields are required when it
is present.

| Field | Meaning |
|---|---|
| `bounces` | How many times light bounces, at least 1. |
| `rays` | Cosine-weighted hemisphere rays for each point. |

`rays` is at least 1. The reference renderer reads
the same settings. A renderer can opt out with [indirect: off](#indirect-off).

#### bake: ao

`[bake].ao = { distance = D, rays = R }` darkens crevices, contact lines and
spots under overhangs. The sky light is blocked by an occluder at any
distance; this counts only hits within `D` model units. It scales the
[ambient](#ambient) light, and with `indirect = true` the bounced
light. The directional and sky lights are untouched. Every baked renderer gets it. How the factor is computed is in
[Bake-Method.md](../offline/Bake-Method.md#local-occlusion-implementation).

| Field | Meaning |
|---|---|
| `distance` | Reach of the occlusion rays in model units, greater than 0. |
| `rays` | Rays per point, at least 1. |
| `strength` | Optional, 0 to 1, default 1: the factor falls as low as 1 − `strength`. |
| `indirect` | Optional, default false: also scale the bounced light. |

Off unless given. A scene that sets it needs something to scale: an
`[ambient]` light, or `indirect = true` with [bounced light](#bake-indirect)
that a baked renderer uses. `reference_render.py`'s `bake` backend reads the same table;
its `mitsuba` backend ignores it. A bake stores one colour per vertex, so a
`distance` much larger than the triangles darkens whole faces around a crease;
a smaller `distance` or a lower `strength` keeps it where surfaces are close
([measured](../offline/Bake-Quality.md#local-occlusion)).

#### indirect

`intensity` is at least 0 and multiplies the bounced light.
`albedo_boost` is greater than 0 and replaces bounce reflectance with
$`\min(\beta a, \max(a, 0.99))`$. The bake stores the result in the same vertex
or face colours as direct light. The reference renderer reads the same table,
so a scene's reference carries its look; `intensity` or `albedo_boost` above 1
trades fidelity to a physical reference for look.

The look against the reference: [Bake-Quality.md](../offline/Bake-Quality.md#indirect-light).

#### sky

`[sky]` supplies coloured hemisphere light; its `rays` are the fixed
cosine-weighted directions each point tests for sky visibility.

#### ambient

`[ambient]` adds constant linear coloured light to baked and runtime skinned shading.
Colour components are finite in 0..1; intensity is finite and nonnegative.

#### tonemap_white

`tonemap_white` $w$ sets the tone map applied to baked and runtime skinned light: radiance $L$
becomes $L / (1 + wL)$ before the gamma, Reinhard's global operator<sup>[[7]](../../Citations.md#reinhard-2002)</sup>
at $w = 1$ and none at $w = 0$.

### mesh_renderer

An example `fit` recipe, grouped below its renderer's `fit` table:

```toml
[objects.mesh_renderer.fit.poses]
samples = 4         # 4 x 4 rays per pixel
denoise = true      # OIDN with albedo + normal guides

[objects.mesh_renderer.fit.score]
every_ms = 5000
size = [184, 224]

[objects.mesh_renderer.fit.optimise]
steps = 2000
batch = 8
laplacian = 10.0
surface_weight = 10.0
surface_margin = 0.25
normal_weight = 1.0
```

| Option | Keys | What it does | Default | Option link |
|---|---|---|---|---|
| `bake: renderer` | `true` | Traces this renderer against its own source. | `false`. | [bake renderer](#bake-renderer) |
| `variant` | name | Chooses a named geometry variant. | Required when the import has variants. | [variant](#variant) |
| `colour_set` | nonnegative integer | Selects an external LCOL set on a colourless mesh. | Mesh-owned colours. | [colour_set](#colour_set) |
| `backdrop` | `true` / `false` | Draws the mesh as a backdrop, so it does not tie with what stands on it. | `false`. | [backdrop](#backdrop) |
| `visibility: camera_region` | `source = "camera_region"`, `rounds` | Keeps triangles visible from any point in the camera's region. | Off. | [visibility: camera_region](#visibility-camera_region) |
| `shading: smooth` | `"smooth"` | Stores baked colour at vertices. | `"smooth"`. | [shading: smooth](#shading-smooth) |
| `shading: flat` | `flat = { fixed = N }` / `flat = { auto = { min, max, area } }` | Stores one averaged RGB565 colour per face. | Off. | [shading: flat](#shading-flat) |
| `fit.poses` | `samples`, `denoise` | Configures reference rendering. | Required in `fit`. | [fit.poses](#fitposes) |
| `fit.score` | `every_ms`, `size` | Configures held-out path scoring. | Required in `fit`. | [fit.score](#fitscore) |
| `fit.optimise` | `steps`, `batch`, `laplacian`, `normal_weight`, `surface_weight`, `surface_margin` | Sets optimiser steps, batch size and loss weights. | Required in `fit`. | [fit.optimise](#fitoptimise) |
| `indirect: off` | `indirect = false` | Bakes this renderer without bounce light. | Bounce light on when the scene recipe is present. | [indirect: off](#indirect-off) |

#### bake renderer

`bake = true` writes this renderer's lit mesh; otherwise it draws the shared
imported albedo mesh. `shading`, `visibility`, `fit`, and `indirect` require
`bake = true`. A baked renderer's transform must be identity. Its output is
`<scene>.<object>.bundle`; an albedo renderer uses `<variant>.bundle`. An import is
packed only through the scenes that place it. The same import can have
independent bakes in several scenes; an albedo renderer's mesh is shared and
may be placed anywhere, by many scenes.

#### variant

`variant` selects a named geometry output from its import.

#### colour_set

`colour_set` is a uint16 index into `<mesh id>.colors`; the
`SCENE_ASSET_COLOUR_SET_OWN` sentinel selects mesh-owned colours. Pack
validation checks ownership, set range, encoding and element count.

#### backdrop

`backdrop = true` is for a ground under the whole scene. The renderer's depth
is stored as if it were twice as far, so surfaces resting on it win out to
about 32 768 times the depth scale, and only what lies beyond twice its
distance stays hidden
([Depth](../frame/Attachments.md#backdrop)).

#### visibility: camera_region

`source` defaults to `"camera_region"`. The region source casts from points in
the camera's `region`. It is the visibility source for probe-fit starts.

`rounds` is how many random tries each triangle gets. A try tests one point of
the triangle plus one for each whole multiple of the mean triangle area of the
source as loaded, so a large face is kept by how much of it shows, not by where a
single point lands.

Each try's points come from a key made of the triangle's corners and the seed.
Removing other faces, as cards do, leaves a triangle's tries unchanged: only
what occludes it changes its verdict.

For a simplified probe fit, [covered branches](../offline/Cards.md#covered-branches)
also face a pixel test against the full source, including cutout textures.

The image is the same import with the cull off above and on below, cropped
where they differ most: without the cull the budget goes to hidden surfaces.

![Visibility cull off against on](../images/import-visibility.png)

#### shading: smooth

Smooth shading bakes one colour per vertex. It is the normal baked mesh form
described in [The baked mesh](../offline/Baked-Mesh.md#clusters-and-the-tree).

#### shading: flat

Flat shading stores one RGB565 colour per triangle. `fixed` uses that many
lighting points per face; `auto` chooses a count from face area. One point lights a face
from one place, so a shadow edge lands on whole faces. A flat bake's sky rays
are the sky light's `rays`; `bake_fidelity.py` scores your own settings.

#### fit

The import must have [`geometry.probes`](../offline/Mesh-Import.md#probes).
The variant's limits cover the fitted rest and its copies. The fit keeps every start triangle.
[Fit stages](../offline/Appearance-Fit.md#stages)

#### fit.poses

`samples` and `denoise` set how the reference renders are traced
([Bake-Method.md](../offline/Bake-Method.md#fidelity-against-a-reference)):

| Field | Meaning |
|---|---|
| `samples` | Rays per pixel along each side, at least 1: `samples`² primary rays per pixel. |
| `denoise` | `true` filters each render with Open Image Denoise<sup>[[143]](../../Citations.md#oidn)</sup>, guided by the pixel's albedo and normal. |

#### fit.score

The first camera with a path supplies the held-out score. Samples start at
`every_ms` and are spaced that far apart. `size = [width, height]` sets the
scoring resolution. Probe faces use `geometry.probes.face`.

#### fit.optimise

`steps` and `batch` set the optimiser's length and poses per step.
`laplacian` keeps each vertex's offset from its neighbours' average close to
the start's, so local detail stays put; `normal_weight` makes
normals agree with the source's, and `surface_weight` keeps the mesh near the source surface, beyond
`surface_margin` local edge lengths from it. Each weighs a term of
[the loss](../offline/Appearance-Fit.md#the-loss); with `shading = { flat = ... }` the fit
is [flat](../offline/Appearance-Fit.md#a-flat-fit).

#### indirect: off

`indirect = false` requires `[bake].indirect` and omits its bounces from this
renderer and its fit reference.

### skinned_renderer and animator

| Option | Keys | What it does | Default | Option link |
|---|---|---|---|---|
| `skinned_renderer` | `mesh`; `variant` | Draws imported albedo with its skin and skeleton, lit at runtime. | Takes no `bake`. | [skinned_renderer](#skinned_renderer) |
| `animator` | ; `clips`, `default_clip`, `wrap` | Selects a skinned renderer's clips and playback. | The import's `source.clips`; no default clip; `loop`. | [animator](#animator) |

#### skinned_renderer

```toml
[[objects]]
name = "subject"
[objects.skinned_renderer]
mesh = "subject.import.toml"

[objects.animator]
default_clip = "idle"
wrap = "loop"
# clips = ["idle", "walk"]
```

The mesh id is the import's variant, as an albedo renderer's is, so every
renderer that places one import shares one mesh and skin; the skin id appends
`.skin` and the skeleton id comes from the imported rig. The mesh holds unlit albedo. `bake` is refused.

#### animator

`clips` defaults to the import's `source.clips`; an explicit list selects the
animator's clips. `default_clip` names one of those clips; absent, nothing plays.
`wrap` is `loop` (default) or `clamp`. Without an animator the skin uses its
rest pose. Each component occurs once per entity.

A director's [clip block track](../animation/Animation-Tracks.md#clip-blocks)
owns clip selection and playback on its bound animator. Runtime animator
setters return false while the director owns `clip`. Scene load reports the
role path, field and clip hash if a clip name cannot resolve.

| Sample | Rule |
|---|---|
| Local clip time | From block start `s` to time `t`, take $`\left\lfloor \frac{\sum(\mathrm{segment\_ms} \times \mathrm{speed\_q16})}{\texttt{ANIM\_PLAYHEAD\_SPEED\_ONE}} \right\rfloor`$ and apply the animator's wrap mode. Each segment has one step speed. |
| Blend-in weight | Divide elapsed time since the block start by the blend length, up to 1. |
| Preceding block during blend | Sample from its own start with the same speed integration. |
| Interrupted blend | Use the immediately preceding block as the blend source. |

Before the first block, the skin uses its rest pose. At each millisecond, seek
matches the director's written values and playback layer state. Seek poses
immediately. The skin palette matches play on frames when its pose tier
poses and on the frame the skin is enabled.

A clip may animate the scale of an entity with children only if its three axes
stay equal (within the scale tolerance) at every key and every cubic tangent.

Child worlds compose as exact TRS only under an even parent scale; pack builds
refuse clips that break this rule.

### Contact shadow

| Option | Keys | What it does | Default | Option link |
|---|---|---|---|---|
| `contact_shadow` | `shape`; `strength` | Gives the object's renderer a [contact shadow](../frame/Contact-Shadows.md). | `shape` is required; `strength` is 0.75. | [contact_shadow](#contact_shadow) |

#### contact_shadow

```toml
[objects.contact_shadow]
shape = "silhouette"
strength = 0.1
```

`shape` is `blob`, `feet` or `silhouette`, the engine's `SCENE_CONTACT_*`
([shapes](../frame/Contact-Shadows.md#choose-a-shape)); `feet` needs a
`skinned_renderer`. `strength` runs from 0, no shadow, to 1 in whole percents.
A mesh whose import packs it as parts or copies is refused: the shadow is sized from one renderer's mesh.

The ground is flat, at the object's authored world height. It stays there when the
object moves, so a floor at another height needs `scene_set_contact()`. Warp is off.

### Director

A director plays a timeline clip from the scene's pack. Its clock and bindings
belong to its object. Different directors can share one clip.

```toml
[[objects]]
name = "shot"

[objects.director]
timeline = "demo"
wrap = "hold"
play = true
bind = { camera = "camera", lead = "subject" }
```

| Key | Meaning |
|---|---|
| `timeline` | The path to a `NAME.anim.toml`, relative to the scene and written without the suffix. |
| `bind` | Track roles mapped to object names in this scene. `lead/head` targets the direct child `head` of the object bound to `lead`. |
| `wrap` | `hold` retains the final frame. `loop` returns to the start at the duration. Default `hold`. |
| `play` | Start playing when loaded. Default `false`. |

A director can drive transforms, camera lenses, skinned animators, constraint
weights, hinge angles and enabled flags. Scene load rejects missing roles,
missing child paths and competing field writers.
Animator roles require both `skinned_renderer` and `animator` on their target.
Author role names in the [keys file](../animation/Animation-Tracks.md#keys-files).

For a flight, bind the camera track to the camera object. The camera can
carry its own director. Held-out scoring samples the first camera with a
bound flight, and camera-region bakes use the first camera's lens and region.

A step track on `ENTY.enabled` switches an object off (0) or on (nonzero).
It is enabled before its first key. Keys must round to distinct milliseconds.
See [Enabled state](Scene-Components.md#enabled-state).

```toml
[[tracks]]
track = "prop"
field = "ENTY.enabled"
interp = "step"
keys = [{ t = 0.0, v = 0.0 }, { t = 0.5, v = 1.0 }]
```

### Editing components

`launcher/tools/scene/scene_edit.py read SCENE.scene.toml` returns each
object's name, parent, transform, components and edit locks. Locks use a
component or `component.field` key, such as `transform` for baked renderers, lights and cameras.

A director also gets `keys_file`: the absolute path of the `.keys.toml` its
timeline plays, or null for a `.glb` or `.fbx` clip. It is read only: `set` and
`add-component` refuse it.

The path is not checked to exist. A timeline whose `.anim.toml` does not read
refuses the read, as the bake refuses it.

| Command after `scene_edit.py` | Effect |
|---|---|
| `set SCENE.scene.toml --set NAME.COMPONENT.FIELD=VALUE` | Set a TOML value. Use `NAME.transform.position` for position. |
| `add-component SCENE.scene.toml NAME COMPONENT` | Add a component table containing the supplied fields. Pass `--set COMPONENT.FIELD=VALUE` for required fields or overrides. The loader supplies defaults. |
| `remove-component SCENE.scene.toml NAME COMPONENT` | Remove the specified table. |

Edits preserve comments and restore the file when validation rejects the
result.

### Editing probe settings

`read-probes` returns JSON with `file`, `valid`, the loader's `error` or null,
and `keys`. Each entry gives the `key`, its `value` and one-based `line` (both
null if omitted), and its `default`. Spacing is `"automatic"` when the editor
cannot compute it from the camera region.

```sh
python launcher/tools/scene/scene_edit.py read-probes room.probes.toml --out room.json
python launcher/tools/scene/scene_edit.py set-probes room.probes.toml --set spp=8 --remove spacing
```

Omit `--out` to print the JSON. Repeat `--set` and `--remove` to change values
or restore [baker defaults](../offline/SH-Probes.md) in one edit. The loader
checks the result before the editor replaces the file.

### Constraint

An object can have one position constraint and one aim constraint.
See [Constraint](Constraint.md) for a copyable example, fields and defaults.

| Timeline field | Sample |
|---|---|
| `CPOS.weight` | Position constraint influence. |
| `CAIM.weight` | Aim constraint influence. |
| `CPOS.weight<i>` | Relative influence of the indexed position source. |
| `CAIM.weight<i>` | Relative influence of the indexed aim source. |

Directors write constraint weights using float curves. Source index `i` is below `SCENE_CONSTRAINT_SOURCES_MAX`.
A track naming a source index absent from its scene row fails load and reports the field.

### Hinge

Scene loading binds the hinge to the authored local pose. The driver turns
the object about its unit axis. Bounds are in radians and the starting angle
defaults to zero.

```toml
[objects.hinge]
axis = [0, 0, 1]
min = -1.2
max = 1.2
angle = 0.0
```

A director can drive the angle with a float curve. Bind the track role to
the hinge object.

```toml
animation = "joint_motion"

[[tracks]]
track = "joint"
field = "HNGE.angle"
interp = "linear"
keys = [{ t = 0.0, v = 0.0 }, { t = 0.5, v = 1.2 }, { t = 1.0, v = 0.0 }]
```
A hinge claims position and rotation. A constraint on the same object
fails load naming `HNGE.angle`. Constraint input paths must be free of hinges.

### Light options

| Option | Keys | What it does | Default | Option link |
|---|---|---|---|---|
| `light` | `type`, `color`, `intensity`; `mode`; `range`, `inner_angle`, `outer_angle` | A directional light, realtime or baked; a point or spot light, baked. | Directional, white, intensity 1, realtime. Point and spot require a range. Spot also requires cone angles. | [light](#light) |

#### light

`mode` is `"realtime"` by default or `"baked"`. Realtime lights stay out of
surface and probe bakes. A baked directional light contributes at runtime
only when the scene has no probes.

| `type` | Placed by | Keys besides `color`, `intensity` | Modes |
|---|---|---|---|
| `directional` | its rotation: the light shines from the object's +Y axis turned by it | none | realtime, baked |
| `point` | its position | `range` | baked |
| `spot` | its position, shining along its −Y axis turned by its rotation | `range`, `inner_angle`, `outer_angle` | baked |

```toml
[[objects]]
name = "lamp"
position = [0.0, 2.5, 0.0]

[objects.light]
type = "spot"
mode = "baked"
color = [1.0, 0.9, 0.7]
intensity = 4.0
range = 6.0          # world units; the light reaches zero there
inner_angle = 20.0   # degrees from the axis: full light inside
outer_angle = 35.0   # degrees: no light outside
```

![A floor, a box and a pillar baked under a warm point light and a cool spot: each casts a hard shadow, the spot inside its cone](../../images/render/light-point-spot.png)

A point or spot light falls off by inverse square to zero at `range`; a spot
fades from `inner_angle` to `outer_angle`. The formula is in
[Bake-Method.md](../offline/Bake-Method.md#point-and-spot-lights). The keys follow
glTF's punctual lights<sup>[[147]](../../Citations.md#khr-lights-punctual)</sup>.

| Rule | Refused otherwise |
|---|---|
| a point or spot light is `mode = "baked"` | realtime: only directional lights light movers at runtime |
| `range` > 0 | zero or negative |
| 0 ≤ `inner_angle` < `outer_angle` ≤ 90 | any other pair |
| a point or spot light has no `parent` | a parent: the bake places a light by its own transform |
| a point or spot light is read by a baked renderer | a scene with no baked renderer: nothing reads the light |

Point and spot lights stay out of the scene's runtime lights. Their light is in
the baked colours, and skinned renderers see it through the scene's probes; a
scene without probes gives them none of it.

A directional light's position and scale do not matter. The lights a bake sees
are the light objects with `mode = "baked"` in file order, then `[sky]`, then
`[ambient]`. Every light from an object is a point source, so its shadows are
hard. A double-sided face is lit on both sides and keeps the brighter.

### Camera options

| Option | Keys | What it does | Default | Option link |
|---|---|---|---|---|
| `camera` | `half_fov_short_tan`, `near_z`, `region`, `background` | Defines the scene view. | Lens tangent `CAMERA_HALF_FOV_SHORT_TAN`, near plane `CAMERA_NEAR_Z`, black background. | [camera](#camera) |

#### camera

A scene may hold many cameras; only one renders at a time, the active one
selected by `camera_activate()`. Camera-region visibility and fitted variants
read the scene's first camera. A region on any other camera is refused because
no bake step reads it.

| Key | Meaning |
|---|---|
| `region = { min, max }` | the box the camera may occupy. Region visibility casts from random points inside it. A sealed import's probes, and the ones that cull a fitted rest's finest triangles, stand in it. |
| `background` | 0xRRGGBB, default black: the colour a pixel no mesh covers shows, on the panel and in the source reference |

The camera looks down its own -z in the source frame. The pack carries its
transform in the [engine frame](../offline/Mesh-Import.md#the-offline-tools).
