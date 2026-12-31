# lab

The shell a lab app hosts its scenes behind. A lab app shows one scene at a
time: a BOOT-opened menu picks the scene, a HUD shows its title, fps and status
line, and the serial console lists and switches scenes. The app owns one
`lab_t`, registers it once with `LAB_REGISTER()`, lists its scenes and adds its
own steps as hooks. `LAB_APP_CALLBACKS()` puts the callbacks `LAB_REGISTER()`
defines into its `app_t`. A lab needs only its view tunables, its console word
and its scenes:

```c fragment
LAB_VIEW(my_view, "my_lab");
lab_t my_lab = {.view = &my_view, .console_word = "my", .scenes = scenes, .scene_count = 2};
LAB_REGISTER(my_lab);
app_t my_app = {.name = "My Lab", LAB_APP_CALLBACKS(my_lab)};
```

| File | Owns |
|---|---|
| `lab.h` | `lab_t`: entering, switching and leaving scenes, the app arena from a scene's entry on, the menu and HUD, the `scenes` / `scene <key>` / `pose <ms>` / `drag` / `eye` console words |
| `lab_view.h` | the view tunables every lab has, `<name>.scale`, `.present`, `.layout`, `.orbit_ms`, `.orbit_zoom` and the finger's settings, declared once; `LAB_VIEW()` defines and registers one lab's |
| `lab_scene.h` | `lab_scene_t`, one scene: its hooks (enter, frame, exit, update, orbit, status, controls, console, path) and loading helpers |
| `lab_orbit.h` | a camera circling one point, fitted to a subject's sphere or taken over where it stands, within a room |
| `lab_clips.h` | a scene's animation clip picker and blend slider, in the menu and the console |
| `ui/` | the HUD and menu screens |
| `test/` | device suites' fixtures (`lab_test.h`: enter a lab on a scene, draw presented frames), the perf quarters table, and the lab's own suites |

## Hooks

A hook is optional; the lab calls each at one point of its loop.

| Hook | Called |
|---|---|
| `scene_settle` | after a scene's `enter()`, and after each `frame()` it draws |
| `scene_leaving` | before a scene's `exit()` |
| `frame_begin` | before a scene's `frame()` |
| `camera_taken` | before the finger is read; true leaves the finger and its orbit alone |
| `update_end` | after the finger's orbit and the scene's `update()`, menu open or not |
| `console` | for console words the lab's own did not take, before the scene's |
| `test_render` | in suites only, just before a test frame renders |
| `settings` | the lab's own menu rows, under the scene's |

`lab_t.test_off` names a tunable the suites' fixture holds at 0 while entered
and then puts back, for a setting on by default that measurements leave off.

## The finger on a scene

Every scene with an orbit answers one finger alike. A scene gives either the
orbit it fitted to its subject (`lab_scene_t.orbit`) or what its path's camera
may turn about (`lab_path_t.orbit`); one with neither leaves the finger nothing.

| Gesture | A path's camera | A fitted orbit |
|---|---|---|
| drag | pauses the scene on the frame shown and turns, pans or zooms the camera, as PWR last chose | the same, about the fitted subject |
| tap, then drag the second press | pauses it and zooms, whatever a drag does: down brings the camera closer | the same |
| double tap | switches between normal and strong movement | the same |
| long press | puts the camera back on the path and the scene goes on from the paused moment; an ended path plays again from its start | springs the camera home, and the scene goes on |
| single tap | nothing | nothing |

A long press is `<name>.home_ms` of a finger that has not moved since it landed.
The HUD shows it coming from 0.5 s on, so one can let go. While the scene plays
with its camera at home it does nothing, even if the path ends under the finger.

What a drag can do, and in which order PWR steps through it, is one table in
`lab.c` (`drag_modes`): a row is a name, an action and its strong factor.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Playing
    Playing --> Paused: drag or zoom
    Paused --> Paused: drag or zoom
    Paused --> Playing: long press
    Playing --> Ended: a path that plays once
    Ended --> Paused: drag or zoom
    Ended --> Playing: long press, from the start
```

A paused scene's clocks stand (`scene_hold_time()`) and its `update()` is not
called, so a clip chosen meanwhile shows at the long press. The finger does
nothing while the app holds the camera (`lab_hooks_t.camera_taken`).

| `lab_path_orbit_t` | Is |
|---|---|
| `target` | the subject's point, which the scene moves as the path plays |
| `ahead` | above 0, in place of a subject: the point that far along the camera's view when the pause came |
| `reach` | how low the eye goes, how far a zoom reaches, or that a zoom walks along the view (`walks`) |
| `room` | optional walls the eye keeps within |

The pause leaves an animator's or a director's own pause as it is, so a pose held by
`pose <ms>` can be looked round and stays held after the long press. `pose <ms>`
and `pose play` take a scene the finger has paused.

## Where it sits

`lab/` is the system band's row above the app contract
([Layers](../../../docs/firmware/Layers.md)): it builds on `app/`, the engine and
the platform, and an app under `apps/` may include it.
