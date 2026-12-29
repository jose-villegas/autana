# Building a Scene

Start here to put a 3D model on screen: import a mesh, place it in a scene
file, light it, add a camera, and draw what the scene says. The rest of this
folder explains each step in depth; the [index](README.md) lists it. For the
shell's frame ownership see [Firmware](../firmware/README.md).

```mermaid
flowchart LR
    Model["Source model<br/><i>zipped OBJ</i>"] --> Import["Import file<br/><i>.import.toml</i>"]
    Import --> Scene["Scene file<br/><i>.scene.toml</i>"]
    Scene --> Bake["mesh_import.py"]
    Bake --> Meshes["Baked meshes<br/><i>name.bundle</i>"]
    Meshes --> Pack["build_pack.py<br/><i>one pack per scene:<br/>its entry, meshes and clip</i>"]
    Scene --> Pack
    Pack --> Draw["Your app<br/><i>scene_load(), camera_activate()</i>"]
```

You need the Python environment in
[`launcher/tools/r3d/README.md`](../../launcher/tools/r3d/README.md) and a host
C compiler for the [render harness](../tools/Render-Harness.md).

## 1. Import a mesh

An import file describes geometry: its source model and the name its mesh
takes in the pack.

```toml
[source]
path = "hall/hall.obj"           # relative to this file
credit = "Hall, by A. Modeller, CC BY 4.0."

[output]
name = "hall"                    # the mesh's asset id in the pack
```

See [source](offline/Mesh-Import.md#source) for where source files live and how to pull them with Git LFS.

With only these it imports the mesh as authored: its triangles, with each
vertex coloured by its material's albedo and no light. Geometry options such as
`simplify`, `thin` and `alpha_mask` stay with this file. The scene owns light,
camera visibility, fit and its baked output.

## 2. Place it in a scene

A scene file lists objects, each with a transform and one component. A mesh
renderer points at the import file:

```toml
[[objects]]
name = "hall"

[objects.mesh_renderer]
mesh = "hall.import.toml"
bake = true
visibility = { source = "camera_region", rounds = 160 }
```

Add more mesh renderers to place more meshes; give one a `position`, a
`rotation` in degrees or a positive `scale` to move it. A renderer with
`bake = true` must sit at the identity transform, because it is baked where it
stands ([Scene-Files.md](scene/Scene-Files.md)); one without it may go anywhere.

A program can edit a scene without touching the rest of the file. [`scene_edit.py`](../../launcher/tools/scene/scene_edit.py) prints
every object's placement as JSON, with why it may not move when it may not
(`read`), and rewrites only the values it is
given (`set`, with `--set NAME.FIELD=X,Y,Z` and FIELD one of position, rotation
or scale), keeping the comments and layout. It refuses to place baked renderers, lights and cameras, and
any result the scene rules reject. A camera's path is not a placement: `read-keys` and `set-keys` edit
its keys file ([Authoring](animation/Animation-Tracks.md#authoring)):

```sh
python launcher/tools/scene/scene_edit.py set capybara.scene.toml --set capybara.position=0.5,0,-0.25
```

## 3. Light it

[`scene_edit.py read-probes` and `set-probes`](scene/Scene-Files.md#editing-probe-settings)
read and edit the light probe grid request in the scene's sibling `.probes.toml`.

Light is part of the scene file. A directional object defaults to realtime;
`mode = "baked"` includes it in surface and probe bakes. Skinned renderers
apply realtime lights alongside probes, or all lights without probes.

A sun's rotation points it. Sky and ambient are scene settings;
`tonemap_white` sets how bright the result is.

```toml
tonemap_white = 0.35

[sky]
color = [0.55, 0.68, 0.9]
intensity = 0.9
rays = 48

[ambient]
color = [1.0, 1.0, 1.0]
intensity = 0.06

[bake]
ray_offset = 0.5
colour_merge_step = 6

[[objects]]
name = "sun"
rotation = [30.0, -45.0, 0.0]    # pitch, yaw, roll: a sun 30 degrees off overhead

[objects.light]
type = "directional"
mode = "baked"
color = [1.0, 0.92, 0.78]
intensity = 3.0
```

## 4. Add a camera

The camera component holds the lens. Add a `region` when a placed mesh
uses it for visibility or probe placement.

```toml
[[objects]]
name = "camera"

[objects.camera]
half_fov_short_tan = 0.62
near_z = 6.0
```

A flight adds a director. This example plays `flight.anim.toml` and binds its
`camera` track to the camera object. See [Animation Tracks](animation/Animation-Tracks.md).

```toml
[objects.director]
timeline = "flight"
wrap = "loop"
play = true
bind = { camera = "camera" }
```

## 5. Bake

```sh
python launcher/tools/r3d/mesh_import.py path/to/hall.scene.toml
```

This bakes each renderer's mesh into the [bake cache](../assets/Bakes.md); a
mesh without `bake = true` can also be imported on its own. The firmware build writes the
scene's [pack](../assets/Building-Packs.md#packs), named after the scene: its
[scene entry](../assets/formats/SCNE.md), baked from the scene file, its
every mesh, skin, skeleton and clip it names. It flashes the pack with the app
([assets/README.md](../assets/Building-Packs.md#flashing)).

## 6. Draw it

An app loads the scene by name and activates its camera. The shell advances
every loaded scene and draws them all through the active camera each frame, so the app
never calls draw; `frame()` runs after the scene is in the framebuffer and
draws over it. Entities are found by name once the scene has loaded, so a
misspelt one is found missing then:

<!-- generated: scene-hall-example check: python launcher/tools/gen/examples_doc.py --check -->
```c
/* Scene: load by name, find an entity and activate the first camera. */
#include "scene/camera/camera.h"
#include "scene/scene.h"

static entity_t hall;
static entity_t statue;

static void
hall_example_start(void) {
    scene_failure_t why;
    hall = scene_load("hall");
    if (scene_state(hall) == PENDING_READY) {
        statue = entity_find(hall, name_hash("statue")); /* ENTITY_NONE when there is none */
        camera_activate(camera_first(hall));             /* its first camera */
    } else {
        (void)scene_failure(hall, &why); /* `why` names the missing entry */
        scene_release(hall);
        hall = ENTITY_NONE;
    }
}
```
<!-- /generated: scene-hall-example -->

Nothing else: the shell unloads what the app loaded when it exits. To move
something, `transform_set_local(statue, where)`; to hide
it, `entity_set_enabled()`. Several scenes may be loaded at once, and every
one that is ready draws through the active camera: `camera_activate()` on
another's camera changes the view, not which scenes are drawn, and
`entity_set_enabled(root, false)` hides a whole scene. Each scene lights only
its own renderers. How a frame is
ordered against the panel send is in [Scene-Frame.md](scene/Scene-Frame.md),
the storage behind it in [Scene-Loading.md](scene/Scene-Loading.md#ownership); how the raster draws each instance is in
[Mesh-Rendering.md](Mesh-Rendering.md). To see the scene without a board, declare
it for the [render harness](../tools/Render-Harness.md#declaring-a-scene), which
composes the active scene before the app's `frame()`, as the shell does.

## Checking it

- `python -m unittest discover -s launcher/tools/tests -p "test_r3d*.py"` checks
  the import and scene files, with the environment installed.
- A host suite that draws instances at transforms and checks where they appear
  is `launcher/test/suites/suite_r3d_instance.c`; copy its quad meshes to test your
  own placement.
- After a change to the tools, bake again: the keyed `.bundle` outputs change
  only where the change reaches them.
