# 发布者公钥清单 v1（`publishers.json`）

状态：v1，配合 ADR-0012 与 `signing-v1.md`。

这个文件回答"该用哪把公钥验签"。它本身是**信任锚**：从可信渠道取得它，
比从命令行粘贴一串十六进制更不容易出错。

## 布局

```json
{
  "version": 1,
  "publishers": [
    {
      "name": "holotheca",
      "public_key": "<64 lowercase hex>",
      "since": "2026-12-11"
    }
  ]
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `version` | 是 | 目前只接受 `1` |
| `publishers` | 是 | 对象数组 |
| `publishers[].name` | 是 | 1–64 字符，`[a-z0-9._-]`，用于将来的多密钥路由 |
| `publishers[].public_key` | 是 | 64 位小写十六进制，即 32 字节 Ed25519 公钥 |
| `publishers[].since` | 否 | `YYYY-MM-DD`，仅供人读 |

## v0.x 的约束

- **恰好一个**发布者条目。多密钥路由（按发布者分密钥）是 v1 之后的事；
  现在出现多个条目视为配置错误，拒绝加载，而不是"挑第一个"。
- 私钥不在此文件、不在仓库、不在归档；这里只有公钥。

## 加载规则

- 文件缺失、JSON 非法、版本不符、条目数不是 1、`public_key` 不是 64 位小写十六进制 →
  **拒绝**，错误消息点名具体原因；
- 加载成功后，该公钥成为本次运行的信任锚：从 `plugins.lock` 加载时签名强制，
  `unpack` 默认验证 `.holo.sig`；等效于 `--public-key <hex>`；
- 显式 `--allow-unsigned` 仍然可以放行，但会打 unsigned 警告，且 `lock`/`health`
  报 `signed:false` / `trust:"unsigned"`。

## 与锁的关系

锁条目里的 `sig` 证明"这个二进制由持有私钥的人签过"；
`publishers.json` 的公钥证明"该私钥属于谁"。两者缺一，签名链不完整。

## 本版不做

- 按条目区分签名者（`publisher` 字段为将来预留）；
- 密钥轮换与吊销；
- 多签名 / 阈值。
