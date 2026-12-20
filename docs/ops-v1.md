---
kind: spec
status: stable
version: 1
date: 2026-12-11
---

# 数据面 op 布局 v1

插件 ABI v2 的数据面是**二进制**：宿主调用 `holotheca_plugin_call`，传入 op id 与一段
原始字节 `args`，插件返回一段原始字节。**没有 JSON，没有通用序列化**——每个 op 自己
定义布局，宿主不解析。

本文定义参考实现里的三个 op。第三方插件可以定义自己的 op，但必须在自己的文档里
写清布局，并遵守本文的通用规则。

## 通用规则

1. 所有整数为**小端无符号 32 位**（`u32le`），除非特别说明。
2. `args` 与结果都是裸字节，**不带 NUL 结尾**，长度由 ABI 的 `args_len`/`len` 给出。
3. 插件必须先校验长度与边界，再做任何读取；长度不符返回 `HOLO_INVALID`。
4. 长度字段上限 1 MiB；超过即 `HOLO_INVALID`（防止一个头部把分配打爆）。
5. 结果由插件用 `host->alloc` 分配，宿主负责释放；返回失败时宿主忽略结果。
6. 文本一律 UTF-8，不做转义——二进制数据面没有"字符串引号"这回事。

## op id

`op_id = FNV-1a(op 名)`，按字节计算，32 位：

```
hash = 2166136261
for each byte b: hash = (hash XOR b) * 16777619   (mod 2^32)
```

宿主从 manifest 的 `query_ops` 计算 id；插件用同一个函数（`holo_op_id`）分发。
两个不同名字得到同一个 id 视为插件缺陷，装载时必须拒绝。

## `get_page`

驱动：`driver-paged`。

| | 布局 |
|---|---|
| args | `page: u32le`（共 4 字节） |
| 结果 | 该页的文本字节（UTF-8，不含行尾换行） |

错误：

- `args_len != 4` → `HOLO_INVALID`；
- 页不存在 → `HOLO_NOT_FOUND`；
- payload 缺失 → `HOLO_NOT_FOUND`。

## `filter`

算子：`query-text`。

| | 布局 |
|---|---|
| args | `needle_len: u32le`，`needle: bytes`，`text_len: u32le`，`text: bytes` |
| 结果 | `count: u32le`（共 4 字节） |

约束：两个长度均 ≤ 1 MiB，且 `4 + needle_len + 4 + text_len == args_len`，否则
`HOLO_INVALID`。`needle` 为空时 `count` 为 0。

## `probe`

驱动与算子实现；报告**实测到的**能力（不是 manifest 声明）。这是 ADR-0010 的
`observed` 来源。

| | 布局 |
|---|---|
| args | 无（`args_len == 0`） |
| 结果 | `count: u32le`，随后 `count` 个条目：`len: u16le` + 能力名字节（UTF-8，无 NUL） |

规则：

- 插件必须只报告**它确实验证过**的能力；读不到 unit payload 时返回 `HOLO_NOT_FOUND`，
  宿主据此保持 `unverified`，不得把声明当作观测；
- 条目数上限 64，单个名字 ≤ 255 字节；超出即 `HOLO_INVALID`；
- 结果必须恰好消耗完 `out_len`，否则宿主视为协议错误。

宿主随后计算 `effective = declared ∩ observed`；没有成功 probe 时 observed/effective
均报告 `unverified`，而不是退回 declared。

## `absent`

可选 op。报告**已声明、但在本 unit 上不适用**的能力（例如索引不存在、表为空、
格式不匹配）。与 `probe` 同构，语义相反：probe 说"能做什么"，absent 说"这里做不了"。

| | 布局 |
|---|---|
| args | 无（`args_len == 0`） |
| 结果 | `count: u32le`，随后 `count` 个条目：`len: u16le` + 能力名字节（UTF-8，无 NUL） |

规则：

- 只能报告 manifest `capabilities` 里**声明过**的名字；报告未声明的名字是插件缺陷，
  宿主必须拒绝；
- 同一能力不得同时出现在 `probe` 与 `absent` 的结果里；宿主发现即视为插件缺陷；
- 不实现该 op 的插件可以不把它写进 `query_ops`；宿主把"op 不存在"当作
  **"没有缺席信息"**，而不是错误，也不得据此推断"没有缺席"；
- 条目数上限、名字长度、长度校验与 `probe` 相同。

宿主合并规则（ADR-0014）：`effective = (declared ∩ observed) − absent`。
`absent` 未经成功调用时，`effective` 保持 `declared ∩ observed`，不得推断。

## `read`

通用读文件（参考 SDK 与测试插件使用）。

| | 布局 |
|---|---|
| args | 相对路径字节（UTF-8，不含 NUL） |
| 结果 | 文件内容原样字节 |

错误：

- 路径为空、绝对路径或包含 `..` → `HOLO_INVALID`；
- 文件不存在 → `HOLO_NOT_FOUND`。

## `search`

驱动：`driver-paged`（能力 `text_search.v1`）。在一期一行的 `payload/pages.tsv` 上做
逐行子串搜索，返回命中页与字节偏移。

| | 布局 |
|---|---|
| args | `needle_len: u32le` + needle 字节（UTF-8，不含 NUL）；`args_len` 必须等于 `4 + needle_len` |
| 结果 | `count: u32le`，随后 `count` 条 `page: u32le` + `offset: u64le`（每条 12 字节） |

语义与错误：

- 只在每行 tab 之后的文本列里搜索；页号列不参与匹配。

- `offset` 是 **needle 在 `pages.tsv` 中的绝对字节偏移**（命中起点，从逻辑文件
  开头按字节从 0 计数），**不是命中行行首**。`page` 是该行首列（页号）。

  > **勘误（2026-12-13，A02/C4）**　本节早期版本把 `offset` 写成"命中行在
  > `pages.tsv` 中的字节偏移"，容易被读成行首。实现自始返回命中起点，本版把
  > 描述改成实测语义，**不改变二进制布局**：`driver-paged` 与现有 CLIENT 的
  > 行为不变。夹具 `unit-demo` 中 needle `abc` 的行首为 36、命中起点为 57，
  > 驱动返回 57，`holotheca-conformance/run.ps1` 现在按原始字节独立核算该值。
  > 需要行首的调用方请使用 [`search.v2`](search-v2.md)；在它可用之前不要用
  > 本 `offset` 反推行首。

- needle 为空、长度不符 → `HOLO_INVALID`；payload 不存在 → `HOLO_NOT_FOUND`；
- 结果按扫描顺序排列，**不排序、不去重**（同一页可有多条命中）；
- 驱动内部按 1 MiB 窗口顺序读 payload，窗口间保留未完成的一行；宿主必须提供
  `read_at`（ABI 3）。

验收（2.74 GB 语料，ReleaseFast）：整份扫描 3.1 s，命中数与 Debug 构建一致（2958 条）。
## 版本

布局随 ABI 主版本走：ABI v2 对应本文 v1。新增 op 不需要升 ABI；修改已有 op 的
布局必须升 ABI 并新开 `ops-v2.md`。
