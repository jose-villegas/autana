#include "render_library.h"

#include "app/app_arena.h"
#include "asset/asset_store_backend.h"
#include "gfx/target/gfx_target.h"
#include "render/raster_internal.h"
#include "render/record/frame_record.h"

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

/* Whether the raster still holds the last drawn picture: an unchanged frame keeps it without drawing. */
static bool
holds_drawn(const render_context_t* context) {
    return context->kept || context->partial.kept;
}

static render_context_info_t
render_context_info(const render_context_t* context) {
    if (context == NULL) {
        return (render_context_info_t){.debug_view = RENDER_DEBUG_VIEW_SHADED};
    }
    return (render_context_info_t){.debug_view = context->debug_view,
                                   .width = context->raster.width,
                                   .height = context->raster.height,
                                   .kept = holds_drawn(context) ? &context->kept_view : NULL};
}

/* From where the drawn picture was noted, not raster_carve(): that reads the instances, which may be gone. */
static render_depth_t
render_context_depth(const render_context_t* context) {
    if (context == NULL || !holds_drawn(context)) {
        return (render_depth_t){0};
    }
    const render_partial_t* drawn = &context->partial;
    GFX_TARGET_STORAGE(GFX_ATTACHMENT_FURTHER) picture;
    gfx_target_of_color_depth(&picture.target, NULL, NULL, drawn->width, drawn->height, 0);
    (void)gfx_target_carve(&picture.target, (void*)drawn->picture);
    return (render_depth_t){.image = picture.target.attachment[GFX_ATTACHMENT_DEPTH],
                            .depth_near = raster_census_head(&context->raster)->depth_near};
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
