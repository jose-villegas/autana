"""Drive the development scene viewer through a caller's locked console."""

import base64
import hashlib
import sys
import time
import zlib
from pathlib import Path
from urllib.parse import quote, unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asset import asset_pack
from build.c_header import read_define

WIRE = Path(__file__).resolve().parents[2] / "main/apps/scene_viewer/live_scene.h"
PROTOCOL = read_define(WIRE, "LIVE_SCENE_PROTOCOL")
BLOCK_BYTES = read_define(WIRE, "LIVE_SCENE_BLOCK_BYTES")
TIMEOUT = 4
OPEN_TIMEOUT = 15


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="show the viewer, protocol and scene generation")
    open_scene = actions.add_parser("open", help="open a scene from the board's flash")
    upload = actions.add_parser("upload", help="upload an APAK and open a scene from it")
    upload.add_argument("pack", type=Path)
    for action in (open_scene, upload):
        action.add_argument("scene")
        action.add_argument("--camera")
    transform = actions.add_parser("transform", help="set an entity's local position, quaternion and scale")
    transform.add_argument("entity")
    transform.add_argument("value", type=float, nargs=10, metavar="TRS")
    camera = actions.add_parser("camera", help="select a scene camera, optionally set its projection")
    camera.add_argument("entity")
    camera.add_argument("--projection", type=float, nargs=2, metavar=("FOV_TAN", "NEAR"))
    view = actions.add_parser("view", help="set an independent world pose and projection")
    view.add_argument("value", type=float, nargs=9, metavar="POSE_LENS")
    enabled = actions.add_parser("enabled", help="set an entity's enabled flag")
    enabled.add_argument("entity")
    enabled.add_argument("value", choices=("0", "1"))


def wire_name(name):
    if name is None:
        return "-"
    return "%2D" if name == "-" else quote(name, safe="")


class Viewer:
    def __init__(self, connection, exchange):
        self.connection = connection
        self.exchange = exchange

    def request(self, line, terminal, ident=None, timeout=TIMEOUT):
        stops = [terminal, "LIVE_REFUSED 0 "]
        if ident is not None:
            stops.append(f"LIVE_REFUSED {ident} ")
        replies, complete, _ = self.exchange(self.connection, f"LIVE {line}", "LIVE_", stops, timeout)
        if not complete:
            raise RuntimeError(f"LIVE {line.split()[0]}: no complete reply")
        if replies[-1].startswith("LIVE_REFUSED "):
            _, _, reason, name = replies[-1].split()
            where = "" if name == "-" else f" ({unquote(name)})"
            raise RuntimeError(f"LIVE {line.split()[0]}: {reason}{where}")
        return replies[-1].split()

    def status(self):
        _, protocol, apak, scne, maximum, viewing, generation = self.request("STATUS", "LIVE_STATUS ")
        if int(protocol) != PROTOCOL:
            raise RuntimeError(f"viewer protocol {protocol}, CLI supports {PROTOCOL}")
        return int(apak), int(scne), int(maximum), int(viewing), int(generation)

    def enter(self):
        replies, complete, _ = self.exchange(self.connection, "OPEN Scene Viewer", "OPEN_",
                                             ("OPEN_OK ", "OPEN_ERR "), OPEN_TIMEOUT)
        if not complete or not replies[-1].startswith("OPEN_OK "):
            raise RuntimeError("Scene Viewer did not open; use a development image with the viewer")

    def drawn(self, command, ident):
        _, _, generation, elapsed = self.request(command, f"LIVE_DRAWN {ident} ", ident, OPEN_TIMEOUT)
        return int(generation), int(elapsed)

    def upload(self, args, ident):
        from r3d import scene_asset

        apak, scne, maximum, _, _ = self.status()
        with args.pack.open("rb") as source:
            data = source.read(maximum + 1)
        if len(data) > maximum:
            raise RuntimeError(f"{args.pack} exceeds the board's {maximum}-byte pack limit")
        try:
            entries = asset_pack.parse_pack(data)
            kind, scene = entries[args.scene]
            if kind != scene_asset.TYPE or len(scene) < scene_asset.VERSION_FIELD.size:
                raise ValueError(f"{args.scene!r} is not a scene entry")
            version, = scene_asset.VERSION_FIELD.unpack_from(scene)
        except (ValueError, KeyError) as error:
            raise RuntimeError(f"{args.pack}: {error}") from error
        if (apak, scne) != (asset_pack.VERSION, version):
            raise RuntimeError(f"pack needs APAK {asset_pack.VERSION}/SCNE {version}; board reads {apak}/{scne}")
        digest = hashlib.sha256(data).hexdigest()
        self.request(f"BEGIN {ident} {apak} {scne} {len(data)} {digest}", f"LIVE_BEGUN {ident}", ident)
        began = time.monotonic()
        try:
            for offset in range(0, len(data), BLOCK_BYTES):
                block = data[offset:offset + BLOCK_BYTES]
                encoded = base64.b64encode(block).decode("ascii")
                _, _, end = self.request(f"BLOCK {ident} {offset} {zlib.crc32(block):08x} {encoded}",
                                         f"LIVE_ACK {ident} ", ident)
                if int(end) != offset + len(block):
                    raise RuntimeError(f"board acknowledged offset {end}, expected {offset + len(block)}")
            sent_ms = (time.monotonic() - began) * 1000
            self.request(f"CHECK {ident}", f"LIVE_CHECKED {ident}", ident)
            generation, drawn_us = self.drawn(f"COMMIT {ident} {wire_name(args.scene)} {wire_name(args.camera)}", ident)
        except (RuntimeError, OSError):
            try:
                self.request(f"ABORT {ident}", f"LIVE_ABORTED {ident}", ident, timeout=1)
            except (RuntimeError, OSError):
                pass
            raise
        print(f"generation={generation} bytes={len(data)} sent_ms={sent_ms:.3f} drawn_us={drawn_us}")

    def edit(self, args, ident):
        _, _, _, viewing, generation = self.status()
        if not viewing or not generation:
            raise RuntimeError("open or upload a scene first")
        words = [args.action.upper()]
        if args.action != "view":
            words.append(wire_name(args.entity))
        if args.action == "enabled":
            words.append(args.value)
        elif args.action == "camera":
            words.extend(map(str, args.projection or ()))
        else:
            words.extend(map(str, args.value))
        began = time.monotonic()
        self.request(f"SET {generation} {ident} {' '.join(words)}", f"LIVE_SET {generation} {ident}", ident)
        print(f"generation={generation} seq={ident} reply_ms={(time.monotonic() - began) * 1000:.3f}")


def run(args, connection, exchange):
    viewer = Viewer(connection, exchange)
    ident = time.monotonic_ns() & 0xFFFFFFFF or 1
    if args.action in ("open", "upload"):
        viewer.enter()
    if args.action == "status":
        apak, scne, maximum, viewing, generation = viewer.status()
        print(f"protocol={PROTOCOL} apak={apak} scne={scne} max_bytes={maximum} viewing={viewing} generation={generation}")
    elif args.action == "upload":
        viewer.upload(args, ident)
    elif args.action == "open":
        generation, drawn_us = viewer.drawn(f"OPEN {ident} {wire_name(args.scene)} {wire_name(args.camera)}", ident)
        print(f"generation={generation} drawn_us={drawn_us}")
    else:
        viewer.edit(args, ident)
    return 0
