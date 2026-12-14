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
| `lab.h` | `lab_t`: entering, switching and leaving scenes, the app arena from a scene's entry on, the menu and HUD, the `scenes` / `scene <key>` / `pose <ms>` console words |
| `lab_view.h` | the view tunables every lab has, `<name>.scale`, `.present`, `.layout`, `.orbit_ms` and `.orbit_zoom`, declared once; `LAB_VIEW()` defines and registers one lab's |
| `lab_scene.h` | `lab_scene_t`, one scene: its hooks (enter, frame, exit, steer, update, status, controls, console, path) and loading helpers |
| `lab_orbit.h` | a camera circling one subject, turned by one finger, fitted to the subject's sphere or taken over where it stands, following a moving focus within a room |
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
| `update_end` | after the scene's `steer()` and `update()`, menu open or not |
| `console` | for console words the lab's own did not take, before the scene's |
| `test_render` | in suites only, just before a test frame renders |
| `settings` | the lab's own menu rows, under the scene's |

## The finger on a path

A scene whose seek path plays once may give it an orbit
(`lab_path_t.orbit`): the target it looks at, which the scene moves as the
path plays, how far an orbit may reach, and an optional room the eye keeps
within. The lab reads the path's own playback (`at_ms`, `held`); while a
seek holds the path, the finger leaves it the camera.

| Gesture | While it plays | Once it has ended |
|---|---|---|
| drag | takes the camera off the track: it turns about the target and follows it at its distance as the path plays on | turns the camera from where the path left it |
| tap, then drag the second press | zooms: down brings it closer, and a room's walls stop it | the same |
| double tap | puts the camera back on the track, at the path's time | plays the path again from its start |

Let go, the orbit coasts to a stop; once the target stands still the
picture settles. A double tap always returns to the authored camera and never
springs the orbit home. A path with no `orbit` leaves the finger nothing to
turn; a director's or a clip's path has none yet.

## Where it sits

`lab/` is the system band's row above the app contract
([Layers](../../../docs/firmware/Layers.md)): it builds on `app/`, the engine and
the platform, and an app under `apps/` may include it.
