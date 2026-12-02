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

## 后续 Worker 必须满足

1. 原子领取时锁定 Outbox 行，校验 attempt 仍为 approved、decision 仍为 unknown、最新人工证据仍为 confirmed_not_delivered。
2. 领取成功时在锁定的数据库事务中递增 `fencing_epoch`，生成新 token/owner，并用数据库时钟设置 expiry、heartbeat、deadline。当前 Worker 不延长租约；固定 120 秒硬截止，超时停车 unknown。迁移前必须停用旧 Worker 并清空/核对旧 processing 状态。
3. 发送前校验、Forwarder 的 HTTP 边界校验和结果回写都必须同时匹配 outbox id、token、owner、epoch、processing 状态及未过期租约。当前不支持 heartbeat 延长租约。
4. 任何旧 Worker 的迟到回写必须因 token/epoch 不匹配而影响 0 行。
5. 租约到期只能表示 Worker 失去所有权，不能证明下游未收到请求。若 HTTP 发送可能已发生，必须转入 unknown 并人工核对，禁止自动再次发送。
6. 发送必须绑定不可变的完整请求快照（包括 URL、方法、参数、点击归因、金额、币种、认证引用和版本）；任一漂移立即 fail-closed。
7. 不得把 CPS retry Outbox 转入普通 Postback 队列；不得自动把 unknown 改回 pending。

## 上线门槛

迁移在隔离 MySQL 上通过重复执行、结构检查、CHECK 约束拒绝非法状态、并发领取和旧 Worker 迟到写回测试之前，不得部署到生产。当前 Worker 的数据库锁、token、owner、epoch 和截止时间均在发送边界复核；仍需补齐真实 MySQL 并发/崩溃故障注入、网络超时和提交失败场景的集成验收。真实下游对账、生产密钥配置和人工放量仍是独立验收项。
