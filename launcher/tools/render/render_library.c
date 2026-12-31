#include "render_library.h"

#include "app/app_arena.h"
#include "asset/asset_store_backend.h"
#include "render/record/frame_record.h"
#include "render/view/raster_lines.h"

static const render_format_t formats[] = {
#include "render_formats.inc"
};

static const frame_provider_t*
render_scene_provider(void) {
    return &scene_provider;
}

static const frame_provider_t*
render_stream_provider(void) {
    return &stream_provider;
}

static render_context_info_t
render_context_info(const render_context_t* context) {
    if (context == NULL) {
        return (render_context_info_t){.debug_view = RENDER_DEBUG_VIEW_SHADED};
    }
    return (render_context_info_t){.debug_view = context->debug_view,
                                   .width = context->raster.width,
                                   .height = context->raster.height,
                                   .kept = context->kept ? &context->kept_view : NULL};
}

static render_depth_t
render_context_depth(const render_context_t* context) {
    if (context == NULL || !context->kept) {
        return (render_depth_t){0};
    }
    raster_lines_depth_t depth;
    raster_lines_depth(&depth, &context->raster, context->raster.destination_width, context->raster.destination_height,
                       0);
    return (render_depth_t){.image = depth.drawn, .depth_near = depth.depth_near};
}

static void
render_library_shutdown(void) {
    stream_forget();
    frame_record_release_notes();
    app_arena_shutdown();
}

const render_library_t*
autana_render_library(void) {
    static const render_library_t library = {.interface_number = AUTANA_RENDER_INTERFACE,
                                             .table_bytes = sizeof(render_library_t),
                                             .exports = render_exports,
                                             .layout = render_layout,
                                             .layout_count = sizeof render_layout / sizeof *render_layout,
                                             .formats = formats,
                                             .format_count = sizeof formats / sizeof *formats,
#define RENDER_BIND(ret, name, args) .name = &(name),
                                             RENDER_EXPORTS(RENDER_BIND)
#undef RENDER_BIND
    };
    return &library;
}
