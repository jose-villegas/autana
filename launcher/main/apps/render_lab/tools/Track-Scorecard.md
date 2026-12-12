# Track scorecard

The scorecard compares the fitted Sponza and Bistro scenes. Use the
[r3d environment](../../../../tools/r3d/README.md) and a checkout with Git LFS assets.
Install the scorecard's closest-point library in that environment.

```sh
python -m pip install -r launcher/main/apps/render_lab/tools/scorecard/requirements.txt
python launcher/main/apps/render_lab/tools/scorecard/scorecard.py compare \
  --parent PARENT_REF --tip TIP_REF --out launcher/tools/results/track \
  --scene launcher/demo/sponza/sponza.scene.toml \
  --scene launcher/demo/bistro/bistro.scene.toml \
  --capture parent JOB_A=parent.log --capture tip JOB_B=tip.log
```

Both refs must contain the scorecard. Each runs in a temporary detached worktree.
The report directory holds `scorecard.md`, a `<scene>-parts.csv` and a
`<scene>.png` comparison sheet for each scene, and each revision's JSON and pose images.

```mermaid
sequenceDiagram
    participant C as compare
    participant W as Worktrees
    participant H as Host renderers
    participant M as Measurements
    participant T as table
    C->>W: Check out parent and tip
    C->>H: Build from each distinct set of sources
    par Parent tree
        C->>M: Pack locked bakes and measure parent
    and Tip tree
        C->>M: Pack locked bakes and measure tip
    end
    C->>T: Join both revisions
```

Measurement prints wall time for each row and scene. The arms share cached source samples when
the source content, part geometry and sampling state match.

Captures are optional and repeatable. Capture each revision with the Render Lab
frame-profile suite on an A308 board and pass its log as `--capture LABEL=PATH`.

```sh
autana suite run_render_lab_frame_profile_suite --flash --perf-scope --out CAPTURE
```

A **goal** is the reference mean frame time. A timing **ceiling** is the
board's upper p95 frame-time bound. For see-through pixels and sky-holed
frames, the ceiling is the maximum count for the scene.

| Row | Measurement owner |
|---|---|
| A308 mean and p95 | `perf/frame_profile.py` reads the playback profiles. Each capture supplies its logged mean goal and p95 ceiling by row and quarter. |
| App heap after the first frame | The playback suite samples app heap free bytes and largest block after its warm-up draw. The parser shows **not logged** for a capture without a reading. |
| See-through pixels | `see_through.py` traces baked geometry and alpha-tested cut pages along the camera path, counting pixels where the source blocks a view the bake opens. |
| Sky holed frames | `sky_through_walls.py` counts frames with enclosed sky absent from the source. It combines the source meshes in world space and drops alpha-masked triangles using the same filter as see-through. |
| Held-out mean dE76 | `r3d/appearance_simplify.py` scores the fit's held-out views with its CUDA rasterizer. The cell names the sets and view count, or why the rasterizer is unavailable. |
| Front IoU and relative Hausdorff | `r3d/objects/part_shape.py` uses the object error report's part names, materials and triangle assignment. |
| Pack bytes | `r3d/build_pack.py` builds the scene's pack and the scorecard reports its length. |

Front IoU compares the orthographic silhouettes along the source part's thinnest principal axis. Relative Hausdorff takes the larger p99 of the two distances and divides it by the source part’s bounds diagonal.

Source part samples search the entire drawn mesh. Samples of the drawn triangles assigned to that part
search the entire source mesh. Libigl queries closest points in float64.

Each material class shows its lowest part IoU and highest distance. The table ranks classes by
the tip’s lowest IoU, then highest distance. **Undefined** counts parts whose distance cannot be measured because the drawn mesh is empty. The CSV lists every part and leaves undefined distances blank.

## Reuse measurements

Run `measure` inside a revision to save its JSON and images. Run `table` with both JSON files to regenerate the report. Keep each JSON beside the image directory that `measure` writes.

```sh
python launcher/main/apps/render_lab/tools/scorecard/scorecard.py measure \
  --scene launcher/demo/sponza/sponza.scene.toml \
  --scene launcher/demo/bistro/bistro.scene.toml \
  --out /path/to/parent.json --capture JOB_A=/path/to/parent.log
python launcher/main/apps/render_lab/tools/scorecard/scorecard.py table \
  --parent /path/to/parent.json --tip /path/to/tip.json --out /path/to/report
```

The sheets use evenly spaced flight poses drawn at the landscape panel size at half resolution. Nearest-neighbour enlargement preserves the render pixels.

Pass `--overlay MODULE:FUNCTION` to add a tinted tip column. The callable receives the tip scene path, tip revision tree, pose rows and `(width, height)`.

Return one float mask with `height` rows and `width` columns, with values in `[0, 1]` for each pose. With `table`, use `--tip-tree` to point to the measured tip checkout. `r3d.lod.seen_overlay:overlay` marks the pixels whose ray crosses a triangle the never-seen cut removed.
