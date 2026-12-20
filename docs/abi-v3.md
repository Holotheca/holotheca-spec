# ABI v3（`read_at` 区间读）

> 后继版本：[`abi-v4.md`](abi-v4.md)（`file_size` + 分块结果协议，契约已固定）。
> ABI 4 落地后本文只作为历史与回退参照保留，两版二进制不能混装。

状态：v3，取代 `abi-v2.md` 中的结构体大小与 ABI 常量；其余语义（二进制数据面、
op id、错误码、装载校验）不变。

## 为什么升

分块仓库（`.holoset`）的单块允许到 GB 级。插件要取块内的一个对象，不可能把整块
读进内存；`read_file` 只有"整文件"一种读法。ABI 3 增加一个宿主服务：

```c
int32_t (*read_at)(void *ctx, const char *rel_path, size_t offset,
                   size_t len, uint8_t **data, size_t *out_len);
```

## 语义

- `rel_path` 与 `read_file` 相同：相对 unit 根、拒绝逃逸路径；
- `offset + len` 必须完全落在文件内；**越界是错误，不截断**；
- 读取成功分配 `len` 字节（`len == 0` 时返回一个合法指针），由调用方用 `free` 释放；
- 文件不存在返回 `HOLO_NOT_FOUND`，越界返回 `HOLO_INVALID`。

## 结构体变化

| 结构 | v2 | v3 |
|---|---|---|
| `HOLOTHECA_PLUGIN_ABI` | `2u` | `3u` |
| `HoloHostApi` | 32 字节（ctx/alloc/free/read_file） | **40 字节**（+ read_at） |
| `HoloCall` | 24 | 24 |
| `HoloResult` | 16 | 16 |
| `HoloError` | 16 | 16 |

`read_at` 位于 `read_file` 之后（偏移 32）。插件与宿主必须同时重建；
v2 插件会被 v3 宿主拒绝（`plugin abi version 2 is not supported (host 3)`）。

## 兼容性

- 数据面 op 布局不变，`ops-v1.md` 无需改动；
- 锁、unit 格式、`.holo` 不变；
- 插件 manifest 的 `abi` 必须改为 3。

## 测试

- 编译期断言：常量 3、`read_at` 偏移 32、结构体 40 字节；
- core：假插件通过 `read_at` 读 `manifest.json` 首字节；越界长度被拒；
- 参考插件与 SDK 样例同步到 v3。
