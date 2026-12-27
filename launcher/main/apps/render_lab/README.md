# Render Lab

A development-only lab for the renderer: software-rendered mesh scenes behind
one HUD and scene picker. Each scene has a key, and `render scenes` lists them.

Press **PWR** briefly to switch between **Turn** and **Pan**. The HUD flashes
the mode. BOOT opens the menu. Each scene or variant starts in Turn.

A drag pauses playback. Pan slides the picture with your finger at the depth
of the orbit target. Release to coast. Turn and zoom use the new target.
Tap then drag down to zoom in or up to zoom out. Double-tap to reset and resume.

In a room, both eye and target stay inside the walls. Otherwise a scene can
set `lab_orbit_reach_t.pan_bounds` to a box around the area to inspect.

Without a box the target stays inside the fitted sphere or within one starting
orbit distance of a path's focus. If the eye enters the fitted sphere plus
near clearance, it backs out along the view ray. Other walls have no protection.

| Console command | Result |
|---|---|
| `render scenes` | One `RENDER scene=<key> name=<name> current=<0\|1>` line per scene, then `RENDER_END` |
| `render scene <key>` | Switches to that scene: `RENDER scene=<key>`, then `RENDER_END`; `RENDER_ERR` for an unknown key |
| `render pose <ms>` | Stops the scene's camera path at `<ms>` along it: `RENDER pose=<ms>`, or `RENDER_ERR` with no path |
| `render pose play` | Plays the path again: `RENDER pose=play` |
| `render eye` | The drawn camera in the world: `RENDER eye=<x>,<y>,<z> ahead=<x>,<y>,<z>`, its view direction |
| `render drag` | Reports `RENDER drag=Turn` or `RENDER drag=Pan` |
| `render drag toggle` | Switches modes on an orbit scene with the menu closed, then reports the mode |
| `render fly <right> <up> <forward> <drag x> <drag y> <wheel>` | Steers the camera for one step, the three axes each -1, 0 or 1; silent, so autana prints `sent`. Flight ends on its own after a second with no line (`tools/fly.py` sends these) |
| `render fly pose` | The flown camera: `RENDER fly position=... rotation=... speed=...`, or `RENDER fly=none` when not flying |
| `render fly release` | Gives the camera back to the scene: `RENDER fly=release` |

Send them with autana like any console line:
[`autana render scenes`](../../../../docs/cli/Drive.md#any-console-line).

`render scene` asks for the switch, which lands on a later frame. Wait until
`render scenes` reports `current=1` for the key before relying on it.

Words the lab does not know go to the showing scene's own console, if it has
one.
