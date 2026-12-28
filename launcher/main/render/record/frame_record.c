/* frame_record: see frame_record.h; the bytes are frame_record_format.h's. */
#include "render/record/frame_record.h"

#include <float.h>
#include <string.h>

#include "asset/asset_store.h"
#include "core/memory.h"
#include "core/tune.h"
#include "esp_log.h"
#include "gfx/gfx.h"
#include "hash/crc32.h"
#include "profile/frame_cost.h"
#include "render/record/frame_record_format.h"
#include "render/texture/r3d_texture_tint.h"

#if BUILD_VARIANT_DEVELOPMENT_OR_HOST

#ifdef ESP_PLATFORM
#include "services/build_id.h"
#endif

/* Drawn meshes whose last recorded place a delta frame compares against. */
#define RECORDED_SLOTS_MAX 512
/* A buffer's bytes before it grows. */
#define BUFFER_BYTES_FIRST (32U * 1024U)
/* CURVES and TEXTURING ids a keyframe interval has carried; a full table sends again. */
#define SENT_IDS_MAX       16

/* Keyed by positions: a scene draws its own copy of the mesh struct. The
 * bind is kept by value, and a drawn mesh matches a note only with the same
 * vertex count. A full table reuses its oldest note, and initialising a mesh
 * in a block forgets the notes inside it (frame_record_forget). */
typedef struct {
    const void* key;
    int vertex_count;
    uint32_t noted_at;
} note_head_t;

typedef struct {
    note_head_t head; /* the posed positions */
    const void* bind_positions;
    const void* skin_vertices; /* the skin asset's, in a pack */
    const mat4f_t* palette;
    uint16_t joints;
    bool fresh; /* posed since the last recorded frame */
} noted_skin_t;

typedef struct {
    note_head_t head; /* the built positions */
    int position_scale;
    r3d_mesh_source_t source;
    bool fitted;
    bool fresh; /* built since the last recorded frame */
} noted_built_t;

/* The struct and its arrays: an owner may rewrite a mesh struct in place. */
typedef struct {
    const void* mesh;
    const void* positions;
    const void* colours;
    const void* batch;
    mat4f_t model;
    bool placed, backdrop;
    uint8_t textured; /* frame_record_textured_t */
    float tints_merged;
} recorded_slot_t;

typedef struct {
    noted_skin_t skins[FRAME_RECORD_NOTED_SKINS_MAX];
    noted_built_t built[FRAME_RECORD_NOTED_BUILT_MAX];
    uint32_t made;
} notes_t;

/* In external RAM, taken once and kept: on-chip RAM is what a skin's own
 * buffers want. */
static notes_t* notes;

/* A table of notes as the helpers below take it: its first note, stride and length. */
#define NOTE_TABLE(field) notes->field, sizeof notes->field[0], (int)(sizeof notes->field / sizeof notes->field[0])

/* Bytes in external RAM, grown by doubling. */
typedef struct {
    uint8_t* bytes;
    size_t size, capacity;
} record_buffer_t;

typedef struct {
    frame_record_out_t out;
    uint32_t keyframe_every;
    uint32_t index;
    bool keyframe_next;
    bool after_drop;
    uint8_t* stage; /* out.slice bytes, filled then handed to the sink */
    size_t staged;
    bool sizing;       /* this walk of the frame only adds up its bytes */
    size_t sized;      /* the bytes the sizing walk added up */
    size_t sent_bytes; /* the bytes the sending walk put: the same, or the stream is broken */
    bool lost;         /* a write failed: the reader is gone */
    bool overflowed;   /* the frame cannot be whole: it drops before any byte goes */
    uint8_t* lod_state;
    size_t lod_size, lod_capacity;
    recorded_slot_t* slots;
    uint32_t packs_named; /* bit per asset_store slot, since the last keyframe or mount change */
    uint32_t mounts_seen; /* asset_store_mount_epoch() when the meshes were last all recorded */
    int32_t* tuned;       /* each tunable's value as last recorded, in registry order */
    int32_t* tune_now;    /* each tunable's value this frame, read once for both walks */
    int tunables;
    bool check_due; /* the last frame was a keyframe the sink took: hash what composes from it */
    bool checked;   /* `check` holds a hash for the next frame's records */
    frame_record_check_t check;
    render_settings_t settings;                          /* as last recorded */
    uint8_t settings_body[FRAME_RECORD_SETTINGS_LENGTH]; /* the SETTINGS record, written here off the frame's stack */
    frame_record_counts_t counts;
    uint32_t sent[SENT_IDS_MAX]; /* CURVES and TEXTURING ids since the last keyframe */
    int sent_count;
    record_buffer_t contacts; /* this frame's CONTACT records, whole, put after its meshes */
    bool contacts_lost;       /* a CONTACT record did not fit: the frame drops */
} recording_t;

static recording_t* rec;

/* The note keyed `key` in a table of `count` notes `stride` apart, else an
 * empty one, else the oldest, stamped for `key` and `vertex_count`. */
static void*
note_stamp(void* table, size_t stride, int count, const void* key, int vertex_count) {
    note_head_t* slot = table;
    for (int i = 0; i < count; i++) {
        note_head_t* note = (note_head_t*)((uint8_t*)table + ((size_t)i * stride));
        if (note->key == key) {
            slot = note;
            break;
        }
        if (slot->key != NULL && (note->key == NULL || note->noted_at < slot->noted_at)) {
            slot = note;
        }
    }
    memset(slot, 0, stride);
    *slot = (note_head_t){key, vertex_count, ++notes->made};
    return slot;
}

/* The note a mesh drawn from `key` with `vertex_count` vertices matches, else NULL. */
static void*
note_find(void* table, size_t stride, int count, const void* key, int vertex_count) {
    for (int i = 0; i < count; i++) {
        note_head_t* note = (note_head_t*)((uint8_t*)table + ((size_t)i * stride));
        if (note->key == key && note->vertex_count == vertex_count) {
            return note;
        }
    }
    return NULL;
}

static bool
inside(const void* address, const void* block, size_t bytes) {
    return (const uint8_t*)address >= (const uint8_t*)block && (const uint8_t*)address < (const uint8_t*)block + bytes;
}

static void
note_forget(void* table, size_t stride, int count, const void* block, size_t bytes) {
    for (int i = 0; i < count; i++) {
        note_head_t* note = (note_head_t*)((uint8_t*)table + ((size_t)i * stride));
        if (inside(note->key, block, bytes)) {
            memset(note, 0, stride);
        }
    }
}

bool
frame_record_take_notes(void) {
    if (notes == NULL) {
        notes = memory_alloc(sizeof *notes, MEMORY_PSRAM);
        if (notes != NULL) {
            memset(notes, 0, sizeof *notes);
        }
    }
    return notes != NULL;
}

#ifndef ESP_PLATFORM
void
frame_record_release_notes(void) {
    memory_free(notes);
    notes = NULL;
}
#endif

void
frame_record_note_skin(const r3d_lit_mesh_t* posed, const r3d_lit_mesh_t* bind, const r3d_skin_t* skin,
                       const mat4f_t* palette, int joints) {
    if (notes != NULL) {
        noted_skin_t* note = note_stamp(NOTE_TABLE(skins), posed->positions, bind->vertex_count);
        note->bind_positions = bind->positions;
        note->skin_vertices = skin->vertices;
        note->palette = palette;
        note->joints = (uint16_t)joints;
        note->fresh = true;
    }
}

void
frame_record_note_built(const r3d_lit_mesh_t* mesh, const r3d_mesh_source_t* source, bool fitted) {
    if (notes != NULL) {
        noted_built_t* note = note_stamp(NOTE_TABLE(built), mesh->positions, mesh->vertex_count);
        note->position_scale = mesh->position_scale;
        note->source = *source;
        note->fitted = fitted;
        note->fresh = true;
    }
}

void
frame_record_forget(const void* block, size_t bytes) {
    if (notes != NULL) {
        note_forget(NOTE_TABLE(skins), block, bytes);
        note_forget(NOTE_TABLE(built), block, bytes);
    }
}

#if BUILD_VARIANT_SELFTEST_OR_HOST
void
frame_record_forget_notes(void) {
    if (notes != NULL) {
        memset(notes, 0, sizeof *notes);
    }
}
#endif

static noted_skin_t*
skin_of(const r3d_lit_mesh_t* mesh) {
    return notes != NULL ? note_find(NOTE_TABLE(skins), mesh->positions, mesh->vertex_count) : NULL;
}

static noted_built_t*
built_of(const r3d_lit_mesh_t* mesh) {
    return notes != NULL ? note_find(NOTE_TABLE(built), mesh->positions, mesh->vertex_count) : NULL;
}

/* Room in `b` for `more` bytes past its size; false when external RAM is out. */
static bool
buffer_reserve(record_buffer_t* b, size_t more) {
    if (b->size + more <= b->capacity) {
        return true;
    }
    size_t capacity = b->capacity > 0 ? b->capacity * 2 : BUFFER_BYTES_FIRST;
    while (capacity < b->size + more) {
        capacity *= 2;
    }
    uint8_t* bigger = memory_alloc(capacity, MEMORY_PSRAM);
    if (bigger == NULL) {
        return false;
    }
    if (b->size > 0) {
        memcpy(bigger, b->bytes, b->size);
    }
    memory_free(b->bytes);
    b->bytes = bigger;
    b->capacity = capacity;
    return true;
}

static bool
buffer_put(record_buffer_t* b, const void* bytes, size_t count) {
    if (count == 0) {
        return true;
    }
    if (!buffer_reserve(b, count)) {
        return false;
    }
    memcpy(b->bytes + b->size, bytes, count);
    b->size += count;
    return true;
}

static bool
buffer_head(record_buffer_t* b, frame_record_type_t type, size_t length) {
    const frame_record_head_t h = {(uint16_t)type, (uint32_t)length};
    return buffer_put(b, &h, sizeof h);
}

/* Hands the staged bytes to the sink. */
static void
flush(void) {
    if (rec->staged > 0 && !rec->lost) {
        rec->lost = !rec->out.write(rec->out.sink, rec->stage, rec->staged);
    }
    rec->staged = 0;
}

/* Every byte a recording writes passes here: added up while sizing, else
 * staged and handed over a slice at a time. */
static void
put(const void* bytes, size_t count) {
    if (rec->sizing) {
        rec->sized += count;
        return;
    }
    rec->sent_bytes += count;
    const uint8_t* from = bytes;
    while (count > 0 && !rec->lost) {
        const size_t room = rec->out.slice - rec->staged;
        const size_t n = count < room ? count : room;
        memcpy(rec->stage + rec->staged, from, n);
        rec->staged += n;
        from += n;
        count -= n;
        if (rec->staged == rec->out.slice) {
            flush();
        }
    }
}

static void
head(frame_record_type_t type, size_t length) {
    const frame_record_head_t h = {(uint16_t)type, (uint32_t)length};
    put(&h, sizeof h);
}

size_t
frame_record_settings_write(const render_settings_t* settings, uint8_t* out) {
    size_t at = 0;
#define WRITE_FIELD(field, type, valid)                                                                                \
    {                                                                                                                  \
        _Static_assert(sizeof(#field) - 1U <= UINT8_MAX, "a settings name fits its length byte");                      \
        const FRAME_RECORD_SETTINGS_WIRE_##type value = (FRAME_RECORD_SETTINGS_WIRE_##type)settings->field;            \
        out[at++] = (uint8_t)(sizeof(#field) - 1U);                                                                    \
        memcpy(out + at, #field, sizeof(#field) - 1U);                                                                 \
        at += sizeof(#field) - 1U;                                                                                     \
        out[at++] = (uint8_t)sizeof value;                                                                             \
        memcpy(out + at, &value, sizeof value);                                                                        \
        at += sizeof value;                                                                                            \
    }
    RENDER_SETTINGS_FIELDS(WRITE_FIELD)
    return at;
}

bool
frame_record_settings_read(const uint8_t* body, size_t length, render_settings_t* out) {
    render_settings_t read = RENDER_SETTINGS_DEFAULT;
    size_t at = 0;
    while (at < length) {
        if (length - at < 2U + (size_t)body[at]) { /* the name length, the name and the value size */
            return false;
        }
        const char* name = (const char*)body + at + 1;
        const size_t name_length = body[at];
        const size_t size = body[at + 1 + name_length];
        const uint8_t* bytes = body + at + 2 + name_length;
        at += 2 + name_length;
        if (length - at < size) {
            return false;
        }
        at += size;
#define READ_FIELD(field, type, valid)                                                                                 \
    if (name_length == sizeof(#field) - 1U && memcmp(name, #field, name_length) == 0) {                                \
        FRAME_RECORD_SETTINGS_WIRE_##type wire;                                                                        \
        if (size != sizeof wire) {                                                                                     \
            return false;                                                                                              \
        }                                                                                                              \
        memcpy(&wire, bytes, sizeof wire);                                                                             \
        if (!FRAME_RECORD_SETTINGS_WIRE_OK_##type(wire)) {                                                             \
            return false;                                                                                              \
        }                                                                                                              \
        const type value = (type)wire;                                                                                 \
        if (!(valid)) {                                                                                                \
            return false;                                                                                              \
        }                                                                                                              \
        read.field = value;                                                                                            \
        continue;                                                                                                      \
    }
        RENDER_SETTINGS_FIELDS(READ_FIELD)
    }
    *out = read;
    return true;
}

static void
record(frame_record_type_t type, const void* body, size_t length) {
    head(type, length);
    put(body, length);
}

/* Takes a piece of a record's body. */
typedef void (*part_t)(const void* bytes, size_t count, void* user);
/* Gives a built mesh's record body to `part`, piece by piece, without copying it. */
typedef void (*parts_t)(const r3d_lit_mesh_t* mesh, part_t part, void* user);

typedef struct {
    uint32_t crc;
    size_t bytes;
} parts_sum_t;

static void
sum_part(const void* bytes, size_t count, void* user) {
    parts_sum_t* sum = user;
    sum->crc = crc32_update(sum->crc, bytes, count);
    sum->bytes += count;
}

static void
put_part(const void* bytes, size_t count, void* user) {
    (void)user;
    put(bytes, count);
}

/* Whether this keyframe interval has carried `id`; notes it as carried. */
static bool
sent_before(uint32_t id) {
    for (int i = 0; i < rec->sent_count; i++) {
        if (rec->sent[i] == id) {
            return true;
        }
    }
    if (rec->sent_count < SENT_IDS_MAX) {
        rec->sent[rec->sent_count++] = id;
    } else {
        rec->counts.resent++;
    }
    return false;
}

/* `head` (its id first) and the mesh's `parts` as one record, unless this
 * keyframe interval carried it. Its id is the crc32 of the head past the id,
 * then the parts; never 0, which names nothing. */
static uint32_t
record_once(frame_record_type_t type, void* head_bytes, size_t head_size, parts_t parts, const r3d_lit_mesh_t* mesh) {
    parts_sum_t sum = {crc32_update(0, (const uint8_t*)head_bytes + sizeof(uint32_t), head_size - sizeof(uint32_t)), 0};
    parts(mesh, sum_part, &sum);
    const uint32_t id = sum.crc != 0 ? sum.crc : 1U;
    memcpy(head_bytes, &id, sizeof id);
    if (!sent_before(id)) {
        head(type, head_size + sum.bytes);
        put(head_bytes, head_size);
        parts(mesh, put_part, NULL);
    }
    return id;
}

static void
curve_parts(const r3d_lit_mesh_t* mesh, part_t part, void* user) {
    const r3d_curve_set_t set = r3d_lit_mesh_curves(mesh);
    part(set.curves, (size_t)set.curve_count * sizeof set.curves[0], user);
    part(set.knots, r3d_curve_knot_count(set) * sizeof set.knots[0], user);
}

/* The curves an app attached to a built mesh, as a CURVES record. */
static uint32_t
record_curves(const r3d_lit_mesh_t* mesh) {
    if (mesh->curve_count == 0) {
        return 0;
    }
    const r3d_curve_set_t set = r3d_lit_mesh_curves(mesh);
    frame_record_curves_t c = {.curves = (uint16_t)set.curve_count,
                               .knots = (uint32_t)r3d_curve_knot_count(set),
                               .runs = mesh->curve_runs != NULL};
    return record_once(FRAME_RECORD_CURVES, &c, sizeof c, curve_parts, mesh);
}

_Static_assert(sizeof(frame_record_material_t) == 4 + sizeof(((r3d_texture_t*)0)->colormap),
               "a recorded material is its format, size, levels and mark, then the texture's colormap");

static size_t
texturing_code_bytes(const r3d_lit_mesh_t* mesh) {
    return ((size_t)mesh->triangle_count + R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE - 1U)
           / R3D_TEXTURE_UVS_TRIANGLES_PER_BYTE;
}

static void
texturing_parts(const r3d_lit_mesh_t* mesh, part_t part, void* user) {
    const r3d_mesh_texturing_t* t = mesh->texturing;
    for (int m = 0; m < t->material_count; m++) {
        const r3d_texture_t* texture = &t->materials[m];
        const uint8_t shape[] = {texture->format, texture->size_log2, texture->levels, texture->always};
        part(shape, sizeof shape, user);
        part(texture->colormap, sizeof texture->colormap, user);
        for (int l = 0; l < texture->levels; l++) {
            part(texture->texels[l], r3d_texture_level_bytes(texture->format, texture->size_log2 - l), user);
        }
    }
    part(t->cluster_material, (size_t)mesh->cluster_count * sizeof t->cluster_material[0], user);
    part(t->cluster_shift, (size_t)mesh->cluster_count * sizeof t->cluster_shift[0], user);
    part(t->triangle_code, texturing_code_bytes(mesh), user);
}

/* The texturing an app attached to a built mesh, as a TEXTURING record. */
static uint32_t
record_texturing(const r3d_lit_mesh_t* mesh) {
    const r3d_mesh_texturing_t* t = mesh->texturing;
    if (t == NULL) {
        return 0;
    }
    frame_record_texturing_t h = {
        .vertices = t->vertex_count,
        .clusters = t->cluster_count,
        .triangles = t->triangle_count,
        .uvs = t->uv_count,
        .cluster_rows = (uint32_t)mesh->cluster_count,
        .code_bytes = (uint32_t)texturing_code_bytes(mesh),
        .materials = (uint8_t)t->material_count,
    };
    return record_once(FRAME_RECORD_TEXTURING, &h, sizeof h, texturing_parts, mesh);
}

_Static_assert(ASSET_STORE_MOUNTS_MAX <= 32, "packs_named holds a bit per asset_store slot");

/* Where `address` sits in a pack, naming the pack first if this keyframe
 * interval has not. */
static frame_record_where_t
where(const void* address) {
    asset_location_t at;
    if (address == NULL || !asset_store_locate(address, &at)) {
        return (frame_record_where_t){FRAME_RECORD_NO_PACK, FRAME_RECORD_NO_ENTRY, 0};
    }
    if ((rec->packs_named & (1U << at.slot)) == 0) {
        frame_record_pack_t pack = {.slot = (uint8_t)at.slot, .crc32 = at.pack_crc};
        (void)strncpy(pack.name, at.pack_name, sizeof pack.name - 1);
        record(FRAME_RECORD_PACK, &pack, sizeof pack);
        rec->packs_named |= 1U << at.slot;
    }
    return (frame_record_where_t){(uint8_t)at.slot, at.entry, at.offset};
}

/* A mesh's colours as the pipeline picks them: per triangle when it has
 * those, else per vertex, else none. */
static const void*
colours_of(const r3d_lit_mesh_t* mesh) {
    return mesh->face_colors != NULL ? (const void*)mesh->face_colors : (const void*)mesh->colors;
}

/* What a MESH says about instance `instance` drawn through `batch`, and what moved() compares. */
static recorded_slot_t
slot_of(const r3d_instance_t* instance, const void* batch) {
    const r3d_lit_mesh_t* mesh = instance->mesh;
    return (recorded_slot_t){.mesh = mesh,
                             .positions = mesh->positions,
                             .colours = colours_of(mesh),
                             .batch = batch,
                             .model = instance->model != NULL ? *instance->model : mat4f_identity(),
                             .placed = instance->model != NULL,
                             .textured = mesh->texturing == NULL ? FRAME_RECORD_TEXTURED_NONE
                                         : mesh->tiles_plain     ? FRAME_RECORD_TEXTURED_ALWAYS
                                                                 : FRAME_RECORD_TEXTURED_ALL,
                             .backdrop = instance->backdrop,
                             .tints_merged = mesh->tints != NULL ? mesh->tints->merged : FLT_MAX};
}

static bool
moved(int index, const recorded_slot_t* now) {
    if (index >= RECORDED_SLOTS_MAX) {
        return true;
    }
    recorded_slot_t* slot = &rec->slots[index];
    const bool same = slot->mesh == now->mesh && slot->positions == now->positions && slot->colours == now->colours
                      && slot->batch == now->batch && slot->placed == now->placed && slot->textured == now->textured
                      && slot->backdrop == now->backdrop && slot->tints_merged == now->tints_merged
                      && memcmp(&slot->model, &now->model, sizeof now->model) == 0;
    if (!rec->sizing) {
        *slot = *now;
    }
    return !same;
}

/* A posed mesh's colours are its own when lit as it was posed: no pack holds them. */
static bool
lit_by_pose(const r3d_lit_mesh_t* posed) {
    asset_location_t at;
    return posed->colors != NULL && !asset_store_locate(posed->colors, &at);
}

static void
record_pose(int index, const r3d_lit_mesh_t* posed, noted_skin_t* skin, bool keyframe) {
    if (!keyframe && !skin->fresh) {
        return;
    }
    const bool lit = lit_by_pose(posed);
    const frame_record_pose_t pose = {(uint16_t)index, skin->joints, lit ? (uint16_t)posed->vertex_count : 0U,
                                      where(skin->skin_vertices)};
    const size_t colours = (size_t)pose.lit * sizeof posed->colors[0];
    head(FRAME_RECORD_POSE, sizeof pose + ((size_t)skin->joints * sizeof(mat4f_t)) + colours);
    put(&pose, sizeof pose);
    put(skin->palette, (size_t)skin->joints * sizeof(mat4f_t));
    if (lit) {
        put(posed->colors, colours);
    }
}

static void
record_built(int index, const r3d_lit_mesh_t* drawn, noted_built_t* b, bool keyframe) {
    if (!keyframe && !b->fresh) {
        return;
    }
    const uint32_t curves = record_curves(drawn);
    const uint32_t texturing = record_texturing(drawn);
    const r3d_mesh_source_t* s = &b->source;
    const size_t positions = (size_t)s->vertex_count * sizeof s->positions[0];
    const size_t colours = (size_t)s->vertex_count * sizeof s->colors[0];
    const size_t triangles = (size_t)s->triangle_count * sizeof s->triangles[0];
    const size_t uvs = s->uvs != NULL ? (size_t)s->vertex_count * sizeof s->uvs[0] : 0;
    const frame_record_dynmesh_t mesh = {.index = (uint16_t)index,
                                         .fitted = b->fitted,
                                         .double_sided = s->double_sided,
                                         .position_scale = b->position_scale,
                                         .vertices = (uint32_t)s->vertex_count,
                                         .triangles = (uint32_t)s->triangle_count,
                                         .textured = s->uvs != NULL,
                                         .curves = curves,
                                         .texturing = texturing};
    head(FRAME_RECORD_DYNMESH, sizeof mesh + positions + colours + triangles + uvs);
    put(&mesh, sizeof mesh);
    put(s->positions, positions);
    put(s->colors, colours);
    put(s->triangles, triangles);
    if (uvs > 0) {
        put(s->uvs, uvs);
    }
}

/* After a frame: every instance drawing a fresh mesh has carried it. */
static void
clear_fresh(void) {
    notes_t* table = notes;
    for (int i = 0; table != NULL && i < FRAME_RECORD_NOTED_SKINS_MAX; i++) {
        table->skins[i].fresh = false;
    }
    for (int i = 0; table != NULL && i < FRAME_RECORD_NOTED_BUILT_MAX; i++) {
        table->built[i].fresh = false;
    }
}

/* A MESH record: where instance `index`'s mesh, colours and batch come from, and its place, as `now` says. */
static void
record_mesh_place(int index, const recorded_slot_t* now, const r3d_batch_t* batch, frame_record_kind_t kind,
                  const void* positions) {
    const r3d_lit_mesh_t* mesh = now->mesh;
    frame_record_mesh_t m = {.index = (uint16_t)index,
                             .kind = (uint8_t)kind,
                             .placed = now->placed,
                             .faces = mesh->face_colors != NULL,
                             .textured = now->textured,
                             .backdrop = now->backdrop,
                             .tints_merged = now->tints_merged};
    m.positions = where(positions);
    m.colours = where(now->colours);
    m.batch = where(batch != NULL ? (const void*)batch->places : NULL);
    memcpy(m.model, &now->model, sizeof m.model);
    record(FRAME_RECORD_MESH, &m, sizeof m);
}

static frame_record_kind_t
mesh_kind(bool batched, bool skinned, bool built_here) {
    if (batched) {
        return FRAME_RECORD_BATCH;
    }
    if (skinned) {
        return FRAME_RECORD_SKINNED;
    }
    return built_here ? FRAME_RECORD_BUILT : FRAME_RECORD_STATIC;
}

static void
record_mesh(int index, const r3d_instance_t* instance, const r3d_batch_t* batch, bool keyframe) {
    const r3d_lit_mesh_t* mesh = instance->mesh;
    noted_skin_t* skin = skin_of(mesh);
    noted_built_t* b = skin == NULL ? built_of(mesh) : NULL;
    const recorded_slot_t now = slot_of(instance, batch);
    if (moved(index, &now) || keyframe) {
        record_mesh_place(index, &now, batch, mesh_kind(batch != NULL, skin != NULL, b != NULL),
                          skin != NULL ? skin->bind_positions : (const void*)mesh->positions);
    }
    if (skin != NULL) {
        record_pose(index, mesh, skin, keyframe);
    } else if (b != NULL) {
        record_built(index, mesh, b, keyframe);
    }
}

/* On a keyframe each tunable off its initial value, else each that changed:
 * a reader starts from the same build's initial values. */
static void
record_tunables(bool keyframe) {
#if TUNE_ENABLED
    int i = 0;
    for (const tune_entry_t* e = tune_shared()->first; e != NULL && i < rec->tunables; e = e->next, i++) {
        const int32_t value = rec->tune_now[i];
        if (keyframe ? value != e->initial : value != rec->tuned[i]) {
            frame_record_tune_t t = {.value = value};
            const size_t length = strlen(e->name);
            memcpy(t.name, e->name, length < sizeof t.name ? length : sizeof t.name);
            record(FRAME_RECORD_TUNE, &t, sizeof t);
        }
        if (!rec->sizing) {
            rec->tuned[i] = value;
        }
    }
#else
    (void)keyframe;
#endif
}

/* The console's task sets tunables: a value read once is the same in both walks. */
static void
read_tunables(void) {
#if TUNE_ENABLED
    int i = 0;
    for (const tune_entry_t* e = tune_shared()->first; e != NULL && i < rec->tunables; e = e->next, i++) {
        rec->tune_now[i] = *e->value;
    }
#endif
}

static int
count_tunables(void) {
#if TUNE_ENABLED
    return tune_count(tune_shared());
#else
    return 0;
#endif
}

static void
record_header(void) {
    frame_record_header_t h = {FRAME_RECORD_VERSION, GFX_WIDTH, GFX_HEIGHT, (uint16_t)rec->keyframe_every, {0}};
#ifdef ESP_PLATFORM
    (void)strncpy(h.build_id, build_id(), sizeof h.build_id - 1);
#else
    (void)strncpy(h.build_id, "host", sizeof h.build_id - 1);
#endif
    record(FRAME_RECORD_HEADER, &h, sizeof h);
}

bool
frame_record_start(const frame_record_out_t* out, uint32_t keyframe_every) {
    if (rec != NULL) {
        return false;
    }
    rec = memory_alloc(sizeof *rec, MEMORY_PSRAM);
    if (rec == NULL) {
        return false;
    }
    *rec = (recording_t){.out = *out, .keyframe_every = keyframe_every > 0 ? keyframe_every : 1, .keyframe_next = true};
    rec->stage = out->slice > 0 ? memory_alloc(out->slice, MEMORY_PSRAM) : NULL;
    rec->slots = memory_alloc(RECORDED_SLOTS_MAX * sizeof *rec->slots, MEMORY_PSRAM);
    rec->tunables = count_tunables();
    /* The last recorded values, then this frame's. */
    rec->tuned = memory_alloc(2 * ((size_t)rec->tunables + 1) * sizeof *rec->tuned, MEMORY_PSRAM);
    if (rec->stage == NULL || rec->slots == NULL || rec->tuned == NULL) {
        frame_record_stop();
        return false;
    }
    rec->tune_now = rec->tuned + rec->tunables + 1;
    rec->mounts_seen = asset_store_mount_epoch();
    record_header();
    flush();
    if (rec->lost) {
        frame_record_stop();
        return false;
    }
    return true;
}

void
frame_record_stop(void) {
    if (rec == NULL) {
        return;
    }
    if (rec->checked && !rec->counts.abandoned) {
        /* The last keyframe's hash has no frame after it to ride in. */
        record(FRAME_RECORD_CHECK, &rec->check, sizeof rec->check);
        flush();
    }
    memory_free(rec->lod_state);
    memory_free(rec->contacts.bytes);
    memory_free(rec->tuned);
    memory_free(rec->stage);
    memory_free(rec->slots);
    memory_free(rec);
    rec = NULL;
}

bool
frame_record_active(void) {
    return rec != NULL;
}

frame_record_counts_t
frame_record_counts(void) {
    return rec != NULL ? rec->counts : (frame_record_counts_t){0};
}

/* The frame's own records: FRAME, VIEW, CHOICE, a pending CHECK, the tunables. */
static void
record_frame_head(const frame_record_context_t* context, const raster_t* raster, uint32_t dt_ms, bool keyframe,
                  uint32_t bytes) {
    const bool generated = context->frame->generated;
    const frame_record_frame_t frame = {
        .index = rec->index,
        .dt_ms = dt_ms,
        .flags = (uint8_t)((keyframe ? FRAME_RECORD_KEYFRAME : 0U) | (rec->after_drop ? FRAME_RECORD_AFTER_DROP : 0U)
                           | (generated ? FRAME_RECORD_GENERATED : 0U)),
        .instances = generated ? 0U : (uint16_t)raster->instance_count,
        .batches = generated ? 0U : (uint16_t)raster->batch_count,
        .bytes = bytes,
    };
    record(FRAME_RECORD_FRAME, &frame, sizeof frame);
    record(FRAME_RECORD_VIEW, context->view, sizeof *context->view);
    const frame_record_choice_t choice = {(int16_t)context->frame->step,   generated,
                                          (uint8_t)context->scale_percent, raster->clear,
                                          (uint16_t)context->frame->width, (uint16_t)context->frame->height};
    record(FRAME_RECORD_CHOICE, &choice, sizeof choice);
    if (rec->checked) {
        record(FRAME_RECORD_CHECK, &rec->check, sizeof rec->check);
    }
    const render_settings_t* settings = context->settings;
    if (keyframe || !render_settings_equal(settings, &rec->settings)) {
        record(FRAME_RECORD_SETTINGS, rec->settings_body, frame_record_settings_write(settings, rec->settings_body));
        if (!rec->sizing) {
            rec->settings = *settings;
        }
    }
    record_tunables(keyframe);
}

static void
record_meshes(const raster_t* raster, bool keyframe) {
    for (int i = 0; i < raster->instance_count; i++) {
        record_mesh(i, &raster->instances[i], NULL, keyframe);
    }
    for (int i = 0; i < raster->batch_count; i++) {
        record_mesh(raster->instance_count + i, &raster->batches[i].instance, raster->batches[i].batch, keyframe);
    }
}

/* After the sink took the frame or not: what the next frame owes. */
static void
settle(bool taken, bool keyframe_due, bool keyframe) {
    if (taken) {
        rec->counts.frames++;
    } else {
        rec->counts.dropped++;
    }
    rec->checked = rec->checked && !taken;
    rec->keyframe_next = !taken || (keyframe_due && !keyframe);
    rec->after_drop = !taken;
    rec->check_due = taken && keyframe;
}

/* `count` words of `from` at `out`, zeros when `from` is NULL. */
static void
put_words(uint8_t* out, const uint32_t* from, size_t count) {
    if (from != NULL) {
        memcpy(out, from, count * sizeof(*from));
    } else {
        memset(out, 0, count * sizeof(uint32_t));
    }
}

static size_t
snapshot_lod_mesh(uint8_t* out, const r3d_instance_t* instance, const r3d_batch_t* batch) {
    const r3d_lit_mesh_t* mesh = instance->mesh;
    const bool skinned = batch == NULL && skin_of(mesh) != NULL;
    const bool built = batch == NULL && !skinned && built_of(mesh) != NULL;
    const size_t each = frame_record_lod_words(mesh_kind(batch != NULL, skinned, built), mesh);
    const size_t copies = batch != NULL ? batch->copy_count : 1;
    const size_t coarse_words = each * copies;
    const size_t far_words = batch != NULL ? r3d_batch_far_words(batch) : 0U;
    const uint32_t words = (uint32_t)(coarse_words + far_words);
    if (out != NULL) {
        memcpy(out, &words, sizeof words);
        out += sizeof words;
        put_words(out, batch != NULL ? batch->lod_coarse : instance->lod_coarse, coarse_words);
        put_words(out + (coarse_words * sizeof(uint32_t)), far_words > 0 ? batch->rungs : NULL, far_words);
    }
    return sizeof words + ((size_t)words * sizeof(uint32_t));
}

static size_t
snapshot_lod_meshes(uint8_t* out, const raster_t* raster, const r3d_instance_t* instances, int count) {
    size_t bytes = 0;
    for (int i = 0; i < count + raster->batch_count; i++) {
        const r3d_batch_t* batch = i < count ? NULL : raster->batches[i - count].batch;
        const r3d_instance_t* instance = i < count ? &instances[i] : &raster->batches[i - count].instance;
        bytes += snapshot_lod_mesh(out != NULL ? out + bytes : NULL, instance, batch);
    }
    return bytes;
}

static bool
reserve_lod_state(size_t bytes) {
    rec->lod_size = 0;
    if (bytes > rec->lod_capacity) {
        memory_free(rec->lod_state);
        rec->lod_state = memory_alloc(bytes, MEMORY_PSRAM);
        rec->lod_capacity = rec->lod_state != NULL ? bytes : 0;
    }
    return rec->lod_state != NULL;
}

static bool
keyframe_due(void) {
    return rec->keyframe_next || (rec->index % rec->keyframe_every == 0);
}

bool
frame_record_keyframe_due(void) {
    return rec != NULL && keyframe_due();
}

static void
snapshot_lod_state(const frame_record_context_t* context, const raster_t* raster) {
    frame_record_lodstate_t state = {.pick_round = raster->pick_round};
    memcpy(&state.steer, context->steer, sizeof state.steer);
    memcpy(rec->lod_state, &state, sizeof state);
}

void
frame_record_before_draw(const frame_record_context_t* context, const raster_t* raster, const r3d_instance_t* instances,
                         int count) {
    if (rec == NULL || !keyframe_due()) {
        return;
    }
    const size_t header_bytes = sizeof(frame_record_lodstate_t);
    const size_t bytes = header_bytes + snapshot_lod_meshes(NULL, raster, instances, count);
    if (!reserve_lod_state(bytes)) {
        return;
    }
    snapshot_lod_state(context, raster);
    rec->lod_size = header_bytes + snapshot_lod_meshes(rec->lod_state + header_bytes, raster, instances, count);
}

static void
record_lod_state(void) {
    if (rec->lod_size == 0) {
        ESP_LOGE("frame_record", "keyframe has no pre-draw LOD state");
        rec->overflowed = true;
        return;
    }
    record(FRAME_RECORD_LODSTATE, rec->lod_state, rec->lod_size);
    if (!rec->sizing) {
        rec->lod_size = 0;
    }
}

/* The frame's records, `bytes` the count its FRAME record carries. */
static void
record_composed(const frame_record_context_t* context, const raster_t* raster, uint32_t dt_ms, bool keyframe,
                uint32_t bytes) {
    record_frame_head(context, raster, dt_ms, keyframe, bytes);
    if (!context->frame->generated) {
        record_meshes(raster, keyframe);
        if (keyframe) {
            record_lod_state();
        }
        put(rec->contacts.bytes, rec->contacts.size);
    }
}

/* What a walk of the frame changes that a later record in the same frame
 * reads: the sizing walk's changes are put back before the sending walk.
 * `sent` entries past `sent_count` stay, and the sending walk writes them
 * the same. */
typedef struct {
    uint32_t packs_named;
    int sent_count;
    frame_record_counts_t counts;
} walk_state_t;

/* Sized, then sent in slices unless it drops: a frame between keyframes
 * drops whole when it does not fit, and a keyframe goes anyway, waiting for
 * room. Whether it was taken. */
static bool
record_sized(const frame_record_context_t* context, const raster_t* raster, uint32_t dt_ms, bool keyframe) {
    const walk_state_t before = {rec->packs_named, rec->sent_count, rec->counts};
    rec->sizing = true;
    rec->sized = 0;
    record_composed(context, raster, dt_ms, keyframe, 0);
    rec->sizing = false;
    rec->packs_named = before.packs_named;
    rec->sent_count = before.sent_count;
    rec->counts = before.counts;
    if (rec->overflowed || !(keyframe || rec->out.fits(rec->out.sink, rec->sized))) {
        return false;
    }
    /* The FRAME record leads the bytes: its count of what follows it. */
    const size_t frame_end = sizeof(frame_record_head_t) + sizeof(frame_record_frame_t);
    rec->sent_bytes = 0;
    record_composed(context, raster, dt_ms, keyframe, (uint32_t)(rec->sized - frame_end));
    flush();
    if (!rec->lost && rec->sent_bytes != rec->sized) {
        /* A record read something that changed between the walks. */
        ESP_LOGE("frame_record", "frame sized %u bytes, sent %u", (unsigned)rec->sized, (unsigned)rec->sent_bytes);
        rec->lost = true;
    }
    rec->counts.abandoned = rec->lost;
    if (rec->lost && rec->out.abandon != NULL) {
        rec->out.abandon(rec->out.sink);
    }
    return !rec->lost;
}

void
frame_record_frame(const frame_record_context_t* context, const raster_t* raster, uint32_t dt_ms) {
    if (rec == NULL || rec->counts.abandoned) {
        return;
    }
    if (context->frame->generated && (rec->after_drop || rec->counts.frames == 0)) {
        rec->index++;
        settle(false, true, false);
        return;
    }
    FRAME_COST_BEGIN(recorded_from);
    const bool generated = context->frame->generated;
    const bool due = keyframe_due();
    /* A generated frame draws no meshes, so it cannot be a keyframe: the next drawn frame is. */
    const bool keyframe = due && !generated;
    rec->overflowed = rec->contacts_lost;
    /* A pack mounted or unmounted since the last frame may hold a recorded
     * address now, or the same address in another pack (a scene switch frees
     * a slot and mounts the next scene there): every mesh and pack is
     * recorded again, as at a keyframe. */
    const uint32_t mounts = asset_store_mount_epoch();
    if (mounts != rec->mounts_seen) {
        rec->mounts_seen = mounts;
        memset(rec->slots, 0, RECORDED_SLOTS_MAX * sizeof *rec->slots);
        rec->packs_named = 0;
    }
    if (keyframe) {
        rec->packs_named = 0;
        rec->sent_count = 0;
    }
    read_tunables();
    const bool taken = record_sized(context, raster, dt_ms, keyframe);
    rec->contacts.size = 0;
    rec->contacts_lost = false;
    rec->index++;
    if (!generated) {
        clear_fresh(); /* a generated frame carried no pose or build: the next drawn one does */
    }
    settle(taken, due, keyframe);
    FRAME_COST_END(recorded_from, FRAME_RECORD_STAGE_NAME);
}

void
frame_record_note_contacts(const contact_blob_t* blobs, int count) {
    if (rec == NULL || count <= 0) {
        return;
    }
    size_t length = sizeof(uint16_t);
    for (int i = 0; i < count; i++) {
        length += sizeof(frame_record_blob_t) + (blobs[i].mask != NULL ? CONTACT_MASK_BYTES : 0U);
    }
    record_buffer_t* c = &rec->contacts;
    const uint16_t blob_count = (uint16_t)count;
    bool kept = buffer_head(c, FRAME_RECORD_CONTACT, length) && buffer_put(c, &blob_count, sizeof blob_count);
    for (int i = 0; i < count && kept; i++) {
        const contact_blob_t* b = &blobs[i];
        const frame_record_blob_t row = {{b->centre.x, b->centre.y, b->centre.z},
                                         {b->u.x, b->u.y, b->u.z},
                                         {b->v.x, b->v.y, b->v.z},
                                         b->strength,
                                         b->mask != NULL};
        kept = buffer_put(c, &row, sizeof row)
               && (b->mask == NULL || buffer_put(c, b->mask->coverage, CONTACT_MASK_BYTES));
    }
    rec->contacts_lost |= !kept;
}

void
frame_record_note_shown(const uint16_t* pixels, int width, int height) {
    if (rec == NULL || !rec->check_due || pixels == NULL) {
        return;
    }
    rec->check_due = false;
    rec->check = (frame_record_check_t){rec->index - 1U, (uint16_t)width, (uint16_t)height,
                                        crc32_update(0, pixels, (size_t)width * (size_t)height * sizeof *pixels)};
    rec->checked = true;
}

#endif
