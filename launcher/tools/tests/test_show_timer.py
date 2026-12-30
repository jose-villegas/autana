"""Run the raster on a host with observable frame-cost brackets."""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "launcher/tools"))

from build import packages  # noqa: E402
from render.engine_sources import engine_sources  # noqa: E402


@unittest.skipUnless(shutil.which("gcc"), "needs gcc")
class ShowTimerTests(unittest.TestCase):
    def test_show_is_charged_once(self):
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            header = work / "profile/frame_cost.h"
            header.parent.mkdir(parents=True)
            header.write_text('#include <string.h>\nextern int shows;\n'
                              '#define FRAME_COST_BEGIN(mark) ((void)0)\n'
                              '#define FRAME_COST_END(mark, name) (shows += !strcmp(name, "r3d.show"))\n')
            source = work / "probe.c"
            source.write_text('''#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include "render/raster.h"
#include "render/view/raster_show.h"
#include "r3d_quad_mesh.h"
#include "core/app_heap.h"
#include "draw/draw.h"
#include "gfx/present/gfx_present.h"
int shows;
/* The render sources reach these on paths the probe never takes. ELF --gc-sections drops those references; PE
 * links them, so the probe stands in for their owners. */
bool app_heap_contains(const void* pointer) { (void)pointer; return false; }
void* app_heap_alloc(size_t bytes) { return malloc(bytes); }
void app_heap_free(void* pointer) { free(pointer); }
void draw_line(int x0, int y0, int x1, int y1, gfx_color_t color) { (void)x0; (void)y0; (void)x1; (void)y1; (void)color; abort(); }
void draw_pixel(int x, int y, gfx_color_t color) { (void)x; (void)y; (void)color; abort(); }
int64_t gfx_present_waited_us(void) { abort(); }
int main(void) {
    const int16_t positions[4][3] = {{-4, -4, 0}, {4, -4, 0}, {4, 4, 0}, {-4, 4, 0}};
    r3d_quad_t quad;
    r3d_quad_init(&quad, positions);
    r3d_instance_t instance = {.mesh = &quad.mesh};
    raster_t r = {.width = 8, .height = 8, .instances = &instance, .instance_count = 1};
    const transformf_t pose = transformf_looking((vec3f_t){0, 0, 100}, (vec3f_t){0, 0, -100}, (vec3f_t){0, 1, 0});
    const render_view_t view = render_view_make(&pose, .5f, 1, (viewport_t){r.width, r.height, 0});
    raster_attachment_t a = raster_depth_view(NULL);
    const raster_attachment_t* attachments[] = {&a};
    r.attachments = attachments;
    r.attachment_count = 1;
    r.scratch = malloc(raster_scratch_bytes(&r));
    raster_draw(&r, &view);
    raster_show(&r);
    assert(shows == 1);
    free(r.scratch);
    return 0;
}
''')
            binary = work / "probe.exe"
            main = ROOT / "launcher/main"
            # The owners of what the render sources call, the host's file-backed asset store among them.
            owners = ("core/job.c", "core/tune.c", "asset/asset_pack.c", "asset/asset_table.c", "asset/asset_store.c",
                      "asset/asset_store_file.c", "asset/asset_file.c")
            sources = [*sorted((main / "render").rglob("*.c")), *(main / name for name in owners)]
            sources += engine_sources("packages")[0]
            command = ["gcc", "-std=gnu11", "-ffunction-sections", "-fdata-sections",
                       "-I", str(work), *(arg for root in packages.include_roots() for arg in ("-I", str(root))),
                       "-I", str(ROOT / "launcher/test/stubs"), str(source),
                       "-I", str(ROOT / "launcher/test"),
                       *map(str, sources),
                       "-Wl,--gc-sections", "-lm", "-o", str(binary)]
            built = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            ran = subprocess.run([str(binary)], capture_output=True, text=True)
            self.assertEqual(ran.returncode, 0, ran.stderr)


if __name__ == "__main__":
    unittest.main()
