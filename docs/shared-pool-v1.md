# Holotheca 共享内容池与离线引用协议 v1（`holo.pool.v1`）

状态：WP03/C04–C05 冻结（2026-12-19）。实现：`components-base/src/pool.c`（回收）、
`history.c`（登记/读路径）、CLI `holotheca pool ...`；决策背景见
`docs/adr/0020-shared-pool-reclaim.md`。本协议是新增旁路层，不修改 WP02
`volume-set-v1`、。holoset 块 v2、A01/A03 对象引用与区域表契约。

## 1. 原则

1. 共享只改变**字节存放位置**：对象身份（`repo_id:path`）、权限（谁能读取）与历史
   归属仍由各仓提交树决定，不合并。
2. 池只按 SHA-256 保存字节，按摘要去重；全池每个摘要只有一份。
3. 池没有匿名读取入口：读取必须经某个仓的固定提交树路径；路径不在该仓树中即
   `NOT_FOUND`，即使池里存在同摘要/同路径名的他仓对象。
4. **先登记、后使用**：池字节与仓的持久引用登记都先于提交发布；中断只会多留保护。
5. **任何无法确定引用集合的情形：零物理删除**。只有 `pool reclaim --confirm` 能删
   池字节；单仓 GC 永不删池字节。
6. 预览只读、不是删除授权；“锁内重算 + 深验”每次执行都重做，不沿用预览结论。

## 2. 池目录

```
<pool>/
  FORMAT            "HOLOPOOL1\n"
  LOCK              池锁（O_EXCL；登记与回收互斥）
  members.json      {"format":"holo.pool.members.v1","members":[{"repo_id","path"}...]}
  blob-index.json   {"format":"holo.pool.blobs.v1","blobs":[{"sha256","size","added_at"}...]}
  blobs/<sha256>    对象字节；文件名必须等于内容 SHA-256（小写 64 hex）
  reclaim.pending   仅回收执行期间存在：{"format":"holo.pool.reclaim.v1","candidates":[sha...]}
```

`members.json` 按 `repo_id` 排序；`path` 为仓根绝对路径（正斜杠）。`history commit
--pool <pool> --share <relpath>` 首次使用池时自动登记成员。

## 3. 仓侧持久引用

`.holorepo/POOL`：池根绝对路径（正斜杠文本）。
`.holorepo/pool-refs.json`：

```json
{"format":"holo.pool.refs.v1","repo_id":"repo-a","pool":"<abs pool>",
 "refs":[{"commit":"c-0001","path":"image/page-0001.bin","blob":"<sha>","size":123,
          "object_id":"repo-a:image/page-0001.bin","owner":"repo-a","added_at":"..."}]}
```

提交树中的池对象条目：`{"path":...,"blob":"<sha>","size":N,"kind":"binary",
"store":"pool"}`（无 `volume`）。仓内对象仍为 `{"volume":"vol-NNNN",...}`。

## 4. 登记协议

在持有 **池 LOCK → 本仓 LOCK**（固定顺序）时：

1. 校验池 `FORMAT`、`members.json`、`blob-index.json` 与 `blobs/`；把本仓加入成员表
   （已存在需 `repo_id`、`path` 一致，否则冲突）。
2. 对每个 `--share` 文件：计算 SHA-256。池中已有同摘要 → 校验大小/摘要后复用；
   没有 → 原子写 `blobs/<sha>`（临时名 `.tmp-*` → rename）、更新 `blob-index.json`。
3. 把每条引用加入 `pool-refs.json`（原子替换）——**先于提交发布**。
4. 发布提交（见 `history-v1.md` §3）。失败/中断时已写引用与池字节保留（保守保护）。
   测试注入：`history commit --kill-at after_pool_ref` 在步骤 3 后 `_exit(86)`。

引用撤销只发生在单仓 `gc --confirm` 删除（隐藏/垃圾）提交或按轻量策略裁剪池对象时：
从本仓 `pool-refs.json` 移除对应条目（先写 trim 标记/先删提交，后撤销引用；中断只会
多留引用）。`pool reclaim` 不改任何仓的引用文件。

## 5. 读取

`history read <repo> <path> [--commit <id>]`：只查该固定提交树。池对象读
`<POOL>/blobs/<sha>` 并校验大小与 SHA-256。池/对象缺失 → `OFFLINE`；摘要不符 →
`CORRUPT`；路径不在树中 → `NOT_FOUND`。读取不访问其他仓目录，因此任一仓离线不影响
另一仓读取共享对象。

## 6. 回收 `pool reclaim`

`pool reclaim <pool> [--confirm] [--pause-ms N]`：

1. **预览**（无 `--confirm`）：只读、不取锁、不写任何文件；输出候选、保留原因、
   闭包统计、`deep_verified:0`、`authoritative:false`。
2. **执行**（`--confirm`）：
   1. 取池 LOCK（占用 → `LOCKED`，零删除）；按成员路径排序取全部成员仓 LOCK（任一
      占用 → 释放已取锁，`LOCKED`，零删除）。
   2. 校验池结构；`blob-index.json` 与 `blobs/` 必须一致；`reclaim.pending` 若存在
      必须可读（否则零删除）。
   3. 对每个成员仓（全部成员，含无引用的仓）：
      - 目录存在且可读；`FORMAT/STATE/CURRENT/FALLBACK` 有效；`POOL` 必须指向本池
        （缺失/不一致 → 零删除）；
      - `pool-refs.json`（若存在）格式正确；所有现存提交 manifest 可读；未知条目 →
        零删除；
      - 存在任何读者租约或无法解析的租约记录 → **零删除**（理由 `active_reader`）；
      - 缺卷、仓内对象缺失、摘要不符、损坏 → **零删除**。
   4. 闭包 = 所有成员仓 `pool-refs.json` 的全部 `blob` ∪ 所有现存提交 manifest 中
      `store:"pool"` 条目的 `blob` ∪ pending 中尚未完成删除的记录。**闭包中每个摘要必须存在于 `blob-index.json`**；任一不在（含悬挂引用/非索引 SHA）→ 记录 `closure_unknown_blob` → **零物理删除**。闭包超过 4096 个摘要 → 记录 `closure_overflow` → **零物理删除**（绝不静默截断闭包）。
   5. 候选 = 索引中不在闭包内的摘要。对**全部**池对象重算 SHA-256 与大小；任一
      不符/缺失（pending 已记录删除的除外）→ 零删除。
   6. `pending` 恢复：若 pending 中候选已不在闭包且文件已缺 → 视为已删并继续；
      若候选进入闭包 → 保留该对象、从 pending 移除；其余缺失一律零删除。
   7. 删除：先写 `reclaim.pending`（原子）→ 逐候选删 `blobs/<sha>` → 原子更新
      `blob-index.json`（移除候选与已删除的 pending 项）→ 删 pending。
   8. 输出 `deleted[]`、`kept[]`（含原因）、`bytes_freed`、`deep_verified:1`。
3. 任一不确定性（离线成员、损坏、缺卷、读者、锁占用、未知条目、未知/无法归属的
   引用）→ 物理删除数为 0；返回 `OFFLINE`(14)/`CORRUPT`(15)/`UNCERTAIN`(16)/
   `LOCKED`(18)（CLI exit 24/25/26/28），不改任何文件。

## 7. 与单仓 GC 的边界

- `history gc --confirm` / `history policy --confirm` 不打开、不删除池 `blobs/`；只
  可能撤销本仓的引用登记。单仓 GC 后池对象仍在，其他仓仍可读。
- 若某仓仍引用某池对象，回收必须保留。撤销最后引用（所有仓的提交/引用不再指向该
  摘要）后，`pool reclaim --confirm` 才删除该唯一副本。
- `restore`/`rollback` 必须深验目标全部对象（含池对象）；已删池对象导致失败，不得
  假成功“复活”。

## 8. 错误码

沿用 `history-v1.md` §7（12 NOT_FOUND / 13 INVALID / 14 OFFLINE / 15 CORRUPT /
16 UNCERTAIN / 17 INCOMPLETE / 18 LOCKED / 22 CONFLICT；CLI exit = 10 + code）。

## 9. 限制

- **容量边界**：成员仓 ≤32、`blob-index` ≤512 个 blob、闭包 ≤4096 个摘要；超限时
  加载/回收返回不确定并零删除（不会截断）。成员仓引用登记 `pool-refs.json` 每仓
  ≤128 条（超限登记失败，不发布提交）。
- **stale 引用**：登记中断后若以不同共享树重试同一提交号，`pool_ref_mismatch`
  使该仓 gc 与池回收保守拒绝（零删除）；只提供错误报告，无自动修复命令，需人工
  核对/修复 `pool-refs.json`（或保持共享树一致重试）。
- **路径拼写**：池/仓路径按规范化后比较（`\`→`/`、去重复/尾部斜杠；Windows 大小写
  不敏感），`G:/x` 与把 `/` 换成反斜杠的拼写等价。

- 无 ACL 引擎/认证：权限=“仓只能读自己提交树列出的对象”；不实现跨用户隔离。
- 无网络池、自动 GC、引用计数即时递减、陈旧锁/租约自动清理。
- 不防御绕过共同锁直接改文件的外部写者；未知条目会被判不确定而零删除。
- 池对象仅按摘要存储，池本身不保留对象身份/历史；最后引用撤销后只能靠仍有引用的
  仓或独立导出来保留内容。
