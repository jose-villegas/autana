# Live scene protocol

Version 1 uses the development console on one locked USB serial connection.
Use the console's `OPEN <viewer-name>` before sending edits.
Stop recording and read through `FRAMEREC_END` before an upload. Recording a
RAM scene is outside this protocol. A reset loses uploaded packs.

## Lines

Send ASCII lines ending in LF. Ignore output without a “LIVE_” prefix. Words
are separated by one space. `id`, `generation`, `seq`, lengths and times are
unsigned decimal; IDs and sequences are 1 through 4,294,967,295. Generation 0
means no scene. Reload success assigns a new generation. `seq` correlates a
reply with an edit; serial arrival order decides which edit is newest.

Names are case-sensitive. Encode UTF-8 bytes outside `A-Z a-z 0-9 . _ ~ -` as
`%HH`. A bare `-` means no camera or no name; encode a literal `-` as `%2D`.
An entry, camera or entity name is at most 31 decoded bytes; a flash ID can
also be `pack/scene` (send the slash as `%2F`). Floats are finite decimal
numbers with `.` and optional exponent, representable as binary32.
Poses use the same coordinate system as the pack after import.

- `LIVE STATUS` → `LIVE_STATUS 1 <apak-version> <scne-version> <max-bytes> <viewing> <generation> <block-bytes>`.
  `viewing` is 0 or 1. `block-bytes` is the decoded block size; early development
  images omit it and use 1,024 bytes.
- `LIVE OPEN <id> <flash-id> <camera>` → `LIVE_OPENED <id> <generation>`,
  then `LIVE_DRAWN <id> <generation> <us>`. A missing camera argument is sent
  as `-` and selects the first camera in scene order.
- `LIVE BEGIN <id> <apak-version> <scne-version> <bytes> <sha256>` →
  `LIVE_BEGUN <id>`. The largest accepted offer is 98,304 bytes, including
  the APAK header. The cap leaves room to keep the displayed pack in PSRAM
  while the host sends the next one. The board can still refuse allocation
  if memory is fragmented or in use.
  The SHA-256 is 64 hex digits over the entire pack.
- `LIVE BLOCK <id> <offset> <crc32> <base64>` → `LIVE_ACK <id> <next-offset>`.
  Send the next offset only after its ACK. Offset starts at zero; a block
  holds the negotiated number of decoded bytes; the last holds the remainder.
  At 1,024 decoded bytes a full block is 1,368 base64 bytes. Use padded RFC
  4648 base64 and an eight-digit hex CRC-32 of the decoded block (zlib convention).
- `LIVE CHECK <id>` → `LIVE_CHECKED <id>`. Requires every byte and verifies
  the SHA-256, pack header, pack CRC and entry ranges. It does not show the scene.
- `LIVE COMMIT <id> <scene> <camera>` → `LIVE_OPENED <id> <generation>`,
  then `LIVE_DRAWN <id> <generation> <us>`. `scene` is a SCNE entry in the
  offered pack. `us` is elapsed board time from accepting the open/commit request
  to the first composed frame of that generation, not panel scan-out time.
- `LIVE ABORT <id>` → `LIVE_ABORTED <id>`. Discards an uncommitted offer.
- `LIVE SET <generation> <seq> TRANSFORM <entity> <x> <y> <z> <qx> <qy> <qz> <qw> <sx> <sy> <sz>`
  sets local TRS (unit quaternion, positive scale).
- `LIVE SET <generation> <seq> CAMERA <camera> [<half-fov-short-tan> <near-z>]`
  selects a camera and optionally replaces its projection. The lens takes both
  numbers or neither. It exits the independent view.
- `LIVE SET <generation> <seq> VIEW <x> <y> <z> <qx> <qy> <qz> <qw> <half-fov-short-tan> <near-z>`
  uses an independent world pose (unit quaternion) and projection without
  writing an entity. It stays through a scene change until `CAMERA` or another
  `VIEW`. A timeline cannot prevent changing this view.
- `LIVE SET <generation> <seq> ENABLED <entity> <enabled>` changes local
  enabled; send `0` or `1`.

For `SET`, keep the newest pending edit for each pair of target name and
field (`TRANSFORM`, `CAMERA` or `ENABLED`); `VIEW` has one target of its own.
Apply all retained edits at the
next frame, in arrival order of the retained values. A frame accepts up to
eight different pairs; a full table refuses a new pair with `BUSY` and names
its target. An applied edit replies `LIVE_SET <generation> <seq>`; a
superseded edit gets no reply. A `CAMERA` without a projection also replaces
a pending `CAMERA` with a projection for that camera. Wait for the newest
sequence for each pair that needs confirmation.

## Refusals

Replies are `LIVE_REFUSED <id-or-seq> <reason> <name-or->`. A malformed
request whose ID cannot be read replies with ID 0. Overlong lines are dropped
without a protocol reply. Where applicable, `name` is the affected entity,
scene, camera or asset name, with the encoding above.

- `SYNTAX`, `VERSION`, `NOT_VIEWING`, `BUSY`: malformed request, incompatible
  offered version, viewer not open, or another offer/open is in progress.
- `SIZE`, `MEMORY`: offer outside the allowed size, or unable to reserve
  contiguous PSRAM for it.
- `TRANSACTION`, `STATE`: ID is not the active offer, or the requested
  operation is out of order.
- `OFFSET`, `BLOCK`, `CRC`, `INCOMPLETE`, `DIGEST`, `PACK`, `TIMEOUT`: wrong
  offset, invalid encoding or decoded length, damaged block, missing bytes at
  `CHECK`, whole-pack digest mismatch, invalid APAK, or five seconds without
  progress. These discard the offer; start again with `BEGIN`. An incomplete
  command line can be ended with LF before trying again.
- `LOAD`, `NO_CAMERA`: the scene did not open, or the requested/default
  camera is missing or cannot be used. The shown scene and generation are
  unchanged. A failed RAM commit discards its offer.
- `GENERATION`, `NO_ENTITY`, `NO_CAMERA`, `DRIVEN`, `VALUE`: stale/missing
  generation, missing or ambiguous entity, no usable camera, a timeline,
  constraint or hinge owns the addressed field, or the value is invalid.

`BEGIN` is admission only. A complete block must pass before its offset
advances. The old scene stays displayed through upload, validation, and a
refused load. A host can reconnect, end any partial line with LF, query
`STATUS`, and start a fresh offer after timeout; a failed offer never resumes.

## Example

Open the camera in a flash scene, then move an entity in the returned
generation (`>` sends; `<` receives):

```text
> LIVE OPEN 12 box camera
< LIVE_OPENED 12 3
< LIVE_DRAWN 12 3 24700
> LIVE SET 3 42 TRANSFORM cube 1 0 0 0 0 0 1 1 1 1
< LIVE_SET 3 42
```

The CLI opens the viewer for `open` and `upload`. Values use the generation
reported by the board. A transform takes position, quaternion in `xyzw`
order, then scale.

```sh
autana r3d live open capybara
autana r3d live upload box.apak box --camera camera
autana r3d live transform left -0.9 -1.4 1.5 0 0 0 1 0.6 0.6 0.6
```

`upload` prints transfer time on the host and `drawn_us` on the board. A
screenshot's viewer state includes the time to parse the last transform line
(`transform_parse_us`), measured before the edit waits for the frame loop.
