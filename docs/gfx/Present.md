# Present

## Panel dispatch

```mermaid
flowchart LR
    FB["framebuffer<br/>dirty boxes and interlace"] --> ROW["gather_and_send<br/>send_fb_rows"]
    RAW["raw full frame"] --> ROW
    PIC["indexed picture<br/>or a debug overlay on"] --> EXP["send_picture_rows<br/>whole strips"]
    HALF["expanded half picture"] --> BOX["dirty_row_sends<br/>send_expanded_box"]
    BAND["band frame"] --> SUB["gfx_band_submit"]
    ROW --> SEND["gfx_panel_send"]
    EXP --> SEND
    BOX --> SEND
    SUB --> SEND
    SEND --> LCD["esp_lcd_panel_draw_bitmap"]
    SEND -->|"capture on, send OK"| CAP["gfx_panel_capture_window<br/>one PSRAM image"]
    CAP --> TX["console_stream"]
```

An expanded frame sends each dirty strip's boxes, the cells and leaves
`dirty_row_sends()` plans as the framebuffer path does, each doubled into a
bounce slot by `expand_box()` with the overlay replayed inside it.

[`gfx_panel.c`](../../launcher/main/gfx/present/gfx_panel.c) owns every panel
send and byte count. The framebuffer audit stays before overlays at its
framebuffer send sites. The capture tap copies the final window pixels.

`gfx_panel_capture_begin()` and `gfx_panel_capture_commit()` delimit each `run_present()` or `gfx_band_run()` present.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Idle: START and redraw
    Idle --> Capturing: Begin
    Capturing --> Idle: Commit holds
    Capturing --> Ready: Commit publishes
    Ready --> Sending: First part
    Sending --> Sending: Busy window sets owed
    Sending --> Idle: Release after last part
    Idle --> Capturing: Owed queues redraw
    Idle --> [*]: STOP
    Sending --> [*]: STOP drains
```

Release builds omit capture hooks and sender. The `PANEL-SEND-OWNER`
source rule rejects another direct panel caller.

## Present: what gets sent

`run_present_normal()` walks the 7 strips. A clean strip is skipped. A dirty
one goes through `send_one_row()`:

```mermaid
flowchart TB
    ROW["dirty strip"] --> CLK{"panel clock 80 MHz?"}
    CLK -->|yes| FAST["full width over the strip's dirty rows<br/>(partial band, or the whole strip)"]
    CLK -->|no| RUNS["collect_dirty_runs()<br/>adjacent dirty cells merge into runs"]
    RUNS --> BOX["run_box(): union of the cells' boxes"]
    BOX --> LEAF{"plan_run(): leaves show<br/>a real gap inside?"}
    LEAF -->|yes| SPLIT["gathered send, split in<br/>up to LEAF_REFINE_MAX_RUNS"]
    LEAF -->|no| FIT{"box <= GATHER_MAX_PIXELS?"}
    FIT -->|yes| GATHER["gathered send:<br/>pack box into the next strip_bounce slot"]
    FIT -->|no| FULLW{"full width and<br/>shorter than the strip?"}
    FULLW -->|yes| PARTOK{"send_partial_band()<br/>succeeds?"}
    PARTOK -->|yes| PART["partial band:<br/>only rows y0..y1"]
    PARTOK -->|no, a debug overlay is on| FULL
    FULLW -->|no| FULL["the whole strip, all runs"]
```

| Send path | Source | Cost |
|---|---|---|
| gathered | rows packed into the next of `STRIP_BOUNCE_SLOTS` (2), at most `GATHER_MAX_PIXELS` (8192 px) | queued back to back |
| partial band / full strip | `send_fb_rows()` copies into the next of `STRIP_BOUNCE_SLOTS` (2) | queued back to back |

- Every window is rounded out to **even edges**: the panel controller leaves
  stale corners on an odd one.
- Full-width sends bounce through internal DMA RAM because DMA reading PSRAM
  in place drops data past 40 MHz.
- A rejected transfer marks the whole screen dirty, so the next present
  repairs it.
- Indexed mode skips the run logic: `run_present_strips()` expands each dirty
  strip whole through the LUT, straight into a bounce slot.

## Present: who runs it

The present task is pinned to core 1 and owns panel bring-up, so the
strip-sent interrupt lands there too.

```mermaid
sequenceDiagram
    participant C as caller (core 0)
    participant P as present task (core 1)
    participant Q as QSPI / panel
    C->>P: gfx_present_begin()
    Note over C: free to run app update() and<br/>scene_render() - no gfx_* calls
    Note over P: panel_clock_apply()
    loop each dirty strip
        P->>Q: gfx_panel_send()
    end
    Q-->>P: strip_sent, once per transfer
    P-->>C: present_done_sem
    Note over C: gfx_present_wait() returns
```

| Call | Does |
|---|---|
| `gfx_present()` | `gfx_present_begin()` then `gfx_present_wait()` |
| `gfx_present_begin()` | hands the target to core 1, returns at once. A no-op in band-ring mode. In double mode it first drains the previous send and swaps front and back. Each call also ends a frame for the frame watch (`profile/frame_watch.h`). |
| `gfx_present_wait()` | blocks until everything queued has landed. Double mode: returns at once. |
| `gfx_set_present_async()` | `false` sends on the caller's core instead, for A/B timing |
| `clear_on_send` in `gfx_mode_request_t` | double mode only: core 1 fills each frame with a colour once it is sent, so `draw_clear()` of that colour on it is skipped (`gfx_framebuffer_holds()`). Readback is unavailable until a send that keeps its frame. |

Outside double mode the wait is mandatory: DMA is still reading the buffer until it returns.

```mermaid
sequenceDiagram
    participant Core0 as Core 0 draw
    participant Gfx as gfx_present
    participant Core1 as Core 1 send
    Core0->>Gfx: frame N drawn into back
    Note over Gfx: wait for send N-1, swap
    Gfx->>Core1: send front, frame N
    Gfx-->>Core0: returns at once
    par overlap
        Note over Core0: draw frame N+1 into back
    and
        Note over Core1: copy strips, QSPI to panel
        Note over Core1: clear on send: fill the front
    end
```

Single-buffer presentation runs from IRAM (`main/linker.lf`,
`CONFIG_SPI_MASTER_IN_IRAM`) to avoid instruction-cache misses.
Double-mode setup and the raw full-frame loop run from flash.

`suite_gfx`'s `test_narrow_present_counters` measures the narrow present warm, with the instruction cache
cold, and sent from the caller's core.

## Presentation memory policy

Prefer reading PSRAM to writing it in bulk. A retained framebuffer is read by core 1 into internal DMA
buffers while core 0 updates app state; drawing waits for that read to finish.

| Layout or option | Memory cost |
|---|---|
| single-buffer layouts | retain their contents; a catch-up copy between PSRAM framebuffers costs 6–15 ms per frame, which these layouts avoid |
| `GFX_LAYOUT_DOUBLE_FB` | needs a full redraw and makes no catch-up copy; its draw runs slower while the front is sent, as both buffers are in PSRAM |
| clear on send | moves the full-frame fill from core 0 to core 1: the same bytes, now sharing the bus with the draw |
| the mesh raster | a measured exception: its colour and depth targets and upscaled framebuffer are written in PSRAM |

See [Board and Memory](../notes/Board-and-Memory.md#psram-throughput) for
memory throughput and placement.

## Panel clock

| | `GFX_PANEL_CLOCK_SLOW_HZ` (40 MHz) | `GFX_PANEL_CLOCK_FAST_HZ` (80 MHz) |
|---|---|---|
| Full-frame bus time | 16.5 ms | 8.2 ms |
| Panel rating (50 MHz) | inside | **past it** |
| Failure mode | none | a partial-width window can land a column off, so only full-width rows are sent |

`gfx_set_panel_clock_hz()` takes effect before the next present, never mid-send.
gfx keeps whatever it was last told; the shell owns the choice and restores it on
every app switch.
