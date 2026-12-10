# MCOP v2 copy manifest

The copy manifest inside a host bake bundle; it never reaches the board. The bundle cache is [Bakes.md](../Bakes.md).

An APAK `.bundle` caches mesh products and a `copies` MCOP manifest.
`r3d/mesh_bundle.py` owns its reader and writer. Pack building ships the
products and discards the manifest; SCNE contains the authored rest and copies.

String offsets count from the string content's first byte.

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #8fb3ee !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #ffffff !important; stroke-dasharray: 4 3 !important; } g:nth-of-type(2) rect:nth-of-type(3) { fill: #93d6b0 !important; } g:nth-of-type(3) rect:nth-of-type(1) { fill: #f4a885 !important; } g:nth-of-type(3) rect:nth-of-type(2) { fill: #93d6b0 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 8
    bitWidth: 70
---
packet-beta
title MCOP v2 header, 16 bytes at 0, one cell a byte
0-1: "version"
2-3: "reserved"
4-7: "copy_count"
8-11: "strings_off"
12-15: "strings_size"
```

| Part | At | Size |
|---|---|---|
| Header | 0 | `mesh_bundle.HEADER.size` |
| Copy registry | `HEADER.size` | One `NAME`, `TRANSFORM`, `RENDERER`, `FAR` and `METADATA` per copy |
| Content: strings | `strings_off` | `strings_size` bytes, NUL-terminated UTF-8 strings |

`mesh_bundle.py` defines each copy's rows independently of SCNE:

| Row | Encoding |
|---|---|
| `NAME` | NUL-padded copy name, `asset_pack.NAME_BYTES` bytes |
| `TRANSFORM` | Local matrix and position, 12 float32 values |
| `RENDERER` | Colour set, uint16; NUL-padded mesh id, `asset_pack.NAME_BYTES` bytes |
| `FAR` | NUL-padded far mesh id, `asset_pack.NAME_BYTES` bytes; far error, float32 in model units |
| `METADATA` | uint32 string offsets for owner, first source, copy source and sorted JSON match map |

```mermaid
---
config:
  themeCSS: "g:nth-of-type(2) rect:nth-of-type(1) { fill: #e3e3e3 !important; } g:nth-of-type(2) rect:nth-of-type(2) { fill: #e3e3e3 !important; } .packetLabel { fill: #1b1b1b !important; }"
  packet:
    bitsPerRow: 36
    bitWidth: 24
---
packet-beta
title MCOP FAR row, one cell a byte
0-31: "far"
32-35: "far_error"
```

An impostor is a masked `~far` mesh with its own colour sets in the same
order as the geometry mesh. The copy's colour set selects both. An absent
impostor has an empty id and zero error. A copy whose impostor stands in at
every measured height names the `~far` mesh as its `mesh`; its `FAR` id is
empty and its error zero, and its shape stores no geometry mesh.

For a card copy, the match map names the source `material`. The optional
`objects` list names the source objects represented by the cards. A match
with only a material covers all its source objects.

Pack building writes each shape's copies as one SCNE batch, on a child of the authored renderer ([Batches](SCNE.md#batches)).
SCNE names carry hashes computed by `build.name_hash`; MCOP names have no hash.

The reader rejects unknown versions, nonzero reserved fields, invalid section
bounds, duplicate names, nonfinite transforms, invalid far errors and invalid
string offsets.
Entries are sorted by name; string interning follows copy and metadata order.
