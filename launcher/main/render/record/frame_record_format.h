/*
 * frame_record_format: the bytes of a frame record stream, written by
 * frame_record.c and read by launcher/tools/device/framerec.py. Every record
 * is a frame_record_head_t, then `length` bytes, little-endian, so a reader
 * skips a type it does not know. A stream opens with HEADER; each frame opens
 * with FRAME and holds its records until the next FRAME. A keyframe holds
 * everything a redraw needs; the frames after it hold what changed.
 *
 * Packs are named once each, by PACK, and a mesh then names its pack by slot
 * and its entry by index: the reader loads the same pack bytes, which the
 * PACK's crc32 proves. Floats are the engine's own, matrices whole.
 *
 * What an app adds to a built mesh, its curves and its texturing, goes as a
 * CURVES or TEXTURING record named by an id, the crc32 of its bytes. A
 * DYNMESH names them by id. Each goes before the first DYNMESH naming it
 * since the last keyframe, so a keyframe still holds everything a redraw needs.
 */
#pragma once

#include <stdint.h>

#include "render/lod/r3d_lod.h"
#include "render/settings/render_settings.h"
#include "render/texture/r3d_texture.h"

#define FRAME_RECORD_VERSION        8
#define FRAME_RECORD_BUILD_ID_BYTES 32
#define FRAME_RECORD_PACK_NAME      32
#define FRAME_RECORD_MATRIX         16 /* floats of a mat4f_t */
#define FRAME_RECORD_TUNE_NAME      32 /* core/tune.h's TUNE_NAME_MAX, NUL-padded, unterminated at 32 */
/* A pack slot or entry with nothing behind it: memory the app made. */
#define FRAME_RECORD_NO_PACK        0xFFU
#define FRAME_RECORD_NO_ENTRY       0xFFFFFFFFU

#define FRAME_RECORD_KEYFRAME       1U /* FRAME flag: everything a redraw needs follows */
#define FRAME_RECORD_AFTER_DROP     2U /* FRAME flag: frames before this one were dropped */
#define FRAME_RECORD_GENERATED      4U /* FRAME flag: warped from the last drawn frame, no MESH */

typedef enum {
    FRAME_RECORD_HEADER = 1,
    FRAME_RECORD_PACK = 2,
    FRAME_RECORD_FRAME = 3,
    FRAME_RECORD_VIEW = 4, /* the frame's render_view_t, as the engine holds it */
    FRAME_RECORD_CHOICE = 5,
    FRAME_RECORD_MESH = 6,
    FRAME_RECORD_POSE = 7,       /* frame_record_pose_t, then float[16] per joint, then u8[3] per lit vertex */
    FRAME_RECORD_DYNMESH = 8,    /* frame_record_dynmesh_t, then float[3] and u8[3] per vertex, u16[3] per triangle,
                               * then a textured mesh's i16[2] UV per vertex */
    FRAME_RECORD_TUNE = 9,       /* a tunable's value: on a keyframe each off its initial, else each that changed */
    FRAME_RECORD_CHECK = 10,     /* the crc32 of a keyframe's composed picture, in a later frame's records */
    FRAME_RECORD_SETTINGS = 11,  /* the context's render_settings_t by field name: each keyframe and change */
    FRAME_RECORD_LODSTATE = 12,  /* pre-draw pick phase and steering, then coarse word counts and words */
    FRAME_RECORD_CURVES = 13,    /* frame_record_curves_t, then the curve rows and their knots, as an LCRV holds them */
    FRAME_RECORD_TEXTURING = 14, /* frame_record_texturing_t, then each material, cluster charts, shifts and codes */
    FRAME_RECORD_CONTACT = 15,   /* one contact_blobs_draw(): u16 count, then a frame_record_blob_t and mask each */
} frame_record_type_t;

/* Where a drawn mesh came from. */
typedef enum {
    FRAME_RECORD_STATIC = 0,  /* a pack mesh as it is */
    FRAME_RECORD_BATCH = 1,   /* a pack mesh's copies, placed by a pack batch */
    FRAME_RECORD_SKINNED = 2, /* a pack mesh posed by the POSE of the same index */
    FRAME_RECORD_BUILT = 3,   /* built at run time from the DYNMESH of the same index */
} frame_record_kind_t;

static inline size_t
frame_record_lod_words(frame_record_kind_t kind, const r3d_lit_mesh_t* mesh) {
    return kind == FRAME_RECORD_BATCH ? R3D_LOD_STATE_WORDS(mesh->lod_group_count) : r3d_lod_instance_words(mesh);
}

typedef struct __attribute__((packed)) {
    uint16_t type;
    uint32_t length;
} frame_record_head_t;

typedef struct __attribute__((packed)) {
    uint16_t version, panel_width, panel_height, keyframe_every;
    char build_id[FRAME_RECORD_BUILD_ID_BYTES];
} frame_record_header_t;

typedef struct __attribute__((packed)) {
    uint8_t slot;
    uint32_t crc32;
    char name[FRAME_RECORD_PACK_NAME];
} frame_record_pack_t;

typedef struct __attribute__((packed)) {
    uint32_t index, dt_ms;
    uint8_t flags;
    uint16_t instances, batches;
    uint32_t bytes; /* the frame's records after this one: a reader knows a frame is whole */
} frame_record_frame_t;

typedef struct __attribute__((packed)) {
    int16_t step;
    uint8_t generated, scale_percent;
    uint16_t clear;
    uint16_t width, height; /* the size the frame drew at, before the upscale */
} frame_record_choice_t;

/* A place in a pack entry: FRAME_RECORD_NO_PACK and FRAME_RECORD_NO_ENTRY for none. */
typedef struct __attribute__((packed)) {
    uint8_t pack;
    uint32_t entry;
    uint32_t offset; /* bytes into the entry */
} frame_record_where_t;

/* Instances first, then batches, each numbered from 0 in that order. `faces`
 * is 1 when `colours` holds one RGB565 per triangle, 0 for RGB888 per vertex.
 * `textured` is one of frame_record_textured_t; `backdrop` is the instance's flag.
 * `tints_merged` is the limit its texture tints were merged up to
 * (r3d_texture_tints_t.merged), FLT_MAX for a mesh drawn without any. */
typedef enum {
    FRAME_RECORD_TEXTURED_NONE = 0,
    FRAME_RECORD_TEXTURED_ALL = 1,
    FRAME_RECORD_TEXTURED_ALWAYS = 2, /* only the materials that always draw */
} frame_record_textured_t;

typedef struct __attribute__((packed)) {
    uint16_t index;
    uint8_t kind, placed, faces, textured, backdrop;
    frame_record_where_t positions, colours, batch;
    float model[FRAME_RECORD_MATRIX];
    float tints_merged;
} frame_record_mesh_t;

#define FRAME_RECORD_MESH_BYTES 102 /* MESH content, as Frame-Record-Format.md draws it */
_Static_assert(sizeof(frame_record_mesh_t) == FRAME_RECORD_MESH_BYTES, "MESH layout moved");

/* `skin` is the skin asset that posed it. `lit` is the posed mesh's vertex
 * count when its colours are its own, lit as it was posed, and 0 when they
 * are the pack's. */
typedef struct __attribute__((packed)) {
    uint16_t index, joints, lit;
    frame_record_where_t skin;
} frame_record_pose_t;

typedef struct __attribute__((packed)) {
    uint16_t index;
    uint8_t fitted, double_sided;
    int32_t position_scale;
    uint32_t vertices, triangles;
    uint8_t textured;   /* its UVs follow the triangles, in LUVS's form */
    uint32_t curves;    /* the CURVES id of the curves the app attached, or 0 */
    uint32_t texturing; /* the TEXTURING id of the texturing the app attached, or 0 */
} frame_record_dynmesh_t;

#define FRAME_RECORD_DYNMESH_BYTES 25 /* DYNMESH content head, as Frame-Record-Format.md draws it */
_Static_assert(sizeof(frame_record_dynmesh_t) == FRAME_RECORD_DYNMESH_BYTES, "DYNMESH layout moved");

/* The rows follow, then the knots, as r3d_curve_set_at() reads them; `runs`
 * when the mesh has each run's box, which the reader computes again. */
typedef struct __attribute__((packed)) {
    uint32_t id;
    uint16_t curves;
    uint32_t knots;
    uint8_t runs;
} frame_record_curves_t;

#define FRAME_RECORD_CURVES_BYTES 11
_Static_assert(sizeof(frame_record_curves_t) == FRAME_RECORD_CURVES_BYTES, "CURVES layout moved");

/* `materials` frame_record_material_t follow, each with its levels' texels,
 * then u8[R3D_TEXTURE_CHARTS] and i32 for each of `cluster_rows` clusters,
 * then `code_bytes` of triangle codes. The four counts are the texturing's
 * own; its UVs are the ones the mesh's build copied. */
typedef struct __attribute__((packed)) {
    uint32_t id;
    uint32_t vertices, clusters, triangles, uvs;
    uint32_t cluster_rows, code_bytes;
    uint8_t materials;
} frame_record_texturing_t;

#define FRAME_RECORD_TEXTURING_BYTES 29
_Static_assert(sizeof(frame_record_texturing_t) == FRAME_RECORD_TEXTURING_BYTES, "TEXTURING layout moved");

typedef struct __attribute__((packed)) {
    uint8_t format, size_log2, levels;
    uint8_t always; /* 1 when it never draws plain, else 0 */
    uint16_t colormap[R3D_TEXTURE_LIGHT_LEVELS][R3D_TEXTURE_COLOURS];
} frame_record_material_t;

#define FRAME_RECORD_MATERIAL_BYTES 1028
_Static_assert(sizeof(frame_record_material_t) == FRAME_RECORD_MATERIAL_BYTES, "material layout moved");

/* A contact footprint; CONTACT_MASK_BYTES of coverage follow when `masked`. */
typedef struct __attribute__((packed)) {
    float centre[3], u[3], v[3];
    float strength;
    uint8_t masked;
} frame_record_blob_t;

#define FRAME_RECORD_BLOB_BYTES 41
_Static_assert(sizeof(frame_record_blob_t) == FRAME_RECORD_BLOB_BYTES, "CONTACT blob layout moved");

typedef struct __attribute__((packed)) {
    char name[FRAME_RECORD_TUNE_NAME];
    int32_t value;
} frame_record_tune_t;

/* A SETTINGS body is one entry per RENDER_SETTINGS_FIELDS field: u8 name
 * length, the name (lod.far), u8 value size, then the value: a bool as u8, an
 * int as i32, a float as f32. A reader skips a name it does not know and
 * gives a field no entry names its default. */
#define FRAME_RECORD_SETTINGS_WIRE_bool           uint8_t
#define FRAME_RECORD_SETTINGS_WIRE_int            int32_t
#define FRAME_RECORD_SETTINGS_WIRE_float          float
/* Whether a value read off the wire is one the writer could have written. */
#define FRAME_RECORD_SETTINGS_WIRE_OK_bool(wire)  ((wire) <= 1U)
#define FRAME_RECORD_SETTINGS_WIRE_OK_int(wire)   true
#define FRAME_RECORD_SETTINGS_WIRE_OK_float(wire) true
#define FRAME_RECORD_SETTINGS_ENTRY_LENGTH(field, type, valid)                                                         \
    +(2U + sizeof(#field) - 1U + sizeof(FRAME_RECORD_SETTINGS_WIRE_##type))
#define FRAME_RECORD_SETTINGS_LENGTH (0U RENDER_SETTINGS_FIELDS(FRAME_RECORD_SETTINGS_ENTRY_LENGTH))

/* The picture composed after frame `index` was drawn: the half picture or
 * the framebuffer, whichever the compose wrote, rows top to bottom. */
typedef struct __attribute__((packed)) {
    uint32_t index;
    uint16_t width, height;
    uint32_t crc32;
} frame_record_check_t;

/* Each mesh in FRAME order follows with u32 word_count, then that many u32 words. */
typedef struct __attribute__((packed)) {
    uint32_t pick_round;
    r3d_lod_steer_t steer;
} frame_record_lodstate_t;
