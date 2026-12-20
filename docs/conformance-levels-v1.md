---
kind: spec
status: stable
version: 1
date: 2026-12-10
---

# Unit conformance levels v1

本文定义 unit 的一致性等级。级别是**单调的**：达到 L*n* 意味着同时满足 L0…L*n*−1。
每一级都给出可执行的检查方式，检查失败即视为该级不达标。

级别只描述 unit 与宿主无关的静态属性；"能不能回答某个查询"取决于驱动，
不属于 unit 格式的范畴（见 L3 的说明）。

## 级别

| 级别 | 名称 | 要求 | 参考检查 |
|---|---|---|---|
| L0 | 可解析 | manifest 是合法 JSON 对象，字段满足格式 v1 第 3 节 | `holotheca validate unit <manifest>` |
| L1 | 完整 | 代解析成功；payload 文件存在 | `holotheca level <unit>` ≥ 1 |
| L2 | 可校验 | 声明的 `checksums` 全部匹配 | `holotheca level <unit>` ≥ 2 |
| L3 | 可绑定 | 所需驱动已加载，unit 成功绑定 | `holotheca level <unit> <driver>` ≥ 3 |
| L4 | 行为断言 | 由 manifest 的 `assertions` 定义 | **v1 不定义** |
| L5 | 可换代 | `CURRENT` 可切换到另一代且切换后仍满足 L1 | `holotheca switch <unit> <gen>` |

## 各级说明

### L0 可解析

只读 manifest。检查项：JSON 合法、`id` 匹配 `^[a-z0-9][a-z0-9._-]*$`、`kind` 为
`"unit"`、`version` 非空、`driver` 匹配 id 格式、`payload` 为相对路径且不含 `..`。

L0 **不**检查 payload 是否存在，因此一个 L0 的 manifest 可以描述尚未就位的文件。

### L1 完整

在 L0 基础上解析代：存在 `CURRENT` 时按格式 v1 第 2.2 节定位代目录；payload 文件
必须可读。L1 不校验 `checksums`。

### L2 可校验

在 L1 基础上逐项核对 `checksums`。注意：**没有声明 `checksums` 的 unit 不因此
"自动通过"L2**——它只是"未被校验"。检查工具必须把"校验了 0 个文件"如实报告，
不得把未声明当作通过（格式 v1 第 4 节）。

### L3 可绑定

在 L1 基础上要求 `driver` 指向的插件已加载。绑定还要求驱动接受该 unit；
不同驱动可能对 payload 结构有额外要求，那些要求不属于本规范。

L3 **不要求**任何查询成功：查询语义由驱动定义。

### L4 行为断言（v1 不定义）

`assertions` 字段与语义未在 v1 中定义。工具遇到该字段必须忽略（格式 v1 第 3 节），
不得据此宣称任何级别。L4 留给后续版本。

### L5 可换代

在 L1 基础上，工具可以把 `CURRENT` 指向另一个已存在的代，并保证：

1. 切换前验证目标代满足 L1；
2. 替换 `CURRENT` 是原子的；
3. 切换后重新打开仍是 L1。

L5 不要求保留任意历史代，也不定义回滚策略——那是运维问题。

## 报告要求

检查工具必须报告**实际做过的检查**，而不是"看起来通过"。例如：

- 只校验了 manifest：报 L0；
- 校验了 checksums 且数量为 0：报 L1 并注明"checksums 未声明"；
- 声明了 checksums 且全部匹配：报 L2。

不得把"没检查"报成"通过"。

## 与格式版本的关系

本文件的级别针对 `unit-format-v1`。格式升级时级别编号保持不变，要求按新格式重述。
