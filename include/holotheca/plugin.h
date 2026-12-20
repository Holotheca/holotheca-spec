#ifndef HOLOTHECA_PLUGIN_H
#define HOLOTHECA_PLUGIN_H

/*
 * Holotheca plugin ABI v4.
 *
 * This header is the contract. Plugins are shared libraries exporting the
 * symbols below; the host loads them with holotheca-platform and calls them
 * through this ABI. No Rust/Zig/C++ types cross the boundary.
 *
 * Two planes, deliberately different:
 *   - control plane: JSON (manifest via describe, plugins.lock, schemas);
 *   - data plane: `holotheca_plugin_call` with an op id and raw byte buffers.
 *     No JSON on the call path: the host never parses a payload, so there is
 *     no escaping and no serializer to get wrong. Per-op layouts live in
 *     holotheca-spec/docs/ops-v1.md and docs/search-v2.md.
 *
 * ABI 4 adds two things (ADR-0016, docs/abi-v4.md):
 *   1. `file_size` on HoloHostApi: the logical (decompressed) length of a
 *      file, so a plugin never has to probe with read_at;
 *   2. chunked results: `HoloCall.cursor` in, `HoloResult.cursor/flags/
 *      reserved` out, with HOLO_RESULT_MORE meaning "more after this block".
 *
 * Both structs grew, so plugins and hosts must both be rebuilt; an ABI 3
 * plugin is rejected by an ABI 4 host and vice versa.
 *
 * Execution tiers are NOT part of this ABI: a host may run a plugin in-process
 * (trusted, no isolation, a crash takes the host down) or in a worker process
 * (untrusted, crash/timeout contained). The same plugin binary and the same
 * symbols serve both; the worker supplies its own HoloHostApi whose callbacks
 * are implemented locally. See ADR-0011.
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HOLOTHECA_PLUGIN_ABI 4u

/* Error codes. Domain errors (not_found/unsupported) are normal returns. */
enum {
    HOLO_OK = 0,
    HOLO_INVALID = 1,
    HOLO_NOT_FOUND = 2,
    HOLO_UNSUPPORTED = 3,
    HOLO_INTERNAL = 4
};

/* HoloResult.flags bit: this block is followed by more content (ABI 4).
 * Every other bit is reserved; a host must reject a result that sets one
 * instead of silently ignoring it. */
#define HOLO_RESULT_MORE 0x1u

typedef struct HoloError {
    int32_t code;
    const char *message; /* static string owned by the plugin */
} HoloError;

/*
 * Host services handed to a plugin at call time.
 *
 * Memory: buffers returned by `alloc` are freed by the host. A plugin must
 * never free host memory with its own allocator, and the host never frees
 * plugin memory except through the result contract below.
 *
 * Lifetime: `ctx` is valid only for the duration of one call. A plugin that
 * keeps `ctx` across calls is broken; this is what makes the same binary
 * usable in-process and inside a worker (where each call has its own ctx).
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

    /*
     * Read a byte range from a file relative to the unit root (ABI 3).
     *
     * `offset + len` must fit inside the file; short ranges are rejected, not
     * clamped. `data` is allocated with `alloc` and freed by the caller with
     * `free`.
     */
    int32_t (*read_at)(void *ctx, const char *rel_path, size_t offset,
                       size_t len, uint8_t **data, size_t *out_len);

    /*
     * Logical size of a file relative to the unit root (ABI 4).
     *
     * Returns HOLO_OK and writes the length after decompression; an empty
     * file is HOLO_OK with 0. A missing file is HOLO_NOT_FOUND; a path that
     * escapes the unit root is HOLO_INVALID; an I/O failure is HOLO_INTERNAL
     * and must NOT be reported as an empty or missing file. On failure `*size`
     * is not written. Path rules are the same as read_file/read_at: plugins
     * never see volumes, compression or physical disk offsets.
     */
    int32_t (*file_size)(void *ctx, const char *rel_path, uint64_t *size);
} HoloHostApi;

/*
 * Ops are addressed by a 32-bit id computed from the op name (FNV-1a).
 * Manifests keep op names human-readable; hosts and plugins compute the same
 * id without an ordering contract. Two different names colliding is treated
 * as a plugin bug and must be rejected at load time.
 */
static inline uint32_t holo_op_id(const char *name) {
    uint32_t hash = 2166136261u;
    while (name != NULL && *name != '\0') {
        hash ^= (uint8_t)(*name++);
        hash *= 16777619u;
    }
    return hash;
}

/* One call. `args` is owned by the caller and valid for this call only. */
typedef struct HoloCall {
    uint32_t op_id;
    uint32_t flags; /* reserved: plugins must reject non-zero */
    const uint8_t *args;
    size_t args_len;
    /*
     * Continuation cursor (ABI 4). The first call of a logical request passes
     * 0; every later call passes the `cursor` of the previous result verbatim.
     * The value is opaque to the host and only valid within one logical call
     * (same plugin, unit, op and args). It is never a durable object id.
     */
    uint64_t cursor;
} HoloCall;

/*
 * One result block.
 *
 * `data` must be allocated with host->alloc (the host frees it) and is raw
 * bytes: no NUL terminator is implied or required. `len > 0` requires a
 * non-NULL `data`.
 *
 * Chunked results (ABI 4): a plugin that can produce more than one block sets
 * HOLO_RESULT_MORE in `flags` and writes into `cursor` a value that is
 * strictly greater than the cursor it received. The final block clears MORE
 * and writes 0 to `cursor`; it may still carry data. A zero-byte block is
 * legal only as that final block. `reserved` must be 0.
 */
typedef struct HoloResult {
    uint8_t *data;
    size_t len;
    uint64_t cursor;
    uint32_t flags;
    uint32_t reserved;
} HoloResult;

/* Exported by every plugin. */
uint32_t holotheca_plugin_abi_version(void);

/* Exported by every plugin: static JSON manifest (UTF-8, NUL-terminated). */
const char *holotheca_plugin_describe(void);

/*
 * Exported by every plugin.
 *
 * On HOLO_OK the plugin fills `result` (allocated with host->alloc); on any
 * other return the host ignores `result`. `args`/`args_len` must be validated
 * by the plugin: the host performs no parsing and guarantees nothing beyond
 * the pointer being valid for `args_len` bytes.
 */
int32_t holotheca_plugin_call(const HoloHostApi *host, const HoloCall *call,
                              HoloResult *result, HoloError *error);

#ifdef __cplusplus
}
#endif

#endif /* HOLOTHECA_PLUGIN_H */
