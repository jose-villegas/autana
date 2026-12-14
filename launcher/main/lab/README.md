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
| `lab_orbit.h` | a camera circling one subject, turned by one finger, fitted to the subject's sphere or taken over where it stands |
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

## When a path ends

A scene whose seek path plays once gives it an end (`lab_path_t.end`): the
point it looks at there and how far an orbit may reach. The lab reads the
path's own playback (`at_ms`, `held`), and once it has played to its end, not
held by a seek, it takes the active camera over where the path left it:

| Gesture | Does |
|---|---|
| drag | turns the camera about the focus; let go, it coasts to a stop and the picture settles |
| tap, then drag the second press | zooms: down brings it closer |
| double tap | plays the path again from its start; here it never springs the orbit home |

A path with no `end` has no end orbit; a director's or a clip's path has none yet.

## Where it sits

`lab/` is the system band's row above the app contract
([Layers](../../../docs/firmware/Layers.md)): it builds on `app/`, the engine and
the platform, and an app under `apps/` may include it.
