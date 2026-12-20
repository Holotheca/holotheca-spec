---
kind: spec
status: stable
version: 2
date: 2026-12-11
---

# 插件 ABI v2

本文定义 Holotheca 插件与宿主之间的 C 契约。**数据面是二进制**；JSON 只用于控制面
（manifest、锁文件、CLI 入参）。执行档位与隔离不在 ABI 内定义（见第 8 节）。

## 1. 导出符号

每个插件必须导出且只依赖这三个符号：

```c
uint32_t holotheca_plugin_abi_version(void);
const char *holotheca_plugin_describe(void);
int32_t holotheca_plugin_call(const HoloHostApi *host, const HoloCall *call,
                              HoloResult *result, HoloError *error);
```

调用约定：C ABI（Windows x64 与 SysV x64 下均为平台默认）。不得跨边界抛出异常；
不得在插件内创建宿主看不到的线程去访问 `ctx`。

## 2. 版本与装载

- `HOLOTHECA_PLUGIN_ABI == 2`。宿主与插件必须**相等**，不做降级；
- manifest 的 `abi` 必须等于宿主 ABI；
- manifest 的 `kind` 必须是 `driver` / `index-am` / `operator` / `provider` 之一；
- 装载失败必须报可读消息，**不得静默跳过**。

## 3. 结构体布局（x64）

| 结构 | 字段 | 偏移 | 大小 |
|---|---|---|---|
| `HoloError` | `code: int32` | 0 | |
| | `message: const char *` | 8 | 16 |
| `HoloHostApi` | `ctx` | 0 | |
| | `alloc` | 8 | |
| | `free` | 16 | |
| | `read_file` | 24 | 32 |
| `HoloCall` | `op_id: uint32` | 0 | |
| | `flags: uint32` | 4 | |
| | `args` | 8 | |
| | `args_len: size_t` | 16 | 24 |
| `HoloResult` | `data` | 0 | |
| | `len: size_t` | 8 | 16 |

这些偏移与大小由 `tests/test_abi.c` 的编译期断言钉住；改动即失败。

## 4. 生命周期与所有权

1. `host->ctx` **只在本次调用内有效**。保存它跨调用是插件缺陷，进程档下会直接崩。
2. `call->args` 归调用方所有，只在本次调用内可读；插件不得修改。
3. `result->data` 必须用 `host->alloc` 分配，由宿主用 `host->free` 释放；
   返回非 `HOLO_OK` 时宿主忽略 `result`。
4. `read_file` 返回的数据由 `alloc` 分配，调用方用 `free` 释放。
5. `error->message` 是静态字符串，宿主不得释放；可为 `NULL`。
6. 返回值之后不得再回调宿主。v1 不定义异步调用。

## 5. op 与路由

`op_id` 是 op 名的 **FNV-1a 32 位**哈希（按 UTF-8 字节）：

```
hash = 2166136261
for each byte b: hash = (hash XOR b) * 16777619   (mod 2^32)
```

示例：

| op | id |
|---|---|
| `get_page` | `0x5BAFD483` |
| `filter` | `0xC7E16877` |
| `probe` | `0x7DE2ADB1` |
| `read` | `0xCEDFA3C5` |

manifest 的 `query_ops` 保留人类可读的名字：

- 声明了非空列表时，宿主只允许调用这些 op（其余返回 `HOLO_UNSUPPORTED`）；
- 未声明或为空时，插件自行决定接受哪些 op；
- 两个不同名字哈希到同一个 id 视为插件缺陷，**装载时拒绝**。

`call->flags` 为保留字段，必须为 0；插件收到非 0 时必须返回 `HOLO_INVALID`。

## 6. 错误

| 值 | 名称 | 语义 |
|---|---|---|
| 0 | `HOLO_OK` | 成功，`result` 有效 |
| 1 | `HOLO_INVALID` | 参数非法（长度、边界、flags、路径逃逸） |
| 2 | `HOLO_NOT_FOUND` | 请求的页/文件不存在 |
| 3 | `HOLO_UNSUPPORTED` | op 不支持或未声明 |
| 4 | `HOLO_INTERNAL` | 分配失败等内部错误 |

`NOT_FOUND` 与 `UNSUPPORTED` 是正常返回，不是崩溃；宿主必须区分"没有"与"出错"。

## 7. 数据校验责任

宿主**不解析** `args`，也不校验其语义。插件必须先校验长度与边界再做任何读取；
越界读取是插件缺陷，宿主无法兜底。各 op 的布局见 `ops-v1.md`。

## 8. 执行档位与隔离

ABI 不承诺隔离。v1 只有**进程内档**：

- 插件与宿主同进程；插件崩溃（段错误、除零、`abort`）会带走宿主；
- 没有超时、没有强制取消；
- manifest 的 `isolation` 只允许 `"none"`，`health` 如实报告。

worker 档是预留概念（同一份二进制、worker 内实现 `HoloHostApi`），**v2 未实现**。
WASM 档不存在（性能不可接受，ADR-0011）。

## 9. 最小插件示例

```c
#include "holotheca/plugin.h"

uint32_t holotheca_plugin_abi_version(void) { return HOLOTHECA_PLUGIN_ABI; }

const char *holotheca_plugin_describe(void) {
    return "{\"id\":\"example\",\"kind\":\"operator\",\"version\":\"0.1.0\","
           "\"abi\":2,\"isolation\":\"none\",\"query_ops\":[\"echo\"]}";
}

int32_t holotheca_plugin_call(const HoloHostApi *host, const HoloCall *call,
                              HoloResult *result, HoloError *error) {
    result->data = NULL;
    result->len = 0;
    if (call->flags != 0) { error->code = HOLO_INVALID; return HOLO_INVALID; }
    if (call->op_id != holo_op_id("echo")) { return HOLO_UNSUPPORTED; }
    void *data = host->alloc(host->ctx, call->args_len);
    if (data == NULL) { return HOLO_INTERNAL; }
    for (size_t i = 0; i < call->args_len; i++) ((uint8_t *)data)[i] = call->args[i];
    result->data = data;
    result->len = call->args_len;
    return HOLO_OK;
}
```

## 10. 版本演进

- 破坏性变化（改签名、改结构体、改语义）必须提升 `HOLOTHECA_PLUGIN_ABI` 并新开本文档版本；
- 新增 op 不需要升 ABI；
- 不在旧版 ABI 上做"兼容补丁"：宿主只接受相等版本。
