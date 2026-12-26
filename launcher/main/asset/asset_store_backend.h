/*
 * asset_store_backend: where a pack's bytes come from, for the counted
 * mounts in asset_store.c. One backend is linked: asset_store_flash.c on the
 * device, asset_store_file.c on a host. Not for callers of the store.
 */
#pragma once

#include <stdint.h>

#include "asset/asset_directory.h"
#include "asset/asset_pack.h"

#if defined(autana_render_EXPORTS)
bool asset_store_set_folder(const char* path);
#endif

/* Only the flash backend defines this; the borrowed directory lives with the store. */
asset_status_t asset_store_backend_directory(const asset_directory_t** opened);

/* Maps or reads unchecked pack `name` into `pack`. On success `mapping`
 * is what asset_store_backend_unmount() takes back; on failure nothing is
 * held. Logs nothing. */
asset_status_t asset_store_backend_mount(const char* name, asset_pack_t* pack, uintptr_t* mapping);

void asset_store_backend_unmount(uintptr_t mapping);

/* The one log line for a mount of `name` that failed with `status`. */
void asset_store_backend_report(const char* name, asset_status_t status);
