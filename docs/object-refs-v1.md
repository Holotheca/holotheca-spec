---
kind: spec
status: stable
version: 1
date: 2026-12-17
---

# 对象与引用契约 v1（`holo.object-ref.v1`）

本文定义 Holotheca M4.1 的**稳定引用、对象/facet、逻辑字节区间、图像坐标与精度、
来源边/读取边、外部导入与插件单次调用、旧数据映射、所有权与失败原子性**。
它是 K1 契约：A02–A05 按本文实现，A01 的夹具与校验入口是本文的可执行样张。

本文只定义**规范要求**。**它不代表现有产品已经实现**；现状与缺口见 §9.4 与
`evidence/G02`，实现状态逐项登记在 §9.4 与 §12。引用是**控制面 JSON**：不改变 ABI 4 的
二进制布局，不新增 ABI op，也不把插件、流程或模型塞进宿主。

规范中的"必须/不得"是验收条件；"应"是默认选择，偏离时必须在证据中登记理由。
本文的样例与夹具全部是合成数据（可公开复跑，不含真实语料、原 PDF 或受限内容）。

## 1. 术语与四种身份

### 1.1 四种身份

| 身份 | 定义 | 定位方式 | 不等于 |
|---|---|---|---|
| **仓库身份** repo | 逻辑命名空间；一仓有独立对象登记、快照集合与生命周期 | `repo` 字段，`^[a-z0-9][a-z0-9._-]{0,63}$` | 本机路径、盘符、URL、卷名、挂载点、进程 |
| **逻辑对象身份** object | 仓内稳定持久 id；表达"是什么"，不表达"字节在哪" | `(repo, object)`；id 由对象登记分配，`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$` | 存储路径、块/part 名、内容摘要、当前版本、游标 |
| **内容摘要** content digest | 某个表示（facet）或所选字节的 SHA-256；标识**表示字节** | `sha256:<64 小写 hex>`，JSON 字段中写 64 位小写 hex | 对象身份、快照身份、仓库身份、文件容器摘要 |
| **快照/版本身份** snapshot | 仓内不可变组合状态：哪些 unit 的哪一代、保留变体、哪些对象被登记；对象在不同快照中可以有不同 digest | `snapshot.id`（`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`）；unit 内容版本为 `unit@gen-NNNN` | `CURRENT`/`FALLBACK` 文件、最新版本、可回退指针、目录 mtime |

补充约束：

1. **对象身份是 `(repo, object)`**。仓名不同即对象不同；同一仓内两个 object id 即两个
   对象，即使内容摘要完全相同。
2. **内容摘要只标识字节**。同一摘要可以属于多个对象、多个仓、多个快照；去重共享的是
   字节，不是身份。反过来，同一对象在两个版本/保留变体中可以有不同摘要。
3. **`CURRENT`、`FALLBACK`、"latest" 是可变的运行时指针，不是身份**；引用不得解析它们。
4. **存储位置（卷名、part/chunk 名、块内偏移、本机路径、挂载 root、URL）不是身份**；
   它们可以出现在读取定位层（§7.2），但不得出现在引用身份字段中。
5. **调用游标（cursor）只在一次逻辑调用内有效**（`abi-v4.md` §5.1），不得持久化或充当身份。
6. 仓库名与对象 id 是**逻辑名字**，不是相对路径：不得用 `/`、`\`、`:` 编码层级或位置；
   跨仓引用靠 `repo` 字段，不靠路径。

### 1.2 必须能成立的三类样例

| 场景 | 关系 | 判据 |
|---|---|---|
| **两仓同内容异对象** | `repo-src/p07r01` 与 `repo-other/mirror-0001` | 摘要相同（`4e15edc1…`）；`repo` 与 `object` 均不同；两个引用互不相等，任一不能解析到对方身份 |
| **同对象两版** | `repo-src/p07r01` @ `snap-0002`（`gen-0002`）与 @ `snap-0003`（`gen-0003`） | 身份相同；文本 `…疆土…` vs `…疆域…`；摘要不同（`f72910c0…` vs `4e15edc1…`）；偏移相同（行 520、命中 561） |
| **搬迁/重分卷** | `repo-src/p07r01` @ `snap-0003` 在 `snap-0004`（换 root、重分卷）前后 | 引用字面不变、身份不变、摘要不变；`snap-0004` 用不同 part 数量/root 仍解析到同一内容 |

同仓内也允许同内容异对象：`p03r02` 与 `p07r01` 是两块不同对象（不同页/位置），
文本与裁剪摘要相同（`4e15edc1…` / `17926ba7…`）；它们在搜索中是**两个不同逻辑命中**，
不得因摘要相同合并（§4.4）。

## 2. 稳定引用格式 `holo.object-ref.v1`

### 2.1 字段

引用是一个 JSON 对象，字段如下（未知字段一律拒绝，见 §2.2）：

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `format` | 是 | string | 必须等于 `"holo.object-ref.v1"` |
| `repo` | 是 | string | 仓库身份；`^[a-z0-9][a-z0-9._-]{0,63}$` |
| `object` | 是 | string | 对象身份；`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$` |
| `version` | 是 | object | 版本钉，见下 |
| `facet` | 否 | object | `{"role": <角色>}`，可选 `media`；缺省用对象默认 facet（§4.2） |
| `selector` | 否 | object | 选择器，见 §2.4；缺省选择 facet 的全部内容 |
| `check` | 否 | object | `{"content_sha256": <64 hex>}`；对**所选字节**（无选择器时为 facet 内容）的摘要钉 |

`version`（二选一，未知 `kind` 拒绝）：

```json
{"kind": "snapshot", "id": "snap-0003"}
{"kind": "generation", "unit": "unit-docs", "generation": "gen-0003"}
```

- **snapshot 钉**：固定到仓内某个不可变快照。解析不依赖 `CURRENT`、挂载了哪个快照或
  保留变体；只要该快照仍被保留即可解析。**需要长期稳定的图像/派生内容必须用 snapshot 钉**
  （或同时用 `check` 钉摘要），因为不同保留变体可以让同一 `generation` 的图像可用性不同。
- **generation 钉**：固定到某个 unit 的内容版本 `unit@generation`。`generation` 必须匹配
  `^gen-[0-9]{4,}$`（`CURRENT`、`latest`、`*` 一律拒绝）。解析发生在**该仓当前打开
  （mounted）的快照上下文**中：该快照必须包含 `unit@generation`，否则 `VERSION_NOT_FOUND`；
  文本 facet 在 text-only/page-preserving 变体中字节相同，图像 facet 则随变体可用性变化
  （§6.4）。要读取未挂载的保留代，请固定其 snapshot id，或先挂载该快照。
- 两种钉都**不**读取 `CURRENT`/`FALLBACK`，也**不**跟随外部仓的新版本。

文本 facet 的角色为 `ocr-text`、`text-file`、`note`；图像 facet 为 `region-image`、
`page-image`、`enhanced-image`。`media` 若给出必须与该角色一致（否则 `FACET_MEDIA_MISMATCH`）：

| 角色 | 内容字节 | 默认 `media` |
|---|---|---|
| `ocr-text` | 区域逻辑文本的 UTF-8 字节（无行前缀/无 CRLF；多行以 LF 连接） | `text/plain; charset=utf-8` |
| `text-file` | 整个逻辑文本文件（解压后）的 UTF-8 字节 | `text/plain; charset=utf-8` |
| `note` | 说明文件的 UTF-8 字节 | `text/plain; charset=utf-8` |
| `region-image` | 区域裁剪的 RGB888 字节 | `image/rgb888` |
| `page-image` | 整页解码后的 RGB888 字节 | `image/rgb888` |
| `enhanced-image` | 派生图像解码后的 RGB888 字节 | `image/rgb888` |

**规范化示例**（`repo-src` 页 7 命中 `疆域`；键按字典序、无空白）：

```json
{"check":{"content_sha256":"7bdfde86f6411b561e6f7b0e2215d570436aa6ce36ae7df74e8167616487cc4c"},"facet":{"role":"ocr-text"},"format":"holo.object-ref.v1","object":"p07r01","repo":"repo-src","selector":{"end":567,"kind":"utf8-bytes","start":561},"version":{"id":"snap-0003","kind":"snapshot"}}
```

（上例的 `check` 即 `sha256("疆域")` 的实际值；同一规范字节见夹具 `canonical_refs.p07r01_hit`。）

### 2.2 版本演进与拒绝

1. 引用格式版本就是 `format` 字符串本身。读到 `holo.object-ref.vN`（N≠1）必须拒绝
   `UNKNOWN_REF_VERSION`，不得按 v1 猜测、降级或忽略未知字段。
2. v1 的字段集合、角色枚举、选择器种类、`version.kind` 是封闭的。未知字段拒绝
   `REF_FIELD_UNKNOWN`（selector 的 `origin`/`unit` 等未定义字段同此，N93）；缺失必填字段拒绝
   `REF_FIELD_REQUIRED`；类型不符拒绝 `REF_TYPE_INVALID`；未知角色 `FACET_ROLE_UNSUPPORTED`；
   未知选择器 `SELECTOR_KIND_UNSUPPORTED`。**身份错误优先于未知字段**：同一输入既含未知字段又含
   禁止身份形式时，先报身份码（如 `repo` 为本机路径且带未知 `path` 字段 → `PATH_NOT_IDENTITY`，N92）。
3. 新增字段/角色/选择器/钉种类必须升主版本（`holo.object-ref.v2`）；v1 读端拒绝 v2，
   写端不得写 v2 给只认 v1 的消费者。
4. 被禁止的身份形式有**专属错误码**（§11.1）：路径 `PATH_NOT_IDENTITY`、URL
   `URL_NOT_IDENTITY`、卷/块名 `VOLUME_NOT_IDENTITY`、part 名 `PART_NOT_IDENTITY`、
   游标 `CURSOR_NOT_IDENTITY`、可变指针 `MUTABLE_CURRENT_FORBIDDEN`。它们不是"未知字段"，
   而是明确的身份错误；读端必须在查找对象之前拒绝（guard 先于世界模型查找：即使快照/对象表
   登记了同名条目也不得解析成功；N83–N91 与 `check_forbidden_guard.py`）。具体地：
   - `object` 为 chunk/卷文件名（`*.chunk`、`*.holoset`、`*.part-*`，如
     `unit-docs.gen-0003.chunk`、`holoset-0001.chunk`、`unit-docs.part-0000.chunk`、
     `holoset-0001.holoset`）→ `VOLUME_NOT_IDENTITY`；`part-0000` 形态 → `PART_NOT_IDENTITY`；
   - `snapshot` 的 `id` 为 `CURRENT`/`FALLBACK`/`latest`（大小写不敏感）或 `*` →
     `MUTABLE_CURRENT_FORBIDDEN`（`*` 不得落到 `SNAPSHOT_ID_INVALID`）；`version.kind="current"`
     与 generation 写 `CURRENT`/`FALLBACK`/`latest`/`*` 同此；
   - 这些规则先于模式/未知字段检查；走通模式但属禁止形态的标识仍按专属码拒绝（如 `part-0000`、
     `unit-docs.part-0000.chunk`、快照 id `CURRENT` 虽匹配模式，仍分别报 `PART_NOT_IDENTITY`/
     `VOLUME_NOT_IDENTITY`/`MUTABLE_CURRENT_FORBIDDEN`）。
5. **v1 不定义 URI/文本引用语法**。人类可读渲染（日志、标题）不是规范来源，不得被解析成
   身份；跨进程/落盘只交换 §2.3 的规范 JSON。若容器需要定界，按 `ops-v1` 惯例用
   `u32le` 字节长度前缀；ABI 4 当前不携带引用。

### 2.3 规范编码（canonical encoding）

引用的规范字节序列必须满足：

- **UTF-8、无 BOM**；只输出 JSON 对象，不输出数组/标量/注释；
- 键按 Unicode 码点升序排序；分隔符为 `,` 与 `:`，**无任何多余空白**；
- 字符串只转义 `"`、`\` 与 U+0000–U+001F（用 `\uXXXX` 或短转义）；非 ASCII 字符直接以
  UTF-8 输出（不转 `\uXXXX`）；不做 Unicode 规范化（v1 身份字段均为 ASCII 模式）；
- 数字只出现在 `utf8-bytes` 的 `start`/`end` 与 `rect-px` 的 `x`/`y`/`w`/`h`，必须是非负
  整数，无前导零、无 `+`、无小数/指数；布尔与 null 不合法；
- `check.content_sha256` 为 64 位**小写**十六进制；
- 不允许重复键；不含结尾换行。

实现可用 `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`
生成（Python 的排序按码点，与本规范一致）。夹具在 `canonical_refs` 中给出 5 个规范字节样例；
`tests/check_object_refs.py` 对它们与全部正例引用重新规范化并做往返比较，防止"可解析但非规范"的漂移。

### 2.4 选择器

| `kind` | 字段 | 语义 |
|---|---|---|
| `utf8-bytes` | `start`、`end`（非负整数，`start < end`） | 在 facet 的**逻辑字节空间**中取半开区间 `[start, end)`，见 §5 |
| `rect-px` | `x`、`y`、`w`、`h`（非负整数，`w>0`、`h>0`）、`precision`（`block`/`line`/`word`/`char`）、可选 `space`（只允许 `"page-image"`） | 在**页图坐标空间**取整块/区域框，见 §6 |

- `utf8-bytes` 只能用于有逻辑字节空间的文本 facet（`ocr-text`、`text-file`、`note`）；
  用在图像/派生 facet 上拒绝 `SELECTOR_NOT_ALLOWED_FOR_FACET`。
- `rect-px` 只能用于 `page-image` facet；`region-image` 已代表一块裁剪，不得再叠加矩形。
  用在其它 facet 上拒绝 `SELECTOR_NOT_ALLOWED_FOR_FACET`。
- `start`/`end` 为 `[0, 空间长度]` 内的字节偏移；`rect-px` 的 `x`/`y` 可等于页宽/页高吗？
  **不可**：`w>0,h>0` 且 `x+w ≤ width`、`y+h ≤ height`（§6.2）。

## 3. 解析模型与结果

### 3.1 输入与上下文

解析一个引用需要：引用本身、仓库登记表、已挂载快照上下文（每仓当前打开哪个快照）、
快照内容与对象登记、读取上下文（读者租约）。引用身份字段**不包含**上下文；上下文只影响
"这个被固定的版本今天是否可用"（如外部仓离线、快照被回收、局部读依赖缺失）。

### 3.2 校验顺序

实现必须按下列顺序求值，并在第一个失败处停止（错误码可定位，顺序是契约的一部分）：

1. 引用结构：`format` → 必填/字段类型 → 身份字段的禁止形式与模式（`repo`/`object`/`version`，
   含 snapshot id 的 `CURRENT`/`FALLBACK`/`latest`/`*`、object 的 chunk/卷文件名，以及 version 的
   `kind`/字段/取值）→ 顶层未知字段 → 角色/选择器/`check` 的类型、枚举与形状（`check.content_sha256`
   格式不符 → `DIGEST_FORMAT_INVALID`）。**身份错误优先于未知字段**：如 `repo` 为本机路径且同时含
   未知 `path` 字段 → `PATH_NOT_IDENTITY`（N92）；`version.kind="volume"` 且含未知字段 →
   `VOLUME_NOT_IDENTITY`；
2. 仓库：`REPO_UNKNOWN` → 可用性（外部离线 `EXTERNAL_REPO_OFFLINE`；本地未挂载
   `REPO_NOT_MOUNTED`）；
3. 版本钉：回收（`VERSION_NOT_RETAINED`）→ 快照不存在（`VERSION_NOT_FOUND`）→ 快照完整性
   （`SNAPSHOT_CORRUPT`）→ generation 钉的 unit（`UNIT_UNKNOWN`）与 generation 匹配
   （`VERSION_NOT_FOUND`）；
4. 对象：仓内不存在 `OBJECT_NOT_FOUND` → 不在固定版本中 `OBJECT_NOT_IN_VERSION`；
5. facet：显式角色存在性 `FACET_NOT_FOUND`；缺省时使用默认 facet，多 facet 且无默认
   `FACET_REQUIRED`；
6. 读取依赖（`REQUIRED_DEPENDENCY_MISSING`）与表示的可用性（图像：`IMAGE_TEXT_ONLY_VARIANT`
   / `IMAGE_MISSING_PAGE_IMAGE`）；
7. 选择器：形状 → 边界 → 对象范围/页范围 → 精度 → UTF-8/裁剪；
8. `check.content_sha256`：与所选字节比较 `DIGEST_MISMATCH`。

### 3.3 结果状态

| 状态 | 含义 |
|---|---|
| `ok` | 内容完整解析，所选字节与（若有）摘要钉一致 |
| `degraded` | 所需内容可读，但可选依赖/派生索引缺失，结果附 `missing_optional`（不阻断读取） |
| `unavailable` | 目标存在且引用合法，但今天不可用：`text_only_variant`、`missing_page_image`、`external_repo_offline`、`repo_not_mounted`、`version_not_retained`、`required_dependency_missing` |
| `partial` | **组合**级：至少一项可用、至少一项 `unavailable`；本地内容仍可读，不可用项逐项列原因 |
| `rejected` | 操作被拒绝：非法/被禁止的身份、未知目标、摘要/边界/精度/坐标系错误、损坏快照、环、策略/原子性拒绝等 |

`unavailable` **不是**"空集"或"成功"：调用方必须看到具体原因码。`rejected` **不是**
`unavailable`：前者是请求/数据有误，后者是对象暂时不可取。缓存、索引与 UI 必须保留这一
区分；不得把 `unavailable` 渲染成"未找到"或"无命中"。

## 4. 对象与 facet

### 4.1 对象

对象是逻辑节点；每个对象属于一个仓，可有零个或多个 facet。对象登记至少声明：`object`
id、`repo`、`kind`、所属 `unit`（如适用）、facet 表、默认 facet、引入快照/版本。对象 id
在仓内唯一且稳定；重命名对象 id 视为删除旧对象并新建（旧引用失效），v1 不提供别名重命名
（把同一内容提升为节点是"新对象 + 同内容 + 来源边"，不是重命名）。

### 4.2 facet

facet 是对象的一种表示：`role` + `media` + 内容字节 + 可选逻辑字节空间/跨度。同一对象的
不同 facet 是同一身份的不同表示（例如区域对象的 `ocr-text` 与 `region-image`）；facet 的
内容摘要各自独立。缺省 `facet` 字段时使用对象登记的默认 facet；对象有多个 facet 且未声明
默认 facet 时必须显式给出，否则 `FACET_REQUIRED`。

### 4.3 同一内容：页面 facet 与独立节点

允许把已有 facet **提升**为独立可标注/可引用节点：

- 提升创建**新对象**（新 object id，例如 `node-p07r01`），带 `promoted_from` 来源边
  `{repo, object, facet}`；新节点复用**同一内容**（同一摘要），不复制字节、不改原对象、
  不改原摘要。节点可带自己的属性/标注；标注挂在节点上，不改原 facet 的内容。
- **旧引用仍按原样解析**：`p07r01` 的 `ocr-text` 引用在提升前后得到同一字节与同一摘要；
  提升不改变 `p07r01` 的版本、跨度或映射。
- 节点与来源共享**同一逻辑字节空间与跨度**（`pages.tsv`、区域 `[line_start,line_end)`），
  因此 `[561,567)` 对 `p07r01` 与 `node-p07r01` 都指向 `疆域`，`line_offset=520`、
  `match_offset=561` 不变。若把文本复制到独立文件，字节空间会改变，旧偏移不再成立；
  v1 的提升必须共享字节空间（`promoted_origin`），除非新节点显式声明自己的新空间并给
  出映射（属后续扩展，v1 不定义）。
- 节点在**提升发生的快照**中开始存在；更早的快照中解析该节点得 `OBJECT_NOT_IN_VERSION`
  （不是 `OBJECT_NOT_FOUND`：对象在仓内已知，只是不在该版本）。
- 节点与来源的读取依赖相同（同一源字节）；索引只建一份逻辑条目（§4.4）。

### 4.4 索引/查询去重：一个逻辑命中只返回一次

逻辑命中身份：

```
logical_hit = (repo, resolved_snapshot, unit, space_key, start, end, needle)
```

- `space_key` 是逻辑字节空间（如 `unit-docs/pages.tsv`；仓库内按 `(repo, snapshot, unit, source)`
  唯一）；`start,end` 是命中字节区间；`needle` 是同一搜索词。
- 同一逻辑命中的多个入口（例如区域 facet 条目与提升节点条目）合并为**一条**输出：
  `canonical` 取 facet 入口（无 facet 入口时取输入顺序第一条），其余入口列入 `aliases`；
  每个 alias 给出 `entry_id`、`route`、`repo`、`object`、`facet`、`outcome` 与 `resolvable`
  （对象/facet/可解析状态）。不得重复计数、不得只保留 alias 而丢掉 canonical。校验器把解析后的
  逻辑字节空间映射（`space` 的规范字节）纳入去重 key，防止不同空间同区间误合并。
- **不同逻辑位置即使内容摘要相同也不得合并**：`p03r02`（page 3，起始 240，命中 281）与
  `p07r01`（page 7，起始 520，命中 561）是两个逻辑命中。
- 同一位置的不同搜索词（`疆域` 与别的词）是不同命中；同一词在同行的重叠命中各有不同
  `start`，也各自保留（与 `search.v2` 一致）。
- 索引是派生数据，不是对象身份。索引条目必须保留 `(repo, version, object, facet,
  selector)` 以便复核；索引损坏/过期时按 §9.3 明确降级或重建，不得把"索引没有条目"当作
  "逻辑上没有命中"（必须报告覆盖范围或回退扫描）。

## 5. 逻辑 UTF-8 字节区间

### 5.1 坐标定义

- 逻辑字节空间是**解压后**逻辑文件（例如 `payload/pages.tsv`）的原始字节；从文件开头
  **字节 0** 起算，偏移单位是**字节**，与块/分卷/压缩/物理偏移无关。
- 区间为**半开** `[start, end)`：`start` 是首字节偏移，`end` 是末字节之后的位置；`0 ≤ start
  < end ≤ 空间长度`。
- 区域对象 `ocr-text` 的字节空间是该代 unit 的 `payload/pages.tsv`；对象跨度（`span`）是
  区域表给出的 `[line_start, line_end)`（包含行前缀、文本列与行尾 CRLF）。`text-file` 的
  跨度是整个文件 `[0, len)`。`note` 的字节空间是 note 文件自身 `[0, len)`。
- 区域逻辑文本内容（facet `content`）是各行文本列以 LF 连接的 UTF-8 字节（无页号列、
  无行尾 CRLF）；它与字节空间中的 `[text_start, text_end)` 在单行区域上相同，但**坐标仍按
  字节空间**解释。跨行区域的 `content` 与原始字节中的 CRLF 不同，故 `content_sha256` 与
  原始区间摘要不同是预期的。
- 行（data row）的字节布局：`<page>\t<doc>\t<region>\t<text>\r\n`；`line_offset` 是行首
  （含页号列），`text_start = line_offset + 前缀长度`，`text_end = text_start + len(text)`，
  `line_end = text_end + 2`（CRLF）。多字节字符（中文/全角标点）每字符 3 字节。

### 5.2 与 `search.v2` 的关系

`search.v2` 的 `(page, line_offset, match_offset)` 与本规范的 `utf8-bytes` 使用**同一逻辑
字节空间**：

- `line_offset` = 命中数据行行首的字节偏移（含页号列），即该行在空间中的 `start`；
- `match_offset` = needle 首字节偏移，即 `utf8-bytes` 的 `start`；命中区间为
  `[match_offset, match_offset + len(needle))`；
- 命中必须落在该行文本列 `[text_start, text_end)` 内；`line_offset ≤ match_offset`；
- 页面/行/偏移归属：`page` 来自该行首列；`doc`、`region` 来自该行第 2/3 列与区域表；
  区域表须存在**唯一**区域满足 `line_start ≤ line_offset` 且 `line_start ≤ match_offset` 且
  `match_offset + len(needle) ≤ line_end`；否则视为区域表与文本不一致（必须拒绝，不得猜）。
- 规范样例：`line_offset=520`、`match_offset=561`、needle `疆域`（UTF-8 `E7 96 86 E5 9F 9F`）
  → page 7、docB、region `p07r01`、命中区间 `[561,567)`；`p07r01` 的行跨度 `[520,575)`、
  文本列 `[534,573)`；`match_offset - line_offset = 41`。另一处同文在 page 3 /
  `p03r02`：行首 240、命中 281、区间 `[281,287)`。page 4 缺图行 `堤堰`：行首 341、命中
  355、区间 `[355,361)`。

### 5.3 校验与拒绝

按 §3.2 顺序：`start,end` 必须是非负整数且 `start < end`（`BYTE_RANGE_INVALID`）；`end ≤
空间长度`（`BYTE_RANGE_OUT_OF_BOUNDS`）；`[start,end) ⊆ 对象 span`（`BYTE_RANGE_OUTSIDE_OBJECT`）；
`start`、`end` 都必须是空间的 UTF-8 码点边界（`BYTE_RANGE_NOT_ON_CHAR_BOUNDARY`）；最后所选
字节必须能解码为 UTF-8（`INVALID_UTF8`）。

- 例（`p07r01`，span `[520,575)`）：`[561,567)` 合法（`疆域`）；`[562,567)`、`[561,566)`、
  `[561,568)` 非边界；`[520,575)` 是整行；`[534,573)` 是文本列；`[573,575)` 是 CRLF
  （两个 ASCII 字节，合法）；`[561,573)` 是 `疆域沿革`。
- 错文档/错对象：`[561,567)` 作用于 `p03r02`（span `[240,295)`）或 `p04r02`（span
  `[341,387)`）→ `BYTE_RANGE_OUTSIDE_OBJECT`；作用在整个 `text-file` 对象上则合法（它的
  span 是整文件），但归属映射仍须给出 page 7/docB/p07r01。
- 越界：`pages.tsv` 长 771；`[780,790)` 或 `[561,780)` → `BYTE_RANGE_OUT_OF_BOUNDS`。
- 非 UTF-8 源：若空间含非法 UTF-8，区间边界检查后仍解码失败 → `INVALID_UTF8`；无选择器
  读取整个非法 UTF-8 文本 facet 同样 `INVALID_UTF8`。不得把坏字节替换成 U+FFFD 后当成功。
- 选择器与 `check` 的摘要：`check.content_sha256` 针对**所选字节** `space[start:end]`，
  不是 facet 全部内容；没有选择器时针对 facet 全部内容。区域 `ocr-text` 的内容摘要是
  区域逻辑文本的摘要（`4e15edc1…`）；`[561,567)` 的所选摘要 `sha256("疆域") = 7bdfde86f6411b561e6f7b0e2215d570436aa6ce36ae7df74e8167616487cc4c`；`sha256("疆土") = bc6c7a53…810d`。

## 6. 图像坐标、矩形、裁剪与精度

### 6.1 页图坐标空间

- 原点在**左上角** `(0,0)`；x 向右递增，y 向下递增；单位是**整数像素**；无旋转、无缩放、
  无裁剪偏移。页图宽度 `W`、高度 `H` 以像素计；坐标为整数像素索引。
- 颜色空间为 **RGB888**；内容字节是解码后的行优先 RGB 序列（每像素 3 字节，无填充、
  无 alpha），长度 `W*H*3`。图像 facet 的 `content_sha256` 是**解码后 RGB 字节**的摘要，
  不是 PNG 文件摘要；存储编码（PNG 文件摘要）属于容器层，另记，不参与内容身份。
- 例：G01 合成 `page-0007.png`（600×800）文件 SHA-256 `e2dd9863…6072`；解码 RGB 摘要
  `5448ee9a…ef55`；`page-0003.png` 文件 `d0ea948b…23bd`、RGB `2b22d7f6…aa3a`。两者不混用。

### 6.2 矩形与裁剪

- 矩形按 G01 `[x,y,w,h]` 的字段顺序；引用 JSON 写作 `{"kind":"rect-px","x":120,"y":100,
  "w":97,"h":289,"precision":"block"}`（`[x,y,w,h]` 是同一四元组）。
- 覆盖的像素是半开块：`x ≤ i < x+w`、`y ≤ j < y+h`；`w>0`、`h>0`；`x≥0`、`y≥0`；
  `x+w ≤ W`、`y+h ≤ H`。所有值必须是整数；不得用浮点/亚像素，不得向外扩一像素"凑整"。
- 裁剪字节 `crop_rgb`：按 `j = y..y+h-1` 逐行取 `page_rgb[j*W*3 + x*3 : j*W*3 + (x+w)*3]`
  并拼接；长度 `w*h*3`；`crop_rgb_sha256 = sha256(crop_rgb)`。`check.content_sha256` 配
  `rect-px` 时针对 `crop_rgb`。
- 规范样例：`p07r01` 在 `page-0007` 上的 `[120,100,97,289]` → `84099` 字节，
  `17926ba748952a9595f6a409a217c43919d389c4d83c2100d2d895ea5a86faf4`；`p03r02` 在
  `page-0003` 上的 `[120,200,97,289]` 得到**同一**摘要（两块内容相同）；外仓 `e01r01`
  在 400×320 页图上的 `[80,120,200,120]` → `72000` 字节，`928195d485a4c087…dc91`。
- 区域对象 `region-image` facet 的内容就是其区域矩形对应的裁剪字节（不另叠加矩形选择器）。
  页面矩形选择与区域图像 facet 可以命中同一内容摘要，但对象/选择身份不同（§1.2）。
- 非法：`w=0`/`h=0`/负数/非整数 → `RECT_INVALID`；`x+w>W` 或 `y+h>H` → `RECT_OUT_OF_BOUNDS`。
  坐标空间只接受左上原点/像素单位的 `space:"page-image"`（缺省即它）；`space` 取其它值（如
  `"y-up"`、`"crop"`）→ `COORDINATE_SPACE_INVALID`（N63）。v1 不定义 `origin`/`unit` 等字段：
  selector 出现未定义字段（如 `origin:"bottom-left"`）按 §2.2(2) 属未知字段 → `REF_FIELD_UNKNOWN`
  （N93），不是坐标空间错误。
- 预处理若改变几何（旋转、缩放、裁边），必须记录回到上游的变换，不能把变换后坐标当上游
  坐标；v1 的 `rect-px` 只描述**该 facet 自身页图空间**的整数裁剪，变换链是未决项（§12.3）。

### 6.3 精度等级

精度枚举：`block`（块/区域级，最粗）< `line` < `word` < `char`（最细）。每个表示声明其
**可用精度**（区域表 `precision`；G01 全部为 `block`，且 `no_character_boxes=true`）。

- 引用请求的精度不得细于表示的可用精度：可用 `block` 时只接受 `block`；请求 `line`/
  `word`/`char` → `PRECISION_NOT_AVAILABLE`。更粗的请求总是允许（若源声明 `char`，可请求
  `block`）。
- **只有块级框时，禁止声称、推断或导出字/词/行级框**。不得从块框、图像尺寸、OCR 字符数
  或文本长度推算字符矩形；不得把 `block` 改标为 `char`；不得把"裁剪图里恰好包含这两个字"
  当作字级定位。任何把细于源声明的精度写入记录/声明/标记的行为 → `PRECISION_CLAIM_VIOLATION`。
- 提升节点、超分/派生图像、页面缩放都不提升精度：它们继承/最多沿用来源的精度等级；
  `enhanced-image` 的框仍是 `block`。要获得字/词/行框，必须有新的版式/OCR 数据源并在新
  表示中声明其精度。
- 缺少 `precision` 的 `rect-px` → `PRECISION_REQUIRED`。

### 6.4 图像可用性状态

必须区分以下状态（`outcome=unavailable`，带专属 `error` 与 `reason`），不得混为"未找到/空集"：

| 状态 | 触发 | `error` | `reason` | 文本是否可读 |
|---|---|---|---|---|
| 可用 | 页图字节在固定快照中存在 | — | — | 是 |
| 纯文本版 | 固定快照是 text-only 保留变体：整棵 unit 不含页图字节 | `IMAGE_TEXT_ONLY_VARIANT` | `text_only_variant` | 是（文本 facet 正常） |
| 缺图页 | 快照声明有页图能力，但该页 `page-0004.png` 字节缺失 | `IMAGE_MISSING_PAGE_IMAGE` | `missing_page_image` | 是（`堤堰` 可检索） |
| 外仓离线 | 外部仓未挂载；引用/依赖指向外部仓 | `EXTERNAL_REPO_OFFLINE` | `external_repo_offline` | 本地内容可读；外部项不可用 |
| 本地仓未挂载 | 已知本地仓当前不可用 | `REPO_NOT_MOUNTED` | `repo_not_mounted` | 其它仓不受影响 |
| 版本未保留 | 快照曾存在但已被回收/未保留 | `VERSION_NOT_RETAINED` | `version_not_retained` | —（不得回退到新版本） |

- text-only 快照中，图像 facet 的对象**仍然存在**（逻辑上可引用），取图报 text-only，
  而不是 `OBJECT_NOT_FOUND` 或"缺图页"；缺图页只在 page-preserving 变体中报。
- 图像不可用时，文本 facet 与搜索仍正常；不能因缺图而使文本不可读。

## 7. 来源边与读取依赖

### 7.1 来源（provenance）

来源边回答"内容从哪里来"：`from`（派生/登记的对象或记录）→ `to`（来源引用，固定到
repo/object/version/摘要），附 `label`（如 `derived_from`、`promoted_from`、`composed_of`）、
`operation_ref`、记录时间与操作者。规则：

1. 来源目标**固定到内容版本与摘要**（snapshot/generation + `content_sha256`）；记录后
   **不跟随**来源的新版本/`CURRENT`。来源仓之后发布新代，不改变既有来源记录。
2. 来源可以指向**外部/离线仓**；来源记录不要求字节今天可取。外部离线时，来源仍保留
   （`source_status:"external_repo_offline"`），本地副本/本地说明仍可读。
3. 来源目标必须是**已知**的 `(repo, object, version)`；未知对象/仓/版本 → 
   `PROVENANCE_TARGET_UNKNOWN`（即使外部仓离线，也要求仓与对象在登记/固定版本中已知）。
   来源目标可暂时不可取（离线），但不得是编造的未知引用。
4. 来源边**不递归求值**：读内容不沿来源边回溯，来源环不阻塞读取；但环必须在遍历来源图时
   标记（`provenance_cycle: true` 诊断），不得无限递归。结构边（`composed_of`/`part_of`）
   的环是错误（§7.3）。夹具的 `prov-cycle-0001/0002` 构成 `p03r02 ↔ p07r01` 的 `see_also`
   来源环；P27 追踪得 `provenance_cycle=true`、`blocked=false`，且读取仍成功。
5. 来源禁止"跟随 CURRENT"或"取最新"：`follow:"current"`/`"latest"` → 
   `PROVENANCE_FOLLOW_FORBIDDEN`。

### 7.2 读取依赖（read dependency）

读取依赖回答"今天打开它需要哪些字节/对象"：`dep_id`、`kind`（`local-text`、`local-image`、
`local-note`、`external`）、`repo`、`unit`/`generation`（或 snapshot）、可选 `facet`/`source`、
`content_sha256`。**必需/可选由读取请求声明**：组合项用 `reads`（必需）与 `optional_reads`
（可选）列出依赖 id；夹具的 `world.read_dependencies[]` 只描述字节/对象，不重复存 `required`；
实现若把 `required` 存在依赖记录上，语义相同。规则：

1. 读取时求值**必需依赖**；任一必需依赖不可用 → 该读取 `unavailable`
   `REQUIRED_DEPENDENCY_MISSING`（或具体原因，如外部离线 `EXTERNAL_REPO_OFFLINE`）。
2. 可选依赖不可用不阻断读取：结果 `degraded` 或 `ok` 并附 `missing_optional`（带原因码）；
   不得把可选依赖缺失伪造成成功或静默忽略。
3. **来源与读取分离**：来源仓离线不自动使本地副本不可用；读取依赖里的 `external` 项在
   离线时不可用，而随卷保存的本地文本/图像/说明继续可读。组合可以 `partial` 打开。
4. 外部读取依赖固定到版本与摘要，不跟随来源更新；外部仓解除挂载后，本地仓仍可打开、检索、
   读取本地内容；依赖清单里仅外部项标记不可用。
5. 缺卷/缺块导致的必需依赖缺失必须点名（`REQUIRED_DEPENDENCY_MISSING` 或对应存储错误），
   不得返回空集/静默成功。

### 7.3 结构边、重复引用与环

- 有序组合（`composed_of`/编排列表）保留**顺序、重复与局部注释**：同一对象可多次出现，
  每次可带不同标注；重复引用不是环，也不得去重掉。重排/复制组合不改源对象字节与摘要。
- 结构引用（`composed_of`、`part_of` 及有序组合中的结构项）必须有向无环；自引用或任意长度环
   → `REFERENCE_CYCLE`；目标未知 → `REFERENCE_UNKNOWN`。`promoted_from` 是来源边而非结构边，
   按 §7.1 不递归求值（环只标记，不阻塞读取）。
- 遍历按调用方预算进行：`max_depth` 为最大边数，可选 `max_nodes` 为最大节点访问数（含重复
  到达）；实现可用递归或显式栈，但必须有深度上界；超出任一预算 → `DEPTH_BUDGET_EXCEEDED`
  （N69、N96）。不得无限展开或截断后谎称完整；重复到达同一节点（菱形）保留各路径，不视为环。

## 8. 外部导入与插件单次调用

### 8.1 同一登记路径

外部工具导入（`external_import`）与插件单次调用（`plugin_single_call`）必须走**同一条**
登记路径、产出**同形**记录（`holo.derivation.v1`），只有 `operation.kind`、操作名与执行器不同：

```json
{
  "format": "holo.derivation.v1",
  "id": "der-0002",
  "output": {"object": "enh-b", "facet": "enhanced-image",
             "content_sha256": "<64 hex>", "width": 2, "height": 2},
  "inputs": [{"ref": {"format": "holo.object-ref.v1", "...": "..."},
              "content_sha256": "17926ba7…faf4"}],
  "operation": {"kind": "plugin_single_call", "name": "enhance-x",
                "model": "synth-up-1", "params": {"scale": 2}},
  "actor": "user-a",
  "recorded_at": "2026-12-17T00:00:00Z"
}
```

必须记录：输入版本（每个 input 的引用 + 输入内容摘要）、操作（kind/name）、模型与参数
（`model`、`params`；无模型时显式为 null）、输出对象/facet 与输出内容摘要、来源边与
执行者/时间。`params` 是操作参数的可复现描述；其摘要可另算，但不得替代原参数记录。
输出对象**不覆盖**输入对象或既有输出；内容持久化与对象登记分离。

### 8.2 显式单次调用

- 只有**显式**的导入/单次调用请求才产生新结果；打开仓库、恢复分卷、解析引用、搜索、
  组合、读取都**不得**自动调用插件或触发生产。内核不提供流程描述、触发条件、排队、重试、
  定时执行或模型选择。
- 记录里出现 `trigger`/`auto`/`schedule`/`on_open` 等自动触发字段，或 `pipeline`/`steps`
  等编排字段 → `AUTO_TRIGGER_FORBIDDEN` / `ORCHESTRATION_FORBIDDEN`。
- 一次显式调用计一次；调用计数只在显式调用时增长。读取既有结果不增加调用计数。夹具 P28
  验证插件已安装时显式 `invoke` 计 1 次、随后读取既有结果仍为 1 次；P26 验证全部读取/组合/
  派生用例共享调用计数为 0。
- 插件卸载后，已登记的结果、派生记录与来源边仍可解析/读取（不依赖插件）；只有**再次
  显式调用**才需要插件，插件缺失 → `PLUGIN_NOT_INSTALLED`。

### 8.3 去重与同图两路径

- 内容按 `content_sha256` 去重：相同输出字节只存一份（`stored_copies = 1`），可由多个
  对象/记录共享；**来源不因去重丢失**：每条路径各留一条派生记录与来源边。
- 同一输入图经外部导入与插件单次调用得到相同输出时：输出摘要相同；可以是一个输出对象
  （两条来源）或两个共享摘要的输出对象（各自来源）。两种形态都必须：两条派生记录可查、
  输入版本/操作/模型/参数/输出摘要逐项可查、可按输出摘要反查全部派生；不得只留最后一条
  或覆盖前一条。
- 输入对象保持不可变；增强结果不能覆盖原图；去重不合并对象身份，也不合并派生记录身份。

### 8.4 失败原子性与不完整状态

- 一次登记写入内容 blob、输出对象、派生记录与来源边，必须**原子提交**：要么全部可见，
  要么全部不可见。中断/失败后只允许"旧态完整"或"新态完整"；不得留半条记录。
- 任何"对象已写入但派生记录缺失"或"派生记录存在但输出字节/对象缺失"的状态都不是成功；
  引用到这种半态对象必须拒绝 `INCOMPLETE_DERIVATION_RECORD`，不得按普通对象返回字节或
  空内容。失败尝试的对象/记录不得出现在可见对象表、索引或读取结果中。
- 同一 `derivation.id` 以不同输出摘要再次登记 → `DERIVATION_CONFLICT`；相同摘要的重复
  登记按 §8.3 处理（保留来源或明确幂等），不得静默覆盖。
- 写入失败必须保留旧态并返回 `ATOMIC_WRITE_FAILED`（或具体错误）；清理临时产物，
  不得把 `.tmp`/半写 blob 暴露为可解析对象。

## 9. 旧数据映射与兼容

旧格式**只读路径继续保留**；下列映射是适配层，不要求重写旧数据。**"能引用"与"能从旧
格式直接得到稳定身份"是两件事**：旧格式多数只提供存储定位/内容摘要，不提供对象/facet/
快照登记；没有登记时不得把路径或摘要冒充对象身份。

### 9.1 格式映射

| 旧格式/数据 | 现有内容 | 在 v1 引用下的表达 | 不可表达/必须拒绝 | 现状（G02） |
|---|---|---|---|---|
| `.holoset` 清单 v1（`objects{path:{chunk,offset,length}}`） | 路径→块内位置；对象内容无明确摘要表 | 对象内容可作为 facet 字节的来源；块内偏移是**读取定位**，不是身份或逻辑偏移 | 路径本身不是 object id；chunk/part 不是身份；v1 没有 facet/快照/来源概念 | verify 只读可用（`H01/H02/H33/H34`）；`cat` 不校验摘要/版本（`H04/H44c`） |
| `.holoset` 清单 v2 + `blobs`/`objects{path:sha}` | `sha256` 内容寻址；路径→blob | 摘要可直接作为 facet 内容钉；`blobs` 是去重后的字节存储 | `objects` 的 path 仍不是对象身份；清单无 facet/快照/来源；同内容多对象只能靠外部登记 | 去重/verify 基础可用（`H07/H08/H35/H36`）；清单 `chunks[].sha256`/`codec` 未校验（`H27/H28`）；重复 path 写出非法清单（`H51`、D2） |
| 块 v1/v2、codec 0/1 | 存储编码与逻辑字节 | 逻辑偏移/摘要一律按**解压后字节**；codec 是存储层 | 未知 codec/未知块版本不得当逻辑字节；codec1 未接入时读取必须拒绝而非返回压缩帧 | codec1 缺功能，`cat/read_at` 返回 zstd 帧（`H10/H46/H47`）；未知 codec/version 读取不拒绝（`H12/H14/H16`） |
| `store` 节点 `nodes.jsonl`、边、props | node id、props、edges | node id 可登记为 object id；props/edges 映射为对象属性/结构边；文本 facet 由节点文本提供 | 仅 node JSONL 不含 facet/快照/来源/读取依赖；索引不是身份 | node/edge/props 读写已实现；无 facet/对象登记（M4.1 缺口） |
| 文本索引 `text.meta` v5、段文件、旧 `text.jsonl` | 派生倒排/位置 | 索引只用于定位 `(page/line/match)`，命中仍须回到文本字节/对象解析 | 索引条目不定义对象身份；索引缺失/过期/损坏不得当作"无命中"；旧 `text.jsonl` 无条目计数/逐行摘要，整行截断不可检测 | v5 可用；v3/v4/v99 显式 stale+扫描降级；旧 `text.jsonl` 未知/缺失 version 被信任、坏行静默少报（`I24–I36`、`L09–L23`，D11/D14）——**A01/B02 强制输入** |
| `props.jsonl` v1 | 派生属性索引 | 可重建的加速层 | 版本未知/缺失时被信任会给出错误属性结果 | v99/缺失/v0 被信任（`I18/I19`、SW21）——B02 |
| 受管快照 `FORMAT`、清单 v1/v3、`CURRENT`/`FALLBACK`、`retain/`、`readers/` | 代际发布、回退、保留、租约 | snapshot/版本可映射为 v1 的 snapshot 钉；对象身份/来源/读取依赖由对象登记补足 | **`CURRENT`/`FALLBACK` 不是身份**；未知 FORMAT/清单版本不得被当作当前代；v1 清单缺 `index_definition_id` 不能 verify/rebuild | v3 发布/回退/保留/租约/回收已实现；未知 FORMAT 在 current/list/rollback/retain/unretain/reclaim 预览未拒绝（`S21/S66–S70/S85`）；v1 最小清单 verify/rebuild 缺口（`S10/S10b`）；清单 v2/v99 retain/预览缺口（`S73–S84`）——C/D/B |
| unit `CURRENT`、`gen-*`、`pages.tsv`/`regions.tsv`（G01 合成样张） | 内容版本、逻辑文本、块级矩形 | `unit@gen` 即内容版本；`pages.tsv` 是逻辑字节空间；区域行映射为 region 对象与 span；`rect` 即 `[x,y,w,h]`；`precision=block` | `CURRENT` 是可变指针；`g01.unit.v1` 是合成夹具约定、**不是产品格式**；`regions.tsv` 的正式 schema 归 A03；G01 的 `content_sha256` 是组合摘要（§9.2），不是对象身份 | G01 金样与 oracle 已通过；产品侧区域表/取图/对象层尚未实现（A02/A03/A05） |
| 表 schema `table.json`、CSV/TSV | 表/行数据 | 表节点可登记；行节点仅在提升时；表体 facet 字节 | 表/行不是稳定引用直到登记；v99 schema 不得被接受 | v99/缺失/v0 被接受（`T02/T05`、SW25）；无 `blobs` 虚拟表（`T07`） |
| `.holo`（store-only ZIP） | unit 归档 | 归档是某一代的快照；解包后可按 unit 代/区域映射 | 归档内路径不是对象身份；不引入压缩 | 现有 20 PASS；M4 未重跑端到端 |
| SQL 虚拟表 `nodes/edges/blobs` | 查询面 | `blobs` 可提供内容摘要查询，但**不是**对象身份 | 不新增 `blobs` 身份语义；`SELECT id FROM blobs` 当前不存在 | 无 `blobs` 表（`T07`）——M4.1/A02 |

### 9.2 G01 合成金样的对应（可公开的对照值）

| G01 字段/值 | v1 对应 |
|---|---|
| `content_version = "unit-docs@gen-0003"` | generation 钉 `{"kind":"generation","unit":"unit-docs","generation":"gen-0003"}` |
| `region = "p07r01"`、`doc = "docB"`、`page = 7`、`local_page = 3` | object `p07r01`；page/doc/region 归属由文本行与区域表导出 |
| `line_offset = 520`、`match_offset = 561` | `p07r01` 的 span `[520,575)`；`utf8-bytes [561,567)`；命中 `疆域` |
| `regions.tsv` 的 `x,y,w,h = 120,100,97,289`、`precision=block` | `rect-px` 的 `[120,100,97,289]`、`precision:"block"` |
| `text_sha256 = 4e15edc1…` | `p07r01`（及 `node-p07r01`）`ocr-text` 的 `content_sha256` |
| `crop_rgb_sha256 = 17926ba7…faf4` | `region-image` 内容摘要 / `page-0007` 上 `rect-px [120,100,97,289]` 的所选摘要 |
| `content_sha256 = e5ce8a40…a314`（page-preserving）/`e83fd7bc…`（text-only） | 区域**组合摘要** `sha256(canonical_json({"ocr_text":…,"crop_rgb_sha256":…或 null}))`；是对象内容集合摘要，**不是**对象身份；v1 的 `check` 只钉 facet/所选字节摘要，组合摘要可另作记录 |
| `AVAILABILITY`：`available`/`text_only_variant`/`missing_page_image`/`external_repo_offline` | §6.4 的 `ok`/`unavailable` 及对应 `error` 码 |
| `sources` 与 `read_dependencies` 分离 | §7.1 来源边（固定版本+摘要）与 §7.2 读取依赖（必需/可选） |
| `album-01` 重复项、`album-02` 重排 | §7.3 重复引用保留、重排不改源；结构遍历无环 |

### 9.3 旧格式只读与拒绝/降级规则

- 旧格式的只读入口保留：v1/v2 块与清单、旧 `text.jsonl`/`text.meta`、props v1、表 v1、
  受管快照可读路径不得因 M4 新格式而失效；新写入路径不得破坏旧读者可读性（回退矩阵由
  B/C/D 卡定义）。
- **未知版本、未知 codec、坏段、坏行不得被静默当作成功/空集**：
  - 未知版本/格式/清单版本：拒绝并带出实际版本；不得猜测；
  - 未知 codec：拒绝，不得返回压缩/错位字节；
  - 坏段/坏摘要/截断：可证明的派生数据（如文本索引）可显式 `stale`/`degraded` 并回退扫描，
    但必须报告降级；不可证明的数据（对象字节、快照清单）必须拒绝；
  - 旧 `text.jsonl` 缺 version/坏行：必须拒绝或明确标记不可信并重建；不得继续报 `valid`；
    整行截断因无计数/逐行摘要不可检测，只能重建索引或报告覆盖不完整（不得声称全库零命中）。
- 以上在 G02 中未满足的项属于**产品缺口**；A01 只定义要求，不改实现（§9.4）。

### 9.4 产品缺口与规范要求的关系（不宣称已实现）

本规范**不表示**现状实现已满足：`evidence/G02/result.md`（候选 `06322b88…`）记录的
**65 项 strict mismatch + 2 项"记录实际"缺口 + 6 项格式限制**，以及 7 类未拒绝路径、
v2/v99 保留/预览缺口、重复路径写入、`read_entry` 坏摘要、宿主 `read_at` 逻辑偏移、
旧 `text.jsonl` 版本/坏行等，都是 A01/B01/B02 及后续卡的**强制输入**。与本规范直接相关的
关键缺口（逐项以 G02 为准）：

1. `.holoset` 读取路径不校验 codec/version/kind/摘要；清单 `chunks[].sha256`/`codec` 未校验；
   codec1 未接入；parts 未实现；同 stem 重打包覆盖旧块；`gc` 的引用集合不可信；
2. 宿主 `read_at` 只读 unit 根普通文件，无分块/解压/逻辑偏移路径；`blobs` SQL 表不存在；
3. `props.jsonl`、`table.json`、旧 `text.jsonl` 的未知版本/坏行未拒绝；快照未知 FORMAT/
   清单版本在若干入口未拒绝；`holoset-cat/gc` 忽略 `kind`；
4. 对象/facet/来源边/读取依赖/区域映射/取图/外部导入/单次调用均**未实现**（M4.1 范围）；
   A02–A05 按本规范实现，不得把 G02 的"盘点通过"当作产品通过。
5. 索引去重、快照保留/回收的新语义需在 A04/C/D/E 实现；本规范只固定接口边界。

## 10. 所有权、生命周期与失败原子性

### 10.1 所有权

| 实体 | 所有者/写入者 | 说明 |
|---|---|---|
| 仓身份与登记表 | 工作区/仓登记（实现归 C/D 与 A02） | 仓名唯一；挂载 root 是配置，不是身份 |
| 对象与 facet 登记 | 仓的对象登记（A02） | 对象 id 稳定；内容字节可按摘要共享 |
| 内容字节/blob | 仓或本机内容池（D15） | 共享只改存放位置，不合并对象身份/历史/权限 |
| 快照 | 仓（发布/回退/保留/回收） | 不可变；新状态新快照；`CURRENT` 只是指针 |
| 引用/组合 | 包含它的文档/仓（组合归组合仓） | 引用不改源对象；续用固定版本 |
| 来源边/派生记录 | 登记操作（只追加） | 不可变；去重不删来源 |
| 读者租约/写锁 | 打开受管根的读者/写者 | 读者按句柄；写者互斥（ADR-0018） |

### 10.2 可解析条件与保留

- 引用可解析当且仅当：仓已知且可用；固定快照（或 mounted 快照中的 unit@generation）存在
  且完整；对象在该版本中；facet/选择器有效；所选字节可读；`check`（若有）匹配。
- **引用本身不强制保留**：是否保留快照由保留策略/显式 retain 决定；引用不会因"有人引用"
  自动延长保留期。需要长期可解析的引用必须固定 snapshot（或内容摘要）并确保该快照被
  保留；快照被回收后引用报 `VERSION_NOT_RETAINED`，不得静默改绑到新版本。
- 保留（retain）、回退目标、读者租约、CURRENT、**跨仓/外部已知引用**都是回收保护的输入；
  引用集合不确定时禁止物理删除（§10.3）。
- 搬迁/重分卷/换 root：仓名、对象 id、快照 id、内容摘要不变；新物理布局产生新快照（或
  同一内容的新打包），旧快照保留则旧引用照常解析；替换 root 不需要改写引用。重分卷只改
  块/part 布局与容器，不得改逻辑字节/偏移/摘要。

### 10.3 删除与回收

- 对象/快照/字节只允许**显式**回收；默认只预览，预览不构成删除授权（ADR-0018）。执行
  必须在写锁内重新判定并深验。
- 物理删除前必须能确定**引用集合**：至少检查本仓引用/组合/派生记录、跨仓登记引用、
  保留标记、读者租约、写锁，以及清单/索引的完整性。以下任一成立即**禁止物理删除**：
  - 任一相关仓离线/未挂载，且可能持有对目标的引用（默认保守）；
  - 快照清单/对象登记损坏、缺失或版本未知，无法证明引用集合；
  - 索引/对象表自相矛盾，或引用目标未知/无法解析；
  - 目标被 CURRENT、FALLBACK、显式保留、读者租约、写者锁或任一已知引用固定。
  拒绝码：`REFERENCE_SET_UNCERTAIN`、`SNAPSHOT_PROTECTED`、`READER_LEASE_ACTIVE`、
  `WRITER_LOCKED`。
- 单仓单清单的 `holoset-gc` 不能证明共享池/跨仓引用安全；不得把单清单 GC 套用到共享池
  （D15）。引用集合不确定时保留字节，宁可泄漏不可误删。
- 删除进行中的中断：先移入垃圾命名空间（如 `trash-*`）再删除；重试完成清理；半删状态
  不得被当作"代仍可用"或"代已不存在"的静默成功。

### 10.4 读者/写者与并发

- 读者打开时在写锁内登记租约；回收在同一锁内判定，保证读者要么在判定前可见、要么在删除
  后打开，不存在"已打开但被删"的窗口。读者关闭只解除自己的租约。
- 写者互斥；写者不偷锁；崩溃遗留锁需人工确认（ADR-0018）。读者从不看到半发布状态。
- 按 snapshot 打开不读取 `CURRENT`；写者切换 `CURRENT` 不影响已固定 snapshot 的读者与
  引用。预览只是快速检查，执行必须在锁内重新深验。

### 10.5 写失败与中断

- 快照/清单/对象登记采用**先写临时、后原子替换**、清单最后的发布顺序；任何时刻对外只
  存在"旧态完整"或"新态完整"。中断可留孤儿块/临时文件，但不得留半成品清单或半条登记。
- 引用解析/读取只接受完整快照；不完整/校验失败的快照 → `SNAPSHOT_CORRUPT`；不得用其
  部分文件拼出结果。
- 失败必须返回非零/错误码（`ATOMIC_WRITE_FAILED` 等）并保留旧态；不得用 `.tmp` 或残留
  staging 冒充新快照。恢复后旧快照仍可读。

## 11. 错误码与状态枚举

错误码是**稳定机器可读字符串**（大写字母、数字与下划线；控制面 JSON/日志/测试共用）。ABI 4 的
数值错误码不受影响；若将来新增 ABI op 携带引用错误，另写映射，不得改本文语义。

### 11.1 错误码表

| 码 | 类别 | 默认结果 | 触发 |
|---|---|---|---|
| `REF_FORMAT_INVALID` | 格式 | rejected | `format` 缺失/非字符串 |
| `UNKNOWN_REF_VERSION` | 格式 | rejected | `format` 非 `holo.object-ref.v1` |
| `REF_FIELD_REQUIRED` | 格式 | rejected | 缺少必填字段（或 `check` 缺 `content_sha256`） |
| `REF_FIELD_UNKNOWN` | 格式 | rejected | 引用/version/facet/selector/check 出现未知字段（含 selector `origin`/`unit`，N93） |
| `REF_TYPE_INVALID` | 格式 | rejected | 字段类型错误 |
| `REPO_ID_INVALID` | 身份 | rejected | `repo` 不匹配模式且不属于禁止形式 |
| `OBJECT_ID_INVALID` | 身份 | rejected | `object` 不匹配模式且不属于禁止形式 |
| `PATH_NOT_IDENTITY` | 身份 | rejected | 本机/相对路径充当 repo/object/version/selector（含同时带未知字段时身份码优先，N92） |
| `URL_NOT_IDENTITY` | 身份 | rejected | URL 充当身份 |
| `VOLUME_NOT_IDENTITY` | 身份 | rejected | 卷/块/chunk/`.holoset` 文件名充当 repo/object/version/selector（`*.chunk`、`*.part-*`、`*.holoset`，N88–N91） |
| `PART_NOT_IDENTITY` | 身份 | rejected | part 名充当身份 |
| `CURSOR_NOT_IDENTITY` | 身份 | rejected | 调用游标充当身份 |
| `MUTABLE_CURRENT_FORBIDDEN` | 身份 | rejected | `CURRENT`/`FALLBACK`/`latest`（含大小写）/`*` 充当 snapshot id、generation 或 `version.kind`（N83–N87） |
| `VERSION_KIND_FORBIDDEN` | 身份 | rejected | `version.kind` 不在 `{snapshot, generation}` |
| `GENERATION_ID_INVALID` | 身份 | rejected | generation 不是 `gen-NNNN` |
| `SNAPSHOT_ID_INVALID` | 身份 | rejected | snapshot id 不符合模式且不属 `CURRENT`/`FALLBACK`/`latest`/`*` |
| `FACET_ROLE_UNSUPPORTED` | 格式 | rejected | 角色不在 v1 枚举 |
| `FACET_MEDIA_MISMATCH` | 格式 | rejected | `media` 与角色不符 |
| `SELECTOR_KIND_UNSUPPORTED` | 格式 | rejected | 选择器种类不在 v1 枚举 |
| `SELECTOR_NOT_ALLOWED_FOR_FACET` | 格式 | rejected | 选择器不适用于该 facet |
| `REPO_UNKNOWN` | 目标 | rejected | 仓不在登记表 |
| `REPO_NOT_MOUNTED` | 可用性 | unavailable | 本地仓已知但未挂载 |
| `EXTERNAL_REPO_OFFLINE` | 可用性 | unavailable | 外部仓离线/未挂载 |
| `VERSION_NOT_FOUND` | 目标 | rejected | 快照 id 不在仓；或 mounted 快照无该 `unit@gen` |
| `VERSION_NOT_RETAINED` | 可用性 | unavailable | 快照已回收/未保留 |
| `UNIT_UNKNOWN` | 目标 | rejected | generation 钉的 unit 在 mounted 快照未知（非法 unit id 也归此码） |
| `SNAPSHOT_CORRUPT` | 完整性 | rejected | 快照源摘要/清单校验失败 |
| `OBJECT_NOT_FOUND` | 目标 | rejected | 对象不在仓登记 |
| `OBJECT_NOT_IN_VERSION` | 目标 | rejected | 对象不在固定快照/版本（如提升前/派生登记前） |
| `FACET_NOT_FOUND` | 目标 | rejected | 合法角色不在对象 facet 表 |
| `FACET_REQUIRED` | 目标 | rejected | 多 facet 且未声明默认、未指定 facet（N94；单 facet 无默认时取该 facet） |
| `BYTE_RANGE_INVALID` | 区间 | rejected | 非整数/负/`start≥end` |
| `BYTE_RANGE_OUT_OF_BOUNDS` | 区间 | rejected | `end >` 空间长度 |
| `BYTE_RANGE_OUTSIDE_OBJECT` | 区间 | rejected | 区间不在对象 span 内（错对象/错文档） |
| `BYTE_RANGE_NOT_ON_CHAR_BOUNDARY` | 区间 | rejected | `start`/`end` 不在 UTF-8 码点边界 |
| `INVALID_UTF8` | 区间 | rejected | 空间/所选字节/文本 facet 非合法 UTF-8 |
| `DIGEST_FORMAT_INVALID` | 摘要 | rejected | `check.content_sha256` 非 64 位小写 hex |
| `DIGEST_MISMATCH` | 摘要 | rejected | 所选字节/内容摘要与 `check` 不符（含错版本） |
| `RECT_INVALID` | 图像 | rejected | x/y 负、w/h≤0、非整数 |
| `RECT_OUT_OF_BOUNDS` | 图像 | rejected | `x+w>W` 或 `y+h>H` |
| `COORDINATE_SPACE_INVALID` | 图像 | rejected | `space` 取值不是 `page-image`（`origin`/`unit` 等未定义字段属 `REF_FIELD_UNKNOWN`，N63/N93） |
| `PRECISION_REQUIRED` | 精度 | rejected | `rect-px` 缺 `precision` |
| `PRECISION_NOT_AVAILABLE` | 精度 | rejected | 请求精度细于表示可用精度（未知 `precision` 字符串亦归此码；schema 同时拒绝枚举外值） |
| `PRECISION_CLAIM_VIOLATION` | 精度 | rejected | 记录/声明声称细于源（仅块框却称字/词/行框） |
| `IMAGE_TEXT_ONLY_VARIANT` | 可用性 | unavailable | 在 text-only 快照取图 |
| `IMAGE_MISSING_PAGE_IMAGE` | 可用性 | unavailable | 页图字节缺失（缺图页） |
| `REQUIRED_DEPENDENCY_MISSING` | 依赖 | unavailable | 必需读取依赖不可用 |
| `DEPENDENCY_UNKNOWN` | 依赖 | rejected | 读取依赖 id 未登记（N95） |
| `REFERENCE_CYCLE` | 图 | rejected | 结构边自环/环 |
| `REFERENCE_UNKNOWN` | 图 | rejected | 结构引用目标未知 |
| `DEPTH_BUDGET_EXCEEDED` | 图 | rejected | 遍历超调用方预算 `max_depth`/`max_nodes`（N69、N96） |
| `PROVENANCE_TARGET_UNKNOWN` | 来源 | rejected | 来源目标未知（仓/对象/版本） |
| `PROVENANCE_FOLLOW_FORBIDDEN` | 来源 | rejected | 来源跟随 CURRENT/latest/* |
| `REFERENCE_SET_UNCERTAIN` | 回收 | rejected | 引用集合无法确定，禁止物理删除 |
| `SNAPSHOT_PROTECTED` | 回收 | rejected | 目标是 CURRENT/FALLBACK/保留/被引用 |
| `READER_LEASE_ACTIVE` | 回收 | rejected | 存在在读租约 |
| `WRITER_LOCKED` | 并发 | rejected | 写者持有锁 |
| `ATOMIC_WRITE_FAILED` | 原子性 | rejected | 写入/替换失败；旧态保留 |
| `SNAPSHOT_INCOMPLETE` | 完整性 | rejected | 快照发布未完成/不完整 |
| `INCOMPLETE_DERIVATION_RECORD` | 原子性 | rejected | 对象/字节与派生记录半态 |
| `DERIVATION_CONFLICT` | 原子性 | rejected | 同一 derivation id 冲突摘要 |
| `AUTO_TRIGGER_FORBIDDEN` | 策略 | rejected | 自动触发/定时/on_open 等字段 |
| `ORCHESTRATION_FORBIDDEN` | 策略 | rejected | pipeline/steps 等流程编排字段 |
| `PLUGIN_NOT_INSTALLED` | 策略 | unavailable | 显式调用所需插件未安装（读既有结果不需要） |

旧格式/存储层已有错误（未知 codec、未知清单版本、坏块、坏段、`manifest is not valid
JSON` 等）继续按其格式规范/实现错误处理；本表不重定义，也不把它们降级为通用
`rejected`。它们必须被映射为**明确错误或明确降级**，不得静默成功（§9.3）。

### 11.2 状态枚举

- **解析结果**：`ok` / `degraded` / `unavailable` / `rejected`；组合级另用 `partial`。
- **可用性原因**：`text_only_variant`、`missing_page_image`、`external_repo_offline`、
  `repo_not_mounted`、`version_not_retained`、`required_dependency_missing`。
- **facet 精度**：`block`、`line`、`word`、`char`（§6.3）。
- **保留变体**：`text-only`、`page-preserving`（G01 的两种）；其它变体名由仓声明，但不得
  把"缺图页"与"无图变体"混为一类。
- **快照状态**（生命周期）：`committed`（完整可读）、`reclaimed`（已回收）、`incomplete`
  （发布未完成）、`corrupt`（校验失败）。只有 `committed` 可解析。
- **登记结果**：`committed` / `failed`；失败尝试的可见对象/记录/来源均为空。
- **索引状态**（派生，兼容旧格式）：`valid` / `stale` / `degraded`；`stale`/`degraded` 必须
  带原因，且不得被当作全库完整结果。

## 12. 版本与兼容矩阵

### 12.1 v1 支持范围

| 项 | v1 支持 | 拒绝 |
|---|---|---|
| 引用格式 | `holo.object-ref.v1` | 其它 `holo.object-ref.*` → `UNKNOWN_REF_VERSION` |
| 版本钉 | `snapshot`、`generation`（`gen-NNNN`） | `volume`/`part`/`path`/`url`/`cursor`/`current` 等专属码；snapshot id `CURRENT`/`FALLBACK`/`latest`（含大小写）/`*` → `MUTABLE_CURRENT_FORBIDDEN`；object 的 chunk/卷文件名 → `VOLUME_NOT_IDENTITY`；其它 `VERSION_KIND_FORBIDDEN` |
| facet 角色 | `ocr-text`、`text-file`、`note`、`region-image`、`page-image`、`enhanced-image` | 其它 → `FACET_ROLE_UNSUPPORTED` |
| 选择器 | `utf8-bytes`、`rect-px`（`precision∈{block,line,word,char}`，`space` 仅 `page-image`） | 其它 → `SELECTOR_KIND_UNSUPPORTED`；错配 → `SELECTOR_NOT_ALLOWED_FOR_FACET` |
| 摘要 | `sha256`（64 小写 hex） | 其它格式 → `DIGEST_FORMAT_INVALID` |
| 规范编码 | §2.3 的 canonical JSON | 非规范编码不得作为持久/交换形式；可解析但非规范必须在写入前规范化 |
| 派生记录 | `holo.derivation.v1` | 未知字段/trigger/pipeline 按 §8/§11 拒绝 |
| 旧格式 | 只读保留（§9） | 未知版本/未知 codec/坏数据按 §9.3 拒绝或明确降级 |

### 12.2 与既有 ABI/格式的关系

- **ABI 4**：不变更结构体/op/错误码；引用是控制面 JSON。`search.v2` 的 `line_offset`/
  `match_offset` 与本规范 `utf8-bytes` 共用逻辑字节空间（§5.2）。`HoloCall.cursor` 仍只是
  单次调用游标，不得进入引用。
- **unit 格式 v1**：`CURRENT`/`gen-*` 仍按 `unit-format-v1.md`；引用固定 generation 或
  snapshot，不读 `CURRENT`。G01 的 `g01.unit.v1` 是合成夹具约定，不是 unit 产品格式。
- **ADR-0015/0017**：node/facet/edge 模型与 `.holoset` 块/清单是承载；块/part/字节偏移是
  存储层；内容摘要与逻辑偏移遵循 ADR-0017（解压后逻辑偏移）。v1/v2 清单映射见 §9.1。
- **ADR-0018**：保留/回退/读者租约/回收规则沿用；本规范补充"引用集合不确定禁止物理删除"
  与"引用不强制保留"的语义。跨仓共享池（D15）与历史策略（D18）不在本规范实现。
- **ADR-0016**：流式/分块与 `cursor` 语义不变；引用不参与流式续取。
- **存储层**：`holoset`/`store` 的版本/摘要/边界校验由 B01/B02 按各自格式规范实现；
  本规范只规定对象/引用层必须看到的结果（明确拒绝或显式降级）。

### 12.3 未决问题（不隐藏）

1. **对象/快照登记格式与存储位置**：A02 定义对象/facet/来源/读取依赖的落盘格式；本规范
   只固定逻辑字段与语义。快照 id 的分配规则（`snap-NNNN` 或内容派生）与仓级/unit 级
   粒度待 A02/C 定稿；v1 允许单 unit 仓的 snapshot 只含一个 unit。
2. **区域表正式 schema**：A03 定义（字段、精度声明、多行区域、与 pages.tsv 的一致性）；
   A01 固定坐标/精度/边界契约与 G01 对照值，不冻结 `regions.tsv` 的文件名/字段。
3. **提升节点的 id 分配与属性**：A02/A04 决定；v1 要求 `promoted_from`、同内容、同字节
   空间、旧引用不变、索引去重。
4. **跨仓引用发现与共享池 GC**：C/D 实现；需要引用登记/查询接口才能在"引用集合确定"时
   回收。v1 明确：不确定即拒绝。
5. **保留策略（D18）下的引用语义**：引用不自动保留；保留/回退/读者保护由 C/D 定；快照
   回收后旧引用报 `VERSION_NOT_RETAINED`。
6. **索引绑定与去重实现**：E01 定义索引清单/覆盖范围；A01 固定"逻辑命中身份"与去重
   规则、`aliases` 语义；索引构建如何记录 facet/节点别名由 E/A03 定。
7. **派生图像的几何变换链**：v1 `rect-px` 只描述当前页图空间的整数裁剪；旋转/缩放/裁边
   的变换记录格式留给 A05/后续 ADR。派生阶段禁止把变换后坐标当上游坐标。
8. **媒体类型扩展**：v1 只支持 UTF-8 文本与 RGB888 图像；灰度、alpha、音频、PDF 等介质
   与压缩/裁剪算子留给后续版本；未知角色/媒体拒绝。
9. **外部仓库引用**：v1 只能引用已登记仓库中的对象/版本；非 Holotheca 外部来源以来源
   记录中的文字/摘要描述（无 URL 身份）。外部来源的在线拉取/认证不在本规范。
10. **错误码到 ABI 数值码的映射**：仅在将来新增携带引用的 ABI op 时定义；v1 不变更 ABI。
11. **多仓命名空间/仓重命名**：v1 仓名不可变；重命名视为新仓 + 迁移登记（未定义）；跨仓
    同内容共享字节不合并身份（D15）。
12. **G01 组合摘要（`content_sha256`）是否成为正式对象内容集合摘要**：v1 暂列为可记录值，
    不作为引用身份或 `check` 的默认语义；A02 可决定是否正式化。
13. **旧格式中无法稳定引用的对象**：无对象/facet 登记的 `path→blob`、持久化游标、
    `CURRENT` 指针不能直接表达为 v1 引用；适配层需登记后才能引用。迁移工具与批量登记
    方案待 B/C/A02 定。

## 13. 夹具、校验入口与下游消费

- **夹具**：`tests/fixtures/object-refs.json`（自包含；嵌入 G01 合成字节的 base64 副本与
  世界模型；**30 个正例、96 个反例、49 个辨别力自测**（9 个对照 + 40 个变体）；G01 对照值；
  无真实语料/原 PDF/受限内容）。attempt-2 新增：snapshot `CURRENT`/`FALLBACK`/`latest`（含大小写）/
  `*` 与 object chunk/卷文件名的专属拒绝（N83–N91、自测变体）、`未知字段+路径 repo → PATH_NOT_IDENTITY`
  （N92）、selector `origin` 未定义字段 → `REF_FIELD_UNKNOWN`（N93）、`FACET_REQUIRED`（N94）、
  `DEPENDENCY_UNKNOWN`（N95）、`max_nodes` 预算（N96）、来源环标记（P27）、显式调用计数（P28）、
  P18 alias 元数据、`promoted_from.repo`、组合 `degraded`（P29）与必需依赖缺失（P30）。
- **校验入口**：`python -B tests/check_object_refs.py`（默认 `verify`）。它读取夹具，
  用自带的最小 PNG 解码器/TSV 解析器**独立重算**摘要、偏移、裁剪与 G01 对照值；验证全部
  正例与反例；并内置**辨别力自测**：对正例施加篡改/偏移/换卷名/换路径/坏摘要/未知版本/
  游标/禁止身份/形状等变体，断言检测器逐一识别（造一个应失败的输入必须失败）。退出码：`0`
  全部通过；`1` 有断言失败；`2` 夹具/结构/内部错误。`probe` 子命令可对单个引用求值，供 R2 构造
  反例。`verify --json` 的 `summary.error_codes_triggered` 是从各用例**实际返回结果**收集的
  错误码集合（不是源码出现或期望静态统计）；证据侧 `audit_error_codes.py` 据此核对 64 码表：
  实际触发 62、保留 2（`ATOMIC_WRITE_FAILED`、`SNAPSHOT_INCOMPLETE`）。`check_forbidden_guard.py`
  在夹具副本中登记同名禁止 snapshot/object 后仍断言专属拒绝；`check_must_fail.py` 断言篡改
  必失败。schema 校验覆盖 142 个 ref 实例（5 规范样例 + 47 正例 ref + 9 自测 base + 81 负例
  ref；117 合法/25 形状非法；负例 ref 中 56 形状合法由解析器语义拒绝、25 形状非法）与 1 个
  N64 claim selector（形状合法、语义拒绝）。
- **构建矩阵**：不修改 `build.zig`；`zig build test` 保持原有 `test_abi` 编译期断言，
  不引入 Python 依赖。引用的校验是独立命令，在 README 与证据中登记。
- **下游**：
  - **A02**：按 §4/§7/§8/§10 实现对象/facet 登记、复用 Blob、facet↔节点提升、旧引用、
    错代拒绝；入口 `components-base/tests/test_object_refs.c`；消费本夹具的 `world.objects`
    （含 `node-p07r01` 的 `promoted_from`）、`world.derivations`/`content_store` 与
    `resolve_many` 的 `relations`（同内容/同对象判定）。
  - **A03**：按 §5/§6 实现区域映射、页图裁剪、块级精度与缺图/纯文本状态；消费
    `world.snapshots` 内嵌的 pages/regions/页图源、`g01_parity` 与 `P08–P14`。
  - **A04**：按 §7 实现深链、重复引用、环/预算、来源与读取分离；消费 `compositions`/
    `structural_edges`/`provenance_edges`（含 P27 来源环标记）。
  - **A05**：按 §8 实现导入/单次调用登记、去重、原子性、插件卸载后读取；消费
    `world.derivations`、`world.provenance_edges`、`world.registration_attempts`、
    `world.incomplete_registrations` 与 `P19–P21/P26/P28`。
  - **QA/J01**：以 G01 真值 + 本规范为对照；独立复核可只读本夹具与 `probe`。
  - **B/C/D/E**：旧格式只读、存储/回收/导出的拒绝与降级规则（§9/§10）；不得把本规范
    当作已实现。

### 13.1 实际路径与建议差异

卡建议 `spec/tests/fixtures/object-refs.json`，实际仓库前缀为 `repos/holotheca-spec/`；
本卡落地为 `repos/holotheca-spec/tests/fixtures/object-refs.json`、`tests/check_object_refs.py`、
`schema/object-refs-v1.json`、`docs/object-refs-v1.md`（规范正文），README 互链。本交付为
attempt-2（身份守卫/校验顺序/证据口径修订）；attempt-1 与旧复核归档在
`.work/m45/control/A01-attempt-1-archive/`。详见 `evidence/A01/result.md` 的路径登记表。
