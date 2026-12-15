# Render/Tests

| File | Purpose |
|---|---|
| [asset_fixture.c](asset_fixture.c) | Scene that mounts the pack it is given, or refuses to render. |
| [check_frame_watch.sh](check_frame_watch.sh) | Checks that the frame watch fails repeated work and passes one-off work. |
| [check_render_clock.sh](check_render_clock.sh) | Checks that a render's clock is its frame time, so its pictures repeat. |
| [check_scene_assets.sh](check_scene_assets.sh) | Checks that a scene's `scene_assets` packs are found, overridable, and required. |
| [frame_watch_fixture.c](frame_watch_fixture.c) | Scene that allocates or prints every frame or once. |
| [render_clock_fixture.c](render_clock_fixture.c) | Scene that fails when the engine's clock moves while it draws. |
| [test_code_layout.py](test_code_layout.py) | Checks pin discovery, cache-line spans, and generated-layout differences. |
| [test_markdown_fences.py](test_markdown_fences.py) | Checks that Markdown fences open and close as CommonMark does: tildes, longer closers, lists, quotes, nesting. |
