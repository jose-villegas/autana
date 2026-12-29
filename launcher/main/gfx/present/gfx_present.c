#include "gfx/present/gfx_present.h"
#include "build/build_variant.h"
#include "core/memory.h"
#include "core/timing.h"
#include "gfx/present/capture/gfx_panel_capture.h"
#include "gfx/present/expand/gfx_quarter_select.h"
#include "gfx/present/gfx_debug.h"
#include "gfx/present/gfx_internal.h"
#include "gfx/present/gfx_panel.h"
#include "gfx/present/gfx_present_guard.h"
#include "gfx/present/send/gfx_full_redraw.h"
#include "gfx/target/gfx_color.h"
#include "math/scalar/mathi.h"
#include "profile/frame_watch.h"

#include <assert.h>
#include <stdlib.h>
#include <string.h>

#ifdef ESP_PLATFORM
#include "board/board.h"
#include "board/board_panel.h"
#include "esp_attr.h"
#include "esp_log.h"
#include "freertos/task.h"
#if CONFIG_LAUNCHER_QEMU
#include "gfx/present/panel/gfx_null_panel.h"
#include "image/pixel/rgb565.h"
#endif

_Static_assert(GFX_WIDTH == BOARD_PANEL_WIDTH && GFX_HEIGHT == BOARD_PANEL_HEIGHT,
               "gfx.h's panel size must be the board's");
#endif

#ifdef ESP_PLATFORM
/* The send hot path runs from IRAM so a present after a cold instruction
 * cache does not wait on flash fetches. An attribute, not a linker.lf entry,
 * places it: clones inherit the attribute; a mapping names only the original.
 * run_present is noinline so flash callers cannot inline its body out of IRAM.
 * Development overlays and send auditing make dev and diag larger.
 * IRAM budget: release 1534 B, dev 1988 B, diag 1988 B */
#define GFX_PRESENT_IRAM_ATTR IRAM_ATTR
static const char* TAG = "gfx";
#else
#define GFX_PRESENT_IRAM_ATTR
#endif

/* The one instance of the state gfx_dirty.h, gfx_full_redraw.h and
 * gfx_present_guard.h declare. */
uint32_t cell_dirty;
uint32_t cell_banded;
bool all_dirty;
int cell_x0[CELL_COUNT];
int cell_x1[CELL_COUNT];
int cell_y0[CELL_COUNT];
int cell_y1[CELL_COUNT];
uint16_t leaf_dirty[STRIP_COUNT * LEAF_SUB];
bool gfx_band_force_all_dirty = true;
bool gfx_full_redraw_latched;
bool gfx_present_guard_in_flight;
bool gfx_present_guard_replaying;
#if !defined(ESP_PLATFORM) || CONFIG_LAUNCHER_DEVELOPMENT
unsigned gfx_present_guard_trips;
#endif

static bool present_async_on = true;

/* gfx_set_clear_on_send()'s choice, and what the send in flight does with
 * present_fb once it has copied it out: core 1 reads the second pair, which
 * core 0 sets only while no send runs. */
static bool clear_on_send;
static gfx_color_t clear_on_send_colour;
static bool send_clears;
static gfx_color_t send_clear_colour;

/* The sent frame, filled for its next turn as the back buffer. */
static void
fill_sent_frame(void) {
    const GFX_TARGET_STORAGE(1) frame = GFX_TARGET_COLOR_INIT(present_fb, GFX_WIDTH, GFX_HEIGHT);
    gfx_target_fill(&frame.target, send_clear_colour);
}
#ifdef ESP_PLATFORM
static bool present_pending;
#endif
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
static int32_t dev_present_send_us;
static int32_t dev_present_wait_us;
#ifdef ESP_PLATFORM
static int64_t present_dispatched_us;
static int32_t present_completed_send_us;
#endif

int32_t
gfx_get_present_send_us(void) {
    return dev_present_send_us;
}

int32_t
gfx_get_present_wait_us(void) {
    return dev_present_wait_us;
}
#endif

/* The panel clock choice, written by gfx_set_panel_clock_hz() from any task.
 * The send side reopens the link at this rate before a present's first send,
 * when nothing is in flight. */
static volatile int panel_clock_requested_hz = GFX_QSPI_HZ;

static bool
panel_clock_valid(int hz) {
    return hz == GFX_PANEL_CLOCK_SLOW_HZ || hz == GFX_PANEL_CLOCK_FAST_HZ;
}

#ifdef ESP_PLATFORM
esp_lcd_panel_handle_t panel;
static esp_lcd_panel_io_handle_t panel_io;
SemaphoreHandle_t strip_sent;

/* The present task: brings the panel up on core 1 (so the strip-sent
 * interrupt lands there) and, from then on, is the only task that ever
 * sends. gfx_init() waits on present_bringup_sem for present_bringup_ok
 * before deciding its own return value. */
static TaskHandle_t present_task_handle;
static SemaphoreHandle_t present_bringup_sem;
static SemaphoreHandle_t present_done_sem;
static bool present_bringup_ok;
static StaticTask_t present_task_tcb;

typedef enum { PRESENT_TASK_NORMAL, PRESENT_TASK_RAW_FULL } present_task_mode_t;

static present_task_mode_t present_task_mode;

#define PRESENT_TASK_STACK_BYTES 4096
#define PRESENT_TASK_PRIORITY    5
#define PRESENT_TASK_CORE        1

/* Overlay save/restore scratch (see overlay_cell_save()), MEMORY_DMA. */
gfx_color_t* gather_buf;

/* The panel controller takes a window only on even edges: an odd start or
 * an odd exclusive end leaves stale pixels at the window's corners, at
 * either clock.
 * Waveshare's BSP rounds every flush area the same way. GFX_WIDTH and
 * GFX_HEIGHT are even, so rounding outward never leaves the screen. A
 * gathered box grows by at most one column and one row, hence the slack. */
_Static_assert(GFX_WIDTH % 2 == 0 && GFX_HEIGHT % 2 == 0, "panel windows round to even edges");
#define GATHER_WINDOW_MAX_PIXELS (GATHER_MAX_PIXELS + GFX_WIDTH + STRIP_HEIGHT + 1)

/* Full-width sends copy out of the PSRAM framebuffer into internal DMA
 * RAM first. SPI DMA reading PSRAM in place shares the PSRAM bus's
 * bandwidth, and past 40 MHz QSPI the panel receives dropped data. Two
 * slots are enough to keep strips queuing back to back: esp_lcd sends a
 * window's address commands only after the previous transfer has drained,
 * so once esp_lcd_panel_draw_bitmap() returns, the strip before it is off
 * the bus. */
gfx_color_t* strip_bounce[STRIP_BOUNCE_SLOTS];
static int strip_bounce_next;
_Static_assert(GATHER_WINDOW_MAX_PIXELS <= GFX_WIDTH * STRIP_HEIGHT,
               "a gathered window must fit one strip_bounce slot");

/* band_buf[] (alloc_band_buffers(), gfx_mode.c) always aliases these slots
 * instead of allocating; idle whenever band mode is, since band mode
 * never runs the full-fb send path they belong to. */
_Static_assert(GFX_BAND_HEIGHT <= STRIP_HEIGHT, "a band must fit one strip_bounce slot to alias it");
_Static_assert(GFX_BAND_SLOTS == STRIP_BOUNCE_SLOTS, "band_buf[] aliasing strip_bounce[] needs equal slot counts");

/*
 * Panel plumbing: device-only. A host build never brings a panel up or
 * presents to one; see gfx_init()/gfx_present() for the host side of each.
 */

/* The panel bus uses interrupt flags 0, so this callback need not survive cache-off
 * (ESP-IDF v5.5 SPI Master Driver guide); IRAM only spares it cache misses. IRAM budget: 36 B */
static bool IRAM_ATTR
on_strip_sent(esp_lcd_panel_io_handle_t io, esp_lcd_panel_io_event_data_t* event, void* user_context) {
    BaseType_t woken = pdFALSE;
    xSemaphoreGiveFromISR(strip_sent, &woken);
    /* esp_lcd's SPI io drops this callback's return value, so without the
     * yield here the present task waiting on strip_sent only resumes at the
     * next tick - up to 1 ms on every present that waits for its last strip. */
    portYIELD_FROM_ISR(woken);
    return false;
}

#if CONFIG_LAUNCHER_QEMU
static void
null_panel_strip_done(void) {
    xSemaphoreGive(strip_sent);
}
#endif

static esp_err_t
panel_open(int hz) {
#if CONFIG_LAUNCHER_QEMU
    if (board_variant() == BOARD_VARIANT_UNKNOWN) {
        return gfx_null_panel_open(hz, null_panel_strip_done, &panel);
    }
#endif
    return board_panel_open(hz, on_strip_sent, &panel_io, &panel);
}

static int panel_clock_applied_hz;

/* VERY important: only with nothing queued on the link; deleting the io
 * waits out its transactions, but the strip_sent a caller is owed is lost. */
void
panel_clock_apply(void) {
    const int hz = panel_clock_requested_hz;
    if (hz == panel_clock_applied_hz) {
        return;
    }
    esp_lcd_panel_del(panel);
    if (panel_io != NULL) {
        esp_lcd_panel_io_del(panel_io);
    }
    panel = NULL;
    panel_io = NULL;
    if (panel_open(hz) != ESP_OK) {
        ESP_LOGE(TAG, "could not reopen the panel link at %d MHz", hz / 1000000);
        abort();
    }
    panel_clock_applied_hz = hz;
}

static bool
display_bring_up(int hz) {
    if (board_detect() == BOARD_VARIANT_UNKNOWN) {
#if CONFIG_LAUNCHER_QEMU
        ESP_LOGW(TAG, "No board answered; presenting to a null panel");
        return panel_open(hz) == ESP_OK;
#endif
        ESP_LOGE(TAG, "Could not identify the board");
        return false;
    }
    if (board_panel_bring_up(hz, GFX_WIDTH * STRIP_HEIGHT * (int)sizeof(gfx_color_t), on_strip_sent, &panel_io, &panel)
        != ESP_OK) {
        ESP_LOGE(TAG, "Could not start the display");
        return false;
    }
    return true;
}

/* Defined far below, alongside every other send-path function; the task
 * loop only needs to call them. */
static void run_present(void);

/* Runs entirely on core 1. Bring-up happens here, once, so the strip-sent
 * interrupt esp_lcd installs lands on this core; see board_panel_bring_up().
 * After reporting bring-up, waits for a notification per present and gives
 * present_done_sem back once everything queued has actually landed. */
static void GFX_PRESENT_IRAM_ATTR
present_task_fn(void* arg) {
    (void)arg;

    /* Sized for STRIP_COUNT * GRID_COLS: see send_one_row(). Undersizing
     * blocks this task's own send loop forever. */
    strip_sent = xSemaphoreCreateCounting((STRIP_COUNT * GRID_COLS) + 2, 0);
    if (strip_sent == NULL) {
        ESP_LOGE(TAG, "Could not create the strip-transfer semaphore");
        present_bringup_ok = false;
        xSemaphoreGive(present_bringup_sem);
        vTaskDelete(NULL);
        return;
    }

    panel_clock_applied_hz = panel_clock_requested_hz;
    if (!display_bring_up(panel_clock_applied_hz)) {
        present_bringup_ok = false;
        xSemaphoreGive(present_bringup_sem);
        vTaskDelete(NULL);
        return;
    }

    present_bringup_ok = true;
    xSemaphoreGive(present_bringup_sem);

    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        run_present();
        xSemaphoreGive(present_done_sem);
    }
}

/* Starts the present task and waits for it to bring the panel up. */
bool
present_start(void) {
    present_bringup_sem = xSemaphoreCreateBinary();
    present_done_sem = xSemaphoreCreateBinary();
    if (present_bringup_sem == NULL || present_done_sem == NULL) {
        ESP_LOGE(TAG, "Could not create the present task's semaphores");
        return false;
    }

    /* FreeRTOS requires internal task stacks with this configuration. */
    StackType_t* const present_stack = memory_alloc(PRESENT_TASK_STACK_BYTES, MEMORY_INTERNAL);
    if (present_stack == NULL) {
        ESP_LOGE(TAG, "Could not allocate the present task's %u byte stack", (unsigned)PRESENT_TASK_STACK_BYTES);
        return false;
    }
    present_task_handle =
        xTaskCreateStaticPinnedToCore(present_task_fn, "gfx_present", PRESENT_TASK_STACK_BYTES / sizeof(StackType_t),
                                      NULL, PRESENT_TASK_PRIORITY, present_stack, &present_task_tcb, PRESENT_TASK_CORE);
    if (present_task_handle == NULL) {
        ESP_LOGE(TAG, "Could not create the present task");
        return false;
    }
    frame_watch_add_task(present_task_handle);

    /* Bring-up (board_detect(), board_panel_bring_up()) runs on that task; see
     * present_task_fn(). Its own ESP_LOGE already named the failure. */
    xSemaphoreTake(present_bringup_sem, portMAX_DELAY);
    return present_bringup_ok;
}

/* The send side's internal DMA RAM, allocated after the framebuffer. */
bool
present_alloc_send_buffers(void) {
    const size_t gather_bytes = (size_t)GATHER_WINDOW_MAX_PIXELS * sizeof(gfx_color_t);
    gather_buf = memory_alloc(gather_bytes, MEMORY_DMA);
    if (gather_buf == NULL) {
        ESP_LOGE(TAG, "Could not allocate %u byte gather buffer", (unsigned)gather_bytes);
        return false;
    }

    const size_t strip_bytes = (size_t)GFX_WIDTH * STRIP_HEIGHT * sizeof(gfx_color_t);
    for (int i = 0; i < STRIP_BOUNCE_SLOTS; i++) {
        /* At the expand's vector alignment, so it writes rows in place; never freed. */
        strip_bounce[i] = memory_alloc_aligned(strip_bytes, GFX_QUARTER_ALIGN, MEMORY_DMA).at;
        if (strip_bounce[i] == NULL) {
            ESP_LOGE(TAG, "Could not allocate %u byte strip buffer", (unsigned)strip_bytes);
            return false;
        }
    }
    return true;
}
#endif /* ESP_PLATFORM */

/* Dirty tracking */

bool interlace_on;
#ifdef ESP_PLATFORM
static int frame_parity; /* read only inside run_present_normal(), below */
#endif

void
gfx_set_interlace(bool on) {
    GFX_PRESENT_GUARD();
    interlace_on = on;
}

bool
gfx_interlace_enabled(void) {
    return interlace_on;
}

void
gfx_invalidate(void) {
    GFX_PRESENT_GUARD();
    gfx_band_force_all();
}

/* Guard-free body of gfx_mark_all_dirty(), also called from the send path
 * itself (already past the guard by definition: a present is in flight)
 * when a rejected esp_lcd_panel_draw_bitmap() means this frame never
 * reached the panel. */
static void
mark_all_dirty_now(void) {
    dirty_mark_all();
}

/* gfx_dirty.h header-only for inlining mark_band(); thin wrappers for gfx.h
 * and gfx_present.h API. */
void
gfx_mark_all_dirty(void) {
    GFX_PRESENT_GUARD();
    mark_all_dirty_now();
}

/* The one call a transition needs instead of composing gfx_mark_all_dirty()
 * and gfx_invalidate() separately: every gfx-side cache that decides
 * whether to repaint or resend a region is reset in one place. Latches a
 * pending flag an app's optional invalidate() callback (app.h) answers to
 * on the pass that follows; see gfx_full_redraw_pending() below. Sets
 * state only and frees nothing, so it is safe from anywhere on core 0,
 * including inside a UI build or an app callback. */
void
gfx_request_full_redraw(void) {
    GFX_PRESENT_GUARD();
    gfx_mark_all_dirty();
    gfx_invalidate();
    gfx_full_redraw_latch();
}

/* True once gfx_request_full_redraw() has been called and the shell has
 * not yet cleared it for the pass that follows; see
 * gfx_full_redraw_clear_pending(). */
bool
gfx_full_redraw_pending(void) {
    return gfx_full_redraw_is_pending();
}

/* Ends the window gfx_request_full_redraw() opened. The shell calls this
 * once it has read the flag and decided whether to invoke an app's
 * invalidate(), before that pass's frame() runs; see shell/shell_apps.h's
 * shell_apply_full_redraw(). */
void
gfx_full_redraw_clear_pending(void) {
    GFX_PRESENT_GUARD();
    gfx_full_redraw_unlatch();
}

void
gfx_mark_dirty(int x, int y, int w, int h) {
    GFX_PRESENT_GUARD();
    dirty_mark(x, y, w, h);
}

void
gfx_mark_drawn(int x, int y, int w, int h) {
    dirty_mark(x, y, w, h);
}

bool
gfx_region_dirty(int x, int y, int w, int h) {
    GFX_PRESENT_GUARD();
    return dirty_region_dirty(x, y, w, h);
}

void
gfx_dirty_leaves(gfx_dirty_leaves_t* out) {
    GFX_PRESENT_GUARD();
    dirty_leaves(out);
}

void
gfx_dirty_leaves_add(gfx_dirty_leaves_t* to, const gfx_dirty_leaves_t* from, recti_t area) {
    dirty_leaves_add(to, from, area);
}

bool
gfx_dirty_leaves_take(gfx_dirty_leaves_t* left, recti_t area, recti_t* out) {
    return dirty_leaves_take(left, area, out);
}

/* Device-only path for QSPI panel send. Host build is no-op. */
#ifdef ESP_PLATFORM

/* A rejected esp_lcd_panel_draw_bitmap() queues nothing, so its strip_sent
 * give never comes; every send site below checks this instead of taking
 * the semaphore unconditionally. present_send_failed lets one present
 * notice a mid-frame rejection and force a full resend once, at the end,
 * rather than re-deriving which region was affected at each call site. */
static bool present_send_failed;

#if CONFIG_LAUNCHER_DEVELOPMENT
#define SEND_FAILURE_KINDS_MAX 4
static esp_err_t send_failure_kinds[SEND_FAILURE_KINDS_MAX];
static int send_failure_kind_count;
#endif

void
note_send_failure(esp_err_t err) {
    present_send_failed = true;
#if CONFIG_LAUNCHER_DEVELOPMENT
    for (int i = 0; i < send_failure_kind_count; i++) {
        if (send_failure_kinds[i] == err) {
            return;
        }
    }
    ESP_LOGE(TAG, "esp_lcd_panel_draw_bitmap rejected a strip: %s", esp_err_to_name(err));
    if (send_failure_kind_count < SEND_FAILURE_KINDS_MAX) {
        send_failure_kinds[send_failure_kind_count++] = err;
    }
#endif
}

/* Packs the box into the next strip_bounce slot and queues it, the same
 * ring send_fb_rows() uses, so copying one run overlaps sending the last. */
static void GFX_PRESENT_IRAM_ATTR
gather_and_send(int x0, int y0, int x1, int y1, int run_start, int run_end, bool refined, int* queued,
                gfx_color_t border) {
    x0 = mathi_even_floor(x0);
    y0 = mathi_even_floor(y0);
    x1 = mathi_even_ceil(x1);
    y1 = mathi_even_ceil(y1);
    const int w = x1 - x0;
    const int h = y1 - y0;

    gfx_color_t* const slot = strip_bounce[strip_bounce_next];
    strip_bounce_next = (strip_bounce_next + 1) % STRIP_BOUNCE_SLOTS;
    for (int r = 0; r < h; r++) {
        /* Library call: one bulk copy per gathered row, a row of the box rather than a pixel. */
        memcpy(slot + ((size_t)r * w), present_fb + ((size_t)(y0 + r) * GFX_WIDTH) + x0,
               (size_t)w * sizeof(gfx_color_t));
    }
#if CONFIG_LAUNCHER_DEVELOPMENT
    send_audit_capture(x0, y0, w, h, slot);
    if (overlay_any_on()) {
        overlay_border_gathered(slot, recti_from_edges(x0, y0, x1, y1), run_start, run_end, refined, border);
    }
#else
    (void)run_start;
    (void)run_end;
    (void)refined;
    (void)border;
#endif
    const esp_err_t err = gfx_panel_send(x0, y0, x1, y1, slot);
    if (err != ESP_OK) {
        note_send_failure(err);
        return;
    }
    (*queued)++;
}

/* Queues framebuffer rows [y0, y1) through the next strip_bounce slot. At
 * most STRIP_HEIGHT rows. Returns whether the panel accepted the transfer:
 * false means no strip_sent give is coming for it. */
bool GFX_PRESENT_IRAM_ATTR
send_fb_rows(int y0, int y1) {
    gfx_color_t* const slot = strip_bounce[strip_bounce_next];
    strip_bounce_next = (strip_bounce_next + 1) % STRIP_BOUNCE_SLOTS;
    /* Library call: one bulk copy per strip of up to STRIP_HEIGHT rows. */
    memcpy(slot, present_fb + ((size_t)y0 * GFX_WIDTH), (size_t)(y1 - y0) * GFX_WIDTH * sizeof(gfx_color_t));
#if CONFIG_LAUNCHER_DEVELOPMENT
    send_audit_capture(0, y0, GFX_WIDTH, y1 - y0, slot);
#endif
    const esp_err_t err = gfx_panel_send(0, y0, GFX_WIDTH, y1, slot);
    if (err == ESP_OK) {
        return true;
    }
    note_send_failure(err);
    return false;
}

#if CONFIG_LAUNCHER_DEVELOPMENT
/* The strip row send_picture_rows() should border, or -1 for a clean send.
 * A file static rather than a parameter: run_present_strips() takes
 * send_picture_rows() as a callback with send_fb_rows()'s signature. */
static int strip_overlay_row = -1;
#endif

/* Compact pictures expand into the same bounce slots as framebuffer
 * sends. Same return contract as send_fb_rows(). */
static bool
send_picture_rows(int y0, int y1) {
    gfx_color_t* const slot = strip_bounce[strip_bounce_next];
    strip_bounce_next = (strip_bounce_next + 1) % STRIP_BOUNCE_SLOTS;

    if (gfx_frame_expanded()) {
        expand_rows(y0, y1, slot);
    } else {
        const gfx_indexed_frame_t frame = indexed_frame();
        for (int y = y0; y < y1; y++) {
            gfx_indexed_expand_panel_row(&frame, y, slot + ((size_t)(y - y0) * GFX_WIDTH), GFX_WIDTH);
        }
    }
#if CONFIG_LAUNCHER_DEVELOPMENT
    if (strip_overlay_row >= 0) {
        mark_strip_overlay(slot, strip_overlay_row);
    }
#endif
    const esp_err_t err = gfx_panel_send(0, y0, GFX_WIDTH, y1, slot);
    if (err == ESP_OK) {
        return true;
    }
    note_send_failure(err);
    return false;
}

static void
send_full_row(int row, int* queued) {
    const int y = row * STRIP_HEIGHT;

#if CONFIG_LAUNCHER_DEVELOPMENT
    if (send_row_with_overlays(row, y)) {
        return;
    }
#endif

    if (send_fb_rows(y, y + STRIP_HEIGHT)) {
        (*queued)++;
    }
}

/* Third, cheapest send path: a full-width box is already contiguous in
 * `present_fb`, so it sends exactly the panel's bytes with no packing. Needs the
 * box's real sub-strip Y extent (cell_y0/cell_y1, gfx_dirty.h), not the
 * coarse strip grid. Measured ~10% fewer pixels per frame on scenes that
 * dirty many short spans, 0% where strips are genuinely full-height.
 * Declines whenever either overlay layer is on: their save/restore
 * machinery assumes send_row_with_overlays()'s full STRIP_HEIGHT box. */
static bool
send_partial_band(int y0, int y1, int* queued) {
#if CONFIG_LAUNCHER_DEVELOPMENT
    if (overlay_any_on()) {
        return false;
    }
#endif
    y0 = mathi_even_floor(y0);
    y1 = mathi_even_ceil(y1);
    if (send_fb_rows(y0, y1)) {
        (*queued)++;
    }
    return true;
}

static inline bool
panel_clock_is_fast(void) {
    return panel_clock_applied_hz == GFX_PANEL_CLOCK_FAST_HZ;
}

/* Full-width rows `box` of strip `row` (dirty_row_sends() decided which):
 * just those rows when shorter than the strip, else the whole strip. */
static void
send_rows_full_width(int row, recti_t box, int* queued) {
    if (box.h < STRIP_HEIGHT && send_partial_band(box.y, recti_bottom(box), queued)) {
#if CONFIG_LAUNCHER_DEVELOPMENT
        dev_strips_sent_partial++;
#endif
        return;
    }
#if CONFIG_LAUNCHER_DEVELOPMENT
    dev_strips_sent_full++;
#endif
    send_full_row(row, queued);
}

/* Cells merge into transactions; gaps remain (dirty_row_sends()). At the
 * fast clock the panel can land a partial-width window a column off, so
 * there every send is full-width rows. Yellow borders: see
 * gather_and_send(). */
static void
send_one_row(int row, int* queued) {
    dirty_send_t sends[DIRTY_SENDS_PER_ROW_MAX];
    const int n = dirty_row_sends(row, panel_clock_is_fast(), sends);
    if (n == 1 && sends[0].rows) {
        send_rows_full_width(row, sends[0].box, queued);
        return;
    }
#if CONFIG_LAUNCHER_DEVELOPMENT
    if (n > 0) {
        dev_strips_sent_gathered++;
    }
#endif
    for (int i = 0; i < n; i++) {
        const recti_t b = sends[i].box;
        gather_and_send(b.x, b.y, recti_right(b), recti_bottom(b), sends[i].run_start, sends[i].run_end,
                        sends[i].refined, queued, RGB565BE(0xFFFF00));
    }
}

/* An expanded frame's box: the half picture doubled into it and the overlay
 * replayed over it, packed and sent as one window. Same return contract as
 * send_fb_rows(). Not inlined, so its expand's frames stay off
 * run_present_expanded()'s. */
static __attribute__((noinline)) bool
send_expanded_box(recti_t box) {
    box = recti_from_edges(mathi_even_floor(box.x), mathi_even_floor(box.y), mathi_even_ceil(recti_right(box)),
                           mathi_even_ceil(recti_bottom(box)));
    assert(box.y / STRIP_HEIGHT == (recti_bottom(box) - 1) / STRIP_HEIGHT && "a box fits one strip's slot");
    gfx_color_t* const slot = strip_bounce[strip_bounce_next];
    strip_bounce_next = (strip_bounce_next + 1) % STRIP_BOUNCE_SLOTS;
    expand_box(box, slot);
#if CONFIG_LAUNCHER_DEVELOPMENT
    send_window_note(box.x, box.y, box.w, box.h);
#endif
    const esp_err_t err = gfx_panel_send(box.x, box.y, recti_right(box), recti_bottom(box), slot);
    if (err == ESP_OK) {
        return true;
    }
    note_send_failure(err);
    return false;
}

/* Persistent compact pictures send whole dirty strips. Interlace requires
 * a full-resolution framebuffer. Not inlined: it is not the hot path the
 * IRAM placement is for. */
static __attribute__((noinline)) void
run_present_strips(bool (*send_rows)(int y0, int y1)) {
    int queued = 0;
#if CONFIG_LAUNCHER_DEVELOPMENT
    overlay_take_off_last_borders(send_rows, &queued);
#endif
    for (int row = 0; row < STRIP_COUNT; row++) {
        if (!dirty_row_is_dirty(row)) {
            continue;
        }
#if CONFIG_LAUNCHER_DEVELOPMENT
        if (overlay_any_on()) {
            strip_overlay_row = row;
        }
#endif
        if (send_rows(row * STRIP_HEIGHT, (row + 1) * STRIP_HEIGHT)) {
            queued++;
        }
#if CONFIG_LAUNCHER_DEVELOPMENT
        strip_overlay_row = -1;
#endif
        dirty_row_sent(row);
    }
    dirty_frame_sent();
    for (int i = 0; i < queued; i++) {
        xSemaphoreTake(strip_sent, portMAX_DELAY);
    }
    if (present_send_failed) {
        mark_all_dirty_now();
    }
}

/* A dirty row's boxes, planned for one expanded frame at a time: kept off
 * the stack, which the overlay replay under each box's expand also needs. */
static dirty_send_t expanded_sends[DIRTY_SENDS_PER_ROW_MAX];

/* An expanded frame sends each dirty row's boxes (dirty_row_sends()), not
 * the whole strip. With a cell overlay on, run_present_normal() sends whole
 * strips instead, as compact pictures do: the overlays border whole strips. */
static __attribute__((noinline)) void
run_present_expanded(void) {
    int queued = 0;
#if CONFIG_LAUNCHER_DEVELOPMENT
    overlay_take_off_last_borders(send_picture_rows, &queued);
#endif
    for (int row = 0; row < STRIP_COUNT; row++) {
        if (!dirty_row_is_dirty(row)) {
            continue;
        }
        const int n = dirty_row_sends(row, panel_clock_is_fast(), expanded_sends);
        for (int i = 0; i < n; i++) {
            queued += send_expanded_box(expanded_sends[i].box) ? 1 : 0;
        }
        dirty_row_sent(row);
    }
    dirty_frame_sent();
    for (int i = 0; i < queued; i++) {
        xSemaphoreTake(strip_sent, portMAX_DELAY);
    }
    if (present_send_failed) {
        mark_all_dirty_now();
    }
}

/* Interlace leaves skipped rows dirty. Not inlined, so the run-planning
 * scratch stays off run_present_normal()'s stack. */
static __attribute__((noinline)) uint32_t GFX_PRESENT_IRAM_ATTR
send_dirty_rows(int* queued) {
    uint32_t remaining_cell_dirty = 0;

    for (int row = 0; row < STRIP_COUNT; row++) {
        if (!dirty_row_is_dirty(row)) {
            continue; /* unchanged: the panel is still showing it */
        }

        if (interlace_on && (row % 2) != frame_parity) {
            remaining_cell_dirty |= cell_dirty & (((1U << GRID_COLS) - 1U) << (row * GRID_COLS));
            continue;
        }

        send_one_row(row, queued);
        dirty_row_sent(row);
    }

    return remaining_cell_dirty;
}

/* The send may run on either core: strip_sent wakes whichever caller waits. */
static void GFX_PRESENT_IRAM_ATTR
run_present_normal(void) {
    panel_clock_apply();
    present_send_failed = false;
    if (gfx_frame_expanded()) {
#if CONFIG_LAUNCHER_DEVELOPMENT
        if (overlay_any_on()) {
            run_present_strips(send_picture_rows);
            return;
        }
#endif
        run_present_expanded();
        return;
    }
    if (current_mode.layout == GFX_LAYOUT_INDEXED) {
        run_present_strips(send_picture_rows);
        return;
    }

    int queued = 0;
    if (interlace_on) {
        frame_parity = !frame_parity;
    }

#if CONFIG_LAUNCHER_DEVELOPMENT
    overlay_take_off_last_borders(send_fb_rows, &queued);
#endif

    const uint32_t remaining_cell_dirty = send_dirty_rows(&queued);

    dirty_frame_sent();
    if (interlace_on) {
        cell_dirty = remaining_cell_dirty;
    }

    /* Wait for queued full-width sends to drain. */
    for (int i = 0; i < queued; i++) {
        xSemaphoreTake(strip_sent, portMAX_DELAY);
    }
#if CONFIG_LAUNCHER_DEVELOPMENT
    send_audit_check();
#endif
    if (present_send_failed) {
        mark_all_dirty_now();
    }
}

/* Bypasses gfx_present()'s dirty tracking: every strip through the same
 * bounce copy and queue a full-band send takes, one strip_sent per strip. */
static __attribute__((noinline)) void
run_present_raw_full(void) {
    panel_clock_apply();
    int queued = 0;
    for (int row = 0; row < STRIP_COUNT; row++) {
        if (send_fb_rows(row * STRIP_HEIGHT, (row + 1) * STRIP_HEIGHT)) {
            queued++;
        }
    }
    for (int i = 0; i < queued; i++) {
        xSemaphoreTake(strip_sent, portMAX_DELAY);
    }
#if CONFIG_LAUNCHER_DEVELOPMENT
    send_audit_check();
#endif
    if (send_clears) {
        fill_sent_frame();
    }
}

static void GFX_PRESENT_IRAM_ATTR __attribute__((noinline))
run_present(void) {
    gfx_panel_capture_begin();
    if (present_task_mode == PRESENT_TASK_RAW_FULL) {
        run_present_raw_full();
    } else {
        run_present_normal();
    }
    gfx_panel_capture_commit();
#if CONFIG_LAUNCHER_DEVELOPMENT
    present_completed_send_us = (int32_t)(timing_now_us() - present_dispatched_us);
    if (!present_async_on) {
        dev_present_send_us = present_completed_send_us;
    }
#endif
}

/* Dispatches to the present task when async, runs directly otherwise; see
 * gfx_set_present_async(). Shared by gfx_present_begin() and the raw-full
 * test helper below, which only differ in present_task_mode. */
static inline void
dispatch_present(void) {
#if CONFIG_LAUNCHER_DEVELOPMENT
    present_dispatched_us = timing_now_us();
#endif
    present_pending = present_async_on;
    if (present_async_on) {
        xTaskNotifyGive(present_task_handle);
        return;
    }
    /* Synchronous: the send happens now, on the caller's own core, before
     * gfx_present_begin() returns; gfx_present_wait() then has nothing
     * left to wait for. */
    run_present();
}

#endif /* ESP_PLATFORM: the presentation pipeline */

/* gfx_present_waited_us(): every drain's wait, summed. */
static int64_t waited_us;

int64_t
gfx_present_waited_us(void) {
    return waited_us;
}

int32_t
gfx_present_drain(void) {
    const int64_t wait_start = timing_now_us();
#ifdef ESP_PLATFORM
    if (present_pending) {
        xSemaphoreTake(present_done_sem, portMAX_DELAY);
        present_pending = false;
#if CONFIG_LAUNCHER_DEVELOPMENT
        dev_present_send_us = present_completed_send_us;
#endif
    }
#endif
    const int32_t waited = (int32_t)(timing_now_us() - wait_start);
    waited_us += waited;
    return waited;
}

static void
drain_present(void) {
#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
    dev_present_wait_us = gfx_present_drain();
#else
    gfx_present_drain();
#endif
}

/* Double-mode setup can wait behind QSPI without spending the hot path's IRAM. */
static __attribute__((noinline)) void
begin_double_frame(void) {
    drain_present();
    gfx_swap_framebuffers();
    /* The buffer coming back was filled by its own send, if that one cleared. */
    fb_filled = send_clears;
    fb_fill_colour = send_clear_colour;
    send_clears = clear_on_send;
    send_clear_colour = clear_on_send_colour;
#ifdef ESP_PLATFORM
    frame_watch_presented();
    present_task_mode = PRESENT_TASK_RAW_FULL;
    dispatch_present();
#else
    /* No send on a host: the frame is filled at once. */
    if (send_clears) {
        fill_sent_frame();
    }
#endif
}

/* Split entrypoints stay out of their wrapper so control flow occupies IRAM once. */
__attribute__((noinline)) void GFX_PRESENT_IRAM_ATTR
gfx_present_begin(void) {
    if (current_mode.layout == GFX_LAYOUT_DOUBLE_FB) {
        begin_double_frame();
        return;
    }
#ifdef ESP_PLATFORM
    frame_watch_presented();
#endif
    send_clears = false; /* this send keeps its frame */
    gfx_present_guard_begin();
#ifdef ESP_PLATFORM
    if (band_is_transient()) {
        return;
    }
    present_task_mode = PRESENT_TASK_NORMAL;
    dispatch_present();
#endif
}

__attribute__((noinline)) void GFX_PRESENT_IRAM_ATTR
gfx_present_wait(void) {
    if (current_mode.layout == GFX_LAYOUT_DOUBLE_FB) {
        return;
    }
    drain_present();
#ifndef ESP_PLATFORM
    if (!band_is_transient()) {
        dirty_all_rows_sent();
    }
#endif
    gfx_present_guard_end();
    clear_expanded_frame(false);
}

void GFX_PRESENT_IRAM_ATTR
gfx_present(void) {
    gfx_present_begin();
    gfx_present_wait();
}

bool
gfx_set_panel_clock_hz(int hz) {
    if (!panel_clock_valid(hz)) {
        return false;
    }
    panel_clock_requested_hz = hz;
    return true;
}

int
gfx_panel_clock_hz(void) {
    return panel_clock_requested_hz;
}

bool
gfx_present_sent_frame_filled(void) {
    return send_clears;
}

#ifndef ESP_PLATFORM
void
gfx_present_fill_reset_for_test(void) {
    send_clears = false;
}
#endif

bool
gfx_set_clear_on_send(bool on, gfx_color_t colour) {
    clear_on_send = on && current_mode.layout == GFX_LAYOUT_DOUBLE_FB;
    clear_on_send_colour = colour;
    return clear_on_send == on;
}

void
gfx_set_present_async(bool on) {
    present_async_on = on;
}

bool
gfx_present_async_enabled(void) {
    return present_async_on;
}

#if CONFIG_LAUNCHER_DEVELOPMENT
#ifdef ESP_PLATFORM
/* Every send runs on the present task (or the caller, under
 * gfx_set_present_async(false)): never call this while a present is
 * already in flight; it is a test helper, not part of the app-facing
 * pipeline, so it has no begin/wait split of its own. */
void
gfx_present_raw_full_frame_for_test(void) {
    assert(current_mode.layout == GFX_LAYOUT_FULL_FB);
    gfx_present_guard_begin();
    present_task_mode = PRESENT_TASK_RAW_FULL;
    dispatch_present();
    gfx_present_drain();
    gfx_present_guard_end();
}

#endif /* ESP_PLATFORM */
#endif

void
gfx_mark_rows_dirty(int y0, int y1) {
    GFX_PRESENT_GUARD();
    /* mark_band() trusts clipped rows; a public caller's need not be. */
    mark_band(mathi_max(y0, 0), mathi_min(y1, GFX_HEIGHT));
}

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST
void
gfx_checkpoint_capture(checkpoint_t* saved) {
    gfx_present_drain();
    CHECKPOINT_CAPTURE(saved, panel_clock_requested_hz);
    const checkpoint_field_t fields[] = {
        {(void*)&cell_dirty, sizeof cell_dirty},
        {(void*)&cell_banded, sizeof cell_banded},
        {(void*)&all_dirty, sizeof all_dirty},
        {(void*)&cell_x0, sizeof cell_x0},
        {(void*)&cell_x1, sizeof cell_x1},
        {(void*)&cell_y0, sizeof cell_y0},
        {(void*)&cell_y1, sizeof cell_y1},
        {(void*)&leaf_dirty, sizeof leaf_dirty},
        {(void*)&gfx_band_force_all_dirty, sizeof gfx_band_force_all_dirty},
        {(void*)&gfx_full_redraw_latched, sizeof gfx_full_redraw_latched},
        {(void*)&present_async_on, sizeof present_async_on},
        {(void*)&clear_on_send, sizeof clear_on_send},
        {(void*)&clear_on_send_colour, sizeof clear_on_send_colour},
        {(void*)&send_clears, sizeof send_clears},
        {(void*)&send_clear_colour, sizeof send_clear_colour},
        {(void*)&interlace_on, sizeof interlace_on},
#ifdef ESP_PLATFORM
        {(void*)&frame_parity, sizeof frame_parity},
#endif
        {(void*)&dev_present_send_us, sizeof dev_present_send_us},
        {(void*)&dev_present_wait_us, sizeof dev_present_wait_us},
#if CONFIG_LAUNCHER_DEVELOPMENT
        {(void*)&overlay_bordered, sizeof overlay_bordered},
        {(void*)&debug_overlay_on, sizeof debug_overlay_on},
        {(void*)&leaf_overlay_on, sizeof leaf_overlay_on},
        {(void*)&dev_strips_sent_full, sizeof dev_strips_sent_full},
        {(void*)&dev_strips_sent_gathered, sizeof dev_strips_sent_gathered},
        {(void*)&dev_strips_sent_partial, sizeof dev_strips_sent_partial},
        {(void*)&dev_bytes_sent, sizeof dev_bytes_sent},
#endif
    };
    checkpoint_capture_fields(saved, fields, sizeof fields / sizeof fields[0]);
    gfx_mode_checkpoint_capture(saved);
    gfx_expand_checkpoint_capture(saved);
}
#endif
