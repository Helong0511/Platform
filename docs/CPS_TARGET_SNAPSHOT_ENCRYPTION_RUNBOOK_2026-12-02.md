# CPS 下游目标快照加密密钥配置与轮换

## 目的与安全边界

CPS 每条首次决策会将当时的下游 Postback URL、HTTP 方法、成功判定配置、认证凭据引用/版本和参数模板版本组成快照，并使用 AES-256-GCM 加密后保存。明文 URL 不写入 rule_snapshot 或普通日志。AEAD 附加认证数据绑定决策幂等键，密文复制到另一条决策也无法解密。

没有有效的独立快照密钥时，新 CPS 决策会在首次创建时停车为 unknown，不创建 pending 队列。不得为了恢复投递而关闭该保护或把 unknown 改回 pending。

当前 Worker/Forwarder 支持 publisher-postback-v1 参数模板，并通过独立凭据文件按 credential ref/version 解析认证 Header；认证请求强制 HTTPS、校验凭据指纹且禁止重定向。若认证引用缺失、版本不存在、指纹不匹配或模板版本不支持，Worker 会 fail-closed 停车，不会忽略认证配置继续发送。

## 密钥格式

密钥必须是 32 字节随机值的 URL-safe Base64 编码。可在受控运维终端生成：

```bash
python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

生产环境通过 systemd 的受保护凭据机制注入，不要写入 Git、普通 .env、命令历史或日志。配置：
- `CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION`：当前新快照使用的版本标识，例如 `2026-12-v1`。
- `CPS_TARGET_SNAPSHOT_ENCRYPTION_KEYS`：JSON 对象，键为版本标识，值为对应 32 字节 Base64 密钥。必须保留所有仍有未终结 CPS 决策引用的旧版本密钥。
- `CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY`：兼容单密钥配置；仅适用于尚未开始轮换的单版本环境。

推荐优先使用密钥环配置。密钥环示例结构（以下值仅为格式示例，不可用于生产）：

```json
{"2026-12-v1":"<URL-safe-base64-32-byte-key>","2027-01-v2":"<URL-safe-base64-32-byte-key>"}
```

## 轮换步骤

1. 备份数据库，并统计所有 target_snapshot_ciphertext 非空且状态不是 sent/skipped 的决策及其 key_version。
2. 生成新密钥并安全注入所有 API/Worker 实例，密钥环同时保留旧密钥。
3. 将活动版本切换为新版本，滚动重启所有进程。
4. 验证新决策使用新版本；抽样验证旧版本密文仍可解密；验证无密钥、错误密钥、密文篡改均停车。
5. 只有在确认旧版本没有任何仍需恢复/核对的快照、完成备份保留周期和审批后，才可从密钥环移除旧密钥。
6. 不得通过重写历史 rule_snapshot、重置 unknown 或向当前 Publisher URL 重建请求来迁移旧快照。

## 上线限制

目标配置加密、凭据版本化解析、双人审批、独立受控补发 attempt/outbox 和 fenced Worker 已进入 main，但生产开关仍默认关闭。conversion/click 来源完整性目前依赖 SECRET_KEY 派生的 HMAC 指纹；SECRET_KEY 轮换会使历史指纹验证 fail-closed，必须先制定兼容轮换策略。真实下游对账、故障注入和生产迁移仍未完成。数据库迁移必须先在备份副本/预生产演练，不能直接对生产执行。
