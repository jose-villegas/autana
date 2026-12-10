"""Frame record streams: the packets a board's FRAMEREC sends over the console,
and the records inside them. A pure library, imported by
scripts/device/device.py's own `record` subcommand (`autana record`) and by
the tests; run as a script it summarises a saved stream:

    python framerec.py summary FILE [--json]

The board sends the stream as FRAMEREC_BIN packets
(main/shell/console/console_framerec.c), which console_packets.py splits
from the board's other lines. The bytes, joined in order, are the record
stream, the same bytes a host render writes with --record; its layout is main/render/record/frame_record_format.h,
whose enums RECORD_TYPES and MESH_KINDS are read from, and whose sizes the
struct formats below follow, a test holding them to that header. Standard library only, as screenshot.py, for the same
reason: it runs under ESP-IDF's Python.
"""

import argparse
import json
import struct
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build.c_enum import read_enum  # noqa: E402
from build.c_header import read_define, read_defines  # noqa: E402

FORMAT_HEADER = Path(__file__).resolve().parents[2] / "main/render/record/frame_record_format.h"
TEXTURE_HEADER = FORMAT_HEADER.parents[1] / "texture/r3d_texture.h"
# The stream version this reader reads; a HEADER of another is refused.
VERSION = read_define(FORMAT_HEADER, "FRAME_RECORD_VERSION")
ENUM_PREFIX = "FRAME_RECORD_"


def format_enum(name):
    """A frame_record_format.h enum, its members named without their prefix."""
    return {member.removeprefix(ENUM_PREFIX): value for member, value in read_enum(FORMAT_HEADER, name).items()}


TAG = read_define(Path(__file__).resolve().parents[2] / "main/shell/console/console_framerec.c", "FRAMEREC_TAG")

RECORD_TYPES = format_enum("frame_record_type_t")
RECORD_NAMES = {number: name for name, number in RECORD_TYPES.items()}
# Where a MESH's mesh came from.
MESH_KINDS = format_enum("frame_record_kind_t")

# FRAME flags
KEYFRAME = 1
AFTER_DROP = 2
GENERATED = 4

HEAD = struct.Struct("<HI")
HEADER = struct.Struct(f"<HHHH{read_define(FORMAT_HEADER, 'FRAME_RECORD_BUILD_ID_BYTES')}s")
PACK = struct.Struct("<BI32s")
FRAME = struct.Struct("<IIBHHI")
CHOICE = struct.Struct("<hBBHHH")
MESH = struct.Struct("<HBBBBB" + "BII" * 3 + "16f")
POSE = struct.Struct("<HHH" + "BII")
DYNMESH = struct.Struct("<HBBiIIBII")
CURVES = struct.Struct("<IHIB")
TEXTURING = struct.Struct("<IIIIIIIBB")
LTEX_HEADER = TEXTURE_HEADER.with_name("r3d_ltex_format.h")
PALETTE_COLOURS, PALETTE_STRIDE = read_defines(LTEX_HEADER, "R3D_TEXTURE_", ("COLOURS", "PALETTE_STRIDE"))
MATERIAL_COLORMAP_WORDS = read_define(TEXTURE_HEADER, "R3D_TEXTURE_LIGHT_LEVELS") * PALETTE_COLOURS
MATERIAL_PALETTE_BYTES = PALETTE_COLOURS * PALETTE_STRIDE
MATERIAL = struct.Struct(f"<BBBB{MATERIAL_PALETTE_BYTES}s{MATERIAL_COLORMAP_WORDS}H")
BLOB = struct.Struct("<10fB")
TUNE = struct.Struct("<32si")
CHECK = struct.Struct("<IHHI")
MATRIX = struct.Struct("<16f")
# LODSTATE is a packed u32 pick_round, raw r3d_lod_steer_t (padding included),
# then per-mesh u32 counts and words. HEADER build_id pins the steer size;
# this reader retains the body as opaque bytes, like VIEW and SETTINGS.
FIXED = {"HEADER": HEADER, "PACK": PACK, "FRAME": FRAME, "CHOICE": CHOICE, "MESH": MESH,
         "TUNE": TUNE, "CHECK": CHECK}


class StreamError(ValueError):
    """Bytes that are not a frame record stream."""


@dataclass
class Frame:
    index: int
    dt_ms: int
    flags: int
    instances: int
    batches: int
    bytes: int  # the frame's records after its FRAME
    records: list = field(default_factory=list)  # (type name, body bytes) after the FRAME

    @property
    def keyframe(self):
        return bool(self.flags & KEYFRAME)


@dataclass
class Stream:
    header: dict
    packs: dict = field(default_factory=dict)    # slot -> {"name", "crc32"}
    frames: list = field(default_factory=list)
    checks: dict = field(default_factory=dict)   # frame index -> {"width", "height", "crc32"}
    counts: Counter = field(default_factory=Counter)


def records(data):
    """Each (type name, body) in `data`, a type this reader does not know as
    its number, in order; a record cut short raises StreamError."""
    at = 0
    while at < len(data):
        if at + HEAD.size > len(data):
            raise StreamError(f"a record head cut short at byte {at}")
        number, length = HEAD.unpack_from(data, at)
        at += HEAD.size
        if at + length > len(data):
            raise StreamError(f"a {RECORD_NAMES.get(number, number)} record of {length} bytes cut short at byte {at}")
        name = RECORD_NAMES.get(number, number)
        body = data[at:at + length]
        fixed = FIXED.get(name)
        if fixed is not None and length != fixed.size:
            raise StreamError(f"a {name} record of {length} bytes; the format's is {fixed.size}")
        yield name, body
        at += length


def text(raw):
    return raw.rstrip(b"\0").decode("ascii", errors="replace")


def decode_tune(body):
    name, value = TUNE.unpack(body)
    return text(name), value


def decode_mesh(body):
    fields = MESH.unpack(body)
    index, kind, placed, faces, textured, backdrop = fields[:6]
    where = [tuple(fields[6 + 3 * i:9 + 3 * i]) for i in range(3)]
    kinds = {number: name for name, number in MESH_KINDS.items()}
    return {"index": index, "kind": kinds.get(kind, kind), "placed": bool(placed), "faces": bool(faces),
            "textured": bool(textured), "backdrop": bool(backdrop),
            "positions": where[0], "colours": where[1], "batch": where[2], "model": list(fields[15:])}


def framed_records(data):
    """Yield whole frames only, validating their records within the declared bytes."""
    at = 0
    while at < len(data):
        if len(data) - at < HEAD.size:
            raise StreamError(f"a record head cut short at byte {at}")
        _, length = HEAD.unpack_from(data, at)
        end = at + HEAD.size + length
        name, body = next(records(data[at:end]))
        at = end
        if name != "FRAME":
            yield name, body
            continue
        frame = Frame(*FRAME.unpack(body))
        end += frame.bytes
        if end > len(data):
            return
        try:
            rows = list(records(data[at:end]))
        except StreamError as error:
            raise StreamError(f"frame {frame.index}: {error}") from error
        yield name, body
        yield from rows
        at = end


def parse(data):
    """The stream in `data`: its header, packs, frames with their records, and
    the CHECK hashes by the frame they hash."""
    stream = None
    for name, body in framed_records(data):
        if stream is None:
            if name != "HEADER":
                raise StreamError(f"a stream opens with HEADER, not {name}")
            version, width, height, keyframe_every, build_id = HEADER.unpack(body)
            if version != VERSION:
                raise StreamError(f"frame record version {version}, expected {VERSION}")
            stream = Stream({"version": version, "panel_width": width, "panel_height": height,
                             "keyframe_every": keyframe_every, "build_id": text(build_id)})
            continue
        stream.counts[name] += 1
        if name == "FRAME":
            stream.frames.append(Frame(*FRAME.unpack(body)))
            continue
        if name == "PACK":
            slot, crc, pack_name = PACK.unpack(body)
            stream.packs[slot] = {"name": text(pack_name), "crc32": crc}
        elif name == "CHECK":
            index, width, height, crc = CHECK.unpack(body)
            stream.checks[index] = {"width": width, "height": height, "crc32": crc}
        if stream.frames:
            stream.frames[-1].records.append((name, body))
    if stream is None:
        raise StreamError("an empty stream: no HEADER")
    return stream


def summary(stream):
    frames = stream.frames
    return {
        **stream.header,
        "frames": len(frames),
        "keyframes": sum(f.keyframe for f in frames),
        "after_drop": sum(bool(f.flags & AFTER_DROP) for f in frames),
        "generated": sum(bool(f.flags & GENERATED) for f in frames),
        "first_index": frames[0].index if frames else None,
        "last_index": frames[-1].index if frames else None,
        "packs": {str(slot): pack for slot, pack in sorted(stream.packs.items())},
        "records": dict(sorted(stream.counts.items(), key=lambda item: str(item[0]))),
        "checks": len(stream.checks),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="framerec.py", description="Summarise a saved frame record stream.")
    sub = parser.add_subparsers(dest="command", required=True)
    summarise = sub.add_parser("summary", help="the header, frame and record counts of FILE")
    summarise.add_argument("file")
    summarise.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    with open(args.file, "rb") as source:
        stream = parse(source.read())
    result = summary(stream)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for key, value in result.items():
            print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, StreamError) as error:
        print(f"framerec: {error}", file=sys.stderr)
        sys.exit(1)
