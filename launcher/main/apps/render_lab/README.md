# Render Lab

A development-only lab for the renderer: software-rendered mesh scenes behind
one HUD and scene picker: flights through Bistro and Sponza, capybaras, simulated
water that sloshes as the board tilts, and stress scenes. Each scene has a key, and
`render scenes` lists them. The [host renderer](tools/README.md) draws them without
the board.

BOOT opens the menu. A drag pauses playback and moves the camera; release to
coast. The HUD flashes each change of mode or strength, and a scene starts in
Turn at normal strength.

| Gesture | Does |
|---|---|
| **PWR**, briefly | steps through **Turn**, **Pan** and **Zoom**, what a drag does |
| drag in Pan | up and down along the world's up, sideways level, the picture going with the finger |
| drag in Zoom, or tap then drag in any mode | down for closer, up for farther |
| double tap | switches between normal and strong movement ("Pan x4") |
| hold still for 1.5 s, after a drag or at the path's end | back home, and the scene plays on; the HUD shows "Hold: home" from 0.5 s, and lifting or moving the finger calls it off |

In Sponza and Bistro a zoom walks: eye and focus go along the view together, so
a turn always looks round from where you stand. In a scene that circles a
subject (capybara, herd, stress) it changes the distance to it.

A pan reaches as far as the scene's box, grown by a quarter of its longest side;
backdrops do not count. Around a small subject it reaches at least one orbit
distance from the start (the subject's own radius where the camera was fitted to it). In a room, both eye and target stay inside the walls. A
scene can set `lab_orbit_reach_t.pan_bounds` to a box of its own. A camera
fitted to a subject backs out along its view if it would enter the subject's
sphere. Other surfaces have no protection.

| Tunable | Default | Range | Is |
|---|---|---|---|
| `render_lab.pan`, `render_lab.zoom` | 60 | 1 to 1000 | how far a drag across the picture's shorter side pans or walks, in thousandths of the longest side of the scene's box |
| `render_lab.pan_strong`, `render_lab.zoom_strong` | 4 | 1 to 20 | how many times as far the strong setting goes |
| `render_lab.turn_strong` | 2 | 1 to 20 | the same for a turn |
| `render_lab.home_ms` | 1500 | 600 to 3000 | how long to hold still for home, in ms |
| `render_lab.framegen` | 1 | 0 or 1 | the menu's FRAME GEN, for scenes that generate frames: 1 [generates](../../../../docs/render/frame/Frame-Generation.md) every other frame when that pays, 0 draws every frame |
| `render_lab.light_dither` | 1 | 0 or 1 | the menu's LIGHT DITHER, for textured scenes: 1 [dithers the light](../../../../docs/render/frame/Texture-Mapping.md#light-dither), 0 takes the nearest level |

Round a subject a pan follows the finger at the subject's depth instead, and
only the strong factors apply.

| Console command | Result |
|---|---|
| `render scenes` | One `RENDER scene=<key> name=<name> current=<0\|1>` line per scene, then `RENDER_END` |
| `render scene <key>` | Switches to that scene: `RENDER scene=<key>`, then `RENDER_END`; `RENDER_ERR` for an unknown key |
| `render pose <ms>` | Stops the scene's camera path at `<ms>` along it: `RENDER pose=<ms>`, or `RENDER_ERR` with no path |
| `render pose play` | Plays the path again: `RENDER pose=play` |
| `render eye` | The drawn camera in the world: `RENDER eye=<x>,<y>,<z> ahead=<x>,<y>,<z>`, its view direction |
| `render drag` | What a drag does: `RENDER drag=<Turn\|Pan\|Zoom> intensity=<normal\|strong>` |
| `render drag toggle` | Goes on to the next mode in a scene the finger steers, with the menu closed, then reports |
| `render drag strong`, `render drag normal` | Sets the intensity, then reports |
| `render fly <right> <up> <forward> <drag x> <drag y> <wheel>` | Steers the camera for one step, the three axes each -1, 0 or 1; silent, so autana prints `sent`. Flight ends on its own after a second with no line (`tools/fly.py` sends these) |
| `render fly pose` | The flown camera: `RENDER fly position=... rotation=... speed=...`, or `RENDER fly=none` when not flying |
| `render fly release` | Gives the camera back to the scene: `RENDER fly=release` |

Send them with autana like any console line:
[`autana render scenes`](../../../../docs/cli/Drive.md#any-console-line).

`render scene` asks for the switch, which lands on a later frame. Wait until
`render scenes` reports `current=1` for the key before relying on it.

Words the lab does not know go to the showing scene's own console, if it has
one.
