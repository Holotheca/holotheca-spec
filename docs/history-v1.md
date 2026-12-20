# Holotheca 历史与保留协议 v1（`holo.history.repo.v1`）

状态：WP03/C01 冻结（2026-12-19）。实现：`components-base/src/history.c`、CLI
`holotheca history ...`；决策背景见 `docs/adr/0019-history-retention.md`。
本协议是新增层，不修改 A01/A03 的对象引用/区域表契约，不修改 WP02 `volume-set-v1`。

## 1. 术语与五个分离的概念

| 概念 | 载体 | 是否受保留策略影响 |
|---|---|---|
| 可见提交记录 | `commits/c-NNNN/manifest.json` + `PUBLISHED`，`history log/show` | 受 `mode`/`floor` 约束；`light` 只裁内容不裁记录 |
| 恢复数据 | 仓内卷 `volumes/vol-NNNN/<sha>`（或共享池 `store:"pool"`） | 是（`trim/<commit>.json` 永久标记） |
| 事务保护 | `staging/`、`CURRENT`/`STATE` 原子替换、`PUBLISHED` | 否；保证中断后无混合态 |
| ADR-0018 回退代 | `FALLBACK`（最近一次显式 `history rollback` 的旧 CURRENT） | 否；永远保留记录与全部内容 |
| 共享池引用 | `.holorepo/pool-refs.json` + 池 `blobs/` | 单仓 GC 只撤销引用，不删池字节；见 `shared-pool-v1.md` |

**回退代定义**：普通 `history commit` 发布不写 `FALLBACK`（否则轻量策略永远不能裁剪
上一版，违反 D18）。`FALLBACK` 只由 `history rollback` 写入：回退前把原 CURRENT 记入
`FALLBACK`，再原子切换 `CURRENT`。`FALLBACK` 必须存在、可读、指向完整提交；存在但
损坏/缺失时，所有裁剪与回收**零删除**。

## 2. 三种模式

`STATE` = `{"format":"holo.history.state.v1","repo_id":"<id>","mode":"full|light|none",`
`"light_keep":<n>,"light_partial":<n>,"floor":<seq>}`。`floor` 单调不减，初值 1。

- `full`：可见 = 已发布且 `seq >= floor` 的提交；内容全部保留（跨提交按摘要复用）。
- `light`：可见集合同 `full`。令 `head = max(seq of published commits)`，
  `age = head - seq`。对每个可见提交：
  - `age < light_keep`：全部对象保留（可恢复）；
  - `light_keep <= age < light_keep + light_partial`：只保留 `text` 类对象；其余对象
    记为已裁（永久）；
  - `age >= light_keep + light_partial`：全部对象记为已裁（仅记录）。
  - 豁免（始终保留全部内容、不裁、不比年龄）：CURRENT、FALLBACK、显式保留
    （`retain/<commit>`）、在读租约提交。
- `none`：可见 = 仅 CURRENT（`seq == seq(CURRENT)` 且 `>= max(floor, seq(CURRENT))`）；
  旧提交记录不可见（`show/read/restore` 指定旧提交号 → `NOT_FOUND`（exit 22）；`rollback` 在 none 模式一律 `CONFLICT`（exit 32，见 §5.4））；
  当前内容完整保留。切到 `none` 时 `floor = seq(CURRENT)`。若存在显式保留标记或
  `FALLBACK` 存在且不等于 CURRENT，则切到 `none` **被拒绝**（零删除、零状态变更）。

`text` 类对象：路径以 `.txt`/`.md` 结尾（ASCII 大小写不敏感）或以 `ocr/` 开头。
默认 `light_keep=1, light_partial=1`（可经 `--light-keep/--light-partial` 指定）。

**裁剪不可逆**：`trim/<commit>.json` =
`{"format":"holo.history.trim.v1","commit":"c-0001","trimmed":["path",...]}`，在删除
字节之前原子写入且永久保留；调大 `light_keep`、切回 `full` 只保护未来版本，不删除
标记、不复活已裁对象。

## 3. 提交与目录

```
<repo>/.holorepo/
  FORMAT                 "HOLOHIST1\n"
  STATE                  见 §2（原子替换）
  CURRENT                "c-0003\n"（原子替换；唯一提交发布点）
  FALLBACK               "c-0001\n"（仅显式 rollback 写入）
  LOCK                   写锁（O_EXCL；占用 → LOCKED）
  commits/c-0003/
      manifest.json
      PUBLISHED          CURRENT 切换后写入；用于识别已发布的历史提交
  volumes/vol-0003/<sha> 对象字节（内容寻址；目录=卷；未变对象复用旧卷）
  retain/<commit>        显式保留标记
  readers/<commit>-<pid>-<serial>  读者租约
  trim/<commit>.json     永久裁剪标记
  staging/               暂存；未完成提交不可见；GC 清理
  pool-refs.json         共享池持久引用（可选，见 shared-pool-v1.md）
  POOL                   池根路径（可选）
```

`manifest.json` 格式 `holo.history.commit.v1`：

```json
{"format":"holo.history.commit.v1","commit":"c-0003","seq":3,"parent":"c-0002",
 "created_at":"2026-12-19T00:00:00Z","message":"ocr v3","mode_at_commit":"full",
 "tree":[{"path":"ocr/page-0001.txt","blob":"<64hex>","size":123,
          "kind":"text","volume":"vol-0003"},
         {"path":"image/page-0001.bin","blob":"<64hex>","size":456,
          "kind":"binary","store":"pool"}]}
```

- 仓库内对象必须有 `volume` 且 `volumes/<volume>/<blob>` 存在；池对象必须有
  `store:"pool"` 且无 `volume`，由池读路径解析。
- 提交号 `c-<4+ 位数字>`，`seq` 与提交号数字一致、提交号唯一且递增；`parent` 为
  上一个 CURRENT 或 `null`。`message` 为 UTF-8 字符串（JSON 转义）。
- 新提交只写自己的新卷 `vol-<seq>`（只含本次新增内容的摘要）；未变内容引用父/旧
  卷中的同一 `(volume, blob)`。同一提交内相同内容只写一次。
- 发布顺序：`staging/<commit>` 写全 → 新卷目录 rename 到 `volumes/` → 提交目录
  rename 到 `commits/` → 原子替换 `CURRENT` → 写 `PUBLISHED`。`CURRENT` 替换是唯一
  提交点。崩溃后：`staging/` 内容与无 `PUBLISHED`、不是 CURRENT/FALLBACK 祖先的
  提交目录是垃圾（GC 可清）；不会出现可见的半提交。
- `CURRENT` 不可读/指向缺失或损坏提交 → `CORRUPT`，所有裁剪/回收零删除。

## 4. 分类（对可见提交）

`history log/show/status` 为每个可见提交给出 `state`：

| state | 条件 |
|---|---|
| `recoverable` 可恢复 | manifest 有效；无 trim 标记；全部对象存在且 SHA-256/大小正确 |
| `partial` 部分恢复 | manifest 有效；至少一个对象被 trim、至少一个未裁对象存在且校验通过；无缺卷/损坏 |
| `record_only` 仅记录 | manifest 有效；全部对象被 trim（记录可见，内容已永久裁掉） |
| `offline` 暂时缺卷 | manifest 有效；至少一个未裁对象所在卷目录缺失（或池对象/池离线）；无损坏；接回卷后可恢复为原分类 |
| `corrupt` 损坏 | manifest/trim 标记不可读或自相矛盾（trim 路径不在树中），或现存卷中对象缺失、摘要/大小不符 |
| `hidden` 不可见 | `seq < floor`，或 `none` 模式下不是 CURRENT：不列出、不可读、不可恢复；等价 `NOT_FOUND` |

优先级：`corrupt` > `offline` > `record_only`/`partial` > `recoverable`。`record_only`
与 `offline` 区分：前者是策略永久裁剪且无剩余未裁内容；后者是未裁内容所在卷暂时
不在（可接回）。`partial` 是永久只保留部分内容且其余可读。

## 5. 真值表

### 5.1 三版 OCR 夹具（`tests/fixtures/history-cases.json`）

提交：c-0001 `ocr v1`（text `ocr-v1` + binary `image-v1`），c-0002 `ocr v2`
（text `ocr-v2` 新 + binary `image-v1` 复用），c-0003 `ocr v3`（text `ocr-v3` +
binary `image-v2`）。`floor=1`。

| 状态 | c-0001 | c-0002 | c-0003（CURRENT） | 说明 |
|---|---|---|---|---|
| `full` | recoverable | recoverable | recoverable | 全部内容保留 |
| `light` (keep=1, partial=1) | record_only | partial | recoverable | c2 仅 text；c1 全裁 |
| `none` | hidden | hidden | recoverable | 旧记录不可见 |
| `full` 缺 `vol-0001` | offline | offline | recoverable | 缺卷可接回 |
| `light` 缺 `vol-0003` | record_only | partial | offline | 未裁内容缺卷 |

### 5.2 模式互转

| 从 → 到 | floor | 可见记录 | 内容/裁剪 | 后续 |
|---|---|---|---|---|
| full → light | 不变 | 全部保留 | 按 §2 裁非豁免旧提交；写 trim 标记后删字节 | 保护 CURRENT/FALLBACK/retain/reader |
| light → full | 不变 | 全部保留 | 已有 trim 标记保留，**不复活**；之后新提交完整保留 | 已裁提交仍为 partial/record_only |
| full/light → none | `seq(CURRENT)` | 仅 CURRENT；旧记录立即不可见 | 旧内容不可读；旧提交/仅被其引用字节由 GC 在无保护时清理 | 有 retain 或非当前 FALLBACK → 拒绝 |
| none → full | 不变（单调） | 仅 `seq >= floor`：旧记录仍隐藏，不会复活 | 之后新提交按 full 保留 | 不能恢复已裁/已隐藏内容 |
| none → light | 不变 | 同上 | 之后新提交按 light 年龄规则 | 同上 |
| 同模式 | 不变 | 不变 | 只做安全 GC（清理孤儿/垃圾/已裁残留） | 幂等 |

### 5.3 保护与拒绝矩阵（单仓 `policy/gc --confirm`）

| 情形 | 结果 |
|---|---|
| CURRENT | 永不删除/裁剪；始终保留全部内容 |
| FALLBACK（显式 rollback 记录） | 存在需有效；损坏/缺失 → 零删除；有效则永不删除/裁剪 |
| 显式保留 `retain/<commit>` | 永不删除/裁剪；标记存在性无法判定 → 零删除；切 none 前须先 unretain（否则拒绝） |
| 活动读者租约 | 保护该提交（不删记录、不裁内容）；租约损坏/不可读 → 零删除 |
| 锁被占用 | `LOCKED`，零改动、零删除 |
| 损坏（STATE/CURRENT/manifest/卷内对象摘要/trim 标记） | 零删除、零状态变更 |
| 缺卷（未裁对象所在卷目录缺失） | 零删除（报告 offline）；接回后可继续 |
| 未知条目（未知目录/卷名/blob 名/保留标记/租约格式） | 零删除、零状态变更 |
| 共享池对象 | 单仓永不物理删除池字节；只撤销本仓引用（裁剪或删提交时） |

### 5.4 恢复与回退

| 操作 | 前置 | 结果 |
|---|---|---|
| `restore <commit>` | 目标可见、无 trim、全部对象存在且深验通过 | 新提交（同树引用，新提交号/父=CURRENT），原子发布；失败 -> `UNAVAILABLE`/`OFFLINE`/`CORRUPT`，零改动 |
| `rollback <commit>` | `full`/`light`；目标可见且完整可恢复 | `FALLBACK=原 CURRENT`，`CURRENT=目标`；目标校验失败 -> 零改动 |
| `rollback`（none 模式） | — | 一律 `CONFLICT`（CLI exit 32）；无历史无回退；与 §2 一致 |
| 恢复已裁/已删对象 | — | 失败，不创建提交、不改 CURRENT（不可假恢复） |

## 6. 锁与并发

- 写操作（commit/policy --confirm/gc --confirm/retain/rollback/restore）先取
  `.holorepo/LOCK`（`O_EXCL`），完成后释放；被占用立即/短暂重试后 `LOCKED`。
- 读者：在写锁内解析目标、校验可见性与 manifest、登记
  `readers/<commit>-<pid>-<serial>`，释放写锁后固定该提交视图。读取时不再检查
  `CURRENT`；模式切换为 none 后，已登记读者仍可读其固定版本，新读者不可见。
- 所有读取命令（`log/show/read/verify/status` 的内容部分）都按读者句柄固定提交，
  `restore/rollback` 在写锁内深验目标。GC 与读者登记/回收在同一把锁内，故“已打开
  但不可见”的窗口不存在。
- 共享池：登记/回收使用“池 LOCK → 各成员仓 LOCK（按路径排序）”；单仓 GC 只取本仓
  LOCK，不取池 LOCK。详见 `shared-pool-v1.md`。

## 7. 错误码（CLI 退出码 = 10 + code）

| code | 名 | CLI exit | 含义 |
|---|---|---|---|
| 0 | OK | 0 | 成功 |
| 12 | NOT_FOUND | 22 | 仓库/提交/路径/对象不存在或不可见 |
| 13 | INVALID | 23 | 参数/格式非法 |
| 14 | OFFLINE | 24 | 卷/池/对象暂时缺失（可接回） |
| 15 | CORRUPT | 25 | 摘要/清单/状态损坏 |
| 16 | UNCERTAIN | 26 | 未知条目/无法判定引用集合（零删除） |
| 17 | INCOMPLETE | 27 | 校验不完整（如部分对象不可用） |
| 18 | LOCKED | 28 | 锁被占用（零改动） |
| 19 | NOSPACE | 29 | 空间不足 |
| 22 | CONFLICT | 32 | 状态冲突（如 none 下回退、保留/回退阻止切 none） |
| 23 | TRIMMED | 33 | 对象已被策略永久裁剪 |
| 24 | UNAVAILABLE | 34 | 目标不完整，无法恢复/回退 |
| 2 | （用法） | 2 | 用法错误 |

## 7.1 未发布提交、`--out` 与路径拼写

- **未发布提交不可见**：`commits/c-NNNN` 已移入但 `CURRENT` 尚未切换（无
  `PUBLISHED`，也不是 CURRENT/FALLBACK 的祖先）时，`read`/`hold` 与 log/show/
  verify/restore 一样返回 `NOT_FOUND`（exit 22）；它是垃圾，由 `gc --confirm` 清理。
- **`history read <repo> <path> [--commit <id>] [--out FILE]`**：`--out` 将对象
  原始字节写入文件（stdout 不输出字节），成功 exit 0。
- **路径拼写**：仓/池路径比较（`POOL` 指针、`pool-refs.json.pool`、成员表 path、
  CLI 参数）在规范化 `\`→`/`、折叠重复分隔符、去尾部 `/` 后比较；Windows 上
  大小写不敏感。同一目录的 `G:/x` 与把 `/` 换成反斜杠的拼写视为同一路径，不会误报 linked mismatch。

## 8. 兼容性与限制

- **容量边界（超限一律明确拒绝/零删除，不静默截断）**：提交目录最多 256 个
  （`c-*`）；同时存在的提交视图最多 128 个（超过 → `UNCERTAIN`，`policy/gc --confirm`
  零删除）；`retain/` 标记与 `readers/` 租约目录超 256 项 → `UNCERTAIN` 零删除；
  manifest `tree` 与源目录文件数最多 128（超出 commit 失败，不发布）；源目录任一
  目录枚举项超过 512 → commit 失败（exit 23），不发布半态；每仓池引用最多 128 条
  （超限登记失败，已有超限 `pool-refs.json` 视为损坏/不确定 → 零删除）；单仓池
  引用闭包最多 4096 个摘要（超出 → `UNCERTAIN` 零删除）。这些是保守上限，超过时
  明确报错而非静默漏项。
- **stale 引用**：提交在池登记后于发布前被中断，若之后用**不同共享树**重试同一
  提交号，`pool-refs.json` 的旧引用与 manifest 不符（`pool_ref_mismatch`）→ 该仓
  gc 与池回收保守拒绝（零删除），需人工修复引用登记（无自动修复入口）；重试时
  保持共享路径/内容一致可正常完成。
- 旧 `.holosnap` Store 代际（ADR-0018）与 WP02 卷集格式不受影响；本协议是并行新增层。
- 无历史源仓磁盘上可能暂时仍有活动读者/保留/回退保护而未能清理的旧块；复制整个
  目录不等于干净发行版（D19 导出负责）。
- 不做分支合并、增量包、多写者并发提交、陈旧锁/租约自动清理、POSIX 专项测试。
