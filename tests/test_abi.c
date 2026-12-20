/* SPDX-License-Identifier: Apache-2.0 */
/* ABI 编译期断言 + 用 C 实现三个导出符号。
 * 头文件一漂移（尺寸/偏移/枚举/签名），这个文件就编不过。
 * 只依赖 include/holotheca/plugin.h，不依赖任何其他仓库。
 *
 * ABI 3 与 ABI 4 的期望都写在这里：#if 按头文件的 ABI 常量选择一组。
 * 也就是说，B0 已经把 ABI 4 的布局期望固定下来；B1 把常量改成 4 的那一刻，
 * 下面 ABI 4 的那一组断言**自动生效**，不需要临时补测试，也不允许"先改常量
 * 再慢慢补期望"。 */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "holotheca/plugin.h"

#if HOLOTHECA_PLUGIN_ABI == 3u

_Static_assert(HOLO_OK == 0, "HOLO_OK value changed");
_Static_assert(HOLO_INVALID == 1, "HOLO_INVALID value changed");
_Static_assert(HOLO_NOT_FOUND == 2, "HOLO_NOT_FOUND value changed");
_Static_assert(HOLO_UNSUPPORTED == 3, "HOLO_UNSUPPORTED value changed");
_Static_assert(HOLO_INTERNAL == 4, "HOLO_INTERNAL value changed");

/* HoloError: { int32_t code; const char *message; }
 * x64 布局 = code@0, 4 字节填充, message@8, 共 16 字节。 */
_Static_assert(offsetof(HoloError, code) == 0, "HoloError.code offset changed");
_Static_assert(offsetof(HoloError, message) == 8, "HoloError.message offset changed");
_Static_assert(sizeof(HoloError) == 16, "HoloError size changed");

/* HoloHostApi: ctx + alloc + free + read_file + read_at = 5 x 8 字节指针。 */
_Static_assert(offsetof(HoloHostApi, ctx) == 0, "HoloHostApi.ctx offset changed");
_Static_assert(offsetof(HoloHostApi, alloc) == 8, "HoloHostApi.alloc offset changed");
_Static_assert(offsetof(HoloHostApi, free) == 16, "HoloHostApi.free offset changed");
_Static_assert(offsetof(HoloHostApi, read_file) == 24, "HoloHostApi.read_file offset changed");
_Static_assert(offsetof(HoloHostApi, read_at) == 32, "HoloHostApi.read_at offset changed");
_Static_assert(sizeof(HoloHostApi) == 40, "HoloHostApi size changed");

/* HoloCall: { u32 op_id; u32 flags; const u8 *args; size_t args_len; }
 * x64 布局 = op_id@0, flags@4, args@8, args_len@16, 共 24 字节。 */
_Static_assert(offsetof(HoloCall, op_id) == 0, "HoloCall.op_id offset changed");
_Static_assert(offsetof(HoloCall, flags) == 4, "HoloCall.flags offset changed");
_Static_assert(offsetof(HoloCall, args) == 8, "HoloCall.args offset changed");
_Static_assert(offsetof(HoloCall, args_len) == 16, "HoloCall.args_len offset changed");
_Static_assert(sizeof(HoloCall) == 24, "HoloCall size changed");

/* HoloResult: { u8 *data; size_t len; } = 16 字节。 */
_Static_assert(offsetof(HoloResult, data) == 0, "HoloResult.data offset changed");
_Static_assert(offsetof(HoloResult, len) == 8, "HoloResult.len offset changed");
_Static_assert(sizeof(HoloResult) == 16, "HoloResult size changed");

#elif HOLOTHECA_PLUGIN_ABI == 4u

/* ---- ABI 4 expectations, fixed in B0 (docs/abi-v4.md section 2) -------- */

_Static_assert(HOLO_OK == 0, "HOLO_OK value changed");
_Static_assert(HOLO_INVALID == 1, "HOLO_INVALID value changed");
_Static_assert(HOLO_NOT_FOUND == 2, "HOLO_NOT_FOUND value changed");
_Static_assert(HOLO_UNSUPPORTED == 3, "HOLO_UNSUPPORTED value changed");
_Static_assert(HOLO_INTERNAL == 4, "HOLO_INTERNAL value changed");

/* Only bit 0 is defined; the host must reject unknown bits. */
_Static_assert(HOLO_RESULT_MORE == 1u, "HOLO_RESULT_MORE value changed");

_Static_assert(offsetof(HoloError, code) == 0, "HoloError.code offset changed");
_Static_assert(offsetof(HoloError, message) == 8, "HoloError.message offset changed");
_Static_assert(sizeof(HoloError) == 16, "HoloError size changed");

/* HoloHostApi grows by file_size after read_at: 40 -> 48 bytes. */
_Static_assert(offsetof(HoloHostApi, ctx) == 0, "HoloHostApi.ctx offset changed");
_Static_assert(offsetof(HoloHostApi, alloc) == 8, "HoloHostApi.alloc offset changed");
_Static_assert(offsetof(HoloHostApi, free) == 16, "HoloHostApi.free offset changed");
_Static_assert(offsetof(HoloHostApi, read_file) == 24, "HoloHostApi.read_file offset changed");
_Static_assert(offsetof(HoloHostApi, read_at) == 32, "HoloHostApi.read_at offset changed");
_Static_assert(offsetof(HoloHostApi, file_size) == 40, "HoloHostApi.file_size offset changed");
_Static_assert(sizeof(HoloHostApi) == 48, "HoloHostApi size changed");

/* HoloCall grows by cursor at the tail: 24 -> 32 bytes. */
_Static_assert(offsetof(HoloCall, op_id) == 0, "HoloCall.op_id offset changed");
_Static_assert(offsetof(HoloCall, flags) == 4, "HoloCall.flags offset changed");
_Static_assert(offsetof(HoloCall, args) == 8, "HoloCall.args offset changed");
_Static_assert(offsetof(HoloCall, args_len) == 16, "HoloCall.args_len offset changed");
_Static_assert(offsetof(HoloCall, cursor) == 24, "HoloCall.cursor offset changed");
_Static_assert(sizeof(HoloCall) == 32, "HoloCall size changed");

/* HoloResult grows by cursor/flags/reserved: 16 -> 32 bytes. */
_Static_assert(offsetof(HoloResult, data) == 0, "HoloResult.data offset changed");
_Static_assert(offsetof(HoloResult, len) == 8, "HoloResult.len offset changed");
_Static_assert(offsetof(HoloResult, cursor) == 16, "HoloResult.cursor offset changed");
_Static_assert(offsetof(HoloResult, flags) == 24, "HoloResult.flags offset changed");
_Static_assert(offsetof(HoloResult, reserved) == 28, "HoloResult.reserved offset changed");
_Static_assert(sizeof(HoloResult) == 32, "HoloResult size changed");

/* file_size takes a uint64_t*, not size_t*: the logical length must not be
 * truncated on a 32-bit target. */
_Static_assert(sizeof(((HoloHostApi *)0)->file_size) == sizeof(void (*)(void)),
               "file_size must be one pointer wide");

#else
#error "unsupported HOLOTHECA_PLUGIN_ABI: add its expectations here"
#endif

/* op id 必须跨编译器一致：这是宿主与插件唯一的共同约定。 */
_Static_assert(sizeof(holo_op_id("get_page")) == 4, "op id must be 32-bit");

/* 用 C 写出三个导出符号：签名与头文件不一致就编不过。
 * 这也证明"ABI 不依赖 Zig"，纯 C 插件作者可以照抄这个文件起步。 */
uint32_t holotheca_plugin_abi_version(void) {
    return HOLOTHECA_PLUGIN_ABI;
}

const char *holotheca_plugin_describe(void) {
    return "{\"id\":\"spec-abi-assertions\"}";
}

int32_t holotheca_plugin_call(const HoloHostApi *host, const HoloCall *call,
                              HoloResult *result, HoloError *error) {
    (void)host;
    (void)call;
    if (result != NULL) {
        result->data = NULL;
        result->len = 0;
    }
    if (error != NULL) {
        error->code = HOLO_UNSUPPORTED;
        error->message = "assertion binary";
    }
    return HOLO_UNSUPPORTED;
}

int main(void) {
    /* op id 是宿主与插件唯一的约定；算法漂移必须在这里失败。 */
    if (holo_op_id("get_page") != 0x5BAFD483u ||
        holo_op_id("filter") != 0xC7E16877u ||
        holo_op_id("probe") != 0x7DE2ADB1u ||
        holo_op_id("read") != 0xCEDFA3C5u) {
        printf("spec abi assertions: FAIL op id drifted\n");
        return 1;
    }
#if HOLOTHECA_PLUGIN_ABI == 3u
    printf("spec abi assertions: ok (ABI=%u, HoloError=%llu, HoloHostApi=%llu, HoloCall=%llu, HoloResult=%llu bytes; abi4 expectations pending)\n",
#else
    printf("spec abi assertions: ok (ABI=%u, HoloError=%llu, HoloHostApi=%llu, HoloCall=%llu, HoloResult=%llu bytes; abi4 expectations active)\n",
#endif
           (unsigned)HOLOTHECA_PLUGIN_ABI,
           (unsigned long long)sizeof(HoloError),
           (unsigned long long)sizeof(HoloHostApi),
           (unsigned long long)sizeof(HoloCall),
           (unsigned long long)sizeof(HoloResult));
    return 0;
}
