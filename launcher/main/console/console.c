/*
 * console: see console.h. The device half: installs whichever serial
 * driver this build's console runs on, then blocks a dedicated task on it
 * for one verb line at a time, matched against console_shared()'s
 * registry. A line nothing there claims is queued for the frame loop
 * (console_take_unclaimed_line()) instead of being logged and dropped.
 *
 * Every verb this dispatches to only hands a request to the frame loop
 * (most through console_frame_request.h) or writes a small reply; none of
 * them draw, none call into gfx or an app. That split matters most
 * for SCREENSHOT and RUNSUITE (console_screenshot.c, console_runsuite.c):
 * there is no lock on the framebuffer, so a capture (or worse, a suite
 * that draws and presents on its own) running on this task while the
 * render loop runs on the main one would be two tasks driving one panel.
 */
#include "console/console.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if CONFIG_LAUNCHER_QEMU
#include "driver/uart.h"
#include "driver/uart_vfs.h"
#else
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#endif
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "hash/crc32.h"

#include "collections/strbuf.h"
#include "core/timing.h"

static const char* TAG = "console";

static console_registry_t shared;

console_registry_t*
console_shared(void) {
    return &shared;
}

/* A queue, not a frame request: app lines are a stream, and a newer one must not
 * silently overwrite an older one. Its storage comes from the heap at
 * console_start(). */
#define APP_LINE_QUEUE_LEN 4

static QueueHandle_t app_line_queue;

bool
console_take_unclaimed_line(char* out, size_t out_size) {
    if (app_line_queue == NULL) {
        return false;
    }
    char item[CONSOLE_LINE_MAX];
    if (xQueueReceive(app_line_queue, item, 0) != pdTRUE) {
        return false;
    }
    console_copy_text(out, out_size, item);
    return true;
}

/* Line endings stay LF, untranslated: console_task() accepts either
 * terminator itself, and translating would turn one keypress's '\r' into
 * two line endings. */
#if CONFIG_LAUNCHER_QEMU
#define CONSOLE_UART               ((uart_port_t)CONFIG_ESP_CONSOLE_UART_NUM)
#define CONSOLE_UART_RX_BUF        256
/* One byte raises the FIFO-full interrupt. QEMU's RX timeout is a one-shot
 * timer: when the host is slow, it can fire inside the driver's interrupt,
 * after the FIFO was read and before the flag is cleared, and the clear then
 * strands bytes that arrived meanwhile. The full flag follows the FIFO count. */
#define CONSOLE_UART_RX_FULL_BYTES 1

static esp_err_t
console_driver_install(int line_max) {
    (void)line_max;
    esp_err_t err = uart_driver_install(CONSOLE_UART, CONSOLE_UART_RX_BUF, 0, 0, NULL, 0);
    if (err == ESP_OK) {
        err = uart_set_rx_full_threshold(CONSOLE_UART, CONSOLE_UART_RX_FULL_BYTES);
    }
    if (err == ESP_OK) {
        uart_vfs_dev_use_driver(CONSOLE_UART);
        uart_vfs_dev_port_set_rx_line_endings(CONSOLE_UART, ESP_LINE_ENDINGS_LF);
    }
    return err;
}

static bool
console_write(const char* bytes, size_t len, uint32_t wait_ticks) {
    (void)wait_ticks;
    return uart_write_bytes(CONSOLE_UART, bytes, len) == (int)len;
}
#else
static esp_err_t
console_driver_install(int line_max) {
    usb_serial_jtag_driver_config_t cfg = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    cfg.tx_buffer_size = CONSOLE_TX_RING_BYTES;
#if CONFIG_LAUNCHER_DEVELOPMENT
    /* The USB driver drops bytes if the ring fills. Fit a full command and a leading LF. */
    const uint32_t burst_bytes = (uint32_t)line_max + 1U;
    if (cfg.rx_buffer_size < burst_bytes) {
        cfg.rx_buffer_size = burst_bytes;
    }
#else
    (void)line_max;
#endif
    const esp_err_t err = usb_serial_jtag_driver_install(&cfg);
    if (err == ESP_OK) {
        usb_serial_jtag_vfs_use_driver();
        usb_serial_jtag_vfs_set_rx_line_endings(ESP_LINE_ENDINGS_LF);
    }
    return err;
}

static bool
console_write(const char* bytes, size_t len, uint32_t wait_ticks) {
    return usb_serial_jtag_write_bytes(bytes, len, wait_ticks) == (int)len;
}
#endif

/* Protocol lines bypass stdio. The console VFS drops every byte once the
 * host has not drained the TX ring for 50 ms (TX_FLUSH_TIMEOUT_US in
 * usb_serial_jtag_vfs.c), right for logs, fatal for a 660 KB capture,
 * which lost rows mid-stream on the S3. The driver call below waits
 * instead. */
/* No single write may exceed the driver's TX ring (tx_buffer_size in
 * console_driver_install()): a byte ringbuffer refuses a larger item
 * outright, however long it is told to wait. */
#define EMIT_CHUNK_BYTES         128
#define CONSOLE_BOUNDED_WRITE_MS 250U

static void
emit_bytes(const char* bytes, size_t len) {
    while (len > 0) {
        const size_t n = len < EMIT_CHUNK_BYTES ? len : EMIT_CHUNK_BYTES;
        (void)console_write(bytes, n, portMAX_DELAY);
        bytes += n;
        len -= n;
    }
}

bool
console_emit_packet(const char* tag, const void* bytes, size_t count, uint8_t* scratch, bool bounded) {
    assert(count <= CONSOLE_PACKET_BYTES_MAX);
    const int head = snprintf((char*)scratch, CONSOLE_PACKET_HEAD_MAX, "%s_BIN %u %08lx\n", tag, (unsigned)count,
                              (unsigned long)crc32_update(0, bytes, count));
    assert(head > 0 && head < CONSOLE_PACKET_HEAD_MAX);
    memcpy(scratch + head, bytes, count);
    const uint32_t wait_ticks = bounded ? pdMS_TO_TICKS(CONSOLE_BOUNDED_WRITE_MS) : portMAX_DELAY;
    return console_write((const char*)scratch, (size_t)head + count, wait_ticks);
}

void
console_emit_line(const char* prefix, const char* payload) {
    emit_bytes(prefix, strlen(prefix));
    emit_bytes(payload, strlen(payload));
    emit_bytes("\n", 1);
}

void
console_emit_line_bounded(const char* line) {
    char framed[CONSOLE_SHORT_LINE_BYTES];
    const size_t length = strlen(line);
    if (length < sizeof framed) {
        memcpy(framed, line, length);
        framed[length] = '\n';
        (void)console_write(framed, length + 1U, pdMS_TO_TICKS(CONSOLE_BOUNDED_WRITE_MS));
    }
}

static void
queue_unclaimed_line(const char* line) {
    if (app_line_queue == NULL || xQueueSend(app_line_queue, line, 0) != pdTRUE) {
        ESP_LOGW(TAG, "dropped line: '%s'", line);
    }
}

typedef struct {
    int size;
    char line[];
} console_reader_t;

static void
console_task(void* arg) {
    console_reader_t* reader = arg;
    char* line = reader->line;
    const int line_max = reader->size;
    int len = 0;
    bool overflowed = false;

    while (1) {
        const int c = fgetc(stdin);
        if (c == EOF) {
            /* Should not happen once the driver is installed (fgetc blocks
             * until a byte arrives); guarded anyway so a console detached
             * mid-run degrades to a slow poll instead of a spin loop. */
            timing_sleep_ms(50);
            continue;
        }
        const bool was_overflowed = overflowed;
        const bool complete = console_append_char_max(line, line_max, &len, &overflowed, c);
        if (overflowed && !was_overflowed) {
            ESP_LOGW(TAG, "console line too long (max %d) - dropped", (int)line_max - 1);
        }
        if (complete) {
            const console_line_result_t result = console_registry_dispatch(&shared, line, console_reply_stdio);
            if (result == CONSOLE_LINE_REJECTED) {
                ESP_LOGW(TAG, "console line too long (max %d) - dropped", CONSOLE_LINE_MAX - 1);
            } else if (result == CONSOLE_LINE_UNCLAIMED) {
                queue_unclaimed_line(line);
            }
        }
    }
}

/* Names what registered, so a verb this build does not link is not claimed.
 * screenshot goes first whatever its place in name order: a host script
 * knows the console is up by the text "listening for 'screenshot'"
 * (launcher/test/qemu_run.py). */
static void
log_listening(void) {
    char line[192];
    strbuf_t text = strbuf_make(line, sizeof line);
    strbuf_appendf(&text, "listening for 'screenshot'");
    for (const console_verb_t* entry = shared.first; entry != NULL; entry = entry->next) {
        if (strcmp(entry->name, "screenshot") != 0) {
            strbuf_appendf(&text, ", '%s'", entry->name);
        }
    }
    ESP_LOGI(TAG, "%s on the console", line);
}

void
console_start(void) {
    app_line_queue = xQueueCreate(APP_LINE_QUEUE_LEN, CONSOLE_LINE_MAX);
    if (app_line_queue == NULL) {
        ESP_LOGE(TAG, "xQueueCreate failed (out of memory?) - app lines will be dropped");
    }

    const int line_max = console_registry_line_max(&shared);
    const esp_err_t err = console_driver_install(line_max);
    if (err != ESP_OK) {
        /* The one most worth calling out by name: this is what happens if
         * something else already installed this driver before
         * console_start() ran (ESP_ERR_INVALID_STATE), silently leaving
         * the console on its default non-blocking reader, which looks from
         * the host exactly like a request that vanished into nothing
         * rather than a boot-time failure. */
        ESP_LOGE(TAG, "console driver install failed: %s - listener not started", esp_err_to_name(err));
        return;
    }

    /* Runs at a low priority (below touch/buttons; see input/touch/touch.c,
     * input/buttons/buttons.c for their own 6/5) since it spends essentially all
     * its time blocked waiting on bytes nobody is usually sending; when a
     * line does arrive there is nothing time-critical about noticing it a
     * frame or two later. */
    console_reader_t* reader = malloc(sizeof *reader + (size_t)line_max);
    if (reader == NULL) {
        ESP_LOGE(TAG, "line allocation failed - listener not started");
        return;
    }
    reader->size = line_max;
    const BaseType_t created = xTaskCreate(console_task, "console", 3072, reader, 4, NULL);
    if (created != pdPASS) {
        free(reader);
        ESP_LOGE(TAG, "xTaskCreate failed (out of memory?) - listener not started");
        return;
    }

    log_listening();
}
