# CPS 中转管理实施说明

## 已实现
- 上游沿用现有 \`Advertiser\`，下游沿用现有 \`Publisher\`。
- 独立 CPS 配对配置以 \`(advertiser_id, publisher_id)\` 为唯一键，支持完整多对多关系。
- 新增逐事件、逐 Publisher 决策记录；事件唯一键和 SHA-256 幂等键均包含上游 Advertiser 与目标 Publisher，防止不同上游事件编号相同造成串单。
- 首次转发入队按广告主的有效 CPS 绑定扇出；每个下游独立扣量、扣金额和队列状态。
- 扣量决策采用稳定事件身份哈希，重试不重新抽样；金额按 Decimal / DECIMAL(24,6) 与 ROUND_HALF_UP 计算。
- CPS 决策 ID 写入转发队列；自动重试、日志人工补发和通知补发读取原决策快照，CPS 最终金额只替换该 Publisher 的下游 payout。
- 新增 CPS 扣量统计、决策明细、下游转发记录查询 API 与管理端页；统计按币种分组，未指定日期默认最近 30 天。
- 无 CPS 配置时保持旧单 Publisher 转发路径；CPS 配置/决策持久化异常会中止当前事务，避免绕过规则。
- 不修改 \`postback_conversions.payout\` / \`original_payout\`，不复用 CPL 扣减配置。

## 当前尚未完成
- 更完整的并发回调、目标独立失败、队列租约/重试、HTTP 超时、进程重启及故障注入集成测试。
- 迁移前置检查、回滚演练和生产数据验证。

因此当前仍不得称为完整上线。生产执行迁移前必须完成上述剩余项并通过 CI。

## 数据库迁移
执行前备份数据库并确认 \`advertisers\`、\`publishers\`、\`postback_forward_queue\` 均为 InnoDB。迁移文件：

\`sql/migrations/20261201_cps_many_to_many_bindings.sql\`

迁移创建 CPS 配置表、决策表，并为旧转发队列增加可空 \`cps_decision_id\`。历史队列记录保持 NULL，继续旧转发行为。迁移不修改既有财务记录。

回滚前先导出 CPS 配置和决策审计数据；确认不再有 CPS 队列任务后，先移除 \`postback_forward_queue.cps_decision_id\` 列，再按依赖顺序删除决策表和配置表。

## 业务约束
- 对某广告主从未建立任何 CPS 绑定时，沿用旧转发行为；一旦该广告主建立 CPS 绑定，只有启用的配对可转发。
- 决策幂等身份包含平台、上游事件标识、Advertiser 和 Publisher；同一事件的不同 Publisher 独立决策、独立入队、独立重试，A→P1 扣量不影响 A→P2。
- 决策一经落库即冻结规则快照；配置变更不得重算历史事件。
- CPS 金额基于现有 CPL 处理后的 \`PostbackConversion.payout\` 作为下游扣金额基数，CPS 只影响下游，不覆盖上游回调原始金额。
- 金额使用 Decimal/DECIMAL(24,6)；启用扣金额时按币种最小单位精度（0/2/3/4 位）ROUND_HALF_UP 舍入，统计按币种分组，禁止跨币种合计；无日期筛选时默认最近 30 天，避免全历史无界聚合。
