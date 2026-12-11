# TRCK v4 animation tracks

One animation clip: keyed fields bound by object path ([Animation-Tracks.md](../../render/animation/Animation-Tracks.md)). Layout defines: [`anim/anim_tracks_format.h`](../../../launcher/main/anim/anim_tracks_format.h).

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #8fb3ee !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #f4a885 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #c7aaee !important; } g:nth-of-type(4) rect:nth-of-type(2) { fill: #ffffff !important; stroke-dasharray: 4 3 !important; } g:nth-of-type(4) rect:nth-of-type(3) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 8
    bitWidth: 110
---
packet-beta
title Header, 20 bytes at 0, one cell a byte
0-1: "version = 4"
2-3: "binding_count"
4-7: "duration_ms"
8-11: "strings_off"
12-15: "strings_size"
16: "root"
17: "0"
18-19: "ground_mm_s"
```

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(5) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #f4a885 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #f4a885 !important; } g:nth-of-type(3) rect:nth-of-type(3) { fill: #93d6b0 !important; } g:nth-of-type(3) rect:nth-of-type(4) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(5) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 16
    bitWidth: 56
---
packet-beta
title Binding registry, one 28-byte row a binding from byte 20
0-1: "path"
2-3: "field"
4-7: "component"
8-11: "path_hash"
12-15: "field_hash"
16-19: "times_off"
20-23: "values_off"
24-25: "keys"
26: "type"
27: "interp"
```

| Part | At | Size |
|---|---|---|
| Header | 0 | 20 bytes |
| Binding registry | 20 | 28 bytes a binding; `path` and `field` are offsets within the strings |
| Content: strings | `strings_off` | `strings_size` bytes: deduplicated UTF-8 object paths and field names, each NUL terminated |
| Content: key arrays | each row's `times_off` and `values_off` | per binding, `keys` times (`f32`), then `keys * width` values (`f32`); a cubic binding holds in-tangent, value and out-tangent per key, so `3 * keys * width` |

| Rule | Detail |
|---|---|
| Owners | `ANIM_TRACKS_VERSION`, `_HEADER_SIZE` (20), `_GROUND_PER_M` (1000), `_ROW_SIZE` (28), `_ALIGNMENT` (4), `_CUBIC_RUNS` (3), `ANIM_BINDING_STRING_MAX` (255), `ANIM_ROOT_SCENE` (0), `ANIM_ROOT_SKELETON` (1) in `anim_tracks_format.h` |
| Header | `root` is `ANIM_ROOT_SCENE` or `ANIM_ROOT_SKELETON`; the pad byte is zero; `binding_count` at most 65535 |
| Ground speed | `ground_mm_s` (`u16`, mm/s): how fast the clip's planted foot slides back under its root joints at playback 1, so a character moving at that speed plays it at rate 1. The bake measures it: the median, over the clip sampled `GROUND_SAMPLES_PER_S` times a second, of the lowest leaf joint's horizontal speed against the root joints' mean. 0 for a clip that drives no skeleton, a clip of one instant, and a clip whose planted foot does not slide (standing still). |
| Strings | `strings_off` a multiple of 4, at or after the registry's end; a path or field is nonempty, at most `ANIM_BINDING_STRING_MAX` bytes, with no NUL, and ends inside the table, which fits a 16-bit offset |
| Hashes | FNV-1a 32 of each string's bytes via `name_hash`; stored equals computed and is nonzero, else `ASSET_ERR_FORMAT`. The bake refuses collisions among a clip's paths or among its fields. |
| Component | `u32` code, nonzero; written as `ASSET_TYPE` tags such as `ANIM_COMPONENT_TRANSFORM` (`TRNS`); the writer allows one binding per path, component and field |
| Type | An `anim_value_t` code. `ANIM_VALUE_WIDTHS` in `anim_track.h` gives the stored width. |
| Name values | `ANIM_VALUE_NAME` stores a `name_hash_t` as two float32 integers, high 16 bits first. Name keys require step interpolation. |
| Interp | an `anim_interp_t` code: step, linear or cubic |
| Keys | at least 1, at most 65535; times finite and strictly increasing, values finite, in seconds and the field's units |
| Arrays | 4-aligned, after the strings, inside the entry |
| Order | header, registry, strings, key arrays in registry order; all pad and gap bytes zero |
| Errors | `ASSET_ERR_VERSION` for another version; `ASSET_ERR_BOUNDS` for an unaligned base, a short header or registry, or strings or arrays out of place; `ASSET_ERR_FORMAT` for an unknown root, type or interpolation, a zero component or key count, nonzero padding, an unterminated string, or a time or value that is not finite or not increasing |
| Python | the reader makes the same layout and curve checks |

A row's `component` and `field` name what it drives. The components a scene binds:

| Component | Defined in | Fields |
|---|---|---|
| `TRNS` | `ANIM_COMPONENT_TRANSFORM`, `anim/anim_tracks_format.h` | `position` vec3, `rotation` quaternion, `scale` vec3 (`anim/pose/anim_pose.c`) |
| `CAMR` | `ANIM_COMPONENT_CAMERA`, `scene/camera/lens.h` | `half_fov_short_tan` float, `near_z` float (`LENS_FIELDS` in `scene/camera/lens.c`); the glTF bake writes only `half_fov_short_tan` |
| `ANMR` | `ANIM_COMPONENT_ANIMATOR`, [animator.h](../../../launcher/main/scene/animator/animator.h) | `clip` name, `speed` float, `blend_ms` float. All require step interpolation. |

A [director](../../render/scene/Scene-Files.md#director) resolves a scene
track's role path through its bindings. For [clip blocks](../../render/animation/Animation-Tracks.md#clip-blocks),
the target's skinned animator supplies the clip slots for `ANMR.clip` name keys.

[Binding any field](../../render/animation/Animation-Tracks.md#binding-any-field) adds a component.
