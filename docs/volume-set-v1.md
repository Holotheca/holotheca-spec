# 分卷集与块编解码规范 v1（volume-set-v1）

状态：WP02 交付（B01–B07 同一负责人）。适用范围：`holotheca-components-base`
`volume.c`/`volume.h`、`set.c`/`set.h`，`holotheca-core` 宿主 `read_at`/`file_size`
适配层，`holotheca-cli` `volume` 命令。上游依据：ADR-0017（bundle v2）、
ADR-0016（ABI 4）、内核 D13–D17、`next-12.md` §5–§6。

本规范固定四层结构：

1. **块（chunk/block）**：`HOLOCHN1` magic + JSON 头 + payload，版本 1/2，codec 0/1；
2. **卷（volume）**：一个 `.holoset` v2 清单（`volumes/vol-NNNN.json`）加若干块文件
   （`volumes/vol-NNNN.part-0001.chunk`），可被旧 `holoset-verify`/`holoset-cat` 读取
   （codec 0、单段对象）；
3. **分卷集（volume set）**：`volume-set.json` 目录清单（`kind=holovolume`），卷号只在
   其中出现；对象身份与引用是内容 SHA-256，与卷号无关；
4. **文本索引快照**：`index/text-index.gNNNN.json`（`kind=holo.text-index`），由目录
   钉住 SHA-256，可缺失并补扫；缺失且无法补扫时搜索须报覆盖不全。

`.holo`（ZIP store-only）格式不变（ADR-0017 条款 11）。本规范不修改 A01/A03
`object-refs-v1.*`/`region-table-v1.*`。

---

## 1. 兼容矩阵与固定拒绝样例

可重放矩阵：`holotheca-components-base/tests/fixtures/codec-matrix.json`
（由 `tests/test_set_codec.c` 逐行重放；`tests/check_codec_matrix.py` 做静态核对）。
旧读者指引入压缩卷之前的构建。

| 输入 | 旧读者（WP02 之前） | WP02 读者 | 说明 |
|---|---|---|---|
| chunk v1 codec 0 | 接受 | 接受 | v1 无 `codec`/`plain_bytes`；隐式 codec 0 |
| chunk v2 codec 0 | 接受 | 接受 | 写默认（见 §2） |
| chunk v2 codec 1 | **拒绝**，`chunk codec 1 is not supported` | 接受 | zstd 1.5.6，每 entry 独立帧 |
| chunk v2 codec 7 / 其它 | 拒绝，`chunk codec N is not supported` | 拒绝，`chunk codec N is not supported` | 不猜、不回落 |
| chunk version 3 / 0 | 拒绝，`unsupported version` | 拒绝，`unsupported version` | 版本未知即拒绝 |
| chunk v2 codec 0 且 `length != plain_bytes` | 接受（旧读者不查） | 拒绝 | 固定拒绝样例 `length-mismatch-codec0` |
| chunk v2 条目 offset 不连续 | 接受（旧读者不查） | 拒绝，`not contiguous` | `offset-not-contiguous` |
| chunk `plain_bytes`/`length` 超过上界 | 旧读者不查 plain_bytes | 拒绝，`exceeds the length bound` | 解压前先查界（§3） |
| chunk 截断 / payload 字节被改 | 截断→hash 失败；payload 改→hash 失败 | 拒绝（`payload` / `hash` / `entry`） | `truncated-*`/`tamper-*` 样例 |
| holoset manifest v1 / v2 | 接受 | 接受 | `kind=holoset`；v1 平铺 objects，v2 blobs |
| `volume-set.json`（holovolume） | 拒绝（不是 holoset 清单） | 接受 | 旧读者不得误当 holoset |
| 卷清单 codec 0（单段对象） | `holoset-verify`/`holoset-cat` 接受 | 接受 | 旧读回退路径 |
| 卷清单 codec 1 | `holoset-verify`/`holoset-cat` 失败（codec 1） | 接受 | 旧读者只读 codec 0 卷 |

`acceptance` 行中的 `reader=legacy` 行只作为兼容表记录并在 `b01-old-reader.log`
由旧构建实测；`reader=wp02` 行由 C 测试逐行执行。`reject_samples` 全部由
`test_set_codec.c` 对新鲜块施加 `rewrite`/`rewrite_last`/`truncate`/`flip_payload`/
`header_len`/`magic` 变异后断言拒绝与错误子串。

## 2. 写默认值与 GC 参数

- `holo_chunk_write()`：v2 + codec 0（旧读者可读）。`holo_chunk_write_ex(..., codec)`
  才可显式写 0/1；其它 codec 拒绝。
- `holoset-pack`：沿用 v2 + codec 0（既有行为不变）。
- `volume pack` / `volume append` / `volume repack`：**默认 codec 0**（`spec.codec`
  缺省 0；`--codec 1` 或 spec `"codec":1` 才写 zstd）。WP02 **不翻转** ADR-0017
  条款 10 的默认值：旧读者回退要求 codec 0 卷与旧 `holoset-*` 清单继续可用。
- GC 参数差异：
  - `holoset-gc <manifest> [--apply]`：默认**只报告**；`--apply` 才删除
    `<stem>.part-*.chunk` 中未被该清单 `chunks[]` 引用的块。不改清单。
  - `volume repack`：**默认保留旧代**（旧卷在目录 `retired[]` 中，文件不删）。
  - `volume reclaim`：显式回收：删除 `retired[]` 列出的卷文件；**枚举** `volumes/`
    目录，删除所有未被活动/retired 卷引用的暂存卷文件（`vol-*.json` 与
    `vol-*.part-*.chunk`，不论其 id 是否高于或低于 `next_volume`）；**枚举** `index/`
    删除未引用的索引快照——仅匹配严格文件名 `text-index.g<至少4位数字>.json`
    （如 `text-index.g0001.json`，长 21 字节）且不等于目录当前 `index.path` 的文件；
    钉住的活动索引与不匹配该模式的文件（如 `keepme.txt`、`text-index.g001.json`、
    `text-index.gaaaa.json`）一律保留；删除中断事务遗留的 `volume-set.json.tmp`。
    不碰活动卷。
  - `reclaim` **不改变** 目录 `generation`，也不改动已钉住的 `index`（逻辑内容未变，
    索引快照的 `generation` 必须继续等于目录 `generation`；`reclaim` 只重写
    `retired[]`/文件集合）。可重复执行（第二次为 no-op，`removed_files=0`）。

## 3. 块格式 v2、逻辑偏移与长度界

```
"HOLOCHN1" (8) | header_len u32le (4) | header UTF-8 JSON | payload
{"version":2,"codec":0|1,"entries":[
  {"path":"s000000-000000","offset":<logical>,"length":<encoded>,
   "plain_bytes":<plain>,"sha256":"<64 hex of plaintext>"}, ...]}
```

- `offset` 是**解压后逻辑偏移**；v1/v2 对外一律逻辑偏移。v2 的 entry 必须连续：
  `entry[0].offset == 0`，`entry[i].offset == Σ plain_bytes[0..i)`；
  payload 物理长度必须 `== Σ length`。v1 只要求 `offset+length <= payload`（旧数据容忍）。
- codec 0：`length == plain_bytes`，payload 为各 entry 明文顺序拼接。
- codec 1：每个 entry 是**独立 zstd 帧**（zstd 1.5.6，level 3）；`length` 为压缩后字节数，
  `plain_bytes` 为解压后长度；物理偏移是 `length` 的前缀和，**不在头部保存、不对外暴露**。
  空 entry：`plain_bytes == 0` 且 `length == 0`（无帧）。
- `sha256` 始终是**明文**摘要；物理块完整性另由卷清单 `chunks[].sha256`（整文件摘要）
  表达 —— 这就是"物理块校验"与"内容摘要/去重"的区分。
- 先校验再解压/分配：读 entry 前检查 version（1/2）、codec（0/1）、每 entry
  `plain_bytes <= 64 MiB`、`length <= 64 MiB`、块总 `plain <= 128 MiB`、
  `encoded <= 128 MiB`、条目数 `<= 65536`、payload 大小与偏移界；不满足即拒绝，
  绝不按声明长度盲目分配或解压。zstd 解压结果长度必须精确等于 `plain_bytes`，
  再比对明文 SHA-256。
- `holo_chunk_read_at(offset,len)`：按逻辑区间找重叠 entry，只解压所需 entry；越界拒绝、
  不截断；`offset==logical_bytes && len==0` 合法（空读），`offset>logical_bytes` 拒绝。
- 未知版本/未知 codec 固定拒绝样例与错误子串见 §1 与矩阵 JSON `reject_samples`。

## 4. 对象、段与逻辑地址

对象身份 = 内容 SHA-256（64 位小写十六进制）。引用（`deps`）只存内容 id，**不含卷号**。
对象由 1..4096 个有序段（segment）组成；每段是某卷某块里的一个逻辑区间
`{volume, chunk, offset, length, sha256}`；段长之和 == 对象 `bytes`；对象字节为段按序
拼接。`chunk` 为卷清单 `chunks[]` 的下标（0 起）；块文件名 `part-%04d.chunk` 从 1 起
（块下标 `c` 对应 `part-(c+1)`）。单段对象 `segments[0].sha256 == 对象 sha`；多段对象
各段为段明文摘要。空对象（`bytes=0`）合法：一个 `length=0` 的段。

分卷集读取 `read_at(对象名, offset, len)` 时偏移是对象拼接后的逻辑偏移；宿主只解压
覆盖该区间的块（可跨块、跨卷），缓存上限可配置（默认 2 MiB / 4 块，LRU）。

## 5. 分卷集目录布局与 `volume-set.json`

```
<set-dir>/
  volume-set.json                      唯一提交点（原子替换）
  volumes/vol-0001.json                卷清单（holoset v2；旧读者可读）
  volumes/vol-0001.part-0001.chunk     块（HOLOCHN1 v2）
  index/text-index.g0001.json          文本索引快照（每次提交按代写）
  volume-set.lock                      写锁（事务期间；pid 文件）
```

`volume-set.json`（`version=1`, `kind="holovolume"`）：

```json
{"version":1,"kind":"holovolume","set_id":"demo","generation":3,"codec":0,
 "next_volume":5,
 "volumes":[{"id":"vol-0004","purpose":"text","manifest":"volumes/vol-0004.json",
   "manifest_sha256":"<64hex>","parts":[{"path":"volumes/vol-0004.part-0001.chunk",
   "bytes":398,"plain_bytes":256,"sha256":"<64hex>"}],
   "chunks":1,"objects":1,"bytes":398,"plain_bytes":256}],
 "retired":[ /* 同卷结构；旧代保留到显式 reclaim */ ],
 "objects":{"<content sha256>":{"names":["texts/a.txt"],"bytes":256,"kind":"text",
   "purpose":"text","deps":["<64hex>"],
   "segments":[{"volume":"vol-0004","chunk":0,"offset":0,"length":64,"sha256":"<64hex>"}]}},
 "index":{"path":"index/text-index.g0003.json","sha256":"<64hex>","complete":true,
   "covers":["<content sha256>"]},
 "counts":{"volumes":1,"objects":1,"bytes":256,"retired":3}}
```

规则：

- 顶层 `version != 1`、`kind != "holovolume"` 或字段缺失/类型不符 → 拒绝（`EFORMAT`/
  `EUNTRUSTED`）；未知版本不猜。
- 活动卷：`manifest` 必须是相对路径且不含 `..`/盘符；读清单前先比 `manifest_sha256`；
  再逐项比 `chunks[]` 与 `parts[]` 的 `path`（basename）、`bytes`、`plain_bytes`、`sha256`；
  再比每个 part 文件大小/摘要及 `HOLOCHN1` 头（version 2、codec 与清单一致、逻辑长度
  与 `plain_bytes` 一致）。任何不符：清单 pin 不符 → `untrusted`；part/头损坏 → `corrupt`；
  卷清单/part 缺失 → `offline`。
- `objects`：键为 64 位小写 hex；`names` 非空、安全相对名、全局唯一；`bytes` 等于段长
  之和；`segments` 非空、`volume` 必须是活动卷、`chunk` 在范围内、`offset+length` 不越界；
  `deps` 必须能在 `objects` 中解析（悬挂依赖 → `untrusted`）。单段对象须在卷清单
  `blobs` 有对应项；多段对象各段 sha 须在相应卷清单 `blobs` 存在且长度一致。
- 卷体积：`volumes[]` 与 `retired[]` 的 `bytes`/`plain_bytes`/`objects` 必须为非负整数；
  负数/缺失字段 → 目录畸形 `EFORMAT`（退出 13）。每卷 `bytes` 必须等于其 `parts[].bytes`
  之和、`plain_bytes` 必须等于其 `parts[].plain_bytes` 之和、`chunks`（若给出）等于
  `parts` 个数；不一致 → `untrusted`（退出 16）。
- 文本约束：`kind` 为 `text` 或 `collation` 的对象内容必须是严格 UTF-8（RFC 3629：无
  overlong、无 UTF-16 代理码点、≤ U+10FFFF）；`pack`/`append`/`repack` 在规划阶段对非法
  内容返回 `EINVAL`（退出 11），二进制 kind 不受限。因此文本索引快照始终是合法 UTF-8
  JSON（搜索仍为字节子串）。
- `counts` 若存在必须与解析结果一致，否则 `untrusted`。
- 卷清单（`volumes/vol-NNNN.json`）是 `kind="holoset"`、`version=2` 的标准清单，扩展
  `volume_id`/`purpose`；`objects` 只列**单段**对象的 `name → {"blob":sha}`（旧
  `holoset-cat` 可读）；`blobs` 列每个段 sha → `{chunk,offset,length}`（同 sha 取首个
  位置）；`chunks[]` 带 `path`/`bytes`/`plain_bytes`/`sha256`。
- **名字的权威性与别名（F2）**：目录 `objects[].names` 是名称的唯一权威表；卷清单一经
  提交不可变。卷清单 `objects` 列出生成该清单时该卷单段对象已有的名字；之后 `append`
  以相同内容追加的新名字（alias 合并）只并入目录 `names`，**不要求也不允许**回写旧卷
  清单，因此合法别名可以只存在于目录中。校验规则：
  (a) 清单 `objects` 的每个名字必须是对应目录对象的名字、该对象必须是**单段**且段位于
  本卷、`blob` 必须等于该对象 id；多段对象永不出现在清单 `objects`；
  (b) 目录名字若出现在所在卷清单 `objects` 中则须指向该对象；未出现在任何清单中的目录
  名字是合法 catalog-only 别名。读/搜索按目录名解析；旧读者经卷清单只能看到清单生成时
  已列出的名字。
- 文本索引：`version=1, kind="holo.text-index", set_id, generation, entries[{sha,names,
  text}], covers[], complete`。目录 `index.sha256` 钉住索引文件字节；`covers` 必须与
  `entries[].sha` 集合一致（否则索引 `mismatch` → `untrusted`，不用于搜索）。
  可搜索对象 kind 为 `text` 或 `collation`。索引快照**文件缺失**是合法的可恢复状态
  （`index:"missing"`）：搜索从可用文本卷补扫并报 `index:"rescanned"`，不视为损坏/不可信
  （`search` 不持久化补扫结果）；文件存在时其 `sha256` 必须等于 pin、`generation` 必须
  等于目录 `generation`、`covers` 必须等于 `entries[].sha` 集合。独立检查器对缺失的
  钉住索引只校验 pin/covers 字段并记 `index.state="missing"`，不因缺失而拒绝集合。
- `next_volume` 为下一次分配起点（仅提示；分配时仍探测目标文件是否存在，避免冲突）。

## 6. 分组策略与超大对象

`HoloVolumePlanOptions.strategy`：

| 值 | 名称 | 分组 | 卷 `purpose` |
|---|---|---|---|
| 0 | `capacity` | 单组，只按容量/块限切卷 | `mixed` |
| 1 | `purpose` | 按对象 `purpose`（缺省 `mixed`），按首次出现排序 | 组名 |
| 2 | `object-set` | 按输入 `group`（缺省 `purpose`），按首次出现排序 | 组名 |

- 组内按输入顺序贪心装填；每卷 `plain_bytes <= capacity`（`capacity=0` 取默认 4 MiB）；
  每块 `plain_bytes <= block_limit`（默认 1 MiB；若 `capacity>0` 则 `block_limit` 截到
  `capacity`）。组间不混卷（capacity 策略除外，它只有 `mixed` 一组）。
- 内容去重：相同内容 SHA-256 只存一份（一个对象、一组段）；重复输入只增加 `names`/
  `deps`（并集）。同名不同内容、悬空依赖 → `ECONFLICT`。
- 超大对象**切分**：对象按 `seg_limit = block_limit` 切段（首段起每段 `seg_limit`，
  末段余数；空对象 1 个零长段）；段可跨块、跨卷（容量策略下按容量续卷）。上限：
  单对象 `<= 64 MiB`、段数 `<= 4096`，超出 → `EOVERSIZE`（显式拒绝，不截断）。
- 身份与引用：对象 id 与 `deps` 均为内容 SHA-256，不含卷号/块号；重排输入、改容量、
  改块大小、改 codec、重打包均不改变对象 id、名称集合与 `deps`。

## 7. 原子发布、锁与失败恢复

- 写锁：`<set>/volume-set.lock`，内容 `pid=<pid>\n`，以独占创建（Windows
  `CreateFileW(CREATE_NEW)`；POSIX `O_CREAT|O_EXCL`）。锁存在且 pid 仍存活 →
  `ELOCKED`；pid 已不存在（被强杀留下）→ 视为陈旧锁，删除后重试一次。读操作不加锁。
- 提交顺序（create/append/repack 共用）：
  1. 加锁；append/repack 在锁内**重新读取并校验**目录（"可信清单"）。
  2. 规划；做空间预算检查（估算 > `space_budget` → `ENOSPACE`，尚未写任何文件）。
  3. 写新卷的块文件（`part-*.chunk`），逐块 `holo_chunk_verify` + 整文件 SHA-256；
     写卷清单并按 `manifest_sha256` 回读校验；每个新卷分配不与任何现存文件冲突的新
     `vol-NNNN` id（被占用则顺延，不覆盖）。
  4. 生成新索引快照并写 `index/text-index.g<newgen>.json`。
  5. 序列化新目录，写 `volume-set.json.tmp`，最后**原子替换** `volume-set.json`
     （`holo_file_replace_atomic`：Windows `MoveFileExW(REPLACE_EXISTING|
     WRITE_THROUGH)`，POSIX `rename`）。这是唯一提交点。
  6. 释放锁。
- 失败清理：提交点之前任何失败只删除**本事务新建的卷文件**、本事务的新索引与
  `.tmp`；旧目录与旧卷字节不变。首次 create 失败（从未存在旧目录）→ 目录/文件被移除，
  重开为 `ENOTFOUND`（明确不存在，不是空集）。append 失败后旧目录字节保持不变。
- 崩溃：`volume-set.json` 替换前被杀 → 旧目录完整（新卷/新索引/`.tmp` 为孤儿，不参与
  读取）；替换后被杀 → 新目录完整（新卷/新索引此前已写完并校验）。强杀阶段（测试）：
  `lock`、`after-volume-1`、`after-volumes`、`before-swap`、`after-swap`（CLI
  `--kill-at`；进程以退出码 86 终止）。
- 旧代保留/回收：repack 把旧活动卷移入 `retired[]`（文件与清单保留），新活动卷为新
  `vol-*`；`reclaim` 只在确认没有活动对象引用 retired 卷时删除它们，随后原子替换目录。
  `reclaim` 回收孤儿暂存卷按 `volumes/` 目录枚举（不按 `next_volume` 下界）：若在
  `after-volume-1`/`after-volumes`/`before-swap` 被杀，旧目录仍为旧代；之后恢复事务的
  `repack` 会跳过被孤儿占用的卷号并推进 `next_volume` —— 这些旧孤儿 id 低于新的
  `next_volume`，但仍因不在活动/retired 列表而被 `reclaim` 按文件名枚举清除（F4 回归：
  强杀→恢复 repack→reclaim 后 `volumes/` 无未引用文件）。缺卷/损坏/不可信时 `repack`
  在写任何文件前拒绝；缺卷不改旧目录。
- 未知依赖：目录加载即判 `untrusted`，`repack`/`append` 拒绝且不改文件。

## 8. 可用性分类（与"空集"区分）

`holo_volume_status` 返回 `status`：`ok` / `empty` / `offline` / `corrupt` /
`untrusted`；`writable` 仅在 `ok|empty|offline` 为 true。另有搜索级 `incomplete`。

| 状态 | 条件 | 读/搜索/写 | CLI 退出码 |
|---|---|---|---|
| `ok` | 目录可信、全部活动卷可用、有对象 | 允许 | 0 |
| `empty` | 目录可信、0 卷 0 对象 | 搜索为成功空结果；读不存在对象 → NOT_FOUND | 0 |
| `offline` | 目录可信，但至少一个活动卷的清单或 part 缺失 | 不依赖缺卷的操作可用；依赖缺卷对象的读/依赖检查失败；append 允许（新对象不得依赖离线对象） | 0（`status`）；失败操作 14 |
| `corrupt` | 某活动卷 part 摘要/大小/块头（version/codec/逻辑长度）不符，或索引与目录 pin 不符（`mismatch`） | 只读拒绝：所有读/搜索/写报错，不返回空集 | 15 |
| `untrusted` | 卷清单 SHA 与目录 pin 不符、清单/目录结构矛盾（卷 `bytes`/`plain_bytes` 与 parts 之和不符、chunk、blob、对象名、依赖、counts） | 只读拒绝：读/搜索/写报错；不自动修复 | 16 |
| `incomplete`（仅搜索） | 索引缺失/未覆盖，且所需文本对象所在卷离线无法补扫 | 搜索返回 `status=incomplete`, `complete=false`, `missing[]`，退出 17；不是空集成功 | 17 |

- 目录缺失/`volume-set.json` 不存在 → `ENOTFOUND`（退出 12），stdout 无 JSON：不是空集。
- 目录本身不可解析/版本未知/卷级负数体积 → 拒绝（`EFORMAT`/`EUNTRUSTED`），不当作空集。
- 索引快照的 `generation` 必须等于目录 `generation`（`reclaim` 不改两者）；不等 → 索引
  不可信（`untrusted`），不用于搜索，独立检查器拒绝该集合。
- 依赖判定：`holo_volume_check_available(set, object)` 对对象及其**传递依赖闭包**检查
  所在卷；任何所需卷离线 → `EOFFLINE`，损坏 → `ECORRUPT`，不可信 → `EUNTRUSTED`。
  CLI `volume read <set> <ref> --check-deps` 在返回字节前执行该检查；`append` 对新对象
  （及合并到旧对象的输入）的每个依赖执行同样的可用性检查，依赖在离线卷 → `EOFFLINE`。
  因此撤图卷后：文本搜索/文本读取可用；取图或依赖图的读/追加被明确拒绝。
- 索引覆盖规则：目录有 `index` 且文件可用 → 用索引（即使文本卷离线）；索引缺失或
  仅覆盖部分文本对象 → 对缺失文本对象尝试从可用卷补扫；全部补扫成功 → 成功并报
  `index:"rescanned"`；仍有缺失 → `incomplete`（退出 17）。索引 pin 不符 → `untrusted`
  （退出 16），不回落为空集。

## 9. 错误码

C 组件返回 `HOLO_VOLUME_*`；CLI 退出码为 `10 + code`（0 成功，2 用法错误）。

| code | 名称 | 含义 |
|---|---|---|
| 0 | `OK` | 成功 |
| 1 | `EINVAL` | 参数/路径/范围非法 |
| 2 | `ENOTFOUND` | 目录、对象不存在 |
| 3 | `EFORMAT` | 目录/清单不可解析或版本不受支持 |
| 4 | `EOFFLINE` | 所需卷/块缺失 |
| 5 | `ECORRUPT` | 摘要/大小/块头/明文摘要不符 |
| 6 | `EUNTRUSTED` | 目录/清单不可信或未知版本 |
| 7 | `EINCOMPLETE` | 覆盖不全（仅搜索） |
| 8 | `ELOCKED` | 写锁被存活进程持有 |
| 9 | `ENOSPACE` | 空间预算不足 |
| 10 | `EOVERSIZE` | 对象超过 64 MiB 或需 >4096 段 |
| 11 | `ECONFLICT` | 名称冲突/未知依赖/退休卷仍被引用 |
| 12 | `EREADONLY` | 保留（不可信目录的写入拒绝走 6） |
| 13 | `EEXISTS` | create 时目录已存在 |
| 14 | `EIO` | I/O 或分配失败 |

## 10. zstd 依赖（固定版本、许可、离线构建）

- 版本：**zstd 1.5.6**（`vendor/zstd/lib/zstd.h`: `ZSTD_VERSION_MAJOR=1, MINOR=5,
  RELEASE=6`）；来源：facebook/zstd 上游 `v1.5.6` tag；vendor 子集由
  `vendor/zstd/VENDOR.sha256` 逐文件钉住（`vendor/zstd/README.md` 说明来源与重建）。
- 许可：BSD-3-Clause（`vendor/zstd/LICENSE`，原样保留；Copyright (c) Meta Platforms,
  Inc. and affiliates）。随仓分发，无网络依赖。
- 接入：`components-base/build.zig` 将 25 个 C 源文件编入 `lib`、每个 C 测试与
  `zstd-tests`；`core/build.zig`、`cli/build.zig` 以同一份 `zstd_files` 列表与
  `vendor/zstd/lib`/`lib/common` include 路径编译（三处 holo-* 源清单均为 14 文件，
  由 `check-contract` 核对；zstd 列表为三处手工一致的 `zstd_files`）。
- 暴露：`holo_zstd_compress` / `holo_zstd_decompress` /
  `holo_zstd_compress_bound`（一次性缓冲、容量检查，见 `include/holo/set.h`）。
- 写默认仍为 codec 0；codec 1 只在显式请求时写入。

## 11. 复现与证据

- C 单测（返工后）：`test_set_codec.c`（矩阵 68 检）、`test_volume_plan.c`（55 检，
  含非 UTF-8 文本拒绝）、`test_volume_publish.c`（59 检）；`zig build test`
  （components-base）与 `core` 的 `test_bundle_read.c`（76 检，`zig build test`）。
- 独立解析器：`tests/check_volume_set.py --fixture`（valid + 29 个无效变异：结构/负数
  体积/总量不符等）与 `--set <dir>`（纯 stdlib + Python 3.14 `compression.zstd` 解码
  codec 1，重算块/段/对象摘要，验证目录、清单、索引 generation、文本 UTF-8、卷总量、
  依赖与别名规则：清单名字须指向正确单段对象/所属卷，未列入旧清单的目录别名合法）。
- 端到端：`holotheca-conformance/tests/volume-offline.ps1`（78 检：alias 合并 + 独立检查器
  校验 + 卷级负数/总量篡改拒绝）与 `volume-repack.ps1`（56 检：正常 repack→reclaim 的
  generation/索引/孤儿/注入 g9999/选择性清理断言、100 次分阶段强杀 + 每轮恢复
  repack→reclaim 的 `volumes/` 与 `index/` 未引用文件为 0 断言 + 检查器校验、直接
  reclaim 的孤儿卷/被杀事务快照清理断言）。
