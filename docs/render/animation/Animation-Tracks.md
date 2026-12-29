# Animation Tracks

`launcher/main/anim/` plays keyed values over time. A track is a list of
keys, each a time and a value, and one call gives the value at any moment.
It knows a target only through the field declarations a caller passes to
`anim_bind()`; a caller may also sample a track and map the numbers itself.
Its layer is in
[firmware/README.md](../../firmware/README.md); it sits above `asset/`,
`core/` and `math/`, and allocates nothing.

The format is glTF 2.0's own animation model<sup>[[17]](../../Citations.md#khronos-gltf-2-0)</sup>, so a track authored in Blender
or any other exporter plays back as it was made.

```mermaid
flowchart LR
    Author["Blender, any glTF exporter, or camera keys<br/><i>.glb, .fbx or .keys.toml</i>"] --> Anim["NAME.anim.toml<br/><i>source and animation name</i>"]
    Anim --> Pack["build_pack.py<br/><i>a TRCK entry in its pack</i>"]
    Pack --> Open["anim_tracks_from_pack(), anim_tracks_find()<br/><i>tracks pointing into the pack</i>"]
    Open --> Sample["anim_playhead_advance(), anim_track_sample()<br/><i>clip time, then each track</i>"]
    Sample --> Caller["the caller's own object<br/><i>eye, colour, fov, ...</i>"]
```

A clip reaches the firmware as an entry of an
[asset pack](../../assets/README.md): `build_pack.py` bakes it through
`tools/anim/tracks_asset.py`, the entry's one writer, when the packs are
built.

## What a track stores

| Field | Meaning |
|---|---|
| `times` | Key times in seconds, strictly increasing |
| `values` | `width` floats per key; three runs of them per key for `ANIM_CUBIC` |
| `width` | 1 to 4 components: a scalar, a translation, a quaternion |
| `interp` | `ANIM_STEP`, `ANIM_LINEAR` or `ANIM_CUBIC` (glTF `CUBICSPLINE`) |
| `quaternion` | The value is an xyzw rotation, sampled unit: linear keys slerp<sup>[[19]](../../Citations.md#shoemake-1985)</sup>, copied and cubic keys are normalised |

A cubic key holds an in-tangent, the value and an out-tangent, in units per
second, exactly as glTF stores them, and samples as the specification's cubic
Hermite spline<sup>[[17]](../../Citations.md#khronos-gltf-2-0)</sup>. A track has one interpolation.

A binding names an object path, a component and a field. Re-exporting a
file with reordered nodes preserves these names. The bake maps glTF targets
onto engine fields:

| glTF channel | Component | Field | Value type |
|---|---|---|---|
| node `translation` | `TRNS` | `position` | `VEC3` |
| node `rotation` | `TRNS` | `rotation` | `QUAT` |
| node `scale` | `TRNS` | `scale` | `VEC3` |
| `/cameras/N/perspective/yfov` pointer (`KHR_animation_pointer`<sup>[[18]](../../Citations.md#khronos-khr-animation-pointer)</sup>) | `CAMR` | `half_fov_short_tan` | `FLOAT` |
| `/nodes/N/extensions/AUTANA_scene_fields/CCCC/field` pointer | `CCCC` | C field name | Declared `ANIM_VALUE_*` |
| Position constraint scene-field pointer | `CPOS` | `weight`, `weight<i>` | `FLOAT` |
| Aim constraint scene-field pointer | `CAIM` | `weight`, `weight<i>` | `FLOAT` |

For constraint fields, source index `i` is below `SCENE_CONSTRAINT_SOURCES_MAX`.

The `yfov` pointer binds to the one node holding that camera. The bake uses
`gltf_read.camera_half_fov_short_tan()` for values and
`gltf_read.camera_half_fov_short_tan_derivative()` for cubic tangents.
The camera's static perspective aspect ratio defaults to 1 when absent.
Scene-field pointer values are already in the target field's units.
Any other pointer target is refused.
A channel that never changes is baked as one key; a cubic channel counts as
unchanging only when every tangent is zero.

The clip's root is `SKELETON` when every channel drives a joint of one skin.
A path runs from the joint's root joint, which it includes, such as
`root/spine`, and excludes non-joint ancestors such as an armature node. A
skin may have several root joints; two joints with one path fail the bake.
Other clips use `SCENE` and paths name scene nodes.
`anim_bind()` refuses a skeleton clip with `ANIM_BIND_ERR_ROOT`;
`anim_tracks_binding_at()` and `anim_track_sample()` still read and sample it.

A **clip** is the tracks of one animation, on one timeline as in glTF: a
track's key times are clip seconds, so tracks that start or end at different
times stay in step. A clip ends at the last key unless its keys file sets
an explicit duration.

## The pack entry

A `NAME.anim.toml` beside its source names one animation in it: a `.glb`, an
`.fbx` (converted to glTF once) or a `.keys.toml` (built into glTF in
memory at every bake). `build_pack.py` finds every such file by searching,
so no list is kept. A
clip no scene names is a [pack](../../assets/Building-Packs.md#packs) of its own, named
`NAME`, holding the one entry `NAME`; `asset_store_load("NAME")` mounts it.
A clip a scene's camera flies travels in that scene's pack instead.
The [asset-pack boundary](../offline/Mesh-Import.md#the-offline-tools) mirrors
translation and rotation tracks, cubic tangents included, into the engine
frame; other tracks, key times and interpolation stay as authored.

```toml
source = "NAME.glb"     # a .glb, .fbx or .keys.toml beside this one
animation = "walk"      # the animation's name in the glTF
```

The entry's layout is [TRCK v4](../../assets/formats/TRCK.md).

### Reading a clip

<!-- generated: anim-track-example check: python launcher/tools/gen/examples_doc.py --check -->
```c
/* Track: load a position curve once, then sample it each frame. */
#include "anim/anim_tracks.h"
#include "anim/playback/anim_playhead.h"

typedef struct {
    anim_tracks_t clip;
    anim_track_t move;
    anim_playhead_t playhead;
    float out[ANIM_WIDTH_MAX];
} track_example_t;

static bool
track_example_start(track_example_t* s, const asset_pack_t* pack) {
    const name_hash_t camera = name_hash("camera");
    const name_hash_t position = name_hash("position");
    if (anim_tracks_from_pack(pack, "probe", &s->clip, NULL) != ASSET_OK
        || anim_tracks_find(&s->clip, camera, ANIM_COMPONENT_TRANSFORM, position, &s->move) != ASSET_OK) {
        return false;
    }
    anim_playhead_init(&s->playhead, ANIM_LOOP);
    return true;
}

static void
track_example(track_example_t* s, uint32_t dt_ms) {
    anim_playhead_advance(&s->playhead, &s->clip.clip, dt_ms);
    anim_track_sample(&s->move, anim_playhead_seconds(&s->playhead), s->out);
}
```
<!-- /generated: anim-track-example -->

| Call | Gives |
|---|---|
| `anim_tracks_binding_at()` | one row's path, component, field, type and curve |
| `anim_tracks_find()` | the curve of one path, component and field |
| `anim_tracks_find_node()`, `anim_transform_sample()` | a node's `TRNS` tracks as an `anim_node_tracks_t`, sampled into a transform; position (vec3) and rotation (quaternion) are required, absent scale stays unit |
| `anim_bind()` | every scene binding resolved against the caller's `anim_target_t` objects into caller-owned `anim_bound_t` storage ([Binding any field](#binding-any-field)) |
| `anim_bind_field()` | one binding resolved against component references, without a path lookup |
| `anim_apply(bound, count, seconds)` | a contiguous range sampled into its target fields, setting each target's dirty bit when supplied; `bound + first` starts a later range |
| `anim_binding_describe()` | a binding's name, as `path:CCCC.field` |

Curves and strings point into the pack, so the pack must outlive them.
Nothing is allocated, and the sampler normalizes quaternion keys.

`anim_bind()` returns a distinct `anim_bind_status_t` for a missing path,
component or field, a type or interpolation mismatch, too little storage
and a skeleton root.
Apply only a set that resolved.

Its failed index is -1 on success and for root or storage errors, otherwise
the failing binding. A component's declaration sits beside its struct, such
as `LENS_FIELDS` in `scene/camera/lens.h`.

## Sampling

`anim_playhead_t` (`anim/playback/anim_playhead.h`) owns clip time in
integer milliseconds; `anim_playhead_advance()` moves it by each frame's
`dt_ms`; the [reading example](#reading-a-clip) samples with it each frame.

Below, a real clip played through the scene's calls:

![Clip time against app time: a loop wraps at the clip's duration and a clamp holds there; speed 0.5 halves the slope, a pause holds it flat and speed 2 doubles it](../../images/anim/anim-playhead.png)

| Setting | Clip time |
|---|---|
| `ANIM_LOOP` | wraps at the clip's duration; a loop authors its first key again as its last |
| `ANIM_CLAMP` | holds at the duration |
| Speed | Q16.16: the step widens `dt_ms` times speed to 64 bits and carries the sub-millisecond rest, so a slow speed still moves |
| Pause | holds; it resumes where it held |
| Empty clip | stays at zero |

Integer milliseconds keep `anim_playhead_seconds()` at millisecond resolution
over a long run. `anim_track_sample()` holds the first value before its first
key and the last after its last, as glTF defines. `anim_quat_rotate()` turns
a vector by a sampled rotation, such as a camera's look direction.

## Authoring

### Keys files

Set a `NAME.keys.toml` as the source in a `NAME.anim.toml`.
[`keys_file.py`](../../../launcher/tools/anim/keys_file.py) builds it into glTF
in memory. In track form, `track` names a role. A [director](../scene/Scene-Files.md#director) binds it to a scene object.

<!-- generated: anim-path-keys-example check: python launcher/tools/gen/examples_doc.py --check -->
```toml
animation = "path"

[[tracks]]
track = "prop"
field = "position"
interp = "cubic"
offset = { position = [0, 2, 0] }
keys = [{ t = 0, v = [0, 0, 0] }, { t = 1, v = [3, 0, 0] }, { t = 3, v = [6, 0, 0] }]

[[tracks]]
track = "prop"
field = "scale"
interp = "step"
keys = [{ t = 0, v = [1, 1, 1] }, { t = 2, v = [2, 3, 4] }]

[[tracks]]
track = "camera"
field = "half_fov_short_tan"
interp = "linear"
keys = [{ t = 0, v = 0.25 }, { t = 3, v = 0.75 }]
```
<!-- /generated: anim-path-keys-example -->

| Entry | Rule |
|---|---|
| `track`, `path`, `field` | One channel per role, optional child path, component and field. A channel targets `track[/path]`. Use a bare field name when it identifies one component. When multiple components declare it, use `field = "CCCC.field"` with the component's four-character tag. |
| `t`, `v` | Seconds start at zero and increase strictly per track. Values are finite and match the declared type. Rotations are unit xyzw quaternions aligned to the preceding key's sign. |
| `interp` | `step`, `linear` or `cubic`. For cubic, supply both `in` and `out` tangents in units per second on every key, or let the tool derive time-scaled Catmull-Rom tangents. |
| `ENTY.enabled` | Step float. Zero disables, nonzero enables. Enabled before its first key. See [Enabled state](../scene/Scene-Components.md#enabled-state). |
| `HNGE.angle` | Float radians clamped to the [hinge](../scene/Scene-Components.md#hinge)'s bounds. |
| `offset` on `position` | Rotate values and tangents by the offset rotation, then add the offset position to values. |
| `offset` on `rotation` | Left-multiply values and tangents by the offset rotation. |

[`scene_fields.py`](../../../launcher/tools/anim/scene_fields.py) reads the
component tags and field tables from C. A field declared with
`ANIM_FIELD_STEP` requires `interp = "step"`. Name values are authored
as strings and use step interpolation.

An omitted offset member defaults to zero position or identity rotation.

Camera shorthand uses `node = "camera"`, `animation` and `[[keys]]` with `t`,
`eye` and `look_at`. Translation uses Catmull-Rom<sup>[[20]](../../Citations.md#catmull-1974)</sup>.
Rotation uses short-way quaternion interpolation with +Y up. Repeat the
first key at the end to close the loop.

#### Clip blocks

A timeline's `clip` track can use `blocks` on a role bound to an object with
`skinned_renderer` and `animator`. See [director bindings](../scene/Scene-Files.md#director).

Each block starts at `t` seconds, names a clip from the target animator's
`clips`, and accepts an optional transition length, `blend_ms`.

```toml
animation = "performance"
duration = 10

[[tracks]]
track = "lead"
field = "clip"
blocks = [
    { t = 0, clip = "idle" },
    { t = 6.5, clip = "glance", speed = 1, blend_ms = 250 },
    { t = 8, clip = "walk", speed = 1.15, blend_ms = 300 },
]

[[tracks]]
track = "lead"
field = "speed"
interp = "step"
keys = [{ t = 9, v = 1.25 }]
```

Each block adds a step key to `ANMR.clip`, `ANMR.speed` and
`ANMR.blend_ms`. The defaults are speed 1 and a blend of 0 ms. An extra
step speed track can key between block starts. Duplicate speed times fail.
Block times resolve to the nearest millisecond, with half milliseconds rounded
up. The first block starts without a blend.

`duration` is the clip end in seconds and applies to every track. A block-only
clip requires it. Each block must start before that end and finish blending
by it. Other keys files can omit it to end at the last track key.

Block blending re-samples the preceding block. Runtime `anim_layer_play()`
freezes the shown pose when interrupted.

See the [scene animator](../scene/Scene-Files.md#animator) for how block time
and blends are sampled.

### Editing a keys file

A program can edit a keys file and keep its comments and layout:
[`scene_edit.py`](../../../launcher/tools/scene/scene_edit.py) `read-keys`
prints the keys as JSON, and `set-keys` writes a whole new list, each key as
`FROM:T:EX,EY,EZ:LX,LY,LZ` (FROM is the key's index in the file, or `new`).
The tool's `read` on a scene names each camera's keys file and whether a bake
reads that path.

```sh
python launcher/tools/scene/scene_edit.py set-keys walk.keys.toml --key 0:0:0,1,5:0,1,0 --key new:1:3,1,3:0,1,0 --key 1:2.5:6,1,0:0,1,0
```

A track-form file has `read-tracks` and `set-tracks --tracks FILE.json`, which
takes the printed JSON back. Each row's `"from"` is its index in the file; a
row without one is new, and a file row no row names is deleted.

`set-tracks` keeps the file's tracks in order. Keys, blocks, tangents and
interpolation change; adding, removing or rebinding a track is refused.

`trck` writes the TRCK entry a pack would hold for the file, or for `--tracks`
given in its place. A host editor hands those bytes to `director_set_tracks()`
([`director_edit.h`](../../../launcher/tools/render/edit/director_edit.h)),
which plays them without a rebuilt pack. That call is in host builds only.

### Exported animations

1. Animate in Blender and export glTF binary (`.glb`) with animation on. Name
   the action: the bake finds it by name. Blender exports keys as
   `LINEAR`, `STEP` or `CUBICSPLINE` per curve; a camera's field of view needs the
   exporter's animation-pointer option. The bake accepts the camera
   `yfov` and `AUTANA_scene_fields` pointers. It refuses any other pointer
   target.
2. Keep the file beside the code that plays it, as an asset, and write a
   `NAME.anim.toml` beside it naming the animation, as in
   [The pack entry](#the-pack-entry).
3. Build the packs: `build_pack.py` finds the `.anim.toml` and bakes the
   clip into its pack. Nothing is generated into the source tree.
4. Open the clip with `anim_tracks_from_pack()`, find the tracks the scene
   needs by path, component and field, or resolve them with `anim_bind()`.

The bake refuses keys out of order, a channel with no node and no pointer,
and a value that is not finite. Joint TRS curves are tracks; skin data is a
separate asset.

## Binding any field

A track can drive any field that a component declares bindable. Three
pieces make that work:

1. **Declaration.** A component lists its bindable fields once, beside its
   struct, as an `anim_component_fields_t`: the component's four-character
   code, defined by the component's owner, and for each field its name, its
   `anim_value_t` and its byte offset in the struct. A field that is not
   declared cannot be bound.
2. **Resolution, once at load.** `anim_bind()` takes each binding in turn.
   Its path finds the object among the `anim_target_t`s the caller passes, by
   name. Its component code finds that object's `anim_component_ref_t` (the
   declaration and the struct's address). Its field name finds the declared
   field, and the value types must match. `anim_bind_field()` does those last
   two steps for a caller that finds the object some other way. Resolution is
   the only place names are compared; the result is a pointer to the field.
3. **Failure.** Unknown paths, components and fields and mismatched types
   and interpolation modes each have an `anim_bind_status_t`. The caller
   uses the returned index to name the failed binding with
   `anim_binding_describe()`.

Each frame, `anim_apply()` then samples every resolved curve straight into
its field.

To make a new component animatable, define its code and declare its fields.
If glTF can animate the property, map the channel in
`tracks_asset.channel_binding()`, converting the curve to the field's units in
the bake. The readers accept any nonzero code, so neither reader changes.

For example, resolve a camera's field of view once at load, then sample the
curve each frame:

<!-- generated: anim-camera-field-example check: python launcher/tools/gen/examples_doc.py --check -->
```c
/* Camera field: resolve a lens curve and sample its field of view. */
#include "anim/anim_tracks.h"

static asset_status_t
camera_field_example_start(const anim_tracks_t* clip, anim_track_t* lens) {
    const name_hash_t camera = name_hash("camera");
    const name_hash_t field = name_hash("half_fov_short_tan");
    return anim_tracks_find(clip, camera, ANIM_COMPONENT_CAMERA, field, lens);
}

static void
camera_field_example(const anim_track_t* lens, float seconds, float fov[ANIM_WIDTH_MAX]) {
    anim_track_sample(lens, seconds, fov);
}
```
<!-- /generated: anim-camera-field-example -->

## Looking at a baked animation

`launcher/tools/anim/track_host.py` prints every track of a clip every N
milliseconds, read from the clip's `TRCK` entry by the same
`anim_tracks_from_pack()` and `anim_track_sample()` the firmware runs. Given
`NAME.anim.toml`, it bakes the clip into a scratch pack in the source frame;
given `--pack PACK --clip ID`, it reads the built pack in the engine frame.
With `--poses NODE W H TAN NEAR`, it prints a camera node as the poses file
[`report_triangle_sizes.sh`](../../../launcher/tools/r3d/README.md#triangle-sizes)
reads. A poses file is in the source frame, so `--poses` takes a `.anim.toml`:
a built pack's tracks are in the engine frame and give wrong poses
([Mesh-Import.md](../offline/Mesh-Import.md#the-offline-tools)).

```sh
python launcher/tools/anim/track_host.py PATH/NAME.anim.toml --every 250
python launcher/tools/anim/track_host.py PATH/NAME.anim.toml --every 5000 --poses camera 184 224 0.62 6
```

The program, `track_host.c`, is one for every clip: it is compiled once into
`launcher/tools/anim/build/`, and again only when a file the compiler reads to
build it, the compiler or the flags change.

## How it is tested

- `suite_anim_track.c` holds each interpolation, clamp and loop, tracks on one
  clip timeline, the quaternion path and the cubic layout to hand-built tracks.
- `suite_anim_playback.c` holds the playhead's long-run resolution, loop, clamp,
  pause, fractional speed and empty clip, and the layer's transition blend.
- `suite_anim_binding.c` checks scene field resolution, error reports, dirty
  bits and quaternion writes.
- `suite_anim_tracks.c` refuses each malformed entry with its status and
  opens every clip in the boot clip's shipped pack, on the host and on the board. On the
  host it also holds every track of a test clip to the Python sampler, bit
  for bit where the sampler copies a key (`tools/tests/anim_probe.py` marks
  those).
- `tools/tests/test_anim_tracks_asset.py` reads back what the writer writes,
  refuses what the reader refuses, and has `build_pack.py` make a pack
  of each `.anim.toml` no scene names.
- `tools/tests/test_anim_bake.py` builds a glTF of its own with every
  interpolation, a quaternion, a pointer-targeted scalar and a non-zero first
  key, bakes it to a `TRCK` entry, samples it in C through `track_host`, and
  holds every value to the Python sampler in
  `launcher/tools/gltf/gltf_read.py`, looping and clamped.

## Rules

- **Single precision only**, as in [Mesh-Rendering.md](../Mesh-Rendering.md#rules-the-layer-keeps).
- **Portable.** No ESP-IDF and no allocation; a host suite runs all of it.
- **The caller owns the environment.** Time is passed in; nothing reads a
  clock.

## Scene playback

An app plays clips through the scene and includes only `scene/scene.h`;
`anim/pose/` and `anim/playback/` stay engine-private behind it.

| Call | Does |
|---|---|
| `animator_set_clips()` | gives an entity its clips, resolving asset ids once; the scene owns the animator, its bindings and buffers |
| `animator_play()` | starts a clip in the current slot at clip time 0, speed 1, unpaused, blending from what is shown over `blend_ms` |
| `animator_set_speed()`, `animator_set_paused()` | one slot's speed or pause, current or previous ([Sampling](#sampling)) |
| `animator_seek()` | puts a slot at a clip time and samples at once, without drawing |
| `animator_clip_count()`, `animator_clip_name()`, `animator_clip_duration_ms()`, `animator_clip_ground_mps()` | the entity's clips; the last, the ground speed the clip shows at playback 1 |

The scene file's `wrap` sets loop or clamp. A camera `path` loads as an
animator on the camera's entity: the pack build keeps the path node's tracks
and names them `ANIM_TARGET_SELF`, which binds to the animator's own entity.

### Two kinds of clip

| | Property clip | Skeleton clip |
|---|---|---|
| `skeleton_id` | `NULL` | the skeleton's asset id |
| Binds | scene transforms and camera lens fields, strictly: every binding resolves | joint paths, with `anim_bind_skeleton()` |
| Unkeyed fields | keep their values | keep the rest pose |
| Transition blend | none: `blend_ms` is 0 | over `blend_ms` |
| Each frame | `anim_apply()` writes the current slot into its fields | the pose below, then the skin palette |

Each entity has one animator, of one kind: a property clip cannot replace the
skeleton animator on a skinned entity. Both kinds keep a playhead per slot.

### Each frame of a skeleton clip

```mermaid
flowchart LR
    Advance["advance<br/><i>each slot's playhead</i>"] --> Changed{"anything moved?"}
    Changed -- no --> Kept["pose kept<br/><i>nothing sampled</i>"]
    Changed -- yes --> Current["sample the current clip<br/><i>onto the rest pose</i>"]
    Current --> Blending{"blending?"}
    Blending -- no --> Shown["shown pose<br/><i>model matrices, skin palette</i>"]
    Blending -- yes --> Previous["the previous slot<br/><i>sampled, or the frozen pose</i>"]
    Previous --> Blend["blend by weight<br/><i>linear position and scale, nlerp rotation</i>"]
    Blend --> Shown
```

### Transition blends

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Playing: play
    Playing --> Playing: play with 0 ms
    Playing --> Blending: play with blend_ms
    Blending --> Playing: weight reaches 1
    Blending --> Frozen: play with blend_ms
    Frozen --> Frozen: play with blend_ms
    Frozen --> Playing: weight reaches 1
    Blending --> Playing: play with 0 ms
    Frozen --> Playing: play with 0 ms
```

| State | Current slot | Previous slot |
|---|---|---|
| Playing | the clip shown | empty |
| Blending | the new clip, weight rising 0 to 1 over `blend_ms` | the old clip, still playing at its own speed |
| Frozen | the new clip, weight rising 0 to 1 | empty: the pose shown when the blend was interrupted, copied into the layer's PSRAM buffer |

A blended play during a blend starts from the pose on screen. Speed
and pause on an empty or frozen previous slot return false.

Below, a skinned mesh's clips play first to second, then to a third,
interrupted half way by a play back to the first:

![The skeleton through the three blends: the shown pose in black between the current clip alone and the previous slot](../../images/anim/anim-blend.webp)

![Blend weight against app time, ramping 0 to 1 after each play and restarting from the frozen pose at the interruption; below, one joint's turn as shown, as the current clip alone and in the previous slot](../../images/anim/anim-blend.png)

### Blending rotations

Position and scale blend linearly. Rotation takes the sign-corrected,
normalized quaternion sum (nlerp)<sup>[[56]](../../Citations.md#kavan-2008)</sup> per joint
between the two poses, without the paper's dual quaternions.

It stays unit and takes the short way, but its angular speed peaks mid-blend:

![A 150 degree turn by blend weight: nlerp lags slerp early and leads it late; its angular speed peaks mid-blend while slerp's is constant](../../images/anim/anim-nlerp.png)
