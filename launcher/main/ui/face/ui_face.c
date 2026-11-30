/* Plain-value UI verbs share the microui control and command builders. */
#include "core/memory.h"
#include "draw/draw.h"
#include "haptics/haptics.h"
#include "ui/controls/ui_widgets.h"
#include "ui/ui.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

#define UI_FACE_WINDOW_FLAGS         (MU_OPT_NOTITLE | MU_OPT_NORESIZE | MU_OPT_NOCLOSE | MU_OPT_NOFRAME)
#define UI_FACE_NAME_MAX             32
#define UI_FACE_SLIDER_STEP          1
#define UI_FACE_LABEL_ID_MARKER      "##"
#define UI_FACE_LABEL_KEY_MARKER     "###"
#define UI_FACE_WINDOW_NAME_FORMAT   "ui.face.%u"
#define UI_FACE_DROPDOWN_NAME_FORMAT "ui.dropdown.%u"

static ui_mu_theme_t theme;

uint32_t
ui_text_rgb(void) {
    return ui_rgb_value(theme.text);
}

/* ui_skin()'s copy, which theme.skin points at while a skin is set. */
static ui_skin_t face_skin;
static unsigned window_ordinal;
static bool window_open;
/* ui_row_centre()'s width for the current row; 0 for the window's width. */
static int row_w;
/* ui_row_cells()' shift right that centres its rows; 0 outside cells. */
static int cells_x;
/* How far an aligned scroll window's flow sits below its top. */
static int window_lead;
/* The open window's alignment, when it is an aligned scroll window. */
static bool window_aligned;
static ui_align_t window_align;
/* Some aligned window this frame sat off where its own flow now puts it. */
static bool unsettled;

static void close_window(void);
static int aligned_lead(const mu_Container* cnt, ui_align_t align);
static mu_Id tap_id;
static bool tap_released;
static bool toggle_preview;

/* A fixed table bounds frame work and storage without allocating while drawing. */
static struct {
    mu_Id hash;
    unsigned count;
}* ids;

static bool ids_initialized;

static int id_count;
static bool disabled[UI_FACE_SCOPE_DEPTH];

static struct {
    mu_Color text, caption, face, selected;
    bool native_toggle;
} colors[UI_FACE_SCOPE_DEPTH];

static int scales[UI_FACE_SCOPE_DEPTH];
static uint8_t alphas[UI_FACE_SCOPE_DEPTH];
static int disabled_depth, color_depth, scale_depth, alpha_depth;
static bool imbalance;

#ifndef ESP_PLATFORM
void (*ui_face_misuse_for_test)(void);
void (*ui_face_widget_for_test)(const char* label, recti_t r);
#endif

static void
face_misuse(void) {
#if !defined(ESP_PLATFORM) || CONFIG_LAUNCHER_DEVELOPMENT
    if (imbalance) {
        return;
    }
    imbalance = true;
#ifndef ESP_PLATFORM
    if (ui_face_misuse_for_test) {
        ui_face_misuse_for_test();
    }
#else
    assert(false);
#endif
#endif
}

void
ui_face_init(void) {
    if (!ids_initialized) {
        ids_initialized = true;
        ids = memory_alloc(UI_FACE_IDS_MAX * sizeof *ids, MEMORY_PSRAM);
    }
}

void
ui_face_begin(const input_t* input) {
    tap_released = input && input->released;
    if (!input || input->pressed || (!input->down && !input->released)) {
        tap_id = 0;
    }
    theme = ui_theme_from_style(ui_context()->style);
    window_ordinal = 0;
    window_open = false;
    window_aligned = false;
    unsettled = false;
    row_w = 0;
    id_count = 0;
    disabled_depth = color_depth = scale_depth = alpha_depth = 0;
    imbalance = false;
}

bool
ui_face_settle(void) {
    close_window();
    return !unsettled;
}

void
ui_face_end(void) {
    close_window();
    if (disabled_depth != 0 || color_depth != 0 || scale_depth != 0 || alpha_depth != 0) {
        face_misuse();
    }
    disabled_depth = color_depth = scale_depth = alpha_depth = 0;
    imbalance = false;
}

void
ui_theme(const ui_theme_t* t) {
    UI_FACE_COST_BEGIN(face_from);
    const ui_skin_t* const skin = theme.skin;
    theme = t != NULL ? UI_THEME_FROM_FACE(t) : ui_theme_from_style(ui_context()->style);
    theme.skin = skin;
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_skin(const ui_skin_t* skin) {
    assert(skin == NULL || (skin->normal != NULL && skin->pressed != NULL));
    if (skin != NULL) {
        face_skin = *skin;
    }
    theme.skin = skin != NULL ? &face_skin : NULL;
}

/* The innermost recorded slot of a scope `depth` deep, or -1 with none open;
 * a scope past UI_FACE_SCOPE_DEPTH reads the deepest recorded one. */
static int
scope_top(int depth) {
    return depth > 0 ? (depth < UI_FACE_SCOPE_DEPTH ? depth : UI_FACE_SCOPE_DEPTH) - 1 : -1;
}

static bool
is_disabled(void) {
    const int slot = scope_top(disabled_depth);
    return slot >= 0 && disabled[slot];
}

static mu_Id
widget_id(const char* label, recti_t r) {
#ifndef ESP_PLATFORM
    if (ui_face_widget_for_test) {
        ui_face_widget_for_test(label, r);
    }
#else
    (void)r;
#endif
    const char* key = strstr(label, UI_FACE_LABEL_KEY_MARKER);
    key = key ? key + sizeof(UI_FACE_LABEL_KEY_MARKER) - 1 : label;
    const mu_Id hash = mu_get_id(ui_context(), key, (int)strlen(key));
    unsigned occurrence = 0;
    int i;
    for (i = 0; ids && i < id_count; i++) {
        if (ids[i].hash == hash) {
            occurrence = ids[i].count++;
            break;
        }
    }
    if (ids && i == id_count) {
        if (id_count < UI_FACE_IDS_MAX) {
            ids[id_count].hash = hash;
            ids[id_count++].count = 1;
        } else {
            face_misuse();
        }
    }
    /* Window order separates controls in windows that otherwise share the same labels. */
    const unsigned identity[] = {window_ordinal, hash, occurrence};
    return mu_get_id(ui_context(), identity, sizeof identity);
}

static int
visible_label_length(const char* label) {
    const char* end = strstr(label, UI_FACE_LABEL_ID_MARKER);
    return end ? (int)(end - label) : -1;
}

/* Ends the open window; an aligned one checks the lead it used against the
 * flow it has just measured. */
static void
close_window(void) {
    if (!window_open) {
        return;
    }
    mu_Context* ctx = ui_context();
    window_open = false;
    if (!window_aligned) {
        mu_end_window(ctx);
        return;
    }
    mu_Container* cnt = mu_get_current_container(ctx);
    mu_end_window(ctx);
    window_aligned = false;
    if (aligned_lead(cnt, window_align) != window_lead) {
        unsettled = true;
    }
}

/* `rows_only`: a window that scrolls down only, whose content is never
 * counted wider than the window, so microui never reserves a sideways bar.
 * One would narrow the body, overflowing content that just fit, and the two
 * bars would then hold each other up for good. */
static void
open_window(recti_t r, bool rows_only) {
    char name[UI_FACE_NAME_MAX];
    const int length = snprintf(name, sizeof name, UI_FACE_WINDOW_NAME_FORMAT, window_ordinal++);
    if (length < 0 || (size_t)length >= sizeof name) {
        return;
    }
    id_count = 0;
    row_w = 0;
    mu_Context* ctx = ui_context();
    UI_FACE_COST_BEGIN(backend_from);
    close_window();
    cells_x = 0;
    window_lead = 0;
    mu_Container* cnt = mu_get_container(ctx, name);
    cnt->rect = ui_mu_from_recti(r);
    /* microui sizes this frame's scrollbars against last frame's body; a
     * new window has none, would take both bars, and settle frames later. */
    if (cnt->body.w == 0 && cnt->body.h == 0) {
        cnt->body = cnt->rect;
    }
    if (rows_only) {
        cnt->content_size.x = mu_min(cnt->content_size.x, r.w - (2 * ctx->style->padding));
    }
    window_open = mu_begin_window_ex(ctx, name, cnt->rect, UI_FACE_WINDOW_FLAGS) != 0;
    UI_FACE_COST_END(backend_from, "ui.backend");
}

void
ui_screen(void) {
    UI_FACE_COST_BEGIN(face_from);
    open_window((recti_t){0, 0, ui_width(), ui_height()}, false);
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_window(recti_t r) {
    UI_FACE_COST_BEGIN(face_from);
    open_window(r, false);
    UI_FACE_COST_END(face_from, "ui.face");
}

/* A scroll window moves vertically only: a horizontal drag is refused. */
void
ui_scroll_window(recti_t r) {
    UI_FACE_COST_BEGIN(face_from);
    mu_Context* ctx = ui_context();
    open_window(r, true);
    UI_FACE_COST_BEGIN(backend_from);
    if (window_open) {
        mu_get_current_container(ctx)->scroll.x = 0;
    }
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

/* The slack below last frame's flow, shared out by `align`: none while the
 * flow overflows, so it starts at the top and scrolls. */
static int
aligned_lead(const mu_Container* cnt, ui_align_t align) {
    const int inner_h = cnt->body.h - (2 * ui_context()->style->padding);
    const int slack = inner_h - cnt->content_size.y;
    if (cnt->content_size.y <= 0 || slack <= 0) {
        return 0;
    }
    return align == UI_ALIGN_END ? slack : align == UI_ALIGN_CENTRE ? slack / 2 : 0;
}

void
ui_scroll_window_aligned(recti_t r, ui_align_t align) {
    ui_scroll_window(r);
    if (window_open) {
        window_aligned = true;
        window_align = align;
        window_lead = aligned_lead(mu_get_current_container(ui_context()), align);
    }
}

static void
row(int w, int h) {
    row_w = w;
    cells_x = 0;
    UI_FACE_COST_BEGIN(backend_from);
    const int widths[] = {-1};
    if (window_open) {
        mu_layout_row(ui_context(), 1, widths, h);
    }
    UI_FACE_COST_END(backend_from, "ui.backend");
}

void
ui_row(int h) {
    UI_FACE_COST_BEGIN(face_from);
    row(0, h);
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_row_centre(int w, int h) {
    UI_FACE_COST_BEGIN(face_from);
    row(w, h);
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_row_cells(int cols, int h) {
    UI_FACE_COST_BEGIN(face_from);
    row_w = 0;
    cells_x = 0;
    if (window_open && cols > 0 && cols <= MU_MAX_WIDTHS) {
        mu_Context* ctx = ui_context();
        const int inner_w = mu_get_current_container(ctx)->body.w - (2 * ctx->style->padding);
        const int gaps = (cols - 1) * ctx->style->spacing;
        const int w = (inner_w - gaps) / cols;
        int widths[MU_MAX_WIDTHS];
        for (int i = 0; i < cols; i++) {
            widths[i] = w;
        }
        mu_layout_row(ctx, cols, widths, h);
        /* What the share leaves over, split either side. */
        cells_x = (inner_w - ((cols * w) + gaps)) / 2;
    }
    UI_FACE_COST_END(face_from, "ui.face");
}

int
ui_cell_height(int rows) {
    if (!window_open || rows <= 0) {
        return 0;
    }
    mu_Context* ctx = ui_context();
    const int inner_h = mu_get_current_container(ctx)->body.h - (2 * ctx->style->padding);
    return (inner_h - ((rows - 1) * ctx->style->spacing)) / rows;
}

recti_t
ui_next(void) {
    UI_FACE_COST_BEGIN(face_from);
    UI_FACE_COST_BEGIN(backend_from);
    recti_t result = window_open ? ui_recti_from_mu(mu_layout_next(ui_context())) : recti_empty();
    UI_FACE_COST_END(backend_from, "ui.backend");
    /* A row wider than its window keeps the window's width. */
    if (row_w > 0 && row_w < result.w) {
        result.x += (result.w - row_w) / 2;
        result.w = row_w;
    }
    result.x += cells_x;
    result.y += window_lead;
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

static bool
tap_hit(mu_Id id, recti_t r, bool pressed, bool enabled) {
    if (pressed) {
        tap_id = id;
    }
    if (!tap_released || tap_id != id) {
        return false;
    }
    tap_id = 0;
    return enabled && mu_mouse_over(ui_context(), ui_mu_from_recti(r)) != 0;
}

static bool
button(recti_t r, const char* label, const image_t* icon, bool selected, bool tile) {
    const mu_Id id = widget_id(label, r);
    const ui_widget_button_t b = {.icon = icon, .label = label, .enabled = !is_disabled(), .selected = selected};
    UI_FACE_COST_BEGIN(backend_from);
    const bool hit =
        tile ? ui_tile_button_id(ui_context(), id, ui_mu_from_recti(r), &b, visible_label_length(label), &theme)
             : ui_icon_button_id(ui_context(), id, ui_mu_from_recti(r), &b, visible_label_length(label), &theme);
    UI_FACE_COST_END(backend_from, "ui.backend");
    const bool pressed = tap_hit(id, r, hit, b.enabled);
    if (pressed) {
        haptic_pulse(HAPTIC_FIRM);
    }
    return pressed;
}

bool
ui_button(recti_t r, const char* label) {
    UI_FACE_COST_BEGIN(face_from);
    const bool result = button(r, label, NULL, false, false);
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

bool
ui_button_icon(recti_t r, const char* label, const image_t* icon) {
    UI_FACE_COST_BEGIN(face_from);
    const bool result = button(r, label, icon, false, false);
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

bool
ui_tile(recti_t r, const char* label, bool selected) {
    UI_FACE_COST_BEGIN(face_from);
    const bool result = button(r, label, NULL, selected, true);
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

bool
ui_tile_icon(recti_t r, const char* label, const image_t* icon, bool selected) {
    UI_FACE_COST_BEGIN(face_from);
    const bool result = button(r, label, icon, selected, true);
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

recti_t
ui_tile_icon_rect(recti_t r) {
    UI_FACE_COST_BEGIN(face_from);
    const recti_t icon = ui_recti_from_mu(ui_mu_tile_icon_rect(ui_mu_from_recti(r), &theme));
    UI_FACE_COST_END(face_from, "ui.face");
    return icon;
}

bool
ui_toggle(recti_t r, const char* label, bool* on) {
    UI_FACE_COST_BEGIN(face_from);
    const mu_Id id = widget_id(label, r);
    bool preview = tap_id == id ? toggle_preview : *on;
    if (tap_released && !mu_mouse_over(ui_context(), ui_mu_from_recti(r))) {
        preview = *on;
    }
    UI_FACE_COST_BEGIN(backend_from);
    const bool hit = ui_toggle_id(ui_context(), id, ui_mu_from_recti(r), label, visible_label_length(label), &preview,
                                  !is_disabled(), &theme);
    UI_FACE_COST_END(backend_from, "ui.backend");
    if (hit) {
        toggle_preview = preview;
    }
    const bool result = tap_hit(id, r, hit, !is_disabled());
    if (result) {
        *on = preview;
    }
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

bool
ui_slider(recti_t r, const char* label, int* value, int lo, int hi) {
    UI_FACE_COST_BEGIN(face_from);
    const mu_Id id = widget_id(label, r);
    const bool enabled = !is_disabled();
    UI_FACE_COST_BEGIN(backend_from);
    const bool result = ui_theme_slider_int_id(ui_context(), id, ui_mu_from_recti(r), value, lo, hi,
                                               UI_FACE_SLIDER_STEP, enabled, &theme);
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

static bool
dropdown(recti_t r, const char* label, int* index, const char* const* names, const image_t* const* icons, int count) {
    assert(count > 0);
    if (count <= 0) {
        return false;
    }
    const mu_Id id = widget_id(label, r);
    char name[UI_FACE_NAME_MAX];
    const int length = snprintf(name, sizeof name, UI_FACE_DROPDOWN_NAME_FORMAT, id);
    if (length < 0 || (size_t)length >= sizeof name) {
        return false;
    }
    const bool enabled = !is_disabled();
    UI_FACE_COST_BEGIN(backend_from);
    const int picked =
        ui_dropdown_id(ui_context(), id, name, ui_mu_from_recti(r), names, icons, count, *index, enabled, &theme);
    UI_FACE_COST_END(backend_from, "ui.backend");
    if (picked < 0 || picked == *index) {
        return false;
    }
    *index = picked;
    return true;
}

bool
ui_dropdown(recti_t r, const char* label, int* index, const char* const* names, int count) {
    UI_FACE_COST_BEGIN(face_from);
    const bool result = dropdown(r, label, index, names, NULL, count);
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

bool
ui_dropdown_icons(recti_t r, const char* label, int* index, const char* const* names, const image_t* const* icons,
                  int count) {
    UI_FACE_COST_BEGIN(face_from);
    const bool result = dropdown(r, label, index, names, icons, count);
    UI_FACE_COST_END(face_from, "ui.face");
    return result;
}

static uint8_t
ink_alpha(void) {
    const int slot = scope_top(alpha_depth);
    return slot >= 0 ? alphas[slot] : UINT8_MAX;
}

#define UI_FACE_TEXT(name, alignment, ink)                                                                             \
    void name(recti_t r, const char* s) {                                                                              \
        UI_FACE_COST_BEGIN(face_from);                                                                                 \
        mu_Color color = theme.ink;                                                                                    \
        if (alpha_depth > 0) {                                                                                         \
            color.a = (unsigned char)(color.a * ink_alpha() / UINT8_MAX);                                              \
        }                                                                                                              \
        UI_FACE_COST_BEGIN(backend_from);                                                                              \
        ui_text_in(ui_context(), ui_mu_from_recti(r), s, color, theme.text_scale, alignment);                          \
        UI_FACE_COST_END(backend_from, "ui.backend");                                                                  \
        UI_FACE_COST_END(face_from, "ui.face");                                                                        \
    }

int
ui_text_height(void) {
    UI_FACE_COST_BEGIN(face_from);
    const int h = draw_font_height(draw_font_ui(), theme.text_scale);
    UI_FACE_COST_END(face_from, "ui.face");
    return h;
}

UI_FACE_TEXT(ui_text, UI_ALIGN_START, text)
UI_FACE_TEXT(ui_text_right, UI_ALIGN_END, text)
UI_FACE_TEXT(ui_text_centre, UI_ALIGN_CENTRE, text)
UI_FACE_TEXT(ui_caption, UI_ALIGN_START, caption)
UI_FACE_TEXT(ui_caption_centre, UI_ALIGN_CENTRE, caption)

void
ui_header(recti_t r, const char* title) {
    UI_FACE_COST_BEGIN(face_from);
    UI_FACE_COST_BEGIN(backend_from);
    ui_header_bar(ui_context(), ui_mu_from_recti(r), title, theme.text_scale, &theme);
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_panel(recti_t r) {
    UI_FACE_COST_BEGIN(face_from);
    UI_FACE_COST_BEGIN(backend_from);
    ui_mu_panel(ui_context(), ui_mu_from_recti(r), &theme);
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_fill(recti_t r, uint32_t rgb) {
    UI_FACE_COST_BEGIN(face_from);
    UI_FACE_COST_BEGIN(backend_from);
    mu_draw_rect(ui_context(), ui_mu_from_recti(r), ui_rgb(rgb));
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_outline(recti_t r, uint32_t rgb) {
    UI_FACE_COST_BEGIN(face_from);
    UI_FACE_COST_BEGIN(backend_from);
    mu_draw_box(ui_context(), ui_mu_from_recti(r), ui_rgb(rgb));
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_bevel(recti_t r, uint32_t face_rgb, bool sunken) {
    UI_FACE_COST_BEGIN(face_from);
    UI_FACE_COST_BEGIN(backend_from);
    ui_span_t spans[UI_BEZEL_MAX_SPANS];
    const int n = ui_bezel_spans(ui_mu_from_recti(r), ui_rgb(face_rgb), sunken, spans, UI_BEZEL_MAX_SPANS);
    /* Span 0 is the face, left as the caller drew it. */
    for (int i = 1; i < n; i++) {
        mu_draw_rect(ui_context(), spans[i].rect, spans[i].color);
    }
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_icon(recti_t r, const image_t* icon, const char* fallback) {
    UI_FACE_COST_BEGIN(face_from);
    UI_FACE_COST_BEGIN(backend_from);
    ui_draw_icon(ui_context(), ui_mu_from_recti(r), icon, fallback, theme.text);
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_check(recti_t r) {
    UI_FACE_COST_BEGIN(face_from);
    UI_FACE_COST_BEGIN(backend_from);
    mu_draw_icon(ui_context(), MU_ICON_CHECK, ui_mu_from_recti(r), theme.text);
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_swatches(recti_t r, const uint32_t* rgb, int cols, int rows) {
    UI_FACE_COST_BEGIN(face_from);
    if (cols <= 0 || rows <= 0) {
        UI_FACE_COST_END(face_from, "ui.face");
        return;
    }
    UI_FACE_COST_BEGIN(backend_from);
    ui_swatch_grid(ui_context(), ui_mu_from_recti(r), rgb, cols, rows);
    UI_FACE_COST_END(backend_from, "ui.backend");
    UI_FACE_COST_END(face_from, "ui.face");
}

/* The slot a _begin fills, or -1 past UI_FACE_SCOPE_DEPTH (reported). The
 * depth still counts, so the matching _end balances. */
static int
scope_push(int* depth) {
    const int slot = (*depth)++;
    if (slot < UI_FACE_SCOPE_DEPTH) {
        return slot;
    }
    face_misuse();
    return -1;
}

/* The slot an _end restores, or -1 for an _end with no _begin (reported) or
 * one closing a scope past the depth. */
static int
scope_pop(int* depth) {
    if (*depth <= 0) {
        face_misuse();
        return -1;
    }
    const int slot = --(*depth);
    return slot < UI_FACE_SCOPE_DEPTH ? slot : -1;
}

void
ui_disabled_begin(bool value) {
    UI_FACE_COST_BEGIN(face_from);
    const bool outer = is_disabled();
    const int slot = scope_push(&disabled_depth);
    if (slot >= 0) {
        disabled[slot] = value || outer;
    }
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_disabled_end(void) {
    UI_FACE_COST_BEGIN(face_from);
    (void)scope_pop(&disabled_depth);
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_color_begin(ui_color_slot_t slot, uint32_t rgb) {
    UI_FACE_COST_BEGIN(face_from);
    const int saved = scope_push(&color_depth);
    if (saved >= 0) {
        colors[saved].text = theme.text;
        colors[saved].caption = theme.caption;
        colors[saved].face = theme.button_face;
        colors[saved].selected = theme.on_accent;
        colors[saved].native_toggle = theme.native_toggle;
        if (slot == UI_COLOR_FACE) {
            theme.button_face = ui_rgb(rgb);
            theme.native_toggle = false;
        } else {
            theme.text = theme.caption = theme.on_accent = ui_rgb(rgb);
        }
    }
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_color_end(void) {
    UI_FACE_COST_BEGIN(face_from);
    const int saved = scope_pop(&color_depth);
    if (saved >= 0) {
        theme.text = colors[saved].text;
        theme.caption = colors[saved].caption;
        theme.button_face = colors[saved].face;
        theme.on_accent = colors[saved].selected;
        theme.native_toggle = colors[saved].native_toggle;
    }
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_scale_begin(int scale) {
    UI_FACE_COST_BEGIN(face_from);
    const int saved = scope_push(&scale_depth);
    if (saved >= 0) {
        scales[saved] = theme.text_scale;
        theme.text_scale = scale;
    }
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_scale_end(void) {
    UI_FACE_COST_BEGIN(face_from);
    const int saved = scope_pop(&scale_depth);
    if (saved >= 0) {
        theme.text_scale = scales[saved];
    }
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_alpha_begin(uint8_t alpha) {
    UI_FACE_COST_BEGIN(face_from);
    const int slot = scope_push(&alpha_depth);
    if (slot >= 0) {
        alphas[slot] = alpha;
    }
    UI_FACE_COST_END(face_from, "ui.face");
}

void
ui_alpha_end(void) {
    UI_FACE_COST_BEGIN(face_from);
    (void)scope_pop(&alpha_depth);
    UI_FACE_COST_END(face_from, "ui.face");
}
