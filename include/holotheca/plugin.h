#ifndef HOLOTHECA_PLUGIN_H
#define HOLOTHECA_PLUGIN_H

/*
 * Holotheca plugin ABI v1.
 *
 * This header is the contract. Plugins are shared libraries exporting the
 * symbols below; the host loads them with holotheca-platform and calls them
 * through this ABI. No Rust/Zig/C++ types cross the boundary.
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HOLOTHECA_PLUGIN_ABI 1u

/* Error codes. Domain errors (not_found/unsupported) are normal returns. */
enum {
    HOLO_OK = 0,
    HOLO_INVALID = 1,
    HOLO_NOT_FOUND = 2,
    HOLO_UNSUPPORTED = 3,
    HOLO_INTERNAL = 4
};

typedef struct HoloError {
    int32_t code;
    const char *message; /* static string owned by the plugin */
} HoloError;

/*
 * Host services handed to a plugin at query time.
 *
 * Memory: buffers returned by `alloc` are freed by the host. A plugin must
 * never free host memory with its own allocator, and the host never frees
 * plugin memory except through the response contract below.
 */
typedef struct HoloHostApi {
    void *ctx;

    void *(*alloc)(void *ctx, size_t len);
    void (*free)(void *ctx, void *ptr);

    /*
     * Read a file relative to the current unit root. `data` is allocated with
     * `alloc`; the caller frees it with `free`. The host rejects paths that
     * escape the unit root.
     */
    int32_t (*read_file)(void *ctx, const char *rel_path, uint8_t **data,
                         size_t *len);
} HoloHostApi;

/* Exported by every plugin. */
uint32_t holotheca_plugin_abi_version(void);

/* Exported by every plugin: static JSON manifest (UTF-8, NUL-terminated). */
const char *holotheca_plugin_describe(void);

/*
 * Exported by every plugin.
 *
 * `request` is a NUL-terminated UTF-8 JSON object.
 * On HOLO_OK the plugin writes a NUL-terminated UTF-8 JSON response allocated
 * with host->alloc into *response; the host frees it with host->free.
 */
int32_t holotheca_plugin_query(const HoloHostApi *host, const char *request,
                               char **response, HoloError *error);

#ifdef __cplusplus
}
#endif

#endif /* HOLOTHECA_PLUGIN_H */
