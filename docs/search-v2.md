# `search.v2`（冻结用例，实现随 ABI 4 交付）

状态：**用例已冻结（M1 C4），实现未交付（M3）**。
本文件定义 `search.v2` 的字段与语义，并固定验收样例；在实现交付前，调用方
应当把缺少该能力视为**明确的不支持**，不得用 `search` 的 `offset` 猜测行首。

依据：施工方案 §4 C4，[`ops-v1.md`](ops-v1.md) 的 `search` 勘误。

## 为什么需要新操作

`search` 只返回一个位置，实测语义是**命中起点**（needle 第一个字节在
`pages.tsv` 中的绝对偏移）。它的 `page` 列来自命中行首列。调用方要么想跳到
整行（需要行首），要么想定位具体命中（需要命中起点）；一个字段无法同时满足，
改名或改语义都会静默破坏已有调用方。因此新操作同时提供两个位置，旧操作保持
编码与行为不变。

## 布局

| | 布局 |
|---|---|
| args | `needle_len: u32le` + needle 字节（UTF-8，不含 NUL）；`args_len` 必须等于 `4 + needle_len` |
| 结果 | `count: u32le`，随后 `count` 条记录，每条 20 字节，见下 |

每条记录：

| 字段 | 类型 | 说明 |
|---|---|---|
| `page` | `u32le` | 命中行的页号（行首列按十进制解析） |
| `line_offset` | `u64le` | 命中行行首在逻辑文件中的字节偏移，**包含页号列** |
| `match_offset` | `u64le` | needle 第一个字节在逻辑文件中的字节偏移 |

两个偏移都从**解压后逻辑文件的开头按字节从 0 计数**，与存储分卷、块大小、
压缩无关。`match_offset` 必须落在 `[line_offset, 下一个 LF)` 之内。

## 语义

- 只在每行 tab 之后的文本列里搜索；页号列不参与匹配。
- 结果按扫描顺序排列，**不排序、不去重**；同一行多次命中产生多条记录，每条
  的 `match_offset` 不同。
- 命中允许重叠：`needle = "aa"`、文本 `"aaa"` 产生 2 条记录。
- 行以 LF 分隔；行尾的 CR 属于行内容，但**不参与**匹配边界的判断以外，
  `line_offset` 仍指向 LF 之后的第一字节。
- 末行没有 LF 时，该行照常参与匹配，`line_offset` 指向该行首字节。
- 空 needle、长度不符 → `HOLO_INVALID`；payload 不存在 → `HOLO_NOT_FOUND`。
- 跨读取窗口的命中必须完整命中一次，不得截断或重复。
- `count` 为本块记录数；分块与续取语义随 ABI 4 的流式协议（ADR-0016）定义，
  本条目的布局不因分块而改变。
- 能力缺失时宿主返回**明确的不支持**，不得回退到 `search` 的 `offset`。

## 冻结样例

下列样例是 M3 的实现验收基线。`→` 左侧为输入，右侧为期望记录
（`page / line_offset / match_offset`）。偏移在构造夹具后按字节核算，
不得由被测实现自证。

### 样例 1 · 现有 demo 夹具

`unit-demo/payload/pages.tsv`，needle `abc`：

| page | line_offset | match_offset |
|---:|---:|---:|
| 2 | 36 | 57 |

### 样例 2 · 中文、CRLF、末行无换行

夹具（`\r\n` 表示字节 0x0D 0x0A，`\n` 表示 0x0A；文件以 CRLF 结束第一行）：

```text
1	甲、概論\r\n
2	乙 概論\n
3	丙概論（无结尾换行）
```

needle `概論` 的期望记录：

| page | line_offset | match_offset |
|---:|---:|---:|
| 1 | 0 | 8 |
| 2 | 16 | 22 |
| 3 | 29 | 34 |

上表由 `holotheca-conformance/tests/search-offsets.ps1` 用构造出的字节独立核算
得出（该脚本目前核对 `search` 的 `match_offset`，并把 `line_offset` 记为先
`SKIP` 的 v2 期望值）。三行都说明"行首不等于命中起点"，第 1 行还有 CRLF，
第 3 行没有结尾换行。

### 样例 3 · 同一行多次命中与重叠

夹具：`1\taaa\n`，needle `aa`：

| page | line_offset | match_offset |
|---:|---:|---:|
| 1 | 0 | 2 |
| 1 | 0 | 3 |

（`line_offset` 相同、`match_offset` 不同，两条都要出现。）

### 样例 4 · 跨读取窗口

把样例 3 的夹具重复到超过 1 MiB 窗口边界，让某个命中跨窗口。期望该命中
只出现一次，且 `line_offset` 指向真实行首。

## 验收

- 每个样例同时验证：`count`、记录顺序、两个偏移、`page` 解析。
- 独立验证：对每条记录用 `match_offset` 从原始字节切片，必须还原 needle。
- 独立验证：`line_offset` 指向的位置到下一个 LF 之间的字节必须以页号列 + tab
  开头。
- 能力缺失时报"不支持"，`holotheca-conformance/run.ps1` 必须能区分"未实现"
  与"实现了但答案错"。
