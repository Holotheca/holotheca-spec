---
kind: spec
status: stable
version: 1
date: 2026-12-10
---

# Unit 格式 v1

本文定义 Holotheca unit 的磁盘格式与验证规则。它是**公开契约**：任何工具都可以
按照本文生成、检查、打包 unit，而不需要链接 Holotheca 的任何库。

unit 格式与插件 ABI 相互独立：本文不涉及 `plugin.h`、不涉及插件加载方式。
一个 unit 描述"数据是什么、由谁驱动、如何校验"，不描述"内核如何执行代码"。

## 1. 术语

- **unit**：一个可自描述的数据单元，由 manifest、payload 与可选校验和组成。
- **generation（代）**：unit 的一次不可变发布，目录名为 `gen-*`。
- **payload**：unit 的数据文件（或文件树入口），由驱动读取。
- **扁平布局**：manifest 直接位于 unit 根目录，没有代概念。
- **代际布局**：unit 根目录只有 `CURRENT` 与若干 `gen-*` 目录。

## 2. 目录布局

### 2.1 扁平布局

```
<unit>/
  manifest.json
  payload/…            # 由 manifest 的 payload 字段指定
```

### 2.2 代际布局

```
<unit>/
  CURRENT              # 文本，内容为某个代目录名，例如 gen-0002
  gen-0002/
    manifest.json
    payload/…
  gen-0001/
    manifest.json
    payload/…
```

规则：

1. 存在 `CURRENT` 即为代际布局，**只使用它指向的那一代**；其他代不参与解析。
2. `CURRENT` 只包含一个代名，允许行尾空白与换行。
3. 代名必须是单个路径组件：仅由 `A-Z a-z 0-9 . _ -` 组成，且不得为 `.` 或 `..`。
4. `CURRENT` 的替换必须是原子操作（写临时文件后替换），不得出现"内容为空"
   或"指向不存在的代"的中间态。
5. payload 与 checksums 中的相对路径**相对于代目录**解析。

### 2.3 目录 payload

`payload` 可以是**常规文件或目录**（ADR-0015）。目录 payload 用于多文件语料，
例如一份 unit 内含上百个 OCR 文本。

宿主**不提供目录枚举服务**（ABI 3 只有 `read_file` / `read_at`）。因此目录 payload
必须自带**显式索引**，由驱动约定位置读取——建议 `payload/index.json`：

```json
{"version":1,"count":2,"entries":[
  {"path":"issues/a.txt","bytes":123,"sha256":"<64 hex>"},
  {"path":"issues/b.txt","bytes":456,"sha256":"<64 hex>"}
]}
```

规则：

1. 索引是**数据**，不是宿主能力：它随 unit 一起校验、一起搬迁，不依赖运行时枚举；
2. 驱动通过索引得知文件集合，再逐个 `read_file`；
3. 索引缺失或不可解析时，驱动必须报"无法枚举"，不得假装空集；
4. `checksums` 覆盖目录内的文件，路径相对 unit（或代）目录。

## 3. manifest.json

UTF-8 编码的 JSON 对象。未知字段被忽略；已知字段按下列规则校验。

| 字段 | 必需 | 类型 | 约束 |
|---|---|---|---|
| `id` | 是 | string | 匹配 `^[a-z0-9][a-z0-9._-]*$` |
| `kind` | 是 | string | 必须等于 `"unit"` |
| `version` | 是 | string | 非空 |
| `driver` | 是 | string | 驱动插件 id，格式同 `id` |
| `payload` | 是 | string | 相对路径，非空；所指文件必须存在 |
| `capabilities` | 否 | array | 元素为非空字符串 |
| `checksums` | 否 | object | 键为相对路径（与 payload 同规则：不以 `/` 或 `\` 开头、无 `..`、非盘符路径），值为 64 位小写十六进制 SHA-256 |

示例：

```json
{
  "id": "unit-demo",
  "kind": "unit",
  "version": "0.1.0",
  "driver": "driver-paged",
  "payload": "payload/pages.tsv",
  "checksums": {
    "payload/pages.tsv": "95d92160d221de5af915b614cc8cdca036d34b02bf89c140603fdeb18295b946"
  }
}
```

## 4. 校验规则

工具在**打开**或**校验**一个 unit 时，必须按以下顺序执行，并在第一个失败处停止：

1. 若存在 `CURRENT`，按第 2.2 节解析代名并定位代目录。
2. 读取并解析 `<代目录>/manifest.json`；不是合法 JSON 或不是对象则失败。
3. 按第 3 节校验字段。
4. 确认 `payload` 指向的文件可读；不存在即失败。
5. 若声明了 `checksums`：逐项读取文件、计算 SHA-256、与声明比较；
   任一不符即失败。键不得是绝对路径，不得包含 `..`。

**顺序是契约的一部分**：先报 manifest 错误、再报 payload 缺失、最后报校验和不符，
使用者才能一眼定位问题。工具不得改变这个顺序。

## 5. 打包格式 `.holo`

`.holo` 是 ZIP 归档，**仅使用 store 模式**（不压缩），条目名使用 `/` 分隔。

### 5.1 条目

1. `manifest.json` —— 当前代的 manifest 原文；
2. `payload` 字段指向的文件；
3. `checksums` 中列出的每个文件（已包含的条目不再重复）。

归档中不得出现 `checksums` 与 `manifest.json`、`payload` 之外的条目。

### 5.2 确定性

同一 unit 在相同内容下必须产生**字节相同**的归档：

- 不使用时间戳（DOS time/date 为 0）；
- 不写入额外字段或注释；
- 条目顺序固定为：`manifest.json`、`payload`、`checksums` 的键序。

### 5.3 写入

打包必须先写 `<out>.tmp`，再原子替换目标文件。这样目标位置要么不存在，
要么是一个完整归档，不会出现半个 `.holo`。目标已存在时整体替换。

### 5.4 限制

支持 ZIP32 与 ZIP64：条目大小、条目数或中央目录偏移超出 ZIP32 上限时，写入端必须
自动使用 ZIP64 记录；读取端必须同时接受两种格式。

读取端对条目数的合理性上限为 1000000：超过即按损坏归档处理，防止恶意头部导致遍历爆炸。

**打包一个 generational unit 时，写入的是 `CURRENT` 指向的那一代**（manifest 与该代的
payload/checksums），而不是整个 `<root>`。因此解包结果是一个 flat unit，不再有 `CURRENT`。
这是有意的：归档是"这一代的快照"，不是"带历史的仓库"。

### 5.5 读取

解包工具必须：

1. 只接受 store 模式；遇到压缩条目应明确报错，而不是猜测或跳过；
2. 拒绝绝对路径、盘符、反斜杠与包含 `..` 的条目名；
3. 校验每个条目的 CRC-32；
4. 解包后**重新执行第 4 节的全部校验**，不通过即视为解包失败；
5. **拒绝 manifest / payload / checksums 之外的条目**（第 5.1 节），并报告是哪一个。

**目标目录不得已存在**：解包工具负责创建它。把新代解进一个已有目录会留下旧文件，
让"这一代是否完整"无法回答，因此必须拒绝。

## 6. 错误行为

所有失败都必须以非零退出码与可读消息报告，不得崩溃、不得返回"成功但内容为空"。
截断、损坏或任意字节的归档必须被拒绝。

## 7. 参考实现

`holotheca-cli` 提供以下命令，可作为一致性测试的参照：

| 命令 | 作用 |
|---|---|
| `holotheca validate unit <manifest.json>` | 只校验 manifest |
| `holotheca verify <unit>` | 执行第 4 节全部校验 |
| `holotheca pack <unit> <out.holo>` | 先校验再打包 |
| `holotheca unpack <file.holo> <dest>` | 解包并重新校验 |
| `holotheca switch <unit> <generation>` | 校验目标代后原子替换 CURRENT |

## 8. 不在 v1 范围

以下内容不属于 unit 格式 v1，工具不得假定其存在：

- 签名与发布者身份；
- `assertions`（unit 自带的行为断言）；
- 插件清单与 unit 的混合归档；
- 压缩条目；
- 代与代之间的差异/增量格式。
