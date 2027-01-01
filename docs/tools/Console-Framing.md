# Console dump framing

How the device sends a block of data over the same serial console that carries its logs, and
how a host script finds it. The screenshot is the model; other verbs follow the same shape.
The [live scene protocol](Live-Scene-Protocol.md) also receives scene packs on this connection.

## The frame

```mermaid
sequenceDiagram
    participant H as host script
    participant D as device
    H->>D: SCREENSHOT\n
    D-->>H: SCREENSHOT_BEGIN size=N
    D-->>H: SCREENSHOT_DATA: base64 (header)
    D-->>H: SCREENSHOT_DATA: base64 (one row) x height
    D-->>H: SCREENSHOT_STATE: {json}
    D-->>H: SCREENSHOT_END
    Note over H,D: or one SCREENSHOT_REFUSED: reason instead of all of these
```

| Line | Carries |
|---|---|
| `SCREENSHOT_BEGIN size=N` | the byte count of the BMP that follows |
| `SCREENSHOT_DATA:` | one base64 chunk: the 54-byte header first, then rows bottom to top |
| `SCREENSHOT_STATE:` | JSON device state from the same frame as the image |
| `SCREENSHOT_END` | the stream is complete |
| `SCREENSHOT_REFUSED:` | the reason; ends the capture at once, not at the timeout |

## Rules the device follows

| Rule | Why | Where |
|---|---|---|
| Marker and data lines go through `console_emit_line()`, never `ESP_LOGx` | a fixed prefix match never has to strip a log prefix | [`console_screenshot.c:142`](../../launcher/main/shell/console/console_screenshot.c#L142) |
| `fflush(stdout)` before the first line | buffered log output must not land inside the stream | same function |
| State is passed in, not read fresh | touch and button fields describe the frame the image shows | [`console_screenshot.h:5`](../../launcher/main/shell/console/console_screenshot.h#L5) |
| Dump after the frame is drawn, before it is presented | the capture matches what is about to appear | same header |

## Rules the host follows

The decoder, [`launcher/tools/device/screenshot.py`](../../launcher/tools/device/screenshot.py), matches
`BEGIN`, `DATA:`, `STATE:`, `REFUSED:` and `END` by exact prefix and ignores every other line,
because the device keeps logging while it streams. It converts the BMP to PNG in memory with
the standard library only; opening the port is the caller's job, under the
[device lock](../cli/Device-Lock.md).

## Binary packet tags

| Tag | Stream |
|---|---|
| `FRAMEREC` | [Render input](#binary-packets-framerec) |
| `PANEL` | [Panel video](Panel-Video.md) |

## Binary packets: FRAMEREC

`FRAMEREC START` streams each drawn frame's render input, in the
[frame record format](Frame-Record-Format.md), until `FRAMEREC STOP`. Base64
would add a third to every byte, so the stream goes as raw bytes, each run
behind a line that says how many follow.

```mermaid
sequenceDiagram
    participant H as host script
    participant D as device
    H->>D: FRAMEREC START\n
    D-->>H: FRAMEREC_BEGIN ring=N keyframe_every=K
    D-->>H: FRAMEREC_BIN n crc32\n + n raw bytes, repeated
    Note over H,D: log lines from other tasks land between packets
    alt the host stops
        H->>D: FRAMEREC STOP\n
        D-->>H: FRAMEREC_BIN ... (what the ring still held)
        D-->>H: FRAMEREC_END frames=F dropped=D resent=R abandoned=0 bytes=B
    else no room for FRAMEREC_HELD_WAIT_MS, or a frame sent ≠ sized
        D-->>H: FRAMEREC_END frames=F dropped=D resent=R abandoned=1 bytes=B
    end
    Note over H,D: or one FRAMEREC_REFUSED: reason instead
```

| Line | Carries |
|---|---|
| `FRAMEREC_BEGIN ring=N keyframe_every=K` | the send ring's bytes and the keyframe interval |
| `FRAMEREC_BIN n crc32` | `n` raw stream bytes follow the newline; `crc32` is theirs, in hex |
| `FRAMEREC_END frames=F dropped=D resent=R abandoned=A bytes=B` | frames sent, frames dropped, built curves or texturing sent again within a keyframe interval because its id table was full, 1 when the board gave up mid-frame (below), stream bytes sent |
| `FRAMEREC_REFUSED:` | the reason: already recording, not recording, no memory for the stream (with PSRAM's largest block) or the recorder, or neither START nor STOP |

| Rule | Why | Where |
|---|---|---|
| A packet's line and bytes go out in one `console_emit_packet()` write of at most `CONSOLE_PACKET_MAX` | no other task's output lands inside a packet | [`console.c`](../../launcher/main/console/console.c) |
| A stream's task starts with FRAMEREC START, sends what the ring holds after STOP, then `FRAMEREC_END`, and ends itself | a STOP drains the ring before the totals; a START before `FRAMEREC_END` is refused | [`console_stream.c`](../../launcher/main/console/console_stream.c), [`console_framerec.c`](../../launcher/main/shell/console/console_framerec.c) |
| A frame is sized first, then goes into the ring a packet's worth at a time; a frame between keyframes that does not fit is dropped and counted | no frame is too big for the ring; a dropped frame never leaves half a record; the next frame is a keyframe | [`frame_record.c`](../../launcher/main/render/record/frame_record.c), [`console_framerec.c`](../../launcher/main/shell/console/console_framerec.c) |
| A keyframe, or any frame while FREEZE holds the picture, waits for room; a wait past `FRAMEREC_HELD_WAIT_MS` abandons the record and ends the stream with `abandoned=1`, as does a frame whose sent bytes differ from its sized bytes | a keyframe is never dropped for room, so it holds the loop until its last packet is in the ring; a reader gone away holds the loop for one wait at most | same files |
| Development builds only | the verb and the recorder are not in a release image | [`frame_record.h`](../../launcher/main/render/record/frame_record.h) |

On the host, [`console_packets.py`](../../launcher/tools/device/console_packets.py)
splits lines from packets however the reads cut them. It joins a line that a
packet landed inside, and refuses a packet whose crc32 differs. After a
refused packet, `autana record` keeps no more data. It sends `FRAMEREC STOP`
and reads on to `FRAMEREC_END`, so the board is not left recording, then fails.
It writes the stream on a thread of its own, so a reader slow to drain its
pipe never stops the port being read; an unread port loses the board's bytes.
[`framerec.py`](../../launcher/tools/device/framerec.py) reads the records.
`autana record` holds the port and writes the joined stream to a file or
stdout ([Watch](../cli/Watch.md)).

## Other verbs

Multi-line replies end with their own marker: `PERFMON_END` after the `PERFMON_NAME` and
`PERFMON_EVENT` lines ([`console_perf_parse.h:62`](../../launcher/main/profile/console/console_perf_parse.h#L62)),
`SOUND_END` ([`console_sound.c:48`](../../launcher/main/sound/console/console_sound.c#L48)),
`MELODY_END` ([`console_melody.c:113`](../../launcher/main/sound/console/console_melody.c#L113)).
A new verb with a multi-line reply ends it with a line starting `<VERB>_END` so a script knows when to stop
reading; see [App commands](../cli/App-Commands.md) for adding a verb.
