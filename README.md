# Autana

[![Host Tests](https://github.com/jose-villegas/autana/actions/workflows/host-tests.yml/badge.svg?branch=main)](https://github.com/jose-villegas/autana/actions/workflows/host-tests.yml)
[![QEMU Tests](https://github.com/jose-villegas/autana/actions/workflows/qemu-tests.yml/badge.svg?branch=main)](https://github.com/jose-villegas/autana/actions/workflows/qemu-tests.yml)
[![Build (Release)](https://github.com/jose-villegas/autana/actions/workflows/build-release.yml/badge.svg?branch=main)](https://github.com/jose-villegas/autana/actions/workflows/build-release.yml)
[![Build (Diagnostics)](https://github.com/jose-villegas/autana/actions/workflows/build-diagnostics.yml/badge.svg?branch=main)](https://github.com/jose-villegas/autana/actions/workflows/build-diagnostics.yml)

Autana is software for the [Waveshare ESP32-S3-Touch-AMOLED-1.8](https://www.waveshare.com/esp32-s3-touch-amoled-1.8.htm): a home screen that launches a falling-sand sandbox and software-rendered mesh flythroughs. Touch and board motion control the apps. The firmware draws each frame in software and sends its pixels directly to the board's AMOLED screen.

The papers and specifications behind its techniques are in [Citations](docs/Citations.md).

<table>
<tr><th width="33%">Boot and launcher</th><th width="33%">Falling Sand</th><th width="33%">Water</th></tr>
<tr><td width="33%"><img src="docs/images/overview/boot-launcher.webp" width="100%" alt="The boot animation growing a grid and moving the camera through it, dissolving into the launcher, whose backdrop ridge levels as the board rocks"></td><td width="33%"><img src="docs/images/overview/sand-simulation.webp" width="100%" alt="A volcano spilling toward a lake beside growing and burning trees as the board turns"></td><td width="33%"><img src="docs/images/overview/render-lab-water.webp" width="100%" alt="Water in a glass tank, seen from slightly above, sloshing as the board rocks side to side, splashing as it flips over and straight back twice, then settling"></td></tr>
<tr><td width="33%">A power-on, then the board rocking</td><td width="33%">The board turning</td><td width="33%">The board tilting</td></tr>
<tr><th width="33%">Bistro</th><th width="33%">Sponza</th><th width="33%">Capybaras, lit by probes</th></tr>
<tr><td width="33%"><a href="https://jose-villegas.github.io/autana/flights/bistro.html"><img src="docs/images/overview/render-lab-bistro-flight.webp" width="100%" alt="A camera flying along a textured Paris street of cafes, trees and parked scooters in baked light"></a></td><td width="33%"><a href="https://jose-villegas.github.io/autana/flights/sponza.html"><img src="docs/images/overview/render-lab-sponza-flight.webp" width="100%" alt="A camera moving through the textured Crytek Sponza atrium, its stone and fabric lit by baked light that keeps the coloured bounce"></a></td><td width="33%"><img src="docs/images/overview/render-lab-capybaras.webp" width="100%" alt="A capybara galloping past the blue, green and red curtains of the Sponza atrium, lit by the room and with its shadow under it, then eight capybaras walking and running on a meadow as the camera turns round them"></td></tr>
<tr><td width="33%">The whole camera path, at 2x speed here. The board draws these frames, about 15 a second. <a href="https://jose-villegas.github.io/autana/flights/bistro.html">Play it at full size and speed</a></td><td width="33%">The whole camera path. The board draws these frames, about 15 a second. <a href="https://jose-villegas.github.io/autana/flights/sponza.html">Play it at full size</a></td><td width="33%">The animal moves, so its light cannot be baked: it takes the room's from baked <a href="docs/render/frame/Light-Probes.md">light probes</a> as it gallops through Sponza, with a contact shadow. Then a herd of eight, on a meadow without probes</td></tr>
</table>

The Bistro street is a reduced copy of [Amazon Lumberyard Bistro](http://developer.nvidia.com/orca/amazon-lumberyard-bistro), Amazon Lumberyard 2017, from NVIDIA's Open Research Content Archive, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); its
[source notes](launcher/demo/bistro/source/copyright.txt) list the changes. The atrium is
[Crytek Sponza](https://casual-effects.com/data/), Frank Meinl, Crytek, as corrected by Morgan McGuire, under
[CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). Both are converted for the board, with their light baked in.

Image render commands are in each app's tools README ([sand](launcher/main/apps/sand/tools/README.md), [render lab](launcher/main/apps/render_lab/tools/README.md)) and the [render harness](docs/tools/Render-Harness.md#images-in-these-docs).

## Try it without a board

Use [Git Bash](https://git-scm.com/download/win) on Windows, or a terminal on Linux. You need a C compiler and CMake for your computer, plus a POSIX shell; **ESP-IDF and a board are not needed**. The renderer writes BMP files and also PNGs when Python has Pillow installed.

```sh
./launcher/tools/render/scenes/scene_viewer_render_host.sh
```

Open `launcher/tools/results/render/scene_viewer/landscape.bmp` to see the atrium. For a result in the terminal, run the portable tests:

```sh
./launcher/test/run_tests.sh
```

The test runner prints a verdict and saves its full log. It compiles and runs the parts of the firmware that do not need ESP32 peripherals. The [Testing Guide](docs/testing/README.md) explains what it covers; the [render harness](docs/tools/Render-Harness.md) lists other screens you can render. If the shell cannot find a C compiler or CMake, install them for your computer:

| System | Compiler and CMake setup |
|---|---|
| Windows | `winget install BrechtSanders.WinLibs.POSIX.UCRT Kitware.CMake` |
| Debian/Ubuntu | `sudo apt install build-essential cmake` |

## What is here

- **Falling Sand:** pour powders and liquids with touch; the board's motion sensor steers gravity. Gas, fire, heat, and material reactions make the sandbox interactive. Start with the [sand overview](docs/sand/README.md), then the [simulation details](docs/sand/Sand-Simulation.md).
- **Render Lab:** flythroughs of a textured Crytek Sponza with baked light, an animated capybara and a tank of simulated water that sloshes as the board tilts, all rendered in software. The [host renderer](launcher/main/apps/render_lab/tools/README.md) can produce still frames of these scenes without the board; its [console commands](launcher/main/apps/render_lab/README.md) drive it from autana.
- **Input Lab:** tap small targets and see how far the touch panel's reading lands from where you aimed; the numbers behind the touch correction, explained in the [touch notes](docs/input/Touch.md).
- **Self Test:** a hardware self-test report and developer controls in development builds. The power-on check runs in every build. [Build variants](docs/tools/Build-Variants.md) explains which tools ship in each image.

Project applications live under `launcher/main/apps/`; system applications live under `launcher/main/shell/apps/`. The shell calls an app once per frame and presents its drawing to the panel. [Building an App](docs/firmware/Building-an-App.md) shows the smallest implementation; [Firmware](docs/firmware/README.md) explains how the pieces fit.

## Run it on the board

The firmware targets the Waveshare ESP32-S3-Touch-AMOLED-1.8 specifically. For a board build, install the commit in `launcher/idf-pin.json` and its tools. A build without it stops and prints the clone and install commands. autana finds it under `C:\Espressif` or `~/esp`; `IDF_PATH` set for one command selects another checkout ([Which ESP-IDF](docs/tools/Build-Environment.md#which-esp-idf)). On Windows, use Git Bash for these commands; the build wrapper calls the ESP-IDF Windows environment through `cmd`.

```sh
./tools/autana flash dev
./tools/autana monitor 30
```

`flash dev` builds the checkout you run it from and flashes it; `monitor 30` reads the serial console for 30 seconds. Board operations use a device lock. To call `autana` by name from future terminals, run `scripts/add-tools-to-path.sh` from the checkout you keep. See the [CLI guide](docs/cli/README.md) for screenshots, tests on the chip, and recovery. The [flashing and toolchain notes](docs/notes/Flashing-and-Toolchain.md) cover board setup problems.

## Find your way around

| If you want to... | Read |
|---|---|
| Change a game or add one | [Building an App](docs/firmware/Building-an-App.md), [Building a Screen](docs/ui/Building-a-Screen.md) |
| Draw 3D, import a mesh or set up a scene | [3D rendering and scenes](docs/render/README.md), [Building a Scene](docs/render/Building-a-Scene.md) |
| Understand gravity estimation and input features | [Input docs](docs/input/README.md) |
| Understand the frame loop and drawing path | [Firmware](docs/firmware/README.md), [Graphics](docs/gfx/README.md) |
| Follow the sand simulation | [Sand docs](docs/sand/README.md), [Simulation](docs/sand/Sand-Simulation.md) |
| Use portable packages and check their fast-path contracts | [Packages](docs/packages/README.md) |
| Run or add tests | [Testing Guide](docs/testing/README.md) |
| Work with fonts and controls | [Text and Fonts](docs/gfx/Text-and-Fonts.md), [UI Toolkit](docs/ui/README.md) |
| Build, flash, test or drive the board with `autana` | [CLI guide](docs/cli/README.md), [board notes](docs/notes/README.md) |
| Render, check or generate with the repository's tools | [Tools index](docs/tools/README.md) |
| Estimate the board's current draw | [Power docs](docs/power/README.md), [Power budget](docs/power/Power-Budget.md) |
| Add tactile feedback | [Haptics](docs/haptics/README.md) |
| Play sounds or add one | [Audio docs](docs/audio/README.md), [Sound assets](docs/audio/Sound-Assets.md) |
| Check build flags and C style | [Build Variants](docs/tools/Build-Variants.md), [C Style Guide](docs/c-style/README.md) |
| Explore proposed work | [Rendering Roadmap](docs/plans/Autana-Rendering-Roadmap.md), [plans](docs/plans/README.md) |

The [`launcher/tools/` index](launcher/tools/README.md) maps build wrappers, generators, render scenes, and quality checks. `scripts/install-git-hooks.sh` installs optional local checks; [Mermaid diagrams](docs/tools/Mermaid-Diagrams.md) need `npm install -g @mermaid-js/mermaid-cli` if you edit them, and [math formulas](docs/tools/Math-Formulas.md) need `npm ci --prefix scripts/gates`. The complexity gate also needs `git submodule update --init`; see its [guide](docs/tools/Complexity-Gate.md).

Autana is actively developed by one maintainer and is not affiliated with Waveshare or Espressif. Its firmware is board-specific; its host tests and rendering tools let you explore substantial parts without hardware.
