# Holotheca 当前成果发行版协议 v1（`holo.release.v1`）

状态：WP04（D01–D03）冻结，2026-12-19。实现：`holotheca-components-base/src/release.c`
（头文件 `include/holo/release.h`），CLI `holotheca release ...`，独立检查器
`holotheca-spec/tests/check_release.py`，schema `schema/release-v1.json`。
上游依据：内核 D19（当前快照发行版）、ADR-0019/0020、`history-v1.md`、
`shared-pool-v1.md`、`volume-set-v1.md`。本协议是新增层，不修改 A01/A03 对象引用
与区域表、不修改 WP02 卷集/块格式、不改变任何源仓历史策略。

## 1. 原则

1. **一个固定快照**。导出开始时通过历史读者租约钉住源仓 `CURRENT` 提交（c-NNNN）；
   之后只读取该提交的 `manifest.json` 树。导出期间的后续提交、CURRENT 移动或策略
   裁剪不会改变本次发行版的内容（读者提交受 `history-v1` 租约保护）。
2. **只写有效内容**。发行版是一套全新的 `volume-set` 目录（全新 `volume-set.json`、
   新卷清单 `volumes/vol-NNNN.json`、新块 `volumes/vol-NNNN.part-NNNN.chunk`、新文本
   索引快照），从固定树的可见条目字节重新打包。源仓的旧卷、旧提交、父指针、分支/
   标签、变更日志、已删除对象、旧索引、缓存和本机路径既不复制也不写入；混有旧内容
   的旧卷只取固定树引用的字节。不复制源仓目录、不硬链接、不引用共享池。
3. **不裁剪源仓**。导出只读源仓（唯一副作用是读者打开/关闭时的临时租约文件，正常
   返回前删除）；不执行 commit/policy/gc，不改变历史策略、锁或数据。中断时残留
   租约只多保留保护，不破坏源仓。
4. **显式版本与独立性**。每次导出必须显式给出 `--edition standalone|reference`、
   `--name`、`--version`。发行目录按只读成果看待，目标已存在一律拒绝（exit 23），
   修订后导出到新路径。发布只在本机目录完成，不自动对外发布。
5. **不完整不得宣称完整**。必要内容（固定树条目的字节）无法读取、校验失败或缺失时：
   - 独立版（standalone）拒绝导出（`EINCOMPLETE` → exit 17），不创建/不覆盖目标；
   - 引用版（reference）可以写成引用版，但必须在 `entries[]` 中逐项列出
     `external`/`missing`，`complete=false`、`standalone=false`、`independent=false`；
     绝不宣称独立或完整。
6. **失败不覆盖**。全部写入和自验在目标同级的隐藏暂存目录
   `<dest>.staging-<pid>[-k]` 完成；逐卷深度校验 + 发行清单校验通过后，才用一次
   目录重命名发布到目标。任何失败只清理本次新建的暂存目录；既有目标文件字节不变。
   目标存在检查在暂存前和发布前各做一次。

## 2. 三种源仓模式

完整历史（`full`）、轻量历史（`light`）、无历史（`none`）都在同一快照协议下导出；
发行结果不携带源模式的历史记录，只在 `source.history_mode` 记录来源模式名。当前
提交在三种模式下都必须完整可读（`history-v1` 对 CURRENT 的内容豁免）；`light`
裁剪只影响旧提交，`none` 的旧卷残留即使仍在磁盘上也不会进入固定树读取闭包。

## 3. 版本与读取闭包

固定树 `tree[]` 的每个条目 `{path, blob, size, kind, volume|store}` 都是当前可见
对象的一个具名内容引用；`blob` 是逻辑字节 SHA-256（内容寻址）。导出闭包 = 固定树
全部条目（按内容去重打包；同一内容多个路径在一个卷对象上保留全部 `names`）。
祖先提交/删除项/历史无关卷不在闭包内，因此物理不出现。

- `kind` 仅 `text`（源 `history commit` 对 `.txt`/`.md`/`ocr/` 前缀的分类）或
  `binary`；逐字节原样写入，不重写用户文件。**用户自带文件内部的历史记录（例如
  文档修订记录、图片元数据）不是仓库历史，仓库导出无法消除**；每个发行清单的
  `warnings[]` 必须包含固定告警
  `"user files may embed their own history; repository export cannot remove it"`，
  `plan/verify/export` 输出同样携带该告警。
- 源条目存放在仓库卷或共享池（`store:"pool"`）。共享池字节只经固定提交的读取路径
  解析；不按池内摘要匿名读取其他内容。

### 3.1 版本（edition）

| edition | 复制范围 | 共享池条目 | 缺口行为 | `complete`/`standalone` |
|---|---|---|---|---|
| `standalone` | 固定树全部条目（仓库卷 + 经读者读取的池 blob） | 复制进新卷，导出国不含外部引用 | 任一必要条目不可读/摘要大小不符 → `EINCOMPLETE` exit 17，不发布 | 全量可读才 `true`/`true` |
| `reference` | 仅仓库卷条目（`store:"repo"`） | 不复制，逐项列为 `external`（仅记录路径、blob、大小、种类、store、原因 `shared_pool_reference`） | `external` 不阻断；仓库卷必要条目缺失/损坏 → 不阻断引用版发布但逐项列 `missing`，且绝不为 complete | 无 external/missing 才 `complete=true`；`standalone` 恒 `false` |

- `reference` 版中池离线/缺失不会阻断本地条目导出；`reference` 且 0 个 included 条目时仍生成空活动卷集的合法目录（仅 `release.json`/`volume-set.json`/空索引，保留空的 `volumes/`/`index/` 结构目录）；读取外部引用或搜索覆盖时明确
  报告缺项（见 §5）。
- 任一版本都不会因为“纯来源/外部”项离线而递归打包其他仓库。

## 4. 发行目录与 `release.json`

```
<release-dir>/
  release.json                       发行清单（唯一发行说明；holo.release.v1）
  volume-set.json                    全新卷集目录（kind=holovolume，generation=1）
  volumes/vol-NNNN.json              全新卷清单（kind=holoset v2）
  volumes/vol-NNNN.part-NNNN.chunk   全新块（HOLOCHN1 v2，默认 codec 0）
  index/text-index.g0001.json        全新文本索引快照（目录钉住 SHA-256）
```

目录只允许上述被 `release.json` 引用的文件及其父目录；任何未引用文件（旧索引、
锁、`.tmp`、散落块、暂存卷）或缺失文件都会被 `verify` 拒绝。`volumes/` 与
`index/` 是**必需的结构目录**：写出器即使对 0 个 included 条目的引用版也保留
空目录；两者必须存在且为目录，不能缺失或被同名普通文件替代（缺失 → `OFFLINE`，
类型不符/多余条目 → `UNTRUSTED`）。结构名类型是**预检**：在任何 `volume-set.json`/
卷清单/`index` 快照的 pin 读取之前判定，因此把 `volumes` 或 `index` 换成普通文件时，
无论 standalone、含 included 的 reference 还是 0-included reference，都先得到
`UNTRUSTED`(16)，而不是缺 pin 的 `OFFLINE`(14)；只有目录本身缺失（含空目录）才是 14。

`release.json`（UTF-8 JSON，LF 结尾）：

```json
{"format":"holo.release.v1","release_format":1,"name":"demo-v3","version":"1.0.0",
 "edition":"standalone",
 "created_at":"2026-12-19T04:20:00Z",
 "source":{"history_mode":"full","commit":"c-0003","repo_id":"repo-a"},
 "snapshot":{"digest":"<64hex>","objects":3,"bytes":91,"unique_blobs":3,"unique_bytes":91,
             "included_objects":3,"included_bytes":91,"external_objects":0,"missing_objects":0},
 "entries":[{"path":"images/p1.bin","blob":"<64hex>","size":20,"kind":"binary",
             "store":"repo","state":"included"}],
 "set":{"path":"volume-set.json","sha256":"<64hex>","generation":1,
        "volumes":2,"objects":3,"bytes":91},
 "volumes":[{"id":"vol-0001","manifest":"volumes/vol-0001.json",
             "manifest_sha256":"<64hex>",
             "parts":[{"path":"volumes/vol-0001.part-0001.chunk","bytes":123,
                       "plain_bytes":91,"sha256":"<64hex>"}]}],
 "index":{"path":"index/text-index.g0001.json","sha256":"<64hex>"},
 "complete":true,"standalone":true,
 "capabilities":{"search":true,"read":true,"image":true,"composition":true,"independent":true},
 "warnings":["user files may embed their own history; repository export cannot remove it"]}
```

- `name`、`version`：`[A-Za-z0-9][A-Za-z0-9._-]{0,127}`；`created_at` 为 UTC ISO-8601。
- `source`：仅发行标识用的提交号/来源模式/仓 ID；**校验不依赖源仓提交链**，
  `verify/read/search` 不读取 `.holorepo`、不访问共享池或任何源仓路径。
- `entries[]` 共 1..512 条（0 条不是合法发行版；空引用版仍逐项列出 external/missing），按 `path` 字节序严格递增、唯一；`path` 为安全相对路径（≤255 B，`/`
  分隔，无 `..`、空段、盘符、反斜杠或控制字符）；`blob` 小写 64 位 hex；`size`∈[0,64 MiB]；
  `kind∈{text,binary}`；`store∈{repo,pool}`；`state∈{included,external,missing}`；
  非 `included` 条目带 `reason`（`shared_pool_reference`/`offline`/`corrupt`/
  `trimmed_or_unavailable`/`locked`/`unavailable`）。`external` 仅合法于
  `reference` 版且 `store=="pool"`；`standalone` 版禁止 `missing`/`external`。
- `snapshot.digest` = SHA-256，输入为按 `path` 升序的每个固定条目一行：
  `path + "\t" + blob + "\t" + decimal(size) + "\t" + kind + "\n"`（UTF-8/LF；
  不含 `store`、`state` 或发行元数据）。计数/字节：`objects`=条目数；`bytes`=全部条目
  大小和；`unique_blobs`/`unique_bytes`=不同 `blob` 的数量/大小和（首次出现计）；
  `included_*`/`external_*`/`missing_*` 按 `state` 统计（条目数/字节和）。
- `complete` 当且仅当 `external_objects==0 && missing_objects==0`；`standalone`
  当且仅当 `edition=="standalone" && complete`；独立版不完整一律拒绝。
- `capabilities`（仅统计 `state=="included"` 的条目）：`read`=有 included 条目；
  `search`=有 included 文本条目；`image`=有 included 非文本且路径以
  `.png/.jpg/.jpeg/.webp/.bmp/.gif/.tif/.tiff` 结尾或位于 `images/`/`image/`；
  `composition`=有 included 且路径位于 `compositions/`/`composition/`、以
  `.composition.json` 结尾，或根级文件名为 `composition.json`/`compositions.json`（及任意
  目录下的同名文件）；
  `independent`=`standalone`。
- `set` 钉住 `volume-set.json` 的 SHA-256/generation/活动卷数/目录对象数（distinct included 内容对象，即 `unique_included_blobs`，等于目录 `objects` 键数）/逻辑字节（`snapshot.included_bytes`，按条目计）；`volumes[]`
  与目录 `volumes[]` 逐项一致（id、清单路径、`manifest_sha256`、每个 part 的路径/
  `bytes`/`plain_bytes`/`sha256`）；`index` 与目录 `index.path/sha256` 一致。
- `warnings[]` 非空、每个元素都必须是字符串，且必须含 §3 固定告警；非字符串元素
  （如 `[<固定告警>,123]`）一律拒绝。

## 5. 命令与输出（CLI exit = 10 + 码）

```
holotheca release plan <repo> [--edition standalone|reference]
holotheca release export <repo> <new-dest> --edition standalone|reference --name NAME --version VER
       [--strategy capacity|purpose|object-set] [--capacity N] [--block-limit N]
       [--codec 0|1] [--space-budget N] [--pause-ms N --ready-file FILE]
holotheca release verify <release-dir> [--deep]
holotheca release read <release-dir> <path-or-blob> [--out FILE]
holotheca release search <release-dir> <needle>
```

- `plan`：只读预览，返回 `holo.release.plan.v1`：来源模式/提交/仓 ID、快照摘要与
  计数、逐条 `entries[]`（含体积/状态/缺因）、`complete`、`standalone`、
  `capabilities`、告警。默认 `standalone`。不写目标，不裁剪源仓。
- `export`：默认卷策略 `purpose`（按 text/binary 分组，可改 `--strategy capacity`/
  `object-set`），容量/块限默认取 `volume-set-v1`（4 MiB/1 MiB），默认 codec 0；
  成功返回 `holo.release.export.v1`（`published:true`、`release`、`name`、`version`、
  `edition`、`source`、`snapshot`、`complete`、`standalone`、`capabilities`、
  `volumes`、`catalog_sha256`、`release_sha256`）。失败返回
  `{"ok":false,"code":N,"error":"..."}`，退出码非 0，目标未创建/未改动。
- 测试钩子：`--ready-file FILE` 在租约已钉住固定提交后写入 `<commit>\n`；随后
  `--pause-ms N` 睡眠 N 毫秒再读取/复制对象。用于并发提交回归，不影响清单内容。
- `verify [--deep]`：离线验证（`holo.release.verify.v1`），见 §6；对合法引用版
  `ok:true` 但 `complete:false`，退出 0；不合法/被篡改返回 15/16 等非零。
- `read`：按路径或内容 SHA 读取 included 对象原始字节（stdout 或 `--out`）。外部/
  缺失引用返回 `EOFFLINE` exit 14 并在错误中给出路径、blob、字节数及所处版本，
  不返回空内容冒充成功。未知引用由卷层报错（通常 exit 12/16 等）。
- `search`：返回 `holo.release.search.v1`（`hits`、`scanned`、`included_text_objects`、
  `missing`、`uncovered_external`、`index`、`index_state`、`generation`、`complete`、
  `status`）。`complete` = 卷层搜索完整 且 没有 external/missing 文本条目；不完整时
  仍返回已有命中，`status:"incomplete"` 且 exit 17（EINCOMPLETE）。引用版有外部
  文本条目时，如实提示覆盖不全。
- 退出码沿用 `volume-set-v1` §9：0 ok；2 用法；10+码：1 invalid→11、2 not found→12、
  3 format→13、4 offline→14、5 corrupt→15、6 untrusted→16、7 incomplete→17、
  8 locked→18、9 nospace→19、10 oversize→20、11 conflict→21、12 readonly→22、
  13 exists→23、14 io→24。

## 6. 校验规则（`holo_release_verify` / `check_release.py`）

1. 解析 `release.json`，校验头字段、edition、entries 严格排序/安全路径/状态合法性、
   `snapshot.digest` 与全部计数、`complete/standalone/capabilities` 与条目一致、
   `entries` 为 1..512 条，`warnings` 元素全为字符串且含固定告警；独立版必须 complete。
   **结构名类型预检**：`volumes` 与 `index` 必须存在；存在但为普通文件（非目录）→
   `UNTRUSTED`(16)，缺失 → `OFFLINE`(14)。此判定先于第 2 步的任何 catalog/卷清单/
   index 快照读取，对 standalone、含 included 的 reference、0-included reference
   三种合法发行形态一致；`check_release.py` 同样按 `actual_dirs == allowed_dirs`
   拒绝对称场景。因此 `index` 被普通文件替换不能以 “index snapshot is missing” 的
   14 掩盖类型错误。
2. 校验 `volume-set.json` 文件 SHA-256 == `set.sha256`；解析目录并与 `set`/`volumes[]`/
   `index` 逐项比对（id、manifest pin、part pin/大小、对象数、字节、generation）。
3. 校验卷清单/块文件存在且 SHA-256/大小等于 pin；`verify --deep` 调
   `holo_volume_verify(deep=1)` 校验全部块（版本/codec/长度界/明文 SHA/对象段合并）。
4. 校验目录对象映射与 included 条目一一对应：每个 included 条目的 `path` 恰好出现
   一次且指向同 `blob`/`bytes` 的对象；目录中无额外对象/名字；`external`/`missing`
   条目不在卷集中。C 校验器与 `check_release.py` 都按“文件/目录类型”做严格白名单：
   拒绝未知物理文件/目录、缺失引用文件、把 `volumes`/`index` 结构名替换成普通文件
   （T36；两种结构名一律 `UNTRUSTED` 16，预检先于 catalog/index pin 读取）以及缺失
   空的 `volumes/`/`index/` 结构目录（T41，`OFFLINE` 14）；`warnings` 非字符串元素
   （T50）与 0 条目也一律拒绝。独立 `check_release.py` 另外逐块独立解码（含 zstd
   1.5.6 codec 1）并复核上述约束。
5. 校验过程完全不读取源仓、共享池、缓存或本机绝对路径；把发行目录复制/解压到任意
   隔离位置（无 `.holorepo`/`pool`/`.zig-cache`）后 `verify --deep`/`read`/`search`
   必须成功。

## 7. 失败、并发与限制

- **原子发布**：暂存目录与目标同父目录；`holo_volume_create` 先完整写卷/索引/目录并
  逐卷校验，再写 `release.json`，随后完整自验，最后一次目录重命名。目标存在（检查
  或重命名时发现）→ `EEXISTS`(13)/exit 23，原目标不变；I/O/预算/空间不足/缺项/
  篡改检测失败均清理暂存并保留目标。强制终止可能留下同级 `*.staging-*` 目录（不
  被目标引用、不影响既有发行版，可人工清理）；不声称断电或目录重命名原子性超出
  文件系统 rename 语义。
- **源仓并发**：租约固定提交后，新提交（如第四版）、CURRENT 移动、只读读取均不
  影响本次导出；`history policy --confirm` 也不会裁剪租约保护提交的字节。若源仓
  在固定前已缺少必要卷/池 blob，standalone 失败 exit 17、不发布；reference 如实
  列 `missing`/`external` 且不完整。
- **共享池**：reference 版把池条目保留为外部引用，standalone 复制池 blob 到新卷并
  校验摘要/大小；池删除后旧发行版不受影响；池离线不阻断 reference 的本地内容导出。
- **限制**：固定树条目 1..512（源 `history commit` 上限 128）；单对象 ≤64 MiB；
  卷/块/索引/对象大小上限同 `volume-set-v1`；发行目录物理条目扫描上限 4096；
  解析 `release.json` 使用 `holo-json` 节点上限（10000 节点/字符串 1 MiB），极大
  发行版不在本轮规模声明内；POSIX/MSVC、真实断电、多 GB 规模与远程发布未测。
  同一发行目录只读；如需修订必须导出新名称/版本到新路径。

## 8. 复现与证据

- C 测试：`tests/test_export_plan.c`（D01 固定快照/规划/并发暂停/缺项/版本选择）、
  `tests/test_export_clean.c`（D02 物理重打包，旧标记/旧卷/旧索引零残留）；
  `components-base/build.zig` 已注册 `export-plan-tests`、`export-clean-tests`。
- 独立检查器：`python -B -X utf8 repos/holotheca-spec/tests/check_release.py --release <dir> [--self-test]`。
- 端到端：`repos/holotheca-conformance/tests/export-current.ps1`（D03 隔离冷开、
  并发修改、缺项拒绝、篡改/冲突保留既有成果）。
