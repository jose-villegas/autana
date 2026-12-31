# Autana

[![Host Tests](https://github.com/jose-villegas/autana/actions/workflows/host-tests.yml/badge.svg?branch=main)](https://github.com/jose-villegas/autana/actions/workflows/host-tests.yml)
[![QEMU Tests](https://github.com/jose-villegas/autana/actions/workflows/qemu-tests.yml/badge.svg?branch=main)](https://github.com/jose-villegas/autana/actions/workflows/qemu-tests.yml)
[![Build (Release)](https://github.com/jose-villegas/autana/actions/workflows/build-release.yml/badge.svg?branch=main)](https://github.com/jose-villegas/autana/actions/workflows/build-release.yml)
[![Build (Development)](https://github.com/jose-villegas/autana/actions/workflows/build-diagnostics.yml/badge.svg?branch=main)](https://github.com/jose-villegas/autana/actions/workflows/build-diagnostics.yml)

Firmware for the [Waveshare ESP32-S3-Touch-AMOLED-1.8](https://www.waveshare.com/esp32-s3-touch-amoled-1.8.htm) that draws falling sand, water and 3D scenes in software, steered by touch and tilt.

The papers and specifications behind its techniques are in [Citations](docs/Citations.md).

<table>
<tr><th width="33%">Boot and launcher</th><th width="33%">Falling Sand</th><th width="33%">Water</th></tr>
<tr><td width="33%"><img src="docs/images/overview/boot-launcher.webp" width="100%" alt="The boot animation growing a grid and moving the camera through it, dissolving into the launcher, whose backdrop ridge levels as the board rocks"></td><td width="33%"><img src="docs/images/overview/sand-simulation.webp" width="100%" alt="A volcano spilling toward a lake beside growing and burning trees as the board turns"></td><td width="33%"><img src="docs/images/overview/render-lab-water.webp" width="100%" alt="Water in a glass tank, seen from slightly above, sloshing as the board rocks side to side, splashing as it flips over and straight back twice, then settling"></td></tr>
<tr><th width="33%">Bistro</th><th width="33%">Sponza</th><th width="33%">Capybaras, lit by <a href="docs/render/frame/Light-Probes.md">probes</a></th></tr>
<tr><td width="33%"><a href="https://jose-villegas.github.io/autana/flights/bistro.html"><img src="docs/images/overview/render-lab-bistro-flight.webp" width="100%" alt="A camera flying the whole path along a textured Paris street of cafes, trees and parked scooters in baked light, shown at 2x speed; the board draws about 15 frames a second. Click for the full video"></a></td><td width="33%"><a href="https://jose-villegas.github.io/autana/flights/sponza.html"><img src="docs/images/overview/render-lab-sponza-flight.webp" width="100%" alt="A camera moving through the textured Crytek Sponza atrium, its stone and fabric lit by baked light that keeps the coloured bounce; the board draws about 15 frames a second. Click for the full video"></a></td><td width="33%"><img src="docs/images/overview/render-lab-capybaras.webp" width="100%" alt="A capybara galloping past the blue, green and red curtains of the Sponza atrium, lit by the room and with its shadow under it, then idling as a smaller one runs up behind it, then eight capybaras walking and running on a meadow as the camera turns round them"></td></tr>
</table>

## What is here

- [Falling Sand](docs/sand/README.md): powders, liquids, gas and fire that follow the board's tilt
- [Render Lab](launcher/main/apps/render_lab/README.md): 3D scenes drawn in software
- [Input Lab](docs/input/Touch.md): measures how precise the touch panel is
- [Self Test](docs/tools/Build-Variants.md): checks the hardware

## Edit its scenes on your computer

[Loupe](https://github.com/jose-villegas/loupe) is Autana's desktop editor: open these scenes, change them and look inside a frame, without a board.

<table>
<tr><th width="33%">Move objects</th><th width="33%">Shape camera paths</th><th width="33%">See the baked light</th></tr>
<tr><td width="33%"><a href="https://github.com/jose-villegas/loupe"><img src="https://raw.githubusercontent.com/jose-villegas/loupe/main/docs/shots/editor.png" width="100%" alt="Loupe with the capybara scene open and move handles on the capybara"></a></td><td width="33%"><a href="https://github.com/jose-villegas/loupe"><img src="https://raw.githubusercontent.com/jose-villegas/loupe/main/docs/shots/path-keys.png" width="100%" alt="Loupe with Sponza open, a camera's path and its keys drawn over the picture"></a></td><td width="33%"><a href="https://github.com/jose-villegas/loupe"><img src="https://raw.githubusercontent.com/jose-villegas/loupe/main/docs/shots/probes-view.png" width="100%" alt="Loupe with Sponza open, a grid of balls showing the light baked at each probe"></a></td></tr>
</table>

## Run it on the board

[Install it from the browser](https://jose-villegas.github.io/autana/flash/). To build it yourself, do the [first setup](docs/tools/Build-Environment.md#first-setup), then:

```sh
./tools/autana flash dev
./tools/autana monitor 30
```

## Docs

| To | Read |
|---|---|
| Add an app or a screen | [Building an App](docs/firmware/Building-an-App.md), [Building a Screen](docs/ui/Building-a-Screen.md) |
| Draw a 3D scene | [Building a Scene](docs/render/Building-a-Scene.md) |
| Change the sand | [Sand docs](docs/sand/README.md) |
| Run the tests | [Testing Guide](docs/testing/README.md) |
| Use `autana` | [CLI guide](docs/cli/README.md) |
| Try it without a board | [Sand in the browser](https://jose-villegas.github.io/autana/sand/), [scenes on your computer](docs/tools/Render-Harness.md) |
| Find anything else | [All docs](docs/README.md) |

Autana has one maintainer and is not affiliated with Waveshare or Espressif.

## Model credits

Bistro: [Amazon Lumberyard Bistro](http://developer.nvidia.com/orca/amazon-lumberyard-bistro), Amazon Lumberyard 2017, NVIDIA ORCA, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), [reduced](launcher/demo/bistro/source/copyright.txt).
Sponza: [Crytek Sponza](https://casual-effects.com/data/), Frank Meinl, Crytek, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). Bistro and Sponza are converted for the board, with baked light.
Capybara: Javiera Krinfokai, [for Autana and Loupe only](launcher/demo/capybara/copyright.txt).
