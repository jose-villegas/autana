/*
 * asset_store_file: the asset store's host backend, one file per pack in
 * the folder asset_store.h names.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "asset/asset_file.h"
#include "asset/asset_store.h"
#include "asset/asset_store_backend.h"

#define PATH_BYTES 1024

#if defined(autana_render_EXPORTS)
static char folder[PATH_BYTES];

bool
asset_store_set_folder(const char* path) {
    if (path == NULL || !*path || strlen(path) >= sizeof folder) {
        return false;
    }
    memcpy(folder, path, strlen(path) + 1);
    return true;
}
#endif

static const char*
pack_dir(void) {
#if defined(autana_render_EXPORTS)
    if (*folder) {
        return folder;
    }
#endif
    const char* dir = getenv(ASSET_STORE_DIR_ENV);
#ifdef ASSET_DIR_DEFAULT_PATH
    dir = dir != NULL ? dir : ASSET_DIR_DEFAULT_PATH;
#endif
    return dir;
}

asset_status_t
asset_store_backend_mount(const char* name, asset_pack_t* pack, uintptr_t* mapping) {
    const char* dir = pack_dir();
    char path[PATH_BYTES];
    if (dir == NULL || snprintf(path, sizeof path, "%s/%s.apak", dir, name) >= (int)sizeof path) {
        return ASSET_ERR_NO_PACK;
    }
    void* buffer = NULL;
    const asset_status_t status = asset_file_read(path, pack, &buffer);
    *mapping = (uintptr_t)buffer;
    return status;
}

void
asset_store_backend_unmount(uintptr_t mapping) {
    asset_file_release((void*)mapping);
}

void
asset_store_backend_report(const char* name, asset_status_t status) {
    const char* dir = pack_dir();
    (void)fprintf(stderr, "asset pack %s/%s.apak: %s (" ASSET_STORE_DIR_ENV " names the folder build_pack.py wrote)\n",
                  dir == NULL ? "(unset)" : dir, name, asset_status_text(status));
}
