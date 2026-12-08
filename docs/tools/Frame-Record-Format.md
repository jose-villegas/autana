# Frame record format

The bytes of a frame record stream: each drawn frame's render input, so a
host redraws the frame with the same renderer. A board streams it over the
console ([Console framing](Console-Framing.md#binary-packets-framerec)); a host
render writes it with `--record` ([Render harness](Render-Harness.md)).

| Format | Version | Writer (C) | Reader (Python) |
|---|---|---|---|
| frame record stream | `FRAME_RECORD_VERSION` 5 | [`frame_record.c`](../../launcher/main/render/record/frame_record.c) | [`framerec.py`](../../launcher/tools/device/framerec.py) |

The layout is [`frame_record_format.h`](../../launcher/main/render/record/frame_record_format.h).
The stream is cut at the renderer's input, not at scene state and not at
pixels: what reached `render_context_draw()` is all a redraw needs.

## Records

Every record is a head, then `length` bytes of body, little-endian. A reader
skips a type it does not know by its length. The type + length framing and
the keyframe as a state snapshot follow GFXReconstruct's capture files and
trimmed captures<sup>[[123]](../Citations.md#lunarg-gfxreconstruct)</sup>.

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 6
    bitWidth: 70
---
packet-beta
title Record head, 6 bytes before every body
0-1: "type"
2-5: "length"
```

| Part | At | Size |
|---|---|---|
| Stream header | 0 | one `HEADER` record |
| Frames | after the header | per frame: `FRAME`, then its `bytes` of records; a final `CHECK` may follow |

| Type | Number | Body |
|---|---|---|
| `HEADER` | 1 | version, panel size, keyframe interval, build id |
| `PACK` | 2 | a pack's slot, crc32 and name, before the first mesh that names it in a keyframe interval |
| `FRAME` | 3 | index, dt, flags, instance and batch counts, following record bytes |
| `VIEW` | 4 | the frame's `render_view_t`, as the engine holds it |
| `CHOICE` | 5 | the resolution step, whether the frame was generated, the scale, the clear colour, drawn width and height |
| `MESH` | 6 | a drawn mesh: kind, where its arrays live, model matrix |
| `POSE` | 7 | skin location, one `float[16]` per joint, then `u8[3]` per lit vertex |
| `DYNMESH` | 8 | a mesh built this frame: then `float[3]` + `u8[3]` per vertex, `u16[3]` per triangle, and a textured mesh's `i16[2]` UV per vertex; the ids of the curves and texturing the app attached |
| `TUNE` | 9 | a tunable's value: on a keyframe each off its initial, else each that changed |
| `CHECK` | 10 | the crc32 of a keyframe's composed picture, carried by the next frame the sink takes |
| `SETTINGS` | 11 | the context's `render_settings_t`, on keyframes and changes |
| `LODSTATE` | 12 | pre-draw pick phase, triangle-budget steering and coarse LOD words for every instance and every batch copy |
| `CURVES` | 13 | curves an app attached to a built mesh, named by id: the rows, then their knots |
| `TEXTURING` | 14 | texturing an app attached to a built mesh, named by id: its materials, cluster charts and shifts, and triangle codes |
| `CONTACT` | 15 | one `contact_blobs_draw()` of the frame: its footprints and their masks |

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #8fb3ee !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(6) rect:nth-of-type(1) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 8
    bitWidth: 70
---
packet-beta
title HEADER content, 40 bytes after the head
0-1: "version"
2-3: "panel_width"
4-5: "panel_height"
6-7: "keyframe_every"
8-39: "build_id"
```

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #8fb3ee !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(6) rect:nth-of-type(1) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 8
    bitWidth: 70
---
packet-beta
title PACK content, 37 bytes after the head
0-0: "slot"
1-4: "crc32"
5-36: "name"
```

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #c7aaee !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(5) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(6) { fill: #93d6b0 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 17
    bitWidth: 50
---
packet-beta
title FRAME content, 17 bytes after the head
0-3: "index"
4-7: "dt_ms"
8-8: "flags"
9-10: "instances"
11-12: "batches"
13-16: "bytes"
```

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 6
    bitWidth: 120
---
packet-beta
title CHOICE content, 10 bytes after the head
0-1: "step"
2-2: "generated"
3-3: "scale_percent"
4-5: "clear"
6-7: "width"
8-9: "height"
```

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(5) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(6) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(7) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(8) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(9) { fill: #f4a885 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(3) { fill: #f4a885 !important; } g:nth-of-type(3) rect:nth-of-type(4) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(5) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(6) { fill: #f4a885 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #f4a885 !important; } g:nth-of-type(4) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(6) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(7) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(8) rect:nth-of-type(1) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 16
    bitWidth: 64
---
packet-beta
title MESH content, 98 bytes after the head
0-1: "index"
2-2: "kind"
3-3: "placed"
4-4: "faces"
5-5: "tex"
6-6: "backdrop"
7-7: "pack"
8-11: "entry"
12-15: "offset"
16-16: "pack"
17-20: "entry"
21-24: "offset"
25-25: "pack"
26-29: "entry"
30-33: "offset"
34-97: "model"
```

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(5) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(6) { fill: #f4a885 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 16
    bitWidth: 50
---
packet-beta
title POSE content head, 15 bytes after the record head
0-1: "index"
2-3: "joints"
4-5: "lit"
6-6: "pack"
7-10: "entry"
11-14: "offset"
```

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #93d6b0 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(4) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(4) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(1) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 8
    bitWidth: 120
---
packet-beta
title DYNMESH content head, 25 bytes after the record head
0-1: "index"
2-2: "fitted"
3-3: "double_sided"
4-7: "position_scale"
8-11: "vertices"
12-15: "triangles"
16-16: "textured"
17-20: "curves"
21-24: "texturing"
```

`curves` and `texturing` name a `CURVES` and a `TEXTURING` record by id, or
are 0 for none.

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(4) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(3) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(4) { fill: #8fb3ee !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 12
    bitWidth: 60
---
packet-beta
title TUNE content, 36 bytes, and CHECK content, 12 bytes, after the head
0-31: "name"
32-35: "value"
36-39: "index"
40-41: "width"
42-43: "height"
44-47: "crc32"
```

A `MESH` names three places, each a pack slot, entry and byte offset: its positions, its
colours, and for a batch the copies' places. `faces` says which colours: 1 for one
RGB565 per triangle, 0 for RGB888 per vertex. A mesh the app made has
`FRAME_RECORD_NO_PACK` and `FRAME_RECORD_NO_ENTRY` there; its data rides in
the same frame's `POSE` or `DYNMESH`.

| Offset | Size | Field | Meaning |
|---:|---:|---|---|
| 5 | 1 | `textured` (`tex`) | 1 when the mesh drew with texturing, 0 otherwise. For a pack mesh, replay opens its LUVS and material siblings in the positions pack. |
| 6 | 1 | `backdrop` | 1 when the instance drew as a backdrop, 0 otherwise. |

`POSE.skin` names the skin entry. Its palette follows the head, then `lit`
vertex colours when the posed mesh owns its lighting. `SETTINGS` and `VIEW`
carry the engine structs; writer and reader must share their layout.

| Kind | Number | The mesh |
|---|---|---|
| `STATIC` | 0 | a pack mesh as it is |
| `BATCH` | 1 | a pack mesh's copies, placed by a pack batch |
| `SKINNED` | 2 | a pack mesh posed by the `POSE` of the same index |
| `BUILT` | 3 | built at run time from the `DYNMESH` of the same index |

## LODSTATE

A keyframe is a full restart point. `LODSTATE` captures what picking reads
before that frame draws, because picking updates the coarse words and
advances the context's phase and triangle-budget steering.

```mermaid
flowchart LR
    Phase["Pick phase and steering"] --> Count["Mesh word count"]
    Count --> Words["Coarse words"]
    Words --> Next{"More meshes?"}
    Next -->|yes| Count
    Next -->|no| Draw["Draw keyframe"]
```

| Field | Encoding |
|---|---|
| Pick phase | `u32 raster.pick_round` |
| Steering | raw `r3d_lod_steer_t`, including its padding, as the engine holds it: tolerances, picked coverage, histogram halves, bin, drawn triangles, frame count and settled flag |
| Mesh word count | `u32`, one for each mesh in FRAME order |
| Coarse words | `u32[word_count]`; a pack mesh or a built one holds group flags followed by curve flags, then run flags. Batches hold only group flags, in copy order |

The prefix is packed `{uint32_t pick_round; r3d_lod_steer_t steer;}`.
HEADER’s build id pins the steering layout and size. `framerec.py` keeps
LODSTATE opaque; replay uses the matching engine build to read it.

The record follows the keyframe's meshes. Replay resolves those meshes,
then restores the snapshot before drawing. Seeking draws forward from the
keyframe; a generated frame warps the preceding drawn frame through its VIEW.

## Built data

An app can attach curves and texturing of its own to a mesh it builds. They
go once, as a `CURVES` or `TEXTURING` record whose id is the crc32 of its
bytes, before the first `DYNMESH` that names it in a keyframe interval. A
keyframe sends them again, so a reader that seeks to it needs nothing earlier.
A reader keeps them by id and refuses a `DYNMESH` naming an id it has not read.

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #93d6b0 !important; } g:nth-of-type(2) rect:nth-of-type(4) { fill: #93d6b0 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 11
    bitWidth: 80
---
packet-beta
title CURVES content head, 11 bytes, then the rows and knots
0-3: "id"
4-5: "curves"
6-9: "knots"
10-10: "runs"
```

| After the head | Size | Holds |
|---|---|---|
| rows | `curves` × 16 | each curve's first knot, knot count and box, as an LCRV row |
| knots | `knots` × 10 | each knot's position, radius and colour |

`runs` is 1 when the mesh had each run's box; the reader computes them, and
every knot's error, again from the rows and knots.

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #93d6b0 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #93d6b0 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #93d6b0 !important; } g:nth-of-type(4) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(2) { fill: #93d6b0 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 8
    bitWidth: 120
---
packet-beta
title TEXTURING content head, 29 bytes
0-3: "id"
4-7: "vertices"
8-11: "clusters"
12-15: "triangles"
16-19: "uvs"
20-23: "cluster_rows"
24-27: "code_bytes"
28-28: "materials"
```

| After the head | Size | Holds |
|---|---|---|
| each material | 1,027, then its levels' texels | `format`, `size_log2`, `levels`, then the `u16[32][16]` colormap: RGB565 per light level and colour |
| texels | `r3d_texture_level_bytes()` per level | level 0 and each mip, row-major |
| cluster charts | `cluster_rows` × 2 | each cluster's material per chart, or `R3D_TEXTURE_NONE` |
| cluster shifts | `cluster_rows` × 4 | where each cluster's chart 1 UVs sit from its vertex index |
| triangle codes | `code_bytes` | each triangle's chart, `R3D_TEXTURE_UVS_CODE_BITS` each |

The four counts after the id are the texturing's own. Its UVs are the ones
the mesh's build copied, in the `DYNMESH`.

## CONTACT

Contact shadows draw after the frame's geometry. Each `contact_blobs_draw()`
of a drawn frame is one `CONTACT` record, in draw order: a `u16` count, then
each footprint.

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(4) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(5) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(6) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(6) rect:nth-of-type(2) { fill: #e3e3e3 !important; } g:nth-of-type(7) rect:nth-of-type(1) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 8
    bitWidth: 120
---
packet-beta
title CONTACT footprint, 41 bytes
0-11: "centre"
12-23: "u"
24-35: "v"
36-39: "strength"
40-40: "masked"
```

`centre`, `u` and `v` are `float[3]` each. A footprint with `masked` 1 is
followed by its 32 × 32 coverage mask, `CONTACT_MASK_BYTES` bytes.

## Rules

| Rule | Detail |
|---|---|
| Keyframes | a full restart point, including pre-draw `LODSTATE`; every `FRAME_RECORD_KEYFRAME_EVERY` frames, and the frame after a drop: a `MESH` for every drawn mesh and every pack, curves and texturing named again; between them only a `MESH` whose mesh, arrays, matrix, texturing or backdrop flag changed. A generated frame due one passes it to the next drawn frame |
| A keyframe's picture | drawn from its own records: the recording forgets the rows partial redraw keeps and the rows settle refined, so every row draws live that frame, and a recorded keyframe costs a full redraw |
| A frame is whole or absent | the recorder sizes a frame, then hands it over in slices or drops it before its first byte; the next `FRAME` sets `FRAME_RECORD_AFTER_DROP`. A stream cut mid-frame (the board abandoned it) ends in a frame its `FRAME` count says is not whole |
| Pack identity | a `PACK`'s crc32 is the one its pack header states: a reader loads the same pack bytes and checks them against it |
| Resident copies | a scene that copies pack meshes into its own memory tells the asset store (`asset_store_copies_add()`), so the copies are named by the entries they copy |
| Generated frames | a `FRAME` flagged `FRAME_RECORD_GENERATED` was warped from the last drawn frame and has no `MESH` |
| Picture check | `CHECK` hashes the half picture or the framebuffer, whichever the compose wrote, rows top to bottom; a host redraw is compared against it, as apitrace compares replayed images with references<sup>[[124]](../Citations.md#apitrace-usage)</sup> |
| Live drops | a board drops whole frames between keyframes when its send ring is full and counts them, as target tracers count what their buffer lost<sup>[[125]](../Citations.md#segger-systemview)</sup>; a keyframe, or a frame while FREEZE holds the picture, waits for room instead |
| Reading | a stream that does not open with a `HEADER` of its fixed length is refused from that first head, before any length it claims is waited on; a `HEADER` of another `FRAME_RECORD_VERSION` is refused too |
| Builds | development and host builds only: in a release build every `frame_record_*` call is an empty inline |
| Owners | type numbers, flags and sizes: [`frame_record_format.h`](../../launcher/main/render/record/frame_record_format.h); the interval and stage name: [`frame_record.h`](../../launcher/main/render/record/frame_record.h) |

`framerec.py summary FILE` prints a stream's header and its frame and record
counts.
