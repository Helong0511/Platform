# CPS 受控补发 Outbox：Fencing 租约契约

## 当前范围

本次变更把 fencing 租约结构接入已存在的独立 CPS Outbox Worker。Worker 仍默认关闭；只有完成生产迁移、凭据与目标配置验收后才允许显式开启。此变更不自动启用生产补发。

## 字段语义

- `lease_token`：每次领取生成的 128-bit 随机 token，作为本次租约身份。
- `lease_owner`：Worker 实例标识，便于审计和故障定位；不得放入密钥或用户数据。
- `fencing_epoch`：每次成功领取必须在数据库事务中单调递增。旧 Worker 的 epoch 永远小于后续领取者。
- `lease_expires_at`：租约到期时间，必须由数据库时钟计算。
- `heartbeat_at`：最近一次成功续租的数据库时间。
- `dispatch_deadline_at`：本次发送的硬截止时间；续租不得超过该时间。

## 数据库约束

只有 `processing` 行允许持有完整租约；processing 必须同时具备 token、owner、正 epoch、expiry、heartbeat 和 deadline。非 processing 状态必须清空所有租约字段。租约到期时间不得晚于硬截止时间。

## 当前 Worker 实现与剩余验收

1. 当前 Worker 按 decision → attempt → outbox 顺序加锁并领取；校验 attempt 仍为 approved、decision 仍为 unknown、最新人工证据仍为 confirmed_not_delivered。
2. 领取成功时在锁定的数据库事务中递增 `fencing_epoch`，生成新 token/owner，并用数据库时钟设置 expiry、heartbeat、deadline。当前 Worker 不延长租约；固定 120 秒硬截止（HTTP 客户端总请求时限 60 秒），超时停车 unknown。迁移前必须停用旧 Worker 并核对旧 processing 状态。
3. 当前发送前校验、Forwarder 的 HTTP 边界校验和结果回写均同时匹配 outbox id、token、owner、epoch、processing 状态、未过期租约及硬截止时间。当前不支持 heartbeat 延长租约。source/click HMAC 当前由 SECRET_KEY 派生，密钥轮换会使旧决策校验失败并 fail-closed；未实现带版本的 HMAC 密钥环前，不得在仍有未终结 CPS 决策时直接轮换 SECRET_KEY。
4. 任何旧 Worker 的迟到回写因 token/owner/epoch 不匹配或状态已终结而无法完成状态写入。
5. 当前恢复逻辑在租约/硬截止到期后停车为 unknown（若原决策已持久化 sent，则只修复为 sent）；租约到期不能证明下游未收到请求，禁止自动再次发送。
6. 现有加密快照冻结目标 URL、HTTP 方法、成功判定、认证引用/版本和参数模板版本；决策 rule_snapshot 另外保存 conversion_source_fingerprint 与 click_association_fingerprint（由 SECRET_KEY 派生 HMAC），金额/币种则由决策金额快照绑定。Forwarder 在 HTTP 前重新计算来源摘要，任何漂移或来源无法唯一还原都会停车 unknown。该机制是完整请求来源的完整性绑定，不保存可独立重建的原始明文 payload；生产验收必须覆盖所有 GET/POST/占位符字段，并在仍有活动 CPS 决策时禁止无兼容方案地轮换 SECRET_KEY。
7. 不得把 CPS retry Outbox 转入普通 Postback 队列；不得自动把 unknown 改回 pending。

## 上线门槛

- fencing migration 在隔离 MySQL 上通过重复执行、结构检查、CHECK 约束拒绝非法状态。
- 补齐真实 MySQL 多 Worker 并发 claim、租约到期/旧 Worker 迟到、Worker 崩溃、HTTP 超时、响应成功但数据库提交失败等故障注入。
- 冻结完整 conversion/click attribution 请求来源；目标/来源字段漂移必须 fail-closed。
- 完成生产密钥/认证凭据配置、真实下游逐笔对账、备份恢复演练和负责人批准。

当前 PR/CI 通过不代表以上生产验收已经完成。Worker 仍默认关闭，未执行生产迁移或真实下游发送。
