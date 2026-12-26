#include "render_library.h"

static const render_format_t formats[] = {
#include "render_formats.inc"
};

#if defined(_WIN32)
__declspec(dllexport)
#else
__attribute__((visibility("default")))
#endif
const render_library_t*
autana_render_library(void) {
    static const render_library_t library = {.interface_number = AUTANA_RENDER_INTERFACE,
                                             .table_bytes = sizeof(render_library_t),
                                             .layout = render_layout,
                                             .layout_count = sizeof render_layout / sizeof *render_layout,
                                             .formats = formats,
                                             .format_count = sizeof formats / sizeof *formats,
#define RENDER_BIND(name) .name = &name,
                                             RENDER_EXPORTS(RENDER_BIND)
#undef RENDER_BIND
    };
    return &library;
}
