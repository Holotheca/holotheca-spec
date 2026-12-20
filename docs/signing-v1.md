# Signing v1（`.sig` 文件布局）

状态：v1，与 ADR-0012 对齐。

签名是**旁挂文件**，不改变被签对象的格式：`.holo` 仍是 ZIP，DLL 仍是 PE，
`plugins.lock` 仍是 JSON。

## 布局

```
<file>.sig

偏移  长度  内容
0     8     magic "HOLOSIG1"
8     64    Ed25519 签名（RFC 8032）
```

共 72 字节，无版本字段之外的头、无注释、无第二签名。多出来的字节一律视为格式错误。

## 被签名的消息

**文件的原始字节**，不做任何规范化：

- 不换行转换、不 trimming、不 JSON 重排；
- 不做二次哈希拼接（Ed25519 内部已哈希消息）；
- `.holo` 的签名覆盖整个归档字节，因此 manifest、payload、checksums 一并被覆盖。

## 路径

签名文件与被签文件同名，追加 `.sig`：

```
paged.dll       -> paged.dll.sig
unit-demo.holo  -> unit-demo.holo.sig
plugins.lock    -> plugins.lock.sig
```

不提供"把签名嵌进文件"的形态：被签文件里放签名，等于自签自验。

## 验证与失败

验证需要一对输入：被签文件与 32 字节公钥。

- 签名文件缺失、长度不是 72、magic 不符、签名不通过 → **一律失败**；
- 失败意味着"未签名或签名无效"，**不得**降级成"已验证"；
- 是否允许未签名由调用方策略决定：
  - 从 `plugins.lock` 加载：每个条目与锁本身都必须有有效签名，缺一即拒绝；
  - 从裸路径加载（开发/测试）：可显式 `--allow-unsigned`；
  - `unpack`：默认验证 `.holo.sig`，可显式 `--allow-unsigned`。

## 密钥模型（v0.x）

- 单一项目密钥（ADR-0012 方案 A）；
- 公钥以 32 字节裸值发布在 `holotheca-spec`；格式见 [`publishers-v1.md`](publishers-v1.md)（v0.x 恰好一条）；
- 私钥不入库、不进归档、不写文档；由发布流程保管；
- 格式为按发布者分密钥预留了位置（`publishers.json`），v0.x 不实现多密钥。

## 测试向量

实现以 RFC 8032 §7.1 的 TEST 1/2/3 钉住，另加：

- 篡改被签文件一个字节 → 验签失败；
- 篡改签名一个字节 → 验签失败；
- 换一把公钥 → 验签失败；
- 缺失 `.sig` → 失败；
- 短签名、坏 magic → 失败。

## 发布流程（参考实现）

私钥**不入库**：只从环境变量 `HOLOTHECA_SIGNING_KEY`（64 hex）或命令行参数读入。

```
# 1. 生成带每条目 sig 的锁，并签锁
$env:HOLOTHECA_SIGNING_KEY = '<seed-hex>'
repos/holotheca-dev/scripts/write-lock.ps1      # 写 plugins.lock + 每条目 sig + plugins.lock.sig

# 2. 签二进制与归档
repos/holotheca-dev/scripts/sign-release.ps1 -Artifacts <dir>

# 3. 用公开公钥复核
repos/holotheca-dev/scripts/sign-release.ps1 -Verify <public-key-hex>
```

规则：

- 缺私钥时脚本**拒绝并退出非零**，不会静默生成"未签名但看起来成功"的发布物；
- 公钥通过 `holotheca pubkey <seed-hex>` 派生，发布到本仓；
- 验证模式对每个 DLL、锁、归档逐个报 `ok` / `UNSIGNED or BAD`，任一失败即非零。

## 本版不做

- 时间戳与吊销；
- 密钥轮换；
- 多签名（阈值）；
- 把签名嵌入 manifest 或归档内部。
