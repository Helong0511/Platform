# CPS 双人审批补发 Outbox 运维说明

## 当前状态

此功能通过独立 Attempt / Outbox / Audit 实现申请、双人审批和受控发送边界。发送 Worker 默认关闭，**不得在迁移演练、凭据配置、财务对账和真实下游验收完成前开启**。

- 原始决策必须仍为 `unknown`。
- 最近一次人工核对必须是 `confirmed_not_delivered`，且证据引用与申请一致。
- 申请人与审批人必须是不同管理员。
- 审批时和发送前再次核验目标密文、密钥版本、目标指纹、Publisher 配置版本、金额和币种。
- 审批只创建独立 Outbox，不会重置原决策为 `pending`，也不会创建普通 Postback 队列。
- 普通 Postback Worker 不能消费该 Outbox。

## 调度与开关

调度器每分钟检查一次任务 `CPS受控补发 Outbox`。任务配置会由应用启动时的 `task_init` 同步到 `scheduled_tasks`。

默认不开启。只有在完成下列步骤并获得运维/财务负责人批准后，才可在专用 Worker/API 服务环境中设置：

```ini
CPS_CONTROLLED_RETRY_WORKER_ENABLED=true
```

关闭或未设置时，任务只返回 `enabled=0`，不读取或发送 Outbox。若 Worker 曾经开启并留下过期 processing 租约，可临时设置 `CPS_CONTROLLED_RETRY_OUTBOX_RECOVERY_ONLY=true`：只把过期任务收敛为 unknown/sent，不认领或发送新的 pending Outbox。恢复完成后移除此开关。

## 一次性发送与停车语义

- 每次只认领一条 Outbox，数据库行锁按 decision → attempt → outbox 顺序获取。
- 使用随机 lease token、Worker owner 和单调 fencing epoch；发送前由 Forwarder 再次校验 token/owner/epoch、120 秒硬截止、审批人分离、最新证据和财务/目标快照。
- HTTP 超时、非 2xx、Forwarder 异常或进程在发送窗口崩溃，都不能证明下游未处理：attempt/outbox 收敛为 `unknown`，必须人工核对。
- processing 租约或硬截止过期时只停车，不重新置为 pending，不自动重发；旧 Worker 的 token/owner/epoch 失效。Worker 结果、租约恢复结果会以 `actor_type=system` 追加到补发审计表。
- 租约过期后若要再次申请，人工核对必须同时确认旧 Worker 实例已退出/完成重启，并取得真实下游未送达证据；不能仅凭本地 HTTP 错误或租约过期就再次发送。当前系统不承诺下游 exactly-once，最终防重还需下游支持幂等键。
- 如果原决策已经持久化为 `sent`，恢复过程只把 attempt/outbox 修复为 `sent`。
- Worker 发送期间人工核对接口返回 409；等待发送结果或租约到期恢复后再核对。
- 明确确认未送达后，旧 attempt/outbox 终止为 failed，需创建新的幂等申请并再次双人审批；确认已送达则原决策转为 sent。

## 开启前检查清单

1. 已在生产完成所有 CPS migrations，并验证 migration manifest checksum。
2. `CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY(S)` 已配置，旧密钥版本在历史决策生命周期内保留。
3. `CPS_POSTBACK_CREDENTIALS_FILE` 已配置，文件权限符合 owner-only 要求，所有引用版本存在且指纹匹配。
4. Publisher 目标 URL 为 HTTPS，目标 origin 与占位符解析结果固定。
5. 先对历史所有 `unknown` 做真实下游核对；未核对的记录继续停车。
6. 备份数据库并在预生产演练 worker 崩溃、HTTP 超时、租约过期、并发审批和下游重复事件。
7. 财务负责人确认金额/币种/目标映射，运维负责人批准开启环境开关。

## 监控

关注调度任务结果中的 `claimed`、`sent`、`failed`、`unknown`、`expired_parked` 和 `lease_lost`。出现 `unknown` 或 `lease_lost` 时先核对下游，不要直接重置状态或手工插入普通队列。

> 当前 Worker 已接入调度，并已将 token/owner/epoch fencing 接入 claim、Forwarder HTTP 边界和最终回写，但默认关闭。当前采用固定 120 秒硬截止，不延长租约。GitHub CI 通过不代表生产迁移、完整请求来源快照、真实下游或财务验收已经完成。
