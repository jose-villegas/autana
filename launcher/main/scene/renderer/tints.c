/* tints: the drawn renderers' texture tints, made to the room that is left. */
#include <float.h>
#include <stdalign.h>
#include <string.h>

#include "core/app_heap.h"
#include "core/memory.h"
#include "esp_log.h"
#include "math/scalar/mathi.h"
#include "render/texture/r3d_texture_tint.h"
#include "scene/scene_internal.h"

/* A free block serves a request up to 1/32 under it: TLSF's size classes. */
#define ROUNDED(bytes)  ((bytes) + ((bytes) / 32U))

/* The merge limit is searched over a float's bits, which order as it does. */
#define LIMIT_BITS_NONE (-1)
#define LIMIT_BITS_ALL  0x7F7FFFFE /* the float under FLT_MAX */
/* The limit goes this far past the cost it lets through, some 1e-5 of it, so a
 * replay whose floats round otherwise makes the same merges. */
#define LIMIT_BITS_PAST 128

typedef struct {
    scene_renderer_t* renderer;
    void* scratch; /* its groups, or NULL without any */
    size_t bytes;  /* its tints' block */
} item_t;

typedef struct {
    item_t* items; /* NULL while they are counted */
    int count;
    size_t scratch_bytes; /* every item's */
    uint8_t* scratch;     /* the next item's */
    bool all;             /* not only those that wait */
    float limit;          /* what the groups are merged up to */
} fit_t;

/* Whether `r` may be drawn, on its own or as a batch's far mesh, with textures
 * its tints can follow: a renderer holding more than one colour set draws
 * copies in other light, which one set's tints cannot. */
static bool
takes_tints(const scene_t* scene, const scene_renderer_t* r) {
    const bool drawn = r->far_only || ((scene->flags[r->entity] & SCENE_FLAG_ACTIVE) != 0 && !r->starved);
    return drawn && r->mesh.texturing != NULL && r->colour_sets == 1 && r->mesh.node_count > 0;
}

/* Lists the drawn renderers whose tints are to be made. */
static void
list(fit_t* f, scene_t* const* scenes, int count) {
    f->count = 0;
    for (int k = 0; k < count; k++) {
        for (int i = 0; i < scenes[k]->renderer_count; i++) {
            scene_renderer_t* r = &scenes[k]->renderers[i];
            if (!takes_tints(scenes[k], r) || (r->tints_colors != NULL && !f->all)) {
                continue;
            }
            const size_t bytes =
                mathi_size_ceil(r3d_texture_tints_scratch_bytes(&r->texturing->texturing, &r->mesh), alignof(item_t));
            if (f->items != NULL) {
                f->items[f->count] = (item_t){r, bytes == 0 ? NULL : f->scratch, 0};
                f->scratch += bytes;
            } else {
                f->scratch_bytes += bytes;
            }
            f->count++;
        }
    }
}

/* The bytes of the listed tints once merged up to cost `limit`. */
static size_t
bytes_at(const fit_t* f, float limit, int* tints) {
    size_t bytes = 0;
    *tints = 0;
    for (int i = 0; i < f->count; i++) {
        const scene_renderer_t* r = f->items[i].renderer;
        if (f->items[i].scratch != NULL) {
            const int left = r3d_texture_tints_left(&r->texturing->texturing, f->items[i].scratch, limit);
            bytes += r3d_texture_tints_bytes(&r->texturing->texturing, &r->mesh, left);
            *tints += left;
        }
    }
    return bytes;
}

static float
limit_of(int32_t bits) {
    float limit = R3D_TEXTURE_TINTS_WHOLE;
    if (bits > LIMIT_BITS_NONE) {
        memcpy(&limit, &bits, sizeof limit);
    }
    return limit;
}

/* Merges the listed groups, the cheapest first, until they fit `room`. */
static void
merge(fit_t* f, size_t room) {
    for (int i = 0; i < f->count; i++) {
        const scene_renderer_t* r = f->items[i].renderer;
        if (f->items[i].scratch != NULL) {
            r3d_texture_tints_price(&r->texturing->texturing, &r->mesh, f->items[i].scratch);
        }
    }
    int groups;
    int tints;
    (void)bytes_at(f, limit_of(LIMIT_BITS_NONE), &groups);
    int32_t over = LIMIT_BITS_NONE; /* leaves too many */
    int32_t fits = LIMIT_BITS_ALL;
    while (fits - over > 1) {
        const int32_t middle = over + ((fits - over) / 2);
        if (bytes_at(f, limit_of(middle), &tints) <= room) {
            fits = middle;
        } else {
            over = middle;
        }
    }
    f->limit = limit_of(mathi_min(fits, LIMIT_BITS_ALL - LIMIT_BITS_PAST) + LIMIT_BITS_PAST);
    (void)bytes_at(f, f->limit, &tints);
    for (int i = 0; i < f->count; i++) {
        item_t* item = &f->items[i];
        const scene_renderer_t* r = item->renderer;
        if (item->scratch != NULL) {
            const int left = r3d_texture_tints_merge(&r->texturing->texturing, item->scratch, f->limit);
            item->bytes = r3d_texture_tints_bytes(&r->texturing->texturing, &r->mesh, left);
        }
    }
    ESP_LOGW("scene", "room for %d of %d texture tints (%u KB)", tints, groups, (unsigned)(room / 1024U));
}

/* The app-heap bytes tints may take beside the draw's `wanted`; `lent` more
 * come back before the draw. */
static size_t
room_beside(size_t wanted, size_t lent) {
    const size_t largest = app_heap_largest_block();
    const size_t unused = app_heap_free_bytes() + lent;
    const size_t beside = ROUNDED(wanted) + (largest / 32U);
    const size_t kept = wanted + SCENE_TINTS_RESERVE_BYTES;
    if (largest <= beside || unused <= kept) {
        return 0;
    }
    return largest - beside < unused - kept ? largest - beside : unused - kept;
}

/* Groups each listed renderer's triangles; the bytes of all their tints. */
static size_t
group(const fit_t* f) {
    size_t bytes = 0;
    for (int i = 0; i < f->count; i++) {
        item_t* item = &f->items[i];
        const scene_renderer_t* r = item->renderer;
        if (item->scratch != NULL) {
            item->bytes = r3d_texture_tints_group(&r->texturing->texturing, &r->mesh, item->scratch);
        }
        if (item->bytes == 0) {
            item->scratch = NULL;
        }
        bytes += item->bytes;
    }
    return bytes;
}

/* Makes the tints of the drawn renderers that wait, or with `all` of every
 * one, merged to fit. False when those that wait do not fit unmerged: none
 * is made then. One refused memory draws its materials until its textures
 * turn on again. */
static bool
make(scene_t* const* scenes, int count, size_t wanted, bool all) {
    fit_t f = {.all = all, .limit = R3D_TEXTURE_TINTS_WHOLE};
    list(&f, scenes, count);
    if (f.count == 0) {
        return true;
    }
    const size_t head = (size_t)f.count * sizeof *f.items;
    void* block = scene_allocate(head + f.scratch_bytes, MEMORY_APP);
    if (block == NULL) {
        return false;
    }
    f.items = block;
    f.scratch = (uint8_t*)block + head;
    list(&f, scenes, count);
    const size_t bytes = group(&f);
    const size_t room = room_beside(wanted, head + f.scratch_bytes);
    const bool fits = bytes <= room;
    if (!fits && all) {
        merge(&f, room);
    }
    for (int i = 0; i < f.count && (fits || all); i++) {
        const item_t* item = &f.items[i];
        scene_renderer_t* r = item->renderer;
        void* tints = item->bytes == 0 ? NULL : scene_allocate(item->bytes, MEMORY_APP);
        r->tints =
            tints == NULL ? NULL : r3d_texture_tints_make(&r->texturing->texturing, &r->mesh, item->scratch, tints);
        if (r->tints != NULL) {
            r->tints->merged = f.limit;
        }
        r->tints_colors = r->mesh.colors;
        r->mesh.tints = r->tints;
    }
    memory_free(block);
    return fits || all;
}

/* Drops every tint of `scenes`, for all to be made afresh; whether any was. */
static bool
drop(scene_t* const* scenes, int count) {
    bool dropped = false;
    for (int k = 0; k < count; k++) {
        for (int i = 0; i < scenes[k]->renderer_count; i++) {
            scene_renderer_t* r = &scenes[k]->renderers[i];
            dropped |= r->tints != NULL;
            memory_free(r->tints);
            r->tints = NULL;
            r->tints_colors = NULL;
            r->mesh.tints = NULL;
        }
    }
    return dropped;
}

/* Has the listed renderers draw their materials: not even the grouping fits. */
static void
refuse(scene_t* const* scenes, int count) {
    for (int k = 0; k < count; k++) {
        for (int i = 0; i < scenes[k]->renderer_count; i++) {
            scenes[k]->renderers[i].tints_colors = scenes[k]->renderers[i].mesh.colors;
        }
    }
    ESP_LOGW("scene", "no room to group texture tints");
}

void
scene_tints_fit(scene_t* const* scenes, int count, size_t wanted) {
    bool due = false;
    for (int k = 0; k < count; k++) {
        due |= scenes[k]->tints_due;
        scenes[k]->tints_due = false;
    }
    if (due ? make(scenes, count, wanted, false) : wanted == 0 || room_beside(wanted, 0) > 0) {
        return;
    }
    if ((drop(scenes, count) || due) && !make(scenes, count, wanted, true)) {
        refuse(scenes, count);
    }
}
