#include "apps/render_lab/render_lab_view.h"

#include <string.h>

#include "core/tune.h"
#include "scene/camera/camera.h"

TUNE_OWNER(render_lab);
TUNE(render_lab, view, RENDER_DEBUG_VIEW_SHADED, RENDER_DEBUG_VIEW_SHADED, RENDER_DEBUG_VIEW_COUNT);
TUNE_SETTING(render_lab, small_fill_ceiling, SMALL_FILL_CEILING_SMOOTH, 0, SMALL_FILL_CEILING_MAX);
TUNE_SETTING(render_lab, small_fill_gate, SMALL_FILL_GATE_SMOOTH, 0, SMALL_FILL_GATE_MAX);
TUNE_SETTING(render_lab, small_fill_style, SMALL_FILL_FLAT, SMALL_FILL_FLAT, SMALL_FILL_STYLE_COUNT - 1);
TUNE_SETTING(render_lab, budget, 0, 0, RENDER_LAB_BUDGET_MAX_MS);
TUNE_SETTING(render_lab, upscale, UPSCALE_FILTER_NEAREST, UPSCALE_FILTER_NEAREST, UPSCALE_FILTER_SURFACE);
TUNE_SETTING(render_lab, framegen, 0, 0, 1);
TUNE_SETTING(render_lab, curves, 1, 0, 1);
TUNE_SETTING(render_lab, textures, 0, 0, 1);
TUNE_SETTING(render_lab, contact_strength, RENDER_LAB_CONTACT_PERCENT_DEFAULT, 0, RENDER_LAB_CONTACT_PERCENT_MAX);

int
render_lab_debug_view(void) {
    return (int)view;
}

render_small_fill_settings_t
render_lab_small_fill(void) {
    return (render_small_fill_settings_t){small_fill_ceiling, small_fill_gate, small_fill_style};
}

#define SMALL_FILL_PRESET_ROW(name)   SMALL_FILL_##name,
#define SMALL_FILL_PRESET_NAME(name)  #name,
/* A menu label is the preset name with each '_' shown as the separator; its buffer fits a name of only '_'. */
#define SMALL_FILL_LABEL_SEPARATOR    " - "
#define SMALL_FILL_PRESET_LABEL(name) char name[sizeof #name * (sizeof SMALL_FILL_LABEL_SEPARATOR - 1)];
LAB_VIEW(render_lab_view_tunables, RENDER_LAB_NAME);

static const render_small_fill_settings_t small_fill_presets[] = {SMALL_FILL_PRESETS(SMALL_FILL_PRESET_ROW)};
static const char* const small_fill_preset_names[] = {SMALL_FILL_PRESETS(SMALL_FILL_PRESET_NAME)};
#define SMALL_FILL_PRESET_COUNT ((int)(sizeof small_fill_presets / sizeof small_fill_presets[0]))
static char small_fill_labels[SMALL_FILL_PRESET_COUNT][sizeof(union {SMALL_FILL_PRESETS(SMALL_FILL_PRESET_LABEL)})];
static const char* small_fill_names[SMALL_FILL_PRESET_COUNT];
static int small_fill_picked;

const char* const*
render_lab_small_fill_names(int* count) {
    for (int i = 0; i < SMALL_FILL_PRESET_COUNT && small_fill_names[i] == NULL; i++) {
        char* label = small_fill_labels[i];
        for (const char* c = small_fill_preset_names[i]; *c != '\0'; c++) {
            if (*c == '_') {
                memcpy(label, SMALL_FILL_LABEL_SEPARATOR, sizeof SMALL_FILL_LABEL_SEPARATOR - 1);
                label += sizeof SMALL_FILL_LABEL_SEPARATOR - 1;
            } else {
                *label++ = *c;
            }
        }
        small_fill_names[i] = small_fill_labels[i];
    }
    *count = SMALL_FILL_PRESET_COUNT;
    return (const char* const*)small_fill_names;
}

int
render_lab_small_fill_selected(void) {
    return small_fill_picked;
}

bool
render_lab_small_fill_select(int index) {
    if (index < 0 || index >= SMALL_FILL_PRESET_COUNT) {
        return false;
    }
    small_fill_picked = index;
    const render_small_fill_settings_t fill = small_fill_presets[index];
    return TUNE_SETTING_SET(small_fill_ceiling, fill.ceiling) && TUNE_SETTING_SET(small_fill_gate, fill.gate)
           && TUNE_SETTING_SET(small_fill_style, fill.style);
}

/* In upscale_filter_t order. */
static const char* const upscale_names[] = {"SHARP", "SMOOTH"};

const char* const*
render_lab_upscale_names(int* count) {
    *count = (int)(sizeof upscale_names / sizeof upscale_names[0]);
    return upscale_names;
}

int
render_lab_upscale_selected(void) {
    return upscale;
}

bool
render_lab_upscale_select(int index) {
    return TUNE_SETTING_SET(upscale, index);
}

bool
render_lab_apply_camera_settings(entity_t camera) {
    render_settings_t settings = *render_context_settings(render_context_main());
    settings.small_fill = render_lab_small_fill();
    settings.curves = render_lab_curves_on();
    render_context_set_settings(render_context_main(), &settings);
    return camera_set_present(camera, lab_view_present(&render_lab_view_tunables));
}

resolution_step_t
render_lab_render_size(int width, int height) {
    const int percent = LAB_SCALE_UNIT * LAB_SCALE_UNIT / lab_view_scale(&render_lab_view_tunables);
    return raster_present_size((resolution_step_t){width * percent / LAB_SCALE_UNIT, height * percent / LAB_SCALE_UNIT},
                               lab_view_present(&render_lab_view_tunables));
}

void
render_lab_apply_raster_settings(void) {
    render_context_set_scale(render_context_main(),
                             LAB_SCALE_UNIT * LAB_SCALE_UNIT / lab_view_scale(&render_lab_view_tunables));
    render_context_set_upscale_filter(render_context_main(), (upscale_filter_t)upscale);
}

bool
render_lab_framegen_on(void) {
    return framegen != 0;
}

bool
render_lab_framegen_set_on(bool on) {
    return TUNE_SETTING_SET(framegen, on ? 1 : 0);
}

bool
render_lab_textures_on(void) {
    return textures != 0;
}

bool
render_lab_textures_set_on(bool on) {
    return TUNE_SETTING_SET(textures, on ? 1 : 0);
}

bool
render_lab_curves_on(void) {
    return curves != 0;
}

bool
render_lab_curves_set_on(bool on) {
    return TUNE_SETTING_SET(curves, on ? 1 : 0);
}

int
render_lab_budget_ms(void) {
    return budget;
}

bool
render_lab_budget_set_ms(int budget_ms) {
    return TUNE_SETTING_SET(budget, budget_ms);
}

float
render_lab_contact_strength(void) {
    return (float)contact_strength / (float)RENDER_LAB_CONTACT_PERCENT_MAX;
}

bool
render_lab_contact_strength_set_percent(int percent) {
    return TUNE_SETTING_SET(contact_strength, percent);
}
