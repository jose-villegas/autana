# Status bar

`void ui_status_bar(recti_t r, const ui_status_t* s)` draws a 24-hour clock
at the left and the battery readout at the right. The panel corner radius
sets the inset on each side.

## Shell layout

Home, system apps and apps with `.status_bar = true` reserve the top 32
logical pixels. `ui_screen()` starts below the strip. For scrolling content
use `ui_scroll_window(ui_content_rect())`. For custom drawing, `ui_top_inset()`
gives the first available row, zero on a full-screen app. `ui_width()` and
`ui_height()` still measure the entire canvas.

The shell samples local time and the cached battery once a second. The low
threshold comes from the PMU, with a 10% fallback. Charging follows current
flow. The clock and battery have no background. When a reading changes,
`ui_end()` restores the page colour behind the old glyphs and `ui_end_over()`
asks the backdrop to repaint there. Apps drawing directly to the framebuffer
must paint beneath the readout each frame. Band and expanded frames replay
the readout over the app's pixels.

## Example

<!-- generated: ui-status-bar-example check: python launcher/tools/gen/examples_doc.py --check -->
```c
/* Battery and clock states in a stack of status bars. */
#include "ui/ui.h"

typedef struct {
    bool unused;
} status_bar_example_t;

#define EXAMPLE_TIME (14 * 60 + 7)
#define EXAMPLE_LOW  10
#define EXAMPLE_OUT  8
#define EXAMPLE_MID  62
#define EXAMPLE_FULL 97
#define EXAMPLE_DONE 100
#define EXAMPLE_GAP  (UI_MARGIN / 4)

static const ui_status_t STATES[] = {
    {.minute_of_day = EXAMPLE_TIME, .battery_present = true, .percent = EXAMPLE_MID, .low_percent = EXAMPLE_LOW},
    {.minute_of_day = EXAMPLE_TIME, .battery_present = true, .percent = EXAMPLE_FULL, .low_percent = EXAMPLE_LOW},
    {.minute_of_day = EXAMPLE_TIME, .battery_present = true, .percent = EXAMPLE_OUT, .low_percent = EXAMPLE_LOW},
    {.minute_of_day = EXAMPLE_TIME,
     .battery_present = true,
     .percent = EXAMPLE_OUT,
     .low_percent = EXAMPLE_LOW,
     .charging = true},
    {.minute_of_day = EXAMPLE_TIME,
     .battery_present = true,
     .percent = EXAMPLE_MID,
     .low_percent = EXAMPLE_LOW,
     .charging = true},
    {.minute_of_day = EXAMPLE_TIME,
     .battery_present = true,
     .percent = EXAMPLE_FULL,
     .low_percent = EXAMPLE_LOW,
     .charging = true},
    {.minute_of_day = EXAMPLE_TIME,
     .battery_present = true,
     .percent = EXAMPLE_DONE,
     .low_percent = EXAMPLE_LOW,
     .charge_done = true},
    {.minute_of_day = EXAMPLE_TIME},
    {.minute_of_day = UI_STATUS_TIME_UNSET,
     .battery_present = true,
     .percent = EXAMPLE_MID,
     .low_percent = EXAMPLE_LOW},
};

bool
status_bar_example(status_bar_example_t* s) {
    (void)s;
    int y = UI_MARGIN;
    for (size_t i = 0; i < sizeof STATES / sizeof STATES[0]; i++) {
        ui_status_bar((recti_t){0, y, ui_width(), UI_STATUS_BAR_HEIGHT}, &STATES[i]);
        y += UI_STATUS_BAR_HEIGHT + EXAMPLE_GAP;
    }
    return false;
}
```
<!-- /generated: ui-status-bar-example -->

## Renders

<!-- generated: ui-status-bar-renders sha256=82bbae203f87b94f883a175df8f941b1368c62d70ca5928e401af779f192f07e -->
| Portrait | Landscape |
|---|---|
| ![status_bar, portrait](../images/ui/status_bar.png) | ![status_bar, landscape](../images/ui/status_bar-landscape.png) |
<!-- /generated: ui-status-bar-renders -->

## States

Each row shows the example in one of the [interaction states](README.md#states).
Fires records whether a tap made the example return true.

<!-- generated: ui-status-bar-states sha256=0b185f4e7d549d7e73693cf6cb2dc8db25f4040294a10089b8000d844e6b4480 -->
| State | Render | Fires |
|---|---|---|
| rest | ![status_bar, rest](../images/ui/status_bar.png) | no |
| pressed | looks like rest | no |
| tapped | looks like rest | no |
| disabled | looks like rest | no |
| no-pack | ![status_bar, no-pack](../images/ui/status_bar-no-pack.png) | no |
<!-- /generated: ui-status-bar-states -->

## `ui_status_t` fields

| Field | Meaning |
|---|---|
| `minute_of_day` | Minutes since midnight, from 0 through 1439. Pass `UI_STATUS_TIME_UNSET` to show `--:--`. |
| `battery_present` | True for a valid reading from a present battery. |
| `percent` | Battery charge. Values above 100 are treated as 100. |
| `low_percent` | Inclusive low battery threshold supplied by the caller, for example from a setting. |
| `charging` | The battery is charging. |
| `charge_done` | Charging has completed. |

## Battery states

| State | Input | Colour | Glyph |
|---|---|---|---|
| Neutral | Present, above `low_percent`, below `UI_STATUS_BATTERY_FULL_PERCENT`, and `charge_done` is false | Theme text | `NN%` and proportional fill |
| Full | Present and above `low_percent`. Either `charge_done` is true or percent reaches `UI_STATUS_BATTERY_FULL_PERCENT`. | `UI_GOOD_RGB` | `NN%` and proportional fill |
| Almost out | Percent at or below `low_percent`, including when charge is complete | `UI_BAD_RGB` | `NN%` and proportional fill |
| Charging | A present battery is charging in any band | Theme text ink with a dark edge | Bolt centred in the battery cavity when the icon fits |
| Absent | Battery absent or snapshot invalid | Theme text | `--%` and empty outline |

## Behaviour

- The bar takes no tap.
- The bar needs room for a full line of text and, when available, the battery sprite's full height.
- When the percentage would reach the clock, only the clock is drawn.
- Without the engine pack, the bar draws the clock and percentage. The battery graphic and bolt require the pack.

## See also

- [Header](header.md)
- [Text](text.md)
- [UI Toolkit](README.md)
