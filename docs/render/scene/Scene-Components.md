# Scene components

The calls an app makes on a loaded scene's entities, one module per component.
The scenes themselves are [Scene-Manager.md](Scene-Manager.md).

## What an app calls

Each component has its own module in `scene/`, and every call takes the
entity: `<component>_<verb>_<field>(entity, ...)`. The camera setters return
false for a non-camera entity or an invalid value.

| Module | Call | What it does |
|---|---|---|
| `scene/scene.h` | `scene_load()`, `_load_from()`, `_load_async()`, `_state()`, `_failure()`, `_cancel()`, `_release()` | loads and releases a scene by its root ([Loading](Scene-Loading.md#loading)) |
| | `scene_set_paused()` | stops every scene's animation and draw |
| | `scene_hold_time()` | stops every scene's animation; frames still draw |
| `scene/entity/entity.h` | `entity_find(within, name_hash(name))` | the first entity below `within` with that name, never a root (`scene_load()` returns it); look it up once, when the scene is READY, and keep it |
| | `entity_next(within, after)` | walks the subtree below `within` in load order; `ENTITY_NONE` starts and ends it |
| | `entity_name()`, `entity_parent()`, `entity_is_within()` | its name; its parent (the root for a scene's top entities, `ENTITY_NONE` for a root); whether it is below another |
| | `entity_enabled()` / `_set_enabled()`, `entity_active()` | hides or shows it with its descendants; active is enabled with every ancestor: drawn and animated |
| `scene/transform/transform.h` | `transform_local()` / `_set_local()` | the stored `transformf_t`, in the parent's frame |
| | `transform_world()` / `_set_world()` | the derived world; setting it stores the local that puts it there |
| | `transform_world_matrix()` | the same world as the `mat4f_t` the renderer draws with |
| `scene/renderer/renderer.h` | `renderer_mesh()` / `_mesh_id()` | the mesh it draws, or NULL |
| | `renderer_set_mesh()` | draws a mesh made at run time in place of its loaded one; call again after each rebuild; false for no renderer, a skinned one, or a mesh with more levels of detail than the loaded one |
| | `renderer_set_skin()` | skins it by asset id |
| `scene/skin/skin.h` | `skin_set_light_mode()` | [Per-renderer lighting mode](#per-renderer-lighting-mode) |
| `scene/animator/animator.h` | `animator_set_clips()` | attaches clips and a skeleton |
| | `animator_play()`, `_set_speed()`, `_set_paused()`, `_seek()` | control its playback slots |
| | `animator_clip_count()`, `_clip_name()`, `_clip_duration_ms()`, `_current_clip()`, `_paused()` | query them |
| [`scene/director/director.h`](../../../launcher/main/scene/director/director.h) | `director_play()`, `director_pause()`, `director_playing()` | Control one entity's timeline clock. |
| | `director_seek()`, `director_time_ms()`, `director_duration_ms()` | Apply an integer-millisecond pose immediately or query the clock and clip. |
| `scene/animator/gait.h` | `gait_pick()`, `gait_apply()` | the clip and playback rate for a ground speed, so a walker's feet keep pace; a still clip only up to `stop_mps` |
| `scene/camera/camera.h` | `camera_first(within)`, `camera_flight(within)`, `camera_lens()` | the first camera below `within`; its first on a path, else its first; a camera's lens |
| | `camera_director()` | The first director that writes this camera. |
| | `camera_activate()`, `camera_deactivate()`, `camera_active()` | the one active camera engine-wide |
| | `camera_cut()` | after a jump of the active camera, the renderer drops what it carried from earlier frames |
| | `camera_set_present()`, `_set_skip_hidden()` | per-camera settings |
| | `camera_set_shift()` | an off-axis view along the camera's right and up, in picture short sides ([Camera](Camera.md#lens-shift)) |
| `scene/light/light.h` | `light_set_color()` / `_set_intensity()` / `_set_mode()` | attach or update one directional light: color finite linear RGB in [0,1], intensity finite and nonnegative; a full light array or a skin without vertex colors fails without mutation |
| | `light_color()` / `_intensity()` / `_mode()` | read it; zero colour/intensity and realtime mode when none |
| not the scene's | `render_context_set_scale()`, `_set_dynamic_resolution()`, `_frame()` | the render size, dynamic resolution and what the last frame drew belong to the render context the scene draws through ([Mesh-Rendering.md](../Mesh-Rendering.md#the-render-context)) |

`transformf_*` is the transform value; `transform_*` is the component.
`lens_t` (`scene/camera/lens.h`) is a camera's lens value; `camera_*` is the
component.

New lights are realtime, white and zero intensity. Rotating their +Y axis
relights skins next frame, even while paused. SCNE applies ambient and tone
map before attaching lights.

Lit skins share world lights; probes exclude baked lights from that table.
A BAKED light still lights skins when the scene has no probes.
Normal palettes take joint scale through an inverse-transpose; a uniform
entity scale cancels out of them.
The skin stage consumes dirty bits even when another scene is active.

Exactly one camera is active engine-wide, and it draws the active renderers of
its own scene. Several scenes may be loaded at once; activating another scene's
camera changes what is seen.

## Per-renderer lighting mode

Each skinned renderer reads its lighting mode from SKIN, direct by default;
`skin_set_light_mode()` changes it. See
[Lighting modes](../animation/Skinned-Lighting.md#lighting-modes).

## Enabled state

A director can key a bound object's enabled flag with `ENTY.enabled`.
Use step interpolation and float values. Zero disables the entity and any
other value enables it. The entity is enabled before its first key.

The director reapplies the keyed value the next time it samples the track, including
on seek. If any active skin cannot get its buffers, the scene releases all its
skin buffers and retries active skins in row order.

## Hinge

A hinge turns around a rest-frame axis using the object's authored local pose
as its rest pose. The SCNE angle applies unless a director keys
`HNGE.angle`. Both use radians and clamp to the authored bounds.

The hinge reserves position and rotation. Scale remains writable.
Constraint owners, targets and their ancestors require unhinged transforms.

See [Hinge](../../kinematics/Hinge.md) for the pose calculation and
[Scene Files](Scene-Files.md#hinge) for authoring.

## Timeline step and seek

Sampling writes keyed fields and enabled flags. Constraints and hinges then
update local transforms.

```mermaid
flowchart LR
    Sample["Sample timeline"] --> Settle["Settle skins"] --> Drive["Apply constraints, then hinges"]
    Drive --> Pose["Step: pose due skins<br/>Seek: repose now"]
```
